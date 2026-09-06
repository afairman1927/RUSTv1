"""
L2 Analyst — IBKR order book monitor with Claude interpretation.
================================================================
Subscribes to reqMktData + reqMktDepth for one symbol at a time,
snapshots the book every --interval seconds, and calls Claude to
interpret bid/ask imbalances, accumulation patterns, and momentum
exhaustion. Journals signals when bias or conviction shifts.

Symbol source (in priority order):
  1. --symbol CLI argument (pin to one name)
  2. Latest ENTER recommendation from screener_recommendations.jsonl
     within the last --follow-window minutes (auto-follow screener)

Depth is RATIONED on IBKR: ~3 concurrent lines on the base bundle.
This agent subscribes to exactly ONE symbol at a time. If depth is
denied, it degrades gracefully to L1 (BBO only) and says so.

Outputs:
  _l2_analyst_state.json          live snapshot + last signal (ephemeral)
  l2_analyst_signals.jsonl        append-only journal of material signals

Usage:
  python -m brain.l2_analyst --watch                  # auto-follow screener
  python -m brain.l2_analyst --watch --symbol PLUG    # pin to PLUG
  python -m brain.l2_analyst --once  --symbol PLUG    # one shot
  python -m brain.l2_analyst --self-test              # offline validation
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import zoneinfo

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Paths + env
# ---------------------------------------------------------------------------
_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent

for _ep in [_ROOT / ".env", _ROOT.parent.parent / ".env", _ROOT.parent.parent.parent / ".env"]:
    if _ep.exists():
        load_dotenv(_ep)

sys.path.insert(0, str(_HERE))

from lib.paths import RUST_ROOT
from lib.journal import append_jsonl

ET = zoneinfo.ZoneInfo("America/New_York")

SIGNALS_FILE      = RUST_ROOT / "l2_analyst_signals.jsonl"
STATE_FILE        = RUST_ROOT / "_l2_analyst_state.json"
RECS_FILE         = RUST_ROOT / "screener_recommendations.jsonl"

# ---------------------------------------------------------------------------
# IB config
# ---------------------------------------------------------------------------
IB_HOST       = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT       = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID  = int(os.getenv("L2_ANALYST_CLIENT_ID",
                               str(random.randint(500, 9499))))
DEPTH_LEVELS  = 5
POLL_SEC      = 30           # default snapshot interval
FOLLOW_WIN    = 15           # minutes: how fresh a screener ENTER must be

# ---------------------------------------------------------------------------
# Conviction / signal thresholds
# ---------------------------------------------------------------------------
MIN_CONVICTION_LOG  = 0.55   # journal every signal at or above this
MIN_CONVICTION_ALERT = 0.70  # print loud alert
IMBALANCE_MATERIAL   = 0.20  # bid/ask imbalance shift that counts as "changed"

# ---------------------------------------------------------------------------
# IB helpers (mirror book_gauge._depth_rows pattern)
# ---------------------------------------------------------------------------

def _num(v) -> float:
    try:
        f = float(v)
        return 0.0 if math.isnan(f) else f
    except (TypeError, ValueError):
        return 0.0


def _depth_rows(ticker):
    """Extract (bids, asks) from a reqMktDepth ticker. Returns ([], []) if absent."""
    bids, asks = [], []
    for lvl in (getattr(ticker, "domBids", None) or []):
        px = _num(getattr(lvl, "price", 0))
        sz = _num(getattr(lvl, "size", 0))
        if px and sz:
            bids.append([px, sz])
    for lvl in (getattr(ticker, "domAsks", None) or []):
        px = _num(getattr(lvl, "price", 0))
        sz = _num(getattr(lvl, "size", 0))
        if px and sz:
            asks.append([px, sz])
    return bids, asks


def _build_snapshot(symbol: str, ticker, depth_ticker) -> dict:
    """Combine L1 BBO + L2 depth into the snapshot dict analyze_l2_snapshot expects."""
    bid   = _num(getattr(ticker, "bid",  0))
    ask   = _num(getattr(ticker, "ask",  0))
    last  = _num(getattr(ticker, "last", 0))
    price = last or ((bid + ask) / 2.0) if (bid and ask) else 0.0

    if depth_ticker is not None:
        bids, asks = _depth_rows(depth_ticker)
        tier = "L2"
    else:
        # L1 fallback: use BBO as single-level pseudo-book
        bids = [[bid,  _num(getattr(ticker, "bidSize",  0))]] if bid  else []
        asks = [[ask,  _num(getattr(ticker, "askSize",  0))]] if ask  else []
        tier = "L1"

    return {
        "symbol":  symbol,
        "price":   round(price, 4),
        "bid":     round(bid,   4),
        "ask":     round(ask,   4),
        "bids":    bids[:DEPTH_LEVELS],
        "asks":    asks[:DEPTH_LEVELS],
        "tier":    tier,
        "ts":      datetime.now(timezone.utc).isoformat(),
    }


def _imbalance(snapshot: dict) -> float:
    """Top-of-book bid/ask size imbalance, -1.0 (all ask) to +1.0 (all bid)."""
    bids = snapshot.get("bids", [])
    asks = snapshot.get("asks", [])
    b = sum(row[1] for row in bids) if bids else 0.0
    a = sum(row[1] for row in asks) if asks else 0.0
    total = b + a
    return (b - a) / total if total > 0 else 0.0


def _snapshot_changed(prev: Optional[dict], curr: dict) -> bool:
    """True if the book shifted enough to be worth sending to Claude."""
    if prev is None:
        return True
    prev_imb = _imbalance(prev)
    curr_imb = _imbalance(curr)
    if abs(curr_imb - prev_imb) >= IMBALANCE_MATERIAL:
        return True
    prev_p = prev.get("price", 0)
    curr_p = curr.get("price", 0)
    if prev_p > 0 and abs(curr_p - prev_p) / prev_p >= 0.002:  # 0.2% move
        return True
    return False


# ---------------------------------------------------------------------------
# Screener follow — pick the freshest ENTER recommendation
# ---------------------------------------------------------------------------

def _latest_screener_pick(max_age_min: float = FOLLOW_WIN) -> Optional[str]:
    """Return the top_pick from the most recent ENTER rec, if within max_age_min."""
    if not RECS_FILE.exists():
        return None
    cutoff = time.time() - max_age_min * 60
    best_ts = 0.0
    best_sym = None
    try:
        with open(RECS_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                if rec.get("action") != "ENTER":
                    continue
                sym = rec.get("top_pick")
                if not sym:
                    continue
                try:
                    ts = datetime.fromisoformat(rec["ts"]).timestamp()
                except Exception:
                    continue
                if ts >= cutoff and ts > best_ts:
                    best_ts = ts
                    best_sym = sym
    except Exception:
        return None
    return best_sym


# ---------------------------------------------------------------------------
# Core agent
# ---------------------------------------------------------------------------

class L2Agent:
    """Owns the IB connection and the analysis loop for one symbol at a time."""

    def __init__(self, pin_symbol: Optional[str] = None,
                 interval: int = POLL_SEC,
                 follow_window: float = FOLLOW_WIN):
        self.pin_symbol    = pin_symbol
        self.interval      = interval
        self.follow_window = follow_window

        self._symbol: Optional[str] = None
        self._ticker       = None
        self._depth_ticker = None
        self._prev_snap: Optional[dict] = None
        self._prev_bias    = "NEUTRAL"

        from ib_conn import ResilientIB, Stock
        self._ib_cls = ResilientIB
        self._stock_cls = Stock

    # -- connection management ------------------------------------------------

    def connect(self):
        from ib_conn import ResilientIB
        self.conn = ResilientIB(
            "l2_analyst",
            host=IB_HOST, port=IB_PORT, client_id=IB_CLIENT_ID,
        )
        self.conn.connect_sync()
        self.conn.ib.reqMarketDataType(3)   # live where entitled, delayed otherwise
        print(f"[L2-ANALYST] connected clientId={IB_CLIENT_ID}")

    def disconnect(self):
        try:
            self._unsub()
            self.conn.disconnect()
        except Exception:
            pass

    # -- symbol management ----------------------------------------------------

    def _sub(self, symbol: str) -> bool:
        """Subscribe to market data + depth for symbol. Returns True on success."""
        from ib_conn import Stock
        self._unsub()
        ib = self.conn.ib
        contract = Stock(symbol, "SMART", "USD")
        try:
            quals = ib.qualifyContracts(contract)
            if not quals:
                print(f"[L2-ANALYST] {symbol}: could not qualify contract")
                return False
            contract = quals[0]
        except Exception as e:
            print(f"[L2-ANALYST] {symbol}: qualify failed — {e}")
            return False

        self._ticker = ib.reqMktData(contract, "", False, False)
        try:
            self._depth_ticker = ib.reqMktDepth(
                contract, numRows=DEPTH_LEVELS, isSmartDepth=True)
            print(f"[L2-ANALYST] {symbol}: subscribed L2 depth + L1")
        except Exception as e:
            self._depth_ticker = None
            print(f"[L2-ANALYST] {symbol}: depth unavailable (L1 only) — {e}")

        self._symbol = symbol
        self._prev_snap = None
        return True

    def _unsub(self):
        if self._ticker is None:
            return
        ib = self.conn.ib
        try:
            ib.cancelMktData(self._ticker)
        except Exception:
            pass
        if self._depth_ticker is not None:
            try:
                ib.cancelMktDepth(self._ticker.contract, isSmartDepth=True)
            except Exception:
                pass
        self._ticker = None
        self._depth_ticker = None
        self._symbol = None

    def _current_symbol(self) -> Optional[str]:
        if self.pin_symbol:
            return self.pin_symbol
        return _latest_screener_pick(self.follow_window)

    # -- analysis -------------------------------------------------------------

    def _analyse(self, snapshot: dict) -> Optional[dict]:
        """Sync: call Claude and return result, or None if snapshot unchanged."""
        if not _snapshot_changed(self._prev_snap, snapshot):
            return None
        from claude_analyst import analyze_l2_snapshot
        result = analyze_l2_snapshot(snapshot)
        self._prev_snap = snapshot
        return result

    async def _analyse_async(self, snapshot: dict) -> Optional[dict]:
        """Async variant: use inside asyncio watch loops."""
        if not _snapshot_changed(self._prev_snap, snapshot):
            return None
        from claude_analyst import analyze_l2_snapshot_async
        result = await analyze_l2_snapshot_async(snapshot)
        self._prev_snap = snapshot
        return result

    def _write_state(self, snapshot: dict, result: Optional[dict]) -> None:
        try:
            STATE_FILE.write_text(json.dumps({
                "ts":       datetime.now(timezone.utc).isoformat(),
                "symbol":   snapshot.get("symbol"),
                "tier":     snapshot.get("tier"),
                "snapshot": snapshot,
                "last_signal": result,
            }, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _handle_result(self, result: dict, snapshot: dict) -> None:
        bias      = result.get("bias", "NEUTRAL")
        conviction = float(result.get("conviction", 0.0))
        patterns  = result.get("patterns", [])
        rationale = result.get("rationale", "")
        sym       = snapshot.get("symbol", "?")
        tier      = snapshot.get("tier", "?")
        stamp     = datetime.now(ET).strftime("%H:%M:%S")

        changed = bias != self._prev_bias
        self._prev_bias = bias

        # Always print when bias or conviction crosses the alert floor
        if conviction >= MIN_CONVICTION_ALERT or changed:
            arrow = "▲" if bias == "BUY" else ("▼" if bias == "SELL" else "─")
            print(
                f"[{stamp}] [L2] {sym} ({tier}) {arrow} {bias} "
                f"conv={conviction:.2f} | {','.join(patterns) or 'no patterns'} "
                f"| {rationale}"
            )
            sys.stdout.flush()

        if conviction >= MIN_CONVICTION_LOG:
            rec = {
                "ts":         datetime.now(ET).isoformat(),
                "symbol":     sym,
                "tier":       tier,
                "bias":       bias,
                "conviction": conviction,
                "patterns":   patterns,
                "rationale":  rationale,
                "entry_price": result.get("entry_price"),
                "bid":        snapshot.get("bid"),
                "ask":        snapshot.get("ask"),
                "price":      snapshot.get("price"),
                "imbalance":  round(_imbalance(snapshot), 3),
            }
            try:
                append_jsonl(SIGNALS_FILE, rec)
            except Exception as e:
                print(f"[L2-ANALYST] journal write failed: {e}")

    # -- main loops -----------------------------------------------------------

    def run_once(self) -> Optional[dict]:
        """One connect → subscribe → snapshot → analyse → disconnect cycle."""
        sym = self._current_symbol()
        if not sym:
            print("[L2-ANALYST] no symbol — pass --symbol or start screener agent")
            return None

        self.connect()
        try:
            if not self._sub(sym):
                return None
            self.conn.ib.sleep(2)   # let ticks arrive
            snap = _build_snapshot(sym, self._ticker, self._depth_ticker)
            result = analyze_l2_snapshot(snap) if snap["price"] else None
            if result:
                self._handle_result(result, snap)
                self._write_state(snap, result)
            return result
        finally:
            self.disconnect()

    def run_watch(self) -> None:
        """Sync continuous loop (IB event-loop managed by ib library)."""
        self.connect()
        print(f"[L2-ANALYST] watch mode — interval={self.interval}s  "
              f"(Ctrl-C to stop)")
        sys.stdout.flush()

        try:
            while True:
                desired = self._current_symbol()
                if desired and desired != self._symbol:
                    print(f"[L2-ANALYST] switching → {desired}")
                    self._sub(desired)

                if self._symbol and self._ticker:
                    self.conn.ib.sleep(self.interval)
                    snap = _build_snapshot(
                        self._symbol, self._ticker, self._depth_ticker)
                    if snap["price"]:
                        result = self._analyse(snap)
                        if result:
                            self._handle_result(result, snap)
                            self._write_state(snap, result)
                else:
                    stamp = datetime.now(ET).strftime("%H:%M:%S")
                    print(f"[{stamp}] [L2-ANALYST] waiting for screener pick...")
                    self.conn.ib.sleep(self.interval)

        except KeyboardInterrupt:
            print("\n[L2-ANALYST] interrupted — exiting")
        finally:
            self.disconnect()

    async def run_watch_async(self) -> None:
        """Async continuous loop — uses asyncio.sleep instead of ib.sleep.
        Use only with ib_async (not ib_insync) where the IB socket shares
        the asyncio event loop. Entry point: asyncio.run(agent.run_watch_async()).
        """
        self.connect()
        print(f"[L2-ANALYST] async watch mode — interval={self.interval}s  "
              f"(Ctrl-C to stop)")
        sys.stdout.flush()

        try:
            while True:
                desired = self._current_symbol()
                if desired and desired != self._symbol:
                    print(f"[L2-ANALYST] switching → {desired}")
                    self._sub(desired)

                if self._symbol and self._ticker:
                    await asyncio.sleep(self.interval)
                    snap = _build_snapshot(
                        self._symbol, self._ticker, self._depth_ticker)
                    if snap["price"]:
                        result = await self._analyse_async(snap)
                        if result:
                            self._handle_result(result, snap)
                            self._write_state(snap, result)
                else:
                    stamp = datetime.now(ET).strftime("%H:%M:%S")
                    print(f"[{stamp}] [L2-ANALYST] waiting for screener pick...")
                    await asyncio.sleep(self.interval)

        except KeyboardInterrupt:
            print("\n[L2-ANALYST] interrupted — exiting")
        finally:
            self.disconnect()


# ---------------------------------------------------------------------------
# Standalone (no IB) — import-only path
# ---------------------------------------------------------------------------

def analyze_snapshot_from_file(path: str) -> dict:
    """
    Convenience wrapper: load a JSON snapshot from disk and call Claude.
    Useful for testing with recorded order book data.
    """
    from claude_analyst import analyze_l2_snapshot
    with open(path, encoding="utf-8") as f:
        snap = json.load(f)
    return analyze_l2_snapshot(snap)


# ---------------------------------------------------------------------------
# Self-test (offline, no IB, no API)
# ---------------------------------------------------------------------------

def self_test() -> int:
    print("[L2-ANALYST] running self-test...")

    # 1) _depth_rows with synthetic ticker
    class FakeLevel:
        def __init__(self, price, size):
            self.price = price
            self.size = size

    class FakeTicker:
        domBids = [FakeLevel(10.00, 500), FakeLevel(9.99, 200)]
        domAsks = [FakeLevel(10.01, 300), FakeLevel(10.02, 150)]
        bid = 10.00; ask = 10.01; last = 10.005
        bidSize = 500; askSize = 300

    t = FakeTicker()
    bids, asks = _depth_rows(t)
    assert len(bids) == 2 and bids[0] == [10.00, 500.0], f"bids wrong: {bids}"
    assert len(asks) == 2 and asks[0] == [10.01, 300.0], f"asks wrong: {asks}"
    print("[OK] _depth_rows extracts domBids/domAsks correctly")

    # 2) _build_snapshot L2 tier
    snap = _build_snapshot("TEST", t, t)
    assert snap["tier"] == "L2"
    assert snap["symbol"] == "TEST"
    assert len(snap["bids"]) == 2
    print("[OK] _build_snapshot produces L2 tier snapshot")

    # 3) _build_snapshot L1 fallback (no depth ticker)
    snap_l1 = _build_snapshot("TEST", t, None)
    assert snap_l1["tier"] == "L1"
    assert len(snap_l1["bids"]) == 1   # single BBO level
    print("[OK] _build_snapshot degrades to L1 without depth ticker")

    # 4) imbalance calculation
    imb = _imbalance(snap)
    # bids: 700 total, asks: 450 total → imbalance = (700-450)/(700+450) ≈ +0.217
    expected = (700 - 450) / (700 + 450)
    assert abs(imb - expected) < 0.001, f"imbalance {imb:.3f} != {expected:.3f}"
    print(f"[OK] imbalance={imb:+.3f} (bid-heavy, expected positive)")

    # 5) _snapshot_changed logic
    assert _snapshot_changed(None, snap)
    print("[OK] None prev always triggers change")
    assert not _snapshot_changed(snap, snap)   # identical → no change
    print("[OK] identical snapshots don't trigger change")

    # large imbalance shift → triggers
    snap2 = dict(snap)
    snap2["bids"] = [[10.00, 10]]   # tiny bid vs big ask — imbalance flips
    snap2["asks"] = [[10.01, 900]]
    assert _snapshot_changed(snap, snap2)
    print("[OK] imbalance shift >= MATERIAL triggers change")

    # 6) screener follow — file missing → None
    result = _latest_screener_pick(max_age_min=1)
    # (RECS_FILE may or may not exist; just check it doesn't crash)
    print(f"[OK] _latest_screener_pick returned {result!r} without crash")

    print("[PASS] l2_analyst self-test complete")
    return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Athena L2 analyst")
    ap.add_argument("--watch",         action="store_true",
                    help="continuous watch loop")
    ap.add_argument("--once",          action="store_true",
                    help="one snapshot cycle, then exit")
    ap.add_argument("--self-test",     action="store_true",
                    help="offline gate validation (no IB)")
    ap.add_argument("--symbol",        default=None,
                    help="pin to this symbol; overrides screener follow")
    ap.add_argument("--interval",      type=int, default=POLL_SEC,
                    help=f"snapshot interval seconds (default {POLL_SEC})")
    ap.add_argument("--follow-window", type=float, default=FOLLOW_WIN,
                    help=f"max age (min) of screener rec to follow (default {FOLLOW_WIN})")
    args = ap.parse_args()

    if args.self_test:
        sys.exit(self_test())
    elif args.once:
        agent = L2Agent(pin_symbol=args.symbol, interval=args.interval,
                        follow_window=args.follow_window)
        result = agent.run_once()
        if result:
            print(json.dumps(result, indent=2))
    elif args.watch:
        agent = L2Agent(pin_symbol=args.symbol, interval=args.interval,
                        follow_window=args.follow_window)
        agent.run_watch()
    else:
        ap.print_help()
