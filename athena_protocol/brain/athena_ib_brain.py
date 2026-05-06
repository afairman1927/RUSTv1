"""
Athena IB Brain — Primary Options Signal Engine
────────────────────────────────────────────────
Connects to IB Gateway (paper, port 4002), subscribes to live options chains,
applies Leapfrog / Pivot-Fade momentum strategy, and fires UDP signals to the
Athena Rust execution engine.

Python 3.14 compatible.
FIX: eventkit calls get_event_loop() at import time — we must create the loop
BEFORE importing ib_insync, then run on that same loop.
Client ID = 101 (unique — does NOT collide with Cookie Monster=105 or Engine=100).
"""

import asyncio
import json
import math
import os
import socket
import time
import sys

print("[WARNING] athena_ib_brain.py is DEPRECATED and HARD-DISABLED to prevent SOXS spam. Exiting immediately.")
sys.exit(0)
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from dotenv import load_dotenv

# ── Python 3.14 Fix: create the event loop BEFORE importing eventkit/ib_insync ──
_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)

import sys
from ib_insync import IB, Option, Stock, Index, util  # noqa: E402 — must come after loop setup
util.patchAsyncio()  # Allow nested coroutines inside ib_insync

# ── Windows Console Encoding Fix ─────────────────────────────────────────────
if sys.platform == "win32":
    try:
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')
    except Exception:
        pass

# ── Python 3.14 + nest_asyncio fix: monkey-patch asyncio.wait_for ────────────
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

# ── IBKR Config ───────────────────────────────────────────────────────────────
IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = 101                                    # Unique ID for Brain
IB_ACCOUNT_ID = os.getenv("IB_ACCOUNT_ID", "DUQ248904")

# ── Athena Config ─────────────────────────────────────────────────────────────
UDP_IP   = os.getenv("ATHENA_UDP_IP",  "127.0.0.1")
UDP_PORT = int(os.getenv("ATHENA_UDP_PORT", "5007"))

TARGET_UNDERLYING     = os.getenv("ATHENA_UNDERLYING", "TQQQ").strip().upper()
MAX_OPTION_CONTRACTS  = int(os.getenv("ATHENA_MAX_OPTION_CONTRACTS", "20"))
MIN_BID_SIZE          = int(os.getenv("ATHENA_MIN_BID_SIZE", "10"))
MIN_SPREAD_PCT        = float(os.getenv("ATHENA_MIN_SPREAD_PCT", "0.05"))
MAX_SPREAD_PCT        = float(os.getenv("ATHENA_MAX_SPREAD_PCT", "0.20"))
EXPIRATION_DAYS_AHEAD = int(os.getenv("ATHENA_EXPIRATION_DAYS_AHEAD", "7"))
STRIKE_WIDTH_PCT      = float(os.getenv("ATHENA_STRIKE_WIDTH_PCT", "0.10"))
MIN_OPEN_INTEREST     = int(os.getenv("MIN_OPEN_INTEREST", "100"))

# ── Pivot / Leapfrog Mode ─────────────────────────────────────────────────────
PIVOT_MODE       = os.getenv("ATHENA_PIVOT_MODE", "true").strip().lower() in {"1", "true", "yes"}
DIRECTION_WINDOW = int(os.getenv("ATHENA_DIRECTION_WINDOW", "10"))

# ── Global State ──────────────────────────────────────────────────────────────
ib = IB()

underlying_tickers:          dict = {}  # sym -> Ticker
option_tickers:              dict = {}  # internal_key -> Ticker
contract_metadata:           dict = {}  # internal_key -> {underlying, opt_type, contract}
underlying_direction_history: dict = {}  # sym -> list[float]
last_signal_time:            dict = {}  # sym -> float (timestamp of last order)

OPERATOR_OVERRIDES_PATH = Path(__file__).resolve().parents[1] / "operator_overrides.json"


# ── Helpers ───────────────────────────────────────────────────────────────────

def load_operator_overrides() -> list:
    if not OPERATOR_OVERRIDES_PATH.exists():
        return []
    try:
        with open(OPERATOR_OVERRIDES_PATH, "r") as f:
            data = json.load(f)
        # Support both raw list format and {"overrides": [...]} wrapper
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("overrides", [])
        return []
    except Exception:
        return []


def is_valid_price(value) -> bool:
    """Returns True if value is a finite, positive float (not NaN, not inf, not None)."""
    try:
        return value is not None and math.isfinite(value) and value > 0
    except (TypeError, ValueError):
        return False


def get_underlying_direction(symbol: str) -> str:
    history = underlying_direction_history.get(symbol, [])
    if len(history) < 5:
        return "flat"
    recent = history[-DIRECTION_WINDOW:]
    if len(recent) < 3:
        return "flat"
    x      = np.arange(len(recent))
    y      = np.array(recent, dtype=float)
    slope  = np.polyfit(x, y, 1)[0]
    thresh = recent[-1] * 0.0001  # 0.01% threshold
    if slope > thresh:  return "rising"
    if slope < -thresh: return "falling"
    return "flat"


# ── IB Setup ──────────────────────────────────────────────────────────────────

async def wait_for_price(ticker, timeout_sec: float = 10.0) -> float | None:
    """
    Wait up to `timeout_sec` for a valid mid-price from an IB ticker.
    Returns the price or None on timeout.
    FIX: Replaces the broken `while x != x` NaN spin loop.
    """
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            mid = ticker.midpoint()
            if is_valid_price(mid):
                return mid
            # Fall back to last if midpoint isn't available yet
            if is_valid_price(ticker.last):
                return ticker.last
        except Exception:
            pass
        await asyncio.sleep(0.2)
    return None


def build_internal_key(contract) -> str:
    return (
        f"{contract.symbol}"
        f"{contract.lastTradeDateOrContractMonth}"
        f"{contract.right}"
        f"{int(contract.strike * 1000):08d}"
    )


async def resolve_contracts() -> None:
    """Qualify underlyings, subscribe to tickers, and subscribe to ATM option chains."""
    print("[BRAIN] Resolving contracts and subscribing to market data...")

    overrides = load_operator_overrides()
    watchlist = [TARGET_UNDERLYING]
    for ov in overrides:
        sym = ov.get("ticker")
        if sym and sym not in watchlist:
            watchlist.append(sym)

    active_contracts = []

    for symbol in watchlist:
        # Support indices (^VIX → VIX on CBOE)
        if symbol.startswith("^") or symbol in {"SPX", "VIX", "NDX", "XND"}:
            clean = symbol.lstrip("^")
            underlying = Index(clean, "CBOE", "USD")
        else:
            underlying = Stock(symbol, "SMART", "USD")

        qualified = await ib.qualifyContractsAsync(underlying)
        if not qualified:
            print(f"[BRAIN] ⚠️  Could not qualify {symbol} — skipping.")
            continue

        ticker = ib.reqMktData(underlying, "", False, False)
        underlying_tickers[symbol]           = ticker
        underlying_direction_history[symbol] = []

        print(f"[BRAIN] Fetching options chain for {symbol}...")
        chains = await ib.reqSecDefOptParamsAsync(
            underlying.symbol, "", underlying.secType, underlying.conId
        )
        if not chains:
            print(f"[BRAIN] No option chains found for {symbol}")
            continue

        chain    = next((c for c in chains if c.exchange == "SMART"), chains[0])
        target_d = date.today() + timedelta(days=EXPIRATION_DAYS_AHEAD)
        expirations = sorted(chain.expirations)

        def exp_to_date(s: str) -> date:
            try:
                return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
            except Exception:
                return date.today()

        best_exp = min(expirations, key=lambda x: abs((exp_to_date(x) - target_d).days))

        # Wait for a valid spot price — FIXED: no more `x != x` spin loop
        print(f"[BRAIN] Waiting for live quote on {symbol}...")
        spot = await wait_for_price(ticker, timeout_sec=15.0)
        if spot is None:
            print(f"[BRAIN] ⚠️  No price received for {symbol} after 15s — using delayed data or skipping.")
            # Try delayed data as fallback
            ib.reqMarketDataType(3)
            spot = await wait_for_price(ticker, timeout_sec=10.0)
            ib.reqMarketDataType(1)
            if spot is None:
                print(f"[BRAIN] ❌ Skipping {symbol} — no valid price available.")
                continue

        print(f"[BRAIN] {symbol} spot price: ${spot:.2f}")
        strike_pad = spot * STRIKE_WIDTH_PCT
        strikes    = [s for s in chain.strikes if abs(s - spot) <= strike_pad]

        count = 0
        for strike in strikes:
            for right in ["C", "P"]:
                if count >= MAX_OPTION_CONTRACTS:
                    break
                contract = Option(underlying.symbol, best_exp, strike, right, "SMART")
                active_contracts.append(contract)
                count += 1

    if not active_contracts:
        print("[BRAIN] ⚠️  No option contracts to subscribe. Check market hours and data subscriptions.")
        return

    print(f"[BRAIN] Qualifying {len(active_contracts)} option contracts...")
    qualified = await ib.qualifyContractsAsync(*active_contracts)

    for contract in qualified:
        key = build_internal_key(contract)
        opt_ticker = ib.reqMktData(contract, "", False, False)
        option_tickers[key]    = opt_ticker
        contract_metadata[key] = {
            "underlying": contract.symbol,
            "opt_type":   contract.right,
            "contract":   contract,
        }

    print(f"[BRAIN] Subscribed to {len(option_tickers)} option tickers.")


# ── Main Brain Loop ───────────────────────────────────────────────────────────

async def brain_loop(sock: socket.socket) -> None:
    print("[BRAIN] Entering main loop (500ms cycle)...")

    while True:
        await asyncio.sleep(0.5)

        # Update momentum history for all underlyings
        for symbol, ticker in underlying_tickers.items():
            price = ticker.midpoint() if is_valid_price(ticker.midpoint()) else (
                ticker.last if is_valid_price(ticker.last) else None
            )
            if price is not None:
                hist = underlying_direction_history[symbol]
                hist.append(price)
                if len(hist) > 50:
                    hist.pop(0)

        # Find best signal per underlying
        signals_to_fire: list[tuple[str, str]] = []  # (signal_str, underlying_sym)

        for key, ticker in option_tickers.items():
            bid = ticker.bid
            ask = ticker.ask

            if not is_valid_price(bid) or not is_valid_price(ask):
                continue
            if ask <= bid:
                continue

            meta       = contract_metadata[key]
            underlying = meta["underlying"]
            opt_type   = meta["opt_type"]

            # Spread filter
            spread_pct = (ask - bid) / bid
            if spread_pct < MIN_SPREAD_PCT or spread_pct > MAX_SPREAD_PCT:
                continue

            # Directional pivot-fade filter
            if PIVOT_MODE:
                direction = get_underlying_direction(underlying)
                # Enter AGAINST the move (fade momentum):
                # Underlying rising → buy Puts (calls are expensive, puts are cheap)
                # Underlying falling → buy Calls (puts are expensive, calls are cheap)
                if direction == "rising"  and opt_type != "P": continue
                if direction == "falling" and opt_type != "C": continue
                if direction == "flat":                         continue

            # Aggressive entry: advantage entry at bid - $0.03
            limit_price = max(round(bid - 0.03, 2), 0.01)

            bid_sz = int(ticker.bidSize) if ticker.bidSize else 0
            ask_sz = int(ticker.askSize) if ticker.askSize else 0

            signal = (
                f"BUY,{key},{limit_price:.2f},{spread_pct:.4f},"
                f"{bid:.2f},{ask:.2f},{bid_sz},{ask_sz},"
                f"{int(time.time() * 1000)},1.0"
            )
            signals_to_fire.append((signal, underlying))

        # Dedup: fire at most one signal per underlying per cycle
        seen: set[str] = set()
        for signal, underlying in signals_to_fire:
            if underlying not in seen:
                # Cooldown: wait at least 60 seconds between firing signals for the same underlying
                now_ts = time.time()
                if now_ts - last_signal_time.get(underlying, 0) < 60.0:
                    continue
                last_signal_time[underlying] = now_ts
                
                print(f"[BRAIN] SIGNAL → {signal}")
                sock.sendto(signal.encode(), (UDP_IP, UDP_PORT))
                seen.add(underlying)


# ── Entry Point ───────────────────────────────────────────────────────────────

async def main() -> None:
    print("[BRAIN] Athena IB Brain starting...")
    print(f"[BRAIN] Gateway: {IB_HOST}:{IB_PORT}  Account: {IB_ACCOUNT_ID}  ClientID: {IB_CLIENT_ID}")

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    try:
        # timeout=0 disables the wait_for() wrapper entirely (avoids Py3.14 Task bug)
        await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=0)
        print(f"[BRAIN] CONNECTED to IBKR Account: {IB_ACCOUNT_ID}")

        # Request live market data (1=Live, 3=Delayed)
        ib.reqMarketDataType(1)

        await resolve_contracts()
        await brain_loop(sock)

    except ConnectionRefusedError:
        print(
            "[BRAIN] CONNECTION REFUSED.\n"
            "   -> Is IB Gateway running? Check port 4002 is open in API settings."
        )
    except Exception as e:
        print(f"[BRAIN] CRITICAL ERROR: {e}")
        import traceback
        traceback.print_exc()
    finally:
        sock.close()
        if ib.isConnected():
            ib.disconnect()
        print("[BRAIN] Disconnected.")


if __name__ == "__main__":
    try:
        # create_task() wraps main() as a proper Task so asyncio.wait_for()
        # works correctly on Python 3.14 (bare run_until_complete does not).
        _loop.run_until_complete(_loop.create_task(main()))
    except KeyboardInterrupt:
        print("\n[BRAIN] Interrupted. Shutting down.")
    finally:
        _loop.close()
