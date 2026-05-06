"""
Athena Sector Breath Trader — SECONDARY brain (runs in parallel with VIX brain)
═══════════════════════════════════════════════════════════════════════════════
Co-active alongside vix_mean_revert_brain.py (PRIMARY, mean-reversion on VIX
options). Both brains launch from start_athena.bat with distinct IB clientIds:
  - Sector brain: clientId=126 (this file)
  - VIX brain:    clientId=127 (vix_mean_revert_brain.py)
Both push UDP signals to port 5007; the executor distinguishes by contract symbol.

Strategy: Scans a universe of NON-leveraged, NON-inverse, NON-futures ETFs
for intraday volatility, ranks by rotation-aware composite (signed move vs SPY,
RVOL, imbalance, 14d ATR), then trades options on the hottest rotational movers.

BANNED: Anything leveraged, inverse, futures-based, options-income,
        or buffer/defined-outcome. No VIXY, SOXS, TQQQ, USO, etc.

Tooling note — ATR (daily 14-period) lives on each TickerSnapshot and is
attached to every option dict as `underlying_atr`. ATR is a SECTOR-strategy
sizing tool — used here for setting directional option targets/stops. It is
NOT relevant to the VIX brain's mean-reversion logic and should not be
imported from this file by vix_mean_revert_brain.py.
"""

import asyncio, json, math, os, socket, sys, time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, date
from typing import Optional, Dict, List, Tuple

_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)

from dotenv import load_dotenv
from ib_insync import IB, Stock, Option, Index, Contract, util

util.patchAsyncio()

_orig_wait_for = asyncio.wait_for
async def _safe_wait_for(fut, timeout):
    try: return await _orig_wait_for(fut, timeout)
    except RuntimeError as e:
        if "Timeout should be used inside a task" in str(e): return await fut
        raise
asyncio.wait_for = _safe_wait_for
load_dotenv()

# ── Connection ────────────────────────────────────────────────────
IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = 126

# ── UDP Signal Bus ────────────────────────────────────────────────
UDP_RUST_PORT = 5007
UDP_IP        = os.getenv("ATHENA_UDP_IP", "127.0.0.1")

# ── COMPLIANT ETF Universe ────────────────────────────────────────
# Every single one of these holds actual shares/bonds/metals.
# Zero leverage, zero inverse, zero futures exposure.

SECTOR_ETFS = {
    "Tech":        ["XLK"],
    "Energy":      ["XLE"],
    "Financials":  ["XLF"],
    "Healthcare":  ["XLV"],
    "Industrials": ["XLI"],
    "Staples":     ["XLP"],
    "Discretion":  ["XLY"],
    "Materials":   ["XLB"],
    "RealEstate":  ["XLRE", "VNQ", "IYR"],
    "Utilities":   ["XLU"],
    "Comms":       ["XLC"],
}

BROAD_MARKET_ETFS = ["SPY", "QQQ", "IVV", "VTI"]
BOND_ETFS         = ["TLT", "IEF", "SHY", "HYG", "LQD", "AGG"]
METALS_ETFS       = ["GLD", "SLV", "IAU"]
INTL_ETFS         = ["VXUS", "VWO"]
DIVIDEND_ETFS     = ["SCHD", "VTV"]

# Flatten everything into one scan universe
ALL_ETFS: List[str] = []
for etfs in SECTOR_ETFS.values():
    ALL_ETFS.extend(etfs)
ALL_ETFS.extend(BROAD_MARKET_ETFS + BOND_ETFS + METALS_ETFS + INTL_ETFS + DIVIDEND_ETFS)
ALL_ETFS = list(dict.fromkeys(ALL_ETFS))  # dedupe, preserve order

# ── Strategy Params ───────────────────────────────────────────────
SCAN_INTERVAL_SEC       = 30      # re-rank volatility every 30s
FOCUS_UPDATE_SEC        = 180     # freeze focus list for 3 minutes
TOP_N_TO_TRADE          = 5       # trade options on top 5 movers
OPTION_EXPIRY_DAYS_MIN  = 0       # include 0DTE
OPTION_EXPIRY_DAYS_MAX  = 7       # prefer short-dated for breath trading
STRIKE_OTM_PCT          = 0.02    # tighter for 0DTE
MAX_OPTION_PRICE        = 5.00
MIN_OPTION_PRICE        = 0.03    # 0DTE can be cheap
MAX_CONCURRENT_POS      = 8
EXIT_STOP_LOSS_PCT      = -0.25
EXIT_MAX_HOLD_MIN       = 60
EOD_FLATTEN_TIME        = "15:45"
COOLDOWN_SEC            = 60      # per-ticker cooldown for NEW entries
MIN_INTRADAY_MOVE_PCT   = 0.002   # Relaxed to 0.2% to ensure we see hot sectors on slow days
MIN_CONFIRMATIONS       = 3       
MIN_RVOL_FOR_ENTRY      = 1.8     # Tightened to 1.8x (was 1.2x) to filter out retail noise

# --- DATABENTO OVERRIDE ---
if os.getenv("DATA_MODE") == "DATABENTO_SMOKE":
    MIN_CONFIRMATIONS = 2  # Relax gates: Replay L2/Trade Density data is usually sparse
    print("[INIT] DATABENTO SMOKE MODE: Confirmation gates relaxed to 2.")

# ── Breath Flip Rules ─────────────────────────────────────────
BREATH_FLIP_CONFIRM_SEC = 180     # sells must outdo buys for 3 min before flipping
BREATH_SAMPLE_SEC       = 10      # sample L2 pressure every 10 seconds
BREATH_WINDOW_SAMPLES   = 18      # 3 minutes of samples at 10s intervals

# ── Ladder-Up Rules ───────────────────────────────────────────────
LADDER_COOLDOWN_SEC     = 300     # 5 minutes between add-ons
LADDER_MAX_QTY          = 3       # max 3 contracts per position (1 initial + 2 adds)
LADDER_MIN_PNL_PCT      = 0.05    # must be at least +5% profitable to ladder
LADDER_MIN_VOL_SCORE    = 0.005   # underlying must still be volatile

# ── Conviction / Stop Rules ───────────────────────────────────────
# Conviction score is computed at entry from spread quality + vol rank + OTM.
# >= 0.75 = high conviction: we believe in the move, tolerate deeper drawdown.
HIGH_CONVICTION_THRESHOLD   = 0.75
EXIT_STOP_LOSS_NORMAL        = -0.25   # -25% for normal trades
EXIT_STOP_LOSS_HIGH_CONV     = -0.60   # -60% for high-conviction trades

# ── RVOL Trailing Stop Table ──────────────────────────────────────
RVOL_WINDOW_SAMPLES      = 10     # ~10 minutes of samples at 60s scan interval
RVOL_BASELINE_PERIODS    = 20     # samples to build the baseline avg vol rate
# Trail widths by RVOL trend state:
TRAIL_RVOL_ACCELERATING_STRONG = -0.22   # RVOL > 2x and still growing
TRAIL_RVOL_ACCELERATING        = -0.15   # RVOL > 1.5x, normal carry
TRAIL_RVOL_FLAT                = -0.10   # Neutral — tightening up
TRAIL_RVOL_DECELERATING        = -0.07   # Volume fading, cinch it
TRAIL_RVOL_REVERSING           = -0.04   # Volume reversing, get ready to exit

import pytz
EST = pytz.timezone("US/Eastern")


# ── RVOL Tracker ────────────────────────────────────────────────────

class RvolTracker:
    """
    Tracks cumulative day-volume over time and computes:
      - Current RVOL (vs time-of-day-adjusted baseline)
      - RVOL trend  ('accelerating_strong', 'accelerating', 'flat',
                     'decelerating', 'reversing')
      - Recommended trailing stop width

    Uses two deques:
      `recent`   — last RVOL_WINDOW_SAMPLES readings  (~10 mins)
      `baseline` — first RVOL_BASELINE_PERIODS volume-rate samples
                   taken at market open to anchor the daily average.
    """

    TREND_LABELS = {
        'accelerating_strong': TRAIL_RVOL_ACCELERATING_STRONG,
        'accelerating':        TRAIL_RVOL_ACCELERATING,
        'flat':                TRAIL_RVOL_FLAT,
        'decelerating':        TRAIL_RVOL_DECELERATING,
        'reversing':           TRAIL_RVOL_REVERSING,
    }

    def __init__(self):
        # (timestamp, cumulative_volume) pairs
        self.samples: deque = deque(maxlen=RVOL_BASELINE_PERIODS + RVOL_WINDOW_SAMPLES)
        self.baseline_rate: float = 0.0   # shares/second avg from open
        self._baseline_locked: bool = False
        self.rvol: float = 0.0
        self.trend: str = 'flat'
        self.trail_pct: float = TRAIL_RVOL_FLAT

    def update(self, cum_volume: float):
        """Feed the latest cumulative day volume reading."""
        now = time.time()
        self.samples.append((now, cum_volume))
        self._recompute()

    def _recompute(self):
        if len(self.samples) < 3:
            return

        samples = list(self.samples)
        # ─ Baseline: use oldest half of samples to build avg vol rate ─
        if not self._baseline_locked and len(samples) >= RVOL_BASELINE_PERIODS:
            t0, v0 = samples[0]
            t_mid, v_mid = samples[RVOL_BASELINE_PERIODS // 2]
            elapsed = t_mid - t0
            if elapsed > 0:
                self.baseline_rate = (v_mid - v0) / elapsed  # shares/sec
                if self.baseline_rate > 0:
                    self._baseline_locked = True

        # ─ Recent window: compute current vol rate ─
        window = samples[-RVOL_WINDOW_SAMPLES:]
        t_start, v_start = window[0]
        t_end, v_end     = window[-1]
        elapsed = t_end - t_start
        if elapsed <= 0 or self.baseline_rate <= 0:
            return

        current_rate = (v_end - v_start) / elapsed   # shares/sec
        self.rvol = current_rate / self.baseline_rate

        # ─ Trend: compare first-half vs second-half of recent window ─
        mid = len(window) // 2
        early = window[:mid]
        late  = window[mid:]

        def rate(seg):
            if len(seg) < 2: return 0.0
            dt = seg[-1][0] - seg[0][0]
            dv = seg[-1][1] - seg[0][1]
            return dv / dt if dt > 0 else 0.0

        early_rate = rate(early)
        late_rate  = rate(late)

        if early_rate <= 0:
            accel_ratio = 1.0
        else:
            accel_ratio = late_rate / early_rate  # >1 = accelerating

        # Classify trend
        if self.rvol >= 2.0 and accel_ratio >= 1.05:
            self.trend = 'accelerating_strong'
        elif self.rvol >= 1.5 and accel_ratio >= 0.95:
            self.trend = 'accelerating'
        elif accel_ratio >= 0.85:
            self.trend = 'flat'
        elif accel_ratio >= 0.60:
            self.trend = 'decelerating'
        else:
            self.trend = 'reversing'

        self.trail_pct = self.TREND_LABELS[self.trend]

    def describe(self) -> str:
        return f"RVOL={self.rvol:.2f}x trend={self.trend} trail={abs(self.trail_pct)*100:.0f}%"


# ── Breath Monitor ───────────────────────────────────────────────

class BreathMonitor:
    """
    Tracks rolling L2 book pressure over time to detect breath cycles.
    - Samples book_pressure every BREATH_SAMPLE_SEC
    - If buy > sell pressure for BREATH_WINDOW_SAMPLES: bias = 'long'
    - If sell > buy pressure for BREATH_WINDOW_SAMPLES: bias = 'short'
    - Flip only occurs after sustained reversal (3+ minutes)
    """

    def __init__(self):
        self.samples: deque = deque(maxlen=BREATH_WINDOW_SAMPLES)
        self.bias: str = 'neutral'     # 'long', 'short', 'neutral'
        self.bias_since: float = 0.0   # when current bias started
        self.flip_pending: bool = False
        self.flip_pending_since: float = 0.0

    def sample(self, book_pressure: float):
        """Add a new book pressure reading (-1 to +1)."""
        now = time.time()
        self.samples.append((now, book_pressure))
        self._evaluate(now)

    def _evaluate(self, now: float):
        if len(self.samples) < 3:
            return

        recent = list(self.samples)
        avg_pressure = sum(bp for _, bp in recent) / len(recent)

        # Count how many recent samples agree on direction
        buy_samples = sum(1 for _, bp in recent if bp > 0.05)
        sell_samples = sum(1 for _, bp in recent if bp < -0.05)
        total = len(recent)

        # Determine dominant pressure
        if buy_samples >= total * 0.65:   # 65%+ of samples are buy-dominant
            new_bias = 'long'
        elif sell_samples >= total * 0.65:
            new_bias = 'short'
        else:
            new_bias = 'neutral'

        # Handle flip detection
        if new_bias != self.bias and new_bias != 'neutral':
            # Potential flip detected
            if not self.flip_pending or self._pending_bias != new_bias:
                self.flip_pending = True
                self.flip_pending_since = now
                self._pending_bias = new_bias
            elif now - self.flip_pending_since >= BREATH_FLIP_CONFIRM_SEC:
                # Sustained reversal confirmed
                old_bias = self.bias
                self.bias = new_bias
                self.bias_since = now
                self.flip_pending = False
                print(f"  [BREATH FLIP] {old_bias.upper()} -> {new_bias.upper()} "
                      f"(confirmed after {BREATH_FLIP_CONFIRM_SEC}s, avg_pressure={avg_pressure:+.2f})")
        else:
            # No flip or neutral — clear pending
            self.flip_pending = False

    @property
    def avg_pressure(self) -> float:
        if not self.samples: return 0.0
        return sum(bp for _, bp in self.samples) / len(self.samples)

    @property
    def is_confirmed(self) -> bool:
        """True if we have a confirmed directional bias (not neutral, not pending flip)."""
        return self.bias in ('long', 'short') and not self.flip_pending

    @property
    def side(self) -> Optional[str]:
        if self.bias == 'long': return 'call'
        if self.bias == 'short': return 'put'
        return None

    def describe(self) -> str:
        pending = f" FLIP PENDING->{self._pending_bias}" if self.flip_pending else ""
        hold_sec = time.time() - self.bias_since if self.bias_since else 0
        return (f"bias={self.bias} avg_bp={self.avg_pressure:+.2f} "
                f"samples={len(self.samples)}/{BREATH_WINDOW_SAMPLES} "
                f"hold={hold_sec:.0f}s{pending}")

# ── Data Structures ──────────────────────────────────────────────

@dataclass
class TickerSnapshot:
    symbol: str
    price: float = 0.0
    open_price: float = 0.0
    high: float = 0.0
    low: float = 0.0
    prev_close: float = 0.0
    volume: float = 0.0
    trade_count: int = 0         # RT trade count (tick 293)
    daily_atr: float = 0.0       # 14-day Average True Range (in dollars). Set once at startup.
    imbalance_buy: float = 0.0   # auction buy imbalance (tick 61)
    imbalance_sell: float = 0.0  # auction sell imbalance (tick 62)
    ib_ticker: object = None
    depth_ticker: object = None  # set when reqMktDepth is active
    rvol: RvolTracker = field(default_factory=RvolTracker)

    @property
    def book_pressure(self) -> float:
        """
        Returns -1.0 (max sell pressure) to +1.0 (max buy pressure)
        using top-5 DOM levels. 0.0 when no depth data available.
        """
        t = self.depth_ticker
        if t is None: return 0.0
        bids = getattr(t, 'domBids', []) or []
        asks = getattr(t, 'domAsks', []) or []
        if not bids or not asks: return 0.0
        bid_sz = sum(level.size for level in bids[:5])
        ask_sz = sum(level.size for level in asks[:5])
        total = bid_sz + ask_sz
        if total == 0: return 0.0
        return (bid_sz - ask_sz) / total  # +1 = all bids, -1 = all asks

    @property
    def imbalance_ratio(self) -> float:
        """Order imbalance from auction ticks. + = buy side heavy."""
        total = self.imbalance_buy + self.imbalance_sell
        if total == 0: return 0.0
        return (self.imbalance_buy - self.imbalance_sell) / total

    @property
    def intraday_range_pct(self) -> float:
        if self.low <= 0 or self.high <= 0: return 0.0
        return (self.high - self.low) / self.low

    @property
    def move_from_open_pct(self) -> float:
        if self.open_price <= 0: return 0.0
        return abs(self.price - self.open_price) / self.open_price

    @property
    def signed_move_from_open_pct(self) -> float:
        """Direction-aware move from open. Used by the rotation detector to
        distinguish a sector moving WITH the market (beta) from one moving
        AGAINST it (active rotation, the money trail)."""
        if self.open_price <= 0: return 0.0
        return (self.price - self.open_price) / self.open_price

    @property
    def move_from_close_pct(self) -> float:
        if self.prev_close <= 0: return 0.0
        return abs(self.price - self.prev_close) / self.prev_close

    @property
    def volatility_score(self) -> float:
        """Composite score weighting price move, RVOL, trade density, and DOM alignment."""
        base = self.intraday_range_pct + self.move_from_open_pct + self.move_from_close_pct
        # RVOL amplifier: 2x RVOL = +1% boost, 3x = +1.5% (capped)
        rvol_boost = min(self.rvol.rvol, 3.0) * 0.005
        # Trade density: lots of prints = real institutional participation
        trade_boost = min(self.trade_count / 10000, 1.0) * 0.003  # up to +0.3%
        # DOM alignment: strong book pressure in the direction of the move
        bp = self.book_pressure
        bp_aligned = False
        if self.direction == "rising" and bp > 0.15: bp_aligned = True
        elif self.direction == "falling" and bp < -0.15: bp_aligned = True
        dom_boost = 0.004 if bp_aligned else 0.0
        return base + rvol_boost + trade_boost + dom_boost

    @property
    def direction(self) -> str:
        if self.price > self.open_price * 1.001: return "rising"
        if self.price < self.open_price * 0.999: return "falling"
        return "flat"

    def confirmation_signals(self, side: str) -> dict:
        """
        Check 5 independent confirmation gates and return a dict of
        {signal_name: (passed: bool, detail: str)} for entry quality analysis.
        """
        signals = {}

        # 1. DIRECTION — price clearly moving in our favor
        dir_ok = (side == "call" and self.direction == "rising") or \
                 (side == "put" and self.direction == "falling")
        signals["DIRECTION"] = (dir_ok, f"{self.direction} ({self.move_from_open_pct*100:.2f}% from open)")

        # 2. RVOL — volume is running above average (real participation)
        rvol_ok = self.rvol.rvol >= MIN_RVOL_FOR_ENTRY
        signals["RVOL"] = (rvol_ok, f"{self.rvol.rvol:.2f}x (need {MIN_RVOL_FOR_ENTRY}x)")

        # 3. BOOK PRESSURE — DOM agrees with trade direction
        bp = self.book_pressure
        if side == "call":
            bp_ok = bp > 0.15  # net buy-side in the book (tightened from 0.05)
        else:
            bp_ok = bp < -0.15  # net sell-side in the book (tightened from -0.05)
        signals["DOM"] = (bp_ok, f"pressure={bp:+.2f} ({'BID heavy' if bp > 0 else 'ASK heavy'})")

        # 4. TRADE DENSITY — minimum number of prints (filters illiquid noise)
        td_ok = self.trade_count >= 500
        signals["TRADES"] = (td_ok, f"{self.trade_count:,} prints (need 500+)")

        # 5. IMBALANCE — order flow imbalance aligns with direction
        imb = self.imbalance_ratio
        if side == "call":
            imb_ok = imb > -0.10  # not heavily sell-imbalanced
        else:
            imb_ok = imb < 0.10   # not heavily buy-imbalanced
        signals["IMBALANCE"] = (imb_ok, f"ratio={imb:+.2f}")

        return signals

    def passes_confirmation(self, side: str) -> Tuple[bool, dict]:
        """Returns (passed, signals_dict). Requires MIN_CONFIRMATIONS out of 5."""
        signals = self.confirmation_signals(side)
        passed_count = sum(1 for ok, _ in signals.values() if ok)
        return (passed_count >= MIN_CONFIRMATIONS, signals)

@dataclass
class PositionInfo:
    symbol: str
    ticker: str
    side: str
    entry_price: float
    qty: int
    entry_time: datetime
    contract: Optional[object] = None
    high_water: float = 0.0
    conviction_score: float = 0.0   # 0.0-1.0; computed at entry

    @property
    def cost_basis(self) -> float:
        return self.entry_price * 100 * self.qty

    @property
    def is_high_conviction(self) -> bool:
        return self.conviction_score >= HIGH_CONVICTION_THRESHOLD

    @property
    def stop_loss_pct(self) -> float:
        """High-conviction trades tolerate -60% drawdown; normal is -25%."""
        return EXIT_STOP_LOSS_HIGH_CONV if self.is_high_conviction else EXIT_STOP_LOSS_NORMAL


# ── Main Engine ──────────────────────────────────────────────────

class SectorBreathTrader:
    def __init__(self):
        self.ib = IB()
        self.snapshots: Dict[str, TickerSnapshot] = {}
        self.option_chains: Dict[str, list] = {}  # ticker -> list of option quote dicts
        self.positions: List[PositionInfo] = []
        self.rust_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.trade_count = 0
        self.total_pnl = 0.0
        self.last_signal_time: Dict[str, float] = {}
        self.last_ladder_time: Dict[str, float] = {}  # per-symbol ladder cooldown
        self.hot_tickers: List[str] = []              # current scanner top-N
        self._depth_subscribed: set = set()           # tickers with active DOM feeds
        # ── Decoupled architecture ──
        self.frozen_focus: List[str] = []             # locked focus list (updates every 3min)
        self.last_focus_update: float = 0.0           # timestamp of last focus rotation
        self.breath_monitors: Dict[str, BreathMonitor] = {}  # per-ticker breath tracking

    async def connect(self):
        print(f"[BRAIN] Connecting to IBKR {IB_HOST}:{IB_PORT} (paper)...")
        await self.ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=0)
        self.ib.reqMarketDataType(1)
        print("[BRAIN] Connected to IB Gateway.")

    async def subscribe_universe(self):
        """Subscribe to real-time quotes for the entire compliant ETF universe."""
        print(f"[BRAIN] Subscribing to {len(ALL_ETFS)} compliant ETFs...")
        for sym in ALL_ETFS:
            try:
                stock = Stock(sym, "SMART", "USD")
                qualified = await self.ib.qualifyContractsAsync(stock)
                if not qualified:
                    print(f"  [SKIP] {sym} — could not qualify")
                    continue
                # Generic tick list:
                #   225 = Auction Values   (populates t.auctionImbalance / auctionPrice / auctionVolume
                #                           during 9:28-9:30 ET open and 3:50-4:00 ET close auctions)
                #   61  = Reg Imbalance    (populates t.regulatoryImbalance — primary-exchange auction)
                #   233 = RT Volume        (last trade time/price/size, VWAP)
                #   293 = RT Trade Count   (cumulative trade count, drives breath sampler)
                #   236 = Shortable        (1=avail / 2=hard / 3=easy)
                # NOTE: 225 must be present or t.auctionImbalance stays None even with the
                #       NYSE Imbalance subscription active. Previously this list had only 61/62
                #       which populates a different field — that's why imbalance never showed.
                RICH_TICKS = "225,61,233,293,236"
                t = self.ib.reqMktData(stock, RICH_TICKS, False, False)
                self.snapshots[sym] = TickerSnapshot(symbol=sym, ib_ticker=t)
                await asyncio.sleep(0.05)
            except Exception as e:
                print(f"  [SKIP] {sym} — {e}")
        print(f"[BRAIN] Subscribed to {len(self.snapshots)} ETFs.")
        # Let initial quotes settle
        await asyncio.sleep(3.0)
        self.refresh_snapshots()
        # Compute 14-day ATR for the entire universe in parallel (one-shot at startup).
        # This gives every snapshot a $/day move budget that option-sizing logic can use.
        print(f"[BRAIN] Computing 14-day ATR for {len(self.snapshots)} tickers...")
        await asyncio.gather(*[
            self.compute_daily_atr(sym) for sym in list(self.snapshots.keys())
        ])
        atr_ok = sum(1 for s in self.snapshots.values() if s.daily_atr > 0)
        print(f"[BRAIN] ATR resolved for {atr_ok}/{len(self.snapshots)} tickers.")

    async def compute_daily_atr(self, sym: str, period: int = 14):
        """Fetch period+1 daily bars, compute classic Wilder ATR, store on snap.

        Skipped silently if IB isn't connected (e.g. DATABENTO_SMOKE mode).
        """
        snap = self.snapshots.get(sym)
        if not snap or not self.ib.isConnected():
            return
        try:
            stock = Stock(sym, "SMART", "USD")
            qualified = await self.ib.qualifyContractsAsync(stock)
            if not qualified:
                return
            bars = await self.ib.reqHistoricalDataAsync(
                qualified[0],
                endDateTime="",
                durationStr=f"{period + 5} D",  # buffer for weekends/holidays
                barSizeSetting="1 day",
                whatToShow="TRADES",
                useRTH=True,
                formatDate=1,
            )
            if len(bars) < period + 1:
                return
            true_ranges = []
            for i in range(1, len(bars)):
                hi, lo, prev_close = bars[i].high, bars[i].low, bars[i - 1].close
                true_ranges.append(max(hi - lo, abs(hi - prev_close), abs(lo - prev_close)))
            if len(true_ranges) >= period:
                snap.daily_atr = sum(true_ranges[-period:]) / period
        except Exception as e:
            print(f"  [ATR] {sym}: {e}")

    def refresh_snapshots(self):
        """Pull latest quote data from ib_insync ticker objects and feed RVOL tracker."""
        for sym, snap in self.snapshots.items():
            t = snap.ib_ticker
            if t is None: continue
            if t.last and t.last > 0: snap.price = float(t.last)
            elif t.close and t.close > 0: snap.price = float(t.close)
            if t.open and t.open > 0: snap.open_price = float(t.open)
            if t.high and t.high > 0: snap.high = float(t.high)
            if t.low and t.low > 0: snap.low = float(t.low)
            if t.close and t.close > 0: snap.prev_close = float(t.close)
            # RT Trade Count (tick 293)
            if hasattr(t, 'tradeCount') and t.tradeCount and t.tradeCount > 0:
                snap.trade_count = int(t.tradeCount)
            # Auction imbalance — populated only during open (9:28-9:30 ET) and
            # close (3:50-4:00 ET) auction windows. Outside those, both stay 0.
            #   t.auctionImbalance     <- tick 225 (preferred, all exchanges)
            #   t.regulatoryImbalance  <- tick 61  (primary-listing exchange only)
            imb = 0.0
            if hasattr(t, 'auctionImbalance') and t.auctionImbalance:
                imb = float(t.auctionImbalance)
            elif hasattr(t, 'regulatoryImbalance') and t.regulatoryImbalance:
                imb = float(t.regulatoryImbalance)
            if imb > 0:
                snap.imbalance_buy, snap.imbalance_sell = imb, 0.0
            elif imb < 0:
                snap.imbalance_buy, snap.imbalance_sell = 0.0, abs(imb)
            else:
                snap.imbalance_buy, snap.imbalance_sell = 0.0, 0.0
            # Feed cumulative volume into the RVOL tracker every refresh
            if t.volume and t.volume > 0:
                new_vol = float(t.volume)
                if new_vol != snap.volume:  # only update on actual new data
                    snap.volume = new_vol
                    snap.rvol.update(new_vol)

    def rank_by_volatility(self) -> List[Tuple[str, float]]:
        """
        Rank ETFs by ROTATION-AWARE volatility — the "money trail" detector.

        A sector moving 1% while SPY moves 1% is just market beta — not
        interesting. A sector moving 1% while SPY moves 0.1% is rotation —
        capital is actively moving INTO (or OUT OF) that sector. We amplify
        the rotational component and discount pure beta.

        Score = base_volatility × rotation_multiplier
          rotation_multiplier ∈ [0.7, 4.0]
          - 0.7  if sector moves <10bps differently from SPY (pure beta penalty)
          - 1.0  at exactly 10bps of rotational excess
          - 4.0  capped at 300bps of rotational excess

        SPY's own move is the market baseline. SPY itself is exempted from the
        rotation discount (it IS the market, can't rotate vs itself).
        """
        self.refresh_snapshots()

        spy_snap = self.snapshots.get("SPY")
        spy_signed = (
            spy_snap.signed_move_from_open_pct
            if (spy_snap and spy_snap.open_price > 0)
            else 0.0
        )

        scored = []
        for sym, snap in self.snapshots.items():
            if snap.price <= 0: continue
            base = snap.volatility_score
            if base < MIN_INTRADAY_MOVE_PCT: continue

            if sym == "SPY":
                rotation_mult = 1.0
            else:
                rotation_excess = abs(snap.signed_move_from_open_pct - spy_signed)
                if rotation_excess > 0.001:
                    # 100bps excess = +1.0x boost; cap at +3.0x (so 4x total)
                    rotation_mult = 1.0 + min(rotation_excess * 100, 3.0)
                else:
                    rotation_mult = 0.7  # pure beta — discount

            scored.append((sym, base * rotation_mult))

        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:TOP_N_TO_TRADE]

    async def load_option_chain(self, ticker: str):
        """Load near-term option chain for a hot ticker."""
        if not self.ib.isConnected():
            return  # DATABENTO_SMOKE mode — no live IB; skip option chain load
        if ticker in self.option_chains and len(self.option_chains[ticker]) > 0:
            return  # already loaded
        snap = self.snapshots.get(ticker)
        if not snap or snap.price <= 0: return

        stock = Stock(ticker, "SMART", "USD")
        qualified = await self.ib.qualifyContractsAsync(stock)
        if not qualified: return

        chains = await self.ib.reqSecDefOptParamsAsync(
            ticker, "", "STK", qualified[0].conId
        )
        if not chains: return

        chain = next((c for c in chains if c.exchange == "SMART"), chains[0])
        today = date.today()

        def exp_date(s):
            return date(int(s[:4]), int(s[4:6]), int(s[6:8]))

        valid_exps = sorted([
            e for e in chain.expirations
            if OPTION_EXPIRY_DAYS_MIN <= (exp_date(e) - today).days <= OPTION_EXPIRY_DAYS_MAX
        ])
        if not valid_exps: return

        target_exp = valid_exps[0]
        all_strikes = sorted(chain.strikes)
        atm = min(all_strikes, key=lambda s: abs(s - snap.price))
        atm_idx = all_strikes.index(atm)
        wing = 4
        selected = all_strikes[max(0, atm_idx - wing):min(len(all_strikes), atm_idx + wing + 1)]

        opts = []
        for strike in selected:
            for right in ("C", "P"):
                try:
                    opt = Option(ticker, target_exp, strike, right, "SMART")
                    q = await self.ib.qualifyContractsAsync(opt)
                    if q:
                        # Include Greeks ticks (100=bid compute, 101=ask compute, 106=hist vol)
                        t_opt = self.ib.reqMktData(q[0], "100,101,106", False, False)
                        opts.append({
                            "contract": q[0], "ticker_obj": t_opt,
                            "underlying": ticker, "strike": strike,
                            "right": right, "expiry": target_exp,
                            "bid": 0.0, "ask": 0.0,
                            # 14d ATR of the underlying — for sizing targets/stops
                            # in $-per-share terms regardless of strike chosen.
                            "underlying_atr": snap.daily_atr,
                        })
                except Exception:
                    pass
                await asyncio.sleep(0.05)
        self.option_chains[ticker] = opts
        print(f"  [CHAIN] {ticker}: {len(opts)} options loaded (exp {target_exp}, Greeks ticks active)")

    async def subscribe_depth(self, ticker: str):
        """Request 5-level DOM for a hot ticker. Max ~3 concurrent on paper."""
        if ticker in self._depth_subscribed: return
        snap = self.snapshots.get(ticker)
        if not snap: return
        try:
            stock = Stock(ticker, "SMART", "USD")
            qualified = await self.ib.qualifyContractsAsync(stock)
            if not qualified: return
            depth_t = self.ib.reqMktDepth(qualified[0], numRows=5, isSmartDepth=True)
            snap.depth_ticker = depth_t
            self._depth_subscribed.add(ticker)
            print(f"  [L2] {ticker}: 5-level DOM active")
        except Exception as e:
            print(f"  [L2] {ticker}: depth failed — {e}")

    def cancel_depth(self, ticker: str):
        """Cancel DOM subscription for a ticker that fell off the hot list."""
        snap = self.snapshots.get(ticker)
        if snap and snap.depth_ticker:
            try: self.ib.cancelMktDepth(snap.depth_ticker.contract, isSmartDepth=True)
            except Exception: pass
            snap.depth_ticker = None
        self._depth_subscribed.discard(ticker)

    def refresh_option_quotes(self, ticker: str):
        for q in self.option_chains.get(ticker, []):
            t = q["ticker_obj"]
            if t.bid and t.bid > 0: q["bid"] = float(t.bid)
            if t.ask and t.ask > 0: q["ask"] = float(t.ask)

    def select_option(self, ticker: str, side: str) -> Optional[dict]:
        right = "C" if side == "call" else "P"
        snap = self.snapshots.get(ticker)
        if not snap or snap.price <= 0: return None

        # --- DATABENTO SMOKE TEST MOCK ---
        # Bypasses the live options chain requirement to force a simulated execution
        if os.getenv("DATA_MODE") == "DATABENTO_SMOKE":
            from ib_insync import Contract
            strike = round(snap.price * (1.02 if side == "call" else 0.98), 0) # 2% OTM
            return {
                "contract": Contract(
                    symbol=ticker, secType="OPT", exchange="SMART", currency="USD", 
                    strike=strike, right=right, lastTradeDateOrContractMonth="20260515"
                ),
                "underlying": ticker,
                "strike": strike,
                "right": right,
                "expiry": "20260515",
                "bid": 1.50, "ask": 1.55,
                "mid": 1.52, "spread_pct": 0.033, "otm_pct": 0.02
            }
        # ---------------------------------

        candidates = []
        for q in self.option_chains.get(ticker, []):
            if q["underlying"] != ticker or q["right"] != right: continue
            bid, ask = q["bid"], q["ask"]
            if bid <= 0 or ask <= 0: continue
            mid = (bid + ask) / 2
            if mid < MIN_OPTION_PRICE or mid > MAX_OPTION_PRICE: continue
            spread_pct = (ask - bid) / bid if bid > 0 else 99
            if spread_pct > 0.30: continue
            otm_pct = abs(q["strike"] - snap.price) / snap.price
            candidates.append({**q, "mid": mid, "spread_pct": spread_pct, "otm_pct": otm_pct})
        if not candidates: return None
        candidates.sort(key=lambda c: c["otm_pct"] + c["spread_pct"])
        for c in candidates:
            if c["otm_pct"] <= STRIKE_OTM_PCT * 2: return c
        return candidates[0]

    def send_signal_to_rust(self, action: str, opt: dict, side: str):
        bid = opt.get("bid", 0.0)
        ask = opt.get("ask", 0.0)
        spread_pct = (ask - bid) / bid if bid > 0 else 0.0
        limit_price = max(round(bid - 0.03, 2), 0.01)
        expiry = opt.get("expiry", "20260515")
        right = opt.get("right", "C")
        strike_int = int(opt.get("strike", 0) * 1000)
        ticker = opt.get("underlying", "SPY")
        opra = f"{ticker}{expiry}{right}{strike_int:08d}"
        msg = f"{action},{opra},{limit_price:.2f},{spread_pct:.4f},{bid:.2f},{ask:.2f},0,0,{time.time():.3f},0.0"
        self.rust_sock.sendto(msg.encode(), (UDP_IP, UDP_RUST_PORT))
        print(f"  -> RUST: {msg}")

    async def place_paper_order(self, contract, limit_price: float) -> bool:
        from ib_insync import LimitOrder
        order = LimitOrder("BUY", 1, limit_price)
        order.tif = "IOC"
        trade = self.ib.placeOrder(contract, order)
        await asyncio.sleep(2.0)
        if trade.orderStatus.status in ("Filled", "Inactive"):
            fill = trade.orderStatus.avgFillPrice or limit_price
            print(f"  +FILLED: 1x @ ${fill:.2f}")
            return True
        self.ib.cancelOrder(order)
        print(f"  -NOT FILLED (IOC expired)")
        return False

    async def update_focus_list(self):
        """Runs every 3 minutes. Ranks universe, freezes the best tickers, sets up L2 + chains."""
        now_ts = time.time()
        if now_ts - self.last_focus_update < FOCUS_UPDATE_SEC and self.frozen_focus:
            return  # too soon, keep current focus

        ranked = self.rank_by_volatility()
        new_focus = [sym for sym, _ in ranked]

        # Rotate DOM subscriptions to ONLY the frozen focus tickers
        for stale in (self._depth_subscribed - set(new_focus)):
            self.cancel_depth(stale)
        for sym_hot in new_focus:
            await self.subscribe_depth(sym_hot)
            await self.load_option_chain(sym_hot)
            # Initialize breath monitor if new
            if sym_hot not in self.breath_monitors:
                self.breath_monitors[sym_hot] = BreathMonitor()

        # Clean up breath monitors for tickers that left focus
        for old_sym in list(self.breath_monitors.keys()):
            if old_sym not in new_focus:
                del self.breath_monitors[old_sym]

        old_focus = self.frozen_focus
        self.frozen_focus = new_focus
        self.hot_tickers = new_focus  # keep compatible with warroom
        self.last_focus_update = now_ts

        if new_focus != old_focus:
            focus_line = " ".join(f"{s}" for s in new_focus)
            print(f"\n  [FOCUS] Frozen for {FOCUS_UPDATE_SEC}s: {focus_line}")

    async def execute_on_focus(self):
        """Runs every scan. Uses frozen focus list + breath monitors to decide entries/flips."""
        now = datetime.now(EST)
        options_open = (now.hour > 9 or (now.hour == 9 and now.minute >= 30)) and now.hour < 16

        # EOD flatten
        h, m = EOD_FLATTEN_TIME.split(":")
        if options_open and now.hour >= int(h) and now.minute >= int(m):
            await self.flatten_all("EOD")
            return

        await self.check_exits()

        if not options_open: return
        if not self.frozen_focus: return

        now_ts = time.time()
        for vol_rank, sym in enumerate(self.frozen_focus, start=1):
            if len(self.positions) >= MAX_CONCURRENT_POS: break
            if now_ts - self.last_signal_time.get(sym, 0) < COOLDOWN_SEC: continue

            # Max 2 positions per ticker
            ticker_pos = [p for p in self.positions if p.ticker == sym]
            if len(ticker_pos) >= 2: continue

            snap = self.snapshots.get(sym)
            if not snap: continue

            # Refresh option quotes for this ticker
            self.refresh_option_quotes(sym)

            # ── Breath-aware direction from L2 monitor ──
            bm = self.breath_monitors.get(sym)
            side = None

            if bm and bm.is_confirmed:
                # L2 breath monitor has a confirmed bias (3+ min sustained)
                side = bm.side
                if not side: continue

                # If we have positions on the OPPOSITE side, this is a FLIP
                opposite_pos = [p for p in self.positions if p.ticker == sym and p.side != side]
                if opposite_pos:
                    for p in opposite_pos:
                        print(f"  [BREATH FLIP] Closing {p.side.upper()} {sym} to rotate to {side.upper()}")
                    # Let check_exits handle the actual close next cycle
                    continue

                # If we already have same-side positions, let ladder handle it
                same_pos = [p for p in self.positions if p.ticker == sym and p.side == side]
                if same_pos:
                    print(f"  [BREATH HOLD] {sym}: in {side.upper()}, L2 confirms — ladder handles adds")
                    continue

                print(f"  [BREATH] {sym} {side.upper()}: {bm.describe()}")
            else:
                # No confirmed breath bias — fall back to price direction
                if snap.direction == "rising": side = "call"
                elif snap.direction == "falling": side = "put"
                if not side: continue

            # ── Multi-Confirmation Gate ──
            passed, signals = snap.passes_confirmation(side)
            conf_count = sum(1 for ok, _ in signals.values() if ok)
            signal_line = " | ".join(
                f"{'✓' if ok else '✗'}{name}:{detail}"
                for name, (ok, detail) in signals.items()
            )
            if not passed:
                print(f"  [NOISE] {sym} {side.upper()}: {conf_count}/{len(signals)} — {signal_line}")
                continue
            print(f"  [SIGNAL] {sym} {side.upper()}: {conf_count}/{len(signals)} — {signal_line}")

            opt = self.select_option(sym, side)
            if not opt: continue

            await self.enter_position(opt, side, vol_rank=vol_rank)
            self.last_signal_time[sym] = now_ts

        # ── Ladder-up: add to WINNING positions only ──────────────
        await self.check_ladder_ups()

    def _compute_conviction(self, opt: dict, snap: 'TickerSnapshot', vol_rank: int) -> float:
        """
        Score from 0.0 to 1.0 based on four factors:
          - Spread tightness  (40%) — tight spread = cleaner fill
          - Volatility rank   (25%) — rank #1 = strongest mover
          - OTM proximity     (20%) — closer to ATM = more responsive
          - Book pressure     (15%) — DOM aligned with trade direction
        """
        bid, ask = opt.get("bid", 0), opt.get("ask", 0)
        spread_pct = (ask - bid) / bid if bid > 0 else 1.0
        spread_score = max(0.0, 1.0 - (spread_pct / 0.30))

        rank_score = max(0.0, 1.0 - ((vol_rank - 1) * 0.2))

        otm_pct = opt.get("otm_pct", 0.06)
        otm_score = max(0.0, 1.0 - (otm_pct / 0.06))

        # Book pressure: +1.0 = DOM fully on our side, 0.0 = neutral, -1.0 = against
        side = opt.get("right", "C")
        bp = snap.book_pressure if snap else 0.0
        # Normalize: if DOM agrees fully, score = 1.0; if neutral = 0.5; if against = 0.0
        bp_score = (bp + 1.0) / 2.0 if side == "C" else (1.0 - bp) / 2.0

        score = (spread_score * 0.40) + (rank_score * 0.25) + (otm_score * 0.20) + (bp_score * 0.15)
        return round(min(score, 1.0), 3)

    def log_smoke_test_trade(self, pos, action, exit_reason="N/A", pnl=0.0):
        if os.getenv("DATA_MODE") != "DATABENTO_SMOKE":
            return
            
        import csv
        file_exists = os.path.isfile('smoke_test_report.csv')
        
        with open('smoke_test_report.csv', mode='a', newline='') as file:
            writer = csv.writer(file)
            if not file_exists:
                writer.writerow(['Timestamp', 'Symbol', 'Action', 'Conviction', 'Entry_Price', 'High_Water', 'Exit_Reason', 'PnL_Pct', 'System_Latency_ms'])
                
            # Calculate System Latency (Time signal fired vs Time executed in loop)
            latency_ms = (time.time() - pos.entry_time.timestamp()) * 1000 if action == "ENTRY" else 0
            pnl_pct = (pnl / (pos.entry_price * 100 * pos.qty)) if pos.qty > 0 else 0
            
            writer.writerow([
                datetime.now(EST).strftime("%H:%M:%S.%f")[:-3],
                pos.symbol, action, pos.conviction_score,
                pos.entry_price, pos.high_water, exit_reason,
                f"{pnl_pct:.4f}", f"{latency_ms:.2f}"
            ])

    async def enter_position(self, opt: dict, side: str, vol_rank: int = 3):
        contract = opt["contract"]
        limit_price = max(round(opt["bid"] - 0.03, 2), 0.01)
        ticker = opt["underlying"]
        snap = self.snapshots.get(ticker)
        conviction = self._compute_conviction(opt, snap, vol_rank) if snap else 0.0
        conv_tag = f" [CONV {conviction:.0%}{'★HIGH' if conviction >= HIGH_CONVICTION_THRESHOLD else ''}]" 
        print(f"\n  ENTRY: {side.upper()} {ticker} ${opt['strike']:.0f} {opt['right']} @ ${limit_price:.2f}{conv_tag}")
        self.send_signal_to_rust("BUY", opt, side)
        filled = await self.place_paper_order(contract, limit_price)
        if filled:
            pos = PositionInfo(
                symbol=f"{ticker}_{opt['expiry']}_{opt['right']}_{opt['strike']:.0f}",
                ticker=ticker, side=side, entry_price=limit_price,
                qty=1, entry_time=datetime.now(EST),
                contract=contract, high_water=limit_price,
                conviction_score=conviction,
            )
            self.positions.append(pos)
            self.log_smoke_test_trade(pos, "ENTRY")
            self.trade_count += 1

    async def check_exits(self):
        now = datetime.now(EST)
        to_close = []
        for i, pos in enumerate(self.positions):
            if not pos.contract: continue
            tickers = self.ib.reqTickers(pos.contract)
            if not tickers: continue
            current_bid = float(tickers[0].bid) if tickers[0].bid and tickers[0].bid > 0 else 0
            if current_bid <= 0: continue
            pos.high_water = max(pos.high_water, current_bid)
            pnl_pct = (current_bid - pos.entry_price) / pos.entry_price
            hold_min = (now - pos.entry_time).total_seconds() / 60
            exit_reason = None
            # Sliding profit: 20% -> -5% every 5min, floor 5%
            intervals = int(hold_min // 5)
            target = max(0.05, 0.20 - (intervals * 0.05))
            if pnl_pct >= target:
                exit_reason = f"PROFIT ({pnl_pct*100:.1f}% >= {target*100:.1f}%)"
            elif pnl_pct <= pos.stop_loss_pct:
                conv_label = f" [CONV {pos.conviction_score:.0%}]" if pos.is_high_conviction else ""
                exit_reason = f"STOP LOSS ({pnl_pct*100:.1f}% <= {pos.stop_loss_pct*100:.0f}%){conv_label}"
            elif hold_min >= EXIT_MAX_HOLD_MIN:
                exit_reason = f"MAX HOLD ({hold_min:.0f}min)"
            elif pos.high_water > pos.entry_price:
                # ─ RVOL-based dynamic trailing stop ────────────────────────
                snap = self.snapshots.get(pos.ticker)
                if snap:
                    trail_pct = snap.rvol.trail_pct   # e.g. -0.07 when decelerating
                    rvol_desc = snap.rvol.describe()
                else:
                    trail_pct = TRAIL_RVOL_FLAT        # safe default
                    rvol_desc = "RVOL=n/a"
                trail = (current_bid - pos.high_water) / pos.high_water
                if trail <= trail_pct:
                    exit_reason = f"RVOL TRAIL {trail*100:.1f}% <= {trail_pct*100:.0f}% [{rvol_desc}]"
            if exit_reason:
                pnl = (current_bid - pos.entry_price) * 100 * pos.qty
                print(f"\n  EXIT {pos.symbol}: {exit_reason} P&L=${pnl:.2f}")
                from ib_insync import MarketOrder
                self.ib.placeOrder(pos.contract, MarketOrder("SELL", pos.qty))
                await asyncio.sleep(1.0)
                self.total_pnl += pnl
                to_close.append(i)
                self.log_smoke_test_trade(pos, "EXIT", exit_reason=exit_reason, pnl=pnl)
        for i in sorted(to_close, reverse=True):
            self.positions.pop(i)

    async def check_ladder_ups(self):
        """Add to winning positions if momentum still strong. Max 3 contracts."""
        now_ts = time.time()
        for pos in self.positions:
            if not pos.contract: continue
            if pos.qty >= LADDER_MAX_QTY: continue  # already maxed out

            # 5-minute cooldown per symbol
            if now_ts - self.last_ladder_time.get(pos.symbol, 0) < LADDER_COOLDOWN_SEC:
                continue

            # Check if position is currently profitable
            tickers = self.ib.reqTickers(pos.contract)
            if not tickers: continue
            current_bid = float(tickers[0].bid) if tickers[0].bid and tickers[0].bid > 0 else 0
            if current_bid <= 0: continue

            pnl_pct = (current_bid - pos.entry_price) / pos.entry_price
            if pnl_pct < LADDER_MIN_PNL_PCT:
                continue  # NOT winning enough to ladder

            # Underlying must still be moving in the same direction
            snap = self.snapshots.get(pos.ticker)
            if not snap or snap.volatility_score < LADDER_MIN_VOL_SCORE:
                continue

            direction_match = (
                (pos.side == "call" and snap.direction == "rising") or
                (pos.side == "put" and snap.direction == "falling")
            )
            if not direction_match:
                continue  # momentum reversed, don't chase

            # Ladder up: buy 1 more of the same contract
            limit_price = max(round(current_bid - 0.03, 2), 0.01)
            print(f"\n  LADDER-UP: {pos.ticker} {pos.side.upper()} qty {pos.qty}->{pos.qty+1} @ ${limit_price:.2f} (PnL +{pnl_pct*100:.1f}%)")

            from ib_insync import LimitOrder
            order = LimitOrder("BUY", 1, limit_price)
            order.tif = "IOC"
            trade = self.ib.placeOrder(pos.contract, order)
            await asyncio.sleep(2.0)

            if trade.orderStatus.status in ("Filled", "Inactive"):
                fill = trade.orderStatus.avgFillPrice or limit_price
                # Update position: average cost basis
                old_cost = pos.entry_price * pos.qty
                pos.qty += 1
                pos.entry_price = (old_cost + fill) / pos.qty
                pos.high_water = max(pos.high_water, current_bid)
                self.last_ladder_time[pos.symbol] = now_ts
                self.trade_count += 1
                print(f"  +LADDER FILLED: now {pos.qty}x avg ${pos.entry_price:.2f}")
            else:
                self.ib.cancelOrder(order)
                print(f"  -LADDER NOT FILLED (IOC expired)")

    async def flatten_all(self, reason: str):
        if not self.positions: return
        print(f"\n  FLATTEN ALL: {reason}")
        for pos in self.positions[:]:
            if pos.contract:
                from ib_insync import MarketOrder
                self.ib.placeOrder(pos.contract, MarketOrder("SELL", pos.qty))
                await asyncio.sleep(0.5)
        self.positions.clear()

    def write_warroom_state(self):
        ranked = self.rank_by_volatility()
        top_line = " | ".join([f"{s}: {v*100:.2f}%" for s, v in ranked[:5]])
        state = {
            "brain": {
                "connected": self.ib.isConnected(),
                "session_mode": "BOTH",
                "vix_now": 0,
                "prior_day_low": 0, "prior_day_close": 0,
                "morning_spike_fired": False, "afternoon_spike_fired": False, "eod_put_fired": False,
                "active_signals": [],
                "signal_log": [
                    f"HOT: {top_line}",
                    f"Positions: {len(self.positions)} | PnL: ${self.total_pnl:.2f} | Trades: {self.trade_count}",
                    f"Universe: {len(self.snapshots)} ETFs scanned",
                ]
            },
            "synth": {
                "synthetic_vix": 0, "real_vix": 0, "delta": 0,
                "strikes_t1": len(self.hot_tickers), "strikes_t2": len(ALL_ETFS),
                "gpu_us": 0, "last_update": time.time()
            }
        }
        for p in self.positions:
            state["brain"]["active_signals"].append({
                "signal_key": p.symbol, "signal_type": f"{p.ticker} {p.side.upper()}",
                "entry_time": p.entry_time.timestamp(), "limit_price": p.entry_price,
                "trigger_vix": 0, "peak_vix": 0, "phase": 1, "active": True
            })
        try:
            with open("athena_protocol/warroom.json", "w") as f:
                json.dump(state, f)
        except Exception: pass

    def print_status(self):
        ranked = self.rank_by_volatility()
        spy_snap = self.snapshots.get("SPY")
        spy_signed = (
            spy_snap.signed_move_from_open_pct
            if (spy_snap and spy_snap.open_price > 0)
            else 0.0
        )

        print(f"\n{'='*72}")
        print(f"  SECTOR BREATH TRADER -- Status")
        print(f"  Open: {len(self.positions)} | PnL: ${self.total_pnl:.2f} | Trades: {self.trade_count}")
        print(f"  Market (SPY): {spy_signed*100:+.2f}% from open")
        def fmt_imb(buy: float, sell: float) -> str:
            net = buy - sell
            if abs(net) < 1: return "    --"
            sign = "+" if net > 0 else "-"
            mag = abs(net)
            if mag >= 1_000_000: return f"{sign}{mag/1_000_000:.1f}M"
            if mag >= 1_000:     return f"{sign}{mag/1_000:.0f}k"
            return f"{sign}{mag:.0f}"

        print(f"  Hot Sectors -- ranked by rotational volatility ({len(ranked)}):")
        print(
            f"    {'sym':6}  {'price':>8}  {'ATR':>6}  {'move':>7}  {'vs SPY':>7}  "
            f"{'RVOL':>5}  {'score':>6}  {'IMB':>7}"
        )
        for sym, score in ranked:
            snap = self.snapshots[sym]
            own_signed = snap.signed_move_from_open_pct
            excess = own_signed - spy_signed
            rvol = snap.rvol.rvol
            tag = "ROT" if abs(excess) > 0.001 else "beta"
            imb_str = fmt_imb(snap.imbalance_buy, snap.imbalance_sell)
            atr_str = f"${snap.daily_atr:.2f}" if snap.daily_atr > 0 else "  --  "
            print(
                f"    {sym:6}  ${snap.price:7.2f}  {atr_str:>6}  {own_signed*100:+6.2f}%  {excess*100:+6.2f}%  "
                f"{rvol:4.2f}x  {score*100:5.2f}%  {imb_str:>7}  [{tag}]"
            )
        print(f"{'='*72}\n")

    async def scan_loop(self):
        """Fast loop: scans universe every 30s, updates focus every 3min."""
        while True:
            try:
                self.refresh_snapshots()   # pull all quotes + feed RVOL
                await self.update_focus_list()  # only rotates every FOCUS_UPDATE_SEC
                self.write_warroom_state()
            except Exception as e:
                print(f"[SCAN] Error: {e}")
            await asyncio.sleep(SCAN_INTERVAL_SEC)

    async def execution_loop(self):
        """Execution loop: runs every 30s, ONLY trades frozen focus tickers."""
        await asyncio.sleep(5)  # let scanner get a head start
        while True:
            try:
                await self.execute_on_focus()
            except Exception as e:
                print(f"[EXEC] Error: {e}")
            await asyncio.sleep(SCAN_INTERVAL_SEC)

    async def breath_loop(self):
        """High-frequency L2 sampler: reads DOM pressure every 10s for breath detection."""
        await asyncio.sleep(10)  # let subscriptions settle
        while True:
            try:
                for sym in self.frozen_focus:
                    snap = self.snapshots.get(sym)
                    bm = self.breath_monitors.get(sym)
                    if snap and bm:
                        bm.sample(snap.book_pressure)
            except Exception as e:
                print(f"[BREATH] Error: {e}")
            await asyncio.sleep(BREATH_SAMPLE_SEC)

    async def status_loop(self):
        while True:
            await asyncio.sleep(120)
            self.print_status()

    async def run(self):
        print("=" * 62)
        print("  SECTOR BREATH TRADER v2 — L2 Breath Detection")
        print("  Scanner: 30s | Focus Lock: 3min | Breath Sampler: 10s")
        print("  0DTE enabled | NO leveraged/inverse/futures products")
        print("=" * 62)
        
        data_mode = os.getenv("DATA_MODE", "IBKR")
        
        if data_mode == "DATABENTO_SMOKE":
            print("[MODE] DATABENTO WEEKEND SMOKE TEST ENGAGED")
            # Create blank snapshots for the universe
            for sym in ALL_ETFS:
                self.snapshots[sym] = TickerSnapshot(symbol=sym)
                
            from databento_adapter import run_databento_replay
            # Friday's RTH session in UTC. May 1 2026 is EDT (UTC-4),
            # so 9:30-16:00 ET == 13:30-20:00 UTC. Without timezone the
            # Databento API treats the strings as UTC and returns pre-market.
            start = "2026-05-01T13:30:00"
            end = "2026-05-01T20:00:00"
            
            # Start the Databento stream as a background task
            _loop.create_task(run_databento_replay(self, ALL_ETFS, start, end))
            
            # Start the standard Athena brain loops (Scanner, Execution, Breath)
            # Notice we skip self.connect() and self.subscribe_universe()
            await asyncio.gather(
                self.scan_loop(),         
                self.execution_loop(),    
                self.breath_loop(),       
                self.status_loop(),       
            )
            
        else:
            # ── ORIGINAL IBKR PROD LOGIC ──
            try:
                await self.connect()
                await self.subscribe_universe()
                self.print_status()
                await asyncio.gather(
                    self.scan_loop(),         # 30s: rank universe
                    self.execution_loop(),    # 30s: trade frozen focus
                    self.breath_loop(),       # 10s: sample L2 pressure
                    self.status_loop(),       # 120s: print status
                )
            except ConnectionRefusedError:
                print("[BRAIN] CONNECTION REFUSED — Is IB Gateway running?")
            except KeyboardInterrupt:
                await self.flatten_all("SHUTDOWN")
            finally:
                self.rust_sock.close()
                if self.ib.isConnected(): self.ib.disconnect()

async def main():
    trader = SectorBreathTrader()
    await trader.run()

if __name__ == "__main__":
    try: _loop.run_until_complete(_loop.create_task(main()))
    except KeyboardInterrupt: pass
    finally: _loop.close()