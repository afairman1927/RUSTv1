"""
Athena VIX Mean Reversion Brain - primary trading process
==========================================================
Replaces sector_breath_trader_LEGACY.py.

Strategy thesis: VIX has a strong mean-reverting tendency. Spikes high tend to
fade; compressions tend to expand. We trade VIX index options (cash-settled,
European-style, AM-settled on expiration Wednesday) to monetize the snap-back.

  VIX spikes high (z-score > +threshold) -> buy VIX PUTS  (vol reverts down)
  VIX compresses (z-score < -threshold)  -> buy VIX CALLS (vol reverts up)

CRITICAL: VIX OPTIONS PRICE OFF VX FUTURES, NOT SPOT VIX
---------------------------------------------------------
A VIX option expiring on date D is priced off the VX future expiring on the
same date D, NOT off the spot VIX index. Spot VIX = current 30d implied vol
of SPX. The VX future = the market's expectation of where VIX will be at
expiration. They diverge:
  - Contango (curve up):    VX_front > VIX_spot  -> calm market
  - Backwardation (inverted): VX_front < VIX_spot -> stress / spike unwinding

This brain subscribes to BOTH spot VIX (for the mean-reversion signal) AND
the front-month VX future (the actual underlying for VIX option pricing).
Always reference VX-front when reasoning about option fills.

STRATEGY: range-box mean reversion (Bollinger fade) on 0DTE-or-nearest VIX options
-----------------------------------------------------------------------------------
Box definition: rolling Bollinger band on spot VIX (period x std multiplier).
Entry rules (one direction at a time):
  - VIX breaks ABOVE upper band -> BUY VIX PUTS  (vol mean-reverts down)
  - VIX breaks BELOW lower band -> BUY VIX CALLS (vol mean-reverts up)
Exit rules (whichever fires first):
  - VIX returns to mid-band - EXIT_BAND_TOL (mean reversion completed)
  - EOD flatten at FLATTEN_HH:FLATTEN_MM ET (cash-settlement convention)
  - Premium loss exceeds STOP_LOSS_PCT (kill bad fades fast)

MODE: LIVE-to-PAPER (flipped 2026-05-30 with explicit operator signoff).
ENABLE_TRADING=True routes signals brain -> UDP 25005 -> sniper -> IB Gateway
paper account on port 4002. Real paper fills appear in IBKR.  The intl regime
profile.enable_trading remains an independent overlay kill switch (engages on
GLOBAL_STRESS / UNKNOWN).
"""

import asyncio
import json
import math
import os
import socket
import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, date, time as dtime
from typing import Optional
from zoneinfo import ZoneInfo

from regime_classifier import RegimeClassifier, RegimeState
from intl_regime_profile import (
    IntlRegime,
    PROFILE_UDP_HOST,
    PROFILE_UDP_PORT,
    TradingProfile,
    default_profile_for,
    parse_packet,
    profile_from_payload,
    read_mirror,
    regime_from_payload,
)
from microstructure_engine import LiveIBKRHandler, MicrostructureParams, StrategyBrain

ET = ZoneInfo("America/New_York")

_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)

from dotenv import load_dotenv
from ib_insync import IB, Index, Future, Stock, util

util.patchAsyncio()

# ── Python 3.14 asyncio.wait_for compatibility patch ──
# In Python 3.14 asyncio.wait_for raises "Timeout should be used inside a task"
# when called outside a Task context. ib_insync's connectAsync hits this on
# every connect attempt. Same workaround the legacy sector_breath_trader uses.
_orig_wait_for = asyncio.wait_for
async def _safe_wait_for(fut, timeout):
    try:
        return await _orig_wait_for(fut, timeout)
    except RuntimeError as e:
        if "Timeout should be used inside a task" in str(e):
            return await fut
        raise
asyncio.wait_for = _safe_wait_for

load_dotenv()

# ── Connection ────────────────────────────────────────────────────
IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", "4002"))
# Distinct client_id from the legacy sector brain (which used 126).
# IB Gateway accepts up to 32 concurrent clients on one port.
IB_CLIENT_ID = int(os.getenv("VIX_BRAIN_CLIENT_ID", "128"))

# ── UDP Signal Bus (compatible with existing executor) ────────────
UDP_IP        = os.getenv("ATHENA_UDP_IP", "127.0.0.1")
UDP_RUST_PORT = int(os.getenv("UDP_RUST_PORT", "25005"))

# ── Signal cadence ────────────────────────────────────────────────
VIX_BUFFER_LEN   = 60    # rolling buffer of VIX prints for stats (~last 30 min @ 30s refresh)
STATUS_LOOP_SEC  = 30    # heatmap print cadence
SIGNAL_LOOP_SEC  = 5     # entry/exit decision cadence

# ─────────────────────────────────────────────────────────────────
# STRATEGY RULES - Range-Box (Bollinger fade) on VIX
# ─────────────────────────────────────────────────────────────────
BB_PERIOD          = 20      # rolling samples for Bollinger mean+stdev
BB_STD_MULTIPLIER  = 1.5     # band width: mean � (BB_STD x std) � grid search optimized 2026-05-18
EXIT_BAND_TOL      = 1.0     # exit when VIX is within this many std of the mean
                             # (i.e. exit at mean - 1std - "back inside the box")
STRIKE_OFFSET      = 0       # 0=ATM (rounded to VX-front); +N=N strikes OTM
POSITION_CONTRACTS = 1       # contracts per fill (cash account, conservative)
STOP_LOSS_PCT      = -0.99   # effectively disabled — PEAK_GIVE_BACK_FRAC is the exit
COOLDOWN_SEC       = 180     # min time between successive entries (3 min)
MAX_CONCURRENT     = 1       # cap on open positions (cash account: 1)
DAILY_LOSS_LIMIT   = -300.0  # halt new entries for the day if realized P&L hits this
MIN_BAND_WIDTH     =  0.50   # upper-lower must span ≥0.50 VIX pts — blocks warm-up noise
MIN_ENTRY_PREMIUM  =  0.10   # skip entry if option quote is below this — blocks zero/stale quotes
MAX_VVIX           = 120.0   # block entries when vol-of-vol > 120 (mean-reversion breaks down)
MIN_TERM_SLOPE     = -0.05   # block entries in deep backwardation (VIX3M - VIX) / VIX < -0.05
RTH_ONLY           = False   # allow extended hours trading (8:15 PM - 9:15 AM ET)
FLATTEN_HH         = 9       # force-close all positions at...
FLATTEN_MM         = 13      # ...9:13 AM ET (before extended hours close at 9:15 AM)

# ─── Time-of-day zones ────────────────────────────────────────────
# 9:30-9:35  explosive open: enter fast, exit fast (1 tick)
# 10:45-11:30  11am spike window: VIX spikes then has 3-4 contractions on the way
#              back down — hold through them (5 ticks)
# 11:30-14:00  midday: multiple contraction sequence, hold through band re-tests (4 ticks)
# default      everything else: 3 ticks to confirm
OPEN_EXPLOSIVE_END  = dtime(9,  35)
ELEVEN_SPIKE_START  = dtime(10, 45)
ELEVEN_SPIKE_END    = dtime(11, 30)
MIDDAY_END          = dtime(14,  0)
REVERT_TICKS_OPEN   = 1   # open explosion: fast reversal, exit quickly
REVERT_TICKS_ELEVEN = 5   # 11am spike: hold through 3-4 contractions
REVERT_TICKS_MIDDAY = 4   # midday: multiple band re-tests
REVERT_TICKS_DEFAULT= 3   # all other sessions

# ─── Peak-profit give-back guard ─────────────────────────────────
# Once a trade peaks, don't let it give back more than this fraction
# before exiting — prevents a winner turning into a loser on re-tests
PEAK_GIVE_BACK_FRAC = 0.30   # exit if current pnl < peak * (1 - 0.30) — lock in gains faster

# ─── Trend filter (wait-and-watch in trending conditions) ────────
# When VIX is trending (slope over recent buffer), delay entry by TREND_WATCH_MIN
# to avoid fading a strong directional move. Only enter when slope flattens.
TREND_SLOPE_LOOKBACK = 10   # samples for slope calculation (~5 min @ 30s refresh)
TREND_SLOPE_THRESHOLD = 0.03  # VIX points per sample; above this = trending
TREND_WATCH_MIN = 15        # minutes to sit and watch before entering in a trend
# ─────────────────────────────────────────────────────────────────
MAX_SPREAD_PCT  = 0.30  # skip option if bid/ask spread > 30% of ask (illiquid)
ENABLE_TRADING = True  # LIVE-to-PAPER: signals route to sniper -> IB paper (4002).
                        # Flipped from WATCH-MODE on 2026-05-30 with operator signoff.

# ─── Flatten times — three distinct windows ───────────────────────
# Morning ETH  (4:10am → 9:13am)  : flatten before 9:15am ETH close
FLATTEN_HH         = 9    # 9:13 AM — morning ETH hard stop
FLATTEN_MM         = 13
# RTH          (9:30am → 3:58pm)  : flatten before 4:00pm RTH close
RTH_FLATTEN_HH     = 15   # 3:58 PM — RTH hard stop
RTH_FLATTEN_MM     = 58
# Post-close (4:00pm → 4:15pm)   : VIX options trade until 4:15 PM — flatten at 4:13 PM
AFT_RTH_FLATTEN_HH = 16   # 4:13 PM — post-close hard stop
AFT_RTH_FLATTEN_MM = 13
# Afternoon ETH (after 4:15pm)   : no VIX options; flatten immediately
AFT_ETH_FLATTEN_HH = 20   # kept for reference, not used
AFT_ETH_FLATTEN_MM = 0

# ═════════════════════════════════════════════════════════════════════════════
# Black-Scholes Option Pricing (for tracking real premiums, not direction)
# ═════════════════════════════════════════════════════════════════════════════
def _nd(x):
    """Cumulative normal distribution."""
    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0

def black_scholes_call(S: float, K: float, T: float, r: float, sigma: float) -> float:
    """Call option value. S=spot, K=strike, T=time (years), r=rate, sigma=volatility."""
    if T <= 0:
        return max(S - K, 0)
    d1 = (math.log(S / K) + (r + 0.5 * sigma**2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    return S * _nd(d1) - K * math.exp(-r * T) * _nd(d2)

def black_scholes_put(S: float, K: float, T: float, r: float, sigma: float) -> float:
    """Put option value."""
    if T <= 0:
        return max(K - S, 0)
    call_val = black_scholes_call(S, K, T, r, sigma)
    return call_val - S + K * math.exp(-r * T)

@dataclass
class VolSnapshot:
    """Live state of the VIX complex + signal stats."""
    vix_spot:   float = 0.0      # spot VIX (30d implied vol of SPX)
    vvix:       float = 0.0      # vol of VIX (movement intensity in VIX itself)
    vx_front:   float = 0.0      # front-month VX future - the underlying for VIX options
    spy:        float = 0.0      # context only
    last_update: float = 0.0     # epoch seconds of last refresh

    # Rolling buffer for mean-reversion signal computation.
    vix_buffer: deque = field(default_factory=lambda: deque(maxlen=VIX_BUFFER_LEN))

    # Regime-aware BB multiplier — updated on every refresh() by the brain.
    # Starts at the static default; the RegimeClassifier may widen it.
    bb_std_multiplier: float = BB_STD_MULTIPLIER

    @property
    def vix_mean(self) -> float:
        return statistics.mean(self.vix_buffer) if len(self.vix_buffer) >= 5 else 0.0

    @property
    def vix_stdev(self) -> float:
        return statistics.stdev(self.vix_buffer) if len(self.vix_buffer) >= 5 else 0.0

    @property
    def vix_zscore(self) -> float:
        s = self.vix_stdev
        if s <= 0:
            return 0.0
        return (self.vix_spot - self.vix_mean) / s

    @property
    def contango(self) -> float:
        """VX_front − VIX_spot. Positive = contango (calm). Negative = backwardation (stress)."""
        if self.vix_spot <= 0 or self.vx_front <= 0:
            return 0.0
        return self.vx_front - self.vix_spot

    # ── Bollinger range-box (the "box method") ───────────────────────
    @property
    def bb_upper(self) -> float:
        """Upper Bollinger band — uses regime-aware multiplier. Touches/breaks here -> fade with PUTS."""
        if self.vix_stdev <= 0:
            return self.vix_mean
        return self.vix_mean + self.bb_std_multiplier * self.vix_stdev

    @property
    def bb_lower(self) -> float:
        """Lower Bollinger band — uses regime-aware multiplier. Touches/breaks here -> fade with CALLS."""
        if self.vix_stdev <= 0:
            return self.vix_mean
        return max(0.0, self.vix_mean - self.bb_std_multiplier * self.vix_stdev)

    @property
    def box_state(self) -> str:
        """Where in the box are we? Drives entry decisions.

        Returns one of:
          'no_data'      - buffer not yet warm
          'above_upper'  - fade with PUTS
          'upper_zone'   - between mean+1std and upper band; nothing yet
          'mid'          - within -1std of mean
          'lower_zone'   - between lower band and mean-1std; nothing yet
          'below_lower'  - fade with CALLS
        """
        if self.vix_stdev <= 0 or self.vix_spot <= 0:
            return 'no_data'
        if self.vix_spot > self.bb_upper:
            return 'above_upper'
        if self.vix_spot < self.bb_lower:
            return 'below_lower'
        if self.vix_spot >= self.vix_mean + self.vix_stdev:
            return 'upper_zone'
        if self.vix_spot <= self.vix_mean - self.vix_stdev:
            return 'lower_zone'
        return 'mid'

    @property
    def exit_zone_high(self) -> float:
        """Inside-the-box exit ceiling for an open PUT position."""
        return self.vix_mean + EXIT_BAND_TOL * self.vix_stdev

    @property
    def exit_zone_low(self) -> float:
        """Inside-the-box exit floor for an open CALL position."""
        return self.vix_mean - EXIT_BAND_TOL * self.vix_stdev

    @property
    def vix_slope(self) -> float:
        """Slope of VIX over recent samples (points per sample).
        Positive = VIX rising, negative = VIX falling, near-zero = choppy/flat."""
        n = min(TREND_SLOPE_LOOKBACK, len(self.vix_buffer))
        if n < 3:
            return 0.0
        recent = list(self.vix_buffer)[-n:]
        x_mean = (n - 1) / 2.0
        y_mean = sum(recent) / n
        num = sum((i - x_mean) * (recent[i] - y_mean) for i in range(n))
        den = sum((i - x_mean) ** 2 for i in range(n))
        return num / den if den > 0 else 0.0

    @property
    def is_trending(self) -> bool:
        """Is VIX in a strong directional trend?"""
        return abs(self.vix_slope) > TREND_SLOPE_THRESHOLD


@dataclass
class HypotheticalPosition:
    """Tracks a 'WOULD ENTER' signal so we can also fire 'WOULD EXIT' later.
    Used in WATCH MODE; replaced by a real PositionBook when ENABLE_TRADING flips."""
    side:           str         # "PUT" or "CALL"
    expiry:         str         # YYYYMMDD
    strike:         float
    entry_vix:      float
    entry_time:     float       # epoch seconds
    entry_zscore:   float
    reason:         str
    entry_premium:   float = 0.0  # What we paid (ask for calls/puts we buy)
    exit_premium:    float = 0.0  # What we sold for (bid when we close)
    inside_box_ticks: int = 0    # consecutive ticks spent inside the exit zone
    peak_pnl_vix:    float = 0.0 # highest direction P&L seen while in the trade
    entry_regime:    str = "UNKNOWN"  # intl regime in force when the trade opened


class VixMeanRevertBrain:
    def __init__(self):
        self.ib = IB()
        self.snap = VolSnapshot()
        self.vix_ticker = None
        self.vvix_ticker = None
        self.vx_front_contract: Optional[Future] = None
        self.vx_ticker = None
        self.spy_ticker = None
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.last_signal_time: float = 0.0
        # Strategy state
        self.target_expiry: Optional[str] = None  # YYYYMMDD of nearest VIX option expiry
        self.vix_strikes: list = []               # available strikes for that expiry
        self.hypo_positions: list = []            # WATCH-MODE fake positions
        self.completed_hypo: list = []            # for end-of-session tally
        self.trend_watch_start: float = 0.0       # epoch when trend watch began
        self.daily_pnl:         float = 0.0       # realized premium P&L today (ET date)
        self._daily_pnl_date:   str   = ""        # ET date string for daily_pnl reset
        # Regime classifier
        self.regime_classifier = RegimeClassifier()
        self.current_regime: RegimeState = RegimeState.RISK_ON

        # ── International regime overlay ────────────────────────────────
        # Bootstrap from the on-disk mirror so we have a usable profile
        # before the first UDP packet arrives (e.g. after a brain restart
        # while the tracker is already running).
        self.intl_regime:  IntlRegime     = IntlRegime.UNKNOWN
        self.intl_profile: TradingProfile = default_profile_for(IntlRegime.UNKNOWN)
        self._intl_last_seq: int   = -1
        self._intl_last_ts:  float = 0.0
        _boot = read_mirror()
        if _boot is not None:
            self.intl_regime  = regime_from_payload(_boot)
            self.intl_profile = profile_from_payload(_boot)
            self._intl_last_seq = int(_boot.get("seq", -1))
            self._intl_last_ts  = float(_boot.get("ts", 0.0))
            print(f"[INTL] bootstrapped from mirror: {self.intl_regime.value} "
                  f"(seq={self._intl_last_seq})")

        # Microstructure engine (live mode — BBO + tape from SPY ticker)
        # Disabled by default; flip ms_params.enabled=True after calibration.
        self.ms_handler = LiveIBKRHandler(lookback_sec=60)
        self.ms_params  = MicrostructureParams(enabled=False)

    # ── Connection / subscription ────────────────────────────────────
    async def connect(self):
        await self.ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID)
        self.ib.reqMarketDataType(1)
        print(f"[BRAIN] Connected to IB Gateway {IB_HOST}:{IB_PORT} (clientId={IB_CLIENT_ID})")

    async def resolve_front_vx(self) -> Optional[Future]:
        """Identify and qualify the front-month (nearest-expiry) VX future.
        Returns None if unavailable - strategy will fall back to spot VIX for pricing.

        Note on Error 200 ("No security definition"): a bare
        Future(symbol="VX", exchange="CFE") template is ambiguous — IB needs the
        currency and trading class to resolve the CFE VX contract, and the
        contract handed to reqMktData must be FULLY QUALIFIED (carry a conId).
        Subscribing to an unqualified contract is what produced the reqId-keyed
        Error 200 and the +0.00 flat contango (vx_front silently mirrored spot).
        """
        # currency + tradingClass disambiguate the CFE VX future; includeExpired
        # False so we only get live months back from reqContractDetails.
        template = Future(symbol="VX", exchange="CFE",
                          currency="USD", tradingClass="VX",
                          includeExpired=False)
        try:
            details = await self.ib.reqContractDetailsAsync(template)
        except Exception as e:
            print(f"[BRAIN] VX futures lookup failed ({e}) - will use spot VIX as fallback for strike pricing")
            return None
        if not details:
            print("[BRAIN] No VX futures found - will use spot VIX as fallback for strike pricing")
            return None
        today = date.today().strftime("%Y%m%d")
        live = sorted(
            [d.contract for d in details if d.contract.lastTradeDateOrContractMonth > today],
            key=lambda c: c.lastTradeDateOrContractMonth,
        )
        if not live:
            print("[BRAIN] All VX futures expired - will use spot VIX as fallback for strike pricing")
            return None
        front = live[0]
        # reqContractDetails already returns fully-specified contracts (with
        # conId), but qualify again defensively. If it still lacks a conId, do
        # NOT subscribe — that is exactly what triggers Error 200 on reqMktData.
        try:
            await self.ib.qualifyContractsAsync(front)
        except Exception as e:
            print(f"[BRAIN] VX front qualify failed ({e}) - falling back to spot VIX")
            return None
        if not getattr(front, "conId", 0):
            print("[BRAIN] VX front contract did not qualify (no conId) - falling back to spot VIX")
            return None
        print(
            f"[BRAIN] Front-month VX: {front.localSymbol} "
            f"(conId={front.conId}) expires {front.lastTradeDateOrContractMonth}"
        )
        return front

    async def subscribe(self):
        # Spot VIX (the mean-reversion signal source)
        vix = Index("VIX", "CBOE", "USD")
        await self.ib.qualifyContractsAsync(vix)
        self.vix_ticker = self.ib.reqMktData(vix, "", False, False)
        print("[BRAIN] Subscribed: VIX (spot)")

        # VVIX - vol of vol. Optional; some accounts lack the index data subscription.
        try:
            vvix = Index("VVIX", "CBOE", "USD")
            qualified = await self.ib.qualifyContractsAsync(vvix)
            if not qualified:
                print("[BRAIN] VVIX contract not found on CBOE — check IB contract search")
            else:
                self.vvix_ticker = self.ib.reqMktData(vvix, "233", False, False)
                print(f"[BRAIN] Subscribed: VVIX (conId={vvix.conId})")
        except Exception as e:
            print(f"[BRAIN] VVIX unavailable ({e}) - continuing without")

        # Front-month VX future (the TRUE underlying for VIX options)
        self.vx_front_contract = await self.resolve_front_vx()
        if self.vx_front_contract:
            self.vx_ticker = self.ib.reqMktData(self.vx_front_contract, "", False, False)
            print("[BRAIN] Subscribed: VX front-month future")

        # SPY for context (inverse intuition: SPY down -> VIX up)
        spy = Stock("SPY", "SMART", "USD")
        await self.ib.qualifyContractsAsync(spy)
        self.spy_ticker = self.ib.reqMktData(spy, "", False, False)
        print("[BRAIN] Subscribed: SPY (context)")

        # Resolve target VIX option expiry (today preferred, else nearest)
        await self.resolve_vix_expiry()

        await asyncio.sleep(3.0)  # let initial quotes settle
        self.refresh()

    async def resolve_vix_expiry(self):
        """Find the nearest VIX weekly option expiry (0DTE or nearest weekly, no monthlies).
        Weeklies reduce noise compared to monthlies for mean-reversion signals."""
        vix = Index("VIX", "CBOE", "USD")
        try:
            await self.ib.qualifyContractsAsync(vix)
            chains = await self.ib.reqSecDefOptParamsAsync(
                underlyingSymbol=vix.symbol,
                futFopExchange="CBOE",
                underlyingSecType="IND",
                underlyingConId=vix.conId,
            )
        except Exception as e:
            print(f"[BRAIN] VIX option chain lookup failed: {e}")
            return
        if not chains:
            print("[BRAIN] No VIX option chain returned. Check 'CBOE Index Options' subscription.")
            return
        chain = next((c for c in chains if c.exchange == "CBOE"), chains[0])
        today_str = date.today().strftime("%Y%m%d")
        # Prefer nearest available weekly (typically 0-21 DTE). Skip far-out monthlies (30+ DTE).
        valid = sorted([e for e in chain.expirations if e >= today_str])

        if not valid:
            print("[BRAIN] No VIX expirations available. Check chain freshness.")
            return

        # Use earliest available (should be nearest weekly or 0DTE)
        self.target_expiry = valid[0]
        self.vix_strikes = sorted(chain.strikes)
        is_today = (self.target_expiry == today_str)
        days_out = "0DTE" if is_today else f"{(date(int(self.target_expiry[:4]), int(self.target_expiry[4:6]), int(self.target_expiry[6:8])) - date.today()).days}DTE"
        print(
            f"[BRAIN] Target VIX expiry: {self.target_expiry} ({days_out}) - "
            f"{len(self.vix_strikes)} strikes from {self.vix_strikes[0]:.1f} to {self.vix_strikes[-1]:.1f}"
        )

    def _estimate_option_premium(
        self,
        side: str,
        strike: float,
        dte: int,
        live_bid: float = 0.0,
        live_ask: float = 0.0,
    ) -> tuple:
        """Estimate option premium, preferring live bid/ask over Black-Scholes.

        For entries we pay the ASK (we are the buyer, always filled at ask).
        For exits we receive the BID (we are the seller, always filled at bid).
        Black-Scholes is used as a fallback when live quotes are unavailable
        (pre-market, illiquid strikes, or no market data subscription).

        Args:
            side:     "PUT" or "CALL"
            strike:   strike price
            dte:      days to expiration
            live_bid: live bid from IB ticker (0 = unavailable)
            live_ask: live ask from IB ticker (0 = unavailable)

        Returns:
            (entry_cost, exit_estimate, spread, source)
            - entry_cost    : price we'd pay to enter (ask when live, B-S otherwise)
            - exit_estimate : price we'd receive to exit (bid when live, B-S otherwise)
            - spread        : bid/ask spread (0 when using B-S fallback)
            - source        : "LIVE" or "BS_FALLBACK"
        """
        # Use live quotes when both are valid and spread is reasonable
        has_live = (
            live_bid > 0.01
            and live_ask > 0.01
            and live_ask >= live_bid
            and (live_ask - live_bid) / live_ask < MAX_SPREAD_PCT
        )

        if has_live:
            spread = live_ask - live_bid
            midpoint = (live_bid + live_ask) / 2.0
            return live_ask, live_bid, spread, "LIVE"

        # Black-Scholes fallback
        S = self.snap.vx_front if self.snap.vx_front > 0 else self.snap.vix_spot
        K = strike
        T = max(dte, 0.5) / 365.0  # floor at half-day so 0DTE options retain intraday time value
        r = 0.04
        sigma = self.snap.vvix / 100.0 if self.snap.vvix > 0 else 0.60

        if side == "CALL":
            bs_val = black_scholes_call(S, K, T, r, sigma)
        else:
            bs_val = black_scholes_put(S, K, T, r, sigma)

        # B-S gives fair value; assume ~10% synthetic spread for cost estimate
        spread_est = bs_val * 0.10
        return bs_val + spread_est * 0.5, bs_val - spread_est * 0.5, spread_est, "BS_FALLBACK"

    def pick_atm_strike(self, side: str) -> Optional[float]:
        """Choose the ATM strike for the trade direction, with STRIKE_OFFSET applied.
        Anchor is the VX-front (actual underlying for VIX options).
        Falls back to spot VIX if VX futures unavailable (close enough for mean-reversion timing)."""
        if not self.vix_strikes or self.snap.vx_front <= 0:
            return None
        anchor = self.snap.vx_front
        atm = min(self.vix_strikes, key=lambda s: abs(s - anchor))
        if STRIKE_OFFSET == 0:
            return atm
        idx = self.vix_strikes.index(atm)
        # OTM in the trade direction:
        #   PUT trade -> OTM is BELOW spot -> lower strike
        #   CALL trade -> OTM is ABOVE spot -> higher strike
        delta = -STRIKE_OFFSET if side == "PUT" else STRIKE_OFFSET
        target_idx = max(0, min(len(self.vix_strikes) - 1, idx + delta))
        return self.vix_strikes[target_idx]

    # ── Snapshot maintenance ─────────────────────────────────────────
    def refresh(self):
        """Pull latest values from ib_insync tickers into the snapshot.
        If VX futures unavailable, use spot VIX as fallback for strike pricing."""
        def latest(t):
            if t is None:
                return None
            return t.last or t.close or t.marketPrice()

        v = latest(self.vix_ticker)
        if v and v > 0:
            self.snap.vix_spot = float(v)
            self.snap.vix_buffer.append(self.snap.vix_spot)

        v = latest(self.vvix_ticker)
        if v and v > 0:
            self.snap.vvix = float(v)

        v = latest(self.vx_ticker)
        if v and v > 0:
            self.snap.vx_front = float(v)
        elif self.snap.vix_spot > 0:
            # Fallback: use spot VIX if VX futures unavailable.
            # Not perfect (options price off futures, not spot), but close enough for
            # intraday mean-reversion signal timing.
            self.snap.vx_front = self.snap.vix_spot

        v = latest(self.spy_ticker)
        if v and v > 0:
            self.snap.spy = float(v)

        self.snap.last_update = time.time()

        # ── Feed SPY BBO snapshot to the live microstructure handler ──────────
        if self.spy_ticker is not None:
            spy_bid  = getattr(self.spy_ticker, "bid",  0) or 0
            spy_ask  = getattr(self.spy_ticker, "ask",  0) or 0
            spy_last = getattr(self.spy_ticker, "last", 0) or 0
            self.ms_handler.feed_observation(spy_last, spy_bid, spy_ask)

        # ── Regime classification — updates BB multiplier dynamically ─────────
        # Only classify once the buffer is warm enough for a meaningful mean.
        if len(self.snap.vix_buffer) >= 5:
            regime, multiplier = self.regime_classifier.classify(self.snap)
            if regime != self.current_regime:
                print(
                    f"[REGIME] {self.current_regime.value} → {regime.value}  "
                    f"BB_STD={multiplier:.1f}  "
                    f"[{self.regime_classifier.describe(regime)}]"
                )
                self.current_regime = regime
            # International regime widens (or tightens) the band on top of
            # the local VIX regime — scale, don't replace, the multiplier.
            self.snap.bb_std_multiplier = multiplier * self.intl_profile.bb_std_multiplier_scale

    # ── Display ───────────────────────────────────────────────────────
    def print_status(self):
        s = self.snap
        z = s.vix_zscore
        c = s.contango
        state = s.box_state
        c_tag = "contango (calm)" if c > 0 else "backwardation (stress)" if c < 0 else "flat"
        state_tag = {
            'no_data':     'warming up',
            'above_upper': 'BREAK ABOVE - puts setup',
            'upper_zone':  'upper zone (between mean+1std and band)',
            'mid':         'inside box (no entry)',
            'lower_zone':  'lower zone (between band and mean-1std)',
            'below_lower': 'BREAK BELOW - calls setup',
        }.get(state, state)
        now_et = datetime.now(ET).strftime("%H:%M:%S ET")

        regime_label = self.regime_classifier.describe(self.current_regime)
        print(f"\n{'='*78}")
        print(f"  VIX Range-Box Mean Reversion -- {now_et}")
        print(f"  Regime:      {self.current_regime.value:<16}  [{regime_label}]")
        intl_age = (time.time() - self._intl_last_ts) if self._intl_last_ts else float('inf')
        intl_stale_tag = " (STALE)" if intl_age > 180 else ""
        print(f"  Intl regime: {self.intl_regime.value:<16}  "
              f"sz×{self.intl_profile.position_size_mult:.2f} "
              f"z≥{self.intl_profile.signal_threshold_z:.2f} "
              f"sides={self.intl_profile.allowed_sides}{intl_stale_tag}")
        print(f"  BB_STD:      {s.bb_std_multiplier:.1f}σ  (dynamic — regime-adjusted)")
        print(f"  VIX spot:    {s.vix_spot:7.2f}   z={z:+.2f}")
        print(f"  Box upper:   {s.bb_upper:7.2f}   ({s.bb_std_multiplier:.1f}σ above mean)")
        print(f"  Box mean:    {s.vix_mean:7.2f}   (rolling {BB_PERIOD}-sample)")
        print(f"  Box lower:   {s.bb_lower:7.2f}   ({s.bb_std_multiplier:.1f}σ below mean)")
        print(f"  State:       [{state_tag}]")
        print(f"  VVIX:        {s.vvix:7.2f}")
        print(f"  VX front:    {s.vx_front:7.2f}   contango={c:+.2f} [{c_tag}]")
        print(f"  SPY (ctx):   {s.spy:7.2f}")
        slope = s.vix_slope
        slope_tag = "TRENDING UP" if slope > TREND_SLOPE_THRESHOLD else "TRENDING DOWN" if slope < -TREND_SLOPE_THRESHOLD else "flat/choppy"
        print(f"  Slope:       {slope:+.4f}   [{slope_tag}]")
        if self.trend_watch_start > 0:
            waited = (time.time() - self.trend_watch_start) / 60.0
            print(f"  Trend watch: {waited:.1f}m / {TREND_WATCH_MIN}m (delaying entry)")
        print(f"  Buffer:      {len(s.vix_buffer)}/{VIX_BUFFER_LEN} samples")
        print(f"  Target exp:  {self.target_expiry or 'unresolved'}")
        if self.hypo_positions:
            print(f"  WATCH-MODE positions ({len(self.hypo_positions)} open):")
            for p in self.hypo_positions:
                age_min = (time.time() - p.entry_time) / 60.0
                print(f"    {p.side:4s} {p.expiry} @{p.strike:5.1f} | entered VIX {p.entry_vix:.2f} (z{p.entry_zscore:+.2f}) | held {age_min:.1f}m")
        if self.completed_hypo:
            n = len(self.completed_hypo)
            wins = sum(1 for p in self.completed_hypo if p.get('pnl_vix', 0) > 0)
            print(f"  WATCH-MODE session: {n} round-trips, {wins} would-have-won (VIX-direction basis)")
        print(f"  Trading:     {'ENABLED' if ENABLE_TRADING else 'DISABLED (WATCH MODE - observing signals only)'}")
        print(f"{'='*78}\n")

    # ── Signal placeholder ────────────────────────────────────────────
    def _osi_symbol(self, pos: 'HypotheticalPosition') -> str:
        """Build OCC local_symbol for the Rust executor: VIX   YYMMDDP00020000"""
        right   = "P" if pos.side == "PUT" else "C"
        yymmdd  = pos.expiry[2:]                   # "20260521" → "260521"
        strike_int = int(round(pos.strike * 1000)) # 20.0 → 20000
        return f"{'VIX':<6s}{yymmdd}{right}{strike_int:08d}"

    def _send_signal(self, action: str, pos: 'HypotheticalPosition', limit_price: float):
        """Emit UDP order signal to the Rust executor (main.rs, port 25005).

        Format: ACTION,OSI_SYMBOL,LIMIT_PRICE,CONFIDENCE,TIMESTAMP
        Only fires when ENABLE_TRADING is True.
        """
        if not ENABLE_TRADING:
            return
        osi = self._osi_symbol(pos)
        msg = f"{action},{osi},{limit_price:.2f},1.0,{time.time()}"
        try:
            self.udp.sendto(msg.encode(), (UDP_IP, UDP_RUST_PORT))
            print(f"[SIGNAL] {msg}")
        except Exception as e:
            print(f"[SIGNAL ERROR] {e} — msg={msg}")

    # ── Loops ─────────────────────────────────────────────────────────
    def _is_rth(self) -> bool:
        """Is now within US regular trading hours (9:30-16:00 ET, Mon-Fri)?"""
        now = datetime.now(ET)
        if now.weekday() >= 5:
            return False
        return dtime(9, 30) <= now.time() < dtime(16, 0)

    def _vix_options_open(self) -> bool:
        """VIX index options trade on CBOE during two windows only (ET, Mon-Fri):
          Pre-market ETH : 3:00 AM – 9:15 AM
          RTH + after    : 9:30 AM – 4:15 PM
        No evening or overnight session exists for VIX index options.
        """
        now = datetime.now(ET)
        if now.weekday() >= 5:
            return False
        t = now.time()
        return dtime(3, 0) <= t < dtime(9, 15) or dtime(9, 30) <= t < dtime(16, 15)

    def _past_flatten_time(self) -> bool:
        """True when it's time to stop new entries and start closing open positions.

        Four distinct flatten windows:

          Morning ETH  (before 9:30)       → flatten at 9:13am before 9:15am ETH close.
          RTH          (9:30 - 16:00)      → flatten at 3:58pm before 4:00pm close.
          Post-close   (4:00pm - 4:15pm)   → flatten at 4:13pm; VIX options still live,
                                             uncertainty premium bleeds out fast post-close.
          After 4:15pm                     → always flatten, no VIX options available.

        The 9:13–9:30 gap is intentional: clear morning ETH positions, then let
        the buffer warm up before RTH entries begin at 9:30am.
        """
        now = datetime.now(ET)
        t   = now.time()

        # Morning ETH: flatten at 9:13am
        if t < dtime(9, 30):
            return t >= dtime(FLATTEN_HH, FLATTEN_MM)

        # RTH: flatten at 3:58pm
        if self._is_rth():
            return t >= dtime(RTH_FLATTEN_HH, RTH_FLATTEN_MM)

        # Post-close window (4:00–4:15 PM): VIX options still live — flatten at 4:13 PM.
        # VIX typically reverts hard as SPX options expire and uncertainty premium bleeds out.
        if t < dtime(16, 15):
            return t >= dtime(AFT_RTH_FLATTEN_HH, AFT_RTH_FLATTEN_MM)

        # After 4:15 PM: VIX options closed, no evening session.
        return True

    def _exit_ticks_required(self, pos: 'HypotheticalPosition') -> int:
        """How many consecutive inside-box ticks before we confirm the exit.

        Rules:
        - 0DTE: always exit on first tick (theta burns fast)
        - High DTE (>5): add +1 to every zone (time value is cheap, let it work)
        - Open explosion (9:30-9:35): 1 tick — moves are decisive
        - 11am spike window (10:45-11:30): 5 ticks — hold through multiple contractions
        - Midday (11:30-14:00): 4 ticks — contraction sequences common
        - Default: 3 ticks
        """
        t = datetime.now(ET).time()
        expiry_dt = datetime.strptime(pos.expiry, "%Y%m%d").date()
        dte = (expiry_dt - datetime.now(ET).date()).days

        if dte == 0:
            return 1  # 0DTE: theta is everything, don't hold when it reverts

        if t < OPEN_EXPLOSIVE_END:
            base = REVERT_TICKS_OPEN
        elif ELEVEN_SPIKE_START <= t < ELEVEN_SPIKE_END:
            base = REVERT_TICKS_ELEVEN
        elif t < MIDDAY_END:
            base = REVERT_TICKS_MIDDAY
        else:
            base = REVERT_TICKS_DEFAULT

        # High DTE: we can afford patience — add one extra confirmation tick
        if dte > 5:
            base += 1

        return base

    def _close_hypo_position(self, pos: 'HypotheticalPosition', reason: str):
        """Mark a WATCH-MODE position as closed, archive it, log with real option P&L."""
        exit_vix = self.snap.vix_spot

        # Calculate DTE remaining at exit
        expiry_dt = datetime.strptime(pos.expiry, "%Y%m%d").date()
        today = datetime.now(ET).date()
        dte = max((expiry_dt - today).days, 0)

        # Spread-aware exit: we receive the BID (not mid, not ask)
        # live_bid/ask unavailable at close time → B-S fallback gives conservative estimate
        _entry_cost, exit_bid_est, exit_spread, exit_source = self._estimate_option_premium(
            pos.side, pos.strike, dte
        )
        exit_premium = exit_bid_est   # we sell at the bid
        pos.exit_premium = exit_premium
        self._send_signal("SELL", pos, exit_bid_est)  # limit = bid (what we receive)

        # Real option P&L = what we sold it for - what we paid for it
        # For a long option: P&L = exit_premium - entry_premium
        premium_pnl = exit_premium - pos.entry_premium
        self.daily_pnl += premium_pnl

        # Also track VIX direction for analysis
        if pos.side == "PUT":
            pnl_vix = pos.entry_vix - exit_vix
        else:
            pnl_vix = exit_vix - pos.entry_vix

        held_min = (time.time() - pos.entry_time) / 60.0
        result = "WIN" if premium_pnl > 0 else "LOSS"

        print(
            f"[EXIT {pos.side}] VIX {exit_vix:.2f} | "
            f"Premium: {pos.entry_premium:.2f}->{exit_premium:.2f} ({result} ${premium_pnl:+.2f}) | "
            f"Direction dVIX={pnl_vix:+.2f} | held {held_min:.1f}m | reason: {reason}"
        )

        # ET-aware ISO timestamps (microsecond precision) for backtest replay
        entry_ts = datetime.fromtimestamp(pos.entry_time, ET).isoformat()
        exit_ts = datetime.now(ET).isoformat()
        # Determine session at entry time (RTH vs ETH) for post-session slicing
        entry_dt = datetime.fromtimestamp(pos.entry_time, ET)
        entry_session = "RTH" if (
            dtime(9, 30) <= entry_dt.time() < dtime(16, 0) and entry_dt.weekday() < 5
        ) else "ETH"

        trade_record = {
            "entry_timestamp": entry_ts,           # when position was opened (ET)
            "exit_timestamp": exit_ts,             # when position was closed (ET)
            "timestamp": exit_ts,                  # back-compat alias for exit
            "session": entry_session,              # "RTH" or "ETH" at entry time
            "side": pos.side, "strike": pos.strike, "expiry": pos.expiry,
            "entry_vix": pos.entry_vix, "exit_vix": exit_vix,
            "entry_zscore": pos.entry_zscore,
            "entry_premium": pos.entry_premium, "exit_premium": exit_premium,
            "exit_spread_est": exit_spread,        # spread cost at exit (B-S estimate)
            "premium_pnl": premium_pnl,            # REAL P&L (exit bid - entry ask)
            "pnl_vix": pnl_vix,                    # Direction P&L for reference
            "held_min": held_min, "reason": reason,
            "entry_reason": pos.reason,            # original entry trigger
            "entry_regime": getattr(pos, "entry_regime", "UNKNOWN"),  # intl regime at entry
        }
        self.completed_hypo.append(trade_record)
        self._log_trade_to_json(trade_record)
        self.hypo_positions.remove(pos)

    def _log_trade_to_json(self, trade_record):
        """Append trade to JSON log file for later analysis.

        Pinned to repo root (../.. from brain/) so the log persists
        in a known location regardless of where the brain is launched from.
        """
        log_file = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..", "..", "vix_trades.json"
        )
        log_file = os.path.normpath(log_file)
        try:
            if os.path.exists(log_file):
                with open(log_file, "r") as f:
                    trades = json.load(f)
            else:
                trades = []
            trades.append(trade_record)
            with open(log_file, "w") as f:
                json.dump(trades, f, indent=2)
        except Exception as e:
            print(f"[ERROR] Failed to log trade ({log_file}): {e}")

    def _session_tag(self) -> str:
        """Returns 'RTH' during regular trading hours, 'ETH' during extended."""
        return "RTH" if self._is_rth() else "ETH"

    def _open_hypo_position(
        self, side: str, reason: str,
        live_bid: float = 0.0, live_ask: float = 0.0
    ):
        """Record a WATCH-MODE 'WOULD ENTER' signal, including the strike we'd pick.

        live_bid / live_ask: pass from a pre-cached option ticker when available.
        Falls back to Black-Scholes when quotes are unavailable (0 = unavailable).
        """
        if not self.target_expiry:
            print(f"[BRAIN] Cannot fire {side} - target expiry not yet resolved.")
            return
        strike = self.pick_atm_strike(side)
        if strike is None:
            print(f"[BRAIN] Cannot fire {side} - no strikes loaded or VX-front unavailable.")
            return

        # ── Microstructure gate (live L2/tape) ────────────────────────────────
        # Bypassed when VVIX is in crisis territory — proxy signals invert.
        if self.ms_params.enabled and self.snap.vvix <= self.ms_params.crisis_vvix_threshold:
            fv = self.ms_handler.compute_features()
            ms_ok, ms_reason = StrategyBrain.check_entry(fv, side, self.ms_params)
            if not ms_ok:
                print(f"[MICRO] {side} blocked: {ms_reason}")
                return
        elif self.ms_params.enabled:
            print(f"[MICRO] crisis bypass (VVIX={self.snap.vvix:.1f} > {self.ms_params.crisis_vvix_threshold})")

        # Calculate DTE from expiry date
        expiry_dt = datetime.strptime(self.target_expiry, "%Y%m%d").date()
        today = datetime.now(ET).date()
        dte = (expiry_dt - today).days

        # Spread-aware premium: prefer live ask (what we pay), fall back to B-S
        entry_cost, exit_est, spread, source = self._estimate_option_premium(
            side, strike, dte, live_bid, live_ask
        )

        if entry_cost < MIN_ENTRY_PREMIUM:
            print(f"[BRAIN] {side} blocked — entry premium ${entry_cost:.4f} < min ${MIN_ENTRY_PREMIUM:.2f} (stale/zero quote)")
            return

        session = self._session_tag()
        pos = HypotheticalPosition(
            side=side,
            expiry=self.target_expiry,
            strike=strike,
            entry_vix=self.snap.vix_spot,
            entry_time=time.time(),
            entry_zscore=self.snap.vix_zscore,
            reason=reason,
            entry_premium=entry_cost,   # what we'd actually pay (ask price)
            entry_regime=self.intl_regime.value,  # live intl regime at entry
        )
        self.hypo_positions.append(pos)
        self.last_signal_time = time.time()
        self._send_signal("BUY", pos, entry_cost)   # limit = ask (what we pay)
        spread_info = f"bid={live_bid:.2f} ask={live_ask:.2f} spread={spread:.2f}" if source == "LIVE" else f"B-S={entry_cost:.2f} spread~{spread:.2f}"
        tag = "ENTER" if ENABLE_TRADING else "WOULD ENTER"
        print(
            f"[{tag} {side}] VIX {self.snap.vix_spot:.2f} (z{self.snap.vix_zscore:+.2f}) | "
            f"strike {strike:.1f} expiry {self.target_expiry} | {session} | "
            f"{spread_info} [{source}] | reason: {reason}"
        )

    async def signal_loop(self):
        """Range-box entry/exit decisions. WATCH MODE prints WOULD-ENTER/EXIT signals
        without firing real orders. Flip ENABLE_TRADING after observation."""
        _closed_logged = False
        while True:
            await asyncio.sleep(SIGNAL_LOOP_SEC)

            # ── Market calendar guard (intra-loop) ──────────────────────────
            closed, reason = _is_market_closed()
            if closed:
                if not _closed_logged:
                    nxt = _next_trading_day(datetime.now(ET).date())
                    print(f"[CALENDAR] Market closed ({reason}). "
                          f"Signal loop paused. Next trading day: {nxt}. "
                          f"Sleeping in 5-min intervals — Ctrl+C to stop.")
                    _closed_logged = True
                await asyncio.sleep(300)  # 5-min nap, then re-check
                continue
            _closed_logged = False  # reset when market re-opens
            # ────────────────────────────────────────────────────────────────

            self.refresh()

            # Reset daily P&L accumulator at the start of each new ET calendar day
            today_et = datetime.now(ET).strftime("%Y-%m-%d")
            if today_et != self._daily_pnl_date:
                if self._daily_pnl_date:
                    print(f"[RISK] New trading day — resetting daily P&L (was ${self.daily_pnl:+.2f})")
                self.daily_pnl = 0.0
                self._daily_pnl_date = today_et

            # Need a warm buffer before any signal can fire
            if len(self.snap.vix_buffer) < BB_PERIOD:
                continue
            if RTH_ONLY and not self._is_rth():
                continue

            now = time.time()
            state = self.snap.box_state

            # ── EOD flatten — also blocks new entries after flatten time ──
            if self._past_flatten_time():
                if self.hypo_positions:
                    for pos in list(self.hypo_positions):
                        pnl_vix = (pos.entry_vix - self.snap.vix_spot) if pos.side == "PUT" else (self.snap.vix_spot - pos.entry_vix)
                        if pnl_vix > 0:
                            print(f"[HOLD EXPIRY] {pos.side} is ITM (dVIX={pnl_vix:+.2f}) - letting expire")
                            self.hypo_positions.remove(pos)
                            entry_ts = datetime.fromtimestamp(pos.entry_time, ET).isoformat()
                            exit_ts = datetime.now(ET).isoformat()
                            held_to_expiry_record = {
                                "entry_timestamp": entry_ts,
                                "exit_timestamp": exit_ts,
                                "timestamp": exit_ts,
                                "side": pos.side, "strike": pos.strike, "expiry": pos.expiry,
                                "entry_vix": pos.entry_vix, "exit_vix": self.snap.vix_spot,
                                "entry_zscore": pos.entry_zscore,
                                "entry_premium": pos.entry_premium,
                                "pnl_vix": pnl_vix,
                                "held_min": (time.time() - pos.entry_time) / 60.0,
                                "reason": "held to expiration (ITM)",
                                "entry_reason": pos.reason,
                            }
                            self.completed_hypo.append(held_to_expiry_record)
                            self._log_trade_to_json(held_to_expiry_record)
                        else:
                            self._close_hypo_position(pos, reason="EOD flatten (OTM dump)")
                continue

            # ── Exit logic ────────────────────────────────────────────────────
            for pos in list(self.hypo_positions):
                vix = self.snap.vix_spot

                # Track direction P&L and peak
                curr_pnl = (pos.entry_vix - vix) if pos.side == "PUT" else (vix - pos.entry_vix)
                if curr_pnl > pos.peak_pnl_vix:
                    pos.peak_pnl_vix = curr_pnl

                # Stop-loss: premium fell too far from entry
                entry_p = pos.entry_premium
                if entry_p > 0:
                    _ec, curr_p, _sp, _src = self._estimate_option_premium(
                        pos.side, pos.strike,
                        max((datetime.strptime(pos.expiry, "%Y%m%d").date() - datetime.now(ET).date()).days, 0)
                    )
                    if (curr_p - entry_p) / entry_p < STOP_LOSS_PCT:
                        self._close_hypo_position(pos, reason=f"stop-loss premium {curr_p:.2f} vs entry {entry_p:.2f}")
                        continue

                # Is VIX currently inside the exit zone?
                in_zone = (
                    (pos.side == "PUT"  and vix <= self.snap.exit_zone_high) or
                    (pos.side == "CALL" and vix >= self.snap.exit_zone_low)
                )

                if in_zone:
                    pos.inside_box_ticks += 1
                else:
                    # Band re-expanded back in our favour — reset counter and hold
                    if pos.inside_box_ticks > 0:
                        print(
                            f"[HOLD {pos.side}] band re-expanded after {pos.inside_box_ticks} tick(s) "
                            f"inside — resetting, waiting for confirmed reversion"
                        )
                    pos.inside_box_ticks = 0


                # Peak give-back guard: if we had a real peak and gave too much back, take it
                giving_back = (
                    pos.peak_pnl_vix > 0.02 and
                    curr_pnl < pos.peak_pnl_vix * (1.0 - PEAK_GIVE_BACK_FRAC)
                )
                if giving_back:
                    self._close_hypo_position(
                        pos,
                        reason="peak give-back dVIX peak={:.3f} now={:.3f}".format(pos.peak_pnl_vix, curr_pnl)
                    )
                    continue

                # Confirmed reversion: N consecutive ticks inside exit zone
                required = self._exit_ticks_required(pos)
                if pos.inside_box_ticks >= required:
                    self._close_hypo_position(
                        pos,
                        reason="confirmed reversion ({}/{} ticks)".format(pos.inside_box_ticks, required)
                    )

            # ── Entry logic: only on band breaks ──────────────────────────
            # International regime overlay — kill switch + sizing/cooldown
            if not self.intl_profile.enable_trading:
                # Hard freeze from the tracker (e.g. GLOBAL_STRESS regime).
                continue
            intl_max_concurrent = min(MAX_CONCURRENT, self.intl_profile.max_concurrent)
            intl_cooldown_sec   = max(COOLDOWN_SEC,   self.intl_profile.cooldown_sec)

            if len(self.hypo_positions) >= intl_max_concurrent:
                continue
            if now - self.last_signal_time < intl_cooldown_sec:
                continue
            if self.daily_pnl <= DAILY_LOSS_LIMIT:
                print(f"[RISK] Daily loss limit hit (${self.daily_pnl:.2f} <= ${DAILY_LOSS_LIMIT:.2f}) — no new entries today")
                continue
            if not self._vix_options_open():
                continue  # midnight–3 AM and after 4:15 PM: VIX options closed
            band_width = self.snap.bb_upper - self.snap.bb_lower
            if band_width < MIN_BAND_WIDTH:
                continue  # bands too narrow — warm-up noise or VIX frozen, not a real signal
            if self.snap.vvix > 0 and self.snap.vvix > MAX_VVIX:
                continue  # explosive vol-of-vol regime — mean-reversion thesis breaks down
            if self.snap.vx_front > 0 and self.snap.vix_spot > 0:
                term_slope = (self.snap.vx_front - self.snap.vix_spot) / self.snap.vix_spot
                if term_slope < MIN_TERM_SLOPE:
                    continue  # deep backwardation — crisis regime, don't fade

            # Trend filter: wait TREND_WATCH_MIN before entering a trending move
            if self.snap.is_trending and state in ('above_upper', 'below_lower'):
                if self.trend_watch_start == 0:
                    self.trend_watch_start = now
                    slope_dir = "UP" if self.snap.vix_slope > 0 else "DOWN"
                    print("[TREND WATCH] VIX trending {} (slope={:+.4f}), waiting {}m before entering".format(
                        slope_dir, self.snap.vix_slope, TREND_WATCH_MIN))
                waited_min = (now - self.trend_watch_start) / 60.0
                if waited_min < TREND_WATCH_MIN:
                    continue
                print("[TREND WATCH] {:.1f}m elapsed — entering despite trend".format(waited_min))
            else:
                if self.trend_watch_start > 0:
                    print("[TREND WATCH] slope flattened, clearing watch timer")
                self.trend_watch_start = 0

            # Z-score gate from intl profile — require stronger signals in stress
            if abs(self.snap.vix_zscore) < self.intl_profile.signal_threshold_z:
                continue
            allowed = set(self.intl_profile.allowed_sides)

            if state == 'above_upper' and "PUT" in allowed:
                self._open_hypo_position(
                    "PUT",
                    reason="VIX {:.2f} > upper band {:.2f}".format(self.snap.vix_spot, self.snap.bb_upper),
                )
            elif state == 'below_lower' and "CALL" in allowed:
                self._open_hypo_position(
                    "CALL",
                    reason="VIX {:.2f} < lower band {:.2f}".format(self.snap.vix_spot, self.snap.bb_lower),
                )

            if ENABLE_TRADING and self.hypo_positions:
                pass  # TODO: real order placement

    async def intl_profile_listener(self):
        """Listen for TradingProfile broadcasts from international_regime_tracker.

        The tracker pushes a UDP datagram on every regime change and as a
        heartbeat every PROFILE_HEARTBEAT_SEC seconds.  We update
        self.intl_profile in place — the signal_loop() reads it on every
        iteration, so the next entry decision after a regime change uses
        the new profile."""
        loop = asyncio.get_event_loop()

        class _Protocol(asyncio.DatagramProtocol):
            def __init__(self, brain): self.brain = brain
            def datagram_received(self, data, addr):
                payload = parse_packet(data)
                if payload is None:
                    return
                seq = int(payload.get("seq", -1))
                if seq <= self.brain._intl_last_seq:
                    return  # duplicate / out-of-order
                new_regime  = regime_from_payload(payload)
                new_profile = profile_from_payload(payload)
                if new_regime != self.brain.intl_regime:
                    print(f"[INTL] {self.brain.intl_regime.value} → {new_regime.value}  "
                          f"sz×{new_profile.position_size_mult:.2f} "
                          f"z≥{new_profile.signal_threshold_z:.2f} "
                          f"sides={new_profile.allowed_sides} "
                          f"trade={'ON' if new_profile.enable_trading else 'OFF'}  "
                          f"[{payload.get('regime_label','')}]")
                self.brain.intl_regime  = new_regime
                self.brain.intl_profile = new_profile
                self.brain._intl_last_seq = seq
                self.brain._intl_last_ts  = float(payload.get("ts", 0.0))

        try:
            await loop.create_datagram_endpoint(
                lambda: _Protocol(self),
                local_addr=(PROFILE_UDP_HOST, PROFILE_UDP_PORT),
                reuse_port=False,
            )
            print(f"[INTL] listener bound to {PROFILE_UDP_HOST}:{PROFILE_UDP_PORT}")
        except OSError as e:
            print(f"[INTL] listener bind failed ({e}) — using bootstrapped profile only")

        # Keep the coroutine alive so asyncio.gather doesn't return early.
        while True:
            await asyncio.sleep(3600)

    async def status_loop(self):
        _closed_logged = False
        while True:
            await asyncio.sleep(STATUS_LOOP_SEC)

            # ── Market calendar guard (intra-loop) ──────────────────────────
            closed, reason = _is_market_closed()
            if closed:
                if not _closed_logged:
                    print(f"[CALENDAR] Status loop paused — market closed ({reason}).")
                    _closed_logged = True
                await asyncio.sleep(300)
                continue
            _closed_logged = False
            # ────────────────────────────────────────────────────────────────

            self.refresh()
            self.print_status()

    async def run(self):
        print("\n" + "="*72)
        print("  ATHENA VIX MEAN REVERSION BRAIN")
        print("  Strategy: Bollinger fade on VIX index options")
        print("  Regime classifier : ACTIVE (dynamic BB_STD)")
        print("  Spread-aware entry: ACTIVE (ask=entry  bid=exit)")
        print("  Session tagging   : ACTIVE (RTH / ETH per trade)")
        print("  Trading           : {}".format("ENABLED" if ENABLE_TRADING else "DISABLED (watch mode)"))
        print("  Flatten windows   : ETH {}:{:02d}  RTH {}:{:02d}  POST-CLOSE {}:{:02d}".format(
            FLATTEN_HH, FLATTEN_MM, RTH_FLATTEN_HH, RTH_FLATTEN_MM,
            AFT_RTH_FLATTEN_HH, AFT_RTH_FLATTEN_MM))
        print("="*72 + "\n")

        await self.connect()
        await self.subscribe()
        self.print_status()

        await asyncio.gather(
            self.status_loop(),
            self.signal_loop(),
            self.intl_profile_listener(),
        )


# ═════════════════════════════════════════════════════════════════════════════
# Market Calendar Guard
# Blocks the brain from running on weekends and US market holidays.
# If launched on a closed day it sleeps until 4:00 AM ET on the next trading
# day, then starts normally.  This prevents the brain from spinning against
# stale IB data all weekend and generating spurious signals.
# ═════════════════════════════════════════════════════════════════════════════

# NYSE/CBOE holiday schedule — update each year
_US_MARKET_HOLIDAYS: set[date] = {
    # 2025
    date(2025,  1,  1),  # New Year's Day
    date(2025,  1, 20),  # MLK Day
    date(2025,  2, 17),  # Presidents' Day
    date(2025,  4, 18),  # Good Friday
    date(2025,  5, 26),  # Memorial Day
    date(2025,  7,  4),  # Independence Day
    date(2025,  9,  1),  # Labor Day
    date(2025, 11, 27),  # Thanksgiving
    date(2025, 12, 25),  # Christmas
    # 2026
    date(2026,  1,  1),  # New Year's Day
    date(2026,  1, 19),  # MLK Day
    date(2026,  2, 16),  # Presidents' Day
    date(2026,  4,  3),  # Good Friday
    date(2026,  5, 25),  # Memorial Day
    date(2026,  7,  3),  # Independence Day (observed)
    date(2026,  9,  7),  # Labor Day
    date(2026, 11, 26),  # Thanksgiving
    date(2026, 12, 25),  # Christmas
}

def _next_trading_day(from_date: date) -> date:
    """Return the next calendar day that is a weekday and not a market holiday."""
    import datetime as _dt
    d = from_date + _dt.timedelta(days=1)
    while d.weekday() >= 5 or d in _US_MARKET_HOLIDAYS:
        d += _dt.timedelta(days=1)
    return d

def _is_market_closed() -> tuple[bool, str]:
    """Return (True, reason) if markets are closed right now, else (False, '')."""
    today = datetime.now(ET).date()
    if today.weekday() >= 5:
        return True, "weekend"
    if today in _US_MARKET_HOLIDAYS:
        return True, "market holiday"
    return False, ""


def _wait_for_market():
    """
    If today is a weekend or holiday, sleep until 04:00 ET on the next trading
    day, then return.  Prints a countdown so it's obvious what the process is
    doing if someone checks the window.
    """
    while True:
        now_et = datetime.now(ET)
        today  = now_et.date()
        is_weekend = today.weekday() >= 5          # Sat=5, Sun=6
 