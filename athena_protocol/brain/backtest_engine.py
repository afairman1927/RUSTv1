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
from datetime import datetime, time as dtime
from collections import deque
from dataclasses import asdict
from typing import Optional, List, Tuple, Dict

import polars as pl
from zoneinfo import ZoneInfo

from backtest_config import BacktestConfig, VixMeanRevertParams
from position_tracker import PositionTracker, VixTrade, ExitReason
from athena_vol_signals import AthenaVolatilityEngine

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

    def __init__(self, buffer_len: int = 60):
        """Initialize with empty rolling buffer."""
        self.vix_buffer = deque(maxlen=buffer_len)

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
        """Upper Bollinger band."""
        return self.vix_mean + 2.0 * self.vix_stdev

    @property
    def bb_lower(self) -> float:
        """Lower Bollinger band."""
        return max(0.0, self.vix_mean - 2.0 * self.vix_stdev)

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
# Main Backtest Engine
# ─────────────────────────────────────────────────────────────────────────────


def run_backtest(
    config: BacktestConfig,
    vix_5min: pl.DataFrame,
    vix_1min: pl.DataFrame,
    vx_5min: pl.DataFrame,
    vx_1min: pl.DataFrame,
    spx_5min: pl.DataFrame,
    spx_1min: pl.DataFrame,
) -> Dict:
    """
    Run a complete VIX mean-reversion backtest.

    Processes mixed-granularity data:
      - 5-min bars: Generate signals (Bollinger entry)
      - 1-min bars: Evaluate exits (mean-revert, stops, Chandelier)

    Args:
        config: BacktestConfig with all parameters
        vix_5min, vix_1min: VIX historical data (5-min and 1-min granularity)
        vx_5min, vx_1min: VX futures historical data
        spx_5min, spx_1min: SPX historical data (for ATR)

    Returns:
        Dictionary with:
          - "config": Config used
          - "trades": List of completed VixTrade objects (as dicts)
          - "metrics": Performance metrics (win rate, profit factor, etc.)
          - "summary": Summary statistics
    """

    # Initialize
    snapshot = VolSnapshot(buffer_len=config.vix_params.vix_buffer_len)
    tracker = PositionTracker(
        config.starting_cash, config.commission_per_contract
    )
    vol_engine = AthenaVolatilityEngine(
        config.chandelier_params.atr_period, config.chandelier_params.atr_multiplier
    )

    # Compute ATR once (expensive operation)
    if config.chandelier_params.use_chandelier:
        spx_5min_with_atr = vol_engine.add_chandelier_exit(spx_5min.to_pandas())
        spx_5min_atr = pl.from_pandas(spx_5min_with_atr)
    else:
        spx_5min_atr = spx_5min

    # Ensure data is sorted
    vix_5min = vix_5min.sort("timestamp")
    vix_1min = vix_1min.sort("timestamp")
    vx_5min = vx_5min.sort("timestamp")
    vx_1min = vx_1min.sort("timestamp")
    spx_5min_atr = spx_5min_atr.sort("timestamp")
    spx_1min = spx_1min.sort("timestamp")

    # ───────────────────────────────────────────────────────────────────────────
    # Main Simulation Loop (5-minute granularity for signals)
    # ───────────────────────────────────────────────────────────────────────────

    for i in range(len(vix_5min)):
        ts = vix_5min[i, "timestamp"]
        vix_spot = vix_5min[i, "close"]
        vvix = vix_5min[i, "close"] * 0.6  # Estimate if not available

        # Find corresponding VX and SPX values
        vx_rows = vx_5min.filter(pl.col("timestamp") <= ts).sort("timestamp", descending=True)
        vx_front = vx_rows[0, "close"] if len(vx_rows) > 0 else vix_spot

        spy_rows = spx_5min_atr.filter(pl.col("timestamp") <= ts).sort("timestamp", descending=True)
        spy = spy_rows[0, "close"] if len(spy_rows) > 0 else 0.0

        # Update snapshot
        snapshot.update(vix_spot, vvix, vx_front, spy, ts)

        # Skip if buffer not warm
        if len(snapshot.vix_buffer) < config.vix_params.bb_period:
            continue

        # ───────────────────────────────────────────────────────────────────────
        # CHECK ENTRY SIGNALS (5-min bar)
        # ───────────────────────────────────────────────────────────────────────

        box_state = snapshot.get_box_state(config.vix_params.bb_std_multiplier)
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

        if should_enter and entry_side:
            # For simplicity, use ATM strike relative to VX_front
            strike = round(vx_front, 0)
            expiry = "20260501"  # Simplified; in production, find actual nearest expiry
            entry_premium = estimate_premium(entry_side, vx_front, strike, get_dte(ts, expiry), vvix)

            tracker.enter(
                side=entry_side,
                strike=strike,
                expiry=expiry,
                entry_time=ts,
                entry_vix=vix_spot,
                entry_zscore=snapshot.vix_zscore,
                entry_premium=entry_premium,
                reason=entry_reason,
            )

        # ───────────────────────────────────────────────────────────────────────
        # CHECK EXIT SIGNALS (1-minute bars after entry)
        # ───────────────────────────────────────────────────────────────────────

        positions_to_exit = []

        for pos_idx, pos in enumerate(tracker.open_positions):
            # Find 1-min bars after entry
            vix_1min_after = vix_1min.filter(
                (pl.col("timestamp") > pos.entry_time)
                & (pl.col("timestamp") <= ts)
            ).sort("timestamp")

            if len(vix_1min_after) == 0:
                continue

            # Process each 1-min bar for exit evaluation
            for j in range(len(vix_1min_after)):
                ts_1min = vix_1min_after[j, "timestamp"]
                vix_1m = vix_1min_after[j, "close"]

                # Find corresponding VX and SPX values
                vx_1m_rows = vx_1min.filter(pl.col("timestamp") <= ts_1min).sort("timestamp", descending=True)
                vx_1m = vx_1m_rows[0, "close"] if len(vx_1m_rows) > 0 else vx_front

                dte = get_dte(ts_1min, pos.expiry)
                exit_premium = estimate_premium(pos.side, vx_1m, pos.strike, dte, vvix)

                # Update peak P&L
                tracker.update_peak_pnl(pos_idx, vix_1m, exit_premium)

                # Gate A: EOD flatten (9:13 AM ET)
                ts_et = timestamp_to_et(ts_1min)
                if ts_et.hour == config.vix_params.flatten_hh and ts_et.minute >= config.vix_params.flatten_mm:
                    if (exit_premium - pos.entry_premium) >= 0:
                        # ITM: hold to expiration
                        positions_to_exit.append((pos_idx, ts_1min, vix_1m, exit_premium, ExitReason.EOD_ITM))
                    else:
                        # OTM: close immediately
                        positions_to_exit.append((pos_idx, ts_1min, vix_1m, exit_premium, ExitReason.EOD))
                    break

                # Gate B: Mean reversion (inside_box_ticks logic)
                if pos.side == "PUT":
                    exit_zone = snapshot.get_exit_zone_high(config.vix_params.exit_band_tol)
                    if vix_1m <= exit_zone:
                        pos.inside_box_ticks += 1
                    else:
                        pos.inside_box_ticks = 0

                    req_ticks = config.vix_params.get_revert_ticks(ts_et.hour, ts_et.minute)
                    if pos.inside_box_ticks >= req_ticks:
                        positions_to_exit.append((pos_idx, ts_1min, vix_1m, exit_premium, ExitReason.MEAN_REVERT))
                        break

                elif pos.side == "CALL":
                    exit_zone = snapshot.get_exit_zone_low(config.vix_params.exit_band_tol)
                    if vix_1m >= exit_zone:
                        pos.inside_box_ticks += 1
                    else:
                        pos.inside_box_ticks = 0

                    req_ticks = config.vix_params.get_revert_ticks(ts_et.hour, ts_et.minute)
                    if pos.inside_box_ticks >= req_ticks:
                        positions_to_exit.append((pos_idx, ts_1min, vix_1m, exit_premium, ExitReason.MEAN_REVERT))
                        break

                # Gate C: Stop loss (-40% premium decay)
                if (exit_premium - pos.entry_premium) / pos.entry_premium < config.vix_params.stop_loss_pct:
                    positions_to_exit.append((pos_idx, ts_1min, vix_1m, exit_premium, ExitReason.STOP_LOSS))
                    break

                # Gate D: Peak give-back guard
                if pos.peak_pnl > 0:
                    give_back_threshold = pos.peak_pnl * (1 - config.vix_params.peak_give_back_frac)
                    current_pnl = (exit_premium - pos.entry_premium) * 100
                    if current_pnl < give_back_threshold:
                        positions_to_exit.append((pos_idx, ts_1min, vix_1m, exit_premium, ExitReason.PEAK_GIVEBACK))
                        break

                # NEW: Gate E: Chandelier exit (ATR trailing stop)
                if config.chandelier_params.use_chandelier:
                    # Check if SPX price crossed below trailing stop
                    spx_1m_rows = spx_1min.filter(pl.col("timestamp") <= ts_1min).sort("timestamp", descending=True)
                    if len(spx_1m_rows) > 0:
                        spx_close = spx_1m_rows[0, "close"]
                        # Find trailing stop from ATR calculation
                        trailing_stop_rows = spx_5min_atr.filter(
                            pl.col("timestamp") <= ts_1min
                        ).sort("timestamp", descending=True)
                        if len(trailing_stop_rows) > 0 and "Trailing_Stop" in trailing_stop_rows.columns:
                            trailing_stop = trailing_stop_rows[0, "Trailing_Stop"]
                            if spx_close < trailing_stop:
                                positions_to_exit.append((pos_idx, ts_1min, vix_1m, exit_premium, ExitReason.CHANDELIER))
                                break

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
        final_premium = estimate_premium(pos.side, vx_front, pos.strike, dte, vvix)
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
