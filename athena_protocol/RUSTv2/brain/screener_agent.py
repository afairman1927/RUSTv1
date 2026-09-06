"""
Screener Agent — autonomous equity mean-reversion monitor.
==========================================================
Polls the live screener state, gates by regime and symbol, calls
Claude for prioritisation, and journals high-conviction recommendations.

Designed to run alongside vix_mean_revert_brain.py and
mean_reversion_screener.py (--watch). It does NOT open orders — it
is a recommendation layer. Order routing is still vix_mean_revert_brain's
scanner_alt_loop, which reads from the same live state.

Gates applied:
  - Regime: skip GLOBAL_DECOUPLE (38.7% WR), RECOVERY_RALLY (25% WR)
  - Symbols: skip MARA (-$10.54 drag)
  - no_go flag: skip cost >= edge
  - Cooldown: no re-alert for the same symbol within COOLDOWN_MIN minutes

Usage:
  python -m brain.screener_agent --watch        # continuous (default 30s poll)
  python -m brain.screener_agent --once         # one shot, print and exit
  python -m brain.screener_agent --self-test    # offline validation
  python -m brain.screener_agent --watch --interval 60
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import zoneinfo

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent

for _ep in [_ROOT / ".env", _ROOT.parent.parent / ".env", _ROOT.parent.parent.parent / ".env"]:
    if _ep.exists():
        load_dotenv(_ep)

sys.path.insert(0, str(_HERE))

from lib.paths import MR_LIVE_STATE, MR_TRIGGERS, RUST_ROOT
from lib.journal import append_jsonl

ET = zoneinfo.ZoneInfo("America/New_York")

RECS_FILE = RUST_ROOT / "screener_recommendations.jsonl"

# ---------------------------------------------------------------------------
# Gate constants
# ---------------------------------------------------------------------------
POLL_INTERVAL_SEC  = 30
COOLDOWN_MIN       = 30       # min gap before re-alerting the same symbol

GATED_REGIMES = {
    "GLOBAL_DECOUPLE",   # 38.7% WR — not worth it
    "RECOVERY_RALLY",    # 25.0% WR — avoid entirely
}

EXCLUDED_SYMBOLS = {
    "MARA",   # -$10.54 persistent drag
}

MIN_NET_EDGE_PCT = 0.10   # skip if net edge after cost < 0.10%

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_live_state() -> dict | None:
    try:
        if not MR_LIVE_STATE.exists():
            return None
        with open(MR_LIVE_STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _filter_triggers(state: dict, last_alert: dict) -> list:
    """Return symbols that pass all gates and are not in cooldown."""
    regime = state.get("regime", "UNKNOWN")
    if regime in GATED_REGIMES:
        return []
    now = time.time()
    out = []
    for sym in state.get("symbols", []):
        name = sym.get("symbol", "")
        if sym.get("status") != "TRIGGER":
            continue
        if name in EXCLUDED_SYMBOLS:
            continue
        if sym.get("no_go"):
            continue
        if float(sym.get("net_expected_move_pct") or 0) < MIN_NET_EDGE_PCT:
            continue
        cooldown_elapsed = (now - last_alert.get(name, 0)) / 60.0
        if cooldown_elapsed < COOLDOWN_MIN:
            continue
        out.append(sym)
    return out


def _rth_now() -> bool:
    """True if current ET time is within regular trading hours."""
    t = datetime.now(ET)
    if t.weekday() >= 5:   # Saturday / Sunday
        return False
    hour_min = t.hour * 60 + t.minute
    return 570 <= hour_min <= 960   # 09:30–16:00


def _print_rec(result: dict, regime: str) -> None:
    action = result.get("action", "STAND_DOWN")
    top    = result.get("top_pick") or "-"
    conv   = result.get("conviction", 0.0)
    rat    = result.get("rationale", "")
    flags  = ",".join(result.get("gate_flags", [])) or "none"
    ranked = ",".join(result.get("ranked", [])[:4]) or "-"
    stamp  = datetime.now(ET).strftime("%H:%M:%S")
    print(
        f"[{stamp}] [SCREENER-AGENT] {action} | top={top} conv={conv:.2f} "
        f"regime={regime} ranked=[{ranked}] flags=[{flags}] | {rat}"
    )
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# Core loop
# ---------------------------------------------------------------------------

def run_once(verbose: bool = True) -> dict | None:
    """
    One poll cycle. Returns the recommendation dict or None if nothing fired.
    Safe to call from external code.
    """
    from claude_analyst import analyze_screener_results

    state = _load_live_state()
    if state is None:
        if verbose:
            print("[SCREENER-AGENT] live state not found — is the screener running?")
        return None

    regime = state.get("regime", "UNKNOWN")

    if regime in GATED_REGIMES:
        if verbose:
            stamp = datetime.now(ET).strftime("%H:%M:%S")
            print(f"[{stamp}] [SCREENER-AGENT] regime={regime} GATED — standing down")
        return None

    # Pass ALL non-gated symbols (including STRETCHED) to Claude so it has
    # context, but only symbols with status=TRIGGER and no_go=False for
    # entry consideration.
    triggers = [
        s for s in state.get("symbols", [])
        if s.get("symbol") not in EXCLUDED_SYMBOLS and not s.get("no_go")
    ]
    # Mark which are actual triggers vs just stretched
    entry_candidates = [
        s for s in triggers
        if s.get("status") == "TRIGGER"
        and float(s.get("net_expected_move_pct") or 0) >= MIN_NET_EDGE_PCT
    ]

    if not entry_candidates:
        if verbose:
            stamp = datetime.now(ET).strftime("%H:%M:%S")
            print(f"[{stamp}] [SCREENER-AGENT] regime={regime} — no clean triggers")
        return None

    screener_state = {
        "regime": regime,
        "ts":     state.get("ts"),
        "entry_candidates": entry_candidates,
        "context_symbols":  triggers[:10],   # top 10 for context
    }
    result = analyze_screener_results(screener_state)

    if verbose:
        _print_rec(result, regime)

    return result


async def watch_loop(interval: int = POLL_INTERVAL_SEC) -> None:
    """Async continuous polling loop. Journals every ENTER/WATCH recommendation."""
    from claude_analyst import analyze_screener_results_async

    last_alert: dict[str, float] = {}   # symbol -> epoch of last recommendation
    print(f"[SCREENER-AGENT] watch mode — polling every {interval}s  "
          f"(Ctrl-C to stop)")
    sys.stdout.flush()

    while True:
        try:
            state = _load_live_state()
            if state is None:
                await asyncio.sleep(interval)
                continue

            regime = state.get("regime", "UNKNOWN")

            if regime in GATED_REGIMES:
                await asyncio.sleep(interval)
                continue

            triggers = _filter_triggers(state, last_alert)
            if not triggers:
                await asyncio.sleep(interval)
                continue

            # Include stretched context so Claude has the full picture
            context = [
                s for s in state.get("symbols", [])
                if s.get("symbol") not in EXCLUDED_SYMBOLS
                and not s.get("no_go")
                and s.get("status") in ("TRIGGER", "STRETCHED")
            ]
            screener_state = {
                "regime": regime,
                "ts":     state.get("ts"),
                "entry_candidates": triggers,
                "context_symbols":  context[:10],
            }

            result = await analyze_screener_results_async(screener_state)
            _print_rec(result, regime)

            if result.get("action") in ("ENTER", "WATCH"):
                rec = {
                    "ts":     datetime.now(ET).isoformat(),
                    "regime": regime,
                    **result,
                    "trigger_symbols": [s["symbol"] for s in triggers],
                }
                try:
                    append_jsonl(RECS_FILE, rec)
                except Exception as e:
                    print(f"[SCREENER-AGENT] journal write failed: {e}")

                # Update cooldowns for alerted symbols
                now = time.time()
                for sym in triggers:
                    last_alert[sym["symbol"]] = now

        except KeyboardInterrupt:
            print("\n[SCREENER-AGENT] interrupted — exiting")
            break
        except Exception as e:
            stamp = datetime.now(ET).strftime("%H:%M:%S")
            print(f"[{stamp}] [SCREENER-AGENT] error in loop: {e}")

        await asyncio.sleep(interval)


# ---------------------------------------------------------------------------
# Self-test
# ---------------------------------------------------------------------------

def self_test() -> int:
    print("[SCREENER-AGENT] running self-test...")

    # 1) Gate logic
    fake_state = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "regime": "GLOBAL_DECOUPLE",
        "symbols": [
            {"symbol": "PLUG", "status": "TRIGGER", "no_go": False,
             "net_expected_move_pct": 0.55, "z_now": -2.1},
        ],
    }
    last: dict = {}
    triggers = _filter_triggers(fake_state, last)
    assert triggers == [], f"GLOBAL_DECOUPLE should gate PLUG, got {triggers}"
    print("[OK] GLOBAL_DECOUPLE gate blocks trigger")

    # 2) MARA exclusion
    fake_state["regime"] = "GLOBAL_RISK_ON"
    fake_state["symbols"][0]["symbol"] = "MARA"
    triggers = _filter_triggers(fake_state, last)
    assert triggers == [], f"MARA should be excluded, got {triggers}"
    print("[OK] MARA exclusion works")

    # 3) no_go flag
    fake_state["symbols"][0]["symbol"] = "SNAP"
    fake_state["symbols"][0]["no_go"] = True
    triggers = _filter_triggers(fake_state, last)
    assert triggers == [], f"no_go=True should block, got {triggers}"
    print("[OK] no_go gate works")

    # 4) Clean trigger passes
    fake_state["symbols"][0]["no_go"] = False
    triggers = _filter_triggers(fake_state, last)
    assert len(triggers) == 1 and triggers[0]["symbol"] == "SNAP"
    print("[OK] clean trigger passes all gates")

    # 5) Cooldown
    last["SNAP"] = time.time() - 5 * 60   # 5 min ago, still in 30-min cooldown
    triggers = _filter_triggers(fake_state, last)
    assert triggers == [], "cooldown should suppress re-alert"
    print("[OK] cooldown suppresses re-alert within window")

    last["SNAP"] = time.time() - 31 * 60  # 31 min ago, cooldown expired
    triggers = _filter_triggers(fake_state, last)
    assert len(triggers) == 1
    print("[OK] cooldown expires after COOLDOWN_MIN")

    print("[PASS] screener_agent self-test complete")
    return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Athena screener agent")
    ap.add_argument("--watch",     action="store_true", help="continuous polling loop")
    ap.add_argument("--once",      action="store_true", help="one shot and exit")
    ap.add_argument("--self-test", action="store_true", help="offline validation")
    ap.add_argument("--interval",  type=int, default=POLL_INTERVAL_SEC,
                    help=f"poll interval seconds (default {POLL_INTERVAL_SEC})")
    args = ap.parse_args()

    if args.self_test:
        sys.exit(self_test())
    elif args.once:
        result = run_once(verbose=True)
        if result:
            print(json.dumps(result, indent=2))
    elif args.watch:
        asyncio.run(watch_loop(interval=args.interval))
    else:
        ap.print_help()
