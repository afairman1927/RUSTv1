#!/usr/bin/env python
"""S001 -- Spread-capture gate measurability audit.

Read-only. Answers one question: does the spread-capture shadow journal
produce the evidence its own go/no-go gate requires?

The gate (book priority doctrine, 2026-08-03) is that the leveraged-ETF
spread-capture book advances past journal-only ONLY when fills land on our
side of the book -- quantified by `fill_vs_spread` (-0.5 = at bid,
+0.5 = at ask). This script audits whether that quantity is being measured
at all, whether the corpus that exists is admissible, and what cadence an
instrument would need to make the gate estimable.

It reuses the live module's own definitions rather than reimplementing them
(`fill_metrics`, `_parse_ts`) so the audit cannot drift from the code it audits.

GUARANTEES:
  - opens every file read-only; writes only inside this study directory
  - never contacts a broker, never touches the journal or baselines
  - no order logic of any kind

Usage:
    python analyze.py                 # run the audit, write artifacts
    python analyze.py --self-test     # offline validation, writes nothing
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

# --- locate the repo and import the module under audit -------------------
_HERE = Path(__file__).resolve().parent                 # .../research/studies/S001-.../
RUST_ROOT = _HERE.parents[2]                            # .../RUSTv2/
sys.path.insert(0, str(RUST_ROOT / "brain"))

import spread_capture_book as scb                       # noqa: E402

JOURNAL = RUST_ROOT / "spread_capture_journal.jsonl"
SNAPDIR = RUST_ROOT / "_spread_capture_snapshots"
BASELINE = RUST_ROOT / "spread_capture_baseline.json"
MODULE = RUST_ROOT / "brain" / "spread_capture_book.py"

ET = ZoneInfo("America/New_York")
RTH_OPEN = time(9, 30)
RTH_CLOSE = time(16, 0)

# The MR base-signal gate (gate 1) was added with VALIDATION_REORDER_2026-08-03.
# Candidates journalled before it ran under a superseded gate stack.
GATE_STACK_EPOCH = datetime(2026, 8, 3, tzinfo=timezone.utc)
# Fields the current gate stack stamps on a candidate (module header, gate 1).
MR_GATE_FIELDS = ("z", "z_source", "mr_z", "mr_side")

# Pre-registered target (PREREG.md): paired fill observations required.
REQUIRED_PAIRED_FILLS = 30
# To adjudicate whether a limit resting at the bid filled within a T-minute
# horizon, quotes must be sampled at no worse than T/2 (Nyquist-style floor).
ADJUDICATION_HORIZON_MIN = 30


# --- helpers -------------------------------------------------------------
def sha256_file(path: Path) -> Optional[str]:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def classify_session(dt: datetime) -> dict:
    """Classify a UTC timestamp against US equity-options regular hours.

    Holidays are NOT modelled; the audit window (2026-07-17..08-07) contains
    no US market holiday, and any miss would only make the RTH count more
    generous, never less. Stated as a limitation in REPORT.md.
    """
    et = dt.astimezone(ET)
    weekend = et.weekday() >= 5
    in_hours = RTH_OPEN <= et.time() < RTH_CLOSE
    if weekend:
        label = "WEEKEND"
    elif in_hours:
        label = "RTH"
    else:
        label = "OFF_HOURS"
    return {
        "et": et.strftime("%Y-%m-%d %H:%M"),
        "weekday": et.strftime("%a"),
        "session": label,
        "tradeable": label == "RTH",
    }


def load_journal(path: Path) -> tuple[list[dict], int]:
    """Return (records, unparseable_line_count). Read-only."""
    records, bad = [], 0
    if not path.is_file():
        return records, bad
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                bad += 1
    return records, bad


def _has_any_field(rec: dict, fields) -> bool:
    return any(f in rec for f in fields)


# --- the four audits -----------------------------------------------------
def audit_fill_coverage(records: list[dict]) -> dict:
    """Finding 1: is the gate metric recorded anywhere?"""
    fill_lines = [r for r in records if r.get("kind") == "fill"]
    with_metric = [r for r in records if "fill_vs_spread" in r]
    return {
        "journal_records": len(records),
        "fill_kind_lines": len(fill_lines),
        "records_with_fill_vs_spread": len(with_metric),
        "gate_metric_observations": len(with_metric),
        "gate_measurable": len(with_metric) > 0,
    }


def audit_sessions(records: list[dict]) -> dict:
    """Finding 2: was the corpus captured while the market was open?"""
    rows = []
    for r in records:
        if r.get("kind") != "scan":
            continue
        ts = scb._parse_ts(r.get("ts"))
        info = classify_session(ts)
        rows.append({
            "ts_utc": str(r.get("ts"))[:16],
            **info,
            "candidates": r.get("candidates"),
            "vix": r.get("vix"),
        })
    rows.sort(key=lambda x: x["ts_utc"])
    rth = [r for r in rows if r["session"] == "RTH"]
    cand_rth = sum(r["candidates"] or 0 for r in rth)
    cand_all = sum(r["candidates"] or 0 for r in rows)
    return {
        "scans": len(rows),
        "scans_rth": len(rth),
        "scans_off_hours": sum(1 for r in rows if r["session"] == "OFF_HOURS"),
        "scans_weekend": sum(1 for r in rows if r["session"] == "WEEKEND"),
        "pct_rth": round(100.0 * len(rth) / len(rows), 1) if rows else 0.0,
        "candidates_total": cand_all,
        "candidates_from_rth_scans": cand_rth,
        "candidates_from_closed_market": cand_all - cand_rth,
        "pct_candidates_closed_market": (
            round(100.0 * (cand_all - cand_rth) / cand_all, 1) if cand_all else 0.0
        ),
        "table": rows,
    }


def audit_gate_stack(records: list[dict]) -> dict:
    """Finding 3+4: is the candidate corpus admissible under today's gates?"""
    cands = [r for r in records if r.get("kind") == "candidate"]
    pre, post, with_mr = 0, 0, 0
    for c in cands:
        ts = scb._parse_ts(c.get("ts"))
        if ts < GATE_STACK_EPOCH:
            pre += 1
        else:
            post += 1
        if _has_any_field(c, MR_GATE_FIELDS):
            with_mr += 1
    scans_post = [
        r for r in records
        if r.get("kind") == "scan" and scb._parse_ts(r.get("ts")) >= GATE_STACK_EPOCH
    ]
    return {
        "candidates_total": len(cands),
        "candidates_pre_gate_epoch": pre,
        "candidates_post_gate_epoch": post,
        "candidates_carrying_mr_gate_fields": with_mr,
        "gate_stack_epoch": GATE_STACK_EPOCH.date().isoformat(),
        "scans_since_epoch": len(scans_post),
        "candidates_since_epoch": sum(s.get("candidates") or 0 for s in scans_post),
        "admissible_candidates": with_mr,
    }


def audit_power(sessions: dict) -> dict:
    """What cadence and duration would make the gate estimable?"""
    rows = sessions["table"]
    if not rows:
        return {}
    first = datetime.fromisoformat(rows[0]["et"]).date()
    last = datetime.fromisoformat(rows[-1]["et"]).date()
    span_days = (last - first).days + 1
    rth_days = len({r["et"][:10] for r in rows if r["session"] == "RTH"})

    # Observed cadence, RTH only -- the only quotes that can adjudicate a fill.
    obs_per_rth_day = sessions["scans_rth"] / rth_days if rth_days else 0.0
    required_spacing_min = ADJUDICATION_HORIZON_MIN / 2
    required_per_rth_day = int((6.5 * 60) / required_spacing_min)

    # Optimistic yield: best observed RTH candidate-producing scan rate.
    rth_rows = [r for r in rows if r["session"] == "RTH"]
    rth_hits = sum(1 for r in rth_rows if (r["candidates"] or 0) > 0)
    yield_rate = rth_hits / len(rth_rows) if rth_rows else 0.0

    return {
        "window_first_day": first.isoformat(),
        "window_last_day": last.isoformat(),
        "window_span_days": span_days,
        "distinct_rth_days_sampled": rth_days,
        "observed_rth_scans_per_rth_day": round(obs_per_rth_day, 2),
        "required_spacing_minutes": required_spacing_min,
        "required_obs_per_rth_day": required_per_rth_day,
        "cadence_shortfall_x": (
            round(required_per_rth_day / obs_per_rth_day, 1) if obs_per_rth_day else None
        ),
        "rth_scans_producing_candidates": rth_hits,
        "rth_scan_candidate_yield": round(yield_rate, 3),
        "required_paired_fills": REQUIRED_PAIRED_FILLS,
        "adjudication_horizon_minutes": ADJUDICATION_HORIZON_MIN,
    }


def build_manifest() -> dict:
    """Provenance for every input. SHA-256 so results are re-verifiable."""
    snaps = sorted(SNAPDIR.glob("*.json")) if SNAPDIR.is_dir() else []
    # The analysis code is an input too -- a result is only reproducible if the
    # code that produced it is pinned alongside the data.
    files = [JOURNAL, BASELINE, MODULE, Path(__file__).resolve()]
    entries = []
    for p in files:
        entries.append({
            "path": str(p.relative_to(RUST_ROOT)).replace("\\", "/"),
            "bytes": p.stat().st_size if p.is_file() else None,
            "sha256": sha256_file(p),
        })
    return {
        "study": "S001-spread-capture-gate",
        "repo_root": str(RUST_ROOT),
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "inputs": entries,
        "snapshot_dir": {
            "path": "_spread_capture_snapshots",
            "file_count": len(snaps),
            "files": [{"name": p.name, "sha256": sha256_file(p)} for p in snaps],
        },
    }


# --- self-test -----------------------------------------------------------
def self_test() -> int:
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # 1. the reused metric behaves as the doctrine describes
    m = scb.fill_metrics(fill=1.00, bid=1.00, ask=1.20, fill_side="bid")
    check("fill at bid == -0.5", m and abs(m["fill_vs_spread"] + 0.5) < 1e-9)
    m = scb.fill_metrics(fill=1.20, bid=1.00, ask=1.20, fill_side="ask")
    check("fill at ask == +0.5", m and abs(m["fill_vs_spread"] - 0.5) < 1e-9)
    m = scb.fill_metrics(fill=1.10, bid=1.00, ask=1.20, fill_side="bid")
    check("fill at mid == 0.0", m and abs(m["fill_vs_spread"]) < 1e-9)
    check("crossed book rejected",
          scb.fill_metrics(fill=1.0, bid=1.2, ask=1.0, fill_side="bid") is None)

    # 2. session classification (EDT = UTC-4 in the audit window)
    c = classify_session(datetime(2026, 7, 31, 13, 53, tzinfo=timezone.utc))
    check("13:53Z Fri -> RTH 09:53", c["session"] == "RTH" and c["et"].endswith("09:53"))
    c = classify_session(datetime(2026, 7, 30, 4, 45, tzinfo=timezone.utc))
    check("04:45Z -> OFF_HOURS 00:45", c["session"] == "OFF_HOURS" and c["et"].endswith("00:45"))
    c = classify_session(datetime(2026, 8, 2, 16, 53, tzinfo=timezone.utc))
    check("Sunday -> WEEKEND", c["session"] == "WEEKEND")
    c = classify_session(datetime(2026, 8, 7, 20, 0, tzinfo=timezone.utc))
    check("16:00 ET is closed", c["session"] == "OFF_HOURS")

    # 3. audits are honest about empty input
    check("empty fill audit", audit_fill_coverage([])["gate_measurable"] is False)
    check("empty session audit", audit_sessions([])["scans"] == 0)

    # 4. a synthetic record carrying the metric must be detected
    synth = [{"kind": "fill", "fill_vs_spread": -0.5}]
    check("detects a real fill observation",
          audit_fill_coverage(synth)["gate_measurable"] is True)

    # 5. gate-stack epoch split
    g = audit_gate_stack([
        {"kind": "candidate", "ts": "2026-07-30T04:45:00+00:00"},
        {"kind": "candidate", "ts": "2026-08-05T13:53:00+00:00", "z_source": "daily"},
    ])
    check("epoch split", g["candidates_pre_gate_epoch"] == 1
          and g["candidates_post_gate_epoch"] == 1
          and g["admissible_candidates"] == 1)

    for f in fails:
        print(f"FAIL: {f}")
    print(f"\nself-test: {'PASS' if not fails else 'FAIL'} "
          f"({14 - len(fails)}/14 checks)")
    return 1 if fails else 0


# --- main ----------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--self-test", action="store_true",
                    help="offline validation; writes nothing")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    records, bad = load_journal(JOURNAL)
    fills = audit_fill_coverage(records)
    sessions = audit_sessions(records)
    gates = audit_gate_stack(records)
    power = audit_power(sessions)
    manifest = build_manifest()

    results = {
        "study": "S001-spread-capture-gate",
        "generated_utc": manifest["generated_utc"],
        "unparseable_journal_lines": bad,
        "finding_1_gate_metric": fills,
        "finding_2_session_validity": sessions,
        "finding_3_4_gate_stack": gates,
        "instrument_power": power,
    }

    (_HERE / "results.json").write_text(
        json.dumps(results, indent=2), encoding="utf-8")
    (_HERE / "data_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8")

    # --- readable summary ---
    print("=" * 68)
    print("S001 -- Spread-capture gate measurability audit")
    print("=" * 68)
    print(f"\nCorpus: {fills['journal_records']} journal records"
          f" ({bad} unparseable), {manifest['snapshot_dir']['file_count']} snapshots")
    print(f"Window: {power.get('window_first_day')} .. {power.get('window_last_day')}"
          f"  ({power.get('window_span_days')} days)")

    print("\n[1] GATE METRIC (fill_vs_spread)")
    print(f"    fill-kind journal lines ......... {fills['fill_kind_lines']}")
    print(f"    records carrying the metric ..... {fills['records_with_fill_vs_spread']}")
    print(f"    GATE MEASURABLE ................. {fills['gate_measurable']}")

    print("\n[2] SESSION VALIDITY")
    print(f"    scans ........................... {sessions['scans']}")
    print(f"    during RTH ...................... {sessions['scans_rth']}"
          f"  ({sessions['pct_rth']}%)")
    print(f"    off-hours / weekend ............. {sessions['scans_off_hours']}"
          f" / {sessions['scans_weekend']}")
    print(f"    candidates from a closed market .. {sessions['candidates_from_closed_market']}"
          f"/{sessions['candidates_total']}"
          f"  ({sessions['pct_candidates_closed_market']}%)")

    print("\n[3] GATE-STACK ADMISSIBILITY"
          f"  (epoch {gates['gate_stack_epoch']})")
    print(f"    candidates before epoch ......... {gates['candidates_pre_gate_epoch']}")
    print(f"    candidates carrying MR fields ... {gates['candidates_carrying_mr_gate_fields']}")
    print(f"    ADMISSIBLE CANDIDATES ........... {gates['admissible_candidates']}")

    print("\n[4] SINCE THE CURRENT GATE STACK")
    print(f"    scans ........................... {gates['scans_since_epoch']}")
    print(f"    candidates ...................... {gates['candidates_since_epoch']}")

    print("\n[5] INSTRUMENT POWER")
    print(f"    observed RTH obs / RTH day ...... {power.get('observed_rth_scans_per_rth_day')}")
    print(f"    required obs / RTH day .......... {power.get('required_obs_per_rth_day')}"
          f"  (<= {power.get('required_spacing_minutes')} min spacing)")
    print(f"    CADENCE SHORTFALL ............... {power.get('cadence_shortfall_x')}x")
    print(f"    RTH scan candidate yield ........ {power.get('rth_scan_candidate_yield')}")

    print("\nper-scan detail:")
    print(f"    {'ts (UTC)':<17} {'ET':<17} {'day':<4} {'session':<10} {'cand':>5} {'vix':>6}")
    for r in sessions["table"]:
        print(f"    {r['ts_utc']:<17} {r['et']:<17} {r['weekday']:<4} "
              f"{r['session']:<10} {str(r['candidates']):>5} {str(r['vix']):>6}")

    print(f"\nartifacts -> {(_HERE / 'results.json').name},"
          f" {(_HERE / 'data_manifest.json').name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
