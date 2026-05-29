"""
Data Loaders for Backtest Driver
=================================

Handles historical data fetching and caching for VIX/SPX backtesting.

Instruments:
  - VIX Index (CBOE) — spot price, whatToShow=TRADES
  - SPX Index (CBOE) — spot price for ATR/Chandelier, whatToShow=TRADES
  - NO VX futures — account not approved for futures; VIX options price off VIX spot

Strategy:
  1. Check for cached Parquet files (fast path, no API calls)
  2. If not cached, fetch from IBKR via ib_insync (one-time download)
  3. Save as Parquet for future use
  4. Both 5-min and 1-min use the same 55-day window (IB hard limit)

Mixed Granularity:
  - 5-min bars: Generate entry signals (Bollinger bands, ATR)
  - 1-min bars: Evaluate exits (mean-reversion ticks, trailing stops)

Synthetic mode (--synthetic):
  Run without IB Gateway using procedurally generated VIX/SPX data.
  Useful for smoke-testing backtest logic.
"""

import math
import os
import asyncio
import random
from pathlib import Path
from datetime import datetime, timedelta, timezone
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

# IB hard limit for 1-min history. Use same window for 5-min so ranges align.
# Wider windows cause entries with no 1-min exit data → fabricated P&L.
IB_1MIN_MAX_DAYS = 55

DATA_DIR = Path(__file__).parent.parent / "data" / "backtest_data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

MANIFEST_FILE = DATA_DIR / "manifest.json"

UTC = timezone.utc


# ─────────────────────────────────────────────────────────────────────────────
# Cache Management
# ─────────────────────────────────────────────────────────────────────────────


def get_cache_filename(symbol: str, bar_size: str, start_date: str, end_date: str) -> str:
    start_clean = start_date.replace("-", "_")
    end_clean = end_date.replace("-", "_")
    bar_clean = bar_size.replace(" ", "_")
    return f"{symbol.lower()}_{bar_clean}_{start_clean}_to_{end_clean}.parquet"


def find_cached_parquet(symbol: str, bar_size: str) -> Optional[Path]:
    pattern = f"{symbol.lower()}_{bar_size.replace(' ', '_')}*.parquet"
    files = list(DATA_DIR.glob(pattern))
    if files:
        return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[0]
    return None


def load_cached_parquet(symbol: str, bar_size: str) -> Optional[pl.DataFrame]:
    cache_file = find_cached_parquet(symbol, bar_size)
    if cache_file:
        print(f"  [CACHE] {symbol} {bar_size}: {cache_file.name}")
        return pl.read_parquet(cache_file)
    return None


def save_to_parquet(
    df: pl.DataFrame, symbol: str, bar_size: str, start_date: str, end_date: str
) -> Path:
    filename = get_cache_filename(symbol, bar_size, start_date, end_date)
    filepath = DATA_DIR / filename
    df.write_parquet(filepath)
    print(f"  [SAVED] {symbol} {bar_size} -> {filename}")
    return filepath


def update_manifest(symbol: str, bar_size: str, start_date: str, end_date: str):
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


# IB per-request bar limit for 1-min bars. Exceeding this causes a timeout.
# VIX trades 24/5, so 5 calendar days × 24h × 60 = 7,200 bars exactly.
IB_1MIN_CHUNK_DAYS = 5


async def _ib_fetch_chunk(
    symbol: str,
    exchange: str,
    end_dt_str: str,
    duration: str,
    bar_size: str,
    what_to_show: str,
    client_id: int,
) -> list:
    """Single IB historical data request. Returns raw bars list or []."""
    try:
        from ib_insync import IB, Index, util
        util.patchAsyncio()
        ib = IB()
        await ib.connectAsync(IB_HOST, IB_PORT, clientId=client_id, timeout=10)
        contract = Index(symbol, exchange=exchange)
        qualified = await ib.qualifyContractsAsync(contract)
        if not qualified:
            ib.disconnect()
            return []
        bars = await ib.reqHistoricalDataAsync(
            qualified[0],
            endDateTime=end_dt_str,
            durationStr=duration,
            barSizeSetting=bar_size,
            whatToShow=what_to_show,
            useRTH=False,
        )
        ib.disconnect()
        return bars or []
    except Exception as e:
        print(f"    chunk error ({end_dt_str}): {e}")
        return []


def _bars_to_df(bars: list) -> pl.DataFrame:
    return pl.DataFrame({
        "timestamp": [b.date for b in bars],
        "open":      [float(b.open)   for b in bars],
        "high":      [float(b.high)   for b in bars],
        "low":       [float(b.low)    for b in bars],
        "close":     [float(b.close)  for b in bars],
        "volume":    [int(b.volume)   for b in bars],
    })


async def fetch_historical_data(
    symbol: str,
    security_type: str,
    exchange: str,
    duration: str = f"{IB_1MIN_MAX_DAYS} D",
    bar_size: str = "1 min",
    what_to_show: str = "TRADES",
) -> Optional[pl.DataFrame]:
    """
    Fetch historical OHLCV bars from IBKR.

    For 1-min bars: automatically chunks into IB_1MIN_CHUNK_DAYS-day windows
    to stay under IB's ~7,200 bar-per-request limit (VIX trades 24/5, so a
    single 55-day 1-min request = ~79,200 bars → timeout every time).

    Args:
        symbol: 'VIX' or 'SPX'
        security_type: 'IND'
        exchange: 'CBOE'
        duration: e.g. '55 D' — total window to fetch
        bar_size: '1 min' or '5 mins'
        what_to_show: 'TRADES' for both VIX and SPX on CBOE

    Returns:
        Polars DataFrame (timestamp, open, high, low, close, volume) or None.
    """
    # Parse total days from duration string (e.g. "55 D" → 55)
    total_days = IB_1MIN_MAX_DAYS
    try:
        parts = duration.strip().split()
        if len(parts) == 2 and parts[1].upper() in ("D", "DAYS"):
            total_days = int(parts[0])
    except Exception:
        pass

    # 1-min bars: chunk to avoid the per-request bar limit
    if bar_size == "1 min" and total_days > IB_1MIN_CHUNK_DAYS:
        return await _fetch_chunked_1min(symbol, exchange, total_days, what_to_show)

    # 5-min and wider bars: single request is fine
    try:
        from ib_insync import IB, Index, util
        util.patchAsyncio()
        print(f"  Connecting to IB Gateway {IB_HOST}:{IB_PORT}...")
        ib = IB()
        await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=10)
        contract = Index(symbol, exchange=exchange)
        qualified = await ib.qualifyContractsAsync(contract)
        if not qualified:
            print(f"  [FAIL] Could not qualify: {symbol}")
            ib.disconnect()
            return None
        print(f"  Fetching {duration} of {bar_size} {what_to_show} bars for {symbol}...")
        bars = await ib.reqHistoricalDataAsync(
            qualified[0], endDateTime="", durationStr=duration,
            barSizeSetting=bar_size, whatToShow=what_to_show, useRTH=False,
        )
        ib.disconnect()
        if not bars:
            print(f"  [FAIL] No data returned for {symbol}")
            return None
        df = _bars_to_df(bars)
        print(f"  [OK] {symbol} {bar_size}: {len(df):,} bars")
        return df
    except Exception as e:
        print(f"  [FAIL] Error fetching {symbol}: {e}")
        return None


async def _fetch_chunked_1min(
    symbol: str,
    exchange: str,
    total_days: int,
    what_to_show: str,
) -> Optional[pl.DataFrame]:
    """
    Fetch 1-min bars in IB_1MIN_CHUNK_DAYS-day windows to stay under the
    per-request bar limit (~7,200 bars). Works backwards from today.
    """
    from datetime import date, timedelta

    chunk = IB_1MIN_CHUNK_DAYS
    n_chunks = (total_days + chunk - 1) // chunk
    print(f"  Fetching {total_days}D of 1 min bars for {symbol} in {n_chunks} chunks of {chunk}D...")

    all_bars = []
    today = date.today()

    for i in range(n_chunks):
        # endDateTime for this chunk: work backwards from today
        chunk_end = today - timedelta(days=i * chunk)
        end_dt_str = chunk_end.strftime("%Y%m%d 23:59:59")
        client_id = IB_CLIENT_ID + i  # unique client ID per chunk

        bars = await _ib_fetch_chunk(
            symbol, exchange, end_dt_str, f"{chunk} D",
            "1 min", what_to_show, client_id,
        )
        if bars:
            all_bars.extend(bars)
            print(f"    chunk {i+1}/{n_chunks}: {len(bars)} bars (ending {chunk_end})")
        else:
            print(f"    chunk {i+1}/{n_chunks}: no data (ending {chunk_end})")

        await asyncio.sleep(0.5)  # IB pacing: max ~60 req/10 min

    if not all_bars:
        print(f"  [FAIL] No 1-min data returned for {symbol}")
        return None

    df = _bars_to_df(all_bars)
    df = df.unique(subset=["timestamp"]).sort("timestamp")
    print(f"  [OK] {symbol} 1 min: {len(df):,} bars total (after dedup)")
    return df


async def fetch_vix_historical(
    start_date: str, end_date: str, bar_size: str = "1 min", use_cache: bool = True
) -> Optional[pl.DataFrame]:
    if use_cache:
        cached = load_cached_parquet("VIX", bar_size)
        if cached is not None:
            return cached

    # Both 5-min and 1-min use 55D — keeps ranges aligned, avoids unevaluable entries
    duration = f"{IB_1MIN_MAX_DAYS} D"
    print(f"Fetching VIX {bar_size} ({duration})...")
    df = await fetch_historical_data("VIX", "IND", "CBOE", duration=duration, bar_size=bar_size, what_to_show="TRADES")

    if df is not None:
        save_to_parquet(df, "VIX", bar_size, start_date, end_date)
        update_manifest("VIX", bar_size, start_date, end_date)

    return df


async def fetch_spx_historical(
    start_date: str, end_date: str, bar_size: str = "1 min", use_cache: bool = True
) -> Optional[pl.DataFrame]:
    if use_cache:
        cached = load_cached_parquet("SPX", bar_size)
        if cached is not None:
            return cached

    duration = f"{IB_1MIN_MAX_DAYS} D"
    print(f"Fetching SPX {bar_size} ({duration})...")
    df = await fetch_historical_data("SPX", "IND", "CBOE", duration=duration, bar_size=bar_size, what_to_show="TRADES")

    if df is not None:
        save_to_parquet(df, "SPX", bar_size, start_date, end_date)
        update_manifest("SPX", bar_size, start_date, end_date)

    return df


async def fetch_vvix_historical(
    start_date: str, end_date: str, use_cache: bool = True
) -> Optional[pl.DataFrame]:
    """Fetch VVIX (vol-of-VIX) 5-min bars — used as entry regime filter."""
    bar_size = "5 mins"
    if use_cache:
        cached = load_cached_parquet("VVIX", bar_size)
        if cached is not None:
            return cached

    duration = f"{IB_1MIN_MAX_DAYS} D"
    print(f"Fetching VVIX {bar_size} ({duration})...")
    df = await fetch_historical_data("VVIX", "IND", "CBOE", duration=duration, bar_size=bar_size, what_to_show="TRADES")

    if df is not None:
        save_to_parquet(df, "VVIX", bar_size, start_date, end_date)
        update_manifest("VVIX", bar_size, start_date, end_date)

    return df


async def fetch_vix3m_historical(
    start_date: str, end_date: str, use_cache: bool = True
) -> Optional[pl.DataFrame]:
    """Fetch VIX3M (93-day VIX) 5-min bars — used to compute term structure slope."""
    bar_size = "5 mins"
    if use_cache:
        cached = load_cached_parquet("VIX3M", bar_size)
        if cached is not None:
            return cached

    duration = f"{IB_1MIN_MAX_DAYS} D"
    print(f"Fetching VIX3M {bar_size} ({duration})...")
    df = await fetch_historical_data("VIX3M", "IND", "CBOE", duration=duration, bar_size=bar_size, what_to_show="TRADES")

    if df is not None:
        save_to_parquet(df, "VIX3M", bar_size, start_date, end_date)
        update_manifest("VIX3M", bar_size, start_date, end_date)

    return df


# ─────────────────────────────────────────────────────────────────────────────
# Synthetic Data Generator (no IB required)
# ─────────────────────────────────────────────────────────────────────────────


def generate_synthetic_data(start_date: str, end_date: str) -> Dict[str, pl.DataFrame]:
    """
    Generate synthetic VIX and SPX OHLCV data for smoke-testing without IB.

    VIX: Ornstein-Uhlenbeck mean-reversion around 18, with periodic spikes
         that push it outside Bollinger bands to trigger entry signals.
    SPX: Geometric Brownian motion trending slightly up, negatively correlated
         with VIX so ATR/Chandelier behaves realistically.

    Returns dict with keys: vix_5min, vix_1min, spx_5min, spx_1min
    """
    print("\n[SYNTHETIC] Generating synthetic VIX/SPX data...")

    start = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=UTC)
    end   = datetime.strptime(end_date,   "%Y-%m-%d").replace(tzinfo=UTC)

    # Build 1-min market timestamps (9:30–16:15 ET = 13:30–20:15 UTC, Mon-Fri)
    timestamps_1min = []
    day = start
    while day < end:
        if day.weekday() < 5:
            open_  = day.replace(hour=13, minute=30, second=0, microsecond=0)
            close_ = day.replace(hour=20, minute=15, second=0, microsecond=0)
            t = open_
            while t < close_:
                timestamps_1min.append(t)
                t += timedelta(minutes=1)
        day += timedelta(days=1)

    n = len(timestamps_1min)
    if n == 0:
        raise ValueError(f"No trading minutes between {start_date} and {end_date}")

    rng = random.Random(42)

    # ── VIX via Ornstein-Uhlenbeck ────────────────────────────────────────────
    vix_mean  = 18.0
    theta     = 0.002   # per-minute mean-reversion speed
    sigma_vix = 0.18    # per-minute vol

    vix_closes = [vix_mean]
    for i in range(1, n):
        prev = vix_closes[-1]
        # Inject occasional spikes to create Bollinger band breach signals
        spike = 0.0
        if i % 400 == 0:
            spike = rng.choice([-4.5, 5.5])
        drift     = theta * (vix_mean - prev)
        diffusion = sigma_vix * rng.gauss(0, 1)
        new_vix   = max(9.0, prev + drift + diffusion + spike)
        vix_closes.append(new_vix)

    # ── SPX via GBM, negatively correlated with VIX ───────────────────────────
    spx_start = 5800.0
    mu        = 0.00003   # per-minute drift (~8% annual)
    sigma_spx = 0.0008    # per-minute vol

    spx_closes = [spx_start]
    for i in range(1, n):
        prev     = spx_closes[-1]
        vix_move = vix_closes[i] - vix_closes[i - 1]
        # Negative correlation: VIX up → SPX down (roughly -0.7 beta to VIX)
        corr_term = -0.7 * (vix_move / vix_mean) * prev * 0.1
        drift     = mu * prev
        diffusion = sigma_spx * prev * rng.gauss(0, 1)
        new_spx   = max(3000.0, prev + drift + diffusion + corr_term)
        spx_closes.append(new_spx)

    def _make_ohlcv(closes: list, noise_pct: float) -> dict:
        """Derive OHLCV from close prices with synthetic intrabar noise."""
        opens, highs, lows, vols = [], [], [], []
        for i, c in enumerate(closes):
            o = closes[i - 1] if i > 0 else c
            spread = abs(c - o) + c * noise_pct * abs(rng.gauss(0, 1))
            h = max(o, c) + spread * 0.4
            l = min(o, c) - spread * 0.4
            opens.append(o)
            highs.append(h)
            lows.append(l)
            vols.append(int(rng.uniform(500, 5000)))
        return {"open": opens, "high": highs, "low": lows, "close": closes, "volume": vols}

    vix_ohlcv = _make_ohlcv(vix_closes, noise_pct=0.002)
    spx_ohlcv = _make_ohlcv(spx_closes, noise_pct=0.0003)

    def _to_df(timestamps, ohlcv) -> pl.DataFrame:
        # timestamps are UTC-aware Python datetimes; Polars infers Datetime[us, UTC]
        return pl.DataFrame({"timestamp": timestamps, **ohlcv})

    vix_1min = _to_df(timestamps_1min, vix_ohlcv)
    spx_1min = _to_df(timestamps_1min, spx_ohlcv)

    # ── Synthetic VVIX: vol-of-VIX, typically 80-130, spikes with VIX ────────
    vvix_vals: list[float] = []
    for i in range(n):
        v = vix_closes[i]
        base = 80.0 + max(0.0, v - 15.0) * 2.5
        vvix_vals.append(max(60.0, base + 5.0 * rng.gauss(0, 1)))

    # ── Synthetic VIX3M: slow EMA of VIX (≈50-bar) with contango premium ─────
    _alpha_slow = 0.02
    vix3m_vals: list[float] = [vix_closes[0] * 1.02]
    for i in range(1, n):
        ema = _alpha_slow * vix_closes[i] + (1 - _alpha_slow) * vix3m_vals[-1]
        vix3m_vals.append(ema)

    vix_1min = vix_1min.with_columns([
        pl.Series("vvix", vvix_vals),
        pl.Series("vix3m", vix3m_vals),
    ])

    # 5-min bars: keep bars where minute is a multiple of 5 (inherits vvix/vix3m)
    vix_5min = vix_1min.filter(pl.col("timestamp").dt.minute() % 5 == 0)
    spx_5min = spx_1min.filter(pl.col("timestamp").dt.minute() % 5 == 0)

    vix_rows = len(vix_1min)
    print(f"  [SYNTHETIC] VIX 1-min: {vix_rows:,} bars | 5-min: {len(vix_5min):,} bars")
    print(f"  [SYNTHETIC] SPX 1-min: {len(spx_1min):,} bars | 5-min: {len(spx_5min):,} bars")
    print(f"  [SYNTHETIC] VIX range: {min(vix_closes):.1f} – {max(vix_closes):.1f}")

    return {
        "vix_5min": vix_5min,
        "vix_1min": vix_1min,
        "spx_5min": spx_5min,
        "spx_1min": spx_1min,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Data Alignment
# ─────────────────────────────────────────────────────────────────────────────


def _normalize_ts_tz(df: pl.DataFrame) -> pl.DataFrame:
    """Ensure the 'timestamp' column is UTC-aware."""
    ts_dtype = df["timestamp"].dtype
    tz = getattr(ts_dtype, "time_zone", None)
    if tz is None:
        return df.with_columns(pl.col("timestamp").dt.replace_time_zone("UTC"))
    elif tz != "UTC":
        return df.with_columns(pl.col("timestamp").dt.convert_time_zone("UTC"))
    return df


def align_dataframes(
    vix_df: pl.DataFrame, spx_df: pl.DataFrame
) -> Tuple[pl.DataFrame, pl.DataFrame]:
    """
    Align VIX and SPX DataFrames to a common UTC timestamp spine.

    Uses SPX as the reference (it's the frontrunning signal source).
    VIX is forward-filled into SPX's timestamp grid.
    """
    vix_df = _normalize_ts_tz(vix_df)
    spx_df = _normalize_ts_tz(spx_df)

    spx_ts = spx_df.select("timestamp").sort("timestamp")

    vix_aligned = spx_ts.join_asof(
        vix_df.sort("timestamp"),
        left_on="timestamp",
        right_on="timestamp",
        strategy="forward",
    )
    spx_aligned = spx_df.sort("timestamp")

    return vix_aligned, spx_aligned


def align_dataframes_vix_spine(
    vix_df: pl.DataFrame, spx_df: pl.DataFrame
) -> Tuple[pl.DataFrame, pl.DataFrame]:
    """
    Align using VIX as the timestamp spine.
    Used for 1-min data where VIX has pre-market bars but SPX does not.
    SPX values will be null for pre-market rows — Chandelier handles this gracefully.
    """
    vix_df = _normalize_ts_tz(vix_df)
    spx_df = _normalize_ts_tz(spx_df)

    vix_ts = vix_df.select("timestamp").sort("timestamp")

    spx_aligned = vix_ts.join_asof(
        spx_df.sort("timestamp"),
        left_on="timestamp",
        right_on="timestamp",
        strategy="forward",
    )
    vix_aligned = vix_df.sort("timestamp")

    return vix_aligned, spx_aligned


# ─────────────────────────────────────────────────────────────────────────────
# Load Data (Main Entry Point)
# ─────────────────────────────────────────────────────────────────────────────


async def load_all_data(
    start_date: str,
    end_date: str,
    use_cache: bool = True,
    use_synthetic: bool = False,
) -> Dict[str, pl.DataFrame]:
    """
    Load VIX and SPX data at 5-min and 1-min granularity.

    Args:
        start_date, end_date: Requested date range (YYYY-MM-DD).
            Both bars use a 55-day window — the IB hard limit for 1-min data.
        use_cache: Load from cached Parquets if available.
        use_synthetic: Skip IB entirely; generate procedural data for testing.

    Returns:
        Dict with keys: vix_5min, vix_1min, spx_5min, spx_1min
    """
    print("\n" + "=" * 70)
    print("LOADING DATA")
    print("=" * 70)

    if use_synthetic:
        return generate_synthetic_data(start_date, end_date)

    # ── Fetch from IB ──────────────────────────────────────────────────────────
    print("\n[5-minute bars]")
    vix_5min = await fetch_vix_historical(start_date, end_date, "5 mins", use_cache)
    spx_5min = await fetch_spx_historical(start_date, end_date, "5 mins", use_cache)

    if vix_5min is None or spx_5min is None:
        missing = [n for n, d in [("vix_5min", vix_5min), ("spx_5min", spx_5min)] if d is None]
        print(f"\n[FAIL] Missing 5-min data: {', '.join(missing)}")
        print("       Check IB Gateway or run with --synthetic for offline testing.")
        return {}

    print("\n[1-minute bars]")
    vix_1min = await fetch_vix_historical(start_date, end_date, "1 min", use_cache)
    spx_1min = await fetch_spx_historical(start_date, end_date, "1 min", use_cache)

    if vix_1min is None:
        print("  VIX 1-min unavailable, using 5-min bars for exits")
        vix_1min = vix_5min
    if spx_1min is None:
        print("  SPX 1-min unavailable, using 5-min bars for exits")
        spx_1min = spx_5min

    # ── Range validation: pin 5-min start to 1-min start ──────────────────────
    onemin_start  = vix_1min["timestamp"].min()
    fivemin_start = vix_5min["timestamp"].min()

    if fivemin_start < onemin_start:
        print(
            f"\n[RANGE] Trimming 5-min to 1-min floor ({onemin_start}) "
            f"— prevents entries with no exit data."
        )
        vix_5min = vix_5min.filter(pl.col("timestamp") >= onemin_start)
        spx_5min = spx_5min.filter(pl.col("timestamp") >= onemin_start)

    # ── Align to common timestamp spine ───────────────────────────────────────
    # Both 5-min and 1-min use VIX as spine — VIX has pre-market bars (3:00-9:15 ET)
    # but SPX does not. SPX values will be null/forward-filled for pre-market rows;
    # Chandelier and regime gates handle missing SPX data gracefully.
    print("\n[Aligning timestamps]")
    vix_5min_a, spx_5min_a = align_dataframes_vix_spine(vix_5min, spx_5min)
    vix_1min_a, spx_1min_a = align_dataframes_vix_spine(vix_1min, spx_1min)

    print(
        f"  Effective window: {vix_1min_a['timestamp'].min()} "
        f"-> {vix_1min_a['timestamp'].max()}"
    )
    print(f"  5-min: {len(vix_5min_a):,} bars | 1-min: {len(vix_1min_a):,} bars")

    # ── VVIX + VIX3M regime columns (joined onto vix_5min_a) ──────────────────
    print("\n[VVIX + VIX3M regime data]")
    vvix_5min = await fetch_vvix_historical(start_date, end_date, use_cache)
    vix3m_5min = await fetch_vix3m_historical(start_date, end_date, use_cache)

    if vvix_5min is not None:
        vvix_join = (
            _normalize_ts_tz(vvix_5min)
            .select([pl.col("timestamp"), pl.col("close").alias("vvix")])
            .sort("timestamp")
        )
        vix_5min_a = vix_5min_a.sort("timestamp").join_asof(
            vvix_join, on="timestamp", strategy="backward"
        )
        print(f"  VVIX: avg={vix_5min_a['vvix'].mean():.1f}  range=[{vix_5min_a['vvix'].min():.1f}, {vix_5min_a['vvix'].max():.1f}]")
    else:
        print("  VVIX unavailable — synthetic fallback (vix_spot × 4.5)")
        vix_5min_a = vix_5min_a.with_columns(
            (pl.col("close") * 4.5).alias("vvix")
        )

    if vix3m_5min is not None:
        vix3m_join = (
            _normalize_ts_tz(vix3m_5min)
            .select([pl.col("timestamp"), pl.col("close").alias("vix3m")])
            .sort("timestamp")
        )
        vix_5min_a = vix_5min_a.sort("timestamp").join_asof(
            vix3m_join, on="timestamp", strategy="backward"
        )
        print(f"  VIX3M: avg={vix_5min_a['vix3m'].mean():.1f}  range=[{vix_5min_a['vix3m'].min():.1f}, {vix_5min_a['vix3m'].max():.1f}]")
    else:
        print("  VIX3M unavailable — synthetic fallback (vix_spot × 1.05)")
        vix_5min_a = vix_5min_a.with_columns(
            (pl.col("close") * 1.05).alias("vix3m")
        )

    return {
        "vix_5min": vix_5min_a,
        "vix_1min": vix_1min_a,
        "spx_5min": spx_5min_a,
        "spx_1min": spx_1min_a,
    }


if __name__ == "__main__":
    async def main():
        data = await load_all_data("2026-03-25", "2026-05-19", use_cache=True)
        if data:
            print("\nData loaded successfully!")
            for key, df in data.items():
                print(f"  {key}: {len(df):,} rows")

    asyncio.run(main())
