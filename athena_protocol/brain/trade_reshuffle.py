"""
Trade-Reshuffle Robustness -- was the equity curve skill, or path luck?
=======================================================================
The gauntlet's bootstrap stage (video stage 3): take a strategy's trades,
reshuffle their ORDER many times (default 500), and look at the worst-case
drawdown distribution. Total P&L is order-invariant; drawdown is not. A
strategy whose realized path only looks clean because losses happened to
arrive spread out will show a P95 reshuffled drawdown far deeper than the
observed one -- the video's dual-momentum-on-NVDA case (-61% P5 path) vs
RSI-reversion (-4%, SOLID either way).

Two verdicts come out:
  - ROBUST / FRAGILE:  P95 reshuffled max-drawdown vs the cap (default 35%)
  - luck percentile:   where the OBSERVED drawdown sits in the reshuffled
    distribution. Low percentile = the realized path was lucky; do not
    expect it to repeat.

NOTE: this module exists because Athena's `historical_bootstrap.py` is
"bootstrap" in the cold-start sense (parameter seeding), NOT resampling.
This is the statistics kind.

Inputs (auto-detected record shape):
  --report   walk_forward_report.json  -> pooled OOS trades (default)
  --backtest backtest_results/xxx.json -> results["trades"]
  --trades   any JSON list/JSONL with engine-shaped premium fields or an
             explicit net_pnl/pnl field per record (e.g. vix_trades.json)

Usage:
    python trade_reshuffle.py --report backtest_results/walk_forward_report.json
    python trade_reshuffle.py --trades ../RUSTv2/vix_trades.json --dd-cap 35
    python trade_reshuffle.py --self-test
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence

from backtest_metrics import net_trade_pnls, equity_path, max_drawdown_pct

SCHEMA = "athena_trade_reshuffle_v1"
REPORT_DIR = Path(__file__).resolve().parent / "backtest_results"
OUT_FILE = REPORT_DIR / "trade_reshuffle_report.json"

DEFAULT_RESHUFFLES = 500
DEFAULT_DD_CAP = 35.0
DEFAULT_CASH = 10_000.0


def extract_pnls(records: Sequence[dict], commission: float = 1.0) -> List[float]:
    """Net P&L per record. Prefers an explicit net/pnl field; falls back to
    engine premium fields. Records with neither (or open trades) are skipped."""
    pnls: List[float] = []
    premium_shaped = []
    for r in records:
        if not isinstance(r, dict):
            continue
        explicit = None
        for k in ("net_pnl", "pnl", "realized_pnl", "net"):
            if isinstance(r.get(k), (int, float)):
                explicit = float(r[k])
                break
        if explicit is not None:
            pnls.append(explicit)
        elif r.get("exit_premium") is not None and r.get("entry_premium") is not None:
            premium_shaped.append(r)
    if premium_shaped:
        pnls.extend(net_trade_pnls(premium_shaped, commission))
    return pnls


def reshuffle_stats(pnls: Sequence[float], n_reshuffles: int, starting_cash: float,
                    seed: int = 7, with_replacement: bool = False) -> dict:
    """Max-drawdown distribution across reshuffled trade orders."""
    rng = random.Random(seed)
    observed_dd = max_drawdown_pct(equity_path(pnls, starting_cash), starting_cash)
    dds: List[float] = []
    terminals: List[float] = []
    # canonical (sorted) base: the resample distribution is a function of the
    # trade MULTISET, so identical trade sets give identical stats regardless
    # of the order they arrived in. Observed DD keeps the real order above.
    base = sorted(pnls)
    for _ in range(n_reshuffles):
        if with_replacement:
            sample = [rng.choice(base) for _ in base]
        else:
            sample = base[:]
            rng.shuffle(sample)
        dds.append(max_drawdown_pct(equity_path(sample, starting_cash), starting_cash))
        terminals.append(sum(sample))
    dds_sorted = sorted(dds)

    def pct(p: float) -> float:
        if not dds_sorted:
            return 0.0
        i = min(len(dds_sorted) - 1, max(0, int(round(p * (len(dds_sorted) - 1)))))
        return dds_sorted[i]

    luck_pct = (sum(1 for d in dds if d <= observed_dd) / len(dds)) if dds else 0.0
    out = {
        "trades": len(base),
        "total_pnl": round(sum(base), 2),
        "observed_max_dd_pct": round(observed_dd, 2),
        "reshuffles": n_reshuffles,
        "with_replacement": with_replacement,
        "dd_p50_pct": round(pct(0.50), 2),
        "dd_p95_pct": round(pct(0.95), 2),
        "dd_worst_pct": round(dds_sorted[-1], 2) if dds_sorted else 0.0,
        "observed_dd_luck_percentile": round(luck_pct, 3),
    }
    if with_replacement:
        t_sorted = sorted(terminals)
        i5 = max(0, int(round(0.05 * (len(t_sorted) - 1))))
        out["terminal_p5"] = round(t_sorted[i5], 2)
        out["prob_negative_terminal"] = round(
            sum(1 for t in terminals if t < 0) / len(terminals), 3)
    return out


def run(records: Sequence[dict], n_reshuffles: int, dd_cap: float,
        starting_cash: float, commission: float, seed: int,
        with_replacement: bool) -> dict:
    pnls = extract_pnls(records, commission)
    if len(pnls) < 5:
        return {"schema": SCHEMA, "error": f"only {len(pnls)} usable trades (<5)",
                "verdict": "INSUFFICIENT_DATA"}
    stats = reshuffle_stats(pnls, n_reshuffles, starting_cash, seed, with_replacement)
    fragile = stats["dd_p95_pct"] > dd_cap
    lucky = stats["observed_dd_luck_percentile"] < 0.25 and \
        stats["dd_p95_pct"] > stats["observed_max_dd_pct"] * 2
    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dd_cap_pct": dd_cap,
        **stats,
        "verdict": "FRAGILE" if fragile else "ROBUST",
        "path_luck_warning": bool(lucky),
    }


def print_report(rep: dict) -> None:
    if rep.get("error"):
        print(f"[RESHUFFLE] {rep['error']} -> {rep['verdict']}")
        return
    print("\n[RESHUFFLE] ===== BOOTSTRAP TRADE-RESHUFFLE =====")
    print(f"[RESHUFFLE] trades={rep['trades']}  total=${rep['total_pnl']}  "
          f"reshuffles={rep['reshuffles']}")
    print(f"[RESHUFFLE] max drawdown: observed {rep['observed_max_dd_pct']}%  "
          f"| reshuffled P50 {rep['dd_p50_pct']}%  P95 {rep['dd_p95_pct']}%  "
          f"worst {rep['dd_worst_pct']}%")
    print(f"[RESHUFFLE] VERDICT: {rep['verdict']}  (cap {rep['dd_cap_pct']}%)")
    if rep.get("path_luck_warning"):
        print(f"[RESHUFFLE] WARNING: observed DD sits at the "
              f"{rep['observed_dd_luck_percentile']:.0%} percentile of the "
              f"reshuffled distribution -- the realized path was LUCKY; "
              f"judge the strategy by P95, not by what happened.")
    if "prob_negative_terminal" in rep:
        print(f"[RESHUFFLE] bootstrap terminal: P5 ${rep['terminal_p5']}  "
              f"P(loss) {rep['prob_negative_terminal']:.1%}")


# ---------------------------------------------------------------------------
# Self-test (offline, no files)
# ---------------------------------------------------------------------------
def self_test() -> int:
    failures: List[str] = []

    wins = [40.0] * 30
    losses = [-45.0] * 12
    interleaved: List[float] = []
    li = iter(losses)
    for i, w in enumerate(wins):
        interleaved.append(w)
        if i % 3 == 2:
            nxt = next(li, None)
            if nxt is not None:
                interleaved.append(nxt)
    clustered = sorted(interleaved)          # all losses first

    s_int = reshuffle_stats(interleaved, 400, 10_000.0, seed=11)
    s_clu = reshuffle_stats(clustered, 400, 10_000.0, seed=11)

    # permutation distribution is order-invariant: same multiset -> same P95
    if abs(s_int["dd_p95_pct"] - s_clu["dd_p95_pct"]) > 1e-9:
        failures.append("reshuffled P95 differs for same multiset")
    # observed DD differs wildly: clustered start ~5.4% vs interleaved small
    if not (s_clu["observed_max_dd_pct"] > s_int["observed_max_dd_pct"] * 2):
        failures.append(f"clustered observed DD not worse: "
                        f"{s_clu['observed_max_dd_pct']} vs {s_int['observed_max_dd_pct']}")
    # luck detection: interleaved path should sit low in the distribution
    if not (s_int["observed_dd_luck_percentile"] < s_clu["observed_dd_luck_percentile"]):
        failures.append("luck percentile ordering wrong")

    # fragile detection: big win once, then many deep losses (relative to cash)
    fragile_pnls = [3000.0] + [-900.0] * 6 + [4500.0]
    records = [{"net_pnl": p} for p in fragile_pnls]
    rep = run(records, 400, DEFAULT_DD_CAP, 10_000.0, 1.0, 7, False)
    if rep["verdict"] != "FRAGILE":
        failures.append(f"fragile sequence judged {rep['verdict']} "
                        f"(P95 {rep.get('dd_p95_pct')}%)")

    # robust detection: steady small edge
    steady = [{"net_pnl": p} for p in ([12.0, -8.0, 15.0, -6.0, 10.0] * 12)]
    rep2 = run(steady, 400, DEFAULT_DD_CAP, 10_000.0, 1.0, 7, False)
    if rep2["verdict"] != "ROBUST":
        failures.append(f"steady sequence judged {rep2['verdict']}")

    # determinism under a fixed seed
    a = reshuffle_stats(interleaved, 100, 10_000.0, seed=42)
    b = reshuffle_stats(interleaved, 100, 10_000.0, seed=42)
    if a != b:
        failures.append("same seed produced different stats")

    # engine-shaped records path
    eng = [{"entry_premium": 0.5, "exit_premium": 0.6, "quantity": 1,
            "entry_time": "2026-06-01T14:00:00+00:00",
            "exit_time": "2026-06-01T15:00:00+00:00"}] * 10
    if len(extract_pnls(eng, 1.0)) != 10:
        failures.append("engine-shaped extraction failed")

    if failures:
        for f in failures:
            print(f"[RESHUFFLE-SELFTEST] FAIL: {f}")
        return 1
    print("[RESHUFFLE-SELFTEST] PASS: order-invariant P95, observed-DD "
          "contrast, luck percentile, FRAGILE + ROBUST verdicts, seeded "
          "determinism, both record shapes")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Bootstrap trade-reshuffle: is the "
                                            "equity path skill or luck?")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--report", help="walk_forward_report.json (pooled OOS trades)")
    src.add_argument("--backtest", help="a backtest_results/*.json file")
    src.add_argument("--trades", help="JSON list / JSONL of trade records")
    p.add_argument("--reshuffles", type=int, default=DEFAULT_RESHUFFLES)
    p.add_argument("--dd-cap", type=float, default=DEFAULT_DD_CAP)
    p.add_argument("--starting-cash", type=float, default=DEFAULT_CASH)
    p.add_argument("--commission", type=float, default=1.0)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--with-replacement", action="store_true",
                   help="n-of-n bootstrap (adds terminal-P&L distribution)")
    p.add_argument("--out", default=str(OUT_FILE))
    p.add_argument("--self-test", action="store_true")
    args = p.parse_args()
    if args.self_test:
        return self_test()

    path = args.report or args.backtest or args.trades or \
        str(REPORT_DIR / "walk_forward_report.json")
    try:
        raw = Path(path).read_text(encoding="utf-8")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = [json.loads(l) for l in raw.splitlines() if l.strip()]
    except OSError as e:
        print(f"[RESHUFFLE] cannot read {path}: {e}", file=sys.stderr)
        return 2

    if isinstance(data, dict) and data.get("schema") == "athena_walk_forward_v1":
        records = data["aggregate_oos"]["trades"]
    elif isinstance(data, dict) and "trades" in data:
        records = data["trades"]
    elif isinstance(data, list):
        records = data
    else:
        print(f"[RESHUFFLE] unrecognized input shape in {path}", file=sys.stderr)
        return 2

    rep = run(records, args.reshuffles, args.dd_cap, args.starting_cash,
              args.commission, args.seed, args.with_replacement)
    rep["source"] = str(path)
    print_report(rep)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
    print(f"[RESHUFFLE] report -> {out}")
    return 0 if rep.get("verdict") in ("ROBUST",) else 1


if __name__ == "__main__":
    sys.exit(main())
