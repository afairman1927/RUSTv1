"""
Athena Dual-Instrument Brain  (VIX + SPX)
──────────────────────────────────────────
7-Signal system. When VIX is quiet, SPX is the play.
One brain, two instruments, zero idle capital.

VIX SIGNALS (validated by 6-month backtest)
  1. Morning PUT    : 10am VIX spike >10% -> fade to noon
  2. Slingshot CALL : VIX breaks prior day low -> bounce call
  3. Slingshot PUT  : Phase 2 -- crash from the slingshot peak
  4. Afternoon PUT  : 2pm VIX spike >5% -> fade to 4:15pm
  5. EOD PUT        : 4:15pm mechanical dehedge window

SPX SIGNALS (powered by Synthetic VIX GPU engine)
  6. SPX Delta CALL : Synthetic VIX < Real CBOE -> SPX rallying -> SPX calls
  7. SPX Delta PUT  : Synthetic VIX > Real CBOE -> SPX dropping -> SPX puts

PRE-MARKET (9:25am)
  GPU Day Classifier (PyTorch / CUDA) -- sets session mode:
    SPIKE      -> bias VIX puts on spikes
    SLINGSHOT  -> bias VIX calls on prior low breaks + phase 2 puts
    BOTH       -> all signals active
    NEUTRAL    -> SPX-only mode (VIX is flat = SPX is trending)

INTER-PROCESS COMMS
  Listens on UDP 5006 for SYNTH_VIX broadcasts from synthetic_vix_engine.py
  Sends orders on UDP 5005 to Rust execution engine

Client ID : 120
Python 3.14 compatible.
"""

import asyncio
import math
import os
import socket
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import Enum, auto
from typing import Optional, List, Dict
import threading

_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)

import numpy as np
import pytz
from dotenv import load_dotenv
from ib_insync import IB, Index, Option, util

util.patchAsyncio()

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

# ── GPU classifier import (graceful fallback) ─────────────────────────────────
try:
    import torch
    import torch.nn as nn
    CUDA_AVAILABLE = torch.cuda.is_available()
    DEVICE = torch.device("cuda" if CUDA_AVAILABLE else "cpu")
    print(f"[VIX BRAIN] GPU: {'RTX 4060 CUDA' if CUDA_AVAILABLE else 'CPU fallback'}")
except ImportError:
    torch = None
    CUDA_AVAILABLE = False
    DEVICE = None
    print("[VIX BRAIN] PyTorch not found — using rule-based classifier.")

# ── Config ────────────────────────────────────────────────────────────────────
IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = 120

UDP_IP       = os.getenv("ATHENA_UDP_IP",  "127.0.0.1")
UDP_PORT     = int(os.getenv("ATHENA_UDP_PORT", "5005"))
UDP_VIX_PORT = 5006   # Receive synthetic VIX from GPU engine

EST = pytz.timezone("US/Eastern")

# Strategy thresholds (validated by backtest)
MORNING_SPIKE_THRESHOLD    = 10.0   # % above prior close by 10am → PUTS
AFTERNOON_SPIKE_THRESHOLD  =  5.0   # % above 1pm baseline by 2pm → PUTS
SLINGSHOT_BREAK_PCT        =  0.5   # % below prior day low → CALLS
MAX_SPREAD_PCT             =  0.30  # skip if spread > 30% of bid
MAX_POSITION_AGE_SEC       = 1800   # 30 minutes max hold before culling
LADDER_RUNGS               =  3     # strike rungs per signal
CULL_INTERVAL_SEC          =   30   # async cull check frequency
EOD_PUT_ENTRY_HOUR         =   15   # 3:55pm: last-call EOD put
EOD_PUT_ENTRY_MINUTE       =   55
VIX_HIGH_REGIME            =   20   # VIX >= 20 = elevated fear (fat pitch)

# SPX strategy thresholds
SPX_DELTA_TRIGGER          =  0.15  # Synthetic VIX delta must exceed this to fire SPX signal
SPX_DELTA_CONFIRM_COUNT    =  2     # Consecutive readings above trigger to confirm
SPX_POSITION_AGE_SEC       = 900    # 15 min max hold for SPX scalps
SPX_ATM_WING               = 3      # ±3 strikes around ATM

# ── Enums ─────────────────────────────────────────────────────────────────────

class SessionMode(Enum):
    SPIKE     = "SPIKE"      # bias puts on VIX spikes
    SLINGSHOT = "SLINGSHOT"  # bias calls on prior low breaks
    BOTH      = "BOTH"       # all signals active
    NEUTRAL   = "NEUTRAL"    # wait and watch

class SignalType(Enum):
    MORNING_PUT    = "MORN_PUT"
    SLINGSHOT_CALL = "SL_CALL"
    SLINGSHOT_PUT  = "SL_PUT"
    AFTERNOON_PUT  = "AFTN_PUT"
    EOD_PUT        = "EOD_PUT"
    SPX_DELTA_CALL = "SPX_DCALL"  # Synthetic VIX < Real → SPX rallying
    SPX_DELTA_PUT  = "SPX_DPUT"   # Synthetic VIX > Real → SPX dropping

# ── GPU Day Classifier ────────────────────────────────────────────────────────

class VixDayClassifierNet:
    """
    3-layer MLP: [es_overnight, vix_vs_20ma, vvix_level, term_slope, weekday] → 4 classes
    Runs on CUDA (RTX 4060) when available. Falls back to rule-based on CPU.
    Model can be trained once we have labeled historical data.
    """
    # Class labels matching SessionMode
    CLASSES = [SessionMode.SPIKE, SessionMode.SLINGSHOT, SessionMode.BOTH, SessionMode.NEUTRAL]

    def __init__(self):
        self.model = None
        self.model_path = os.path.join(os.path.dirname(__file__), "vix_classifier.pt")
        if torch is not None:
            self._build_model()
            self._load_weights()

    def _build_model(self):
        """5 inputs → 32 → 16 → 4 softmax. Tiny — runs in <0.1ms on 4060."""
        self.model = torch.nn.Sequential(
            torch.nn.Linear(5, 32),
            torch.nn.ReLU(),
            torch.nn.Linear(32, 16),
            torch.nn.ReLU(),
            torch.nn.Linear(16, 4),
            torch.nn.Softmax(dim=-1),
        ).to(DEVICE)

    def _load_weights(self):
        if os.path.exists(self.model_path):
            self.model.load_state_dict(torch.load(self.model_path, map_location=DEVICE))
            self.model.eval()
            print(f"[CLASSIFIER] Loaded weights from {self.model_path}")
        else:
            print(f"[CLASSIFIER] No trained weights found — using rule-based fallback until model is trained.")

    def classify(self,
                 es_overnight_pct: float,
                 vix_vs_20ma: float,
                 vvix_level: float,
                 term_slope: float,
                 weekday: int) -> SessionMode:
        """
        Run GPU inference if model is trained, otherwise rule-based fallback.
        Args:
            es_overnight_pct : ES futures move from prior close to 9:25am (e.g. -1.5)
            vix_vs_20ma      : VIX / VIX_20MA ratio (e.g. 1.12 = 12% above MA)
            vvix_level       : Current VVIX value (vol-of-vol)
            term_slope       : VIX front month - back month (negative = contango)
            weekday          : 0=Mon ... 4=Fri
        """
        if torch is not None and self.model is not None and os.path.exists(self.model_path):
            features = torch.tensor(
                [[es_overnight_pct, vix_vs_20ma, vvix_level, term_slope, float(weekday)]],
                dtype=torch.float32
            ).to(DEVICE)
            with torch.no_grad():
                probs = self.model(features)
            idx = int(probs.argmax(dim=-1).item())
            mode = self.CLASSES[idx]
            print(f"[CLASSIFIER] GPU inference → {mode.value}  probs={probs.cpu().numpy()}")
            return mode

        # ── Rule-based fallback ────────────────────────────────────────────
        is_spike_env    = es_overnight_pct < -1.0 and vix_vs_20ma > 1.05
        is_slingshot    = vix_vs_20ma < 0.98 and es_overnight_pct > -0.5
        is_both         = es_overnight_pct < -0.5 and vix_vs_20ma > 1.0

        if is_spike_env:
            mode = SessionMode.SPIKE
        elif is_slingshot:
            mode = SessionMode.SLINGSHOT
        elif is_both:
            mode = SessionMode.BOTH
        else:
            mode = SessionMode.BOTH  # Default: all signals active, let market decide

        print(f"[CLASSIFIER] Rule-based → {mode.value}")
        return mode


# ── Position Tracking ─────────────────────────────────────────────────────────

@dataclass
class VixLadderRung:
    """One position in the ladder."""
    contract:    object
    signal_key:  str
    signal_type: SignalType
    phase:       int          # 1 = call bounce, 2 = put crash from peak
    entry_time:  float        # epoch seconds
    limit_price: float
    bid:         float
    ask:         float
    trigger_vix: float        # VIX level at signal trigger
    peak_vix:    float = 0.0  # for phase 2 PUT, the peak we're fading
    max_age_sec: int = MAX_POSITION_AGE_SEC
    active:      bool = True


class PositionLadder:
    """Tracks all live VIX option rungs and manages capital recycling."""

    def __init__(self):
        self.rungs: List[VixLadderRung] = []
        self.capital_deployed: float = 0.0

    def add(self, rung: VixLadderRung):
        self.rungs.append(rung)
        print(f"[LADDER] +++ {rung.signal_type.value} {rung.signal_key} lmt={rung.limit_price:.2f}")

    def remove(self, rung: VixLadderRung, reason: str):
        rung.active = False
        print(f"[LADDER] --- {rung.signal_type.value} {rung.signal_key}  CULL: {reason}")

    def active_rungs(self) -> List[VixLadderRung]:
        return [r for r in self.rungs if r.active]

    def has_active(self, signal_type: SignalType, phase: int = 1) -> bool:
        return any(r.signal_type == signal_type and r.phase == phase
                   for r in self.active_rungs())

    def phase_1_entries(self) -> List[VixLadderRung]:
        return [r for r in self.active_rungs()
                if r.signal_type == SignalType.SLINGSHOT_CALL and r.phase == 1]

    def cleanup(self):
        self.rungs = [r for r in self.rungs if r.active]


# ── IB Global State ───────────────────────────────────────────────────────────

ib     = IB()
ladder = PositionLadder()
classifier = VixDayClassifierNet()

# Cached at startup
vix_bars        = None    # streaming 5-min VIX bars
prior_day_low   = None    # yesterday's VIX low
prior_day_close = None    # yesterday's VIX close
session_mode    = SessionMode.BOTH
vix_20ma        = None    # 20-bar EMA of VIX close
option_cache:  Dict[str, list] = {}  # VIX: right+strike → (contract, ticker)
spx_option_cache: Dict[str, list] = {}  # SPX: right+strike → (contract, ticker)

# Phase 2 tracking: when a slingshot call peaks, flag for put entry
slingshot_peak_vix     = None
slingshot_peak_flagged = False

morning_spike_entry_fired  = False
afternoon_spike_fired      = False
eod_put_fired              = False
spx_delta_call_fired       = False
spx_delta_put_fired        = False

# Synthetic VIX state (fed via UDP from synthetic_vix_engine.py)
synth_vix_value   = 0.0    # latest synthetic VIX
real_vix_value    = 0.0    # latest real CBOE VIX
synth_vix_delta   = 0.0    # synthetic - real (positive = fear leading)
synth_vix_deltas: List[float] = []  # rolling window for confirmation
SYNTH_DELTA_WINDOW = 10    # keep last N delta readings


# ── Helpers ───────────────────────────────────────────────────────────────────

def now_est() -> datetime:
    return datetime.now(EST)

def is_valid_price(v) -> bool:
    try:
        return v is not None and math.isfinite(float(v)) and float(v) > 0
    except (TypeError, ValueError):
        return False

def spread_pct(bid, ask) -> float:
    if not is_valid_price(bid) or bid == 0:
        return 999.0
    return (ask - bid) / bid

def signal_key_for(contract) -> str:
    return (f"{contract.symbol}"
            f"{contract.lastTradeDateOrContractMonth}"
            f"{contract.right}"
            f"{int(contract.strike * 1000):08d}")

async def wait_for_vix_price(ticker, timeout=10.0) -> Optional[float]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        mid = ticker.midpoint()
        if is_valid_price(mid):
            return float(mid)
        if is_valid_price(ticker.last):
            return float(ticker.last)
        await asyncio.sleep(0.2)
    return None

def send_signal(sock: socket.socket, action: str, rung: VixLadderRung):
    sp = spread_pct(rung.bid, rung.ask)
    bid_sz = 10
    ask_sz = 10
    msg = (f"{action},{rung.signal_key},{rung.limit_price:.2f},"
           f"{sp:.4f},{rung.bid:.2f},{rung.ask:.2f},"
           f"{bid_sz},{ask_sz},{int(time.time() * 1000)}")
    sock.sendto(msg.encode(), (UDP_IP, UDP_PORT))
    print(f"[VIX BRAIN] >>> {action}: {msg}")

def send_close(sock: socket.socket, key: str):
    msg = f"SELL,{key},0,0,0,0,0,0,{int(time.time() * 1000)}"
    sock.sendto(msg.encode(), (UDP_IP, UDP_PORT))
    print(f"[VIX BRAIN] >>> SELL: {key}")

def calc_ema(values: list, period: int) -> list:
    if not values or period <= 0:
        return []
    k = 2.0 / (period + 1)
    ema = [values[0]]
    for v in values[1:]:
        ema.append(v * k + ema[-1] * (1 - k))
    return ema


# ── Pre-Market Day Classification ─────────────────────────────────────────────

async def run_premarket_classification() -> SessionMode:
    """
    9:25am: fetch indicators and classify the session.
    Falls back to BOTH if data is unavailable.
    """
    global vix_20ma, prior_day_close

    try:
        # ES futures overnight move
        es = ib.reqMktData(
            ib.qualifiedContracts(
                *(await ib.qualifyContractsAsync(
                    __import__('ib_insync').Future("ES", "202506", "CME")))
            )[0], "", False, False
        ) if False else None  # Skip ES lookup if not available, use rule fallback

        # VIX 20-day MA from historical bars
        vix_contract = Index("VIX", "CBOE")
        hist = await ib.reqHistoricalDataAsync(
            vix_contract,
            endDateTime="",
            durationStr="30 D",
            barSizeSetting="1 day",
            whatToShow="TRADES",
            useRTH=True,
        )

        if hist and len(hist) >= 20:
            closes = [b.close for b in hist]
            lows   = [b.low   for b in hist]
            ema20  = calc_ema(closes, 20)
            vix_20ma = ema20[-1]
            prior_day_close = closes[-1]
            global prior_day_low
            prior_day_low = lows[-1]

            current_vix_approx = closes[-1]
            vix_vs_ma = current_vix_approx / vix_20ma if vix_20ma else 1.0

            wday = now_est().weekday()
            mode = classifier.classify(
                es_overnight_pct = 0.0,     # Will wire ES futures later
                vix_vs_20ma      = vix_vs_ma,
                vvix_level       = 90.0,    # Will wire VVIX later
                term_slope       = 0.0,     # Will wire VIX futures later
                weekday          = wday,
            )
            print(f"[VIX BRAIN] Pre-market: VIX={current_vix_approx:.2f}  "
                  f"20MA={vix_20ma:.2f}  ratio={vix_vs_ma:.2f}  Mode={mode.value}")
            return mode

    except Exception as e:
        print(f"[VIX BRAIN] Pre-market classification error: {e}")

    print("[VIX BRAIN] Pre-market: defaulting to BOTH mode.")
    return SessionMode.BOTH


# ── Option Contract Setup ─────────────────────────────────────────────────────

async def setup_vix_options(vix_spot: float) -> None:
    """Pre-cache a strike ladder of VIX call and put contracts."""
    global option_cache

    vix_contract = Index("VIX", "CBOE")
    chains = await ib.reqSecDefOptParamsAsync("VIX", "", "IND", 0)
    if not chains:
        print("[VIX BRAIN] No VIX option chains found!")
        return

    # Pick the nearest-expiry (0DTE or near-zero)
    chain = next((c for c in chains if c.exchange == "CBOE"), chains[0])
    today = date.today()

    def exp_date(s):
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))

    # Nearest expiry that's at least today (0DTE friendly)
    expirations = sorted(chain.expirations, key=exp_date)
    front_exp   = next((e for e in expirations if exp_date(e) >= today), expirations[0])
    print(f"[VIX BRAIN] Using expiry: {front_exp}  (0DTE/near-DTE)")

    # Build a ladder: ATM ± 2 strikes
    all_strikes  = sorted(chain.strikes)
    atm_strike   = min(all_strikes, key=lambda s: abs(s - vix_spot))
    atm_idx      = all_strikes.index(atm_strike)
    ladder_strikes = all_strikes[max(0, atm_idx - 2): atm_idx + 3]

    print(f"[VIX BRAIN] Spot={vix_spot:.2f}  ATM={atm_strike}  "
          f"Ladder={ladder_strikes}")

    for strike in ladder_strikes:
        for right in ("C", "P"):
            opt = Option("VIX", front_exp, strike, right, "CBOE")
            qualified = await ib.qualifyContractsAsync(opt)
            if not qualified:
                continue
            contract = qualified[0]
            ticker   = ib.reqMktData(contract, "", False, False)
            key = f"{right}{strike}"
            option_cache[key] = (contract, ticker)
            sk  = signal_key_for(contract)
            print(f"[VIX BRAIN] Cached {right} ${strike}  key={sk}")

    await asyncio.sleep(1.5)  # Let quotes settle


async def setup_spx_options(spx_spot: float) -> None:
    """Pre-cache SPX 0DTE option contracts for directional plays."""
    global spx_option_cache

    chains = await ib.reqSecDefOptParamsAsync("SPX", "", "IND", 0)
    if not chains:
        print("[SPX] No SPX option chains found!")
        return

    chain = next((c for c in chains if c.exchange in ("SPXW", "CBOE")), chains[0])
    today = date.today()

    def exp_date(s):
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))

    # 0DTE: today's expiry, or nearest future
    expirations = sorted(chain.expirations, key=exp_date)
    front_exp = next((e for e in expirations if exp_date(e) >= today), expirations[0])
    print(f"[SPX] Using expiry: {front_exp}")

    # ATM ± SPX_ATM_WING strikes
    all_strikes = sorted(chain.strikes)
    atm = min(all_strikes, key=lambda s: abs(s - spx_spot))
    atm_idx = all_strikes.index(atm)
    wing = all_strikes[max(0, atm_idx - SPX_ATM_WING): atm_idx + SPX_ATM_WING + 1]

    print(f"[SPX] Spot={spx_spot:.0f}  ATM={atm}  Strikes={[int(s) for s in wing]}")

    for strike in wing:
        for right in ("C", "P"):
            opt = Option("SPX", front_exp, strike, right, chain.exchange)
            qualified = await ib.qualifyContractsAsync(opt)
            if not qualified:
                continue
            contract = qualified[0]
            ticker   = ib.reqMktData(contract, "", False, False)
            key = f"SPX_{right}{int(strike)}"
            spx_option_cache[key] = (contract, ticker)
            print(f"[SPX] Cached {right} ${strike}")

    await asyncio.sleep(1.5)


# ── Cull Engine ───────────────────────────────────────────────────────────────

async def cull_engine(sock: socket.socket) -> None:
    """
    Runs independently every CULL_INTERVAL_SEC.
    Kills positions that are:
      - Too old (stale)
      - Too wide (illiquid)
      - Invalidated (VIX moved against the thesis)
    """
    print("[CULL] Async cull engine started.")
    while True:
        await asyncio.sleep(CULL_INTERVAL_SEC)
        now = time.time()
        vix_now = _current_vix()

        for rung in ladder.active_rungs():
            reason = None

            # 1. Age check
            age = now - rung.entry_time
            if age > rung.max_age_sec:
                reason = f"STALE ({age/60:.1f} min)"

            # 2. Thesis invalidation
            elif rung.signal_type == SignalType.SLINGSHOT_CALL and vix_now:
                # If VIX drops 2% below trigger, the slingshot failed
                if vix_now < rung.trigger_vix * 0.98:
                    reason = f"SLINGSHOT_FAIL (vix={vix_now:.2f} < trigger={rung.trigger_vix:.2f})"

            elif rung.signal_type == SignalType.SLINGSHOT_PUT and vix_now:
                # If VIX recovers back above peak, the crash failed
                if vix_now > rung.peak_vix * 1.02:
                    reason = f"CRASH_FAIL (vix={vix_now:.2f} > peak={rung.peak_vix:.2f})"

            elif rung.signal_type in (SignalType.MORNING_PUT, SignalType.AFTERNOON_PUT) and vix_now:
                # If VIX re-spikes above trigger, put thesis failed
                if vix_now > rung.trigger_vix * 1.05:
                    reason = f"SPIKE_EXTENDED (vix={vix_now:.2f})"

            # SPX directional: delta flipped against us
            elif rung.signal_type == SignalType.SPX_DELTA_CALL:
                # Bought SPX calls expecting rally. If delta flips positive (VIX leading up), cut.
                if synth_vix_delta > SPX_DELTA_TRIGGER:
                    reason = f"SPX_DELTA_FLIP (delta={synth_vix_delta:+.3f}, VIX leading UP)"

            elif rung.signal_type == SignalType.SPX_DELTA_PUT:
                # Bought SPX puts expecting drop. If delta flips negative (VIX dropping), cut.
                if synth_vix_delta < -SPX_DELTA_TRIGGER:
                    reason = f"SPX_DELTA_FLIP (delta={synth_vix_delta:+.3f}, VIX dropping)"

            if reason:
                ladder.remove(rung, reason)
                send_close(sock, rung.signal_key)

        ladder.cleanup()


def _current_vix() -> Optional[float]:
    """Get latest VIX close from streaming bars."""
    if vix_bars and len(vix_bars) > 0:
        return float(vix_bars[-1].close)
    return None


# ── Signal Detectors ──────────────────────────────────────────────────────────

def detect_morning_spike(bars) -> Optional[float]:
    """
    Signal 1: If VIX is >MORNING_SPIKE_THRESHOLD% above prior close at 10am → PUT.
    Returns spike_pct if triggered, None otherwise.
    """
    if prior_day_close is None or not bars:
        return None
    t = datetime.fromtimestamp(bars[-1].date.timestamp(), tz=EST)
    if not (10 <= t.hour <= 10 and t.minute <= 30):
        return None
    current = bars[-1].close
    spike = (current - prior_day_close) / prior_day_close * 100.0
    if spike >= MORNING_SPIKE_THRESHOLD:
        return spike
    return None


def detect_slingshot(bars) -> Optional[float]:
    """
    Signal 2: If today's low dips SLINGSHOT_BREAK_PCT% below prior_day_low → CALL.
    Returns break_pct if triggered, None otherwise.
    """
    if prior_day_low is None or not bars:
        return None
    current_low = bars[-1].low
    break_pct = (prior_day_low - current_low) / prior_day_low * 100.0
    if break_pct >= SLINGSHOT_BREAK_PCT:
        return break_pct
    return None


def detect_slingshot_peak(bars) -> Optional[float]:
    """
    Signal 3: Monitors for VIX momentum exhaustion after a slingshot.
    Returns peak estimate if VIX appears to be rolling over.
    """
    if len(bars) < 3:
        return None
    recent = [b.close for b in bars[-3:]]
    # Momentum dying: 3rd bar below 2nd bar = rollover starting
    if recent[-1] < recent[-2] and recent[-2] >= recent[-3]:
        return recent[-2]  # The bar before the rollover = approx peak
    return None


def detect_afternoon_spike(bars) -> Optional[float]:
    """
    Signal 4: 1pm→2pm VIX spike >AFTERNOON_SPIKE_THRESHOLD% → PUT.
    """
    if not bars:
        return None
    t_now = datetime.fromtimestamp(bars[-1].date.timestamp(), tz=EST)
    if not (14 <= t_now.hour <= 14 and t_now.minute <= 30):
        return None
    # Find the 1pm bar
    bars_1pm = [b for b in bars if datetime.fromtimestamp(
        b.date.timestamp(), tz=EST).hour == 13]
    if not bars_1pm:
        return None
    vix_1pm = bars_1pm[-1].close
    vix_now = bars[-1].close
    spike = (vix_now - vix_1pm) / vix_1pm * 100.0
    if spike >= AFTERNOON_SPIKE_THRESHOLD:
        return spike
    return None


def detect_eod_put() -> bool:
    """
    Signal 5: 3:55pm on elevated VIX day → PUT for 4:15pm dehedge window.
    """
    t = now_est()
    vix_now = _current_vix()
    return (t.hour == EOD_PUT_ENTRY_HOUR
            and t.minute >= EOD_PUT_ENTRY_MINUTE
            and vix_now is not None
            and vix_now >= VIX_HIGH_REGIME)


# ── SPX Signal Detectors (powered by Synthetic VIX GPU delta) ─────────────────

def detect_spx_delta_call() -> Optional[float]:
    """
    Signal 6: Synthetic VIX < Real CBOE by >SPX_DELTA_TRIGGER for
    SPX_DELTA_CONFIRM_COUNT consecutive readings.
    Means: SPX option market is pricing LESS fear than CBOE shows.
    SPX is rallying ahead of the print. BUY SPX CALLS.
    """
    if len(synth_vix_deltas) < SPX_DELTA_CONFIRM_COUNT:
        return None
    recent = synth_vix_deltas[-SPX_DELTA_CONFIRM_COUNT:]
    if all(d < -SPX_DELTA_TRIGGER for d in recent):
        avg_delta = sum(recent) / len(recent)
        return avg_delta
    return None


def detect_spx_delta_put() -> Optional[float]:
    """
    Signal 7: Synthetic VIX > Real CBOE by >SPX_DELTA_TRIGGER for
    SPX_DELTA_CONFIRM_COUNT consecutive readings.
    Means: SPX option market is pricing MORE fear than CBOE shows.
    SPX is about to drop. BUY SPX PUTS.
    """
    if len(synth_vix_deltas) < SPX_DELTA_CONFIRM_COUNT:
        return None
    recent = synth_vix_deltas[-SPX_DELTA_CONFIRM_COUNT:]
    if all(d > SPX_DELTA_TRIGGER for d in recent):
        avg_delta = sum(recent) / len(recent)
        return avg_delta
    return None


def vix_signals_quiet() -> bool:
    """Are any VIX signals currently active? If not, SPX is the play."""
    vix_types = {SignalType.MORNING_PUT, SignalType.SLINGSHOT_CALL,
                 SignalType.SLINGSHOT_PUT, SignalType.AFTERNOON_PUT, SignalType.EOD_PUT}
    return not any(r.signal_type in vix_types for r in ladder.active_rungs())


# ── Synthetic VIX UDP Listener (background thread) ────────────────────────────

def synth_vix_listener():
    """
    Runs in a background thread. Listens for SYNTH_VIX broadcasts from
    synthetic_vix_engine.py on UDP 5006.
    Format: SYNTH_VIX,<synthetic>,<real>,<delta>,<ts_ms>
    """
    global synth_vix_value, real_vix_value, synth_vix_delta, synth_vix_deltas

    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((UDP_IP, UDP_VIX_PORT))
    listener.settimeout(5.0)
    print(f"[SYNTH VIX LISTENER] Listening on UDP {UDP_IP}:{UDP_VIX_PORT}")

    while True:
        try:
            data, addr = listener.recvfrom(1024)
            parts = data.decode().split(",")
            if parts[0] == "SYNTH_VIX" and len(parts) >= 5:
                synth_vix_value = float(parts[1])
                real_vix_value  = float(parts[2])
                synth_vix_delta = float(parts[3])
                synth_vix_deltas.append(synth_vix_delta)
                if len(synth_vix_deltas) > SYNTH_DELTA_WINDOW:
                    synth_vix_deltas.pop(0)
        except socket.timeout:
            continue
        except Exception:
            continue


# ── Option entry helper ───────────────────────────────────────────────────────

def best_option(right: str, spot: float, cache: dict = None, prefer_itm: bool = False):
    """
    Find best cached contract for the given right from the specified cache.
    For calls: prefer ATM or slightly ITM
    For puts:  prefer ATM
    """
    if cache is None:
        cache = option_cache
    candidates = []
    prefix = right if not any(k.startswith("SPX_") for k in cache) else f"SPX_{right}"
    for key, (contract, ticker) in cache.items():
        if right == "C" and not (key.startswith("C") or key.startswith("SPX_C")):
            continue
        if right == "P" and not (key.startswith("P") or key.startswith("SPX_P")):
            continue
        bid = ticker.bid
        ask = ticker.ask
        if not is_valid_price(bid) or not is_valid_price(ask):
            continue
        if spread_pct(bid, ask) > MAX_SPREAD_PCT:
            continue
        candidates.append((contract, ticker, bid, ask))

    if not candidates:
        return None, None, None, None

    # Sort by strike proximity to spot
    candidates.sort(key=lambda x: abs(x[0].strike - spot))
    contract, ticker, bid, ask = candidates[0]
    return contract, ticker, float(bid), float(ask)


def build_rung(contract, ticker, bid, ask, signal_type, trigger_vix, phase=1, peak_vix=0.0):
    key = signal_key_for(contract)
    limit = round(float(bid), 2)  # Rest at bid -- spread scalper
    max_age = SPX_POSITION_AGE_SEC if signal_type in (SignalType.SPX_DELTA_CALL, SignalType.SPX_DELTA_PUT) else MAX_POSITION_AGE_SEC
    return VixLadderRung(
        contract    = contract,
        signal_key  = key,
        signal_type = signal_type,
        phase       = phase,
        entry_time  = time.time(),
        limit_price = limit,
        bid         = bid,
        ask         = ask,
        trigger_vix = trigger_vix,
        peak_vix    = peak_vix,
        max_age_sec = max_age,
    )


# ── Quote Broadcast ───────────────────────────────────────────────────────────

def broadcast_quotes(sock: socket.socket):
    """Keep Rust exit engine updated with live quotes for all cached options."""
    now_ms = int(time.time() * 1000)
    for key, (contract, ticker) in option_cache.items():
        bid = ticker.bid
        ask = ticker.ask
        if is_valid_price(bid) and is_valid_price(ask):
            sk  = signal_key_for(contract)
            msg = f"QUOTE,{sk},0,0,{bid:.2f},{ask:.2f},0,0,{now_ms}"
            sock.sendto(msg.encode(), (UDP_IP, UDP_PORT))


# ── Main Strategy Loop ────────────────────────────────────────────────────────

async def loop_strategy(sock: socket.socket) -> None:
    global morning_spike_entry_fired, afternoon_spike_fired, eod_put_fired
    global slingshot_peak_vix, slingshot_peak_flagged, session_mode

    print("[VIX BRAIN] Strategy loop started.")
    flatten_sent = False

    while True:
        await asyncio.sleep(5)
        t = now_est()

        # ── Hard stop at 4:20pm ──────────────────────────────────────────────
        if t.hour >= 16 and t.minute >= 20:
            if not flatten_sent:
                print("[VIX BRAIN] 4:20pm — session end. Flattening all.")
                sock.sendto(b"FLATTEN_ALL", (UDP_IP, UDP_PORT))
                flatten_sent = True
            await asyncio.sleep(30)
            continue
        flatten_sent = False

        # ── Only trade between 9:35am and 4:15pm ────────────────────────────
        if not (9 <= t.hour <= 16):
            continue
        if t.hour == 9 and t.minute < 35:
            continue

        bars = vix_bars
        if not bars or len(bars) < 5:
            print("[VIX BRAIN] Waiting for VIX bar data...")
            continue

        vix_now = bars[-1].close

        # Broadcast live quotes to Rust exit engine
        broadcast_quotes(sock)

        # ── SIGNAL 1: Morning PUT ────────────────────────────────────────────
        if (not morning_spike_entry_fired
                and session_mode in (SessionMode.SPIKE, SessionMode.BOTH)):
            spike = detect_morning_spike(bars)
            if spike:
                print(f"[VIX BRAIN] SIGNAL 1: Morning PUT | spike={spike:.1f}%")
                contract, ticker, bid, ask = best_option("P", vix_now)
                if contract:
                    rung = build_rung(contract, ticker, bid, ask,
                                      SignalType.MORNING_PUT, vix_now)
                    ladder.add(rung)
                    send_signal(sock, "BUY", rung)
                    morning_spike_entry_fired = True

        # ── SIGNAL 2: Slingshot CALL ─────────────────────────────────────────
        if (not ladder.has_active(SignalType.SLINGSHOT_CALL)
                and session_mode in (SessionMode.SLINGSHOT, SessionMode.BOTH)):
            break_pct = detect_slingshot(bars)
            if break_pct:
                print(f"[VIX BRAIN] SIGNAL 2: Slingshot CALL | break={break_pct:.2f}%")
                contract, ticker, bid, ask = best_option("C", vix_now)
                if contract:
                    rung = build_rung(contract, ticker, bid, ask,
                                      SignalType.SLINGSHOT_CALL, vix_now, phase=1)
                    ladder.add(rung)
                    send_signal(sock, "BUY", rung)
                    slingshot_peak_flagged = False  # Reset phase 2 watch

        # ── SIGNAL 3: Slingshot PUT (Phase 2) ───────────────────────────────
        # Watch for the slingshot peak to roll over after a phase 1 call
        if (ladder.has_active(SignalType.SLINGSHOT_CALL)
                and not ladder.has_active(SignalType.SLINGSHOT_PUT)
                and session_mode in (SessionMode.SLINGSHOT, SessionMode.BOTH)):
            peak = detect_slingshot_peak(bars)
            if peak and peak > (prior_day_low or 0):
                print(f"[VIX BRAIN] SIGNAL 3: Slingshot PUT (Phase 2) | peak={peak:.2f}")
                contract, ticker, bid, ask = best_option("P", vix_now)
                if contract:
                    rung = build_rung(contract, ticker, bid, ask,
                                      SignalType.SLINGSHOT_PUT, vix_now,
                                      phase=2, peak_vix=peak)
                    ladder.add(rung)
                    send_signal(sock, "BUY", rung)

        # ── SIGNAL 4: Afternoon PUT ──────────────────────────────────────────
        if (not afternoon_spike_fired
                and session_mode in (SessionMode.SPIKE, SessionMode.BOTH)):
            spike = detect_afternoon_spike(bars)
            if spike:
                print(f"[VIX BRAIN] SIGNAL 4: Afternoon PUT | spike={spike:.1f}%")
                contract, ticker, bid, ask = best_option("P", vix_now)
                if contract:
                    rung = build_rung(contract, ticker, bid, ask,
                                      SignalType.AFTERNOON_PUT, vix_now)
                    rung.max_age_sec = 5400  # Hold to 4:15pm (1.5hr)
                    ladder.add(rung)
                    send_signal(sock, "BUY", rung)
                    afternoon_spike_fired = True

        # ── SIGNAL 5: EOD PUT ────────────────────────────────────────────────
        if not eod_put_fired and detect_eod_put():
            print(f"[VIX BRAIN] SIGNAL 5: EOD PUT | vix={vix_now:.2f} (4:15 dehedge)")
            contract, ticker, bid, ask = best_option("P", vix_now)
            if contract:
                rung = build_rung(contract, ticker, bid, ask,
                                  SignalType.EOD_PUT, vix_now)
                rung.max_age_sec = 1200  # Max 20 min — must exit by 4:15
                ladder.add(rung)
                send_signal(sock, "BUY", rung)
                eod_put_fired = True

        # ── SIGNAL 6: SPX Delta CALL ─────────────────────────────────────────
        # When VIX signals are quiet AND synthetic VIX shows SPX rallying
        if (not spx_delta_call_fired
                and not ladder.has_active(SignalType.SPX_DELTA_PUT)
                and (vix_signals_quiet() or session_mode == SessionMode.NEUTRAL)):
            delta = detect_spx_delta_call()
            if delta is not None:
                print(f"[BRAIN] SIGNAL 6: SPX CALL | synth_delta={delta:+.3f} (SPX rallying)")
                contract, ticker, bid, ask = best_option("C", 0.0, cache=spx_option_cache)
                if contract:
                    rung = build_rung(contract, ticker, bid, ask,
                                      SignalType.SPX_DELTA_CALL, synth_vix_value)
                    ladder.add(rung)
                    send_signal(sock, "BUY", rung)
                    spx_delta_call_fired = True

        # ── SIGNAL 7: SPX Delta PUT ──────────────────────────────────────────
        if (not spx_delta_put_fired
                and not ladder.has_active(SignalType.SPX_DELTA_CALL)
                and (vix_signals_quiet() or session_mode == SessionMode.NEUTRAL)):
            delta = detect_spx_delta_put()
            if delta is not None:
                print(f"[BRAIN] SIGNAL 7: SPX PUT  | synth_delta={delta:+.3f} (SPX dropping)")
                contract, ticker, bid, ask = best_option("P", 0.0, cache=spx_option_cache)
                if contract:
                    rung = build_rung(contract, ticker, bid, ask,
                                      SignalType.SPX_DELTA_PUT, synth_vix_value)
                    ladder.add(rung)
                    send_signal(sock, "BUY", rung)
                    spx_delta_put_fired = True

        # Reset SPX delta flags after positions close (allow re-entry)
        if spx_delta_call_fired and not ladder.has_active(SignalType.SPX_DELTA_CALL):
            spx_delta_call_fired = False
        if spx_delta_put_fired and not ladder.has_active(SignalType.SPX_DELTA_PUT):
            spx_delta_put_fired = False

        # Log heartbeat
        active = ladder.active_rungs()
        vix_active = [r for r in active if not r.signal_type.value.startswith("SPX")]
        spx_active = [r for r in active if r.signal_type.value.startswith("SPX")]
        if active:
            delta_str = f"  SynthDelta={synth_vix_delta:+.3f}" if synth_vix_value > 0 else ""
            print(f"[BRAIN] VIX={vix_now:.2f}  VIX_rungs={len(vix_active)}  SPX_rungs={len(spx_active)}{delta_str}")


# ── Entry Point ───────────────────────────────────────────────────────────────

async def main() -> None:
    global vix_bars, session_mode, prior_day_low

    print("=" * 64)
    print("  ATHENA BRAIN  |  VIX + SPX  |  7 Signals  |  GPU")
    if CUDA_AVAILABLE:
        print("  GPU: RTX 4060 CUDA -- Day Classifier + Synthetic VIX")
    else:
        print("  GPU: CPU fallback -- Rule-based classifier")
    print(f"  Gateway: {IB_HOST}:{IB_PORT}  ClientID={IB_CLIENT_ID}")
    print(f"  VIX Signals: 1-5 | SPX Signals: 6-7 | Synthetic VIX UDP:{UDP_VIX_PORT}")
    print("=" * 64)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    while True: # Infinite reconnection loop
        try:
            print(f"[VIX BRAIN] Connecting to IBKR at {IB_HOST}:{IB_PORT}...")
            await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=10)
            print("[VIX BRAIN] Connected.")
            ib.reqMarketDataType(1)   # 1=Live

            # Pre-market classification
            t = now_est()
            session_mode = await run_premarket_classification()
            print(f"[VIX BRAIN] Session Mode: {session_mode.value}")

            # Subscribe to live VIX bars
            vix_contract = Index("VIX", "CBOE")
            await ib.qualifyContractsAsync(vix_contract)

            vix_bars = ib.reqHistoricalData(
                vix_contract,
                endDateTime="",
                durationStr="3600 S",
                barSizeSetting="5 mins",
                whatToShow="TRADES",
                useRTH=False,
                keepUpToDate=True,
            )
            print("[VIX BRAIN] VIX 5-min bars streaming.")
            await asyncio.sleep(2)

            # Get spot price and pre-cache option ladder
            spot_ticker = ib.reqMktData(vix_contract, "", False, False)
            await asyncio.sleep(1.5)
            vix_spot = spot_ticker.last or spot_ticker.close or _current_vix() or 20.0
            ib.cancelMktData(vix_contract)

            await setup_vix_options(float(vix_spot))

            # Setup SPX options
            spx_contract = Index("SPX", "CBOE")
            await ib.qualifyContractsAsync(spx_contract)
            spx_ticker = ib.reqMktData(spx_contract, "", False, False)
            await asyncio.sleep(1.5)
            spx_spot = spx_ticker.last or spx_ticker.close or 5200.0
            ib.cancelMktData(spx_contract)
            print(f"[BRAIN] SPX spot: {spx_spot:.0f}")
            await setup_spx_options(float(spx_spot))

            # Start background listeners if not already running
            if not any(t.name == "SynthVixListener" for t in threading.enumerate()):
                threading.Thread(target=synth_vix_listener, daemon=True, name="SynthVixListener").start()

            # Start cull engine if not already running
            # (Note: in a production version we should track this task)
            asyncio.create_task(cull_engine(sock))

            # Run main strategy loop
            await loop_strategy(sock)

        except (ConnectionRefusedError, socket.error, Exception) as e:
            print(f"[VIX BRAIN] Connection Error or Crash: {e}")
            if ib.isConnected():
                ib.disconnect()
            print("[VIX BRAIN] Retrying in 10 seconds...")
            await asyncio.sleep(10)
        finally:
            if ib.isConnected():
                ib.disconnect()

    sock.close()


if __name__ == "__main__":
    try:
        _loop.run_until_complete(main())
    except KeyboardInterrupt:
        print("\n[VIX BRAIN] Interrupted.")
    finally:
        _loop.close()
