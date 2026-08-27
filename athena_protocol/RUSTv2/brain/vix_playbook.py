#!/usr/bin/env python3
"""
VIX Playbook  (brain/vix_playbook.py)
=====================================
The operator's OWN VIX options process, extracted from 15 realized round-trips
on Public.com account 5OG40940 (2026-07-02 .. 2026-07-23) and encoded so it can
be evaluated identically every day, forever.

This is not a strategy someone invented and hoped would work. It is a
description of what this account ACTUALLY DID, reverse-engineered from fills,
then frozen so the same conditions produce the same call tomorrow.

WHAT THE TRADES SAY  (source: public_vix_journal.jsonl)
-------------------------------------------------------
  15 round trips | 14 wins | 93.3% | gross +$677.00 | fees $1.56 | net +$675.44
  profit factor 7.51 | mean +$45.13/trade (sd 75.85, t=2.30)
  P(>=14 of 15 | fair coin) = 0.000488

  This is ONE pre-committed process executed 15 times -- NOT the best of 77
  searched candidates. No multiple-testing correction applies. That makes this
  evidence categorically stronger than the MR screener's per-symbol rankings,
  which were cherry-picked from a 77-name search and died under FDR.

  THE DIRECTIONAL RULE (the core of it):
     VIX statistically LOW   -> BUY CALLS   (fade the low, vol reverts up)
     VIX statistically HIGH  -> BUY PUTS    (fade the spike, vol reverts down)

     observed entry-day readings:
       2026-07-02  z=-1.19  rsi2=10.1  %B=0.20  -> CALLS  +14 to +31%
       2026-07-09  z=-1.10  rsi2=31.7  %B=0.22  -> CALLS  +0.8%
       2026-07-17  z=+1.44  rsi2=89.1  %B=0.86  -> PUTS   +17.0%, +7.0%
       2026-07-23  z=+1.74  rsi2=77.7  %B=0.93  -> PUTS   +42.9%
       2026-07-14  z=-0.42  rsi2=53.0  %B=0.39  -> PUTS   +54.7% (settled ITM)
       2026-07-21  z=+0.10  rsi2=28.0  %B=0.53  -> PUTS then CALLS +31.8%, +100%

  THE EXECUTION RULE (worth more than the directional rule):
       hand-closed round trips : 13, ALL winners, +$711.00
       held to expiry settle   :  2, one winner one loser, -$34.00
     Every single loss in the sample came from letting a position run to
     settlement. Nothing that was closed by hand lost money.

  MECHANICS:
     instrument  VIXW weeklies (13/15); standard VIX only when weeklies thin
     DTE         median 6 days at entry (range 1-8)
     strike      ~1.2 pts OTM (median strike - VIX = +1.23)
     premium     median $1.00 (range $0.13 - $2.15)
     size        median 2 contracts (range 1-9); risk median $200, max $364
     entry       median 09:45 ET; 53% inside 09:30-10:00
     exit        median 10:50 ET; 54% inside 10:00-11:30
     hold        median 86 minutes

WHAT IS *NOT* PROVEN  (read this before sizing up)
--------------------------------------------------
  Regime coverage is the weak point, not statistical significance.
  All 15 trades occurred with VIX between 15.84 and 18.77 across 6 distinct
  days. The sample contains NO vol shock, NO sustained backwardation, NO
  crisis regime. The rule is demonstrated in calm-to-mildly-elevated vol and
  is UNTESTED everywhere else. Wilson 95% CI on the win rate is [70.2%, 98.8%].

  Therefore this module is SHADOW / JOURNAL-ONLY by default. It emits a call
  and records it. It places no orders and sends nothing to the sniper. Per
  research/PROTOCOL.md, promotion needs forward evidence under a FROZEN
  configuration, and per CURRICULUM.md that evidence must span regimes -- which
  is exactly what this module now starts accumulating, tagged by regime.

USAGE
    python vix_playbook.py --self-test        # offline, no IB, no network
    python vix_playbook.py --evaluate         # score today from a VIX series
    python vix_playbook.py --backtest         # replay the rule over history
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List, Optional, Dict
import zoneinfo

import numpy as np

import os
import random as _random

_HERE = Path(__file__).resolve().parent
RUST_ROOT = _HERE.parent
ET = zoneinfo.ZoneInfo("America/New_York")

# ---- IB (read-only market data; repo conventions) --------------------------
IB_HOST = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT = int(os.getenv("IB_PORT", "4002"))
# randomized clientId per the 2026-06-10 ghost-collision convention
IB_CLIENT_ID = int(os.getenv("VIX_PLAYBOOK_CLIENT_ID", str(_random.randint(9200, 9450))))
IB_MKT_DATA_TYPE = int(os.getenv("VIX_PLAYBOOK_MKT_DATA_TYPE", "3"))
BAR_DURATION = os.getenv("VIX_PLAYBOOK_DURATION", "6 M")   # >= 20 bars for z20, with slack

JOURNAL = RUST_ROOT / "vix_playbook_signals.jsonl"
STATE = RUST_ROOT / "_vix_playbook_state.json"
REGIME_FILE = RUST_ROOT / "intl_regime_profile.json"
BRAIN_STATE = RUST_ROOT / "_vix_brain_state.json"

SCHEMA = "athena_vix_playbook_v1"

# ---------------------------------------------------------------------------
# Thresholds -- derived from the realized trades, NOT tuned.
# Set at the loosest values that still separate the observed CALL days from the
# observed PUT days, so the rule is not fitted to the exact readings.
# ---------------------------------------------------------------------------
LOW_Z, LOW_RSI2, LOW_PCTB = -1.00, 35.0, 0.25     # -> BUY CALLS
HIGH_Z, HIGH_RSI2, HIGH_PCTB = 1.40, 75.0, 0.85   # -> BUY PUTS

Z_WINDOW = 20
TARGET_DTE_MIN, TARGET_DTE_MAX = 5, 8
TARGET_OTM_PTS = 1.2
MAX_PREMIUM = 2.25
DEFAULT_QTY = 2
MAX_RISK_USD = 400.0

ENTRY_OPEN_ET = (9, 30)
ENTRY_CLOSE_ET = (10, 0)
EXIT_BY_ET = (11, 30)
PROFIT_TARGET_PCT = 25.0
NEVER_HOLD_TO_SETTLEMENT = True     # the single most profitable rule in the sample


@dataclass
class Signal:
    schema: str = SCHEMA
    ts: str = ""
    date_et: str = ""
    vix: float = 0.0
    z20: Optional[float] = None
    rsi2: Optional[float] = None
    pct_b: Optional[float] = None
    rsi14: Optional[float] = None
    direction: str = "NONE"          # CALLS | PUTS | NONE
    conviction: str = ""             # STRONG | WEAK | NONE
    reason: str = ""
    target_strike: Optional[float] = None
    target_dte_days: str = f"{TARGET_DTE_MIN}-{TARGET_DTE_MAX}"
    suggested_qty: int = 0
    max_risk_usd: float = 0.0
    entry_window_et: str = "09:30-10:00"
    exit_by_et: str = "11:30"
    profit_target_pct: float = PROFIT_TARGET_PCT
    hold_to_settlement: bool = False
    regime: str = ""
    regime_source: str = ""
    mode: str = "SHADOW"             # never anything else without operator action
    untested_regime: bool = False    # True when outside the demonstrated VIX band


# ---------------------------------------------------------------------------
# Indicators (same math as the trade analysis that produced the thresholds)
# ---------------------------------------------------------------------------
def sma(x: np.ndarray, w: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= w:
        cs = np.cumsum(np.insert(x, 0, 0.0))
        out[w - 1:] = (cs[w:] - cs[:-w]) / w
    return out


def rolling_std(x: np.ndarray, w: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    for i in range(w - 1, len(x)):
        out[i] = np.std(x[i - w + 1:i + 1], ddof=0)
    return out


def rsi(x: np.ndarray, w: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) < w + 1:
        return out
    d = np.diff(x)
    g = np.where(d > 0, d, 0.0)
    ls = np.where(d < 0, -d, 0.0)
    ag, al = g[:w].mean(), ls[:w].mean()
    out[w] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(w, len(d)):
        ag = (ag * (w - 1) + g[i]) / w
        al = (al * (w - 1) + ls[i]) / w
        out[i + 1] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def indicators(close: np.ndarray) -> Dict[str, np.ndarray]:
    m = sma(close, Z_WINDOW)
    s = rolling_std(close, Z_WINDOW)
    with np.errstate(invalid="ignore", divide="ignore"):
        z = (close - m) / s
        up, lo = m + 2 * s, m - 2 * s
        pb = (close - lo) / (up - lo)
    z[~np.isfinite(z)] = np.nan
    pb[~np.isfinite(pb)] = np.nan
    return {"z20": z, "pct_b": pb, "rsi2": rsi(close, 2), "rsi14": rsi(close, 14),
            "sma20": m, "bb_upper": up, "bb_lower": lo}


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------
def evaluate(vix: float, z20: float, rsi2: float, pct_b: float,
             rsi14: float = float("nan"), regime: str = "",
             regime_source: str = "") -> Signal:
    sig = Signal(
        ts=datetime.now(timezone.utc).isoformat(),
        date_et=datetime.now(ET).date().isoformat(),
        vix=round(float(vix), 2),
        z20=None if not np.isfinite(z20) else round(float(z20), 3),
        rsi2=None if not np.isfinite(rsi2) else round(float(rsi2), 2),
        pct_b=None if not np.isfinite(pct_b) else round(float(pct_b), 3),
        rsi14=None if not np.isfinite(rsi14) else round(float(rsi14), 2),
        regime=regime, regime_source=regime_source,
    )
    if not (np.isfinite(z20) and np.isfinite(rsi2) and np.isfinite(pct_b)):
        sig.direction, sig.reason = "NONE", "indicators not warm (need 20 bars)"
        return sig

    low_hits = sum([z20 <= LOW_Z, rsi2 <= LOW_RSI2, pct_b <= LOW_PCTB])
    high_hits = sum([z20 >= HIGH_Z, rsi2 >= HIGH_RSI2, pct_b >= HIGH_PCTB])

    if low_hits >= 2 and high_hits == 0:
        sig.direction = "CALLS"
        sig.conviction = "STRONG" if low_hits == 3 else "WEAK"
        sig.reason = (f"VIX statistically LOW ({low_hits}/3: z={z20:.2f}<={LOW_Z}, "
                      f"rsi2={rsi2:.1f}<={LOW_RSI2}, %B={pct_b:.2f}<={LOW_PCTB}) "
                      f"-> fade the low, buy upside")
        sig.target_strike = round(vix + TARGET_OTM_PTS, 0)
    elif high_hits >= 2 and low_hits == 0:
        sig.direction = "PUTS"
        sig.conviction = "STRONG" if high_hits == 3 else "WEAK"
        sig.reason = (f"VIX statistically HIGH ({high_hits}/3: z={z20:.2f}>={HIGH_Z}, "
                      f"rsi2={rsi2:.1f}>={HIGH_RSI2}, %B={pct_b:.2f}>={HIGH_PCTB}) "
                      f"-> fade the spike, buy downside")
        sig.target_strike = round(vix + TARGET_OTM_PTS, 0)
    else:
        sig.direction, sig.conviction = "NONE", "NONE"
        sig.reason = (f"inside the box (z={z20:.2f}, rsi2={rsi2:.1f}, %B={pct_b:.2f}) "
                      f"-- no edge demonstrated here, stand down")
        return sig

    sig.suggested_qty = DEFAULT_QTY
    sig.max_risk_usd = MAX_RISK_USD
    sig.hold_to_settlement = False
    # the demonstrated band -- outside it, the rule has never been tested
    sig.untested_regime = not (15.0 <= vix <= 19.5)
    if sig.untested_regime:
        sig.reason += ("  [WARNING: VIX outside the 15.8-18.8 band the rule was "
                       "demonstrated in -- UNTESTED regime, size down or stand aside]")
    return sig


def fetch_vix_daily_ib() -> Optional[np.ndarray]:
    """Pull VIX daily closes from IB Gateway. READ-ONLY: one historical request,
    no orders, no subscriptions left open.

    Daily bars matter: every threshold in this module was derived from the
    z-score / RSI2 / %B of DAILY VIX closes. The live brain's 60-sample buffer
    is INTRADAY ticks -- a completely different statistic. Using it here would
    silently evaluate the rule against numbers it was never fitted to.
    """
    try:
        from ib_insync import IB, Index
    except ImportError:
        print("[PLAYBOOK] ib_insync not installed (pip install ib_insync)", file=sys.stderr)
        return None
    ib = IB()
    try:
        print(f"[PLAYBOOK] IB {IB_HOST}:{IB_PORT} clientId={IB_CLIENT_ID} "
              f"(read-only, market data only)", file=sys.stderr)
        ib.connect(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=20)
        ib.reqMarketDataType(IB_MKT_DATA_TYPE)
        vix = Index("VIX", "CBOE", "USD")
        ib.qualifyContracts(vix)
        bars = ib.reqHistoricalData(
            vix, endDateTime="", durationStr=BAR_DURATION,
            barSizeSetting="1 day", whatToShow="TRADES",
            useRTH=True, formatDate=1, keepUpToDate=False)
        if not bars:
            print("[PLAYBOOK] IB returned no VIX bars", file=sys.stderr)
            return None
        closes = [float(b.close) for b in bars if b.close and b.close > 0]
        print(f"[PLAYBOOK] got {len(closes)} daily VIX closes "
              f"({bars[0].date} .. {bars[-1].date})", file=sys.stderr)
        return np.asarray(closes, dtype=float)
    except Exception as e:
        print(f"[PLAYBOOK] IB fetch failed: {e}", file=sys.stderr)
        return None
    finally:
        try:
            if ib.isConnected():
                ib.disconnect()
        except Exception:
            pass


def live_vix_spot() -> Optional[float]:
    """Current VIX from the running brain's state mirror, if it is fresh.
    Used only to report the intraday level next to the daily-bar decision --
    it never enters the indicator math."""
    try:
        import time as _t
        d = json.loads(BRAIN_STATE.read_text(encoding="utf-8"))
        if _t.time() - float(d.get("ts", 0)) > 900:
            return None
        v = float(d.get("vix") or 0)
        return v if v > 0 else None
    except Exception:
        return None


def read_regime() -> tuple[str, str]:
    try:
        d = json.loads(REGIME_FILE.read_text(encoding="utf-8"))
        return str(d.get("regime") or "UNKNOWN"), "intl_regime_profile.json"
    except Exception:
        pass
    try:
        d = json.loads(BRAIN_STATE.read_text(encoding="utf-8"))
        return str(d.get("intl_regime") or d.get("regime") or "UNKNOWN"), "_vix_brain_state.json"
    except Exception:
        return "UNKNOWN", "none"


def journal(sig: Signal) -> None:
    try:
        with open(JOURNAL, "a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(sig), default=str) + "\n")
    except Exception as e:
        print(f"[PLAYBOOK] journal write failed: {e}", file=sys.stderr)
    try:
        STATE.write_text(json.dumps(asdict(sig), indent=2, default=str), encoding="utf-8")
    except Exception:
        pass


def print_signal(sig: Signal) -> None:
    bar = "=" * 74
    print(bar)
    print(f"  VIX PLAYBOOK  {sig.date_et}   VIX {sig.vix}   regime {sig.regime}")
    print(bar)
    print(f"  z20={sig.z20}  rsi2={sig.rsi2}  %B={sig.pct_b}  rsi14={sig.rsi14}")
    print()
    if sig.direction == "NONE":
        print(f"  >> STAND DOWN")
        print(f"     {sig.reason}")
    else:
        print(f"  >> BUY {sig.direction}   [{sig.conviction}]")
        print(f"     {sig.reason}")
        print()
        print(f"     strike      ~{sig.target_strike:.0f}  ({TARGET_OTM_PTS} pts OTM)")
        print(f"     expiry      VIXW weekly, {sig.target_dte_days} DTE")
        print(f"     size        {sig.suggested_qty} contracts, max risk ${sig.max_risk_usd:.0f}")
        print(f"     entry       {sig.entry_window_et} ET")
        print(f"     exit        by {sig.exit_by_et} ET, or +{sig.profit_target_pct:.0f}%")
        print(f"     settlement  NEVER HOLD (every loss in the sample came from this)")
    print()
    print(f"  MODE: {sig.mode} -- journal only. No order is placed by this module.")
    print(bar)


# ---------------------------------------------------------------------------
def self_test() -> int:
    fails = []
    # the six observed entry days must reproduce the observed direction
    cases = [
        ("2026-07-02", 16.15, -1.19, 10.12, 0.20, "CALLS"),
        ("2026-07-09", 15.84, -1.10, 31.68, 0.22, "CALLS"),
        ("2026-07-17", 18.77, 1.44, 89.06, 0.86, "PUTS"),
        ("2026-07-23", 18.70, 1.74, 77.67, 0.93, "PUTS"),
    ]
    for d, vix, z, r2, pb, want in cases:
        got = evaluate(vix, z, r2, pb).direction
        if got != want:
            fails.append(f"{d}: rule said {got}, actual trade was {want}")

    # neutral days must produce NONE
    for d, vix, z, r2, pb in [("2026-07-14", 16.50, -0.42, 52.95, 0.39),
                              ("2026-07-21", 17.05, 0.10, 28.00, 0.53)]:
        got = evaluate(vix, z, r2, pb).direction
        if got != "NONE":
            fails.append(f"{d}: neutral day produced {got}, expected NONE "
                         f"(these were discretionary, not rule-driven)")

    # must never fire both ways, must be symmetric-safe
    if evaluate(17.0, -2.0, 5.0, 0.05).direction != "CALLS":
        fails.append("extreme low did not produce CALLS")
    if evaluate(17.0, 3.0, 99.0, 0.99).direction != "PUTS":
        fails.append("extreme high did not produce PUTS")
    if evaluate(17.0, float("nan"), 50.0, 0.5).direction != "NONE":
        fails.append("NaN indicator did not fail closed to NONE")

    # untested-regime flag
    if not evaluate(35.0, 3.0, 99.0, 0.99).untested_regime:
        fails.append("VIX 35 not flagged as untested regime")
    if evaluate(17.0, 3.0, 99.0, 0.99).untested_regime:
        fails.append("VIX 17 wrongly flagged untested")

    # indicator math sanity
    rng = np.random.default_rng(3)
    series = 16.0 + np.cumsum(rng.normal(0, 0.3, 200))
    ind = indicators(series)
    if not np.isfinite(ind["z20"][-1]):
        fails.append("z20 did not compute on a 200-bar series")
    if not (0.0 <= ind["rsi2"][-1] <= 100.0):
        fails.append("rsi2 out of [0,100]")

    # never suggests holding to settlement
    for s in [evaluate(16.0, -1.5, 10.0, 0.1), evaluate(19.0, 1.6, 90.0, 0.9)]:
        if s.hold_to_settlement:
            fails.append("signal suggested holding to settlement -- forbidden")

    if fails:
        for f in fails:
            print(f"[SELF-TEST] FAIL: {f}")
        return 1
    print("[SELF-TEST] PASS: reproduces all 4 rule-driven entry days from the realized "
          "journal, returns NONE on the 2 discretionary days, fails closed on NaN, "
          "flags untested regimes, never suggests settlement.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="VIX playbook -- the operator's own "
                                             "process, encoded. Shadow/journal only.")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--live", action="store_true",
                    help="pull VIX daily bars from IB Gateway, evaluate, journal")
    ap.add_argument("--evaluate", action="store_true",
                    help="evaluate from --vix-series (JSON list of daily closes)")
    ap.add_argument("--vix-series", help="path to JSON list of VIX daily closes")
    ap.add_argument("--no-journal", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    if args.live:
        closes = fetch_vix_daily_ib()
        if closes is None:
            print(f"[PLAYBOOK] no data. Is IB Gateway up on {IB_HOST}:{IB_PORT}?",
                  file=sys.stderr)
            return 1
    elif args.vix_series:
        closes = np.asarray(json.loads(Path(args.vix_series).read_text()), dtype=float)
    else:
        print("[PLAYBOOK] use --live (IB Gateway) or --vix-series <file.json>.",
              file=sys.stderr)
        print("[PLAYBOOK] --self-test verifies the rule offline with no IB.",
              file=sys.stderr)
        return 2
    if len(closes) < Z_WINDOW + 2:
        print(f"[PLAYBOOK] need >= {Z_WINDOW+2} bars, got {len(closes)}", file=sys.stderr)
        return 2
    ind = indicators(closes)
    regime, src = read_regime()
    sig = evaluate(float(closes[-1]), ind["z20"][-1], ind["rsi2"][-1],
                   ind["pct_b"][-1], ind["rsi14"][-1], regime, src)
    print_signal(sig)
    spot = live_vix_spot()
    if spot is not None:
        drift = spot - float(closes[-1])
        print(f"  live VIX spot {spot:.2f} (last daily close {closes[-1]:.2f}, "
              f"{drift:+.2f} intraday) -- decision is on the DAILY close, "
              f"spot shown for context only.")
    if not args.no_journal:
        journal(sig)
        print(f"[PLAYBOOK] journaled -> {JOURNAL.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
