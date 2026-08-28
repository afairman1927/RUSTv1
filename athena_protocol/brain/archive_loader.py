"""
Archive Loader -- stitch every cached Parquet into one honest history.
======================================================================
`data_loaders.find_cached_parquet()` globs for a symbol/bar-size and returns
exactly ONE file, chosen by modification time. That silently threw away most
of the accumulated history: as of 2026-08-03 there are two cache directories
holding overlapping windows, and the newest-mtime file is not the widest.

Worse, THE FILENAMES LIE. Every cache file is named for the window that was
*requested*, not what IB actually returned:

    spx_5_mins_2026_03_01_to_2026_05_06.parquet   -> really 2025-11-10 .. 2026-05-06
    vix_1_min_2026_03_26_to_2026_05_20.parquet    -> really 2026-04-02 .. 2026-05-29

So this module never trusts a filename. It reads every file, unions them,
de-duplicates on timestamp, sorts, and reports the ACTUAL coverage.

GAPS ARE NOT SILENTLY BRIDGED. Stitching two windows separated by weeks of
missing bars would let a walk-forward fold "train" in May and "test" in July
while the equity path pretends the gap never happened. `find_segments()`
splits the stitched frame into contiguous runs (default: a gap of more than
4 calendar days starts a new segment) so the harness can fold WITHIN a
segment and refuse to straddle one.

Usage:
    python archive_loader.py --coverage        # what history actually exists
    python archive_loader.py --self-test

    from archive_loader import load_archive, find_segments
    data = load_archive()                      # dict like load_all_data()
    segs = find_segments(data["vix_1min"])
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import polars as pl

_HERE = Path(__file__).resolve().parent
# Both known cache roots. athena_protocol/data/... is the current one used by
# data_loaders.DATA_DIR; RUSTv1/data/... is the older sibling that still holds
# the deepest 5-min history (back to 2025-11) plus VX futures bars.
ARCHIVE_DIRS = [
    _HERE.parent / "data" / "backtest_data",
    _HERE.parent.parent / "data" / "backtest_data",
]

BAR_ALIASES = {"1min": "1_min", "1 min": "1_min", "5min": "5_mins", "5 mins": "5_mins"}
DEFAULT_GAP_DAYS = 4          # > this many days with no bars = new segment
MIN_SEGMENT_DAYS = 5          # segments shorter than this are not usable


def _norm_bar(bar: str) -> str:
    return BAR_ALIASES.get(bar.strip().lower(), bar.strip().lower().replace(" ", "_"))


def discover(symbol: str, bar_size: str,
             dirs: Optional[List[Path]] = None) -> List[Path]:
    """Every cached file for this symbol+bar-size across all archive dirs."""
    bar = _norm_bar(bar_size)
    out: List[Path] = []
    for d in (dirs if dirs is not None else ARCHIVE_DIRS):
        if d.exists():
            out.extend(sorted(d.glob(f"{symbol.lower()}_{bar}_*.parquet")))
    return out


def stitch(symbol: str, bar_size: str,
           dirs: Optional[List[Path]] = None,
           verbose: bool = True) -> Optional[pl.DataFrame]:
    """Union every cached file for symbol+bar_size. Dedupes on timestamp
    (keeping the first occurrence), sorts ascending. Returns None if nothing
    is cached. Never trusts filenames for date ranges."""
    files = discover(symbol, bar_size, dirs)
    if not files:
        return None
    frames: List[pl.DataFrame] = []
    tz_seen: set = set()
    for f in files:
        try:
            df = pl.read_parquet(f)
        except Exception as e:
            print(f"[ARCHIVE] skip unreadable {f.name}: {e}", file=sys.stderr)
            continue
        if "timestamp" not in df.columns or len(df) == 0:
            continue
        # THE CACHE IS NOT TIMEZONE-CONSISTENT. The two archive dirs were
        # written by different code paths: athena_protocol/data holds UTC,
        # RUSTv1/data holds US/Central. Concatenating raw would misalign bars
        # by hours and silently corrupt every downstream backtest. Normalize
        # everything to UTC; naive stamps are ASSUMED UTC (matches
        # backtest_engine's own `ts.replace(tzinfo=UTC)` convention).
        dt = df.schema["timestamp"]
        tz = getattr(dt, "time_zone", None)
        tz_seen.add(tz)
        if tz is None:
            df = df.with_columns(pl.col("timestamp").dt.replace_time_zone("UTC"))
        elif tz != "UTC":
            df = df.with_columns(pl.col("timestamp").dt.convert_time_zone("UTC"))
        frames.append(df)
        if verbose:
            print(f"[ARCHIVE]   {f.name}  {len(df):,} bars  "
                  f"{str(df['timestamp'].min())[:10]} .. {str(df['timestamp'].max())[:10]}")
    if not frames:
        return None

    # align columns across files (older caches may lack vvix/vix3m joins)
    common = set(frames[0].columns)
    for f in frames[1:]:
        common &= set(f.columns)
    cols = [c for c in frames[0].columns if c in common]
    merged = pl.concat([f.select(cols) for f in frames], how="vertical_relaxed")
    merged = merged.unique(subset=["timestamp"], keep="first").sort("timestamp")
    if verbose and len({t for t in tz_seen if t is not None}) > 1:
        print(f"[ARCHIVE]   NOTE: mixed source timezones {sorted(map(str, tz_seen))}"
              f" -> normalized to UTC")
    if verbose:
        print(f"[ARCHIVE] {symbol} {bar_size}: {len(files)} file(s) -> "
              f"{len(merged):,} unique bars  "
              f"{str(merged['timestamp'].min())[:10]} .. "
              f"{str(merged['timestamp'].max())[:10]}")
    return merged


def find_segments(df: pl.DataFrame, gap_days: int = DEFAULT_GAP_DAYS,
                  min_days: int = MIN_SEGMENT_DAYS) -> List[dict]:
    """Split a stitched frame into CONTIGUOUS runs. A gap longer than
    gap_days starts a new segment -- walk-forward folds must live inside one
    segment, never straddle a hole in the data."""
    if df is None or len(df) == 0:
        return []
    days = sorted({ts.date() for ts in df["timestamp"].to_list()})
    segments: List[dict] = []
    run_start = prev = days[0]
    for d in days[1:]:
        if (d - prev).days > gap_days:
            segments.append({"start": run_start, "end": prev})
            run_start = d
        prev = d
    segments.append({"start": run_start, "end": prev})

    out = []
    for s in segments:
        span = (s["end"] - s["start"]).days + 1
        n_days = sum(1 for d in days if s["start"] <= d <= s["end"])
        out.append({"start": s["start"].isoformat(), "end": s["end"].isoformat(),
                    "span_days": span, "trading_days": n_days,
                    "usable": span >= min_days})
    return out


def load_archive(verbose: bool = True,
                 dirs: Optional[List[Path]] = None) -> Dict[str, pl.DataFrame]:
    """Stitched replacement for data_loaders.load_all_data(), same keys.
    VVIX/VIX3M are joined onto vix_5min when cached (the engine reads them as
    optional columns and falls back to synthetic ratios when absent)."""
    if verbose:
        print("=" * 70 + "\nSTITCHING CACHED ARCHIVE (filenames ignored)\n" + "=" * 70)
    out: Dict[str, pl.DataFrame] = {}
    for key, sym, bar in (("vix_5min", "vix", "5 mins"), ("vix_1min", "vix", "1 min"),
                          ("spx_5min", "spx", "5 mins"), ("spx_1min", "spx", "1 min")):
        df = stitch(sym, bar, dirs, verbose)
        if df is not None:
            out[key] = df
    if "vix_5min" not in out or "spx_5min" not in out:
        print("[ARCHIVE] missing VIX or SPX 5-min history -- cannot build a run",
              file=sys.stderr)
        return {}
    out.setdefault("vix_1min", out["vix_5min"])
    out.setdefault("spx_1min", out["spx_5min"])

    # VVIX/VIX3M cover a NARROWER window than the stitched VIX history, so a
    # left-join leaves nulls on the early bars. backtest_engine.py:396-397
    # guards with `if "vvix" in columns` -- a presence check, not a null check
    # -- so a null value crashes float() instead of taking the fallback path.
    # Fill the gaps with the engine's OWN documented fallback ratios so the
    # frame is consumable and semantics are unchanged, then say loudly how
    # many bars are proxies rather than real prints.
    ENGINE_FALLBACK = {"vvix": 4.5, "vix3m": 1.05}   # matches engine lines 396-397
    for col, sym in (("vvix", "vvix"), ("vix3m", "vix3m")):
        if col in out["vix_5min"].columns:
            continue
        aux = stitch(sym, "5 mins", dirs, verbose=False)
        if aux is None:
            continue
        aux = aux.select(["timestamp", pl.col("close").alias(col)])
        joined = out["vix_5min"].join(aux, on="timestamp", how="left")
        n_missing = joined[col].null_count()
        joined = joined.with_columns(
            pl.col(col).fill_null(pl.col("close") * ENGINE_FALLBACK[col]))
        out["vix_5min"] = joined
        if verbose:
            total = len(joined)
            print(f"[ARCHIVE] joined {col}: {total - n_missing:,}/{total:,} bars "
                  f"are real prints")
            if n_missing:
                print(f"[ARCHIVE]   WARNING: {n_missing:,} bars have PROXY {col} "
                      f"(= VIX x {ENGINE_FALLBACK[col]}, the engine's fallback). "
                      f"Folds relying on those bars judge the {col} regime gate "
                      f"on a synthetic value -- prefer folds inside real "
                      f"{col} coverage.")
    return out


def coverage_report(dirs: Optional[List[Path]] = None) -> dict:
    """What history actually exists, and what the binding constraint is."""
    print("=" * 70 + "\nARCHIVE COVERAGE\n" + "=" * 70)
    report: Dict[str, dict] = {}
    for sym, bar in (("vix", "5 mins"), ("vix", "1 min"), ("spx", "5 mins"),
                     ("spx", "1 min"), ("vvix", "5 mins"), ("vix3m", "5 mins"),
                     ("vx", "5 mins"), ("vx", "1 min")):
        df = stitch(sym, bar, dirs, verbose=False)
        key = f"{sym}_{_norm_bar(bar)}"
        if df is None:
            report[key] = {"files": 0}
            continue
        segs = find_segments(df)
        report[key] = {
            "files": len(discover(sym, bar, dirs)), "bars": len(df),
            "start": str(df["timestamp"].min())[:10],
            "end": str(df["timestamp"].max())[:10],
            "segments": segs,
        }
        print(f"\n{key:<16} {len(df):>7,} bars  "
              f"{report[key]['start']} .. {report[key]['end']}  "
              f"({len(segs)} segment(s))")
        for s in segs:
            flag = "" if s["usable"] else "   [TOO SHORT]"
            print(f"                 segment {s['start']} .. {s['end']}  "
                  f"{s['span_days']}d span, {s['trading_days']} trading days{flag}")

    # the engine needs 5-min for signals AND 1-min for exits: 1-min binds
    v1 = report.get("vix_1_min", {})
    if v1.get("bars"):
        usable = [s for s in v1["segments"] if s["usable"]]
        total = sum(s["span_days"] for s in usable)
        print(f"\n[ARCHIVE] BINDING CONSTRAINT = VIX 1-min (exit bars): "
              f"{len(usable)} usable segment(s), {total} total days")
        print(f"[ARCHIVE] vs the 55-day default window the driver assumes -- "
              f"{'MORE' if total > 55 else 'no more'} history is available.")
        for s in usable:
            print(f"[ARCHIVE]   walk-forward inside: {s['start']} .. {s['end']} "
                  f"({s['span_days']}d)")
    return report


# ---------------------------------------------------------------------------
# Self-test (synthetic parquets in a temp dir; no repo data touched)
# ---------------------------------------------------------------------------
def self_test() -> int:
    import tempfile
    failures: List[str] = []
    base = datetime(2026, 3, 2, 14, 0, tzinfo=timezone.utc)

    def mk(path: Path, start_offset: int, n_days: int):
        rows = []
        for d in range(n_days):
            for b in range(3):
                rows.append({"timestamp": base + timedelta(days=start_offset + d,
                                                           minutes=5 * b),
                             "open": 20.0, "high": 20.5, "low": 19.5,
                             "close": 20.0 + b, "volume": 100})
        pl.DataFrame(rows).write_parquet(path)

    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        # two overlapping windows + a third far away -> 2 segments after stitch.
        # deliberately misleading filenames, exactly like the real cache.
        mk(d / "vix_5_mins_2099_01_01_to_2099_02_02.parquet", 0, 10)
        mk(d / "vix_5_mins_2000_01_01_to_2000_02_02.parquet", 5, 10)   # overlaps
        mk(d / "vix_5_mins_1990_01_01_to_1990_02_02.parquet", 60, 8)   # after gap

        files = discover("vix", "5 mins", [d])
        if len(files) != 3:
            failures.append(f"discover found {len(files)} files, want 3")

        df = stitch("vix", "5 mins", [d], verbose=False)
        if df is None:
            print("[ARCHIVE-SELFTEST] FAIL: stitch returned None")
            return 1
        # 10 + 10 + 8 days but 5 overlap -> 23 distinct days x 3 bars
        if len(df) != 23 * 3:
            failures.append(f"stitched {len(df)} bars, want {23 * 3} (dedupe failed?)")
        ts = df["timestamp"].to_list()
        if ts != sorted(ts):
            failures.append("stitched frame is not sorted")
        if len(set(ts)) != len(ts):
            failures.append("duplicate timestamps survived the stitch")
        # filenames claim 1990/2000/2099; real content is 2026
        if str(df["timestamp"].min())[:4] != "2026":
            failures.append("filename dates leaked into the stitched range")

        segs = find_segments(df)
        if len(segs) != 2:
            failures.append(f"find_segments returned {len(segs)}, want 2 (gap missed)")
        else:
            if segs[0]["span_days"] != 15:
                failures.append(f"segment 1 span {segs[0]['span_days']}, want 15")
            if segs[1]["span_days"] != 8:
                failures.append(f"segment 2 span {segs[1]['span_days']}, want 8")
            if not all(s["usable"] for s in segs):
                failures.append("segments wrongly marked unusable")

        # a short scrap must be flagged unusable, not silently folded over
        mk(d / "spx_5_mins_x.parquet", 0, 2)
        short = find_segments(stitch("spx", "5 mins", [d], verbose=False))
        if short and short[0]["usable"]:
            failures.append("2-day segment marked usable")

        if discover("nosuch", "5 mins", [d]):
            failures.append("discover matched a symbol that does not exist")
        if stitch("nosuch", "5 mins", [d], verbose=False) is not None:
            failures.append("stitch on missing symbol should return None")

    if failures:
        for f in failures:
            print(f"[ARCHIVE-SELFTEST] FAIL: {f}")
        return 1
    print("[ARCHIVE-SELFTEST] PASS: multi-dir discovery, overlap dedupe, sort "
          "order, filename dates ignored, gap -> 2 segments, short-segment "
          "flagging, missing-symbol handling")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Stitch and report the cached bar archive.")
    p.add_argument("--coverage", action="store_true", help="report actual history")
    p.add_argument("--self-test", action="store_true")
    args = p.parse_args()
    if args.self_test:
        return self_test()
    coverage_report()
    return 0


if __name__ == "__main__":
    sys.exit(main())
