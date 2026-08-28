"""
Walk-Forward Harness -- tune on OLD data, judge ONLY on unseen NEW data.
========================================================================
Wraps backtest_engine.run_backtest() unchanged. This is the reorder the
whole validation stack hangs off: the existing grid search fits AND scores
every combo on one shared window (backtest_driver.py:420,518), so the
winners it hardcodes into the live brain have never been evaluated on data
they didn't already see. This harness fixes the ORDER:

    fold k:  [ train window ]  ->  grid runs HERE, winner selected HERE
                               ->  winner runs FROZEN on [ test window ]
    headline numbers = pooled TEST-window (OOS) results ONLY.

The engine's own entry-window gating (config.data_start_date/data_end_date
+ the 1-min-floor clamp) does the partitioning: indicators warm up causally,
entries are only allowed inside the fold's window, so IS and OOS trade sets
are disjoint by construction (asserted in --self-test).

Selection inside the train fold is by DAILY Sharpe with a minimum-trade
floor (closes the max(1,trades) scoring hole in backtest_driver.py:183).
The report records configs_tried and the cross-config SR variance so
validation_funnel.py can apply the deflated-Sharpe multiple-testing
correction -- selection across N configs inflates the best score even when
every config is noise.

Honesty note: with the ~55-day IB 1-min window this yields only 2-3 short
folds -- enough to stop selecting pure noise, NOT enough to claim a durable
edge. Every week of bar archiving grows the folds. The 15-year daily-bar
gauntlet the design doc describes needs the archive to accumulate first.

Outputs:
    backtest_results/walk_forward_report.json   (+ dated copy)
      every headline metric is OOS-only; per-fold IS metrics are kept for
      the funnel's IS-vs-OOS degradation filter.

Usage:
    python walk_forward.py                         # trimmed 216-combo grid, IB/cache data
    python walk_forward.py --synthetic --num-combos 8
    python walk_forward.py --train-days 30 --test-days 10 --step-days 10
    python walk_forward.py --anchored              # growing train window
    python walk_forward.py --self-test             # offline validation
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import fields
from datetime import datetime, date, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from backtest_config import (
    BacktestConfig, VixMeanRevertParams, ChandelierParams,
    generate_param_combinations,
)
from backtest_driver import TRIMMED_GRID, run_backtest_with_config
from data_loaders import load_all_data, generate_synthetic_data
from backtest_metrics import summarize_trades, sharpe_per_trade, net_trade_pnls

SCHEMA = "athena_walk_forward_v1"
REPORT_DIR = Path(__file__).resolve().parent / "backtest_results"
REPORT_FILE = REPORT_DIR / "walk_forward_report.json"

STARTING_CASH = 10_000.0
COMMISSION = 1.00
_VIX_FIELDS = {f.name for f in fields(VixMeanRevertParams)}
_CH_FIELDS = {f.name for f in fields(ChandelierParams)}


def _config_for(combo: dict, start: str, end: str) -> BacktestConfig:
    cfg = BacktestConfig(
        vix_params=VixMeanRevertParams(**{k: v for k, v in combo.items() if k in _VIX_FIELDS}),
        chandelier_params=ChandelierParams(**{k: v for k, v in combo.items() if k in _CH_FIELDS}),
    )
    cfg.data_start_date = start
    cfg.data_end_date = end
    return cfg


def _run_quiet(cfg: BacktestConfig, data: Dict, verbose: bool) -> Dict:
    if verbose:
        return run_backtest_with_config(cfg, data)
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        return run_backtest_with_config(cfg, data)


# ---------------------------------------------------------------------------
# Parallel train-fold execution
# ---------------------------------------------------------------------------
# backtest_driver.run_parallel_backtests falls back to a SEQUENTIAL loop on
# win32 to dodge a BrokenPipeError under the spawn start method. The usual
# cause is pickling the multi-MB Polars frames once per task. Here each worker
# loads the dataset ONCE in its initializer and only tiny combo dicts cross
# the pipe, so spawn is safe and all cores are usable. Train runs return just
# a metrics summary (a few floats) -- trade lists never cross a process
# boundary. The winner's OOS run stays in the parent, which needs full trades.
_WORKER_DATA: Optional[Dict] = None


def _worker_init(spec: dict) -> None:
    global _WORKER_DATA
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        if spec["kind"] == "archive":
            from archive_loader import load_archive
            _WORKER_DATA = load_archive(verbose=False)
        elif spec["kind"] == "synthetic":
            _WORKER_DATA = generate_synthetic_data(spec["start"], spec["end"])
        else:
            _WORKER_DATA = asyncio.run(
                load_all_data(spec["start"], spec["end"], use_cache=True))


def _worker_train(task: tuple) -> dict:
    """(combo, train_start, train_end) -> metrics summary. Runs in a child."""
    combo, tr_s, tr_e = task
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        res = run_backtest_with_config(_config_for(combo, tr_s, tr_e), _WORKER_DATA)
    return summarize_trades(res.get("trades", []), COMMISSION, STARTING_CASH,
                            _d(tr_s), _d(tr_e))


def _d(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def build_folds(span_start: date, span_end: date, train_days: int,
                test_days: int, step_days: int, anchored: bool) -> List[dict]:
    """Rolling (default) or anchored folds. Anchored keeps the train start
    fixed and grows the window by step_days per fold; rolling slides both.
    The test window must fit fully inside the span; the last partial window
    is dropped, not shortened.

    BOUNDARIES ARE INCLUSIVE ON BOTH ENDS, because that is how the engine
    reads them: backtest_engine.py:357-359 sets trade_end = data_end_date +
    1 day and admits entries while ts < trade_end. So a train window ending
    2026-04-19 admits entries through 23:59 that day. The test window must
    therefore start on the NEXT day -- an earlier version started it on
    tr_e itself, which put one full trading day in BOTH the selection set
    and the out-of-sample set and quietly contaminated every fold."""
    folds = []
    k = 0
    while True:
        if anchored:
            tr_s = span_start
            tr_e = span_start + timedelta(days=train_days + step_days * k - 1)
        else:
            tr_s = span_start + timedelta(days=step_days * k)
            tr_e = tr_s + timedelta(days=train_days - 1)
        te_s = tr_e + timedelta(days=1)          # strictly after training
        te_e = te_s + timedelta(days=test_days - 1)
        if te_e > span_end:
            break
        folds.append({
            "train": {"start": tr_s.isoformat(), "end": tr_e.isoformat()},
            "test": {"start": te_s.isoformat(), "end": te_e.isoformat()},
        })
        k += 1
    return folds


def _entry_dates(trades: List[dict]) -> List[date]:
    out = []
    for t in trades:
        ts = t.get("entry_time")
        if isinstance(ts, datetime):
            out.append(ts.date())
        elif isinstance(ts, str):
            try:
                out.append(datetime.fromisoformat(ts.replace("Z", "+00:00")).date())
            except ValueError:
                pass
    return out


def run_walk_forward(data: Dict, combos: List[dict], folds: List[dict],
                     min_train_trades: int, verbose: bool,
                     pool=None) -> dict:
    fold_rows: List[dict] = []
    pooled_oos_trades: List[dict] = []
    all_train_srs: List[float] = []

    for idx, fold in enumerate(folds):
        tr, te = fold["train"], fold["test"]
        print(f"[WF] fold {idx + 1}/{len(folds)}  train {tr['start']}..{tr['end']}"
              f"  test {te['start']}..{te['end']}  ({len(combos)} configs)",
              flush=True)

        train_rows = []
        if pool is not None:
            tasks = [(c, tr["start"], tr["end"]) for c in combos]
            done = 0
            for combo, m in zip(combos, pool.map(_worker_train, tasks, chunksize=1)):
                train_rows.append({"combo": combo, "metrics": m})
                if m["trades"] >= min_train_trades:
                    all_train_srs.append(m["sharpe_per_trade"])
                done += 1
                if done % 25 == 0 or done == len(combos):
                    print(f"[WF]   ... {done}/{len(combos)} train runs", flush=True)
        else:
            for c_i, combo in enumerate(combos):
                res = _run_quiet(_config_for(combo, tr["start"], tr["end"]), data, verbose)
                m = summarize_trades(res.get("trades", []), COMMISSION, STARTING_CASH,
                                     _d(tr["start"]), _d(tr["end"]))
                train_rows.append({"combo": combo, "metrics": m})
                if m["trades"] >= min_train_trades:
                    all_train_srs.append(m["sharpe_per_trade"])
                if (c_i + 1) % 25 == 0:
                    print(f"[WF]   ... {c_i + 1}/{len(combos)} train runs", flush=True)

        eligible = [r for r in train_rows if r["metrics"]["trades"] >= min_train_trades]
        if not eligible:
            print(f"[WF]   no config reached {min_train_trades} train trades -- fold skipped")
            fold_rows.append({"fold": idx, "train": tr, "test": te,
                              "winner_params": None, "is_metrics": None,
                              "oos_metrics": None, "eligible_configs": 0})
            continue

        winner = max(eligible, key=lambda r: r["metrics"]["sharpe_daily"])
        oos_res = _run_quiet(_config_for(winner["combo"], te["start"], te["end"]),
                             data, verbose)
        oos_trades = oos_res.get("trades", [])
        oos_m = summarize_trades(oos_trades, COMMISSION, STARTING_CASH,
                                 _d(te["start"]), _d(te["end"]))

        # honesty assertion: OOS entries must be inside the test window
        for ed in _entry_dates(oos_trades):
            if not (_d(te["start"]) <= ed <= _d(te["end"])):
                raise AssertionError(
                    f"OOS trade entered {ed} outside test window {te} -- "
                    f"engine window gating failed, report would be dishonest")

        for t in oos_trades:
            t["_fold"] = idx
        # Overlapping test windows (step_days < test_days) would replay the
        # same market days through a deterministic engine and pool duplicate
        # trades, inflating net/count and double-weighting that period. Keep
        # only entries strictly after the previous fold's test window.
        if pooled_oos_trades:
            prior_end = max(_d(f["test"]["end"]) for f in fold_rows
                            if f.get("winner_params") and f["fold"] < idx)
            fresh, dropped = [], 0
            for t, ed in zip(oos_trades, _entry_dates(oos_trades)):
                if ed > prior_end:
                    fresh.append(t)
                else:
                    dropped += 1
            if dropped:
                print(f"[WF]   dropped {dropped} OOS trade(s) overlapping a "
                      f"prior test window (step_days < test_days)")
            oos_trades = fresh
        pooled_oos_trades.extend(oos_trades)
        fold_rows.append({"fold": idx, "train": tr, "test": te,
                          "winner_params": winner["combo"],
                          "is_metrics": winner["metrics"],
                          "oos_metrics": oos_m,
                          "eligible_configs": len(eligible)})
        print(f"[WF]   winner IS sharpe={winner['metrics']['sharpe_daily']} "
              f"-> OOS sharpe={oos_m['sharpe_daily']}  trades={oos_m['trades']}")

    # cross-config SR variance -- the DSR benchmark input
    n = len(all_train_srs)
    sr_var = 0.0
    if n >= 2:
        mu = sum(all_train_srs) / n
        sr_var = sum((s - mu) ** 2 for s in all_train_srs) / (n - 1)

    scored = [f for f in fold_rows if f["winner_params"] is not None]
    first_test = min((f["test"]["start"] for f in scored), default=None)
    last_test = max((f["test"]["end"] for f in scored), default=None)
    agg = summarize_trades(pooled_oos_trades, COMMISSION, STARTING_CASH,
                           _d(first_test) if first_test else None,
                           _d(last_test) if last_test else None)

    stability: Dict[str, list] = {}
    for f in scored:
        for k, v in f["winner_params"].items():
            stability.setdefault(k, []).append(v)

    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "settings": {
            "starting_cash": STARTING_CASH, "commission_per_contract": COMMISSION,
            "min_train_trades": min_train_trades,
        },
        "configs_per_fold": len(combos),
        "folds_count": len(folds),
        "folds_scored": len(scored),
        "configs_tried_total": len(combos) * len(folds),
        "train_sr_variance": round(sr_var, 6),
        "folds": fold_rows,
        "winner_stability": stability,
        "aggregate_oos": {"metrics": agg, "trades": pooled_oos_trades},
    }


def print_report(report: dict) -> None:
    print("\n[WF] ============ WALK-FORWARD REPORT (OOS-only headline) ============")
    a = report["aggregate_oos"]["metrics"]
    print(f"[WF] folds scored {report['folds_scored']}/{report['folds_count']}  "
          f"configs/fold {report['configs_per_fold']}  "
          f"total selections {report['configs_tried_total']}")
    print(f"[WF] pooled OOS: trades={a['trades']}  net=${a['net_pnl']}  "
          f"sharpe_daily={a['sharpe_daily']}  maxDD={a['max_drawdown_pct']}%  "
          f"win={a['win_rate_pct']}%  PF={a['profit_factor']}")
    for k, vals in report["winner_stability"].items():
        if len(set(map(str, vals))) > 1:
            print(f"[WF] UNSTABLE param across folds: {k} = {vals}")
    print("[WF] next: python validation_funnel.py --report "
          "backtest_results/walk_forward_report.json")


# ---------------------------------------------------------------------------
# Self-test (offline, synthetic data, no report writes)
# ---------------------------------------------------------------------------
def self_test() -> int:
    failures: List[str] = []
    span_s, span_e = date(2026, 5, 1), date(2026, 6, 26)
    folds = build_folds(span_s, span_e, 15, 10, 10, anchored=False)
    if len(folds) < 2:
        failures.append(f"expected >=2 folds, got {len(folds)}")
    for f in folds:
        # engine end-dates are INCLUSIVE, so test must begin the day AFTER
        # train ends -- equality here is the contamination bug, not contiguity
        if _d(f["test"]["start"]) != _d(f["train"]["end"]) + timedelta(days=1):
            failures.append(f"train/test boundary not disjoint: {f}")
        if _d(f["test"]["end"]) > span_e:
            failures.append(f"test window escapes span: {f}")
    # consecutive TEST windows must not overlap either (pooled OOS dedup)
    for a, b in zip(folds, folds[1:]):
        if _d(b["test"]["start"]) <= _d(a["test"]["end"]):
            failures.append(f"test windows overlap: {a['test']} vs {b['test']}")

    print("[WF-SELFTEST] generating synthetic data (offline)...")
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        data = generate_synthetic_data(span_s.isoformat(), span_e.isoformat())
    if not data or "vix_5min" not in data:
        print("[WF-SELFTEST] FAIL: synthetic data unavailable")
        return 1

    combos = generate_param_combinations({
        "bb_std_multiplier": [1.5, 2.5],
        "stop_loss_pct": [-0.40],
        "peak_give_back_frac": [0.55],
    })
    if len(combos) != 2:
        failures.append(f"micro-grid expansion wrong: {len(combos)}")

    report = run_walk_forward(data, combos, folds, min_train_trades=1, verbose=False)

    if report["configs_tried_total"] != len(combos) * len(folds):
        failures.append("configs_tried_total wrong")
    scored = [f for f in report["folds"] if f["winner_params"]]
    if not scored:
        failures.append("no fold produced a winner on synthetic data")
    for f in scored:
        te_s, te_e = _d(f["test"]["start"]), _d(f["test"]["end"])
        tr_s, tr_e = _d(f["train"]["start"]), _d(f["train"]["end"])
        # IS/OOS disjointness: no pooled OOS trade of this fold in train window
        fold_trades = [t for t in report["aggregate_oos"]["trades"]
                       if t.get("_fold") == f["fold"]]
        for ed in _entry_dates(fold_trades):
            if tr_s <= ed <= tr_e:      # inclusive: tr_e itself is a train day
                failures.append(f"fold {f['fold']}: OOS trade dated {ed} inside TRAIN window")
            if not (te_s <= ed <= te_e):
                failures.append(f"fold {f['fold']}: OOS trade dated {ed} outside TEST window")
        if f["is_metrics"] is None or f["oos_metrics"] is None:
            failures.append(f"fold {f['fold']}: missing IS or OOS metrics")
    if "train_sr_variance" not in report or report["train_sr_variance"] < 0:
        failures.append("train_sr_variance missing/negative")

    if failures:
        for f in failures:
            print(f"[WF-SELFTEST] FAIL: {f}")
        return 1
    a = report["aggregate_oos"]["metrics"]
    print(f"[WF-SELFTEST] PASS: {len(folds)} folds, {len(scored)} scored, "
          f"IS/OOS disjoint, pooled OOS trades={a['trades']} "
          f"sharpe_daily={a['sharpe_daily']} maxDD={a['max_drawdown_pct']}% "
          f"(synthetic -- numbers are meaningless, structure is what's tested)")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args():
    p = argparse.ArgumentParser(
        description="Walk-forward harness for the VIX backtest engine "
                    "(tune on old, judge on unseen new; OOS-only headline).")
    p.add_argument("--start", default=None, help="span start YYYY-MM-DD (default: today-55d)")
    p.add_argument("--end", default=None, help="span end YYYY-MM-DD (default: today)")
    p.add_argument("--train-days", type=int, default=30)
    p.add_argument("--test-days", type=int, default=10)
    p.add_argument("--step-days", type=int, default=10)
    p.add_argument("--anchored", action="store_true",
                   help="anchored folds (train start fixed, window grows)")
    p.add_argument("--full-grid", action="store_true",
                   help="use the full config grid instead of the trimmed 216")
    p.add_argument("--num-combos", type=int, default=None,
                   help="cap the grid at N combos (testing)")
    p.add_argument("--min-train-trades", type=int, default=5)
    p.add_argument("--synthetic", action="store_true",
                   help="procedural data, no IB Gateway")
    p.add_argument("--archive", action="store_true",
                   help="stitch ALL cached parquets (archive_loader) instead of "
                        "the single newest-mtime file; folds are built per "
                        "contiguous data segment so none straddles a gap")
    p.add_argument("--out", default=str(REPORT_FILE))
    p.add_argument("--jobs", type=int, default=1,
                   help="parallel worker processes for train-fold runs "
                        "(0 = cpu_count-2). Each worker loads the dataset once; "
                        "only config dicts cross the pipe.")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--self-test", action="store_true")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    if args.self_test:
        return self_test()

    end = args.end or datetime.now().strftime("%Y-%m-%d")
    start = args.start or (datetime.now() - timedelta(days=55)).strftime("%Y-%m-%d")

    if args.synthetic:
        data = generate_synthetic_data(start, end)
    elif args.archive:
        from archive_loader import load_archive
        data = load_archive(verbose=True)
    else:
        data = asyncio.run(load_all_data(start, end, use_cache=True))
    if not data:
        print("[WF] no data -- is IB Gateway running? (--synthetic for offline, "
              "--archive for the cached parquet history)", file=sys.stderr)
        return 1

    # Build folds INSIDE contiguous data segments. The cached archive has real
    # holes in it (e.g. 2026-05-29 -> 2026-06-04); a fold spanning a hole would
    # train and test on periods separated by weeks of missing bars while the
    # equity path pretends the gap never happened.
    from archive_loader import find_segments
    onemin = data["vix_1min"]["timestamp"]
    req_s, req_e = _d(start), _d(end)
    if args.archive:
        segments = [s for s in find_segments(data["vix_1min"]) if s["usable"]]
    else:
        segments = [{"start": max(req_s, onemin.min().date()).isoformat(),
                     "end": min(req_e, onemin.max().date()).isoformat()}]

    folds: List[dict] = []
    for seg in segments:
        seg_s, seg_e = _d(seg["start"]), _d(seg["end"])
        if not args.archive:
            seg_s, seg_e = max(seg_s, req_s), min(seg_e, req_e)
        seg_folds = build_folds(seg_s, seg_e, args.train_days, args.test_days,
                                args.step_days, args.anchored)
        if seg_folds:
            print(f"[WF] segment {seg_s}..{seg_e}: {len(seg_folds)} fold(s)")
        else:
            print(f"[WF] segment {seg_s}..{seg_e}: too short for "
                  f"train={args.train_days}+test={args.test_days} -- SKIPPED")
        folds.extend(seg_folds)

    span_s = min((_d(f["train"]["start"]) for f in folds), default=req_s)
    span_e = max((_d(f["test"]["end"]) for f in folds), default=req_e)
    if not folds:
        print(f"[WF] no segment is long enough for "
              f"train={args.train_days}+test={args.test_days}", file=sys.stderr)
        return 1

    if args.full_grid:
        combos = generate_param_combinations(BacktestConfig().grid_search_ranges)
    else:
        combos = generate_param_combinations(TRIMMED_GRID)
    if args.num_combos:
        combos = combos[: args.num_combos]

    jobs = args.jobs if args.jobs > 0 else max(1, (os.cpu_count() or 2) - 2)
    pool = None
    if jobs > 1:
        spec = ({"kind": "synthetic", "start": start, "end": end} if args.synthetic
                else {"kind": "archive"} if args.archive
                else {"kind": "ib", "start": start, "end": end})
        print(f"[WF] spawning {jobs} workers ({len(combos)} configs x "
              f"{len(folds)} folds = {len(combos) * len(folds)} train runs)")
        pool = ProcessPoolExecutor(max_workers=jobs, initializer=_worker_init,
                                   initargs=(spec,))
    try:
        report = run_walk_forward(data, combos, folds, args.min_train_trades,
                                  args.verbose, pool)
    finally:
        if pool is not None:
            pool.shutdown(wait=True)
    report["jobs"] = jobs
    report["span"] = {"start": span_s.isoformat(), "end": span_e.isoformat()}
    report["data_source"] = ("synthetic" if args.synthetic
                             else "stitched_archive" if args.archive else "ib/cache")
    report["segments"] = segments

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    dated = out.parent / f"walk_forward_{datetime.now().strftime('%Y%m%d_%H%M')}.json"
    dated.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(f"[WF] report -> {out} (+ {dated.name})")
    print_report(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
