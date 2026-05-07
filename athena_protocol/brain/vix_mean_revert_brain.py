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

Trading remains hard-disabled (ENABLE_TRADING=False) until the user verifies
WOULD-ENTER signals match expectations on real data. Order placement
(contract qualification, limit-price construction, fill tracking, exit
submission) is a separate next-build - this iteration provides the
SIGNAL LAYER only.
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
IB_CLIENT_ID = int(os.getenv("VIX_BRAIN_CLIENT_ID", "127"))

# ── UDP Signal Bus (compatible with existing executor) ────────────
UDP_IP        = os.getenv("ATHENA_UDP_IP", "127.0.0.1")
UDP_RUST_PORT = int(os.getenv("UDP_RUST_PORT", "5007"))

# ── Signal cadence ────────────────────────────────────────────────
VIX_BUFFER_LEN   = 60    # rolling buffer of VIX prints for stats (~last 30 min @ 30s refresh)
STATUS_LOOP_SEC  = 30    # heatmap print cadence
SIGNAL_LOOP_SEC  = 5     # entry/exit decision cadence

# ─────────────────────────────────────────────────────────────────
# STRATEGY RULES - Range-Box (Bollinger fade) on VIX
# ─────────────────────────────────────────────────────────────────
BB_PERIOD          = 20      # rolling samples for Bollinger mean+stdev
BB_STD_MULTIPLIER  = 2.0     # band width: mean - (BB_STD x std)
EXIT_BAND_TOL      = 1.0     # exit when VIX is within this many std of the mean
                             # (i.e. exit at mean - 1std - "back inside the box")
STRIKE_OFFSET      = 0       # 0=ATM (rounded to VX-front); +N=N strikes OTM
POSITION_CONTRACTS = 1       # contracts per fill (cash account, conservative)
STOP_LOSS_PCT      = -0.40   # exit if premium drops 40% from entry (kill bad fades)
COOLDOWN_SEC       = 180     # min time between successive entries (3 min)
MAX_CONCURRENT     = 1       # cap on open positions (cash account: 1)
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
PEAK_GIVE_BACK_FRAC = 0.55   # exit if current pnl < peak * (1 - 0.55)
# ─────────────────────────────────────────────────────────────────
ENABLE_TRADING = True  # PAPER TRADING - enabled for live signals
                        #              fire correctly for at least one session.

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
        """Upper Bollinger band. Touches/breaks here -> fade with PUTS."""
        if self.vix_stdev <= 0:
            return 0.0
        return self.vix_mean + BB_STD_MULTIPLIER * self.vix_stdev

    @property
    def bb_lower(self) -> float:
        """Lower Bollinger band. Touches/breaks here -> fade with CALLS."""
        if self.vix_stdev <= 0:
            return 0.0
        return max(0.0, self.vix_mean - BB_STD_MULTIPLIER * self.vix_stdev)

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

    # ── Connection / subscription ────────────────────────────────────
    async def connect(self):
        await self.ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID)
        self.ib.reqMarketDataType(1)
        print(f"[BRAIN] Connected to IB Gateway {IB_HOST}:{IB_PORT} (clientId={IB_CLIENT_ID})")

    async def resolve_front_vx(self) -> Optional[Future]:
        """Identify and qualify the front-month (nearest-expiry) VX future.
        Returns None if unavailable - strategy will fall back to spot VIX for pricing."""
        template = Future(symbol="VX", exchange="CFE")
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
        await self.ib.qualifyContractsAsync(front)
        print(
            f"[BRAIN] Front-month VX: {front.localSymbol} "
            f"expires {front.lastTradeDateOrContractMonth}"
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
            await self.ib.qualifyContractsAsync(vvix)
            self.vvix_ticker = self.ib.reqMktData(vvix, "", False, False)
            print("[BRAIN] Subscribed: VVIX")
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

    def _estimate_option_premium(self, side: str, strike: float, dte: int) -> float:
        """Estimate option premium using Black-Scholes.

        Args:
            side: "PUT" or "CALL"
            strike: strike price
            dte: days to expiration

        Returns: estimated option premium in VIX points
        """
        S = self.snap.vix_spot
        K = strike
        T = dte / 365.0  # time to expiration in years
        r = 0.04  # risk-free rate (approximate)
        sigma = self.snap.vvix / 100.0 if self.snap.vvix > 0 else 0.6  # VIX of VIX as vol proxy

        if side == "CALL":
            premium = black_scholes_call(S, K, T, r, sigma)
        else:
            premium = black_scholes_put(S, K, T, r, sigma)

        return premium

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

        print(f"\n{'='*78}")
        print(f"  VIX Range-Box Mean Reversion -- {now_et}")
        print(f"  VIX spot:    {s.vix_spot:7.2f}   z={z:+.2f}")
        print(f"  Box upper:   {s.bb_upper:7.2f}   ({BB_STD_MULTIPLIER} std above mean)")
        print(f"  Box mean:    {s.vix_mean:7.2f}   (rolling {BB_PERIOD}-sample)")
        print(f"  Box lower:   {s.bb_lower:7.2f}   ({BB_STD_MULTIPLIER} std below mean)")
        print(f"  State:       [{state_tag}]")
        print(f"  VVIX:        {s.vvix:7.2f}")
        print(f"  VX front:    {s.vx_front:7.2f}   contango={c:+.2f} [{c_tag}]")
        print(f"  SPY (ctx):   {s.spy:7.2f}")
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
    def _send_signal(self, action: str, right: str, strike_offset: int = 0):
        """Stub that constructs a UDP signal compatible with the existing executor.
        NOT WIRED into the loop - the signal_loop guards this behind ENABLE_TRADING.

        The full UDP packet shape (matching the executor's parser) must be
        finalized when the trading rules are specified - strike resolution,
        contract symbology for VIX options, and limit-price construction all
        depend on what the user actually wants.
        """
        # Placeholder payload - real one will resolve a real VIX option strike
        # off self.vx_front and emit `BUY,VIX_OPT_SYMBOL,LIMIT,...` to UDP.
        msg = f"{action},VIX_PENDING,{right},{strike_offset},{time.time()}"
        self.udp.sendto(msg.encode(), (UDP_IP, UDP_RUST_PORT))
        self.last_signal_time = time.time()
        print(f"[SIGNAL-STUB] would emit: {msg}")

    # ── Loops ─────────────────────────────────────────────────────────
    def _is_rth(self) -> bool:
        """Is now within US regular trading hours (9:30-16:00 ET, Mon-Fri)?"""
        now = datetime.now(ET)
        if now.weekday() >= 5:
            return False
        return dtime(9, 30) <= now.time() < dtime(16, 0)

    def _past_flatten_time(self) -> bool:
        now = datetime.now(ET)
        return now.time() >= dtime(FLATTEN_HH, FLATTEN_MM)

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

        # Estimate exit premium (what we'd receive)
        exit_premium = self._estimate_option_premium(pos.side, pos.strike, dte)
        pos.exit_premium = exit_premium

        # Real option P&L = what we sold it for - what we paid for it
        # For a long option: P&L = exit_premium - entry_premium
        premium_pnl = exit_premium - pos.entry_premium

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
        trade_record = {
            "entry_timestamp": entry_ts,           # when position was opened (ET)
            "exit_timestamp": exit_ts,             # when position was closed (ET)
            "timestamp": exit_ts,                  # back-compat alias for exit
            "side": pos.side, "strike": pos.strike, "expiry": pos.expiry,
            "entry_vix": pos.entry_vix, "exit_vix": exit_vix,
            "entry_zscore": pos.entry_zscore,
            "entry_premium": pos.entry_premium, "exit_premium": exit_premium,
            "premium_pnl": premium_pnl,            # REAL P&L
            "pnl_vix": pnl_vix,                    # Direction P&L for reference
            "held_min": held_min, "reason": reason,
            "entry_reason": pos.reason,            # original entry trigger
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

    def _open_hypo_position(self, side: str, reason: str):
        """Record a WATCH-MODE 'WOULD ENTER' signal, including the strike we'd pick."""
        if not self.target_expiry:
            print(f"[BRAIN] Cannot fire {side} - target expiry not yet resolved.")
            return
        strike = self.pick_atm_strike(side)
        if strike is None:
            print(f"[BRAIN] Cannot fire {side} - no strikes loaded or VX-front unavailable.")
            return

        # Calculate DTE from expiry date
        expiry_dt = datetime.strptime(self.target_expiry, "%Y%m%d").date()
        today = datetime.now(ET).date()
        dte = (expiry_dt - today).days

        # Estimate entry premium (what we'd pay)
        entry_premium = self._estimate_option_premium(side, strike, dte)

        pos = HypotheticalPosition(
            side=side,
            expiry=self.target_expiry,
            strike=strike,
            entry_vix=self.snap.vix_spot,
            entry_time=time.time(),
            entry_zscore=self.snap.vix_zscore,
            reason=reason,
            entry_premium=entry_premium,
        )
        self.hypo_positions.append(pos)
        self.last_signal_time = time.time()
        print(
            f"[WOULD ENTER {side}] VIX {self.snap.vix_spot:.2f} (z{self.snap.vix_zscore:+.2f}) | "
            f"strike {strike:.1f} expiry {self.target_expiry} | reason: {reason}"
        )

    async def signal_loop(self):
        """Range-box entry/exit decisions. WATCH MODE prints WOULD-ENTER/EXIT signals
        without firing real orders. Flip ENABLE_TRADING after observation."""
        while True:
            await asyncio.sleep(SIGNAL_LOOP_SEC)
            self.refresh()

            # Need a warm buffer before any signal can fire
            if len(self.snap.vix_buffer) < BB_PERIOD:
                continue
            if RTH_ONLY and not self._is_rth():
                continue

            now = time.time()
            state = self.snap.box_state

            # ── EOD flatten ───────────────────────────────────────────
            if self._past_flatten_time() and self.hypo_positions:
                for pos in list(self.hypo_positions):
                    # Check if position is ITM (profitable) - if so, hold for expiration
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
                        # OTM or breakeven - close it to stop bleeding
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
                    curr_p = self._estimate_option_premium(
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
                        reason=f"peak give-back dVIX peak={pos.peak_pnl_vix:+.3f} now={curr_pnl:+.3f}"
                    )
                    continue

                # Confirmed reversion: N consecutive ticks inside exit zone
                required = self._exit_ticks_required(pos)
                if pos.inside_box_ticks >= required:
                    self._close_hypo_position(
                        pos,
                        reason=f"confirmed reversion ({pos.inside_box_ticks}/{required} ticks)"
                    )

            # ── Entry logic: only on band breaks ──────────────────────
            if len(self.hypo_positions) >= MAX_CONCURRENT:
                continue
            if now - self.last_signal_time < COOLDOWN_SEC:
                continue

            if state == 'above_upper':
                self._open_hypo_position(
                    "PUT",
                    reason=f"VIX {self.snap.vix_spot:.2f} > upper band {self.snap.bb_upper:.2f}",
                )
            elif state == 'below_lower':
                self._open_hypo_position(
                    "CALL",
                    reason=f"VIX {self.snap.vix_spot:.2f} < lower band {self.snap.bb_lower:.2f}",
                )

            # Real-trading branch (gated). Reuses the strike/expiry resolution above
            # via the WATCH-MODE entry - when ENABLE_TRADING flips, replace
            # _open_hypo_position with a real order-placement call.
            if ENABLE_TRADING and self.hypo_positions:
                # TODO: order placement - qualify VIX option contract for
                # (target_expiry, strike, right=PUT/CALL), build limit-price
                # from snapshot bid/ask, fire UDP signal to executor.
                pass

    async def status_loop(self):
        while True:
            await asyncio.sleep(STATUS_LOOP_SEC)
            self.refresh()
            self.print_status()

    async def run(self):
        print(f"\n{'='*72}")
        print( "  ATHENA VIX MEAN REVERSION BRAIN")
        print( "  Strategy: mean reversion on VIX index options")
        print(f"  Trading: {'ENABLED' if ENABLE_TRADING else 'DISABLED (watch mode)'}")
        print(f"{'='*72}\n")

        await self.connect()
        await self.subscribe()
        self.print_status()

        await asyncio.gather(
            self.status_loop(),
            self.signal_loop(),
        )


if __name__ == "__main__":
    brain = VixMeanRevertBrain()
    try:
        _loop.run_until_complete(brain.run())
    except KeyboardInterrupt:
        print("\n[BRAIN] Stopped by user.")
