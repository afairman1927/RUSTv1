#!/usr/bin/env python3
"""
Universe Selection Gate + Journal  (brain/universe_selection.py)
================================================================
The FRONT DOOR of the trading process, made accountable.

WHY THIS EXISTS
---------------
The MR screener decides WHICH symbols get looked at each day. Until now that
decision was:
  * a hardcoded python dict (SECTOR_ETFS/MIDCAPS) typed by an AI assistant on
    2026-07-13 with no recorded rationale, and
  * a ranking by `net_edge_per_year_pct` computed IN-SAMPLE on the same 2-year
    window used to judge it, with NO correction for having searched 77 symbols.

Measured consequences (2026-08-04, this repo's own data):
  * Under a PURE RANDOM WALK with no mean reversion, the screener's `hit_rate`
    statistic averages 0.633 (stable 0.57-0.65 across vol 15-60%, fat tails,
    vol clustering and drift). The screener's own estimated_hit_rate_mean on
    live signals is 0.643 -- INDISTINGUISHABLE FROM NOISE.
  * The `tradeable` gate (hit>=0.55, net>0, 0<half_life<=12) is passed by
    47.5% of pure random walks. The live scan passes 36.4% of real symbols.
    The gate does not discriminate.
  * Realized target-hit at 8 daily bars was 0.308 vs 0.643 estimated
    (mean_reversion_horizon.json, n=65 scored).

So this module replaces "rank in-sample, take the top" with a testable claim
per symbol, corrected for multiple testing, journaled for later study.

WHAT IT TESTS
-------------
Per symbol i, over completed reversion events j in the FIT window:

    x_ij = gross_pct_ij  -  benchmark_ij  -  cost_round_trip_pct_i

    H0_i : E[x_ij] <= 0     (one-sided, "greater")

  * gross_pct_ij   signed in the trade direction (+ = favorable), from the
                   screener's OWN extract_events, so the null attacks the live
                   decision rule and not a proxy.
  * benchmark_ij   the benchmark's return over the SAME bar span, signed the
                   same way. Mid-caps are de-marketed against their own sector
                   ETF; sector ETFs and benchmarks against SPY. This matters:
                   the universe deliberately holds 11 sector ETFs AND 67 of
                   their own constituents, so plain BH independence is
                   indefensible without removing the common factor. It also
                   turns the null into the economically meaningful question --
                   "does this name revert MORE than its sector?"
  * cost_i         full round trip (spread + 2x commission + 2x slippage),
                   frozen at decision time. Net-of-cost doctrine, at the gate.

Statistic: one-sample Student-t (NOT normal -- at n=8-25 the normal
approximation is materially anti-conservative), upper tail via the regularized
incomplete beta, stdlib only.

Correction: Benjamini-Hochberg step-up at q=FDR_Q, with the more conservative
Benjamini-Yekutieli haircut computed and journaled alongside so either can be
re-graded offline without a re-run.

Walk-forward: statistics are fit on an OLDER window and the surviving claim is
verified on a LATER, disjoint window (verify starts fit_end + 1 day -- the same
off-by-one contamination fix walk_forward.py:143-149 already carries). A symbol
that passes in fit but fails verify is journaled as OOS_FAIL, not silently kept.

STRICTLY READ-ONLY
------------------
Market-data requests only. No orders, no UDP, no writes to any file another
module owns. Its own IB clientId. Does NOT touch the running --watch screener.
Journals ACCEPTED AND REJECTED symbols alike: recording only winners is
survivorship-biased selection logging and makes selection skill unmeasurable.

OUTPUTS (additive)
------------------
  universe_selection.jsonl   append-only, one record per symbol per run
  _universe_selection.json   latest full run (gitignored _*_state-style mirror)
  vetted_universe.json       the survivors, consumable via screener --universe

USAGE
    python universe_selection.py --self-test        # offline, no IB
    python universe_selection.py --dry-run          # IB, journal, write nothing else
    python universe_selection.py                    # full run + vetted universe
    python universe_selection.py --rationale "..."  # attach the day's thesis
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random as _random
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import zoneinfo

import numpy as np

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

# Import the screener's OWN primitives so event semantics are identical by
# construction. If these ever diverge, the correction stops describing the
# live decision rule -- that is why we import rather than reimplement.
from mean_reversion_screener import (  # noqa: E402
    Bars,
    zscore_series,
    extract_events,
    corwin_schultz_spread,
    round_trip_cost_pct,
    half_life,
    SECTOR_ETFS,
    MIDCAP_BENCHMARKS,
    MIDCAPS,
    LEVERAGED_BLACKLIST,
    Z_WINDOW,
    Z_ENTRY,
    EVENT_TIMEOUT,
    IB_VOLUME_MULT,
    MIN_DOLLAR_VOL,
)

RUST_ROOT = _HERE.parent
JOURNAL_FILE = RUST_ROOT / "universe_selection.jsonl"
STATE_FILE = RUST_ROOT / "_universe_selection.json"
VETTED_FILE = RUST_ROOT / "vetted_universe.json"
ERR_FILE = RUST_ROOT / "_universe_selection.err"
BRAIN_STATE = RUST_ROOT / "_vix_brain_state.json"

ET = zoneinfo.ZoneInfo("America/New_York")

SCHEMA_VERSION = "athena_universe_selection_v1"

# ---- IB -------------------------------------------------------------------
IB_HOST = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = int(os.getenv("UNIVERSE_SEL_CLIENT_ID", str(_random.randint(9500, 9949))))
IB_MKT_DATA_TYPE = int(os.getenv("UNIVERSE_SEL_MKT_DATA_TYPE", "3"))

# ---- Selection parameters -------------------------------------------------
# 5Y not 2Y: daily bars do not hit the ~55-day intraday IB ceiling, and 2Y
# supports exactly ONE 18m/6m fold (a single draw, not a distribution) while
# also starving the t-test of events. This is the binding power constraint.
BAR_DURATION = os.getenv("UNIVERSE_SEL_DURATION", "5 Y")
FIT_DAYS = 548           # ~18 months, CALENDAR days (build_folds uses timedelta)
VERIFY_DAYS = 183        # ~6 months
EMBARGO_DAYS = 1         # verify starts fit_end + 1 day (contamination fix)
MIN_EVENTS = 8           # below this a symbol is NOT a hypothesis at all
FDR_Q = 0.10             # Benjamini-Hochberg target false discovery rate
BENCHMARK_DEFAULT = "SPY"

HIST_PACE_SEC = 0.35


# ===========================================================================
# Statistics -- stdlib only, no scipy
# ===========================================================================
def _betacf(a: float, b: float, x: float, itmax: int = 300, eps: float = 3e-12) -> float:
    """Continued fraction for the incomplete beta (modified Lentz)."""
    tiny = 1e-30
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, itmax + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc_reg(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta I_x(a,b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbeta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    front = math.exp(lbeta + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbeta + b * math.log1p(-x) + a * math.log(x)) * _betacf(b, a, 1.0 - x) / b


def t_sf(t: float, dof: float) -> float:
    """Upper-tail P(T > t) for Student-t. One-sided p-value."""
    if dof <= 0:
        return float("nan")
    x = dof / (dof + t * t)
    tail = 0.5 * betainc_reg(dof / 2.0, 0.5, x)
    return tail if t > 0 else 1.0 - tail


def one_sample_t(x: List[float]) -> Tuple[float, float, float, float, int]:
    """Return (mean, stdev, t, one_sided_p_greater, n)."""
    n = len(x)
    if n < 2:
        return (float("nan"),) * 4 + (n,)
    arr = np.asarray(x, dtype=float)
    mu = float(arr.mean())
    sd = float(arr.std(ddof=1))
    if sd <= 0 or not math.isfinite(sd):
        # degenerate: all identical. Positive constant = certain win, but with
        # zero variance the t-stat is undefined; treat as non-significant
        # rather than infinitely significant (fail closed).
        return mu, sd, float("nan"), 1.0, n
    t = mu / (sd / math.sqrt(n))
    return mu, sd, t, t_sf(t, n - 1), n


def benjamini_hochberg(pvals: List[float], q: float) -> Tuple[List[float], float, int]:
    """BH step-up. Returns (adjusted q-values aligned to input order,
    the p-value threshold actually used, number of rejections)."""
    m = len(pvals)
    if m == 0:
        return [], 0.0, 0
    order = sorted(range(m), key=lambda i: pvals[i])
    adj = [1.0] * m
    running = 1.0
    # step-down over sorted p to get monotone adjusted values
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        val = pvals[i] * m / rank
        running = min(running, val)
        adj[i] = min(1.0, running)
    thresh = 0.0
    k = 0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        if pvals[i] <= q * rank / m:
            thresh = q * rank / m
            k = rank
            break
    return adj, thresh, k


def benjamini_yekutieli(pvals: List[float], q: float) -> Tuple[List[float], float, int]:
    """BY -- BH with the harmonic-number haircut, valid under arbitrary
    dependence. Conservative counterpart, journaled alongside BH."""
    m = len(pvals)
    if m == 0:
        return [], 0.0, 0
    c_m = sum(1.0 / i for i in range(1, m + 1))
    adj, thresh, k = benjamini_hochberg(pvals, q / c_m)
    adj_by = [min(1.0, a * c_m) for a in adj]
    return adj_by, thresh, k


# ===========================================================================
# Records
# ===========================================================================
@dataclass
class SelectionRecord:
    # --- identity / provenance (all lookahead-safe at decision time) -------
    schema: str = SCHEMA_VERSION
    run_id: str = ""
    decision_ts: str = ""           # UTC ISO, when the decision was made
    decision_date_et: str = ""      # ET trading date -- the join key
    symbol: str = ""
    sector: str = ""
    kind: str = ""                  # sector-etf | benchmark | midcap | scanner | custom
    source: str = ""                # CORE_SECTOR | CORE_MIDCAP | SCANNER | ANALYST | SECTOR_FLOW
    rationale: str = ""             # free text -- WHY this name was considered
    benchmark: str = ""             # what it was de-marketed against

    # --- windows (explicit, so IS vs OOS is never ambiguous) --------------
    bars_duration_str: str = ""     # rows either side of a change are NOT poolable
    fit_start: str = ""
    fit_end: str = ""
    verify_start: str = ""
    verify_end: str = ""

    # --- point-in-time inputs --------------------------------------------
    last_price: float = 0.0
    dollar_vol_20d: float = 0.0
    liquid: bool = False
    cost_round_trip_pct: float = 0.0
    spread_source: str = ""

    # --- FIT-window statistics (IN-SAMPLE, labelled as such) --------------
    fit_events: int = 0
    fit_hit_rate: float = 0.0
    fit_gross_mean_pct: float = 0.0
    fit_excess_mean_pct: float = 0.0     # de-marketed, net-of-cost
    fit_excess_sd_pct: float = 0.0
    fit_t_stat: float = 0.0
    fit_p_raw: float = 1.0
    fit_half_life: float = 0.0

    # --- multiple-testing provenance --------------------------------------
    hypotheses_tested: int = 0           # m -- the number searched THAT DAY
    fdr_q_target: float = 0.0
    q_value_bh: float = 1.0
    q_value_by: float = 1.0
    survives_bh: bool = False
    survives_by: bool = False

    # --- VERIFY-window statistics (OUT-OF-SAMPLE) -------------------------
    verify_events: int = 0
    verify_hit_rate: float = 0.0
    verify_excess_mean_pct: float = 0.0
    verify_t_stat: float = 0.0
    verify_p_raw: float = 1.0
    verify_positive: bool = False

    # --- the decision -----------------------------------------------------
    decision: str = ""              # ACCEPTED | REJECTED
    reject_reason: str = ""         # NOT_LIQUID | TOO_FEW_EVENTS | FAILED_FDR |
                                    # OOS_FAIL | BLACKLISTED | NO_DATA
    legacy_tradeable: bool = False  # what the OLD in-sample gate would have said
    legacy_net_edge_per_year_pct: float = 0.0

    # --- regime context ---------------------------------------------------
    regime: str = ""
    vix: Optional[float] = None

    # --- filled later by the outcome joiner (NOT available at decision) ----
    outcome_filled: bool = False


# ===========================================================================
# IB data
# ===========================================================================
class IBData:
    def __init__(self):
        from ib_insync import IB
        self.ib = IB()
        self.contracts: Dict[str, object] = {}

    def connect(self) -> None:
        print(f"[UNIVERSE] IB {IB_HOST}:{IB_PORT} clientId={IB_CLIENT_ID} "
              f"(read-only, market data only)", file=sys.stderr)
        self.ib.connect(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=20)
        self.ib.reqMarketDataType(IB_MKT_DATA_TYPE)

    def disconnect(self) -> None:
        try:
            if self.ib.isConnected():
                self.ib.disconnect()
        except Exception:
            pass

    def qualify(self, symbols: List[str]) -> Dict[str, object]:
        from ib_insync import Stock
        todo = [s for s in symbols if s not in self.contracts]
        if todo:
            try:
                qs = self.ib.qualifyContracts(*[Stock(s, "SMART", "USD") for s in todo])
            except Exception as e:
                print(f"[UNIVERSE] qualify error: {e}", file=sys.stderr)
                qs = []
            for c in qs:
                if getattr(c, "conId", None):
                    self.contracts[c.symbol] = c
        return {s: self.contracts[s] for s in symbols if s in self.contracts}

    def fetch_daily(self, symbol: str) -> Optional[Bars]:
        c = self.contracts.get(symbol)
        if c is None:
            return None
        bars = None
        for what in ("ADJUSTED_LAST", "TRADES"):
            try:
                bars = self.ib.reqHistoricalData(
                    c, endDateTime="", durationStr=BAR_DURATION,
                    barSizeSetting="1 day", whatToShow=what,
                    useRTH=True, formatDate=1, keepUpToDate=False)
            except Exception:
                bars = None
            if bars:
                break
        if not bars or len(bars) < Z_WINDOW * 3:
            return None
        rows = [(b.date, b.open, b.high, b.low, b.close, b.volume) for b in bars
                if b.close and b.close > 0 and b.high and b.low and b.high >= b.low > 0]
        if len(rows) < Z_WINDOW * 3:
            return None
        ts = np.array([time.mktime(d.timetuple()) for d, *_ in rows], dtype=np.int64)
        cols = list(zip(*[(o, h, l, cl, float(v) if v and v > 0 else 0.0)
                          for _, o, h, l, cl, v in rows]))
        return Bars(symbol=symbol, ts=ts,
                    open=np.asarray(cols[0], float), high=np.asarray(cols[1], float),
                    low=np.asarray(cols[2], float), close=np.asarray(cols[3], float),
                    vol=np.asarray(cols[4], float) * IB_VOLUME_MULT)


# ===========================================================================
# Core: de-marketed, net-of-cost excess returns per event
# ===========================================================================
def _aligned_benchmark(sym_ts: np.ndarray, bench: Bars) -> Optional[np.ndarray]:
    """Map benchmark closes onto the symbol's bar timestamps. Returns None if
    coverage is insufficient. Uses exact-day matching -- a benchmark bar must
    exist for the symbol's day or that day is dropped from the test."""
    lut = {int(t): i for i, t in enumerate(bench.ts)}
    out = np.full(len(sym_ts), np.nan)
    for i, t in enumerate(sym_ts):
        j = lut.get(int(t))
        if j is not None:
            out[i] = bench.close[j]
    if np.isnan(out).mean() > 0.25:
        return None
    return out


def excess_events(bars: Bars, bench_close: Optional[np.ndarray],
                  cost_pct: float, lo: int, hi: int) -> Tuple[List[float], int, float]:
    """Events whose START index falls in [lo, hi). Returns
    (excess move % per event, n_events, hit_rate)."""
    z, _m, _s = zscore_series(bars.close, Z_WINDOW)
    events, _open = extract_events(z, bars.close, Z_ENTRY, EVENT_TIMEOUT)
    xs: List[float] = []
    n = 0
    wins = 0
    for e in events:
        if not (lo <= e.start_idx < hi):
            continue
        end_idx = min(e.start_idx + e.bars, len(bars.close) - 1)
        n += 1
        if e.reverted:
            wins += 1
        b = 0.0
        if bench_close is not None:
            b0, b1 = bench_close[e.start_idx], bench_close[end_idx]
            if np.isfinite(b0) and np.isfinite(b1) and b0 > 0:
                # signed the same way as the trade direction
                b = e.side * (b1 - b0) / b0 * 100.0
        xs.append(e.move_pct - b - cost_pct)
    hr = (wins / n) if n else 0.0
    return xs, n, hr


def split_indices(ts: np.ndarray) -> Tuple[int, int, int, Dict[str, str]]:
    """Walk-forward split by CALENDAR days. Returns
    (fit_lo, fit_hi, verify_hi, window_labels). verify starts fit_end+embargo."""
    last = datetime.fromtimestamp(int(ts[-1]), tz=ET).date()
    verify_start_d = last - timedelta(days=VERIFY_DAYS)
    fit_end_d = verify_start_d - timedelta(days=EMBARGO_DAYS)
    fit_start_d = fit_end_d - timedelta(days=FIT_DAYS)

    def idx_of(d):
        for i, t in enumerate(ts):
            if datetime.fromtimestamp(int(t), tz=ET).date() >= d:
                return i
        return len(ts)

    fit_lo = idx_of(fit_start_d)
    fit_hi = idx_of(fit_end_d)
    ver_hi = len(ts)
    labels = {
        "fit_start": fit_start_d.isoformat(),
        "fit_end": fit_end_d.isoformat(),
        "verify_start": verify_start_d.isoformat(),
        "verify_end": last.isoformat(),
    }
    return fit_lo, fit_hi, ver_hi, labels


# ===========================================================================
# Universe assembly with provenance
# ===========================================================================
def build_candidates(rationale: str) -> Dict[str, dict]:
    """symbol -> {sector, kind, source, rationale, benchmark}"""
    out: Dict[str, dict] = {}
    for sym, sec in SECTOR_ETFS.items():
        out[sym] = dict(sector=sec, kind="sector-etf", source="CORE_SECTOR",
                        rationale="Structural: SPDR sector ETF, always considered "
                                  "as the sector-level reversion vehicle.",
                        benchmark=BENCHMARK_DEFAULT)
    for sym, sec in MIDCAP_BENCHMARKS.items():
        out[sym] = dict(sector=sec, kind="benchmark", source="CORE_SECTOR",
                        rationale="Structural: mid-cap tape benchmark.",
                        benchmark=BENCHMARK_DEFAULT)
    # invert MIDCAPS -> sector key, and map each to its sector ETF benchmark
    sector_to_etf = {v: k for k, v in SECTOR_ETFS.items()}
    for sec, syms in MIDCAPS.items():
        for sym in syms:
            out.setdefault(sym, dict(
                sector=sec, kind="midcap", source="CORE_MIDCAP",
                rationale=(rationale or
                           "Curated liquid mid-cap list authored 2026-07-13 by AI "
                           "assistant; NO per-name thesis was recorded at the time. "
                           "This record exists to make that gap explicit and "
                           "measurable."),
                benchmark=sector_to_etf.get(sec, BENCHMARK_DEFAULT)))
    return {s: v for s, v in out.items() if s not in LEVERAGED_BLACKLIST}


def read_regime() -> dict:
    try:
        st = json.loads(BRAIN_STATE.read_text(encoding="utf-8"))
        return {"regime": st.get("regime"), "vix": st.get("vix")}
    except Exception:
        return {}


# ===========================================================================
# Run
# ===========================================================================
def run(args) -> int:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    cands = build_candidates(args.rationale)
    regime = read_regime()

    ibd = IBData()
    try:
        ibd.connect()
    except Exception as e:
        _err(f"IB connect failed: {e}")
        print(f"[UNIVERSE] IB connect failed: {e}", file=sys.stderr)
        return 1

    try:
        needed = sorted(set(cands) | set(SECTOR_ETFS) | {BENCHMARK_DEFAULT})
        print(f"[UNIVERSE] qualifying {len(needed)} contracts...", file=sys.stderr)
        ok = ibd.qualify(needed)
        print(f"[UNIVERSE] fetching {BAR_DURATION} daily bars for {len(ok)}...",
              file=sys.stderr)

        bars: Dict[str, Bars] = {}
        for n, sym in enumerate(sorted(ok), 1):
            b = ibd.fetch_daily(sym)
            if b is not None:
                bars[sym] = b
            if n % 20 == 0:
                print(f"[UNIVERSE]   ...{n}/{len(ok)}", file=sys.stderr)
            ibd.ib.sleep(HIST_PACE_SEC)
    finally:
        ibd.disconnect()

    if BENCHMARK_DEFAULT not in bars:
        _err("benchmark SPY unavailable -- refusing to write (fail closed)")
        print("[UNIVERSE] SPY missing; cannot de-market. Aborting.", file=sys.stderr)
        return 2

    # ---- pass 1: per-symbol fit statistics -------------------------------
    recs: List[SelectionRecord] = []
    pvals: List[float] = []
    testable: List[int] = []

    for sym, meta in sorted(cands.items()):
        r = SelectionRecord(
            run_id=run_id,
            decision_ts=datetime.now(timezone.utc).isoformat(),
            decision_date_et=datetime.now(ET).date().isoformat(),
            symbol=sym, sector=meta["sector"], kind=meta["kind"],
            source=meta["source"], rationale=meta["rationale"],
            benchmark=meta["benchmark"], bars_duration_str=BAR_DURATION,
            fdr_q_target=FDR_Q,
            regime=str(regime.get("regime") or ""), vix=regime.get("vix"),
        )
        b = bars.get(sym)
        if b is None:
            r.decision, r.reject_reason = "REJECTED", "NO_DATA"
            recs.append(r)
            continue

        fit_lo, fit_hi, ver_hi, labels = split_indices(b.ts)
        r.fit_start, r.fit_end = labels["fit_start"], labels["fit_end"]
        r.verify_start, r.verify_end = labels["verify_start"], labels["verify_end"]

        r.last_price = float(b.close[-1])
        r.dollar_vol_20d = float(np.mean(b.close[-Z_WINDOW:] * b.vol[-Z_WINDOW:]))
        r.liquid = r.dollar_vol_20d >= MIN_DOLLAR_VOL
        cs = corwin_schultz_spread(b.high, b.low, b.close)
        r.spread_source = "CS_EST"
        r.cost_round_trip_pct = round(round_trip_cost_pct(r.last_price, cs), 4)
        hl = half_life(b.close)
        r.fit_half_life = round(hl, 2) if math.isfinite(hl) else -1.0

        bench_b = bars.get(meta["benchmark"]) or bars.get(BENCHMARK_DEFAULT)
        bench_close = _aligned_benchmark(b.ts, bench_b) if bench_b is not None else None

        xs, n_ev, hr = excess_events(b, bench_close, r.cost_round_trip_pct, fit_lo, fit_hi)
        r.fit_events, r.fit_hit_rate = n_ev, round(hr, 3)
        if n_ev:
            z, _m, _s = zscore_series(b.close, Z_WINDOW)
            ev_all, _o = extract_events(z, b.close, Z_ENTRY, EVENT_TIMEOUT)
            g = [e.move_pct for e in ev_all if fit_lo <= e.start_idx < fit_hi]
            r.fit_gross_mean_pct = round(float(np.mean(g)), 3) if g else 0.0

        if not r.liquid:
            r.decision, r.reject_reason = "REJECTED", "NOT_LIQUID"
            recs.append(r)
            continue
        if n_ev < MIN_EVENTS:
            r.decision, r.reject_reason = "REJECTED", "TOO_FEW_EVENTS"
            recs.append(r)
            continue

        mu, sd, t, p, _n = one_sample_t(xs)
        r.fit_excess_mean_pct = round(mu, 4)
        r.fit_excess_sd_pct = round(sd, 4) if math.isfinite(sd) else 0.0
        r.fit_t_stat = round(t, 4) if math.isfinite(t) else 0.0
        r.fit_p_raw = round(p, 6)
        testable.append(len(recs))
        pvals.append(p)
        recs.append(r)

    # ---- pass 2: multiple-testing correction across the day's searches ----
    m = len(pvals)
    if m:
        adj_bh, _thr, n_rej = benjamini_hochberg(pvals, FDR_Q)
        adj_by, _thr2, _k2 = benjamini_yekutieli(pvals, FDR_Q)
        for slot, i in enumerate(testable):
            recs[i].hypotheses_tested = m
            recs[i].q_value_bh = round(adj_bh[slot], 6)
            recs[i].q_value_by = round(adj_by[slot], 6)
            recs[i].survives_bh = adj_bh[slot] <= FDR_Q
            recs[i].survives_by = adj_by[slot] <= FDR_Q
    else:
        n_rej = 0

    # ---- pass 3: out-of-sample verification of FDR survivors -------------
    for i in testable:
        r = recs[i]
        if not r.survives_bh:
            r.decision, r.reject_reason = "REJECTED", "FAILED_FDR"
            continue
        b = bars[r.symbol]
        fit_lo, fit_hi, ver_hi, _lab = split_indices(b.ts)
        bench_b = bars.get(r.benchmark) or bars.get(BENCHMARK_DEFAULT)
        bench_close = _aligned_benchmark(b.ts, bench_b) if bench_b is not None else None
        xs_v, n_v, hr_v = excess_events(b, bench_close, r.cost_round_trip_pct,
                                        fit_hi, ver_hi)
        r.verify_events, r.verify_hit_rate = n_v, round(hr_v, 3)
        if n_v >= 3:
            mu_v, _sd_v, t_v, p_v, _ = one_sample_t(xs_v)
            r.verify_excess_mean_pct = round(mu_v, 4)
            r.verify_t_stat = round(t_v, 4) if math.isfinite(t_v) else 0.0
            r.verify_p_raw = round(p_v, 6)
            r.verify_positive = mu_v > 0
        else:
            r.verify_positive = False
        if r.verify_positive:
            r.decision = "ACCEPTED"
        else:
            r.decision, r.reject_reason = "REJECTED", "OOS_FAIL"

    for r in recs:
        if not r.decision:
            r.decision, r.reject_reason = "REJECTED", r.reject_reason or "FAILED_FDR"

    accepted = [r for r in recs if r.decision == "ACCEPTED"]

    # ---- report -----------------------------------------------------------
    print()
    print("=" * 78)
    print(f"UNIVERSE SELECTION  run={run_id}  regime={regime.get('regime')}")
    print("=" * 78)
    print(f"  candidates considered : {len(recs)}")
    print(f"  hypotheses tested (m) : {m}   [liquid, >={MIN_EVENTS} events]")
    print(f"  survive BH q<={FDR_Q}      : {sum(1 for r in recs if r.survives_bh)}")
    print(f"  survive BY (conserv.) : {sum(1 for r in recs if r.survives_by)}")
    print(f"  ACCEPTED (BH + OOS)   : {len(accepted)}")
    print(f"  fit window            : {recs[0].fit_start} -> {recs[0].fit_end}"
          if recs else "")
    print(f"  verify window         : {recs[0].verify_start} -> {recs[0].verify_end}"
          if recs else "")
    print()
    if accepted:
        print("  ACCEPTED:")
        for r in sorted(accepted, key=lambda x: x.q_value_bh):
            print(f"    {r.symbol:>6}  excess={r.fit_excess_mean_pct:+.3f}%/ev  "
                  f"t={r.fit_t_stat:+.2f}  q_BH={r.q_value_bh:.4f}  "
                  f"OOS={r.verify_excess_mean_pct:+.3f}% (n={r.verify_events})")
    else:
        print("  ACCEPTED: none. No symbol's de-marketed net-of-cost reversion")
        print("  survived multiple-testing correction across the searched set.")
        print("  This is a RESULT, not a failure -- see the near-misses below.")
    near = sorted([r for r in recs if r.fit_p_raw < 0.5 and r.hypotheses_tested],
                  key=lambda x: x.fit_p_raw)[:10]
    if near:
        print()
        print("  closest to significance (raw p, BEFORE correction):")
        for r in near:
            print(f"    {r.symbol:>6}  n={r.fit_events:>3}  excess={r.fit_excess_mean_pct:+.3f}%  "
                  f"p_raw={r.fit_p_raw:.4f}  q_BH={r.q_value_bh:.4f}")
    print()

    if args.dry_run:
        print("[UNIVERSE] --dry-run: journaling only, no vetted_universe.json written.")

    _write_outputs(run_id, recs, accepted, regime, m, args)
    return 0


def _err(msg: str) -> None:
    try:
        with open(ERR_FILE, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now(timezone.utc).isoformat()}  {msg}\n")
    except Exception:
        pass


def _write_outputs(run_id, recs, accepted, regime, m, args) -> None:
    # 1) append-only journal -- accepted AND rejected
    try:
        with open(JOURNAL_FILE, "a", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(asdict(r), default=str) + "\n")
        print(f"[UNIVERSE] journaled {len(recs)} records -> {JOURNAL_FILE.name}")
    except Exception as e:
        _err(f"journal write failed: {e}")

    # 2) latest-state mirror
    snap = {
        "schema": SCHEMA_VERSION, "run_id": run_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "regime": regime, "hypotheses_tested": m, "fdr_q": FDR_Q,
        "bars_duration": BAR_DURATION,
        "counts": {
            "considered": len(recs),
            "accepted": len(accepted),
            "rejected": len(recs) - len(accepted),
        },
        "records": [asdict(r) for r in recs],
    }
    try:
        STATE_FILE.write_text(json.dumps(snap, indent=2, default=str), encoding="utf-8")
    except Exception as e:
        _err(f"state write failed: {e}")

    # 3) vetted universe -- FAIL CLOSED: never overwrite a good prior file
    #    with an empty one just because today's run found nothing.
    if args.dry_run:
        return
    if not accepted:
        _err(f"run {run_id}: 0 accepted -- preserving prior vetted_universe.json")
        print("[UNIVERSE] 0 accepted: prior vetted_universe.json left UNCHANGED "
              "(fail-closed).")
        return
    try:
        VETTED_FILE.write_text(json.dumps(
            {sym: rec.sector for sym, rec in
             ((r.symbol, r) for r in accepted)}, indent=2), encoding="utf-8")
        print(f"[UNIVERSE] wrote {len(accepted)} symbols -> {VETTED_FILE.name}")
    except Exception as e:
        _err(f"vetted write failed: {e}")


# ===========================================================================
# Self-test -- offline, no IB
# ===========================================================================
def self_test() -> int:
    fails: List[str] = []
    rng = np.random.default_rng(7)

    # --- t-distribution correctness against known values -----------------
    # P(T > 2.228) with dof=10 is 0.025 (standard table)
    got = t_sf(2.228, 10)
    if abs(got - 0.025) > 0.001:
        fails.append(f"t_sf(2.228,10)={got:.5f}, expected ~0.025")
    got = t_sf(0.0, 5)
    if abs(got - 0.5) > 1e-9:
        fails.append(f"t_sf(0,5)={got}, expected 0.5")
    got = t_sf(-2.228, 10)
    if abs(got - 0.975) > 0.001:
        fails.append(f"t_sf(-2.228,10)={got:.5f}, expected ~0.975")

    # --- BH behaves ------------------------------------------------------
    adj, _t, k = benjamini_hochberg([0.001, 0.008, 0.039, 0.041, 0.9], 0.05)
    if k < 1:
        fails.append("BH rejected nothing on a clearly-signalled p-vector")
    if any(adj[i] < adj[i - 1] - 1e-12 for i in range(1, len(adj))
           if [0.001, 0.008, 0.039, 0.041, 0.9][i] >= [0.001, 0.008, 0.039, 0.041, 0.9][i - 1]):
        fails.append("BH adjusted q-values are not monotone in p")
    adj_all_null, _t2, k2 = benjamini_hochberg([0.5, 0.6, 0.7, 0.8, 0.99], 0.10)
    if k2 != 0:
        fails.append("BH rejected under an all-null p-vector")

    # BY must be at least as conservative as BH
    p = [0.001, 0.02, 0.04, 0.3, 0.7]
    a_bh, _, _ = benjamini_hochberg(p, 0.10)
    a_by, _, _ = benjamini_yekutieli(p, 0.10)
    if any(by < bh - 1e-12 for by, bh in zip(a_by, a_bh)):
        fails.append("BY produced a SMALLER q-value than BH somewhere")

    # --- FDR controls false positives on pure noise ----------------------
    # 200 null symbols, ~15 events each. At q=0.10 we expect very few rejections.
    null_p = []
    for _ in range(200):
        xs = list(rng.normal(0.0, 2.0, 15))       # zero-mean excess = H0 true
        _mu, _sd, _t, pv, _n = one_sample_t(xs)
        null_p.append(pv)
    _adj, _thr, rejections = benjamini_hochberg(null_p, 0.10)
    if rejections > 6:
        fails.append(f"FDR let {rejections}/200 pure-null symbols through at q=0.10")

    # --- and it still detects a real effect ------------------------------
    mixed_p = list(null_p)
    for _ in range(10):
        xs = list(rng.normal(2.5, 2.0, 15))       # genuine positive excess
        _mu, _sd, _t, pv, _n = one_sample_t(xs)
        mixed_p.append(pv)
    _adj2, _thr3, rej2 = benjamini_hochberg(mixed_p, 0.10)
    if rej2 < 3:
        fails.append(f"FDR found only {rej2} of 10 genuine effects -- too blunt")

    # --- excess_events de-markets correctly -------------------------------
    n = 400
    base = 100.0 + np.cumsum(rng.normal(0, 0.5, n))
    b = Bars("T", (np.arange(n) * 86400 + 1_700_000_000).astype(np.int64),
             base, base + 0.3, base - 0.3, base, np.full(n, 1e6))
    xs_nobench, n1, _hr = excess_events(b, None, 0.0, 0, n)
    # a benchmark identical to the symbol must drive excess to ~ -cost
    same = base.copy()
    xs_same, n2, _ = excess_events(b, same, 0.0, 0, n)
    if n1 != n2:
        fails.append("event count changed when a benchmark was supplied")
    if n2 and abs(float(np.mean(xs_same))) > 1e-6:
        fails.append(f"self-benchmarked excess should be ~0, got {np.mean(xs_same):.6f}")
    if n1 and abs(float(np.mean(xs_nobench))) < 1e-9:
        fails.append("un-benchmarked excess collapsed to zero (suspicious)")

    # --- cost is actually subtracted --------------------------------------
    xs_cost, _n3, _ = excess_events(b, same, 1.0, 0, n)
    if xs_cost and abs(float(np.mean(xs_cost)) + 1.0) > 1e-6:
        fails.append("cost was not subtracted from excess returns")

    # --- window split is disjoint and ordered -----------------------------
    ts = np.array([int(time.mktime((datetime(2021, 1, 4) + timedelta(days=i)).timetuple()))
                   for i in range(1500)], dtype=np.int64)
    lo, hi, vhi, lab = split_indices(ts)
    if not (lo < hi < vhi):
        fails.append(f"split indices not ordered: {lo},{hi},{vhi}")
    if not (lab["fit_end"] < lab["verify_start"]):
        fails.append("fit_end is not strictly before verify_start (contamination)")

    if fails:
        for f in fails:
            print(f"[SELF-TEST] FAIL: {f}")
        return 1
    print(f"[SELF-TEST] PASS: t-dist exact vs tables; BH/BY monotone and BY "
          f"conservative; FDR let {rejections}/200 pure nulls through at q=0.10; "
          f"on 200 nulls + 10 real effects it made {rej2} total discoveries "
          f"(<= {rej2 - 10} false); de-marketing and cost subtraction exact to "
          f"1e-6; fit/verify windows strictly disjoint.")
    return 0


def parse_args():
    p = argparse.ArgumentParser(
        description="Universe selection gate + journal (read-only, IBKR data). "
                    "BH-FDR corrected, de-marketed, net-of-cost, walk-forward verified.")
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--dry-run", action="store_true",
                   help="journal the decision but do not write vetted_universe.json")
    p.add_argument("--rationale", default="",
                   help="the day's selection thesis, recorded on every CORE_MIDCAP row")
    p.add_argument("--fdr-q", type=float, default=FDR_Q)
    return p.parse_args()


def main() -> int:
    args = parse_args()
    if args.self_test:
        return self_test()
    global FDR_Q
    FDR_Q = args.fdr_q
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
