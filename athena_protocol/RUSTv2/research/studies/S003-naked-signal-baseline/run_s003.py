#!/usr/bin/env python3
"""
S003 — naked VIX-MR signal baseline. Single configuration, no selection.

Written BEFORE any result was examined, per PREREG.md ("Confirm the
single-configuration path exists before running: if walk_forward.py requires a
grid and cannot accept one config, it needs a one-line change, and that change
must be made *before* results are seen").

This runner does NOT modify walk_forward.py. It imports run_walk_forward() and
hands it a combos list of length 1, which is the same code path the 216-combo
sweep took with 216 entries. The engine, fold builder, metrics and disjointness
semantics are therefore identical to 2026-08-03 by construction.

WHAT IS PINNED, and what turned out not to need pinning
-------------------------------------------------------
PREREG tabulates four entanglements, located in the LIVE brain
(vix_mean_revert_brain.py). Only one of them exists on the BACKTEST path:

  #1 regime classifier scales band width   -> LIVE in backtest_engine.py:419-425
                                              PINNED here (see _pin_regime)
  #2 intl profile scales band width again  -> absent from backtest_engine.py
  #3 bootstrap seeding at startup          -> live-brain startup only
  #4 learner override                      -> live-brain startup only

#2/#3/#4 are not reachable from run_backtest_with_config, so pinning them is a
no-op on this path. Recorded rather than silently skipped.

Pin mechanism: backtest_engine computes
    _regime_scale = dyn_multiplier / 2.0
    snapshot.bb_std_multiplier = config.bb_std_multiplier * _regime_scale
Forcing classify() to return (RISK_ON, 2.0) makes _regime_scale exactly 1.0, so
the band width is the declared constant for every bar of every fold. That is
the naked signal.

THE CONFIGURATION — one, fixed, declared here
---------------------------------------------
bb_std_multiplier 1.5 is the live brain's declared constant, named in PREREG
(:154). Every other parameter sits at its BacktestConfig default, which for the
two regime gates means OFF (max_vvix 999, min_term_structure_slope -999).
That is what "a fixed-width Bollinger fade on VIX, nothing else" means, and it
has a second virtue documented in the report: the archive's vvix and vix3m
series are ~50% engine-proxy values, so a run that left those gates armed would
be judging them against synthetic inputs.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

BRAIN = Path.home() / "mnt" / "athena_protocol" / "brain"
sys.path.insert(0, str(BRAIN))

OUT = Path(__file__).resolve().parent

# Fold geometry recovered from walk_forward_full216.json, not guessed:
#   fold0 train 2026-03-20..2026-04-18 (30d), test 2026-04-19..2026-04-30 (12d)
#   fold1 train starts 2026-04-01 -> step 12d
TRAIN_DAYS, TEST_DAYS, STEP_DAYS = 30, 12, 12
MIN_TRAIN_TRADES = 5

NAKED = {
    "bb_period": 20,
    "bb_std_multiplier": 1.5,
    "stop_loss_pct": -0.40,
    "peak_give_back_frac": 0.55,
    "min_entry_premium": 0.0,
    "max_vvix": 999.0,
    "min_term_structure_slope": -999.0,
}

# The 2026-08-03 archive, for the comparability check demanded by threat 5.
ARCHIVE_2026_08_03 = [
    {"start": "2026-03-20", "end": "2026-05-29", "trading_days": 49},
    {"start": "2026-06-04", "end": "2026-07-30", "trading_days": 39},
]


def _pin_regime() -> None:
    import regime_classifier as rc
    original = rc.RegimeClassifier.classify

    def pinned(self, snapshot):            # noqa: ANN001
        return rc.RegimeState.RISK_ON, 2.0   # -> _regime_scale == 1.0

    rc.RegimeClassifier.classify = pinned
    # backtest_engine imported the class object, so patching the method on the
    # class is visible there; assert it rather than trust it.
    import backtest_engine as be
    assert be.RegimeClassifier.classify is pinned, "regime pin did not take"
    return original


def _d(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def main() -> int:
    from archive_loader import load_archive, find_segments
    from walk_forward import build_folds, run_walk_forward

    print("=" * 70)
    print("S003 — NAKED VIX-MR BASELINE · 1 configuration · no selection")
    print("=" * 70)
    print(f"config: {json.dumps(NAKED)}")

    _pin_regime()
    print("regime pin: classify() -> (RISK_ON, 2.0)  =>  band scale 1.0\n")

    data = load_archive(verbose=True)
    segments = [s for s in find_segments(data["vix_1min"]) if s["usable"]]

    print("\n--- ARCHIVE COMPARABILITY (PREREG threat 5) ---")
    print("2026-08-03:", ARCHIVE_2026_08_03)
    print("today     :", [{k: s[k] for k in ("start", "end", "trading_days")}
                          for s in segments])
    comparable = ([(s["start"], s["end"]) for s in segments]
                  == [(s["start"], s["end"]) for s in ARCHIVE_2026_08_03])
    print(f"identical archive: {comparable}")
    if not comparable:
        print("!! Archive differs. The pre-registered naked-vs-dressed comparison")
        print("!! over 'the same 5 folds' CANNOT be satisfied. Continuing as a")
        print("!! labelled diagnostic; per-fold matching is done in the report.")

    folds = []
    for seg in segments:
        sf = build_folds(_d(seg["start"]), _d(seg["end"]),
                         TRAIN_DAYS, TEST_DAYS, STEP_DAYS, anchored=False)
        print(f"[S003] segment {seg['start']}..{seg['end']}: {len(sf)} fold(s)")
        folds.extend(sf)

    # PREREG: "The run must assert IS/OOS disjointness and fail loudly if
    # violated." build_folds sets te_s = tr_e + 1 day; verify, do not assume.
    for i, f in enumerate(folds):
        tr_e, te_s = _d(f["train"]["end"]), _d(f["test"]["start"])
        assert te_s > tr_e, f"fold {i}: IS/OOS overlap {tr_e} >= {te_s}"
        assert te_s == tr_e + timedelta(days=1), f"fold {i}: unexpected gap"
    print(f"[S003] {len(folds)} folds, IS/OOS disjointness asserted\n")

    report = run_walk_forward(data, [NAKED], folds, MIN_TRAIN_TRADES,
                              verbose=False, pool=None)
    report["span"] = {"start": segments[0]["start"], "end": segments[-1]["end"]}
    report["data_source"] = "stitched_archive"
    report["segments"] = segments
    report["jobs"] = 1
    report["s003"] = {
        "config": NAKED,
        "configs_evaluated": 1,
        "regime_pinned": True,
        "entanglements_not_on_backtest_path": [2, 3, 4],
        "archive_identical_to_2026_08_03": comparable,
        "archive_2026_08_03": ARCHIVE_2026_08_03,
        "fold_geometry": {"train_days": TRAIN_DAYS, "test_days": TEST_DAYS,
                          "step_days": STEP_DAYS, "anchored": False},
    }

    path = OUT / "s003_walk_forward.json"
    path.write_text(json.dumps(report, indent=2, default=str))

    agg = report["aggregate_oos"]["metrics"]
    print("\n" + "=" * 70)
    print("POOLED OOS — NAKED, 1 CONFIG")
    print("=" * 70)
    for k in ("trades", "net_pnl", "win_rate_pct", "profit_factor",
              "avg_trade_pnl", "sharpe_daily", "max_drawdown_pct", "daily_obs"):
        print(f"  {k:<20} {agg.get(k)}")
    print(f"\nfolds scored: {report['folds_scored']}/{report['folds_count']}")
    print(f"written: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
