"""
Discretionary Prediction Log + Scorer
=====================================
Answers one open question: **do Tony's discretionary reads have edge?**

Not a strategy. Not a brain. Places no orders, connects to no broker, reads no
market data, and is wired into nothing. It is an *instrument* — the forecasting
equivalent of the fill-measurement instrument S001 says the spread-capture book
needs before it can be judged.

Method is standard forecast verification: Brier score (Brier 1950) with the
Murphy (1973) decomposition into reliability, resolution and uncertainty. Same
machinery used to score weather forecasters and geopolitical forecasting
tournaments. It is the right tool because a discretionary call is a probability
statement, not a backtest.

Journal:  discretionary_journal.jsonl   (repo root, append-only, own schema)
Schema:   athena_discretionary_v1
Kinds:    "prediction" | "resolution"

Records are NEVER mutated. A correction is a new prediction record carrying
`supersedes`. A resolution is a separate record joined by `pred_id`.

Anti-self-deception rules, enforced in code because self-scoring is exactly
where people fool themselves:
  1. A prediction whose `resolves` date is already past is REFUSED at log time.
     You cannot log a forecast you already know the answer to.
  2. Predictions are immutable. No editing conviction after the fact.
  3. Overdue-and-unresolved predictions are counted and reported prominently.
     Quietly dropping the ones that went badly is the single most common way a
     discretionary track record lies.
  4. Resolutions entered more than RESOLVE_GRACE_DAYS after the deadline are
     flagged as LATE and reported separately.
  5. Below MIN_N_FOR_VERDICT resolved predictions the scorer refuses to issue a
     verdict and reports INCONCLUSIVE with the N that would suffice — the same
     discipline as PROTOCOL.md, applied here.

Usage:
  python discretionary_log.py --log '<json>'        # or a path to a .json file
  python discretionary_log.py --resolve <pred_id> --outcome true|false
  python discretionary_log.py --score               # read-only report
  python discretionary_log.py --list                # open + overdue predictions
  python discretionary_log.py --self-test           # offline, no journal touched

Exit codes: 0 ok · 1 bad input · 2 refused (a rule above tripped)
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections import defaultdict
from datetime import datetime, date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
ET = ZoneInfo("America/New_York")

JOURNAL = REPO / "discretionary_journal.jsonl"
SCHEMA = "athena_discretionary_v1"

# ---- Discipline thresholds ---------------------------------------------------
MIN_N_FOR_VERDICT = 50      # below this, calibration is noise; see _power_note()
RESOLVE_GRACE_DAYS = 3      # resolutions later than this past deadline = LATE
N_CALIBRATION_BINS = 5      # 0-20, 20-40, 40-60, 60-80, 80-100

REQUIRED_FIELDS = ("claim", "conviction", "resolves")


class Refusal(RuntimeError):
    """A discipline rule rejected this action. Distinct from bad input."""


# ---------------------------------------------------------------- journal I/O

def _append(rec: dict) -> None:
    with open(JOURNAL, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def _read_all(path: Path = None) -> list:
    p = path or JOURNAL
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def _today_et() -> date:
    return datetime.now(ET).date()


def _parse_date(s: str) -> date:
    return date.fromisoformat(str(s)[:10])


# ------------------------------------------------------------------- logging

def build_prediction(payload: dict, today: date = None) -> dict:
    """Validate and build a prediction record. Raises on bad input or refusal."""
    today = today or _today_et()

    for k in REQUIRED_FIELDS:
        if payload.get(k) in (None, ""):
            raise ValueError(f"missing required field {k!r}")

    try:
        conviction = float(payload["conviction"])
    except (TypeError, ValueError):
        raise ValueError("conviction must be a number in [0, 1]")
    if not 0.0 <= conviction <= 1.0:
        raise ValueError(f"conviction {conviction} outside [0, 1]")
    if conviction in (0.0, 1.0):
        raise ValueError("conviction of exactly 0 or 1 is not a forecast; "
                         "use 0.01/0.99 if you really mean near-certain")

    try:
        resolves = _parse_date(payload["resolves"])
    except Exception:
        raise ValueError("resolves must be an ISO date, e.g. 2026-09-30")

    # RULE 1 — no backdated forecasts.
    if resolves <= today:
        raise Refusal(
            f"resolves={resolves} is not in the future (today={today}). "
            "A forecast you can already check is not a forecast.")

    claim = str(payload["claim"]).strip()
    if len(claim) < 12:
        raise ValueError("claim too short to be unambiguously resolvable")

    return {
        "schema": SCHEMA,
        "kind": "prediction",
        "pred_id": payload.get("pred_id") or uuid.uuid4().hex[:12],
        "ts": datetime.now(ET).isoformat(),
        "claim": claim,
        "conviction": round(conviction, 4),
        "resolves": resolves.isoformat(),
        # Optional structure — encouraged, not required. Filling these in is
        # what makes a claim mechanically checkable instead of arguable.
        "instrument": payload.get("instrument"),
        "operator": payload.get("operator"),          # ">" | "<" | ">=" | "<="
        "threshold": payload.get("threshold"),
        "basis": payload.get("basis"),
        "supersedes": payload.get("supersedes"),
        "tags": payload.get("tags") or [],
    }


def build_resolution(pred_id: str, outcome: bool, records: list,
                     today: date = None, note: str = None) -> dict:
    """Validate and build a resolution record."""
    today = today or _today_et()

    preds = {r["pred_id"]: r for r in records if r.get("kind") == "prediction"}
    if pred_id not in preds:
        raise ValueError(f"no prediction with pred_id={pred_id!r}")

    already = [r for r in records
               if r.get("kind") == "resolution" and r.get("pred_id") == pred_id]
    if already:
        raise Refusal(f"{pred_id} already resolved at {already[0].get('ts')}. "
                      "Resolutions are immutable.")

    deadline = _parse_date(preds[pred_id]["resolves"])
    late_by = (today - deadline).days
    return {
        "schema": SCHEMA,
        "kind": "resolution",
        "pred_id": pred_id,
        "ts": datetime.now(ET).isoformat(),
        "outcome": bool(outcome),
        "resolved_on": today.isoformat(),
        "deadline": deadline.isoformat(),
        "late_by_days": max(0, late_by),
        "late": late_by > RESOLVE_GRACE_DAYS,
        "note": note,
    }


# ------------------------------------------------------------------- scoring

def _bin_index(p: float, nbins: int = N_CALIBRATION_BINS) -> int:
    return min(int(p * nbins), nbins - 1)


def score(records: list, today: date = None) -> dict:
    """Brier + Murphy decomposition over resolved predictions. Pure function."""
    today = today or _today_et()

    preds = {r["pred_id"]: r for r in records if r.get("kind") == "prediction"}
    res = {r["pred_id"]: r for r in records if r.get("kind") == "resolution"}

    superseded = {r["supersedes"] for r in preds.values() if r.get("supersedes")}
    live = {k: v for k, v in preds.items() if k not in superseded}

    pairs, open_preds, overdue = [], [], []
    for pid, p in live.items():
        if pid in res:
            pairs.append((float(p["conviction"]), bool(res[pid]["outcome"]), p, res[pid]))
        elif _parse_date(p["resolves"]) < today:
            overdue.append(p)
        else:
            open_preds.append(p)

    n = len(pairs)
    out = {
        "n_predictions_logged": len(live),
        "n_resolved": n,
        "n_open": len(open_preds),
        "n_overdue_unresolved": len(overdue),
        "n_superseded": len(superseded),
        "n_late_resolutions": sum(1 for _, _, _, r in pairs if r.get("late")),
        "overdue_ids": [p["pred_id"] for p in overdue],
        "min_n_for_verdict": MIN_N_FOR_VERDICT,
    }

    if n == 0:
        out["verdict"] = "INCONCLUSIVE"
        out["verdict_reason"] = "no resolved predictions yet"
        return out

    ps = [p for p, _, _, _ in pairs]
    os_ = [1.0 if o else 0.0 for _, o, _, _ in pairs]

    brier = sum((p - o) ** 2 for p, o in zip(ps, os_)) / n
    base = sum(os_) / n                       # observed base rate
    uncertainty = base * (1.0 - base)

    # Murphy decomposition: Brier = Reliability - Resolution + Uncertainty
    bins = defaultdict(list)
    for p, o in zip(ps, os_):
        bins[_bin_index(p)].append((p, o))

    reliability = resolution = 0.0
    calibration = []
    for k in sorted(bins):
        grp = bins[k]
        nk = len(grp)
        pbar = sum(p for p, _ in grp) / nk
        obar = sum(o for _, o in grp) / nk
        reliability += nk * (pbar - obar) ** 2
        resolution += nk * (obar - base) ** 2
        lo, hi = k / N_CALIBRATION_BINS, (k + 1) / N_CALIBRATION_BINS
        calibration.append({
            "bin": f"{lo:.0%}-{hi:.0%}", "n": nk,
            "mean_conviction": round(pbar, 4),
            "observed_rate": round(obar, 4),
            "gap": round(pbar - obar, 4),
        })
    reliability /= n
    resolution /= n

    # Skill vs two references. Base-rate skill is generous (the base rate is
    # not knowable in advance); the 0.5 reference is the honest naive one.
    bss_base = 1.0 - brier / uncertainty if uncertainty > 0 else None
    brier_half = sum((0.5 - o) ** 2 for o in os_) / n
    bss_half = 1.0 - brier / brier_half if brier_half > 0 else None

    out.update({
        "brier": round(brier, 4),
        "base_rate": round(base, 4),
        "uncertainty": round(uncertainty, 4),
        "reliability": round(reliability, 4),      # lower = better calibrated
        "resolution": round(resolution, 4),        # higher = more informative
        "brier_skill_vs_base_rate": None if bss_base is None else round(bss_base, 4),
        "brier_skill_vs_coinflip": None if bss_half is None else round(bss_half, 4),
        "mean_conviction": round(sum(ps) / n, 4),
        "overconfidence": round(sum(ps) / n - base, 4),
        "calibration_table": calibration,
    })

    if n < MIN_N_FOR_VERDICT:
        out["verdict"] = "INCONCLUSIVE"
        out["verdict_reason"] = (
            f"{n} resolved < {MIN_N_FOR_VERDICT} required. Figures above are "
            "descriptive only and must not be reported as a finding.")
    else:
        skill = bss_half if bss_half is not None else -1.0
        out["verdict"] = "HAS_SKILL" if skill > 0 else "NO_SKILL"
        out["verdict_reason"] = (
            f"Brier skill vs coinflip = {skill:+.4f} over {n} resolved "
            f"predictions.")
    return out


def _power_note(n: int) -> str:
    """Why MIN_N_FOR_VERDICT is what it is, in plain terms."""
    return (
        f"With n={n}, the standard error on a hit rate near 50% is about "
        f"{(0.25 / max(n, 1)) ** 0.5:.3f}. Distinguishing genuine skill from "
        f"luck needs that error small relative to the effect you are claiming. "
        f"At n=20 you cannot tell 50% from 70%. n={MIN_N_FOR_VERDICT} is a "
        f"working floor, not a guarantee; n=100+ is where this gets solid.")


# -------------------------------------------------------------------- report

def print_report(s: dict) -> None:
    print("Discretionary prediction log — calibration report")
    print(f"  logged {s['n_predictions_logged']}  ·  resolved {s['n_resolved']}"
          f"  ·  open {s['n_open']}  ·  OVERDUE {s['n_overdue_unresolved']}")
    if s["n_overdue_unresolved"]:
        print(f"  ! overdue unresolved: {', '.join(s['overdue_ids'][:8])}")
        print("    Resolve these. Dropping the bad ones is how a record lies.")
    if s.get("n_late_resolutions"):
        print(f"  ! {s['n_late_resolutions']} resolution(s) entered late "
              f"(> {RESOLVE_GRACE_DAYS}d past deadline)")
    if s["n_resolved"] == 0:
        print(f"\n  VERDICT: {s['verdict']} — {s['verdict_reason']}")
        return

    print(f"\n  Brier            {s['brier']:.4f}   (0 = perfect, 0.25 = coinflip)")
    print(f"  base rate        {s['base_rate']:.4f}")
    print(f"  reliability      {s['reliability']:.4f}   (lower = better calibrated)")
    print(f"  resolution       {s['resolution']:.4f}   (higher = more informative)")
    print(f"  uncertainty      {s['uncertainty']:.4f}")
    print(f"  skill vs coinflip  {s['brier_skill_vs_coinflip']}")
    print(f"  skill vs base rate {s['brier_skill_vs_base_rate']}")
    print(f"  mean conviction  {s['mean_conviction']:.4f}  "
          f"→ overconfidence {s['overconfidence']:+.4f}")

    print("\n  calibration")
    print(f"    {'bin':>10} {'n':>4} {'said':>7} {'happened':>9} {'gap':>7}")
    for row in s["calibration_table"]:
        print(f"    {row['bin']:>10} {row['n']:>4} {row['mean_conviction']:>7.2f}"
              f" {row['observed_rate']:>9.2f} {row['gap']:>+7.2f}")

    print(f"\n  VERDICT: {s['verdict']} — {s['verdict_reason']}")
    if s["n_resolved"] < MIN_N_FOR_VERDICT:
        print(f"  {_power_note(s['n_resolved'])}")


# ----------------------------------------------------------------- self-test

def self_test() -> int:
    ok = True

    def check(label, cond):
        nonlocal ok
        print(f"  [{'PASS' if cond else 'FAIL'}] {label}")
        ok = ok and bool(cond)

    print("discretionary_log.py --self-test  (offline; journal untouched)")
    today = date(2026, 8, 14)

    # -- validation ----------------------------------------------------------
    good = build_prediction({"claim": "VIX closes above 20 by 2026-09-30",
                             "conviction": 0.7, "resolves": "2026-09-30"}, today)
    check("valid prediction builds", good["kind"] == "prediction"
          and good["conviction"] == 0.7)
    check("pred_id generated", len(good["pred_id"]) == 12)

    def refuses(payload, exc):
        try:
            build_prediction(payload, today)
            return False
        except exc:
            return True
        except Exception:
            return False

    check("RULE 1 refuses past resolve date", refuses(
        {"claim": "VIX above 20 by yesterday", "conviction": 0.7,
         "resolves": "2026-08-01"}, Refusal))
    check("refuses resolve date == today", refuses(
        {"claim": "VIX above 20 today for sure", "conviction": 0.7,
         "resolves": "2026-08-14"}, Refusal))
    check("refuses conviction > 1", refuses(
        {"claim": "VIX closes above 20 by 2026-09-30", "conviction": 1.4,
         "resolves": "2026-09-30"}, ValueError))
    check("refuses conviction == 1", refuses(
        {"claim": "VIX closes above 20 by 2026-09-30", "conviction": 1.0,
         "resolves": "2026-09-30"}, ValueError))
    check("refuses short claim", refuses(
        {"claim": "up", "conviction": 0.6, "resolves": "2026-09-30"}, ValueError))
    check("refuses missing field", refuses(
        {"conviction": 0.6, "resolves": "2026-09-30"}, ValueError))

    # -- resolution ----------------------------------------------------------
    recs = [good]
    # deadline 2026-09-30, RESOLVE_GRACE_DAYS = 3
    r = build_resolution(good["pred_id"], True, recs, today=date(2026, 10, 2))
    check("resolution builds", r["kind"] == "resolution" and r["outcome"] is True)
    check("2d late is WITHIN grace → not flagged",
          r["late_by_days"] == 2 and r["late"] is False)
    r_late = build_resolution(good["pred_id"], True, recs, today=date(2026, 10, 6))
    check("6d late is BEYOND grace → flagged",
          r_late["late_by_days"] == 6 and r_late["late"] is True)
    r_ontime = build_resolution(good["pred_id"], True, recs, today=date(2026, 9, 30))
    check("on-time not late",
          r_ontime["late"] is False and r_ontime["late_by_days"] == 0)
    try:
        build_resolution(good["pred_id"], False, recs + [r], today=today)
        dbl = False
    except Refusal:
        dbl = True
    check("double resolution refused", dbl)
    try:
        build_resolution("nope", True, recs, today=today)
        miss = False
    except ValueError:
        miss = True
    check("unknown pred_id rejected", miss)

    # -- scoring: a perfectly calibrated set ---------------------------------
    def mk(pid, p, resolves, outcome=None):
        rs = [{"schema": SCHEMA, "kind": "prediction", "pred_id": pid,
               "claim": "x" * 20, "conviction": p, "resolves": resolves}]
        if outcome is not None:
            rs.append({"schema": SCHEMA, "kind": "resolution", "pred_id": pid,
                       "outcome": outcome, "deadline": resolves, "late": False})
        return rs

    # 10 @ 0.9 with 9 hits, 10 @ 0.1 with 1 hit → well calibrated, informative
    cal = []
    for i in range(10):
        cal += mk(f"a{i}", 0.9, "2026-07-01", outcome=(i < 9))
    for i in range(10):
        cal += mk(f"b{i}", 0.1, "2026-07-01", outcome=(i < 1))
    s = score(cal, today)
    check("n_resolved = 20", s["n_resolved"] == 20)
    check("base rate 0.5", abs(s["base_rate"] - 0.5) < 1e-9)
    check("brier low (0.09)", abs(s["brier"] - 0.09) < 1e-9)
    check("reliability ~0 (calibrated)", s["reliability"] < 1e-9)
    check("resolution high", s["resolution"] > 0.15)
    check("positive skill vs coinflip", s["brier_skill_vs_coinflip"] > 0)
    check("INCONCLUSIVE below floor", s["verdict"] == "INCONCLUSIVE")

    # Murphy identity must hold: Brier = Reliability - Resolution + Uncertainty
    lhs = s["brier"]
    rhs = s["reliability"] - s["resolution"] + s["uncertainty"]
    check("Murphy decomposition identity", abs(lhs - rhs) < 1e-6)

    # -- scoring: confidently wrong -----------------------------------------
    bad = []
    for i in range(10):
        bad += mk(f"c{i}", 0.9, "2026-07-01", outcome=False)
    sb = score(bad, today)
    check("confidently-wrong brier high", abs(sb["brier"] - 0.81) < 1e-9)
    check("overconfidence detected", sb["overconfidence"] > 0.85)

    # -- overdue + superseded handling ---------------------------------------
    mixed = mk("d1", 0.6, "2026-07-01")            # overdue, unresolved
    mixed += mk("d2", 0.6, "2026-12-01")           # still open
    mixed += mk("d3", 0.6, "2026-07-01", outcome=True)
    s2 = score(mixed, today)
    check("overdue counted", s2["n_overdue_unresolved"] == 1
          and s2["overdue_ids"] == ["d1"])
    check("open counted", s2["n_open"] == 1)
    check("resolved counted", s2["n_resolved"] == 1)

    sup = mk("e1", 0.6, "2026-12-01")
    sup += [{"schema": SCHEMA, "kind": "prediction", "pred_id": "e2",
             "claim": "y" * 20, "conviction": 0.8, "resolves": "2026-12-01",
             "supersedes": "e1"}]
    s3 = score(sup, today)
    check("superseded excluded", s3["n_superseded"] == 1
          and s3["n_predictions_logged"] == 1)

    check("empty journal → INCONCLUSIVE", score([], today)["verdict"] == "INCONCLUSIVE")

    print("\nSELF-TEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


# ---------------------------------------------------------------------- main

def _read_payload(arg: str) -> dict:
    p = Path(arg)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return json.loads(arg)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", help="prediction JSON (inline or path)")
    ap.add_argument("--resolve", help="pred_id to resolve")
    ap.add_argument("--outcome", choices=["true", "false"],
                    help="outcome for --resolve")
    ap.add_argument("--note", help="optional note on a resolution")
    ap.add_argument("--score", action="store_true", help="read-only report")
    ap.add_argument("--list", action="store_true", help="open + overdue")
    ap.add_argument("--json", action="store_true", help="emit JSON")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    records = _read_all()

    if args.log:
        try:
            rec = build_prediction(_read_payload(args.log))
        except Refusal as e:
            print(f"[DISCRETIONARY] REFUSED: {e}", file=sys.stderr)
            return 2
        except (ValueError, json.JSONDecodeError) as e:
            print(f"[DISCRETIONARY] bad payload: {e}", file=sys.stderr)
            return 1
        _append(rec)
        print(f"[DISCRETIONARY] logged {rec['pred_id']} — resolves {rec['resolves']}")
        print(f"  {rec['claim']}  (conviction {rec['conviction']})")
        return 0

    if args.resolve:
        if not args.outcome:
            print("--resolve requires --outcome true|false", file=sys.stderr)
            return 1
        try:
            rec = build_resolution(args.resolve, args.outcome == "true",
                                   records, note=args.note)
        except Refusal as e:
            print(f"[DISCRETIONARY] REFUSED: {e}", file=sys.stderr)
            return 2
        except ValueError as e:
            print(f"[DISCRETIONARY] {e}", file=sys.stderr)
            return 1
        _append(rec)
        flag = "  [LATE]" if rec["late"] else ""
        print(f"[DISCRETIONARY] resolved {rec['pred_id']} = {rec['outcome']}{flag}")
        return 0

    if args.list:
        today = _today_et()
        preds = [r for r in records if r.get("kind") == "prediction"]
        done = {r["pred_id"] for r in records if r.get("kind") == "resolution"}
        for p in sorted(preds, key=lambda r: r["resolves"]):
            if p["pred_id"] in done:
                continue
            due = _parse_date(p["resolves"])
            tag = "OVERDUE" if due < today else "open   "
            print(f"  {tag}  {p['pred_id']}  {p['resolves']}  "
                  f"p={p['conviction']:.2f}  {p['claim'][:60]}")
        return 0

    s = score(records)
    if args.json:
        print(json.dumps(s, indent=2))
    else:
        print_report(s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
