"""
S002 — Sector universe gate audit  (PART A: EXPLORATORY DIAGNOSTIC)
===================================================================
Read-only. Writes ONLY inside this study folder. Never touches live state,
never connects to IBKR, never launches anything.

Part A answers a descriptive question: WHICH gate is refusing, how often, and
is the refusal consistent with a starved filter stack or with a data defect?

It does NOT test whether the sector layer is any good. That is Part B, and Part
B is blocked on antigravity having a journal. See PREREG.md.

Outputs (this folder only):
  results.json        machine output the report cites
  data_manifest.json  stage-1 provenance: path, bytes, sha256, rows, date range

Usage:
  python analyze.py                # audit against live repo files (read-only)
  python analyze.py --self-test    # offline, synthetic fixtures, no repo reads
  python analyze.py --json         # print results.json to stdout as well
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]          # research/studies/S002-... -> RUSTv2

ERR_FILE       = REPO / "_dynamic_universe.err"
UNIVERSE_FILE  = REPO / "_dynamic_universe.json"
ANTIGRAV_STATE = REPO / "_antigravity_state.json"
USEL_JOURNAL   = REPO / "universe_selection.jsonl"

RESULTS   = HERE / "results.json"
MANIFEST  = HERE / "data_manifest.json"

# Qualify-stage admissibility, fixed in PREREG.md before results were seen.
WIREUP_DATE = "2026-07-10"      # Step 5 wire-up; earlier records are dev noise

# Constants mirrored from the modules under audit. Mirrored, not imported —
# importing brain/ would drag in ib_conn and a live IBKR dependency.
DYNAMIC_UNIVERSE_MAX_AGE_HOURS = 6.0        # antigravity_scanner.py:40
TECH_UNIVERSE_FALLBACK = [                  # antigravity_scanner.py:38
    "SNAP", "SOFI", "PLTR", "HOOD", "RIVN",
    "PLUG", "CHPT", "RIOT", "MARA", "INTC",
]


# ---------------------------------------------------------------- provenance

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest_entry(path: Path, rows: int | None = None,
                   date_range: tuple | None = None) -> dict:
    if not path.exists():
        return {"path": str(path), "present": False}
    return {
        "path": str(path),
        "present": True,
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
        "rows": rows,
        "date_range": list(date_range) if date_range else None,
        "mtime_utc": datetime.fromtimestamp(
            path.stat().st_mtime, tz=timezone.utc).isoformat(),
    }


# ------------------------------------------------------------------ parsing

def _iso(ts: str):
    """Parse an ISO timestamp, tolerating absent tz. Returns None on failure."""
    try:
        return datetime.fromisoformat(ts)
    except Exception:
        return None


def classify_reason(reason: str) -> str:
    """Bucket a gate-failure reason into one of the four gate families."""
    r = reason.lower()
    if r.startswith("infra:"):
        return "INFRA"
    if "turnover" in r:
        return "GATE_TURNOVER"
    if "universe size" in r:
        return "GATE_UNIVERSE"
    if "bars sanity" in r or "non-finite" in r or "outside" in r:
        return "GATE_DATA"
    if "score" in r:
        return "GATE_SCORE"
    return "OTHER"


def parse_err(lines: list) -> dict:
    """Parse _dynamic_universe.err JSONL into an admissible/excluded split."""
    admissible, excluded = [], []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            excluded.append({"raw": line[:120], "why": "unparseable"})
            continue

        ts = rec.get("timestamp", "")
        argv = (rec.get("context") or {}).get("argv") or []
        if "--dry-run" in argv:
            excluded.append({"ts": ts, "why": "dry-run development record"})
            continue
        if ts[:10] < WIREUP_DATE:
            excluded.append({"ts": ts, "why": f"predates wire-up {WIREUP_DATE}"})
            continue

        admissible.append({
            "ts": ts,
            "date": ts[:10],
            "reason": rec.get("reason", ""),
            "gate": classify_reason(rec.get("reason", "")),
        })

    admissible.sort(key=lambda r: r["ts"])
    by_gate = Counter(r["gate"] for r in admissible)

    # Trailing run of a single gate family — is the failure mode stationary?
    streak_gate, streak_len = None, 0
    for r in reversed(admissible):
        if streak_gate is None:
            streak_gate, streak_len = r["gate"], 1
        elif r["gate"] == streak_gate:
            streak_len += 1
        else:
            break

    # For GATE_UNIVERSE failures, recover the size the funnel actually produced.
    sizes = []
    for r in admissible:
        if r["gate"] == "GATE_UNIVERSE":
            tok = r["reason"].split()
            for i, t in enumerate(tok):
                if t == "size" and i + 1 < len(tok):
                    try:
                        sizes.append(int(tok[i + 1]))
                    except ValueError:
                        pass
                    break

    return {
        "admissible_count": len(admissible),
        "excluded_count": len(excluded),
        "excluded_detail": excluded,
        "by_gate": dict(by_gate),
        "records": admissible,
        "date_range": [admissible[0]["date"], admissible[-1]["date"]]
                      if admissible else None,
        "trailing_streak": {"gate": streak_gate, "length": streak_len},
        "universe_sizes_observed": sizes,
        "universe_size_distribution": dict(Counter(sizes)),
    }


def audit_universe_freshness(payload: dict, now: datetime) -> dict:
    """Is the published universe still inside antigravity's 6h freshness cap?"""
    ts = _iso(payload.get("timestamp", ""))
    if ts is None:
        return {"parseable": False}
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    age_h = (now - ts).total_seconds() / 3600.0
    return {
        "parseable": True,
        "timestamp": payload.get("timestamp"),
        "age_hours": round(age_h, 2),
        "max_age_hours": DYNAMIC_UNIVERSE_MAX_AGE_HOURS,
        "consumed_by_antigravity": age_h <= DYNAMIC_UNIVERSE_MAX_AGE_HOURS,
        "universe": payload.get("universe", []),
        "top_sectors": [s.get("symbol") for s in payload.get("top_sectors", [])],
        "regime": payload.get("regime"),
    }


def infer_active_universe(state: dict, published: list) -> dict:
    """Which universe is antigravity actually ranking right now?

    Decides by set membership of the ranked symbols. Symbols unique to the
    fallback list are proof of fallback; symbols unique to the published list
    are proof of dynamic. Ambiguous if the ranking is empty or fully shared.
    """
    ranked = [r.get("symbol") for r in (state.get("ranking") or [])]
    ranked = [s for s in ranked if s]
    fb, pub = set(TECH_UNIVERSE_FALLBACK), set(published or [])

    only_fb = [s for s in ranked if s in fb and s not in pub]
    only_pub = [s for s in ranked if s in pub and s not in fb]

    if only_fb and not only_pub:
        verdict = "FALLBACK"
    elif only_pub and not only_fb:
        verdict = "DYNAMIC"
    elif not ranked:
        verdict = "UNKNOWN_EMPTY_RANKING"
    else:
        verdict = "AMBIGUOUS"

    return {
        "ranked_symbols": ranked,
        "proof_fallback_only": only_fb,
        "proof_dynamic_only": only_pub,
        "verdict": verdict,
        "state_ts": state.get("timestamp"),
    }


def summarise_universe_selection(lines: list) -> dict:
    """The prior FDR-controlled result that constrains S002's interpretation."""
    rows = []
    for line in lines:
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    if not rows:
        return {"present": False}
    return {
        "present": True,
        "records": len(rows),
        "run_ids": sorted({r.get("run_id") for r in rows if r.get("run_id")}),
        "decisions": dict(Counter(r.get("decision") for r in rows)),
        "reject_reasons": dict(Counter(r.get("reject_reason") for r in rows)),
        "survives_bh_true": sum(1 for r in rows if r.get("survives_bh")),
        "survives_by_true": sum(1 for r in rows if r.get("survives_by")),
        "verify_positive_true": sum(1 for r in rows if r.get("verify_positive")),
        "hypotheses_tested": sorted({r.get("hypotheses_tested")
                                     for r in rows if r.get("hypotheses_tested")}),
        "fdr_q_target": sorted({r.get("fdr_q_target")
                                for r in rows if r.get("fdr_q_target")}),
    }


# --------------------------------------------------------------------- main

def run_audit(now: datetime) -> tuple:
    missing = [str(p) for p in (ERR_FILE, UNIVERSE_FILE, ANTIGRAV_STATE)
               if not p.exists()]

    err_lines = ERR_FILE.read_text(encoding="utf-8").splitlines() \
        if ERR_FILE.exists() else []
    err = parse_err(err_lines)

    pub_payload = json.loads(UNIVERSE_FILE.read_text(encoding="utf-8")) \
        if UNIVERSE_FILE.exists() else {}
    fresh = audit_universe_freshness(pub_payload, now) if pub_payload else {}

    ag_state = json.loads(ANTIGRAV_STATE.read_text(encoding="utf-8")) \
        if ANTIGRAV_STATE.exists() else {}
    active = infer_active_universe(ag_state, fresh.get("universe", []))

    usel_lines = USEL_JOURNAL.read_text(encoding="utf-8").splitlines() \
        if USEL_JOURNAL.exists() else []
    usel = summarise_universe_selection(usel_lines)

    results = {
        "study": "S002",
        "part": "A — exploratory diagnostic",
        "generated_utc": now.astimezone(timezone.utc).isoformat(),
        "missing_inputs": missing,
        "qualify": {
            "wireup_date": WIREUP_DATE,
            "admissible": err["admissible_count"],
            "excluded": err["excluded_count"],
            "exclusion_reasons": err["excluded_detail"],
        },
        "gate_failures": {
            "by_gate": err["by_gate"],
            "date_range": err["date_range"],
            "trailing_streak": err["trailing_streak"],
            "universe_size_distribution": err["universe_size_distribution"],
            "records": err["records"],
        },
        "published_universe": fresh,
        "antigravity_active_universe": active,
        "prior_universe_selection_result": usel,
        "part_b_blocked_on": (
            "antigravity_scanner.py writes no append-only journal; only "
            "_antigravity_state.json, overwritten in place. No record of past "
            "proposals exists, so the paired comparison in PREREG.md cannot be "
            "computed. Expected verdict for Part B today: NOT MEASURABLE."
        ),
        "notes": [
            "EXPLORATORY. Generates the hypothesis for a threshold study; "
            "does not test one.",
            "Zero configurations evaluated — this is an audit of one fixed "
            "configuration, like S001.",
            "No IBKR connection. Funnel-stage rejection counts require "
            "`python -m brain.sector_flow_scanner --dry-run` (read-only, "
            "writes nothing) and are pasted into REPORT.md by hand.",
        ],
    }

    manifest = {
        "study": "S002",
        "generated_utc": now.astimezone(timezone.utc).isoformat(),
        "inputs": [
            manifest_entry(ERR_FILE, rows=len(err_lines),
                           date_range=err["date_range"]),
            manifest_entry(UNIVERSE_FILE, rows=1),
            manifest_entry(ANTIGRAV_STATE, rows=1),
            manifest_entry(USEL_JOURNAL, rows=len(usel_lines)),
        ],
        "code": {
            "path": str(HERE / "analyze.py"),
            "sha256": _sha256(HERE / "analyze.py"),
        },
    }
    return results, manifest


def self_test() -> int:
    """Offline. Synthetic fixtures only — touches no repo file."""
    ok = True

    def check(label, cond):
        nonlocal ok
        print(f"  [{'PASS' if cond else 'FAIL'}] {label}")
        ok = ok and bool(cond)

    print("S002 analyze.py --self-test")

    # -- classify_reason ------------------------------------------------------
    check("turnover -> GATE_TURNOVER",
          classify_reason("universe turnover 100.0% > 70%") == "GATE_TURNOVER")
    check("size -> GATE_UNIVERSE",
          classify_reason("universe size 1 < 3") == "GATE_UNIVERSE")
    check("infra -> INFRA",
          classify_reason("infra: ModuleNotFoundError") == "INFRA")
    check("bars -> GATE_DATA",
          classify_reason("ETF bars sanity: SPY closes outside [10.0, 500.0]")
          == "GATE_DATA")

    # -- parse_err: admissibility + streak + size recovery --------------------
    fixture = [
        json.dumps({"timestamp": "2026-07-09T12:47:08-04:00",
                    "reason": "infra: boom",
                    "context": {"argv": ["--dry-run"]}}),
        json.dumps({"timestamp": "2026-07-09T13:00:00-04:00",
                    "reason": "universe size 1 < 3", "context": {"argv": []}}),
        json.dumps({"timestamp": "2026-07-17T16:30:14-04:00",
                    "reason": "universe turnover 75.0% > 70%",
                    "context": {"argv": []}}),
        json.dumps({"timestamp": "2026-08-11T16:30:13-04:00",
                    "reason": "universe size 2 < 3", "context": {"argv": []}}),
        json.dumps({"timestamp": "2026-08-12T16:30:12-04:00",
                    "reason": "universe size 2 < 3", "context": {"argv": []}}),
        "",
        "{not json",
    ]
    p = parse_err(fixture)
    check("dry-run excluded", any("dry-run" in e.get("why", "")
                                  for e in p["excluded_detail"]))
    check("pre-wireup excluded", any("predates" in e.get("why", "")
                                     for e in p["excluded_detail"]))
    check("unparseable excluded", any(e.get("why") == "unparseable"
                                      for e in p["excluded_detail"]))
    check("3 admissible", p["admissible_count"] == 3)
    check("trailing streak = 2x GATE_UNIVERSE",
          p["trailing_streak"] == {"gate": "GATE_UNIVERSE", "length": 2})
    check("sizes recovered [2,2]", p["universe_sizes_observed"] == [2, 2])

    # -- freshness ------------------------------------------------------------
    now = datetime(2026, 8, 13, 12, 0, tzinfo=timezone.utc)
    stale = audit_universe_freshness(
        {"timestamp": "2026-08-04T16:30:12+00:00", "universe": ["PLTR"]}, now)
    check("stale universe not consumed", stale["consumed_by_antigravity"] is False)
    recent = audit_universe_freshness(
        {"timestamp": "2026-08-13T09:00:00+00:00", "universe": ["PLTR"]}, now)
    check("3h-old universe is consumed", recent["consumed_by_antigravity"] is True)

    # -- active-universe inference -------------------------------------------
    fb = infer_active_universe({"ranking": [{"symbol": "PLUG"}]}, ["PLTR", "PCAR"])
    check("PLUG-only ranking -> FALLBACK", fb["verdict"] == "FALLBACK")
    dy = infer_active_universe({"ranking": [{"symbol": "PCAR"}]}, ["PLTR", "PCAR"])
    check("PCAR-only ranking -> DYNAMIC", dy["verdict"] == "DYNAMIC")
    amb = infer_active_universe({"ranking": [{"symbol": "PLTR"}]}, ["PLTR", "PCAR"])
    check("shared symbol -> AMBIGUOUS", amb["verdict"] == "AMBIGUOUS")
    empty = infer_active_universe({"ranking": []}, ["PLTR"])
    check("empty ranking -> UNKNOWN", empty["verdict"] == "UNKNOWN_EMPTY_RANKING")

    # -- prior-result summary -------------------------------------------------
    u = summarise_universe_selection([
        json.dumps({"decision": "REJECTED", "reject_reason": "FAILED_FDR",
                    "survives_bh": False, "run_id": "R1",
                    "hypotheses_tested": 77, "fdr_q_target": 0.1}),
        json.dumps({"decision": "REJECTED", "reject_reason": "NO_DATA",
                    "survives_bh": False, "run_id": "R1"}),
    ])
    check("prior result: 0 survive BH", u["survives_bh_true"] == 0)
    check("prior result: 2 records", u["records"] == 2)

    print("\nSELF-TEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--self-test", action="store_true",
                    help="offline fixtures; touches no repo file")
    ap.add_argument("--json", action="store_true",
                    help="also print results.json to stdout")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    now = datetime.now(timezone.utc)
    results, manifest = run_audit(now)

    RESULTS.write_text(json.dumps(results, indent=2), encoding="utf-8")
    MANIFEST.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    g = results["gate_failures"]
    f = results["published_universe"]
    a = results["antigravity_active_universe"]

    print("S002 Part A — sector universe gate audit")
    print(f"  admissible gate failures : {results['qualify']['admissible']} "
          f"({g['date_range']})")
    print(f"  by gate                  : {g['by_gate']}")
    print(f"  trailing streak          : {g['trailing_streak']}")
    print(f"  universe sizes seen      : {g['universe_size_distribution']}")
    if f:
        print(f"  published universe       : {f.get('universe')} "
              f"(age {f.get('age_hours')}h, cap {f.get('max_age_hours')}h)")
        print(f"  consumed by antigravity  : {f.get('consumed_by_antigravity')}")
    print(f"  antigravity running on   : {a['verdict']} {a['proof_fallback_only'] or ''}")
    print(f"\n  wrote {RESULTS.name}, {MANIFEST.name}")
    print("  PART B IS BLOCKED — see results.json:part_b_blocked_on")

    if args.json:
        print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
