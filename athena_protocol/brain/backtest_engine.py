"""
Backtest Engine
===============

Core VIX mean-reversion backtest simulation.

Replicates the exact signal logic from vix_mean_revert_brain.py:
  - VolSnapshot state machine (rolling buffer, Bollinger bands, z-score)
  - Entry signals (box_state == above_upper or below_lower)
  - Exit gates (EOD, mean-revert, stop-loss, peak-giveback, Chandelier)
  - Black-Scholes pricing
  - Time-of-day zone classification

Mixed Granularity:
  - 5-min bars: Generate signals (Bollinger bands, entries)
  - 1-min bars: Evaluate exits (inside_box_ticks, Chandelier, premium decay)

Usage:
    config = BacktestConfig(...)
    results = run_backtest(config, vix_5min, vix_1min, vx_5min, vx_1min, spx_5min, spx_1min)
    # Returns: { "trades": [...], "metrics": {...}, "summary": {...} }
"""

import math
import statistics
from datetime import datetime, time as dtime, timedelta, timezone
from collections import deque
from dataclasses import asdict
from typing import Optional, List, Tuple, Dict

import polars as pl
from zoneinfo import ZoneInfo

from backtest_config import BacktestConfig, VixMeanRevertParams
from position_tracker import PositionTracker, VixTrade, ExitReason
from athena_vol_signals import AthenaVolatilityEngine
from regime_classifier import RegimeClassifier, RegimeState
from microstructure_engine import BacktestHandler, StrategyBrain

ET = ZoneInfo("America/New_York")


# ─────────────────────────────────────────────────────────────────────────────
# Black-Scholes Option Pricing (from vix_mean_revert_brain.py)
# ─────────────────────────────────────────────────────────────────────────────


def _nd(x: float) -> float:
    """Cumulative normal distribution."""
    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0


def black_scholes_call(S: float, K: float, T: float, r: float, sigma: float) -> float:
    """
    Black-Scholes call option value.

    Args:
        S: Spot price (VX_front for VIX options)
        K: Strike price
        T: Time to expiration (years)
        r: Risk-free rate
        sigma: Volatility (annualized)

    Returns:
        Call option value
    """
    if T <= 0:
        return max(S - K, 0)
    d1 = (math.log(S / K) + (r + 0.5 * sigma**2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    return S * _nd(d1) - K * math.exp(-r * T) * _nd(d2)


def black_scholes_put(S: float, K: float, T: float, r: float, sigma: float) -> float:
    """Black-Scholes put option value."""
    if T <= 0:
        return max(K - S, 0)
    call_val = black_scholes_call(S, K, T, r, sigma)
    return call_val - S + K * math.exp(-r * T)


# ─────────────────────────────────────────────────────────────────────────────
# VolSnapshot State Machine (from vix_mean_revert_brain.py)
# ─────────────────────────────────────────────────────────────────────────────


class VolSnapshot:
    """
    Live state of the VIX complex + signal statistics.

    Maintains rolling buffer of VIX prints and derives:
      - Mean, stdev, z-score
      - Bollinger bands (mean ± multiplier × stdev)
      - Box state (6 discrete states)
      - Contango/backwardation
    """

    def __init__(self, buffer_len: int = 60, bb_std_multiplier: float = 2.0):
        """Initialize with empty rolling buffer."""
        self.vix_buffer = deque(maxlen=buffer_len)
        # Regime-aware BB multiplier — updated per bar by the backtest loop.
        self.bb_std_multiplier: float = bb_std_multiplier

        # Current snapshot
        self.vix_spot: float = 0.0
        self.vvix: float = 0.0  # Vol of VIX
        self.vx_front: float = 0.0  # VX futures (underlying for VIX options)
        self.spy: float = 0.0  # Context
        self.timestamp: Optional[datetime] = None

    def update(
        self,
        vix_spot: float,
        vvix: float,
        vx_front: float,
        spy: float,
        timestamp: datetime,
    ):
        """Update snapshot with latest tick data."""
        self.vix_spot = vix_spot
        self.vvix = vvix if vvix > 0 else 0.6  # Fallback estimate
        self.vx_front = vx_front
        self.spy = spy
        self.timestamp = timestamp
        self.vix_buffer.append(vix_spot)

    @property
    def vix_mean(self) -> float:
        """Mean of rolling VIX buffer."""
        return statistics.mean(self.vix_buffer) if len(self.vix_buffer) >= 5 else 0.0

    @property
    def vix_stdev(self) -> float:
        """Stdev of rolling VIX buffer."""
        return statistics.stdev(self.vix_buffer) if len(self.vix_buffer) >= 5 else 0.0

    @property
    def vix_zscore(self) -> float:
        """Z-score of current VIX."""
        s = self.vix_stdev
        if s <= 0:
            return 0.0
        return (self.vix_spot - self.vix_mean) / s

    @property
    def bb_upper(self) -> float:
        """Upper Bollinger band — uses regime-aware multiplier."""
        return self.vix_mean + self.bb_std_multiplier * self.vix_stdev

    @property
    def bb_lower(self) -> float:
        """Lower Bollinger band — uses regime-aware multiplier."""
        return max(0.0, self.vix_mean - self.bb_std_multiplier * self.vix_stdev)

    def get_box_state(self, bb_std_multiplier: float = 2.0) -> str:
        """
        Determine box state (6 discrete states).

        Returns: 'no_data', 'above_upper', 'upper_zone', 'mid', 'lower_zone', 'below_lower'
        """
        if self.vix_stdev <= 0 or self.vix_spot <= 0:
            return "no_data"

        upper_band = self.vix_mean + bb_std_multiplier * self.vix_stdev
        lower_band = max(0.0, self.vix_mean - bb_std_multiplier * self.vix_stdev)

        if self.vix_spot > upper_band:
            return "above_upper"
        if self.vix_spot < lower_band:
            return "below_lower"
        if self.vix_spot >= self.vix_mean + self.vix_stdev:
            return "upper_zone"
        if self.vix_spot <= self.vix_mean - self.vix_stdev:
            return "lower_zone"
        return "mid"

    def get_exit_zone_high(self, exit_band_tol: float = 1.0) -> float:
        """Exit zone ceiling (for PUT positions)."""
        return self.vix_mean + exit_band_tol * self.vix_stdev

    def get_exit_zone_low(self, exit_band_tol: float = 1.0) -> float:
        """Exit zone floor (for CALL positions)."""
        return self.vix_mean - exit_band_tol * self.vix_stdev


# ─────────────────────────────────────────────────────────────────────────────
# Helper Functions
# ─────────────────────────────────────────────────────────────────────────────


def timestamp_to_et(ts: datetime) -> datetime:
    """Convert timestamp to US/Eastern timezone."""
    if ts.tzinfo is None:
        # Assume UTC
        ts = ts.replace(tzinfo=ZoneInfo("UTC"))
    return ts.astimezone(ET)


def get_dte(timestamp: datetime, expiry_yyyymmdd: str) -> float:
    """
    Calculate days to expiration.

    Args:
        timestamp: Current time
        expiry_yyyymmdd: Expiration date (e.g., '20260501')

    Returns:
        Days to expiration (float)
    """
    expiry_date = datetime.strptime(expiry_yyyymmdd, "%Y%m%d").date()
    ts_date = timestamp_to_et(timestamp).date()
    dte = (expiry_date - ts_date).days
    return max(0.0, dte)


def estimate_premium(
    side: str, vx_front: float, strike: float, dte: float, vvix: float
) -> float:
    """
    Estimate option premium via Black-Scholes.

    Args:
        side: 'PUT' or 'CALL'
        vx_front: Current VX futures price (S)
        strike: Strike price (K)
        dte: Days to expiration
        vvix: Volatility of VIX (vol input)

    Returns:
        Premium (as a decimal, e.g., 0.46 means $0.46)
    """
    if strike <= 0 or dte < 0:
        return 0.0

    T = dte / 365.0  # Convert to years
    r = 0.04  # Risk-free rate
    sigma = vvix / 100.0  # Convert vvix percentage to decimal

    if side == "CALL":
        return black_scholes_call(vx_front, strike, T, r, sigma)
    elif side == "PUT":
        return black_scholes_put(vx_front, strike, T, r, sigma)
    else:
        return 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Dynamic Expiry Helper (Bug 2 fix — replaces hardcoded "20260501")
# ─────────────────────────────────────────────────────────────────────────────

UTC = timezone.utc


def get_next_vix_expiry(entry_time: datetime) -> str:
    """
    Return the nearest upcoming Wednesday as the VIX 0DTE expiry.
    VIX options expire on Wednesdays.

    Args:
        entry_time: Bar timestamp (UTC-aware)

    Returns:
        Expiry date string in YYYYMMDD format
    """
    et_date = timestamp_to_et(entry_time).date()
    # weekday(): Monday=0, Wednesday=2
    days_until_wed = (2 - et_date.weekday()) % 7
    # If today IS Wednesday, use today
    expiry_date = et_date + timedelta(days=days_until_wed)
    return expiry_date.strftime("%Y%m%d")


# ─────────────────────────────────────────────────────────────────────────────
# Main Backtest Engine
# ─────────────────────────────────────────────────────────────────────────────


def run_backtest(
    config: BacktestConfig,
    vix_5min: pl.DataFrame,
    vix_1min: pl.DataFrame,
    spx_5min: pl.DataFrame,
    spx_1min: pl.DataFrame,
) -> Dict:
    """
    Run a complete VIX mean-reversion backtest.

    Processes mixed-granularity data:
      - 5-min bars: Generate entry signals (Bollinger bands)
      - 1-min bars: Evaluate exits (mean-revert ticks, stops, Chandelier)

    VIX options price off VIX spot (no VX futures — account not approved).
    SPX is used for ATR/Chandelier trailing stop calculation.

    Args:
        config: BacktestConfig with all parameters
        vix_5min, vix_1min: VIX Index OHLCV (5-min and 1-min)
        spx_5min, spx_1min: SPX Index OHLCV (for ATR/Chandelier)

    Returns:
        Dictionary with:
          - "config": Config used
          - "trades": List of completed VixTrade objects (as dicts)
          - "metrics": Performance metrics (win rate, profit factor, etc.)
          - "summary": Summary statistics
    """

    # Initialize
    snapshot = VolSnapshot(
        buffer_len=config.vix_params.vix_buffer_len,
        bb_std_multiplier=config.vix_params.bb_std_multiplier,
    )
    tracker = PositionTracker(
        config.starting_cash, config.commission_per_contract
    )
    vol_engine = AthenaVolatilityEngine(
        config.chandelier_params.atr_period, config.chandelier_params.atr_multiplier
    )
    # Regime classifier — dynamically adjusts BB bands per bar
    regime_clf = RegimeClassifier()
    current_regime: RegimeState = RegimeState.RISK_ON

    # Compute ATR once (expensive operation)
    if config.chandelier_params.use_chandelier:
        # athena_vol_signals expects Title-Case column names; rename before passing
        spx_pd = spx_5min.to_pandas().rename(columns={
            "open": "Open", "high": "High", "low": "Low",
            "close": "Close", "volume": "Volume"
        })
        spx_5min_with_atr = vol_engine.add_chandelier_exit(spx_pd)
        # Rename back to lowercase for the rest of the engine
        spx_5min_with_atr = spx_5min_with_atr.rename(columns={
            "Open": "open", "High": "high", "Low": "low",
            "Close": "close", "Volume": "volume"
        })
        spx_5min_atr = pl.from_pandas(spx_5min_with_atr)
    else:
        spx_5min_atr = spx_5min

    # Ensure data is sorted
    vix_5min    = vix_5min.sort("timestamp")
    vix_1min    = vix_1min.sort("timestamp")
    spx_5min_atr = spx_5min_atr.sort("timestamp")
    spx_1min    = spx_1min.sort("timestamp")

    # ── Trade-window gating ───────────────────────────────────────────────────
    # Entries are only allowed inside the configured date range AND no earlier
    # than the first 1-min bar available. IB returns at most ~55 days of 1-min
    # data. If the config window is wider, the early portion has NO 1-min exit
    # bars, so any trade entered there can never exit normally — producing
    # fabricated P&L. Pinning trade_start to the 1-min floor eliminates this.
    try:
        trade_start = datetime.strptime(config.data_start_date, "%Y-%m-%d").replace(tzinfo=UTC)
    except Exception:
        trade_start = None
    try:
        trade_end = (
            datetime.strptime(config.data_end_date, "%Y-%m-%d") + timedelta(days=1)
        ).replace(tzinfo=UTC)
    except Exception:
        trade_end = None

    # Pin trade_start to first available 1-min bar so every entry has exit data.
    if len(vix_1min) > 0:
        onemin_floor = vix_1min["timestamp"].min()
        if isinstance(onemin_floor, datetime):
            if onemin_floor.tzinfo is None:
                onemin_floor = onemin_floor.replace(tzinfo=UTC)
        else:
            onemin_floor = None
        if onemin_floor is not None and (trade_start is None or onemin_floor > trade_start):
            print(
                f"[INFO] trade_start clamped from {trade_start.date() if trade_start else 'None'} "
                f"to {onemin_floor.date()} (first available 1-min bar)"
            )
            trade_start = onemin_floor

    # Per-position last-checked timestamp (Bug 4 fix: prevents 1-min double-counting)
    pos_last_checked: dict = {}
    # Track whether SPX was already below the Chandelier stop when a PUT was opened.
    # If yes, the Chandelier gate is suppressed for that position — the condition was
    # pre-existing, not a new breakdown triggered after entry.
    chandelier_below_at_entry: dict = {}

    # Microstructure proxy handler — computes SPX OHLCV-based FeatureVectors
    ms_handler = BacktestHandler()

    # ───────────────────────────────────────────────────────────────────────────
    # Main Simulation Loop (5-minute granularity for signals)
    # ───────────────────────────────────────────────────────────────────────────

    for i in range(len(vix_5min)):
        ts = vix_5min[i, "timestamp"]
        vix_spot = vix_5min[i, "close"]
        # Real VVIX/VIX3M from data_loaders join; fallback if columns absent
        vvix = float(vix_5min[i, "vvix"]) if "vvix" in vix_5min.columns else vix_spot * 4.5
        vix3m_val = float(vix_5min[i, "vix3m"]) if "vix3m" in vix_5min.columns else vix_spot * 1.05

        spy_rows = spx_5min_atr.filter(pl.col("timestamp") <= ts).sort("timestamp", descending=True)
        spy = spy_rows[0, "close"] if len(spy_rows) > 0 else 0.0

        # VIX options price off VIX spot. Use 1.05x as a synthetic contango
        # signal for the regime classifier (no VX futures data available).
        vx_synthetic = vix_spot * 1.05

        # Update snapshot
        snapshot.update(vix_spot, vvix, vx_synthetic, spy, ts)

        # Skip if buffer not warm
        if len(snapshot.vix_buffer) < config.vix_params.bb_period:
            continue

        # ── Regime classification — dynamic BB band width ────────────────────
        # Scales the config multiplier by a regime-aware factor rather than
        # replacing it outright. This preserves the grid-search parameter so
        # different bb_std_multiplier values actually produce different results.
        # e.g. config=1.5 in STRESS regime → 1.5 * (2.7/2.0) = 2.025
        if len(snapshot.vix_buffer) >= 5:
            regime, dyn_multiplier = regime_clf.classify(snapshot)
            if regime != current_regime:
                current_regime = regime
            # Scale factor relative to the baseline RISK_ON multiplier (2.0)
            _baseline_multiplier = 2.0
            _regime_scale = dyn_multiplier / _baseline_multiplier
            snapshot.bb_std_multiplier = config.vix_params.bb_std_multiplier * _regime_scale

        # ───────────────────────────────────────────────────────────────────────
        # CHECK ENTRY SIGNALS (5-min bar)
        # ───────────────────────────────────────────────────────────────────────

        # Use the live (regime-adjusted) multiplier — matches what bb_upper/bb_lower return
        box_state = snapshot.get_box_state(snapshot.bb_std_multiplier)
        should_enter = False
        entry_side = None
        entry_reason = None

        if (
            box_state == "above_upper"
            and len(tracker.open_positions) < config.vix_params.max_concurrent_positions
        ):
            should_enter = True
            entry_side = "PUT"
            entry_reason = "above_upper"

        elif (
            box_state == "below_lower"
            and len(tracker.open_positions) < config.vix_params.max_concurrent_positions
        ):
            should_enter = True
            entry_side = "CALL"
            entry_reason = "below_lower"

        # Bug 1 fix: only enter within the configured date window
        ts_utc = ts if getattr(ts, "tzinfo", None) else ts.replace(tzinfo=UTC)
        in_window = (trade_start is None or ts_utc >= trade_start) and (
            trade_end is None or ts_utc < trade_end
        )
        if not in_window:
            should_enter = False

        # Gate: session filter — restrict entries to configured trading window
        if should_enter and config.vix_params.session_filter != "all":
            ts_et_entry = timestamp_to_et(ts_utc)
            t = ts_et_entry.time()
            if config.vix_params.session_filter == "london":
                if not (dtime(3, 0) <= t < dtime(9, 15)):
                    should_enter = False
            elif config.vix_params.session_filter == "rth":
                if not (dtime(9, 30) <= t < dtime(15, 55)):
                    should_enter = False
            elif config.vix_params.session_filter == "eth":
                if dtime(9, 30) <= t < dtime(15, 55):
                    should_enter = False

        # Gate: explosive vol-of-vol regime — don't fade VIX when VVIX is extreme
        if should_enter and vvix > config.vix_params.max_vvix:
            should_enter = False

        # Gate: term structure backwardation — crisis regime, mean-reversion unreliable
        if should_enter and vix_spot > 0:
            term_slope = (vix3m_val - vix_spot) / vix_spot
            if term_slope < config.vix_params.min_term_structure_slope:
                should_enter = False

        if should_enter and entry_side:
            # Strike rounded from VIX spot (VIX options price off VIX spot, not VX futures)
            strike = round(vix_spot, 0)
            expiry = get_next_vix_expiry(ts)
            entry_premium = estimate_premium(entry_side, vix_spot, strike, get_dte(ts, expiry), vvix)

            # Skip near-worthless options — extreme gamma noise and unreliable pricing
            if entry_premium < config.vix_params.min_entry_premium:
                should_enter = False

        # Microstructure gate — proxy metrics from recent SPX OHLCV bars.
        # Bypassed in crisis regime (VVIX > threshold): SPX microstructure
        # signals invert during crises — VIX reverts from exhaustion, not
        # from SPX recovery, so the proxy adds noise instead of signal.
        if should_enter and entry_side and config.ms_params.enabled:
            if vvix <= config.ms_params.crisis_vvix_threshold:
                fv = ms_handler.compute_features(
                    spx_5min_atr[:i + 1], config.ms_params.lookback_bars
                )
                ms_ok, _ms_reason = StrategyBrain.check_entry(fv, entry_side, config.ms_params)
                if not ms_ok:
                    should_enter = False

        if should_enter and entry_side:
            tracker.enter(
                side=entry_side,
                strike=strike,
                expiry=expiry,
                entry_time=ts,
                entry_vix=vix_spot,
                entry_zscore=snapshot.vix_zscore,
                entry_premium=entry_premium,
                reason=f"{entry_reason} [regime={current_regime.value} bb={snapshot.bb_std_multiplier:.1f}σ]",
            )

            # For PUT entries: snapshot the Chandelier state at entry.
            # If SPX is already below the trailing stop, the condition is pre-existing
            # (VIX is elevated because the market was already stressed), so the Chandelier
            # gate is suppressed for this position — it should only fire on NEW breakdowns.
            if entry_side == "PUT" and config.chandelier_params.use_chandelier:
                new_pos_id = id(tracker.open_positions[-1])
                ts_rows = spx_5min_atr.filter(pl.col("timestamp") <= ts).sort("timestamp", descending=True)
                if len(ts_rows) > 0 and "Trailing_Stop" in ts_rows.columns:
                    spx_at_entry = ts_rows[0, "close"]
                    stop_at_entry = ts_rows[0, "Trailing_Stop"]
                    if spx_at_entry is not None and stop_at_entry is not None:
                        chandelier_below_at_entry[new_pos_id] = (spx_at_entry < stop_at_entry)
                    else:
                        chandelier_below_at_entry[new_pos_id] = False
                else:
                    chandelier_below_at_entry[new_pos_id] = False

        # ───────────────────────────────────────────────────────────────────────
        # CHECK EXIT SIGNALS (1-minute bars after entry)
        # ───────────────────────────────────────────────────────────────────────

        positions_to_exit = []

        for pos_idx, pos in enumerate(tracker.open_positions):
            # Bug 4 fix: only process NEW 1-min bars since last check
            # (prevents re-processing bars already evaluated in prior 5-min iterations)
            pos_id = id(pos)
            last_checked = pos_last_checked.get(pos_id, pos.entry_time)
            vix_1min_after = vix_1min.filter(
                (pl.col("timestamp") > last_checked)
                & (pl.col("timestamp") <= ts)
            ).sort("timestamp")

            if len(vix_1min_after) == 0:
                continue

            exited_this_iter = False

            # Process each 1-min bar for exit evaluation
            for j in range(len(vix_1min_after)):
                ts_1min = vix_1min_after[j, "timestamp"]
                vix_1m  = vix_1min_after[j, "close"]
                vvix_1m = vvix  # use last 5-min VVIX; no 1-min VVIX data available
                dte = get_dte(ts_1min, pos.expiry)
                exit_premium = estimate_premium(pos.side, vix_1m, pos.strike, dte, vvix_1m)
                tracker.update_peak_pnl(pos_idx, vix_1m, exit_premium)
                ts_et = timestamp_to_et(ts_1min)

                # Gate A: EOD — absolute, evaluated before all other gates
                flatten_time = dtime(config.vix_params.flatten_hh, config.vix_params.flatten_mm)
                if ts_et.time() >= flatten_time:
                    reason = ExitReason.EOD_ITM if (exit_premium - pos.entry_premium) >= 0 else ExitReason.EOD
                    positions_to_exit.append((pos_idx, ts_1min, vix_1m, exit_premium, reason))
                    exited_this_iter = True
                    break

                # Update inside_box_ticks unconditionally so the counter always builds,
                # regardless of which other gates fire on this bar.
                if pos.side == "PUT":
                    exit_zone = snapshot.get_exit_zone_high(config.vix_params.exit_band_tol)
                    if vix_1m <= exit_zone:
                        pos.inside_box_ticks += 1
                    else:
                        pos.inside_box_ticks = 0
                elif pos.side == "CALL":
                    exit_zone = snapshot.get_exit_zone_low(config.vix_params.exit_band_tol)
                    if vix_1m >= exit_zone:
                        pos.inside_box_ticks += 1
                    else:
                        pos.inside_box_ticks = 0

                # When mean-revert is building (ticks > 0), suppress the defensive exits
                # (D and E) so they can't cut the position before mean-revert completes.
                # Gate C (stop-loss) always runs — hard capital protection floor.
                grace_bars = config.vix_params.mean_revert_grace_bars
                suppress_defensive = grace_bars > 0 and 0 < pos.inside_box_ticks < grace_bars

                # Evaluate all gates B-E simultaneously; collect every gate that fires.
                fired: list[tuple] = []

                # Gate B: Mean revert
                req_ticks = config.get_revert_ticks(ts_et.hour, ts_et.minute)
                if pos.inside_box_ticks >= req_ticks:
                    fired.append((ExitReason.MEAN_REVERT, exit_premium))

                # Gate C: Stop loss — always evaluated
                if pos.entry_premium > 0 and (exit_premium - pos.entry_premium) / pos.entry_premium < config.vix_params.stop_loss_pct:
                    fired.append((ExitReason.STOP_LOSS, exit_premium))

                # Gate D: Peak give-back — suppressed when mean-revert is building
                if not suppress_defensive and pos.peak_pnl > 0:
                    give_back_threshold = pos.peak_pnl * (1 - config.vix_params.peak_give_back_frac)
                    current_pnl = (exit_premium - pos.entry_premium) * 100
                    if current_pnl < give_back_threshold:
                        fired.append((ExitReason.PEAK_GIVEBACK, exit_premium))

                # Gate E: Chandelier — PUT positions only, suppressed when mean-revert is building.
                # A falling SPX contradicts a PUT thesis (VIX revert down) but confirms a CALL
                # thesis, so calls are exempt. Also suppressed if SPX was already below the stop
                # when the PUT was opened — only fires on NEW breakdowns after entry.
                _chandelier_pre_existing = chandelier_below_at_entry.get(pos_id, False)
                if not suppress_defensive and config.chandelier_params.use_chandelier and pos.side == "PUT" and not _chandelier_pre_existing:
                    spx_1m_rows = spx_1min.filter(pl.col("timestamp") <= ts_1min).sort("timestamp", descending=True)
                    if len(spx_1m_rows) > 0:
                        spx_close = spx_1m_rows[0, "close"]
                        trailing_stop_rows = spx_5min_atr.filter(
                            pl.col("timestamp") <= ts_1min
                        ).sort("timestamp", descending=True)
                        if len(trailing_stop_rows) > 0 and "Trailing_Stop" in trailing_stop_rows.columns:
                            trailing_stop = trailing_stop_rows[0, "Trailing_Stop"]
                            if spx_close is not None and trailing_stop is not None and spx_close < trailing_stop:
                                fired.append((ExitReason.CHANDELIER, exit_premium))

                if fired:
                    # Multiple gates can fire on the same bar — pick the best.
                    # Priority: mean-revert is the primary strategy signal; chandelier is last resort.
                    gate_priority = {
                        ExitReason.MEAN_REVERT: 4,
                        ExitReason.PEAK_GIVEBACK: 3,
                        ExitReason.STOP_LOSS: 2,
                        ExitReason.CHANDELIER: 1,
                    }
                    best_reason, best_premium = max(fired, key=lambda x: gate_priority.get(x[0], 0))
                    positions_to_exit.append((pos_idx, ts_1min, vix_1m, best_premium, best_reason))
                    exited_this_iter = True
                    break

            # Bug 4 fix: advance the watermark so next 5-min iteration skips already-processed bars
            if not exited_this_iter and len(vix_1min_after) > 0:
                pos_last_checked[pos_id] = vix_1min_after[-1, "timestamp"]

        # Execute exits (in reverse order to preserve indices)
        for pos_idx, exit_time, exit_vix, exit_premium, exit_reason in reversed(sorted(set(positions_to_exit), key=lambda x: x[0])):
            if pos_idx < len(tracker.open_positions):
                tracker.exit(pos_idx, exit_time, exit_vix, exit_premium, str(exit_reason))

    # ─────────────────────────────────────────────────────────────────────────
    # Close any remaining open positions at end of data
    # ─────────────────────────────────────────────────────────────────────────

    final_ts = vix_1min[-1, "timestamp"] if len(vix_1min) > 0 else vix_5min[-1, "timestamp"]
    final_vix = vix_1min[-1, "close"] if len(vix_1min) > 0 else vix_5min[-1, "close"]

    while len(tracker.open_positions) > 0:
        pos = tracker.open_positions[0]
        dte = get_dte(final_ts, pos.expiry)
        final_vvix = float(vix_5min[-1, "vvix"]) if "vvix" in vix_5min.columns else final_vix * 4.5
        final_premium = estimate_premium(pos.side, final_vix, pos.strike, dte, final_vvix)
        tracker.exit(0, final_ts, final_vix, final_premium, ExitReason.BACKTEST_END)

    # ─────────────────────────────────────────────────────────────────────────
    # Generate Results
    # ─────────────────────────────────────────────────────────────────────────

    summary = tracker.summary()
    snapshot_final = tracker.snapshot(final_ts)

    return {
        "config": config.to_dict(),
        "trades": [asdict(t) for t in tracker.closed_trades],
        "metrics": {
            "total_trades": summary["total_trades"],
            "win_rate_pct": summary["win_rate_pct"],
            "total_pnl": summary["total_pnl"],
            "final_equity": summary["final_equity"],
            "avg_trade_pnl": summary["avg_trade_pnl"],
            "max_win": summary["max_win"],
            "max_loss": summary["max_loss"],
            "profit_factor": summary["profit_factor"],
            "avg_hold_seconds": summary["avg_hold_seconds"],
        },
        "summary": {
            "starting_cash": config.starting_cash,
            "final_equity": snapshot_final.equity,
            "total_pnl": snapshot_final.total_pnl,
            "return_pct": (snapshot_final.equity - config.starting_cash) / config.starting_cash * 100 if config.starting_cash > 0 else 0,
        }
    }


if __name__ == "__main__":
    # Example usage (requires data to be loaded)
    print("Backtest engine ready. Call run_backtest() with loaded data.")
