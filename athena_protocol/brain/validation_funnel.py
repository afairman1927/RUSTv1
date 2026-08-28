"""
Validation Funnel -- the six accept/reject filters, in the right ORDER.
=======================================================================
Consumes walk_forward_report.json (walk_forward.py) and applies the
gauntlet the AI-Pathways methodology runs 9,120 backtests through, on the
POOLED OUT-OF-SAMPLE record only:

    (a) OOS Sharpe floor            (daily, annualized; default >= 0.5)
    (b) OOS max-drawdown cap        (default <= 35%)
    (c) IS-vs-OOS degradation cut   (mean IS Sharpe / pooled OOS Sharpe
                                     <= 3x; OOS <= 0 while IS > 0 = fail)
    (d) minimum OOS trade count     (default >= 20)
    (e) multiple-testing correction (Bailey/LdP deflated Sharpe vs the
                                     expected max SR of configs_tried_total
                                     noise strategies; default prob >= 0.95)
    (f) realistic transaction costs (slippage overlay per contract-side on
                                     top of commissions; expectancy must
                                     stay positive)

then the separate DOUBLE-COST STRESS (the video's stage 4): same overlay
at 2x -- reported as SURVIVES_2X / FAILS_2X alongside the funnel verdict.

Cost overlay note: slippage is applied post-hoc to trade premiums
(entry pays +slip, exit receives -slip; every engine trade is long-to-open)
rather than inside the engine, so exits are NOT re-simulated under costs.
That is conservative for gate-style exits and keeps the engine untouched;
wire slippage into the engine before trusting cost-sensitive parameter
choices near the pass/fail line.

Nothing live reads this yet -- it is a journal/report stage. The intended
end state (design doc step 10) is the watchdog refusing live enablement
without a fresh PASS here.

Usage:
    python validation_funnel.py --report backtest_results/walk_forward_report.json
    python validation_funnel.py --self-test
Env overrides: ATHENA_FUNNEL_SHARPE_FLOOR, ATHENA_FUNNEL_MAX_DD,
    ATHENA_FUNNEL_DEGRADE_RATIO, ATHENA_FUNNEL_MIN_TRADES,
    ATHENA_FUNNEL_DSR_PROB, ATHENA_FUNNEL_SLIP_PER_SIDE
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from backtest_metrics import (
    summarize_trades, expected_max_sharpe, deflated_sharpe_prob,
)

SCHEMA = "athena_validation_funnel_v1"
REPORT_DIR = Path(__file__).resolve().parent / "backtest_results"
OUT_FILE = REPORT_DIR / "validation_funnel_report.json"

SHARPE_FLOOR = float(os.getenv("ATHENA_FUNNEL_SHARPE_FLOOR", "0.5"))
MAX_DD_PCT = float(os.getenv("ATHENA_FUNNEL_MAX_DD", "35.0"))
DEGRADE_RATIO = float(os.getenv("ATHENA_FUNNEL_DEGRADE_RATIO", "3.0"))
MIN_TRADES = int(os.getenv("ATHENA_FUNNEL_MIN_TRADES", "20"))
DSR_PROB = float(os.getenv("ATHENA_FUNNEL_DSR_PROB", "0.95"))
# Slippage per contract per SIDE, in premium points (0.05 = one VIX tick = $5)
SLIP_PER_SIDE = float(os.getenv("ATHENA_FUNNEL_SLIP_PER_SIDE", "0.05"))


def _overlay_slippage(trades: List[dict], slip_per_side: float) -> List[dict]:
    """Every engine trade is long-to-open: entry pays the offer (+slip),
    exit hits the bid (-slip). Returns adjusted copies; open trades pass
    through untouched (they are skipped by the metrics anyway)."""
    out = []
    for t in trades:
        c = dict(t)
        if c.get("exit_premium") is not None:
            c["entry_premium"] = float(c["entry_premium"]) + slip_per_side
            c["exit_premium"] = max(0.0, float(c["exit_premium"]) - slip_per_side)
        out.append(c)
    return out


def run_funnel(wf_report: dict) -> dict:
    agg = wf_report["aggregate_oos"]["metrics"]
    trades = wf_report["aggregate_oos"]["trades"]
    commission = wf_report["settings"]["commission_per_contract"]
    cash = wf_report["settings"]["starting_cash"]
    scored = [f for f in wf_report["folds"] if f.get("winner_params")]

    stages = []

    def stage(key, name, value, threshold, ok, note=""):
        stages.append({"stage": key, "name": name, "value": value,
                       "threshold": threshold, "pass": bool(ok), "note": note})
        return ok

    # (a) OOS Sharpe floor
    stage("a", "OOS Sharpe (daily, annualized)", agg["sharpe_daily"],
          f">= {SHARPE_FLOOR}", agg["sharpe_daily"] >= SHARPE_FLOOR)

    # (b) OOS max drawdown cap
    stage("b", "OOS max drawdown %", agg["max_drawdown_pct"],
          f"<= {MAX_DD_PCT}", agg["max_drawdown_pct"] <= MAX_DD_PCT)

    # (c) IS-vs-OOS degradation
    is_sharpes = [f["is_metrics"]["sharpe_daily"] for f in scored
                  if f.get("is_metrics")]
    mean_is = sum(is_sharpes) / len(is_sharpes) if is_sharpes else 0.0
    oos = agg["sharpe_daily"]
    if oos > 0:
        ratio = mean_is / oos
        stage("c", "IS/OOS Sharpe degradation ratio", round(ratio, 2),
              f"<= {DEGRADE_RATIO}", ratio <= DEGRADE_RATIO,
              f"mean IS sharpe {round(mean_is, 3)}")
    else:
        stage("c", "IS/OOS Sharpe degradation ratio", None,
              f"<= {DEGRADE_RATIO}", not (mean_is > 0),
              f"OOS sharpe {oos} <= 0 while mean IS {round(mean_is, 3)}"
              " -- classic overfit signature" if mean_is > 0 else "both <= 0")

    # (d) minimum OOS trades
    stage("d", "OOS trade count", agg["trades"], f">= {MIN_TRADES}",
          agg["trades"] >= MIN_TRADES)

    # (e) multiple-testing correction (deflated Sharpe)
    n_trials = max(1, int(wf_report.get("configs_tried_total", 1)))
    sr_var = float(wf_report.get("train_sr_variance", 0.0))
    benchmark = expected_max_sharpe(n_trials, sr_var)
    prob = deflated_sharpe_prob(agg["sharpe_per_trade"], benchmark,
                                agg["trades"], agg["skew"], agg["kurtosis"])
    stage("e", "Deflated Sharpe probability", round(prob, 4),
          f">= {DSR_PROB}", prob >= DSR_PROB,
          f"benchmark E[maxSR] = {round(benchmark, 4)} over {n_trials} trials")

    # (f) realistic costs: slippage overlay at 1x, expectancy must survive
    t1 = summarize_trades(_overlay_slippage(trades, SLIP_PER_SIDE),
                          commission, cash)
    stage("f", f"Expectancy with slippage {SLIP_PER_SIDE}/side",
          t1["avg_trade_pnl"], "> 0", t1["avg_trade_pnl"] > 0,
          f"net ${t1['net_pnl']}, sharpe {t1['sharpe_per_trade']}/trade")

    passed_all = all(s["pass"] for s in stages)

    # stage 4 of the gauntlet: DOUBLE costs
    t2 = summarize_trades(_overlay_slippage(trades, SLIP_PER_SIDE * 2),
                          commission * 2, cash)
    survives_2x = t2["avg_trade_pnl"] > 0
    stress = {"slip_per_side": SLIP_PER_SIDE * 2,
              "commission_x2": commission * 2,
              "avg_trade_pnl": t2["avg_trade_pnl"], "net_pnl": t2["net_pnl"],
              "verdict": "SURVIVES_2X" if survives_2x else "FAILS_2X"}

    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_schema": wf_report.get("schema"),
        "source_generated_at": wf_report.get("generated_at"),
        "data_source": wf_report.get("data_source"),
        "stages": stages,
        "passed_all": passed_all,
        "double_cost_stress": stress,
        "verdict": ("PASS+" + stress["verdict"]) if passed_all else "FAIL",
    }


def print_funnel(rep: dict) -> None:
    print("\n[FUNNEL] ========== VALIDATION FUNNEL (OOS record only) ==========")
    for s in rep["stages"]:
        mark = "PASS" if s["pass"] else "FAIL"
        note = f"   ({s['note']})" if s["note"] else ""
        print(f"[FUNNEL] ({s['stage']}) {s['name']:<40} {str(s['value']):>10} "
              f" {s['threshold']:<10} {mark}{note}")
    st = rep["double_cost_stress"]
    print(f"[FUNNEL] 2x-cost stress: avg trade ${st['avg_trade_pnl']} -> {st['verdict']}")
    print(f"[FUNNEL] VERDICT: {rep['verdict']}")
    if rep.get("data_source") == "synthetic":
        print("[FUNNEL] NOTE: source report is SYNTHETIC data -- verdict is plumbing-only.")


# ---------------------------------------------------------------------------
# Self-test (offline, no files)
# ---------------------------------------------------------------------------
def _mk_trades(n: int, prem_in: float, prem_out: float, start_day: int = 1) -> List[dict]:
    out = []
    day, month = start_day, 6
    for i in range(n):
        out.append({"entry_premium": prem_in, "exit_premium": prem_out, "quantity": 1,
                    "entry_time": f"2026-{month:02d}-{day:02d}T14:00:00+00:00",
                    "exit_time": f"2026-{month:02d}-{day:02d}T15:00:00+00:00"})
        day += 1
        if day > 28:
            day, month = 1, month + 1
    return out


def _mk_report(trades, is_sharpe=1.0, oos_override=None, n_trials=8,
               sr_var=0.0004) -> dict:
    m = summarize_trades(trades, 1.0, 10_000.0)
    if oos_override:
        m.update(oos_override)
    return {
        "schema": "athena_walk_forward_v1", "generated_at": "t",
        "settings": {"commission_per_contract": 1.0, "starting_cash": 10_000.0},
        "configs_tried_total": n_trials, "train_sr_variance": sr_var,
        "folds": [{"winner_params": {"x": 1},
                   "is_metrics": {"sharpe_daily": is_sharpe},
                   "oos_metrics": m}],
        "aggregate_oos": {"metrics": m, "trades": trades},
    }


def self_test() -> int:
    failures = []

    # good case: 30 winners, exits varied so per-trade SR is finite -> passes all
    good = []
    for i, t in enumerate(_mk_trades(30, 0.50, 0.80)):
        t2 = dict(t)
        t2["exit_premium"] = [0.78, 0.80, 0.82][i % 3]
        good.append(t2)
    rep = run_funnel(_mk_report(good, is_sharpe=2.0))
    if not rep["passed_all"]:
        failing = [s["stage"] for s in rep["stages"] if not s["pass"]]
        failures.append(f"good case failed stages {failing}")
    if rep["double_cost_stress"]["verdict"] != "SURVIVES_2X":
        failures.append("good case should survive 2x costs")

    # (a) sharpe fail: alternating win/loss, negative drift
    bad_sharpe = []
    for i, t in enumerate(_mk_trades(30, 0.50, 0.80)):
        t2 = dict(t)
        t2["exit_premium"] = 0.80 if i % 2 == 0 else 0.18
        bad_sharpe.append(t2)
    rep = run_funnel(_mk_report(bad_sharpe))
    if [s for s in rep["stages"] if s["stage"] == "a"][0]["pass"]:
        failures.append("(a) sharpe floor did not trip")

    # (b) drawdown fail: 6 big wins then 12 deep losses -> ~38% peak-to-trough
    dd_trades = _mk_trades(6, 0.50, 5.00) + _mk_trades(12, 6.00, 2.00, start_day=10)
    rep = run_funnel(_mk_report(dd_trades))
    if [s for s in rep["stages"] if s["stage"] == "b"][0]["pass"]:
        failures.append("(b) drawdown cap did not trip")

    # (c) degradation fail: strong IS, weak-positive OOS
    weak = _mk_trades(25, 0.50, 0.523)   # tiny edge, positive
    rep = run_funnel(_mk_report(weak, is_sharpe=50.0))
    if [s for s in rep["stages"] if s["stage"] == "c"][0]["pass"]:
        failures.append("(c) degradation ratio did not trip")

    # (d) min trades fail
    rep = run_funnel(_mk_report(_mk_trades(5, 0.50, 0.80)))
    if [s for s in rep["stages"] if s["stage"] == "d"][0]["pass"]:
        failures.append("(d) min trades did not trip")

    # (e) multiple-testing fail: huge trial count + variance vs modest edge
    modest = _mk_trades(25, 0.50, 0.56)
    rep = run_funnel(_mk_report(modest, n_trials=100_000, sr_var=0.25))
    if [s for s in rep["stages"] if s["stage"] == "e"][0]["pass"]:
        failures.append("(e) DSR correction did not trip")

    # (f) cost fail: +$4 gross/trade dies under $10 round-trip slippage
    thin = _mk_trades(30, 0.50, 0.56)
    rep = run_funnel(_mk_report(thin))
    f_stage = [s for s in rep["stages"] if s["stage"] == "f"][0]
    if f_stage["pass"]:
        failures.append("(f) cost overlay did not trip")

    # 2x stress boundary: survives 1x but not 2x
    edge = _mk_trades(30, 0.50, 0.665)   # +$14.5 net at 1x slip, negative at 2x
    rep = run_funnel(_mk_report(edge, is_sharpe=0.4))
    f_ok = [s for s in rep["stages"] if s["stage"] == "f"][0]["pass"]
    if not f_ok or rep["double_cost_stress"]["verdict"] != "FAILS_2X":
        failures.append(f"2x boundary case wrong: f={f_ok} "
                        f"stress={rep['double_cost_stress']['verdict']}")

    if failures:
        for f in failures:
            print(f"[FUNNEL-SELFTEST] FAIL: {f}")
        return 1
    print("[FUNNEL-SELFTEST] PASS: good case clears all 6, each stage trips "
          "on its crafted failure, 2x-cost boundary detected")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Six-filter validation funnel over "
                                            "a walk-forward report (OOS only).")
    p.add_argument("--report", default=str(REPORT_DIR / "walk_forward_report.json"))
    p.add_argument("--out", default=str(OUT_FILE))
    p.add_argument("--self-test", action="store_true")
    args = p.parse_args()
    if args.self_test:
        return self_test()

    try:
        wf = json.loads(Path(args.report).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"[FUNNEL] cannot read walk-forward report: {e}", file=sys.stderr)
        return 2
    if wf.get("schema") != "athena_walk_forward_v1":
        print(f"[FUNNEL] unexpected schema {wf.get('schema')!r}", file=sys.stderr)
        return 2

    rep = run_funnel(wf)
    print_funnel(rep)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
    print(f"[FUNNEL] report -> {out}")
    return 0 if rep["passed_all"] else 1


if __name__ == "__main__":
    sys.exit(main())
