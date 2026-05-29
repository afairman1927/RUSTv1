#!/usr/bin/env python3
"""
inspect_parquet.py — Backtest Data Inspector
=============================================

Quick diagnostic for the Parquet cache.  Run this before any backtest to
confirm your data is present, sane, and covers the date range you want.

Usage
-----
  # Full report on all cached files
  python inspect_parquet.py

  # Inspect a specific file
  python inspect_parquet.py vix_5_mins_2026_03_01_to_2026_05_19.parquet

  # Show first N rows
  python inspect_parquet.py --head 20

  # Check coverage for a backtest date range
  python inspect_parquet.py --check-range 2026-03-01 2026-05-06
"""

import sys
from pathlib import Path

import polars as pl

# brain/ → athena_protocol/ → data/backtest_data/
DATA_DIR = Path(__file__).parent.parent / "data" / "backtest_data"

REQUIRED_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume"]
SEP = "─" * 72


def _dtype_summary(df: pl.DataFrame) -> str:
    parts = []
    for col in df.columns:
        parts.append(f"{col}:{df[col].dtype}")
    return ", ".join(parts)


def inspect_file(path: Path, head: int = 5) -> dict:
    """Inspect one parquet file. Returns a summary dict."""
    summary = {"file": path.name, "ok": True, "errors": [], "warnings": []}

    try:
        df = pl.read_parquet(path)
    except Exception as e:
        summary["ok"] = False
        summary["errors"].append(f"Cannot read: {e}")
        return summary

    summary["rows"]   = len(df)
    summary["cols"]   = df.columns
    summary["dtypes"] = {c: str(df[c].dtype) for c in df.columns}

    if len(df) == 0:
        summary["errors"].append("Empty file (0 rows)")
        summary["ok"] = False
        return summary

    # Timestamp stats
    ts = df["timestamp"]
    summary["ts_min"] = ts.min()
    summary["ts_max"] = ts.max()
    summary["ts_dtype"] = str(ts.dtype)

    # Null counts
    summary["nulls"] = {c: df[c].null_count() for c in df.columns}

    # OHLC stats
    for col in ("open", "high", "low", "close"):
        if col in df.columns:
            summary[f"{col}_min"] = df[col].min()
            summary[f"{col}_max"] = df[col].max()
            summary[f"{col}_mean"] = df[col].mean()

    # Monotonicity
    diffs = ts.diff().drop_nulls()
    summary["ts_monotonic"] = not (diffs < 0).any()
    if not summary["ts_monotonic"]:
        summary["errors"].append("Timestamp not monotonically increasing")
        summary["ok"] = False

    # Bar frequency detection
    if "1_min" in path.name:
        expected_min = 1
    elif "5_mins" in path.name:
        expected_min = 5
    else:
        expected_min = None

    if expected_min:
        diffs_min = diffs.dt.total_minutes()
        mode_freq = diffs_min.mode()[0]
        gaps = (diffs_min > expected_min * 10).sum()
        summary["expected_freq_min"] = expected_min
        summary["actual_mode_freq"]  = mode_freq
        summary["gap_count"]         = gaps

        if mode_freq != expected_min:
            summary["warnings"].append(
                f"Mode bar frequency = {mode_freq}min, expected {expected_min}min"
            )

    # Schema check
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        summary["errors"].append(f"Missing columns: {missing}")
        summary["ok"] = False

    # Sample rows
    summary["head"] = df.head(head)
    summary["tail"] = df.tail(head)

    return summary


def print_summary(s: dict):
    print(f"\n  {s['file']}")
    print(f"  {SEP}")

    if s.get("errors"):
        for e in s["errors"]:
            print(f"    ✗ ERROR: {e}")
    if s.get("warnings"):
        for w in s["warnings"]:
            print(f"    ⚠  {w}")

    rows = s.get("rows")
    if rows is not None:
        print(f"    rows  : {rows:,}")

    ts_min = s.get("ts_min")
    ts_max = s.get("ts_max")
    if ts_min and ts_max:
        print(f"    range : {ts_min} → {ts_max}")

    print(f"    dtype : {s.get('ts_dtype', '?')}")

    # Close stats
    for col in ("close",):
        mn = s.get(f"{col}_min")
        mx = s.get(f"{col}_max")
        av = s.get(f"{col}_mean")
        if mn is not None:
            print(f"    {col}  : min={mn:.3f}  max={mx:.3f}  mean={av:.3f}")

    # Gaps
    gc = s.get("gap_count")
    ef = s.get("expected_freq_min")
    if gc is not None:
        gap_note = f"{gc} gaps > {ef*10}min (normal at weekends/holidays)" if gc else "no large gaps"
        print(f"    gaps  : {gap_note}")

    # Nulls
    nulls = s.get("nulls", {})
    non_zero = {k: v for k, v in nulls.items() if v > 0}
    if non_zero:
        print(f"    nulls : {non_zero}")
    else:
        print(f"    nulls : none")

    status = "✓ OK" if s["ok"] and not s.get("warnings") else (
        "⚠  OK with warnings" if s["ok"] else "✗ ERRORS"
    )
    print(f"    status: {status}")


def check_range_coverage(start: str, end: str):
    """
    Check if cached parquets cover [start, end] for all 6 required DataFrames.
    """
    from datetime import datetime as _dt

    start_dt = _dt.strptime(start, "%Y-%m-%d")
    end_dt   = _dt.strptime(end,   "%Y-%m-%d")

    needed = [
        ("VIX", "5 mins"),
        ("VIX", "1 min"),
        ("VX",  "5 mins"),
        ("VX",  "1 min"),
        ("SPX", "5 mins"),
        ("SPX", "1 min"),
    ]

    print(f"\n  Coverage check for {start} → {end}")
    print(f"  {SEP}")

    all_ok = True
    for symbol, bar_size in needed:
        bar_c = bar_size.replace(" ", "_")
        pattern = f"{symbol.lower()}_{bar_c}*.parquet"
        files = sorted(DATA_DIR.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)

        if not files:
            print(f"  ✗ {symbol:4} {bar_size:7} — NO FILE FOUND")
            all_ok = False
            continue

        f = files[0]
        try:
            df = pl.read_parquet(f)
            ts_min = df["timestamp"].min().replace(tzinfo=None)
            ts_max = df["timestamp"].max().replace(tzinfo=None)

            covers_start = ts_min <= start_dt
            covers_end   = ts_max >= end_dt

            status = "✓" if covers_start and covers_end else "⚠ "
            if not (covers_start and covers_end):
                all_ok = False
            note = "" if (covers_start and covers_end) else f" (data: {ts_min.date()} → {ts_max.date()})"

            print(f"  {status} {symbol:4} {bar_size:7} — {len(df):>7,} rows  {ts_min.date()} → {ts_max.date()}{note}")
        except Exception as e:
            print(f"  ✗ {symbol:4} {bar_size:7} — Error reading {f.name}: {e}")
            all_ok = False

    print()
    if all_ok:
        print("  ✓ All 6 DataFrames cover the requested date range.")
    else:
        print("  ✗ Some data is missing or out of range.")
        print(f"\n  To re-download: python build_parquet_data.py --start {start} --end {end}")

    return all_ok


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Inspect backtest parquet cache")
    parser.add_argument("file",    nargs="?", help="Specific parquet filename (optional)")
    parser.add_argument("--head",  type=int, default=5, help="Rows to show (default: 5)")
    parser.add_argument("--check-range", nargs=2, metavar=("START", "END"),
                        help="Check date coverage for a backtest range")
    args = parser.parse_args()

    print(f"\n{'='*72}")
    print(f"  PARQUET INSPECTOR — {DATA_DIR}")
    print(f"{'='*72}")

    if args.check_range:
        check_range_coverage(args.check_range[0], args.check_range[1])
        return

    if args.file:
        target = DATA_DIR / args.file
        if not target.exists():
            print(f"  File not found: {target}")
            sys.exit(1)
        files = [target]
    else:
        files = sorted(DATA_DIR.glob("*.parquet"))
        if not files:
            print(f"\n  No parquet files found in {DATA_DIR}")
            print("  Run: python build_parquet_data.py --start YYYY-MM-DD")
            return

    ok_count = 0
    for f in files:
        s = inspect_file(f, head=args.head)
        print_summary(s)
        if s["ok"]:
            ok_count += 1

    print(f"\n  {'─'*40}")
    print(f"  {ok_count}/{len(files)} files OK")

    if args.file is None and args.head > 0:
        # Show sample rows for the first file
        first = files[0]
        df = pl.read_parquet(first)
        print(f"\n  Sample rows from {first.name}:")
        print(df.head(args.head))


if __name__ == "__main__":
    main()
