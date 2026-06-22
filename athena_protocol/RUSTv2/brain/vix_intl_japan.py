"""
Athena Intl Japan Brain
========================
Mean-reversion brain trading EWJ (iShares MSCI Japan ETF) options during US RTH,
driven by Japan VIX (^VNKY) from Yahoo Finance as the cross-region signal.

Architecture mirrors vix_mean_revert_brain.py (RTH brain):
  - 30s BB sample cadence with dedup + connection guard
  - Random clientId (no ghost collisions)
  - Regime-break alarm (silent feed detection)
  - Cross-region filter (uses VSTOXX and US VIX as confirmation signals)
  - State file: _vix_japan_state.json (read by dashboard)
  - UDP signals to sniper for order routing (DISABLED by default)

Strategy rationale:
  - Tokyo session 7 PM - 2 AM ET sets the tone for Japan-related US vol
  - VNKY (Japan VIX) is the leading indicator
  - EWJ is the most liquid US-traded vehicle for Japan exposure
  - During US RTH 9:30 AM - 4 PM ET, EWJ implied vol mean-reverts much like
    SPY/VIX does
  - Cross-region filter blocks fades when global vol is up (US VIX + VSTOXX +
    VNKY all high = real risk-off, don't fade Japan vol either)

WATCH MODE ONLY by default. Set INTL_JAPAN_TRADING=1 to enable order routing.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import socket
import statistics
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import random as _random

# Load .env from project root
try:
    from dotenv import load_dotenv
    _env = Path(__file__).resolve().parent.parent / ".env"
    if _env.exists():
        load_dotenv(_env)
except ImportError:
    pass

from ib_insync import IB, Stock, Option, util

# Make the brain dir importable so regional_vol_fetcher resolves
sys.path.insert(0, str(Path(__file__).resolve().parent))

util.logToConsole(logging.WARNING)
log = logging.getLogger("JP")

# =============================================================================
# CONSTANTS
# =============================================================================
IB_HOST = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT = int(os.getenv("IB_PORT", "4002"))
ET      = ZoneInfo("America/New_York")

# Random clientId to bypass ghost collisions
_DEFAULT_CLIENT_ID = str(_random.randint(500, 9499))
IB_CLIENT_ID = int(os.getenv("INTL_JAPAN_CLIENT_ID", _DEFAULT_CLIENT_ID))

UNDERLYING_SYMBOL = "EWJ"
UNDERLYING_EXCHANGE = "ARCA"
UNDERLYING_CCY = "USD"

# Strategy params (start conservative, tuneable via dashboard sliders Sunday)
BB_PERIOD              = 20
BB_STD_MULTIPLIER      = 2.0
BB_SAMPLE_MIN_SEC      = 30
BB_SAMPLE_MAX_AGE_SEC  = 120
BB_DEDUP_EPS           = 1e-6
ENTRY_Z_THRESHOLD      = 2.0
COOLDOWN_SEC           = 300
SIGNAL_LOOP_SEC        = 5
STATUS_LOOP_SEC        = 30
EXIT_BAND_TOL          = 1.0

# Trading hours - EWJ trades on ARCA which is 9:30 AM - 4:00 PM ET
RTH_OPEN     = dtime(9, 30)
RTH_CLOSE    = dtime(16, 0)
RTH_FLATTEN  = dtime(15, 55)  # 5 min before close
SELF_SHUTDOWN_HOUR   = 16
SELF_SHUTDOWN_MINUTE = 5

# Trade routing (default DISABLED)
ENABLE_TRADING = os.getenv("INTL_JAPAN_TRADING", "0") == "1"
UDP_HOST = os.getenv("ATHENA_UDP_IP", "127.0.0.1")
UDP_RUST_PORT = int(os.getenv("UDP_RUST_PORT", "25005"))

# Cross-region thresholds for the FILTER (block fades when global vol stretched)
XREG_BLOCK_Z = 1.5

# =============================================================================
# STATE
# =============================================================================
@dataclass
class JapanSnapshot:
    ewj_price:   float = 0.0
    ewj_iv:      float = 0.0   # implied vol from option chain (we'll approximate)
    vnky:        float = 0.0   # Japan VIX from Yahoo
    vstoxx:      float = 0.0
    us_vix:      float = 0.0

    ewj_buffer:  deque = field(default_factory=lambda: deque(maxlen=60))
    last_buffer_append_ts: float = 0.0
    last_buffer_value:     float = 0.0
    last_tick_ts:          float = 0.0

    stale_feed:          bool = False
    regime_break:        bool = False
    regime_break_reason: str = ""

    @property
    def ewj_mean(self) -> float:
        return statistics.mean(self.ewj_buffer) if len(self.ewj_buffer) >= 5 else 0.0

    @property
    def ewj_stdev(self) -> float:
        return statistics.stdev(self.ewj_buffer) if len(self.ewj_buffer) >= 5 else 0.0

    @property
    def ewj_zscore(self) -> float:
        s = self.ewj_stdev
        if s <= 0:
            return 0.0
        return (self.ewj_price - self.ewj_mean) / s

    @property
    def ewj_upper(self) -> float:
        m, s = self.ewj_mean, self.ewj_stdev
        if m == 0:
            return 0.0
        return m + BB_STD_MULTIPLIER * s

    @property
    def ewj_lower(self) -> float:
        m, s = self.ewj_mean, self.ewj_stdev
        if m == 0:
            return 0.0
        return m - BB_STD_MULTIPLIER * s

    @property
    def box_state(self) -> str:
        if len(self.ewj_buffer) < BB_PERIOD:
            return "warming up"
        if self.ewj_upper == 0:
            return "no_data"
        if self.ewj_price >= self.ewj_upper:
            return "above_upper"
        if self.ewj_price <= self.ewj_lower:
            return "below_lower"
        m = self.ewj_mean
        s = self.ewj_stdev
        if self.ewj_price >= m + s:
            return "upper_zone"
        if self.ewj_price <= m - s:
            return "lower_zone"
        return "mid"


# =============================================================================
# BRAIN
# =============================================================================
class JapanIntlBrain:
    def __init__(self):
        self.ib = IB()
        self.snap = JapanSnapshot()
        self.ewj_ticker = None
        self.us_vix_ticker = None
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.last_signal_time = 0.0
        self.hypo_positions = []
        self.completed_hypo = []
        self.daily_pnl = 0.0
        self._regional_fetcher = None
        self._last_regional_check_ts = 0.0
        self._last_regional_decision = {}

        print(f"[JP] Using IB clientId = {IB_CLIENT_ID}")
        print(f"[JP] Trading: {'ENABLED' if ENABLE_TRADING else 'WATCH MODE (disabled)'}")

    async def connect(self):
        await self.ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=15)
        self.ib.reqMarketDataType(3)  # delayed-or-live
        print(f"[JP] Connected to IB Gateway {IB_HOST}:{IB_PORT}")

    async def subscribe(self):
        # EWJ for the underlying
        ewj = Stock(UNDERLYING_SYMBOL, UNDERLYING_EXCHANGE, UNDERLYING_CCY)
        await self.ib.qualifyContractsAsync(ewj)
        self.ewj_ticker = self.ib.reqMktData(ewj, "", False, False)
        print(f"[JP] Subscribed: EWJ (conId={ewj.conId})")

        # US VIX for the cross-region filter
        try:
            from ib_insync import Index
            vix = Index("VIX", "CBOE", "USD")
            await self.ib.qualifyContractsAsync(vix)
            self.us_vix_ticker = self.ib.reqMktData(vix, "", False, False)
            print(f"[JP] Subscribed: VIX")
        except Exception as e:
            print(f"[JP] VIX subscription failed (non-fatal): {e}")

        await asyncio.sleep(3)

    def refresh(self):
        """Pull live ticks into the snapshot with BB hygiene guards."""
        now = time.time()
        ib_live = self.ib is not None and self.ib.isConnected()

        def latest(t):
            if t is None:
                return None
            return t.last or t.close or t.marketPrice()

        # EWJ price
        v = latest(self.ewj_ticker)
        if v and v > 0 and not math.isnan(v):
            self.snap.ewj_price = float(v)
            changed = abs(self.snap.ewj_price - self.snap.last_buffer_value) > BB_DEDUP_EPS
            cadence_ok = (now - self.snap.last_buffer_append_ts) >= BB_SAMPLE_MIN_SEC
            if ib_live and changed and (cadence_ok or self.snap.last_buffer_append_ts == 0):
                self.snap.ewj_buffer.append(self.snap.ewj_price)
                self.snap.last_buffer_append_ts = now
                self.snap.last_buffer_value     = self.snap.ewj_price
                self.snap.last_tick_ts          = now
                self.snap.stale_feed            = False
            elif not ib_live:
                self.snap.stale_feed = True

        # US VIX
        v = latest(self.us_vix_ticker)
        if v and v > 0 and not math.isnan(v):
            self.snap.us_vix = float(v)

        # Cross-region: pull VNKY + VSTOXX (cached at fetcher layer)
        try:
            if self._regional_fetcher is None:
                from regional_vol_fetcher import RegionalVolFetcher
                self._regional_fetcher = RegionalVolFetcher()
            jp = self._regional_fetcher.get_region("JP")
            if jp and jp.value:
                self.snap.vnky = float(jp.value)
            eu = self._regional_fetcher.get_region("EU")
            if eu and eu.value:
                self.snap.vstoxx = float(eu.value)
        except Exception:
            pass

        self._check_regime_break()

    def _check_regime_break(self):
        reasons = []
        if not (self.ib is not None and self.ib.isConnected()):
            reasons.append("IB not connected")
        SILENT = max(180, 6 * BB_SAMPLE_MIN_SEC)
        if self.snap.last_tick_ts > 0 and (time.time() - self.snap.last_tick_ts) > SILENT:
            mins = (time.time() - self.snap.last_tick_ts) / 60.0
            reasons.append(f"EWJ feed silent {mins:.1f}m")
        if reasons:
            new_reason = " | ".join(reasons)
            if not self.snap.regime_break or new_reason != self.snap.regime_break_reason:
                print(f"[JP_REGIME_BREAK] {new_reason}")
            self.snap.regime_break = True
            self.snap.regime_break_reason = new_reason
        else:
            if self.snap.regime_break:
                print("[JP_REGIME_BREAK] cleared")
            self.snap.regime_break = False
            self.snap.regime_break_reason = ""

    def _cross_region_filter(self, side: str) -> tuple:
        """Block fades when global vol is also stretched."""
        signals = {}
        try:
            if self._regional_fetcher is None:
                from regional_vol_fetcher import RegionalVolFetcher
                self._regional_fetcher = RegionalVolFetcher()
            us = self._regional_fetcher.get_region("US")
            eu = self._regional_fetcher.get_region("EU")
            jp = self._regional_fetcher.get_region("JP")
            for label, snap in (("US", us), ("EU", eu), ("JP", jp)):
                if snap and snap.zscore is not None:
                    signals[label] = {"value": snap.value, "z": snap.zscore, "pct": snap.pct_change}
            self._last_regional_check_ts = time.time()
        except Exception as e:
            return True, f"fetcher_error:{type(e).__name__}", signals

        # If EWJ wants to fade up-volume (PUT entry) and VSTOXX is also high → BLOCK
        eu_z = signals.get("EU", {}).get("z")
        us_z = signals.get("US", {}).get("z")

        if side == "PUT":
            if eu_z is not None and eu_z >= XREG_BLOCK_Z:
                why = f"VSTOXX_z={eu_z:+.2f} >= {XREG_BLOCK_Z} (global fear)"
                self._last_regional_decision = {"allow": False, "reason": why, "signals": signals}
                return False, why, signals
            if us_z is not None and us_z >= XREG_BLOCK_Z:
                why = f"US_VIX_z={us_z:+.2f} >= {XREG_BLOCK_Z} (US vol also high)"
                self._last_regional_decision = {"allow": False, "reason": why, "signals": signals}
                return False, why, signals

        if side == "CALL":
            if eu_z is not None and eu_z <= -XREG_BLOCK_Z:
                why = f"VSTOXX_z={eu_z:+.2f} <= -{XREG_BLOCK_Z} (global vol crush)"
                self._last_regional_decision = {"allow": False, "reason": why, "signals": signals}
                return False, why, signals

        self._last_regional_decision = {"allow": True, "reason": "OK", "signals": signals}
        return True, "ok", signals

    def _is_rth(self) -> bool:
        now = datetime.now(ET).time()
        if now.weekday() if hasattr(now, 'weekday') else False:
            return False
        wd = datetime.now(ET).weekday()
        if wd >= 5:
            return False
        return RTH_OPEN <= now < RTH_CLOSE

    def _past_flatten(self) -> bool:
        return datetime.now(ET).time() >= RTH_FLATTEN

    def _send_signal(self, action: str, side: str, reason: str):
        if not ENABLE_TRADING:
            return
        msg = json.dumps({
            "brain": "intl_japan",
            "action": action,
            "side": side,
            "underlying": UNDERLYING_SYMBOL,
            "reason": reason,
            "ts": time.time(),
        })
        try:
            self.udp.sendto(msg.encode(), (UDP_HOST, UDP_RUST_PORT))
        except Exception as e:
            print(f"[JP] UDP send failed: {e}")

    def _open_hypo_position(self, side: str, reason: str):
        now = time.time()
        if now - self.last_signal_time < COOLDOWN_SEC:
            return
        self.last_signal_time = now
        tag = "ENTER" if ENABLE_TRADING else "WOULD ENTER"
        print(
            f"[{tag} {side}] EWJ {self.snap.ewj_price:.2f} (z{self.snap.ewj_zscore:+.2f}) | "
            f"vnky={self.snap.vnky:.2f} us_vix={self.snap.us_vix:.2f} | reason: {reason}"
        )
        self.hypo_positions.append({
            "side": side,
            "entry_price": self.snap.ewj_price,
            "entry_z": self.snap.ewj_zscore,
            "entry_time": now,
            "reason": reason,
        })
        self._send_signal("BUY", side, reason)

    def _write_state(self):
        s = self.snap
        try:
            root = Path(__file__).resolve().parent.parent
            state = {
                "ts": time.time(),
                "brain": "intl_japan",
                "underlying": UNDERLYING_SYMBOL,
                "connected": self.ib.isConnected() if self.ib else False,
                "trading_enabled": ENABLE_TRADING,
                "vix": round(s.ewj_price, 2),  # use 'vix' key so dashboard works
                "vix_mean": round(s.ewj_mean, 2),
                "vix_stdev": round(s.ewj_stdev, 4),
                "z_score": round(s.ewj_zscore, 3),
                "bb_upper": round(s.ewj_upper, 2),
                "bb_lower": round(s.ewj_lower, 2),
                "bb_std_mult": BB_STD_MULTIPLIER,
                "vvix": 0.0,
                "vx_front": round(s.ewj_price, 2),
                "spy": round(s.us_vix, 2),  # repurpose: use 'spy' field to show US VIX
                "contango": 0.0,
                "slope": 0.0,
                "box_state": s.box_state,
                "regime": "INTL_JAPAN",
                "intl_regime": f"VNKY={s.vnky:.2f}" if s.vnky else "UNKNOWN",
                "buffer_fill": len(s.ewj_buffer),
                "buffer_cap": 60,
                "stale_feed": bool(s.stale_feed),
                "regime_break": bool(s.regime_break),
                "regime_break_reason": s.regime_break_reason,
                "last_tick_age_sec": round(time.time() - s.last_tick_ts, 1) if s.last_tick_ts else None,
                "target_expiry": "",
                "positions": self.hypo_positions,
                "session_trades": len(self.completed_hypo),
                "session_wins": 0,
                "daily_pnl": round(self.daily_pnl, 2),
                "xreg_last_check_sec_ago": round(time.time() - self._last_regional_check_ts, 1) if self._last_regional_check_ts else None,
                "xreg_last_decision": self._last_regional_decision,
                "params": {
                    "bb_period": BB_PERIOD,
                    "bb_std_multiplier": BB_STD_MULTIPLIER,
                    "entry_z_threshold": ENTRY_Z_THRESHOLD,
                    "cooldown_sec": COOLDOWN_SEC,
                },
            }
            with open(root / "_vix_japan_state.json", "w") as f:
                json.dump(state, f)
        except Exception as e:
            print(f"[JP] state write failed: {e}")

    def print_status(self):
        s = self.snap
        now_et = datetime.now(ET).strftime("%H:%M:%S ET")
        print(f"\n{'='*68}")
        print(f"  ATHENA INTL JAPAN BRAIN  -  {now_et}")
        print(f"{'='*68}")
        print(f"  EWJ:        {s.ewj_price:.2f}    z={s.ewj_zscore:+.2f}")
        print(f"  BB({BB_PERIOD}):     {s.ewj_lower:.2f} - {s.ewj_mean:.2f} - {s.ewj_upper:.2f}")
        print(f"  Box state:  {s.box_state}")
        print(f"  VNKY (JP):  {s.vnky:.2f}")
        print(f"  VSTOXX:     {s.vstoxx:.2f}")
        print(f"  US VIX:     {s.us_vix:.2f}")
        print(f"  Buffer:     {len(s.ewj_buffer)}/60")
        print(f"  Trading:    {'ENABLED' if ENABLE_TRADING else 'WATCH MODE'}")
        print(f"  Positions:  {len(self.hypo_positions)}")
        print(f"{'='*68}")

    async def signal_loop(self):
        while True:
            await asyncio.sleep(SIGNAL_LOOP_SEC)

            now_et = datetime.now(ET)
            if (now_et.hour == SELF_SHUTDOWN_HOUR and now_et.minute >= SELF_SHUTDOWN_MINUTE
                and not self.hypo_positions):
                print("[JP] Self-shutdown 16:05 ET")
                if self.ib.isConnected():
                    self.ib.disconnect()
                return

            self.refresh()

            if not self._is_rth():
                continue
            if len(self.snap.ewj_buffer) < BB_PERIOD:
                continue
            if self._past_flatten():
                continue
            if abs(self.snap.ewj_zscore) < ENTRY_Z_THRESHOLD:
                continue

            state = self.snap.box_state
            if state == 'above_upper':
                allow, why, _ = self._cross_region_filter("PUT")
                if not allow:
                    print(f"[CROSS-REGION BLOCK] PUT blocked: {why}")
                    continue
                self._open_hypo_position("PUT",
                    f"EWJ {self.snap.ewj_price:.2f} > upper {self.snap.ewj_upper:.2f}")
            elif state == 'below_lower':
                allow, why, _ = self._cross_region_filter("CALL")
                if not allow:
                    print(f"[CROSS-REGION BLOCK] CALL blocked: {why}")
                    continue
                self._open_hypo_position("CALL",
                    f"EWJ {self.snap.ewj_price:.2f} < lower {self.snap.ewj_lower:.2f}")

    async def status_loop(self):
        while True:
            await asyncio.sleep(STATUS_LOOP_SEC)
            self.refresh()
            self.print_status()
            self._write_state()

    async def run(self):
        print()
        print("=" * 68)
        print("  ATHENA INTL JAPAN BRAIN")
        print(f"  Underlying: {UNDERLYING_SYMBOL} ({UNDERLYING_EXCHANGE})")
        print(f"  Signal:     VNKY (Japan VIX) from Yahoo + US VIX from IBKR")
        print(f"  Hours:      9:30 AM - 4:00 PM ET (EWJ ARCA trading)")
        print(f"  Trading:    {'ENABLED' if ENABLE_TRADING else 'WATCH MODE'}")
        print(f"  ClientID:   {IB_CLIENT_ID}")
        print("=" * 68)
        print()

        await self.connect()
        await self.subscribe()

        await asyncio.gather(
            self.status_loop(),
            self.signal_loop(),
        )


def main():
    brain = JapanIntlBrain()
    try:
        asyncio.run(brain.run())
    except KeyboardInterrupt:
        print("\n[JP] KeyboardInterrupt")
    except Exception as e:
        print(f"[JP] fatal: {type(e).__name__}: {e}")
        raise
    finally:
        try:
            if brain.ib is not None and brain.ib.isConnected():
                brain.ib.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    main()
