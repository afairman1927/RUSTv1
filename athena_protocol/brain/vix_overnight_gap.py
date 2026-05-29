"""
Athena Overnight Gap Brain
===========================
Exploits the structural VIX gap at 9:30 AM RTH open.

Strategy:
  - The VIX price when one session closes is almost never where it opens next session.
  - 61% of nights VIX moves >0.5 pts. Avg abs gap: 0.96 VIX pts = ~$57-77/contract.
  - When prior day VIX was FLAT, overnight gap reverses 79% of the time.
  - Best entry window: 4:00-5:30 AM ET (Asia just closed, Europe confirming).
  - Hard exit: 9:30 AM ET sharp — hit the open explosion, don't wait.

Entry Signal Hierarchy:
  1. VX front-month futures vs VIX spot (best predictor — trades 24/6)
  2. /ES (SPX futures) overnight direction — proxy for risk-on/off
  3. Bollinger band position of current VIX relative to overnight session
  4. Prior session trend direction (flat → strongest reversal edge)

ClientID: 129 (unique — does not conflict with intraday brain on 128)

Run modes:
  - Automatic: runs 3:30 PM → 10:00 AM ET continuously
  - Manual:    pass --enter-now to force immediate entry for testing

Usage:
    python vix_overnight_gap.py
    python vix_overnight_gap.py --enter-now --side PUT  # force entry for testing
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import statistics
import socket
import struct
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from ib_insync import IB, Index, Option, Future, util

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("GAP")
util.logToConsole(logging.WARNING)

# ── Constants ──────────────────────────────────────────────────────────────────
IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = int(os.getenv("GAP_BRAIN_CLIENT_ID", "129"))

UDP_IP        = os.getenv("ATHENA_UDP_IP", "127.0.0.1")
UDP_RUST_PORT = int(os.getenv("UDP_RUST_PORT", "5007"))

ET = ZoneInfo("America/New_York")

# ── Entry/exit windows ─────────────────────────────────────────────────────────
# Primary entry: 4:00-5:30 AM ET (Asia closed, Europe open and confirming)
ENTRY_START_HH, ENTRY_START_MM = 4, 0
ENTRY_END_HH,   ENTRY_END_MM   = 5, 30

# Secondary entry: 3:30-4:15 PM ET (just after US close, VX futures signal)
PM_ENTRY_START_HH, PM_ENTRY_START_MM = 15, 30
PM_ENTRY_END_HH,   PM_ENTRY_END_MM   = 16, 15

# Hard exit: 9:30 AM ET (RTH open)
EXIT_HH, EXIT_MM = 9, 30

# Safety backstop: if position still open at 9:45, dump it regardless
BACKSTOP_HH, BACKSTOP_MM = 9, 45

# ── Strategy parameters ────────────────────────────────────────────────────────
BB_PERIOD        = 20          # Bollinger band lookback (bars)
BB_STD_MULT      = 1.8         # Tighter than intraday — overnight gaps are more predictable
MIN_ZSCORE       = 1.5         # Min z-score for overnight entry (lower than intraday)
VX_BIAS_THRESH   = 0.30        # VX_front - VIX_spot: > +0.30 = UP bias, < -0.30 = DOWN bias
ES_MOVE_THRESH   = 0.30        # SPX futures %chg from prev close to count as directional
COOLDOWN_SEC     = 900         # 15 min between entry attempts
MAX_HOLD_HOURS   = 18          # Safety: close position after 18h if not already closed

# ── Trade record ───────────────────────────────────────────────────────────────
TRADES_FILE = Path(__file__).parent.parent.parent / "vix_overnight_trades.json"


# ── Black-Scholes premium estimate ────────────────────────────────────────────
def bs_premium(vix_spot: float, strike: float, tte_days: float, iv: float = 0.85, r: float = 0.045) -> float:
    T = tte_days / 365.0
    if T <= 0:
        return max(0.0, vix_spot - strike)
    d1 = (math.log(vix_spot / strike) + (r + 0.5 * iv ** 2) * T) / (iv * math.sqrt(T))
    d2 = d1 - iv * math.sqrt(T)
    def N(x):
        return 0.5 * (1 + math.erf(x / math.sqrt(2)))
    call = vix_spot * N(d1) - strike * math.exp(-r * T) * N(d2)
    put  = call - vix_spot + strike * math.exp(-r * T)
    return max(0.01, call if vix_spot >= strike else put)


# ── UDP signal sender ──────────────────────────────────────────────────────────
def send_udp(signal: dict):
    try:
        payload = json.dumps(signal).encode()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(payload, (UDP_IP, UDP_RUST_PORT))
    except Exception as e:
        log.warning(f"[UDP] Send failed: {e}")


# ── Regime scoring ─────────────────────────────────────────────────────────────
@dataclass
class OvernightSignal:
    vix_spot:     float = 0.0
    vx_front:     float = 0.0
    es_chg_pct:   float = 0.0    # SPX futures % change from prev close
    vix_mean:     float = 0.0    # rolling mean of overnight VIX bars
    vix_std:      float = 0.0
    zscore:       float = 0.0
    prior_trend:  str   = "flat" # "rising" | "falling" | "flat"
    vx_bias:      str   = "flat" # "up" | "down" | "flat"
    es_bias:      str   = "flat" # "up" | "down" | "flat"
    recommended:  str   = "none" # "PUT" | "CALL" | "none"
    confidence:   int   = 0      # 0-3 signals aligned
    strike:       float = 0.0
    expiry:       str   = ""


def score_signal(sig: OvernightSignal) -> OvernightSignal:
    """
    Combine VX bias, ES bias, and prior trend to produce a direction recommendation.

    Logic:
      - VX_front > VIX_spot by VX_BIAS_THRESH → market pricing VIX higher → PUT edge
      - VX_front < VIX_spot by VX_BIAS_THRESH → market pricing VIX lower  → CALL edge
      - /ES down → risk-off → VIX likely higher → PUT edge
      - /ES up   → risk-on  → VIX likely lower  → CALL edge
      - Prior day flat → strong reversal tendency (79%) → use Bollinger z-score to decide
      - Prior day falling → mean reversion UP expected overnight → PUT edge
      - Prior day rising  → mean reversion DOWN expected overnight → CALL edge

    Confidence = number of signals aligned (0-3).
    """
    put_score  = 0
    call_score = 0

    # VX futures bias
    contango = sig.vx_front - sig.vix_spot
    if contango > VX_BIAS_THRESH:
        sig.vx_bias = "up"
        put_score += 1
    elif contango < -VX_BIAS_THRESH:
        sig.vx_bias = "down"
        call_score += 1
    else:
        sig.vx_bias = "flat"

    # ES (SPX futures) bias
    if sig.es_chg_pct < -ES_MOVE_THRESH:
        sig.es_bias = "down"   # equities falling → risk-off → VIX UP
        put_score += 1
    elif sig.es_chg_pct > ES_MOVE_THRESH:
        sig.es_bias = "up"     # equities rising  → risk-on  → VIX DOWN
        call_score += 1
    else:
        sig.es_bias = "flat"

    # Prior trend (mean-reversion tendency)
    if sig.prior_trend == "falling":
        put_score += 1    # VIX fell yesterday → likely bounces overnight
    elif sig.prior_trend == "rising":
        call_score += 1   # VIX rose yesterday → likely compresses overnight

    # Bollinger z-score
    if sig.zscore > MIN_ZSCORE:
        put_score += 1    # VIX above band during overnight → fade the spike
    elif sig.zscore < -MIN_ZSCORE:
        call_score += 1   # VIX below band → fade the dip

    if put_score > call_score:
        sig.recommended = "PUT"
        sig.confidence = put_score
    elif call_score > put_score:
        sig.recommended = "CALL"
        sig.confidence = call_score
    else:
        sig.recommended = "none"
        sig.confidence = 0

    return sig


# ── Position dataclass ─────────────────────────────────────────────────────────
@dataclass
class OvernightPosition:
    side:              str
    strike:            float
    expiry:            str
    entry_vix:         float
    entry_premium_est: float
    entry_time:        str
    signal:            OvernightSignal
    peak_premium:      float = 0.0
    entry_zscore:      float = 0.0


# ── Main brain ─────────────────────────────────────────────────────────────────
class OvernightGapBrain:

    def __init__(self, force_entry_side: Optional[str] = None):
        self.ib               = IB()
        self.vix_buffer       = deque(maxlen=BB_PERIOD * 3)
        self.position: Optional[OvernightPosition] = None
        self.last_entry_time  = 0.0
        self.session_trades   = []
        self.force_entry_side = force_entry_side   # None = auto, "PUT"/"CALL" = manual

        # Live market data
        self._vix_tick        = None
        self._vx_tick         = None
        self._es_tick         = None
        self._es_prev_close   = None

    # ── Connection ────────────────────────────────────────────────────────────

    async def connect(self):
        log.info(f"[GAP] Connecting to IB Gateway {IB_HOST}:{IB_PORT} clientId={IB_CLIENT_ID}...")
        await self.ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=20)
        log.info("[GAP] Connected.")
        self.ib.reqMarketDataType(1)

    async def subscribe_market_data(self):
        # VIX spot
        vix = Index("VIX", "CBOE")
        await self.ib.qualifyContractsAsync(vix)
        self._vix_tick = self.ib.reqMktData(vix, "", False, False)

        # VX front-month futures
        vxf = Future("VX", exchange="CFE")
        chains = await self.ib.reqSecDefOptParamsAsync("VX", "CFE", "FUT", 0)
        # Use the nearest expiry
        try:
            await self.ib.qualifyContractsAsync(vxf)
            self._vx_tick = self.ib.reqMktData(vxf, "", False, False)
        except Exception:
            log.warning("[GAP] VX futures qualification failed — will use VIX spot only")

        # SPX E-mini futures (/ES) for risk-on/off signal
        try:
            es = Future("ES", exchange="CME")
            await self.ib.qualifyContractsAsync(es)
            self._es_tick = self.ib.reqMktData(es, "", False, False)
        except Exception:
            log.warning("[GAP] /ES futures not available — skipping ES bias")

        log.info("[GAP] Market data subscribed. Warming up 5s...")
        await asyncio.sleep(5)

    # ── Market data helpers ───────────────────────────────────────────────────

    def _vix_spot(self) -> float:
        if self._vix_tick:
            for attr in ("last", "close", "bid"):
                v = getattr(self._vix_tick, attr, None)
                if v and not math.isnan(v) and v > 0:
                    return float(v)
        return 0.0

    def _vx_front(self) -> float:
        if self._vx_tick:
            for attr in ("last", "close", "bid"):
                v = getattr(self._vx_tick, attr, None)
                if v and not math.isnan(v) and v > 0:
                    return float(v)
        return self._vix_spot()  # fallback to spot

    def _es_chg_pct(self) -> float:
        if not self._es_tick:
            return 0.0
        last = getattr(self._es_tick, "last", None)
        prev = getattr(self._es_tick, "close", None)
        if last and prev and not math.isnan(last) and not math.isnan(prev) and prev > 0:
            return 100.0 * (last - prev) / prev
        return 0.0

    # ── Bollinger band ────────────────────────────────────────────────────────

    def _update_buffer(self, vix: float):
        if vix > 0:
            self.vix_buffer.append(vix)

    def _bb(self):
        buf = list(self.vix_buffer)
        if len(buf) < 5:
            return None, None, None
        mean = statistics.mean(buf)
        std  = statistics.stdev(buf) if len(buf) >= 2 else 0.001
        upper = mean + BB_STD_MULT * std
        lower = mean - BB_STD_MULT * std
        return mean, upper, lower

    def _zscore(self, vix: float) -> float:
        buf = list(self.vix_buffer)
        if len(buf) < 5:
            return 0.0
        mean = statistics.mean(buf)
        std  = statistics.stdev(buf) if len(buf) >= 2 else 0.001
        return (vix - mean) / std if std > 0 else 0.0

    # ── Prior day trend ───────────────────────────────────────────────────────

    def _prior_trend(self) -> str:
        """Read vix_trades.json to infer prior session trend."""
        trades_path = TRADES_FILE.parent.parent / "vix_trades.json"
        if not trades_path.exists():
            return "flat"
        try:
            raw = trades_path.read_text(errors="replace").strip()
            last = raw.rfind("}")
            if last == -1:
                return "flat"
            raw = raw[:last + 1]
            if not raw.endswith("]"):
                raw += "]"
            if not raw.startswith("["):
                raw = "[" + raw
            trades = json.loads(raw)
            if not trades:
                return "flat"
            trades.sort(key=lambda t: t.get("entry_timestamp", ""))
            today = datetime.now(ET).date().isoformat()
            yesterday_trades = [t for t in trades if t.get("entry_timestamp", "")[:10] < today]
            if not yesterday_trades:
                return "flat"
            last_day = yesterday_trades[-1]["entry_timestamp"][:10]
            day_trades = [t for t in yesterday_trades if t.get("entry_timestamp", "")[:10] == last_day]
            if not day_trades:
                return "flat"
            first_vix = day_trades[0].get("entry_vix", 0)
            last_vix  = day_trades[-1].get("entry_vix", 0)
            delta = last_vix - first_vix
            if delta > 0.3:
                return "rising"
            elif delta < -0.3:
                return "falling"
            return "flat"
        except Exception:
            return "flat"

    # ── Next expiry ───────────────────────────────────────────────────────────

    def _next_friday_expiry(self) -> str:
        d = date.today()
        days_ahead = 4 - d.weekday()  # Friday = 4
        if days_ahead <= 0:
            days_ahead += 7
        # Make sure we have at least 1 day (don't hold to same-day expiry)
        if days_ahead < 2:
            days_ahead += 7
        friday = d + timedelta(days=days_ahead)
        return friday.strftime("%Y%m%d")

    # ── Option premium ────────────────────────────────────────────────────────

    def _premium_est(self, vix: float, strike: float, expiry: str) -> float:
        try:
            exp_date = datetime.strptime(expiry, "%Y%m%d").date()
            tte = (exp_date - date.today()).days
            return bs_premium(vix, strike, tte)
        except Exception:
            return 1.0

    # ── Entry logic ───────────────────────────────────────────────────────────

    def _in_entry_window(self) -> bool:
        now = datetime.now(ET).time()
        am_window = dtime(ENTRY_START_HH, ENTRY_START_MM) <= now <= dtime(ENTRY_END_HH, ENTRY_END_MM)
        pm_window = dtime(PM_ENTRY_START_HH, PM_ENTRY_START_MM) <= now <= dtime(PM_ENTRY_END_HH, PM_ENTRY_END_MM)
        return am_window or pm_window

    def _past_exit_time(self) -> bool:
        now = datetime.now(ET).time()
        return now >= dtime(EXIT_HH, EXIT_MM)

    def _past_backstop(self) -> bool:
        now = datetime.now(ET).time()
        return now >= dtime(BACKSTOP_HH, BACKSTOP_MM)

    async def try_enter(self):
        import time as _time
        if self.position is not None:
            return
        if _time.time() - self.last_entry_time < COOLDOWN_SEC:
            return

        vix  = self._vix_spot()
        vxf  = self._vx_front()
        es   = self._es_chg_pct()
        z    = self._zscore(vix)
        mean, upper, lower = self._bb()

        if not mean or vix <= 0:
            return

        sig = OvernightSignal(
            vix_spot    = vix,
            vx_front    = vxf,
            es_chg_pct  = es,
            vix_mean    = mean,
            vix_std     = (upper - mean) / BB_STD_MULT,
            zscore      = z,
            prior_trend = self._prior_trend(),
        )
        sig = score_signal(sig)

        # Override if manual
        if self.force_entry_side:
            sig.recommended = self.force_entry_side
            sig.confidence  = 3

        if sig.recommended == "none" and not self.force_entry_side:
            log.info(f"[GAP] No clear signal: VX_bias={sig.vx_bias} ES_bias={sig.es_bias} prior={sig.prior_trend} z={z:.2f}")
            return

        if sig.confidence < 2 and not self.force_entry_side:
            log.info(f"[GAP] Low confidence ({sig.confidence}/3 signals) — skipping")
            return

        # Strike selection: ATM rounded to nearest 0.5
        strike = round(vix * 2) / 2
        expiry = self._next_friday_expiry()
        premium = self._premium_est(vix, strike, expiry)

        sig.strike = strike
        sig.expiry = expiry

        self.position = OvernightPosition(
            side              = sig.recommended,
            strike            = strike,
            expiry            = expiry,
            entry_vix         = vix,
            entry_premium_est = premium,
            entry_time        = datetime.now(ET).isoformat(),
            signal            = sig,
            peak_premium      = premium,
            entry_zscore      = z,
        )

        self.last_entry_time = _time.time()

        # UDP signal to executor
        send_udp({
            "action":     "ENTER",
            "side":       sig.recommended,
            "strike":     strike,
            "expiry":     expiry,
            "strategy":   "OVERNIGHT_GAP",
            "vix":        round(vix, 3),
            "zscore":     round(z, 3),
            "confidence": sig.confidence,
            "premium_est": round(premium, 4),
        })

        log.info(
            f"\n{'='*68}\n"
            f"  [GAP ENTRY] {sig.recommended} | VIX={vix:.2f}  z={z:+.2f}\n"
            f"  Strike: {strike}  Expiry: {expiry}  Premium est: {premium:.4f}\n"
            f"  VX_bias={sig.vx_bias}  ES_bias={sig.es_bias}  prior={sig.prior_trend}\n"
            f"  Confidence: {sig.confidence}/3 signals aligned\n"
            f"  Target exit: {EXIT_HH:02d}:{EXIT_MM:02d} ET (RTH open explosion)\n"
            f"{'='*68}"
        )

    # ── Exit logic ────────────────────────────────────────────────────────────

    async def exit_position(self, reason: str):
        if self.position is None:
            return

        vix  = self._vix_spot()
        pos  = self.position
        exit_premium = self._premium_est(vix, pos.strike, pos.expiry)
        pnl  = exit_premium - pos.entry_premium_est

        # Build trade record
        trade = {
            "strategy":        "OVERNIGHT_GAP",
            "entry_timestamp": pos.entry_time,
            "exit_timestamp":  datetime.now(ET).isoformat(),
            "side":            pos.side,
            "strike":          pos.strike,
            "expiry":          pos.expiry,
            "entry_vix":       pos.entry_vix,
            "exit_vix":        vix,
            "entry_zscore":    round(pos.entry_zscore, 4),
            "entry_premium":   round(pos.entry_premium_est, 5),
            "exit_premium":    round(exit_premium, 5),
            "premium_pnl":     round(pnl, 5),
            "held_min":        round((datetime.now(ET) - datetime.fromisoformat(pos.entry_time)).total_seconds() / 60, 2),
            "reason":          reason,
            "vx_bias":         pos.signal.vx_bias,
            "es_bias":         pos.signal.es_bias,
            "prior_trend":     pos.signal.prior_trend,
            "confidence":      pos.signal.confidence,
        }
        self.session_trades.append(trade)

        # Append to trades file
        try:
            tf = TRADES_FILE
            existing = []
            if tf.exists():
                try:
                    existing = json.loads(tf.read_text(errors="replace"))
                except Exception:
                    existing = []
            existing.append(trade)
            tf.write_text(json.dumps(existing, indent=2))
        except Exception as e:
            log.warning(f"[GAP] Trade save failed: {e}")

        send_udp({
            "action":   "EXIT",
            "strategy": "OVERNIGHT_GAP",
            "side":     pos.side,
            "strike":   pos.strike,
            "expiry":   pos.expiry,
            "reason":   reason,
            "pnl_est":  round(pnl, 5),
        })

        pnl_str = f"+{pnl:.4f}" if pnl >= 0 else f"{pnl:.4f}"
        log.info(
            f"\n{'='*68}\n"
            f"  [GAP EXIT] {pos.side} @ VIX {pos.entry_vix:.2f} → {vix:.2f}\n"
            f"  Premium: {pos.entry_premium_est:.4f} → {exit_premium:.4f}  P&L: {pnl_str}\n"
            f"  Held: {trade['held_min']:.1f} min  Reason: {reason}\n"
            f"{'='*68}"
        )

        self.position = None

    # ── Status display ────────────────────────────────────────────────────────

    def _print_status(self):
        now  = datetime.now(ET)
        vix  = self._vix_spot()
        vxf  = self._vx_front()
        es   = self._es_chg_pct()
        mean, upper, lower = self._bb()
        z    = self._zscore(vix)

        et_str   = now.strftime("%H:%M:%S ET")
        buf_str  = f"{len(self.vix_buffer)}/{BB_PERIOD}"

        in_win   = self._in_entry_window()
        win_str  = "ENTRY WINDOW OPEN" if in_win else "waiting..."

        pos_str  = "none"
        if self.position:
            held = (now - datetime.fromisoformat(self.position.entry_time)).total_seconds() / 60
            pos_str = (f"{self.position.side} {self.position.expiry} @ {self.position.strike} | "
                      f"VIX entry={self.position.entry_vix:.2f} | held {held:.0f}m")

        print(f"\n{'='*68}")
        print(f"  Athena Overnight Gap Brain — {et_str}")
        print(f"{'='*68}")
        print(f"  VIX spot:   {vix:.2f}    z={z:+.2f}")
        print(f"  VX front:   {vxf:.2f}    contango={vxf-vix:+.2f}")
        print(f"  /ES chg:    {es:+.2f}%")
        if mean:
            print(f"  BB({BB_PERIOD}):    {lower:.2f} │ {mean:.2f} │ {upper:.2f}")
        print(f"  Buffer:     {buf_str}  |  Prior trend: {self._prior_trend()}")
        print(f"  Window:     {win_str}")
        print(f"  Position:   {pos_str}")
        print(f"  Session:    {len(self.session_trades)} gap trades today")
        print(f"  Exit at:    {EXIT_HH:02d}:{EXIT_MM:02d} ET (RTH open)")
        print(f"{'='*68}")

    # ── Main loop ─────────────────────────────────────────────────────────────

    async def run(self):
        print()
        print("=" * 68)
        print("  ATHENA OVERNIGHT GAP BRAIN")
        print("  Strategy: Overnight VIX gap into 9:30 AM RTH open")
        print("  Entry windows: 4:00-5:30 AM ET  |  3:30-4:15 PM ET")
        print("  Exit: Hard exit at 9:30 AM ET (RTH open explosion)")
        print("  International signals: VX futures + /ES direction")
        print(f"  ClientID: {IB_CLIENT_ID}")
        print("=" * 68)
        print()

        await self.connect()
        await self.subscribe_market_data()

        tick_count = 0
        while True:
            vix = self._vix_spot()
            self._update_buffer(vix)

            # Hard exit at RTH open
            if self.position and self._past_exit_time():
                await self.exit_position("RTH open — gap exit at 9:30 AM")

            # Backstop exit
            if self.position and self._past_backstop():
                await self.exit_position("backstop exit — 9:45 AM safety net")

            # Entry attempt in window
            if self._in_entry_window() and not self.position:
                await self.try_enter()

            # Print status every 60 seconds
            tick_count += 1
            if tick_count % 12 == 0:
                self._print_status()

            await asyncio.sleep(5)


# ── Entry point ────────────────────────────────────────────────────────────────
async def main():
    parser = argparse.ArgumentParser(description="Athena Overnight Gap Brain")
    parser.add_argument("--enter-now", action="store_true",
                        help="Force entry immediately (bypass time window check)")
    parser.add_argument("--side", choices=["PUT", "CALL"],
                        help="Force entry side (use with --enter-now)")
    args = parser.parse_args()

    force_side = args.side if args.enter_now else None
    brain = OvernightGapBrain(force_entry_side=force_side)

    if args.enter_now:
        # Patch entry window to allow immediate entry
        brain._in_entry_window = lambda: True  # type: ignore

    try:
        await brain.run()
    except KeyboardInterrupt:
        log.info("[GAP] Shutting down...")
        if brain.position:
            await brain.exit_position("manual shutdown")
    finally:
        if brain.ib.isConnected():
            brain.ib.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
