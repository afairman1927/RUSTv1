"""
Data Loaders for Backtest Driver
=================================

Handles historical data fetching and caching for VIX/VX/SPX backtesting.

Strategy:
  1. Check for cached Parquet files (fast path, no API calls)
  2. If not cached, fetch from IBKR via ib_insync (one-time download)
  3. Save as Parquet for future use (reusable without API calls)
  4. Align all DataFrames by timestamp (handle mixed granularity)

Mixed Granularity:
  - 5-min bars: Generate signals (Bollinger bands, ATR)
  - 1-min bars: Evaluate exits (mean-reversion ticks, trailing stops)

Requires:
  - polars: Fast DataFrame processing (replaces pandas for performance)
  - ib_insync: IBKR API wrapper
  - Interactive Brokers Gateway running on localhost:4002
"""

import os
import asyncio
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional, Tuple, Dict
import json

import polars as pl
from dotenv import load_dotenv

load_dotenv()

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

IB_HOST = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = int(os.getenv("BACKTEST_IB_CLIENT_ID", "200"))

# Data directory for cached Parquets
DATA_DIR = Path(__file__).parent.parent.parent / "data" / "backtest_data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

MANIFEST_FILE = DATA_DIR / "manifest.json"


# ─────────────────────────────────────────────────────────────────────────────
# Cache Management
# ─────────────────────────────────────────────────────────────────────────────


def get_cache_filename(symbol: str, bar_size: str, start_date: str, end_date: str) -> str:
    """
    Generate cache filename for a symbol + bar size + date range.

    Example: vix_1min_2026_01_01_to_2026_05_06.parquet
    """
    start_clean = start_date.replace("-", "_")
    end_clean = end_date.replace("-", "_")
    bar_clean = bar_size.replace(" ", "_")
    return f"{symbol.lower()}_{bar_clean}_{start_clean}_to_{end_clean}.parquet"


def find_cached_parquet(symbol: str, bar_size: str) -> Optional[Path]:
    """
    Find the most recent cached Parquet for a symbol + bar size.

    Returns None if not found.
    """
    pattern = f"{symbol.lower()}_{bar_size.replace(' ', '_')}*.parquet"
    files = list(DATA_DIR.glob(pattern))
    if files:
        # Return the most recent file
        return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[0]
    return None


def load_cached_parquet(symbol: str, bar_size: str) -> Optional[pl.DataFrame]:
    """
    Load a Parquet file from cache if available.

    Args:
        symbol: 'VIX', 'VX', 'SPX'
        bar_size: '1 min', '5 mins', '1 day'

    Returns:
        Polars DataFrame if cache exists, else None.
    """
    cache_file = find_cached_parquet(symbol, bar_size)
    if cache_file:
        print(f"  [OK] Loaded {symbol} {bar_size} from cache: {cache_file.name}")
        return pl.read_parquet(cache_file)
    return None


def save_to_parquet(
    df: pl.DataFrame, symbol: str, bar_size: str, start_date: str, end_date: str
) -> Path:
    """
    Save DataFrame as Parquet file in cache directory.

    Args:
        df: Polars DataFrame to save
        symbol: 'VIX', 'VX', 'SPX'
        bar_size: '1 min', '5 mins'
        start_date, end_date: Date range (YYYY-MM-DD)

    Returns:
        Path to saved file
    """
    filename = get_cache_filename(symbol, bar_size, start_date, end_date)
    filepath = DATA_DIR / filename

    df.write_parquet(filepath)
    print(f"  [OK] Saved {symbol} {bar_size} to cache: {filename}")

    return filepath


def update_manifest(symbol: str, bar_size: str, start_date: str, end_date: str):
    """Update manifest.json with metadata about cached files."""
    manifest = {}
    if MANIFEST_FILE.exists():
        with open(MANIFEST_FILE, "r") as f:
            manifest = json.load(f)

    key = f"{symbol}_{bar_size.replace(' ', '_')}"
    manifest[key] = {
        "symbol": symbol,
        "bar_size": bar_size,
        "date_range": f"{start_date} to {end_date}",
        "downloaded": datetime.now().isoformat(),
        "filename": get_cache_filename(symbol, bar_size, start_date, end_date),
    }

    with open(MANIFEST_FILE, "w") as f:
        json.dump(manifest, f, indent=2)


# ─────────────────────────────────────────────────────────────────────────────
# IBKR Data Fetching
# ─────────────────────────────────────────────────────────────────────────────


async def fetch_historical_data(
    symbol: str,
    security_type: str,
    exchange: str,
    duration: str = "6 M",
    bar_size: str = "1 min",
) -> Optional[pl.DataFrame]:
    """
    Fetch historical data from IBKR via ib_insync.

    Args:
        symbol: Ticker or index symbol ('VIX', 'VX', 'SPX')
        security_type: 'IND' for indices, 'FUT' for futures
        exchange: 'CBOE' for VIX, 'CFE' for VX futures, 'CBOE' for SPX
        duration: Lookback period ('1 M', '6 M', '1 Y')
        bar_size: Bar granularity ('1 min', '5 mins', '1 day')

    Returns:
        Polars DataFrame with columns: timestamp, open, high, low, close, volume
        Returns None if fetch fails.
    """
    try:
        from ib_insync import IB, Index, Future, util

        util.patchAsyncio()

        print(f"  Connecting to IB Gateway {IB_HOST}:{IB_PORT}...")
        ib = IB()
        await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=10)

        # Construct contract
        if security_type == "IND":
            contract = Index(symbol, exchange=exchange)
        elif security_type == "FUT":
            contract = Future(symbol=symbol, exchange=exchange)
        else:
            raise ValueError(f"Unsupported security_type: {security_type}")

        # Qualify contract
        qualified = await ib.qualifyContractsAsync(contract)
        if not qualified:
            print(f"  [FAIL] Could not qualify contract: {symbol}")
            ib.disconnect()
            return None

        print(f"  Fetching {duration} of {bar_size} bars for {symbol}...")

        # Request historical data
        bars = await ib.reqHistoricalDataAsync(
            qualified[0],
            endDateTime="",
            durationStr=duration,
            barSizeSetting=bar_size,
            whatToShow="TRADES",
            useRTH=False,  # Include extended hours for VIX/VX (24/5)
        )

        ib.disconnect()

        if not bars:
            print(f"  [FAIL] No data returned for {symbol}")
            return None

        # Convert bars to Polars DataFrame
        data = {
            "timestamp": [b.date for b in bars],
            "open": [b.open for b in bars],
            "high": [b.high for b in bars],
            "low": [b.low for b in bars],
            "close": [b.close for b in bars],
            "volume": [b.volume for b in bars],
        }

        df = pl.DataFrame(data)
        print(f"  [OK] Received {len(df)} bars for {symbol}")

        return df

    except Exception as e:
        print(f"  [FAIL] Error fetching {symbol}: {e}")
        return None


async def fetch_vix_historical(
    start_date: str, end_date: str, bar_size: str = "1 min", use_cache: bool = True
) -> Optional[pl.DataFrame]:
    """
    Fetch or load VIX Index historical data.

    Args:
        start_date, end_date: Date range (YYYY-MM-DD)
        bar_size: '1 min', '5 mins', '1 day'
        use_cache: Check cache first if True

    Returns:
        Polars DataFrame with VIX spot data
    """
    if use_cache:
        cached = load_cached_parquet("VIX", bar_size)
        if cached is not None:
            return cached

    # IB limits 1-min data to ~30 days, 5-min to ~6 months
    duration = "2 M" if bar_size == "1 min" else "6 M"
    print(f"Fetching VIX {bar_size} bars ({duration})...")
    df = await fetch_historical_data("VIX", "IND", "CBOE", duration=duration, bar_size=bar_size)

    if df is not None:
        save_to_parquet(df, "VIX", bar_size, start_date, end_date)
        update_manifest("VIX", bar_size, start_date, end_date)

    return df


async def fetch_vx_future_historical(
    start_date: str, end_date: str, bar_size: str = "1 min", use_cache: bool = True
) -> Optional[pl.DataFrame]:
    """
    Fetch or load VX Futures (front-month) historical data.

    VX futures are hard to fetch generically via IB (no continuous contract).
    If VX fetch fails, synthesize from VIX spot data with a typical contango
    offset (~5% above spot), since VIX options price off VX-front.

    Args:
        start_date, end_date: Date range (YYYY-MM-DD)
        bar_size: '1 min', '5 mins', '1 day'
        use_cache: Check cache first if True

    Returns:
        Polars DataFrame with VX futures data
    """
    if use_cache:
        cached = load_cached_parquet("VX", bar_size)
        if cached is not None:
            return cached

    print(f"Fetching VX Futures {bar_size} bars...")

    # Try specific front-month contract first
    try:
        from ib_insync import IB, Future
        from datetime import date

        ib = IB()
        await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID + 1, timeout=10)

        # Try to find the front-month VX contract
        contract = Future(symbol="VX", exchange="CFE", currency="USD")
        details = await ib.reqContractDetailsAsync(contract)
        ib.disconnect()

        if details:
            today = date.today().strftime("%Y%m%d")
            live = sorted(
                [d for d in details if d.contract.lastTradeDateOrContractMonth >= today],
                key=lambda d: d.contract.lastTradeDateOrContractMonth,
            )
            if live:
                front_contract = live[0].contract
                print(f"  Found VX front-month: {front_contract.lastTradeDateOrContractMonth}")
                duration = "2 M" if bar_size == "1 min" else "6 M"
                df = await fetch_historical_data(
                    front_contract.symbol, "FUT", "CFE",
                    duration=duration, bar_size=bar_size
                )
                if df is not None:
                    save_to_parquet(df, "VX", bar_size, start_date, end_date)
                    update_manifest("VX", bar_size, start_date, end_date)
                    return df
    except Exception as e:
        print(f"  VX contract lookup failed: {e}")

    # Fallback: synthesize VX from VIX spot + contango offset
    print("  VX futures unavailable - synthesizing from VIX spot (contango +5%)")
    vix_cached = load_cached_parquet("VIX", bar_size)
    if vix_cached is not None:
        vx_synth = vix_cached.with_columns(
            (pl.col("close") * 1.05).alias("close"),
            (pl.col("open") * 1.05).alias("open"),
            (pl.col("high") * 1.05).alias("high"),
            (pl.col("low") * 1.05).alias("low"),
        )
        save_to_parquet(vx_synth, "VX", bar_size, start_date, end_date)
        update_manifest("VX", bar_size, start_date, end_date)
        print(f"  [OK] Synthesized {len(vx_synth)} VX bars from VIX spot")
        return vx_synth

    return None


async def fetch_spx_historical(
    start_date: str, end_date: str, bar_size: str = "1 min", use_cache: bool = True
) -> Optional[pl.DataFrame]:
    """
    Fetch or load SPX Index historical data (for ATR calculation).

    Args:
        start_date, end_date: Date range (YYYY-MM-DD)
        bar_size: '1 min', '5 mins', '1 day'
        use_cache: Check cache first if True

    Returns:
        Polars DataFrame with SPX OHLCV data
    """
    if use_cache:
        cached = load_cached_parquet("SPX", bar_size)
        if cached is not None:
            return cached

    duration = "2 M" if bar_size == "1 min" else "6 M"
    print(f"Fetching SPX {bar_size} bars ({duration})...")
    df = await fetch_historical_data("SPX", "IND", "CBOE", duration=duration, bar_size=bar_size)

    if df is not None:
        save_to_parquet(df, "SPX", bar_size, start_date, end_date)
        update_manifest("SPX", bar_size, start_date, end_date)

    return df


# ─────────────────────────────────────────────────────────────────────────────
# Data Alignment
# ─────────────────────────────────────────────────────────────────────────────


def align_dataframes(
    vix_df: pl.DataFrame, vx_df: pl.DataFrame, spx_df: pl.DataFrame
) -> Tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """
    Align VIX, VX, and SPX DataFrames by timestamp.

    Strategy:
      1. Forward-fill VIX/VX (they lag SPX slightly due to calculation)
      2. Use SPX timestamps as the reference index
      3. Ensure all DFs have matching row counts and sorted timestamps

    Args:
        vix_df, vx_df, spx_df: Polars DataFrames with 'timestamp' column

    Returns:
        Tuple of aligned DataFrames (vix, vx, spx) with same length and index
    """
    # Ensure timestamp columns are properly typed
    for df in [vix_df, vx_df, spx_df]:
        if df["timestamp"].dtype not in [pl.Datetime, pl.Date]:
            df = df.with_columns(
                pl.col("timestamp").cast(pl.Datetime(time_unit="us", time_zone=None))
            )

    # Use SPX as the reference (it's the most reliable)
    spx_ts = spx_df.select("timestamp").sort("timestamp")

    # Join VIX and VX to SPX timestamps (forward-fill strategy)
    vix_aligned = spx_ts.join_asof(
        vix_df.sort("timestamp"),
        left_on="timestamp",
        right_on="timestamp",
        strategy="forward",
    )

    vx_aligned = spx_ts.join_asof(
        vx_df.sort("timestamp"),
        left_on="timestamp",
        right_on="timestamp",
        strategy="forward",
    )

    spx_aligned = spx_df.sort("timestamp")

    return vix_aligned, vx_aligned, spx_aligned


# ─────────────────────────────────────────────────────────────────────────────
# Load Data (Main Entry Point)
# ─────────────────────────────────────────────────────────────────────────────


async def load_all_data(
    start_date: str, end_date: str, use_cache: bool = True
) -> Dict[str, pl.DataFrame]:
    """
    Load all required data (mixed granularity: 5-min and 1-min).

    Downloads once if not cached; reuses cached Parquets on subsequent calls.

    Args:
        start_date, end_date: Date range (YYYY-MM-DD)
        use_cache: Check cache first

    Returns:
        Dictionary with keys:
          'vix_5min', 'vix_1min', 'vx_5min', 'vx_1min', 'spx_5min', 'spx_1min'
    """
    print("\n" + "=" * 70)
    print("LOADING DATA")
    print("=" * 70)

    # Fetch 5-minute bars
    print("\n[5-minute bars]")
    vix_5min = await fetch_vix_historical(start_date, end_date, "5 mins", use_cache)
    vx_5min = await fetch_vx_future_historical(start_date, end_date, "5 mins", use_cache)
    spx_5min = await fetch_spx_historical(start_date, end_date, "5 mins", use_cache)

    # Check 5-min data is complete (required)
    five_min_data = [vix_5min, vx_5min, spx_5min]
    if any(d is None for d in five_min_data):
        missing = []
        for name, d in zip(["vix_5min", "vx_5min", "spx_5min"], five_min_data):
            if d is None:
                missing.append(name)
        print(f"\n[FAIL] Missing 5-min data: {', '.join(missing)}. Check IB Gateway connection.")
        return {}

    # Fetch 1-minute bars (optional - fall back to 5-min if unavailable)
    print("\n[1-minute bars]")
    vix_1min = await fetch_vix_historical(start_date, end_date, "1 min", use_cache)
    vx_1min = await fetch_vx_future_historical(start_date, end_date, "1 min", use_cache)
    spx_1min = await fetch_spx_historical(start_date, end_date, "1 min", use_cache)

    # Fall back to 5-min if 1-min unavailable
    if vix_1min is None:
        print("  VIX 1-min unavailable, using 5-min bars for exits")
        vix_1min = vix_5min
    if vx_1min is None:
        print("  VX 1-min unavailable, using 5-min bars for exits")
        vx_1min = vx_5min
    if spx_1min is None:
        print("  SPX 1-min unavailable, using 5-min bars for exits")
        spx_1min = spx_5min

    # Align data
    print("\n[Aligning data by timestamp]")
    vix_5min_a, vx_5min_a, spx_5min_a = align_dataframes(vix_5min, vx_5min, spx_5min)
    vix_1min_a, vx_1min_a, spx_1min_a = align_dataframes(vix_1min, vx_1min, spx_1min)

    print(
        f"  5-min bars: {len(vix_5min_a)} rows "
        f"(from {vix_5min_a['timestamp'].min()} to {vix_5min_a['timestamp'].max()})"
    )
    print(
        f"  1-min bars: {len(vix_1min_a)} rows "
        f"(from {vix_1min_a['timestamp'].min()} to {vix_1min_a['timestamp'].max()})"
    )

    return {
        "vix_5min": vix_5min_a,
        "vx_5min": vx_5min_a,
        "spx_5min": spx_5min_a,
        "vix_1min": vix_1min_a,
        "vx_1min": vx_1min_a,
        "spx_1min": spx_1min_a,
    }


if __name__ == "__main__":
    # Test data loading
    async def main():
        data = await load_all_data("2026-01-01", "2026-05-06", use_cache=True)
        if data:
            print("\n" + "=" * 70)
            print("Data loaded successfully!")
            print(f"Keys: {list(data.keys())}")
            for key, df in data.items():
                print(f"  {key}: {len(df)} rows")

    asyncio.run(main())
