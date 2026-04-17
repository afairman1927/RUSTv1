import asyncio
import json
import os
import re
import socket
import time
from datetime import date, timedelta
from pathlib import Path

import msgpack
import numpy as np
import polars as pl
import requests
import websockets
from dotenv import load_dotenv

try:
    from sector_volatility_screener import run_sector_volatility_screener
except ModuleNotFoundError:
    from .sector_volatility_screener import run_sector_volatility_screener

load_dotenv()

ALPACA_API_KEY = os.getenv("ALPACA_API_KEY", "")
ALPACA_SECRET_KEY = os.getenv("ALPACA_SECRET_KEY", "")
ALPACA_DATA_FEED = os.getenv("ALPACA_DATA_FEED", "opra").strip().lower()
ALPACA_STOCK_FEED = os.getenv("ALPACA_STOCK_FEED", "iex").strip().lower()

UDP_IP = os.getenv("ATHENA_UDP_IP", "127.0.0.1")
UDP_PORT = int(os.getenv("ATHENA_UDP_PORT", "5005"))
TARGET_UNDERLYING = os.getenv("ATHENA_UNDERLYING", "TQQQ").strip().upper()
USE_SECTOR_SCREENER = os.getenv("ATHENA_USE_SECTOR_SCREENER", "false").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
SECTOR_LOOKBACK_DAYS = int(os.getenv("ATHENA_SECTOR_LOOKBACK_DAYS", "20"))
SCREENER_TOP_SECTORS = int(os.getenv("ATHENA_TOP_SECTORS", "3"))
SCREENER_MIN_RELATIVE_VOLUME = float(os.getenv("ATHENA_MIN_RELATIVE_VOLUME", "1.5"))
SCREENER_MIN_MARKET_CAP = float(os.getenv("ATHENA_MIN_MARKET_CAP", "250000000"))
SCREENER_MAX_SYMBOLS = int(os.getenv("ATHENA_SCREENER_MAX_SYMBOLS", "250"))
SCREENER_TOP_N = int(os.getenv("ATHENA_SCREENER_TOP_N", "15"))
SYSTEM_SUBSCRIBE_COUNT = int(os.getenv("ATHENA_SYSTEM_SUBSCRIBE_COUNT", "4"))
BATCH_INTERVAL_SEC = float(os.getenv("ATHENA_BATCH_INTERVAL_SEC", "0.25"))
MAX_OPTION_CONTRACTS = int(os.getenv("ATHENA_MAX_OPTION_CONTRACTS", "200"))
MIN_BID_SIZE = int(os.getenv("ATHENA_MIN_BID_SIZE", "10"))
MIN_SPREAD_PCT = float(os.getenv("ATHENA_MIN_SPREAD_PCT", "0.05"))
MAX_SPREAD_PCT = float(os.getenv("ATHENA_MAX_SPREAD_PCT", "0.20"))
RSI_OVERSOLD = float(os.getenv("ATHENA_RSI_OVERSOLD", "30"))
RSI_OVERBOUGHT = float(os.getenv("ATHENA_RSI_OVERBOUGHT", "70"))
CHAIN_REFRESH_SEC = int(os.getenv("ATHENA_CHAIN_REFRESH_SEC", "900"))
EXPIRATION_DAYS_AHEAD = int(os.getenv("ATHENA_EXPIRATION_DAYS_AHEAD", "7"))
STRIKE_WIDTH_PCT = float(os.getenv("ATHENA_STRIKE_WIDTH_PCT", "0.10"))
OPTION_EXPIRATION_DATE = os.getenv("ATHENA_OPTION_EXPIRATION_DATE", "").strip()
MIN_OPEN_INTEREST = int(os.getenv("MIN_OPEN_INTEREST", "100"))

MARKET_DATA_BASE_URL = "https://data.alpaca.markets"
OPTION_STREAM_URL = f"wss://stream.data.alpaca.markets/v1beta1/{ALPACA_DATA_FEED}"
STOCK_STREAM_URL = f"wss://stream.data.alpaca.markets/v2/{ALPACA_STOCK_FEED}"
OPTION_SYMBOL_RE = re.compile(r"^(?P<root>[A-Z]+)(?P<date>\d{6})(?P<type>[CP])(?P<strike>\d{8})$")
LEGACY_MANUAL_WATCHLIST_PATH = Path(__file__).resolve().parents[1] / "manual_watchlist.json"
OPERATOR_OVERRIDES_PATH = Path(__file__).resolve().parents[1] / "operator_overrides.json"

underlying_prices = {}
underlying_rsi = {}
options_buffer = []
subscribed_contracts = []
contract_metadata = {}
contract_refresh_lock = asyncio.Lock()
ACTIVE_UNDERLYINGS = []
UNDERLYING_CONTEXT = {}
PRIMARY_UNDERLYING = TARGET_UNDERLYING

# ── Directional Pivot Mode ──────────────────────────────────────
PIVOT_MODE = os.getenv("ATHENA_PIVOT_MODE", "true").strip().lower() in {"1", "true", "yes", "on"}
DIRECTION_WINDOW = int(os.getenv("ATHENA_DIRECTION_WINDOW", "10"))  # Number of price ticks
DIRECTION_MIN_MOVE = float(os.getenv("ATHENA_DIRECTION_MIN_MOVE", "0.001"))  # 0.1% min

# Tracks recent underlying prices for direction detection
underlying_direction_history = {}  # symbol -> list of (price, timestamp)


def get_underlying_direction(symbol: str) -> str:
    """
    Determine whether the underlying is rising, falling, or flat
    based on recent price history.

    Returns: "rising", "falling", or "flat"
    """
    history = underlying_direction_history.get(symbol, [])
    if len(history) < 5:
        return "flat"

    # Use the last DIRECTION_WINDOW prices
    recent = history[-DIRECTION_WINDOW:]
    if len(recent) < 3:
        return "flat"

    # Weighted momentum: recent prices matter more
    total_change = 0.0
    count = len(recent) - 1
    for i in range(1, len(recent)):
        pct_change = (recent[i] - recent[i - 1]) / recent[i - 1]
        weight = i / count  # Later = heavier
        total_change += pct_change * weight

    momentum = total_change / count

    if momentum > DIRECTION_MIN_MOVE:
        return "rising"
    elif momentum < -DIRECTION_MIN_MOVE:
        return "falling"
    else:
        return "flat"


def alpaca_headers():
    return {
        "APCA-API-KEY-ID": ALPACA_API_KEY,
        "APCA-API-SECRET-KEY": ALPACA_SECRET_KEY,
    }


def decode_stream_payload(message):
    if isinstance(message, (bytes, bytearray)):
        return msgpack.unpackb(message, raw=False)
    if isinstance(message, str):
        return json.loads(message)
    raise TypeError(f"Unsupported websocket payload type: {type(message)!r}")


async def send_stream_payload(ws, payload, *, use_msgpack=False):
    if use_msgpack:
        await ws.send(msgpack.packb(payload, use_bin_type=True))
        return
    await ws.send(json.dumps(payload))


async def wait_for_stream_event(ws, predicate, *, label, use_msgpack=False):
    matched_events = []

    while True:
        payload = decode_stream_payload(await ws.recv())
        events = payload if isinstance(payload, list) else [payload]

        for event in events:
            if not isinstance(event, dict):
                continue

            matched_events.append(event)
            if event.get("T") == "error":
                raise RuntimeError(
                    f"{label} failed: code={event.get('code')} msg={event.get('msg')}"
                )

            if predicate(event):
                return matched_events


def sanitize_ticker(value):
    return re.sub(r"[^A-Z.^-]", "", str(value).strip().upper())


def sanitize_side_bias(value):
    normalized = str(value).strip().lower()
    if normalized in {"call", "put", "both"}:
        return normalized
    return "neutral"


def sanitize_lane(value):
    return "vix" if str(value).strip().lower() == "vix" else "override"


def read_legacy_watchlist():
    try:
        payload = json.loads(LEGACY_MANUAL_WATCHLIST_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except Exception as exc:
        print(f"[BRAIN] Legacy watchlist load failed: {exc}")
        return []

    raw_tickers = payload.get("tickers", [])
    if not isinstance(raw_tickers, list):
        return []

    cleaned = []
    for value in raw_tickers:
        ticker = sanitize_ticker(value)
        if ticker and ticker not in cleaned:
            cleaned.append(ticker)
    return cleaned


def normalize_operator_override(raw, index):
    ticker = sanitize_ticker(raw.get("ticker") or raw.get("symbol") or "")
    if not ticker:
        return None

    try:
        priority = int(raw.get("priority", max(1, 100 - index)))
    except Exception:
        priority = max(1, 100 - index)

    return {
        "id": str(raw.get("id") or f"override-{index + 1}"),
        "ticker": ticker,
        "side_bias": sanitize_side_bias(raw.get("side_bias", "neutral")),
        "expiry": str(raw.get("expiry", "")).strip(),
        "thesis": str(raw.get("thesis", "")).strip(),
        "priority": priority,
        "pinned": bool(raw.get("pinned", False)),
        "lane": sanitize_lane(raw.get("lane", "override")),
    }


def sort_operator_overrides(overrides):
    return sorted(
        overrides,
        key=lambda item: (
            0 if item["lane"] == "override" else 1,
            0 if item["pinned"] else 1,
            -item["priority"],
            item["ticker"],
        ),
    )


def load_operator_overrides():
    try:
        payload = json.loads(OPERATOR_OVERRIDES_PATH.read_text(encoding="utf-8"))
        raw_overrides = payload.get("overrides", [])
    except FileNotFoundError:
        raw_overrides = [
            {
                "ticker": ticker,
                "side_bias": "neutral",
                "expiry": "",
                "thesis": "",
                "priority": max(1, 100 - index),
                "pinned": False,
                "lane": "override",
            }
            for index, ticker in enumerate(read_legacy_watchlist())
        ]
    except Exception as exc:
        print(f"[BRAIN] Operator override load failed: {exc}")
        return []

    if not isinstance(raw_overrides, list):
        return []

    normalized = []
    for index, raw in enumerate(raw_overrides):
        if not isinstance(raw, dict):
            continue
        override = normalize_operator_override(raw, index)
        if override:
            normalized.append(override)

    deduped = []
    seen = set()
    for override in sort_operator_overrides(normalized):
        key = (override["ticker"], override["lane"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(override)
    return deduped


def calculate_rsi(prices, period=14):
    if len(prices) < period + 1:
        return 50.0

    deltas = np.diff(prices)
    gains = np.where(deltas > 0, deltas, 0)
    losses = np.where(deltas < 0, -deltas, 0)

    avg_gain = np.mean(gains[-period:])
    avg_loss = np.mean(losses[-period:])

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def build_system_queue(candidates):
    queue = []
    seen = set()

    for candidate in candidates[:SYSTEM_SUBSCRIBE_COUNT]:
        symbol = sanitize_ticker(candidate.get("symbol", ""))
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        queue.append(
            {
                "symbol": symbol,
                "source": "system",
                "lane": "system",
                "side_bias": "neutral",
                "expiry": "",
                "thesis": (
                    f"{candidate.get('sector_name', '')} "
                    f"vol={float(candidate.get('volatility', 0.0)):.4f} "
                    f"rv={float(candidate.get('relative_volume', 0.0)):.2f}x"
                ).strip(),
                "priority": 0,
                "pinned": False,
                "candidate": candidate,
            }
        )

    return queue


def resolve_active_underlyings():
    global ACTIVE_UNDERLYINGS, UNDERLYING_CONTEXT, PRIMARY_UNDERLYING
    global underlying_prices, underlying_rsi, subscribed_contracts, contract_metadata

    operator_overrides = load_operator_overrides()
    pinned_overrides = [item for item in operator_overrides if item["pinned"]]
    queue = []
    selected_sectors = []

    if USE_SECTOR_SCREENER:
        result = run_sector_volatility_screener(
            lookback_days=SECTOR_LOOKBACK_DAYS,
            top_sectors=SCREENER_TOP_SECTORS,
            min_relative_volume=SCREENER_MIN_RELATIVE_VOLUME,
            min_market_cap=SCREENER_MIN_MARKET_CAP,
            max_symbols=SCREENER_MAX_SYMBOLS,
            top_n=SCREENER_TOP_N,
        )
        selected_sectors = result.get("selected_sectors", [])
        queue.extend(build_system_queue(result.get("candidates", [])))
    else:
        queue.append(
            {
                "symbol": TARGET_UNDERLYING,
                "source": "system",
                "lane": "system",
                "side_bias": "neutral",
                "expiry": "",
                "thesis": "Primary target underlying",
                "priority": 0,
                "pinned": False,
                "candidate": None,
            }
        )

    seen = {item["symbol"] for item in queue}
    for override in sort_operator_overrides(pinned_overrides):
        if override["ticker"] in seen:
            continue
        seen.add(override["ticker"])
        queue.append(
            {
                "symbol": override["ticker"],
                "source": override["lane"],
                "lane": override["lane"],
                "side_bias": override["side_bias"],
                "expiry": override["expiry"],
                "thesis": override["thesis"],
                "priority": override["priority"],
                "pinned": override["pinned"],
                "candidate": None,
            }
        )

    if not queue:
        raise RuntimeError("No system queue or pinned overrides available")

    sector_label = ", ".join(sector["sector_name"] for sector in selected_sectors)
    active_items = []
    verified_contracts = []
    verified_metadata = {}

    for item in queue:
        symbol = item["symbol"]
        try:
            contracts = fetch_option_contracts(symbol)
            if not contracts:
                continue

            active_items.append(item)
            for contract in contracts:
                if contract in verified_metadata:
                    continue
                verified_contracts.append(contract)
                verified_metadata[contract] = {
                    "underlying": symbol,
                    "source": item["source"],
                    "lane": item["lane"],
                    "side_bias": item["side_bias"],
                    "priority": item["priority"],
                    "pinned": item["pinned"],
                    "expiry": item["expiry"],
                    "thesis": item["thesis"],
                }

            if item["source"] == "system" and item["candidate"]:
                candidate = item["candidate"]
                print(
                    f"[BRAIN] System queue selected sectors={sector_label or 'manual'} "
                    f"symbol={symbol} vol={candidate['volatility']:.4f} "
                    f"rv={candidate['relative_volume']:.2f}x contracts={len(contracts)}"
                )
            else:
                print(
                    f"[BRAIN] Pinned {item['source']} override active symbol={symbol} "
                    f"bias={item['side_bias']} priority={item['priority']} "
                    f"contracts={len(contracts)}"
                )
        except Exception as exc:
            print(f"[BRAIN] Skipping queued symbol {symbol}: {exc}")

    if not active_items:
        raise RuntimeError("No queued symbol produced a usable options chain")

    ACTIVE_UNDERLYINGS = [item["symbol"] for item in active_items]
    PRIMARY_UNDERLYING = ACTIVE_UNDERLYINGS[0]
    UNDERLYING_CONTEXT = {item["symbol"]: item for item in active_items}
    underlying_prices = {symbol: [] for symbol in ACTIVE_UNDERLYINGS}
    underlying_rsi = {symbol: 50.0 for symbol in ACTIVE_UNDERLYINGS}
    subscribed_contracts = verified_contracts
    contract_metadata = verified_metadata

    print(
        f"[BRAIN] Active queue loaded underlyings={', '.join(ACTIVE_UNDERLYINGS)} "
        f"contracts={len(subscribed_contracts)}"
    )


def parse_option_type(symbol):
    match = OPTION_SYMBOL_RE.match(symbol)
    if not match:
        return None
    return match.group("type")


def fetch_underlying_price(underlying):
    url = f"{MARKET_DATA_BASE_URL}/v2/stocks/{underlying}/quotes/latest"
    response = requests.get(url, headers=alpaca_headers(), timeout=10)
    response.raise_for_status()

    quote = response.json().get("quote", {})
    bid = quote.get("bp") or 0
    ask = quote.get("ap") or 0
    if bid > 0 and ask > 0:
        return (bid + ask) / 2
    return bid or ask or 0


def fetch_option_contracts(underlying):
    spot = fetch_underlying_price(underlying)
    if spot <= 0:
        raise RuntimeError(f"Could not fetch a valid price for {underlying}")

    strike_pad = max(1.0, spot * STRIKE_WIDTH_PCT)
    expiration_target = OPTION_EXPIRATION_DATE or (
        date.today() + timedelta(days=EXPIRATION_DAYS_AHEAD)
    ).isoformat()

    url = f"{MARKET_DATA_BASE_URL}/v1beta1/options/snapshots/{underlying}"
    params = {
        "feed": ALPACA_DATA_FEED,
        "limit": min(MAX_OPTION_CONTRACTS, 1000),
        "strike_price_gte": round(spot - strike_pad, 2),
        "strike_price_lte": round(spot + strike_pad, 2),
        "expiration_date_lte": expiration_target,
    }

    response = requests.get(url, headers=alpaca_headers(), params=params, timeout=15)
    response.raise_for_status()
    payload = response.json()
    snapshots = payload.get("snapshots", {})

    contracts = []
    for symbol, snapshot in snapshots.items():
        latest_quote = snapshot.get("latestQuote") or {}
        bid = latest_quote.get("bp", 0)
        ask = latest_quote.get("ap", 0)
        if bid <= 0 or ask <= 0:
            continue
        # Extract open interest from snapshot if available
        greeks = snapshot.get("greeks") or {}
        oi = snapshot.get("openInterest", 0) or greeks.get("openInterest", 0)
        if oi < MIN_OPEN_INTEREST:
            continue
        contracts.append(symbol)

    if not contracts:
        raise RuntimeError(
            f"No contracts returned for {underlying}. "
            "Widen ATHENA_STRIKE_WIDTH_PCT or ATHENA_EXPIRATION_DAYS_AHEAD."
        )

    return contracts[:MAX_OPTION_CONTRACTS]


def process_polars_batch(sock):
    global options_buffer

    if not options_buffer:
        return

    df = pl.DataFrame(options_buffer)
    options_buffer = []

    required_columns = {
        "bid",
        "ask",
        "bid_size",
        "symbol",
        "opt_type",
        "underlying",
        "side_bias",
        "priority",
        "pinned",
        "source",
    }
    if not required_columns.issubset(set(df.columns)):
        return

    df = df.filter(pl.col("bid") > 0).filter(pl.col("ask") > 0)
    if df.is_empty():
        return

    df = df.with_columns(
        [
            ((pl.col("bid") + pl.col("ask")) / 2).alias("mid_price"),
            ((pl.col("ask") - pl.col("bid")) / pl.col("bid")).alias("spread_pct"),
            pl.col("underlying")
            .map_elements(
                lambda value: float(underlying_rsi.get(value, 50.0))
                if value is not None
                else 50.0,
                return_dtype=pl.Float64,
            )
            .alias("underlying_rsi"),
        ]
    )

    # ── Spread + bid size filters (always applied) ────────────
    base_filtered = (
        df.filter(pl.col("bid_size") >= MIN_BID_SIZE)
        .filter(pl.col("spread_pct") >= MIN_SPREAD_PCT)
        .filter(pl.col("spread_pct") <= MAX_SPREAD_PCT)
        .filter(
            ((pl.col("side_bias") == "call") & (pl.col("opt_type") == "C"))
            | ((pl.col("side_bias") == "put") & (pl.col("opt_type") == "P"))
            | (pl.col("side_bias").is_in(["neutral", "both"]))
        )
    )

    if base_filtered.is_empty():
        return

    # ── Directional Pivot Mode ────────────────────────────────
    # Buy PUTS when underlying is RISING (puts get cheaper)
    # Buy CALLS when underlying is FALLING (calls get cheaper)
    if PIVOT_MODE:
        filtered_rows = []
        for row in base_filtered.iter_rows(named=True):
            underlying = row.get("underlying")
            if not underlying:
                continue

            direction = get_underlying_direction(underlying)
            opt_type = row.get("opt_type")

            if direction == "rising" and opt_type == "P":
                # Underlying going UP -> buy PUTS (they're cheap now)
                filtered_rows.append(row)
            elif direction == "falling" and opt_type == "C":
                # Underlying going DOWN -> buy CALLS (they're cheap now)
                filtered_rows.append(row)
            # If direction is "flat", skip — wait for a clear trend

        if not filtered_rows:
            return

        # Sort by spread (widest = most edge) and priority
        filtered_rows.sort(
            key=lambda r: (
                1 if r.get("pinned") else 0,
                r.get("priority", 0),
                r.get("spread_pct", 0),
            ),
            reverse=True,
        )

        for row in filtered_rows:
            limit_price = round(row["mid_price"], 2)
            if limit_price <= 0:
                continue

            direction = get_underlying_direction(row.get("underlying", ""))
            bid_val = round(row["bid"], 2)
            ask_val = round(row["ask"], 2)
            bid_size_val = row.get("bid_size", 0)
            ask_size_val = row.get("ask_size", 0)
            signal = (
                f"BUY,{row['symbol']},{limit_price},{row['spread_pct']:.4f},"
                f"{bid_val},{ask_val},{bid_size_val},{ask_size_val},{time.time()}"
            )
            sock.sendto(signal.encode("utf-8"), (UDP_IP, UDP_PORT))
            print(
                f"[BRAIN] PIVOT SIGNAL FIRED direction={direction} "
                f"underlying={row['underlying']} type={row['opt_type']} "
                f"spread={row['spread_pct']*100:.1f}% "
                f"bid={bid_val} ask={ask_val} "
                f"symbol={row['symbol']} limit={limit_price}"
            )
            break  # One signal per batch

    # ── Classic RSI Mode (original logic) ─────────────────────
    else:
        filtered_df = base_filtered.filter(
            ((pl.col("opt_type") == "C") & (pl.col("underlying_rsi") < RSI_OVERSOLD))
            | ((pl.col("opt_type") == "P") & (pl.col("underlying_rsi") > RSI_OVERBOUGHT))
        )

        if filtered_df.is_empty():
            return

        best_setups = filtered_df.sort(
            by=["pinned", "priority", "spread_pct"],
            descending=[True, True, True],
        )
        for row in best_setups.iter_rows(named=True):
            limit_price = round(row["mid_price"], 2)
            if limit_price <= 0:
                continue

            # Enriched signal format for the Rust exit engine:
            # BUY,{symbol},{limit_price},{spread_pct},{bid},{ask},{bid_size},{ask_size},{timestamp}
            bid_val = round(row["bid"], 2)
            ask_val = round(row["ask"], 2)
            bid_size_val = row.get("bid_size", 0)
            ask_size_val = row.get("ask_size", 0)
            signal = (
                f"BUY,{row['symbol']},{limit_price},{row['spread_pct']:.4f},"
                f"{bid_val},{ask_val},{bid_size_val},{ask_size_val},{time.time()}"
            )
            sock.sendto(signal.encode("utf-8"), (UDP_IP, UDP_PORT))
            print(
                f"[BRAIN] LIVE SIGNAL FIRED source={row['source']} "
                f"underlying={row['underlying']} type={row['opt_type']} "
                f"rsi={row['underlying_rsi']:.1f} spread={row['spread_pct']*100:.1f}% "
                f"bid={bid_val} ask={ask_val} "
                f"symbol={row['symbol']} limit={limit_price}"
            )
            break


async def process_batches(sock):
    while True:
        await asyncio.sleep(BATCH_INTERVAL_SEC)
        process_polars_batch(sock)


async def refresh_contracts_periodically():
    global subscribed_contracts, contract_metadata

    while True:
        try:
            next_contracts = []
            next_metadata = {}
            seen_contracts = set()

            for underlying in ACTIVE_UNDERLYINGS:
                context = UNDERLYING_CONTEXT.get(underlying, {})
                contracts = await asyncio.to_thread(fetch_option_contracts, underlying)
                for contract in contracts:
                    if contract in seen_contracts:
                        continue
                    seen_contracts.add(contract)
                    next_contracts.append(contract)
                    next_metadata[contract] = {
                        "underlying": underlying,
                        "source": context.get("source", "system"),
                        "lane": context.get("lane", "system"),
                        "side_bias": context.get("side_bias", "neutral"),
                        "priority": int(context.get("priority", 0)),
                        "pinned": bool(context.get("pinned", False)),
                        "expiry": context.get("expiry", ""),
                        "thesis": context.get("thesis", ""),
                    }
                print(
                    f"[BRAIN] Loaded {len(contracts)} option contracts for {underlying} "
                    f"on feed={ALPACA_DATA_FEED}"
                )

            async with contract_refresh_lock:
                subscribed_contracts = next_contracts
                contract_metadata = next_metadata
        except Exception as exc:
            print(f"[BRAIN] Contract refresh failed: {exc}")

        await asyncio.sleep(CHAIN_REFRESH_SEC)


async def stock_stream():
    global underlying_rsi

    while True:
        try:
            async with websockets.connect(STOCK_STREAM_URL) as ws:
                await send_stream_payload(
                    ws,
                    {
                        "action": "auth",
                        "key": ALPACA_API_KEY,
                        "secret": ALPACA_SECRET_KEY,
                    },
                )
                auth_events = await wait_for_stream_event(
                    ws,
                    lambda event: event.get("T") == "success"
                    and event.get("msg") == "authenticated",
                    label="Stock auth",
                )
                print(f"[BRAIN] Stock auth response: {auth_events}")

                await send_stream_payload(
                    ws,
                    {
                        "action": "subscribe",
                        "quotes": ACTIVE_UNDERLYINGS,
                    },
                )
                sub_events = await wait_for_stream_event(
                    ws,
                    lambda event: event.get("T") == "subscription",
                    label="Stock subscription",
                )
                print(
                    f"[BRAIN] Stock subscription response: "
                    f"{sub_events}"
                )

                while True:
                    events = decode_stream_payload(await ws.recv())
                    for event in events:
                        symbol = event.get("S")
                        if event.get("T") != "q" or symbol not in ACTIVE_UNDERLYINGS:
                            continue

                        bid = event.get("bp", 0)
                        ask = event.get("ap", 0)
                        mid = (bid + ask) / 2 if bid > 0 and ask > 0 else bid or ask
                        if mid <= 0:
                            continue

                        prices = underlying_prices.setdefault(symbol, [])
                        prices.append(mid)
                        if len(prices) > 100:
                            prices.pop(0)
                        underlying_rsi[symbol] = calculate_rsi(prices)

                        # Feed direction tracker for pivot mode
                        dir_history = underlying_direction_history.setdefault(symbol, [])
                        dir_history.append(mid)
                        if len(dir_history) > DIRECTION_WINDOW * 2:
                            underlying_direction_history[symbol] = dir_history[-DIRECTION_WINDOW * 2:]
        except Exception as exc:
            print(f"[BRAIN] Stock stream error: {exc}")
            await asyncio.sleep(2)


async def option_stream():
    global subscribed_contracts

    headers = {"Content-Type": "application/msgpack"}

    while True:
        try:
            async with websockets.connect(
                OPTION_STREAM_URL,
                additional_headers=headers,
            ) as ws:
                await send_stream_payload(
                    ws,
                    {
                        "action": "auth",
                        "key": ALPACA_API_KEY,
                        "secret": ALPACA_SECRET_KEY,
                    },
                    use_msgpack=True,
                )
                auth_events = await wait_for_stream_event(
                    ws,
                    lambda event: event.get("T") == "success"
                    and event.get("msg") == "authenticated",
                    label="Option auth",
                    use_msgpack=True,
                )
                print(f"[BRAIN] Option auth response: {auth_events}")

                while True:
                    async with contract_refresh_lock:
                        contracts = list(subscribed_contracts)

                    if not contracts:
                        await asyncio.sleep(1)
                        continue

                    await send_stream_payload(
                        ws,
                        {
                            "action": "subscribe",
                            "quotes": contracts,
                        },
                        use_msgpack=True,
                    )

                    sub_response = await wait_for_stream_event(
                        ws,
                        lambda event: event.get("T") == "subscription",
                        label="Option subscription",
                        use_msgpack=True,
                    )
                    print(
                        f"[BRAIN] Option subscription response received for "
                        f"{len(contracts)} contracts"
                    )
                    print(f"[BRAIN] Option subscription detail: {sub_response}")
                    break

                while True:
                    payload = decode_stream_payload(await ws.recv())
                    for event in payload:
                        if event.get("T") != "q":
                            continue

                        symbol = event.get("S", "")
                        opt_type = parse_option_type(symbol)
                        if opt_type not in {"C", "P"}:
                            continue

                        metadata = contract_metadata.get(symbol, {})
                        underlying = metadata.get("underlying")
                        if not underlying:
                            continue

                        options_buffer.append(
                            {
                                "symbol": symbol,
                                "underlying": underlying,
                                "source": metadata.get("source", "system"),
                                "side_bias": metadata.get("side_bias", "neutral"),
                                "priority": int(metadata.get("priority", 0)),
                                "pinned": bool(metadata.get("pinned", False)),
                                "opt_type": opt_type,
                                "bid": event.get("bp", 0),
                                "ask": event.get("ap", 0),
                                "bid_size": event.get("bs", 0),
                                "ask_size": event.get("as", 0),
                            }
                        )
        except Exception as exc:
            print(f"[BRAIN] Option stream error: {exc}")
            await asyncio.sleep(2)


async def main_async():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    await asyncio.gather(
        refresh_contracts_periodically(),
        process_batches(sock),
        stock_stream(),
        option_stream(),
    )


def validate_env():
    missing = []
    if not ALPACA_API_KEY:
        missing.append("ALPACA_API_KEY")
    if not ALPACA_SECRET_KEY:
        missing.append("ALPACA_SECRET_KEY")
    if ALPACA_DATA_FEED not in {"opra", "indicative"}:
        missing.append("ALPACA_DATA_FEED=opra|indicative")
    if ALPACA_STOCK_FEED not in {"iex", "sip"}:
        missing.append("ALPACA_STOCK_FEED=iex|sip")
    return missing


def main():
    print("[BRAIN] Athena Brain (Live Alpaca Engine) initializing...")

    missing = validate_env()
    if missing:
        print(f"[BRAIN] Missing or invalid settings: {', '.join(missing)}")
        return

    try:
        resolve_active_underlyings()
        asyncio.run(main_async())
    except KeyboardInterrupt:
        print("\n[BRAIN] Athena Brain shutting down.")


if __name__ == "__main__":
    main()
