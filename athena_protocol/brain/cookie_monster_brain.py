"""
Cookie Monster Scalper Brain
────────────────────────────
Targets: APLD, WOLF, TQQQ
Operational Window: 09:35 - 15:55 EST (full market day, soft flatten at close)
Strategy: Chop + RVOL + BB Width expansion + EMA momentum
Signals to: Athena Rust Execution Engine via UDP

LATENCY DESIGN:
  - All option contracts are pre-qualified and STREAMING at startup.
  - The strategy loop reads from cached ticker objects only (zero IB round-trips
    per signal cycle). Order signals reach Rust via UDP loopback (<0.1ms).
  - Rust executes via IB Gateway (also localhost) — end-to-end latency is
    bounded by network jitter to the exchange, not our code.

Python 3.14 compatible.
Client ID = 105 (unique, does NOT collide with Brain=101 or Engine=100).
"""

import asyncio
import math
import os
import socket
import time
from datetime import date, datetime, timedelta

import numpy as np
import pytz
from dotenv import load_dotenv

# -- Python 3.14 Fix: create event loop BEFORE eventkit/ib_insync imports -----
_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)

from ib_insync import IB, Option, Stock, util  # noqa: E402
util.patchAsyncio()

# -- Python 3.14 + nest_asyncio fix: monkey-patch asyncio.wait_for --------
# nest_asyncio (called by util.patchAsyncio) breaks asyncio.current_task()
# tracking on Python 3.14, causing EVERY wait_for() call to crash with
# "Timeout should be used inside a task". Python 3.14's wait_for raises
# this error BEFORE touching the future, so we can safely catch it and
# fall back to awaiting without timeout enforcement.
_orig_wait_for = asyncio.wait_for

async def _safe_wait_for(fut, timeout):
    try:
        return await _orig_wait_for(fut, timeout)
    except RuntimeError as e:
        if "Timeout should be used inside a task" in str(e):
            return await fut
        raise

asyncio.wait_for = _safe_wait_for

load_dotenv()

# -- Config -------------------------------------------------------------------
IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", "4002"))   # IB Gateway Paper port
IB_CLIENT_ID = 105                                  # Unique ID -- never reuse

UDP_IP   = os.getenv("ATHENA_UDP_IP",  "127.0.0.1")
UDP_PORT = int(os.getenv("ATHENA_UDP_PORT", "5005"))

# -- Strategy Parameters ------------------------------------------------------
TICKERS            = ["APLD", "WOLF", "TQQQ"]
CHOP_THRESHOLD     = 60.0   # Chop Index > 60 = choppy/volatile
RVOL_THRESHOLD     = 2.0    # Relative volume must be > 2x normal 90-min pace
BB_WIDTH_THRESHOLD = 1.5    # Bollinger Band width % must be expanding
EXPIRATION_DAYS    = 7      # Target expiry days out for options
STRIKE_WIDTH_PCT   = 0.05   # 5% band around spot for ATM strikes

# -- Time Zone ----------------------------------------------------------------
EST = pytz.timezone("US/Eastern")

# -- IB Connection (global, one per process) ----------------------------------
ib = IB()

# -- Pre-cached State (populated at startup, zero IB calls in hot loop) -------
historical_bars: dict = {}   # sym -> {bars, avg_daily_vol, stock}
# Keyed by (sym, right) -> {call_ticker, put_ticker, call_contract, put_contract}
option_cache:   dict = {}    # sym -> {"C": (contract, live_ticker), "P": ...}


# -- Time Guards --------------------------------------------------------------

def is_operational_window() -> bool:
    """True between 09:35 and 15:55 EST — full market day."""
    now = datetime.now(EST)
    open_time  = now.replace(hour=9,  minute=35, second=0, microsecond=0)
    close_time = now.replace(hour=15, minute=55, second=0, microsecond=0)
    return open_time <= now <= close_time


def is_hard_stop() -> bool:
    """Soft flatten at 15:55 EST — 5 min before close to avoid EOD slippage."""
    now = datetime.now(EST)
    return now >= now.replace(hour=15, minute=55, second=0, microsecond=0)


# -- Technical Indicators (pure Python, zero I/O) ----------------------------

def calc_chop_index(highs: list, lows: list, closes: list, period: int = 14) -> float:
    """Chop Index: high (>60) = choppy/range-bound, low (<40) = trending.
    For this scalper, high chop means mean-reversion opportunity."""
    if len(closes) < period + 1:
        return 50.0
    tr = [
        max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1]))
        for i in range(1, len(closes))
    ]
    tr_sum    = sum(tr[-period:])
    highest_h = max(highs[-period:])
    lowest_l  = min(lows[-period:])
    if highest_h - lowest_l == 0:
        return 50.0
    return 100 * math.log10(tr_sum / (highest_h - lowest_l)) / math.log10(period)


def calc_bb_width(closes: list, period: int = 20, num_std: float = 2.0) -> float:
    """Bollinger Band width as % of SMA. Expansion = volatility spike."""
    if len(closes) < period:
        return 0.0
    recent  = closes[-period:]
    sma     = float(np.mean(recent))
    std_dev = float(np.std(recent))
    if sma == 0:
        return 0.0
    return ((sma + num_std * std_dev) - (sma - num_std * std_dev)) / sma * 100


def calc_ema(values: list, period: int) -> list:
    """Exponential Moving Average — returns list same length as input."""
    if not values or period <= 0:
        return []
    k = 2.0 / (period + 1)
    ema = [values[0]]
    for v in values[1:]:
        ema.append(v * k + ema[-1] * (1 - k))
    return ema


def detect_momentum(closes: list) -> tuple[str | None, float]:
    """
    Detect directional bias from ACTUAL price action on IB streaming bars.
    Returns (direction, strength) where direction is 'C', 'P', or None.

    Uses:
      - EMA(5) vs EMA(10) crossover for short-term trend
      - 3-bar close slope for immediate momentum confirmation
      - Price position relative to EMA(20) for broader context

    Zero I/O, zero latency — runs on cached bar data.
    """
    if len(closes) < 20:
        return None, 0.0

    ema5  = calc_ema(closes, 5)
    ema10 = calc_ema(closes, 10)
    ema20 = calc_ema(closes, 20)

    cur_ema5  = ema5[-1]
    cur_ema10 = ema10[-1]
    cur_ema20 = ema20[-1]
    price     = closes[-1]

    # 3-bar close slope (normalized by price for comparability)
    slope_3 = (closes[-1] - closes[-4]) / closes[-4] if closes[-4] > 0 else 0.0

    # EMA(5) vs EMA(10) spread as % of price
    ema_spread = (cur_ema5 - cur_ema10) / price if price > 0 else 0.0

    # Momentum strength: combines slope and EMA spread
    strength = abs(slope_3) + abs(ema_spread)

    # CALL bias: EMA5 > EMA10, price > EMA20, positive 3-bar slope
    if cur_ema5 > cur_ema10 and price > cur_ema20 and slope_3 > 0.001:
        return "C", strength

    # PUT bias: EMA5 < EMA10, price < EMA20, negative 3-bar slope
    if cur_ema5 < cur_ema10 and price < cur_ema20 and slope_3 < -0.001:
        return "P", strength

    return None, strength


# -- IB Setup (all heavy work done ONCE at startup) ---------------------------

def is_valid_price(v) -> bool:
    try:
        return v is not None and math.isfinite(float(v)) and float(v) > 0
    except (TypeError, ValueError):
        return False


async def wait_for_price(ticker, timeout_sec: float = 12.0) -> float | None:
    """Await a valid mid or last price from IB ticker. Returns None on timeout."""
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            mid = ticker.midpoint()
            if is_valid_price(mid):
                return float(mid)
            if is_valid_price(ticker.last):
                return float(ticker.last)
        except Exception:
            pass
        await asyncio.sleep(0.1)
    return None


async def fetch_historical_baseline(stock: Stock) -> float:
    """10-day average daily volume for RVOL normalisation (done once at startup)."""
    print(f"[{stock.symbol}] Fetching 10-day volume baseline...")
    bars = await ib.reqHistoricalDataAsync(
        stock,
        endDateTime="",
        durationStr="10 D",
        barSizeSetting="1 day",
        whatToShow="TRADES",
        useRTH=True,
    )
    if not bars:
        return 1_000_000
    vols = [b.volume for b in bars if b.volume and b.volume > 0]
    return float(np.mean(vols)) if vols else 1_000_000


async def setup_contracts() -> None:
    """
    Pre-qualify and pre-stream all contracts for every ticker.
    After this returns, the hot strategy loop makes ZERO IB API calls --
    it only reads from in-memory ticker objects.
    """
    for sym in TICKERS:
        stock = Stock(sym, "SMART", "USD")
        qualified = await ib.qualifyContractsAsync(stock)
        if not qualified:
            print(f"[{sym}] WARNING: Could not qualify underlying -- skipping.")
            continue

        avg_daily_vol = await fetch_historical_baseline(stock)
        print(f"[{sym}] 10-day Avg Vol: {avg_daily_vol:,.0f}")

        # Subscribe to live 1-min streaming bars (keepUpToDate keeps them fresh)
        bars = ib.reqHistoricalData(
            stock,
            endDateTime="",
            durationStr="3600 S",
            barSizeSetting="1 min",
            whatToShow="TRADES",
            useRTH=False,
            keepUpToDate=True,
        )
        historical_bars[sym] = {
            "bars": bars,
            "avg_daily_vol": avg_daily_vol,
            "stock": stock,
        }
        print(f"[{sym}] 1-min streaming bars subscribed.")

        # -- Pre-cache ATM options (LATENCY FIX) --------------------------------
        spot_ticker = ib.reqMktData(stock, "", False, False)
        spot = await wait_for_price(spot_ticker, timeout_sec=12.0)
        if spot is None:
            print(f"[{sym}] No spot price -- skipping option pre-cache.")
            ib.cancelMktData(stock)
            continue
        ib.cancelMktData(stock)

        chains = await ib.reqSecDefOptParamsAsync(
            stock.symbol, "", stock.secType, stock.conId
        )
        if not chains:
            print(f"[{sym}] No option chain found -- skipping option pre-cache.")
            continue

        chain    = next((c for c in chains if c.exchange == "SMART"), chains[0])
        target_d = date.today() + timedelta(days=EXPIRATION_DAYS)

        def exp_to_date(s: str) -> date:
            try:
                return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
            except Exception:
                return date.today()

        expirations = sorted(chain.expirations)
        best_exp = min(expirations, key=lambda x: abs((exp_to_date(x) - target_d).days))

        # Better Greeks: Select slightly ITM (~0.70 Delta) to kill theta decay and increase directional delta.
        ITM_DEPTH_PCT = 0.03
        call_target = spot * (1.0 - ITM_DEPTH_PCT)
        put_target  = spot * (1.0 + ITM_DEPTH_PCT)
        
        call_candidates = [s for s in chain.strikes if s <= spot]
        put_candidates  = [s for s in chain.strikes if s >= spot]

        if not call_candidates: call_candidates = chain.strikes
        if not put_candidates:  put_candidates  = chain.strikes

        call_strike = min(call_candidates, key=lambda x: abs(x - call_target))
        put_strike  = min(put_candidates,  key=lambda x: abs(x - put_target))

        call_contract = Option(sym, best_exp, call_strike, "C", "SMART")
        put_contract  = Option(sym, best_exp, put_strike, "P", "SMART")

        qualified_opts = await ib.qualifyContractsAsync(call_contract, put_contract)
        valid = {c.right: c for c in qualified_opts}

        sym_cache = {}
        for right, contract in valid.items():
            live_ticker = ib.reqMktData(contract, "", False, False)
            sym_cache[right] = (contract, live_ticker)
            key = (
                f"{contract.symbol}"
                f"{contract.lastTradeDateOrContractMonth}"
                f"{contract.right}"
                f"{int(contract.strike * 1000):08d}"
            )
            sym_cache[f"{right}_key"] = key
            print(f"[{sym}] Pre-cached {right} {best_exp} ITM-Strike -> streaming")

        option_cache[sym] = sym_cache

    print(f"[COOKIE MONSTER] Setup complete. {len(option_cache)} symbols ready.")


# -- Main Strategy Loop (ZERO IB round-trips) ---------------------------------

SIGNAL_COOLDOWN_SEC = 60  # Don't re-signal the same ticker within 60 seconds

async def loop_strategy(sock: socket.socket) -> None:
    flatten_sent = False
    last_signal_time: dict[str, float] = {}  # sym -> epoch of last signal

    while True:
        await asyncio.sleep(5)

        # -- Hard stop at 11:15 -----------------------------------------------
        if is_hard_stop():
            if not flatten_sent:
                print("[COOKIE MONSTER] 11:15 AM HARD STOP - Sending FLATTEN_ALL")
                sock.sendto(b"FLATTEN_ALL", (UDP_IP, UDP_PORT))
                flatten_sent = True
            await asyncio.sleep(30)
            continue

        flatten_sent = False

        if not is_operational_window():
            print("[COOKIE MONSTER] Outside 09:35-11:15 window. Waiting...")
            continue

        now_epoch = time.time()

        # -- Broadcast Live Quotes for Exit Engine --
        for cache_sym, sym_cache in option_cache.items():
            for c_right in ["C", "P"]:
                if c_right in sym_cache:
                    c_contract, c_ticker = sym_cache[c_right]
                    c_key = sym_cache.get(f"{c_right}_key", "")
                    c_bid = c_ticker.bid
                    c_ask = c_ticker.ask
                    if is_valid_price(c_bid) and is_valid_price(c_ask):
                        q_sig = f"QUOTE,{c_key},0,0,{c_bid:.2f},{c_ask:.2f},0,0,{int(now_epoch * 1000)}"
                        sock.sendto(q_sig.encode(), (UDP_IP, UDP_PORT))

        # -- Per-ticker evaluation (reads only from pre-cached objects) ---------
        for sym, data in historical_bars.items():
            bars = data["bars"]
            if len(bars) < 22:
                print(f"[{sym}] Bars: {len(bars)}/22 -- waiting for data.")
                continue

            closes  = [b.close  for b in bars]
            highs   = [b.high   for b in bars]
            lows    = [b.low    for b in bars]
            volumes = [b.volume for b in bars]

            if not closes[-1] or closes[-1] <= 0:
                continue

            current_price = closes[-1]

            # RVOL: compare current 90-min volume vs expected 90-min pace
            current_vol = (
                sum(v for v in volumes[-90:] if v)
                if len(volumes) >= 90 else
                sum(v for v in volumes if v)
            )
            avg_90_vol = data["avg_daily_vol"] * (90 / 390.0)
            rvol       = current_vol / avg_90_vol if avg_90_vol > 0 else 0.0

            chop     = calc_chop_index(highs, lows, closes)
            bb_width = calc_bb_width(closes)

            # REAL momentum detection from IB streaming bars (NOT random)
            direction, momentum_str = detect_momentum(closes)

            dir_label = direction if direction else "--"
            print(
                f"[{sym}] ${current_price:.2f} | CHOP:{chop:.1f} "
                f"| RVOL:{rvol:.2f}x | BB:{bb_width:.2f}% "
                f"| DIR:{dir_label} STR:{momentum_str:.4f}"
            )

            # ── Entry Gate ────────────────────────────────────────────────
            # All 4 conditions must be true:
            #   1. Chop > 60 (choppy/volatile — mean-reversion opportunity)
            #   2. RVOL > 2x (unusual volume — something's happening)
            #   3. BB Width > 1.5% (volatility expanding — premiums are fat)
            #   4. Real directional momentum detected from bar data
            if not (chop > CHOP_THRESHOLD and rvol > RVOL_THRESHOLD and bb_width > BB_WIDTH_THRESHOLD):
                continue

            if direction is None:
                continue  # No clear momentum — don't gamble

            # Cooldown: don't spam the same ticker
            last_fired = last_signal_time.get(sym, 0)
            if (now_epoch - last_fired) < SIGNAL_COOLDOWN_SEC:
                continue

            right = direction  # "C" or "P" from detect_momentum()

            # -- Read from pre-cached streaming ticker (ZERO IB round-trip) ---
            sym_cache = option_cache.get(sym, {})
            cached = sym_cache.get(right)
            if not cached:
                print(f"[{sym}] No pre-cached {right} contract -- skipping.")
                continue

            contract, opt_ticker = cached
            signal_key = sym_cache.get(f"{right}_key", "")

            bid = opt_ticker.bid
            ask = opt_ticker.ask

            if not is_valid_price(bid) or not is_valid_price(ask):
                print(f"[{sym}] {right} quote not ready yet -- skipping.")
                continue
            if ask <= bid:
                continue

            mid         = (bid + ask) / 2.0
            spread_pct  = (ask - bid) / bid
            
            if spread_pct > 0.25:
                print(f"[{sym}] {right} spread too wide: {spread_pct*100:.1f}%. Skipping (no liquidity).")
                continue

            # Spread Scalper: We want to REST at the bid to capture the spread, not cross it!
            limit_price = round(float(bid), 2)

            bid_sz = int(opt_ticker.bidSize) if opt_ticker.bidSize else 0
            ask_sz = int(opt_ticker.askSize) if opt_ticker.askSize else 0

            # Signal format: BUY,key,limit,spread,bid,ask,bidsz,asksz,ts_ms
            signal = (
                f"BUY,{signal_key},{limit_price:.2f},{spread_pct:.4f},"
                f"{bid:.2f},{ask:.2f},{bid_sz},{ask_sz},"
                f"{int(now_epoch * 1000)}"
            )
            sock.sendto(signal.encode(), (UDP_IP, UDP_PORT))
            last_signal_time[sym] = now_epoch
            print(f"[COOKIE MONSTER] >>> SIGNAL: {signal}")


# -- Entry Point --------------------------------------------------------------

async def main() -> None:
    print("=" * 52)
    print("  COOKIE MONSTER  |  Paper Trading  |  Low Latency")
    print(f"  Targets : {', '.join(TICKERS)}")
    print(f"  Window  : 09:35 - 11:15 EST")
    print(f"  Gateway : {IB_HOST}:{IB_PORT}  ClientID={IB_CLIENT_ID}")
    print("=" * 52)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    try:
        print("[COOKIE MONSTER] Connecting to IB Gateway...")
        await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=0)
        print("[COOKIE MONSTER] CONNECTED to IBKR Paper Gateway.")

        ib.reqMarketDataType(1)  # 1=Live, 3=Delayed

        print("[COOKIE MONSTER] Pre-caching all contracts (one-time setup)...")
        await setup_contracts()

        print("[COOKIE MONSTER] Entering strategy loop (zero IB calls per cycle)...")
        await loop_strategy(sock)

    except ConnectionRefusedError:
        print(
            "[COOKIE MONSTER] CONNECTION REFUSED - Is IB Gateway running on port 4002?\n"
            "   Enable 'ActiveX and Socket Clients' in IB Gateway API settings."
        )
    except Exception as e:
        print(f"[COOKIE MONSTER] CRITICAL ERROR: {e}")
        import traceback
        traceback.print_exc()
    finally:
        sock.close()
        if ib.isConnected():
            ib.disconnect()
        print("[COOKIE MONSTER] Session ended.")


if __name__ == "__main__":
    try:
        # create_task() wraps main() as a proper Task so asyncio.wait_for()
        # works correctly on Python 3.14 (bare run_until_complete does not).
        _loop.run_until_complete(_loop.create_task(main()))
    except KeyboardInterrupt:
        print("\n[COOKIE MONSTER] Interrupted. Shutting down.")
    finally:
        _loop.close()
