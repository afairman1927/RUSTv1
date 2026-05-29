#!/usr/bin/env python3
"""
build_parquet_data.py -- Backtest Data Builder
===============================================

Downloads VIX, VX (futures), and SPX historical data from IB Gateway and
saves them as Parquet files for the backtester.

IB HARD LIMITS (facts, not warnings):
  1 min  bars -> IB keeps only ~55 days of history. Full stop. No workaround.
  5 mins bars -> IB keeps ~6 months of history.

Strategy for 1-min data:
  - Each run fetches the most recent 55 days. That is all IB has.
  - Use --append to merge new bars into an existing parquet, building a
    growing archive over time (run weekly/monthly to keep it fresh).
  - For deep 1-min history beyond 55 days, use databento_adapter.py.

Data saved to: athena_protocol/data/backtest_data/
File naming  : {symbol}_{bar_size}_{actual_start}_to_{actual_end}.parquet
               (reflects ACTUAL data range, not requested range)

Usage
-----
  # Download (55-day 1-min window + up to 180-day 5-min)
  python build_parquet_data.py

  # 5-min only with a specific start date
  python build_parquet_data.py --start 2026-01-01 --bar-sizes 5mins

  # Append latest bars into existing parquet (run this weekly)
  python build_parquet_data.py --append

  # Show what is cached
  python build_parquet_data.py --inventory

  # Validate cached files
  python build_parquet_data.py --validate

  # Force re-download
  python build_parquet_data.py --force

Requires
--------
  pip install polars ib-insync python-dotenv click
"""

import asyncio
import json
import os
import sys
from datetime import datetime, date
from pathlib import Path
from typing import Optional

import click
import polars as pl
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Paths & config
# ---------------------------------------------------------------------------

DATA_DIR = Path(__file__).parent.parent / "data" / "backtest_data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

MANIFEST_FILE = DATA_DIR / "manifest.json"

IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = int(os.getenv("BACKTEST_IB_CLIENT_ID", "200"))

# IB hard limits -- cannot be worked around by chunking
IB_1MIN_MAX_DAYS = 55   # IB purges 1-min history after ~60 days; 55 = safe margin
IB_5MIN_MAX_DAYS = 180  # ~6 months

REQUIRED_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume"]
SYMBOLS = ["VIX", "SPX"]  # VX futures excluded — account not approved for futures


# ---------------------------------------------------------------------------
# Manifest helpers
# ---------------------------------------------------------------------------

def _load_manifest() -> dict:
    if MANIFEST_FILE.exists():
        with open(MANIFEST_FILE) as f:
            return json.load(f)
    return {}


def _save_manifest(m: dict):
    with open(MANIFEST_FILE, "w") as f:
        json.dump(m, f, indent=2)


def _mkey(symbol: str, bar_size: str) -> str:
    return f"{symbol}_{bar_size.replace(' ', '_')}"


def _fname(symbol: str, bar_size: str, ts_min: date, ts_max: date) -> str:
    """Filename encodes ACTUAL data range, not requested range."""
    s = ts_min.strftime("%Y_%m_%d")
    e = ts_max.strftime("%Y_%m_%d")
    b = bar_size.replace(" ", "_")
    return f"{symbol.lower()}_{b}_{s}_to_{e}.parquet"


def _find_latest(symbol: str, bar_size: str) -> Optional[Path]:
    pat = f"{symbol.lower()}_{bar_size.replace(' ', '_')}*.parquet"
    files = sorted(DATA_DIR.glob(pat), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


# ---------------------------------------------------------------------------
# Schema enforcement
# ---------------------------------------------------------------------------

def enforce_schema(df: pl.DataFrame) -> pl.DataFrame:
    """Normalise to: timestamp[us,UTC], open/high/low/close f64, volume i64."""
    ts_dtype = df["timestamp"].dtype

    if isinstance(ts_dtype, pl.Datetime):
        tz = ts_dtype.time_zone
        if tz is None:
            df = df.with_columns(
                pl.col("timestamp")
                  .dt.replace_time_zone("America/New_York")
                  .dt.convert_time_zone("UTC")
                  .dt.cast_time_unit("us")
            )
        elif tz != "UTC":
            df = df.with_columns(
                pl.col("timestamp")
                  .dt.convert_time_zone("UTC")
                  .dt.cast_time_unit("us")
            )
        else:
            df = df.with_columns(pl.col("timestamp").dt.cast_time_unit("us"))
    elif ts_dtype == pl.Utf8:
        df = df.with_columns(
            pl.col("timestamp")
              .str.to_datetime(time_zone="America/New_York")
              .dt.convert_time_zone("UTC")
              .dt.cast_time_unit("us")
        )

    for col in ("open", "high", "low", "close"):
        if col in df.columns:
            df = df.with_columns(pl.col(col).cast(pl.Float64))
        else:
            df = df.with_columns(pl.lit(None).cast(pl.Float64).alias(col))

    if "volume" in df.columns:
        df = df.with_columns(pl.col("volume").cast(pl.Int64))
    else:
        df = df.with_columns(pl.lit(0).cast(pl.Int64).alias("volume"))

    return df.select(REQUIRED_COLUMNS).sort("timestamp")


# ---------------------------------------------------------------------------
# IB fetching
# ---------------------------------------------------------------------------

async def _connect(client_id: int):
    from ib_insync import IB, util
    util.patchAsyncio()
    ib = IB()
    click.echo(f"    Connecting {IB_HOST}:{IB_PORT} (clientId={client_id})...")
    await ib.connectAsync(IB_HOST, IB_PORT, clientId=client_id, timeout=15)
    return ib


def _bars_to_df(bars) -> pl.DataFrame:
    return pl.DataFrame({
        "timestamp": [b.date for b in bars],
        "open":      [float(b.open)   for b in bars],
        "high":      [float(b.high)   for b in bars],
        "low":       [float(b.low)    for b in bars],
        "close":     [float(b.close)  for b in bars],
        "volume":    [int(b.volume)   for b in bars],
    })


async def _fetch_index(ib, symbol: str, bar_size: str, duration: str) -> Optional[pl.DataFrame]:
    from ib_insync import Index
    contract  = Index(symbol, exchange="CBOE")
    qualified = await ib.qualifyContractsAsync(contract)
    if not qualified:
        click.echo(f"    Could not qualify {symbol}")
        return None
    bars = await ib.reqHistoricalDataAsync(
        qualified[0], endDateTime="", durationStr=duration,
        barSizeSetting=bar_size, whatToShow="TRADES", useRTH=False,
    )
    if not bars:
        click.echo(f"    No bars returned for {symbol}")
        return None
    click.echo(f"    {symbol}: {len(bars)} bars received")
    return _bars_to_df(bars)


async def _fetch_vx(ib, bar_size: str, duration: str) -> Optional[pl.DataFrame]:
    """Front-month VX futures; synthesises from VIX+5% if unavailable."""
    from ib_insync import Future
    try:
        contract = Future(symbol="VX", exchange="CFE", currency="USD")
        details  = await ib.reqContractDetailsAsync(contract)
        today    = date.today().strftime("%Y%m%d")
        live = sorted(
            [d for d in details if d.contract.lastTradeDateOrContractMonth >= today],
            key=lambda d: d.contract.lastTradeDateOrContractMonth,
        )
        if live:
            front = live[0].contract
            click.echo(f"    VX front-month: {front.lastTradeDateOrContractMonth}")
            bars = await ib.reqHistoricalDataAsync(
                front, endDateTime="", durationStr=duration,
                barSizeSetting=bar_size, whatToShow="TRADES", useRTH=False,
            )
            if bars:
                click.echo(f"    VX: {len(bars)} bars received")
                return _bars_to_df(bars)
    except Exception as exc:
        click.echo(f"    VX direct fetch failed: {exc}")

    click.echo("    Falling back to VIX spot +5% contango for VX")
    vix_cache = _find_latest("VIX", bar_size)
    if vix_cache:
        vix_df = pl.read_parquet(vix_cache)
        return vix_df.with_columns([
            (pl.col("open")  * 1.05).alias("open"),
            (pl.col("high")  * 1.05).alias("high"),
            (pl.col("low")   * 1.05).alias("low"),
            (pl.col("close") * 1.05).alias("close"),
        ])
    return None


async def _fetch_one(symbol: str, bar_size: str, duration: str,
                     client_id: int) -> tuple:
    ib = await _connect(client_id)
    try:
        if symbol == "VX":
            df = await _fetch_vx(ib, bar_size, duration)
        else:
            df = await _fetch_index(ib, symbol, bar_size, duration)
    finally:
        ib.disconnect()
    if df is not None:
        df = enforce_schema(df)
    return df, client_id + 1


# ---------------------------------------------------------------------------
# Save / append
# ---------------------------------------------------------------------------

def _save(df: pl.DataFrame, symbol: str, bar_size: str, manifest: dict) -> Path:
    """Write parquet; remove any stale file for same symbol+bar_size first."""
    ts_min = df["timestamp"].min().date()
    ts_max = df["timestamp"].max().date()
    filename = _fname(symbol, bar_size, ts_min, ts_max)
    out = DATA_DIR / filename

    old = _find_latest(symbol, bar_size)
    if old and old != out:
        old.unlink()
        click.echo(f"    Removed stale: {old.name}")

    df.write_parquet(out)
    manifest[_mkey(symbol, bar_size)] = {
        "symbol": symbol, "bar_size": bar_size,
        "rows": len(df),
        "downloaded": datetime.now().isoformat(),
        "filename": filename,
        "ts_min": str(df["timestamp"].min()),
        "ts_max": str(df["timestamp"].max()),
    }
    click.echo(f"    Saved {len(df):,} rows -> {filename}")
    return out


def _append(new_df: pl.DataFrame, symbol: str, bar_size: str, manifest: dict) -> Path:
    """Merge new bars into existing parquet. Deduplicates on timestamp."""
    existing_path = _find_latest(symbol, bar_size)
    if existing_path:
        old_df   = pl.read_parquet(existing_path)
        combined = (
            pl.concat([old_df, new_df])
              .unique(subset=["timestamp"])
              .sort("timestamp")
        )
        existing_path.unlink()
        click.echo(f"    Merged {len(new_df):,} new + {len(old_df):,} existing = {len(combined):,} total")
    else:
        combined = new_df
        click.echo(f"    No existing file -- starting fresh with {len(combined):,} rows")
    return _save(combined, symbol, bar_size, manifest)


# ---------------------------------------------------------------------------
# Main download loop
# ---------------------------------------------------------------------------

async def run_download(bar_sizes: list, force: bool, do_append: bool,
                       five_min_days: int):
    manifest  = _load_manifest()
    client_id = IB_CLIENT_ID

    for bar_size in bar_sizes:
        # Both bar sizes use the 1-min window so ranges stay aligned.
        # A wider 5-min window would create entries with no 1-min exit data.
        duration    = f"{IB_1MIN_MAX_DAYS} D"
        window_days = IB_1MIN_MAX_DAYS

        click.echo(f"\n{'-'*64}")
        click.echo(f"  {bar_size}  |  fetching last {window_days} days from IB")
        click.echo(f"{'-'*64}")

        for symbol in SYMBOLS:
            click.echo(f"\n  [{symbol}]")

            if not force and not do_append:
                existing = _find_latest(symbol, bar_size)
                if existing:
                    click.echo(f"    Cached: {existing.name}")
                    click.echo(f"    (use --force to re-download, --append to extend)")
                    continue

            df, client_id = await _fetch_one(symbol, bar_size, duration, client_id)
            if df is None:
                click.echo(f"    FAILED -- skipping {symbol} {bar_size}")
                continue

            if do_append:
                _append(df, symbol, bar_size, manifest)
            else:
                _save(df, symbol, bar_size, manifest)

    _save_manifest(manifest)
    click.echo(f"\n  Manifest updated -> {MANIFEST_FILE}")


# ---------------------------------------------------------------------------
# Inventory & validation
# ---------------------------------------------------------------------------

def show_inventory():
    files    = sorted(DATA_DIR.glob("*.parquet"))
    manifest = _load_manifest()

    click.echo(f"\n{'='*72}")
    click.echo(f"  PARQUET CACHE  {DATA_DIR}")
    click.echo(f"{'='*72}")

    if not files:
        click.echo("  (empty)  Run: python build_parquet_data.py")
        return

    click.echo(f"  {'FILE':<52} {'ROWS':>7}  DATA RANGE")
    click.echo(f"  {'-'*52} {'-'*7}  {'-'*28}")
    total_bytes = 0
    for f in files:
        total_bytes += f.stat().st_size
        key = next((k for k, v in manifest.items() if v.get("filename") == f.name), None)
        rows  = manifest[key]["rows"]  if key else "?"
        tmin  = (manifest[key].get("ts_min", "")[:10]) if key else "?"
        tmax  = (manifest[key].get("ts_max", "")[:10]) if key else "?"
        dr    = f"{tmin} -> {tmax}" if tmin != "?" else "unknown"
        click.echo(f"  {f.name:<52} {str(rows):>7}  {dr}")
    click.echo(f"\n  {len(files)} files, {total_bytes/1_048_576:.1f} MB")


def validate_parquets() -> bool:
    files = sorted(DATA_DIR.glob("*.parquet"))
    click.echo(f"\n{'='*72}")
    click.echo(f"  VALIDATE  {DATA_DIR}")
    click.echo(f"{'='*72}\n")
    if not files:
        click.echo("  No files to validate.")
        return True

    all_ok = True
    for f in files:
        errors, warnings = [], []
        click.echo(f"  {f.name}")
        try:
            df = pl.read_parquet(f)
        except Exception as exc:
            click.echo(f"    Cannot read: {exc}\n")
            all_ok = False
            continue

        missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
        if missing:
            errors.append(f"Missing columns: {missing}")
        elif len(df) == 0:
            errors.append("Empty (0 rows)")
        else:
            ts_dtype = df["timestamp"].dtype
            if not isinstance(ts_dtype, pl.Datetime):
                errors.append(f"timestamp dtype {ts_dtype} != Datetime")
            else:
                if ts_dtype.time_zone != "UTC":
                    errors.append(f"timezone {ts_dtype.time_zone!r} != UTC")
                if (df["timestamp"].diff().drop_nulls() < 0).any():
                    errors.append("Timestamps not monotonically increasing")

            bad_hl = (df["high"] < df["low"]).sum()
            if bad_hl:
                errors.append(f"{bad_hl} bars where high < low")
            neg = (df["close"] <= 0).sum()
            if neg:
                errors.append(f"{neg} bars with close <= 0")

            for col in REQUIRED_COLUMNS:
                n = df[col].null_count()
                if n:
                    pct = n / len(df) * 100
                    (errors if pct > 5 else warnings).append(
                        f"{col}: {n} nulls ({pct:.1f}%)"
                    )

            exp = 1 if "1_min" in f.name else (5 if "5_mins" in f.name else None)
            if exp:
                gaps = (df["timestamp"].diff().drop_nulls().dt.total_minutes() > exp * 10).sum()
                if gaps:
                    warnings.append(f"{gaps} gaps >{exp*10} min (weekends/holidays expected)")

        click.echo(f"    rows : {len(df):,}")
        if len(df):
            click.echo(f"    range: {df['timestamp'].min()} -> {df['timestamp'].max()}")
        for e in errors:
            click.echo(f"    X {e}")
        for w in warnings:
            click.echo(f"    ! {w}")
        if not errors and not warnings:
            click.echo("    OK")
        click.echo()
        if errors:
            all_ok = False

    click.echo("All valid" if all_ok else "Errors found -- see above")
    return all_ok


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

@click.command()
@click.option("--start",     default=None,
              help="Start date for 5-min bars (YYYY-MM-DD). Ignored for 1-min (IB hard limit).")
@click.option("--end",       default=None,
              help="End date YYYY-MM-DD (default: today)")
@click.option("--bar-sizes", default="all",
              type=click.Choice(["1min", "5mins", "all"]), show_default=True,
              help="Which bar granularity to download")
@click.option("--append",    is_flag=True,
              help="Fetch latest window and merge into existing parquet (run weekly)")
@click.option("--force",     is_flag=True,
              help="Re-download and overwrite existing cache")
@click.option("--inventory", is_flag=True,
              help="Show cached files and exit")
@click.option("--validate",  is_flag=True,
              help="Validate cached files and exit")
def main(start, end, bar_sizes, append, force, inventory, validate):
    """
    Download VIX / VX / SPX bars from IB Gateway -> Parquet.

    \b
    IB hard limits (cannot be worked around by chunking):
      1-min bars : last 55 days ONLY -- IB does not store older 1-min data
      5-min bars : last 6 months

    To build a longer 1-min archive: run --append weekly.
    For deep 1-min history: use databento_adapter.py.
    """
    click.echo(f"\n{'='*72}")
    click.echo(f"  BACKTEST DATA BUILDER  --  {DATA_DIR}")
    click.echo(f"{'='*72}")

    if inventory:
        show_inventory()
        return

    if validate:
        sys.exit(0 if validate_parquets() else 1)

    end_date = (
        datetime.strptime(end, "%Y-%m-%d").date() if end else date.today()
    )

    sizes = {
        "all":   ["5 mins", "1 min"],
        "5mins": ["5 mins"],
        "1min":  ["1 min"],
    }[bar_sizes]

    # Compute effective 5-min window
    five_min_days = IB_5MIN_MAX_DAYS
    if start and "5 mins" in sizes:
        start_date    = datetime.strptime(start, "%Y-%m-%d").date()
        requested     = (end_date - start_date).days
        five_min_days = min(requested, IB_5MIN_MAX_DAYS)

    click.echo(f"\n  End date  : {end_date}")
    click.echo(f"  Bar sizes : {sizes}")
    click.echo(f"  Mode      : {'append' if append else ('force' if force else 'normal (skip if cached)')}")

    if "1 min" in sizes:
        click.echo(f"\n  NOTE: 1-min -- IB hard limit = last {IB_1MIN_MAX_DAYS} days.")
        click.echo(f"        That is ALL IB has. Use --append weekly to grow the archive.")
    if "5 mins" in sizes:
        click.echo(f"  NOTE: 5-min -- fetching last {five_min_days} days.")

    asyncio.run(run_download(sizes, force, append, five_min_days))
    click.echo()
    show_inventory()
    click.echo("\n  Done. Run --validate to check data quality.\n")


if __name__ == "__main__":
    main()
