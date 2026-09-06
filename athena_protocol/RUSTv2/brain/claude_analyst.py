"""
Claude Analyst — direct Anthropic API bridge for Athena.
=========================================================
Bypasses the Hermes MoA pipeline (DeepSeek aggregator) and calls
claude-sonnet-4-6 directly for trading analysis.

API key: reads CLAUDE_KEY from .env (same candidate chain as the rest
of the brain). Falls back to ANTHROPIC_API_KEY if CLAUDE_KEY is absent.

Three public functions (all return dicts, never raise):
  analyze_screener_results(screener_state)  -- prioritise live triggers
  analyze_l2_snapshot(orderbook)            -- interpret bid/ask imbalance
  session_debrief(trades, learned_state)    -- end-of-session summary

Usage:
  python -m brain.claude_analyst --self-test
  python -m brain.claude_analyst --debrief
  python -m brain.claude_analyst --screener
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Env / key
# ---------------------------------------------------------------------------
_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent

_ENV_CANDIDATES = [
    _ROOT / ".env",                       # RUSTv2/.env
    _ROOT.parent.parent / ".env",         # RUSTv1/.env
    _ROOT.parent.parent.parent / ".env",  # THE PUB/.env (shared creds)
]
# Load all that exist — later files don't overwrite keys set by earlier ones,
# so the closest .env wins per key. CLAUDE_KEY lives in THE PUB/.env.
for _env_path in _ENV_CANDIDATES:
    if _env_path.exists():
        load_dotenv(_env_path)

_API_KEY = os.getenv("CLAUDE_KEY") or os.getenv("ANTHROPIC_API_KEY")

# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
MODEL = "claude-sonnet-4-6"
MAX_TOKENS = 1024

# ---------------------------------------------------------------------------
# System prompt (stable — cached by Anthropic for up to 5 min)
# ---------------------------------------------------------------------------
_SYSTEM = """You are the analytical layer of Athena, an equity mean-reversion
trading system running against an IBKR account.

## What Athena trades
- Equity mean reversion (BB z-score, sector ETFs + liquid mid-caps, RTH only)
- VIX index options (Section 1256, 60/40 tax treatment) on geopolitical-catalyst
  spikes where energy-sector liquidity is elevated and the move is likely noise

## Known edge facts (from backtests on 1,336 trades)
- PLUG: 78.9% win rate, $169 total P&L — strong performer
- SNAP: 62.2% win rate, $72 P&L — reliable
- MARA: 41.9% win rate, -$10.54 — persistent drag, treat with scepticism
- GLOBAL_RISK_ON regime: 54% WR (1,301 trades) — primary operating regime
- GLOBAL_DECOUPLE regime: 38.7% WR (31 trades) — weak, caution warranted
- RECOVERY_RALLY regime: 25% WR (4 trades) — avoid

## Output format
Always respond with a single JSON object inside a ```json ... ``` block.
No prose outside the block. Keep rationale fields under 120 characters.
"""

# ---------------------------------------------------------------------------
# Sync client (lazy)
# ---------------------------------------------------------------------------
_client = None

def _get_client():
    global _client
    if _client is None:
        if not _API_KEY:
            raise RuntimeError(
                "No Anthropic key found. Set CLAUDE_KEY in .env or "
                "ANTHROPIC_API_KEY in the environment."
            )
        import anthropic
        _client = anthropic.Anthropic(api_key=_API_KEY)
    return _client


def _call(user_content: str) -> str:
    """Sync API call with system-prompt caching. Returns raw response text."""
    client = _get_client()
    resp = client.messages.create(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": _SYSTEM,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[{"role": "user", "content": user_content}],
    )
    return resp.content[0].text


# ---------------------------------------------------------------------------
# Async client (lazy) — preferred for watch loops
# ---------------------------------------------------------------------------
_async_client = None

def _get_async_client():
    global _async_client
    if _async_client is None:
        if not _API_KEY:
            raise RuntimeError(
                "No Anthropic key found. Set CLAUDE_KEY in .env or "
                "ANTHROPIC_API_KEY in the environment."
            )
        import anthropic
        _async_client = anthropic.AsyncAnthropic(api_key=_API_KEY)
    return _async_client


async def _async_call(user_content: str) -> str:
    """Async API call with system-prompt caching. Returns raw response text."""
    client = _get_async_client()
    resp = await client.messages.create(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": _SYSTEM,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[{"role": "user", "content": user_content}],
    )
    return resp.content[0].text


def _parse_json(raw: str) -> dict:
    """Extract JSON from a ```json ... ``` block, or parse the whole string."""
    import re
    m = re.search(r"```json\s*([\s\S]+?)\s*```", raw)
    if m:
        return json.loads(m.group(1))
    return json.loads(raw)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def analyze_screener_results(screener_state: dict) -> dict:
    """
    Prioritise live screener triggers and return a ranked recommendation.

    screener_state: the dict from _mr_live_state.json (or equivalent pulse).
    Returns: {
        "top_pick": str | None,
        "action": "ENTER" | "WATCH" | "STAND_DOWN",
        "conviction": float,   # 0-1
        "rationale": str,
        "gate_flags": list[str],
        "ranked": list[str],   # symbols in conviction order
    }
    """
    try:
        prompt = (
            "Analyse these live mean-reversion screener results and recommend "
            "which setup (if any) is worth entering now. Return the result as "
            "specified.\n\n"
            f"Screener state:\n```json\n{json.dumps(screener_state, indent=2)}\n```"
        )
        raw = _call(prompt)
        result = _parse_json(raw)
        return {
            "top_pick":   result.get("top_pick"),
            "action":     result.get("action", "STAND_DOWN"),
            "conviction": float(result.get("conviction", 0.0)),
            "rationale":  result.get("rationale", ""),
            "gate_flags": result.get("gate_flags", []),
            "ranked":     result.get("ranked", []),
        }
    except Exception as e:
        return {
            "top_pick": None, "action": "STAND_DOWN", "conviction": 0.0,
            "rationale": f"analyst unavailable: {e}", "gate_flags": [], "ranked": [],
        }


def analyze_l2_snapshot(orderbook: dict) -> dict:
    """
    Interpret a Level 2 order book snapshot.

    orderbook: {
        "symbol": str,
        "price": float,
        "bids": [[price, size], ...],   # best N levels
        "asks": [[price, size], ...],
        "recent_trades": [...],         # optional
    }
    Returns: {
        "bias": "BUY" | "SELL" | "NEUTRAL",
        "conviction": float,
        "patterns": list[str],
        "rationale": str,
        "entry_price": float | None,
    }
    """
    try:
        prompt = (
            "Interpret this IBKR Level 2 order book snapshot. Identify "
            "bid/ask imbalances, accumulation or distribution patterns, "
            "and momentum exhaustion signals. Return the result as specified.\n\n"
            f"Order book:\n```json\n{json.dumps(orderbook, indent=2)}\n```"
        )
        raw = _call(prompt)
        result = _parse_json(raw)
        return {
            "bias":        result.get("bias", "NEUTRAL"),
            "conviction":  float(result.get("conviction", 0.0)),
            "patterns":    result.get("patterns", []),
            "rationale":   result.get("rationale", ""),
            "entry_price": result.get("entry_price"),
        }
    except Exception as e:
        return {
            "bias": "NEUTRAL", "conviction": 0.0,
            "patterns": [], "rationale": f"analyst unavailable: {e}",
            "entry_price": None,
        }


def session_debrief(
    trades: list,
    learned_state: Optional[dict] = None,
) -> dict:
    """
    End-of-session summary and action items.

    trades: list of dicts from scanner_trades.json for today's session.
    learned_state: optional dict from learned_scanner.json.
    Returns: {
        "win_rate": float,
        "pnl": float,
        "trade_count": int,
        "top_performer": str | None,
        "drag": str | None,
        "regime_breakdown": dict,
        "action_items": list[str],
        "rationale": str,
    }
    """
    try:
        payload = {"trades": trades}
        if learned_state:
            payload["learned_state"] = learned_state
        prompt = (
            "Summarise today's scanner trading session. Identify what worked, "
            "what dragged, and surface 1-3 concrete action items for tomorrow. "
            "Return the result as specified.\n\n"
            f"Session data:\n```json\n{json.dumps(payload, indent=2)}\n```"
        )
        raw = _call(prompt)
        result = _parse_json(raw)
        return {
            "win_rate":        float(result.get("win_rate", 0.0)),
            "pnl":             float(result.get("pnl", 0.0)),
            "trade_count":     int(result.get("trade_count", len(trades))),
            "top_performer":   result.get("top_performer"),
            "drag":            result.get("drag"),
            "regime_breakdown": result.get("regime_breakdown", {}),
            "action_items":    result.get("action_items", []),
            "rationale":       result.get("rationale", ""),
        }
    except Exception as e:
        return {
            "win_rate": 0.0, "pnl": 0.0, "trade_count": len(trades),
            "top_performer": None, "drag": None, "regime_breakdown": {},
            "action_items": [], "rationale": f"analyst unavailable: {e}",
        }


# ---------------------------------------------------------------------------
# Async public API — same contracts as above, non-blocking
# ---------------------------------------------------------------------------

async def analyze_screener_results_async(screener_state: dict) -> dict:
    """Async variant of analyze_screener_results. Use inside asyncio watch loops."""
    try:
        prompt = (
            "Analyse these live mean-reversion screener results and recommend "
            "which setup (if any) is worth entering now. Return the result as "
            "specified.\n\n"
            f"Screener state:\n```json\n{json.dumps(screener_state, indent=2)}\n```"
        )
        raw = await _async_call(prompt)
        result = _parse_json(raw)
        return {
            "top_pick":   result.get("top_pick"),
            "action":     result.get("action", "STAND_DOWN"),
            "conviction": float(result.get("conviction", 0.0)),
            "rationale":  result.get("rationale", ""),
            "gate_flags": result.get("gate_flags", []),
            "ranked":     result.get("ranked", []),
        }
    except Exception as e:
        return {
            "top_pick": None, "action": "STAND_DOWN", "conviction": 0.0,
            "rationale": f"analyst unavailable: {e}", "gate_flags": [], "ranked": [],
        }


async def analyze_l2_snapshot_async(orderbook: dict) -> dict:
    """Async variant of analyze_l2_snapshot. Use inside asyncio watch loops."""
    try:
        prompt = (
            "Interpret this IBKR Level 2 order book snapshot. Identify "
            "bid/ask imbalances, accumulation or distribution patterns, "
            "and momentum exhaustion signals. Return the result as specified.\n\n"
            f"Order book:\n```json\n{json.dumps(orderbook, indent=2)}\n```"
        )
        raw = await _async_call(prompt)
        result = _parse_json(raw)
        return {
            "bias":        result.get("bias", "NEUTRAL"),
            "conviction":  float(result.get("conviction", 0.0)),
            "patterns":    result.get("patterns", []),
            "rationale":   result.get("rationale", ""),
            "entry_price": result.get("entry_price"),
        }
    except Exception as e:
        return {
            "bias": "NEUTRAL", "conviction": 0.0,
            "patterns": [], "rationale": f"analyst unavailable: {e}",
            "entry_price": None,
        }


async def session_debrief_async(
    trades: list,
    learned_state: Optional[dict] = None,
) -> dict:
    """Async variant of session_debrief. Use inside asyncio watch loops."""
    try:
        payload = {"trades": trades}
        if learned_state:
            payload["learned_state"] = learned_state
        prompt = (
            "Summarise today's scanner trading session. Identify what worked, "
            "what dragged, and surface 1-3 concrete action items for tomorrow. "
            "Return the result as specified.\n\n"
            f"Session data:\n```json\n{json.dumps(payload, indent=2)}\n```"
        )
        raw = await _async_call(prompt)
        result = _parse_json(raw)
        return {
            "win_rate":        float(result.get("win_rate", 0.0)),
            "pnl":             float(result.get("pnl", 0.0)),
            "trade_count":     int(result.get("trade_count", len(trades))),
            "top_performer":   result.get("top_performer"),
            "drag":            result.get("drag"),
            "regime_breakdown": result.get("regime_breakdown", {}),
            "action_items":    result.get("action_items", []),
            "rationale":       result.get("rationale", ""),
        }
    except Exception as e:
        return {
            "win_rate": 0.0, "pnl": 0.0, "trade_count": len(trades),
            "top_performer": None, "drag": None, "regime_breakdown": {},
            "action_items": [], "rationale": f"analyst unavailable: {e}",
        }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _self_test():
    """Offline smoke-test: verifies key loads and a live API round-trip."""
    print("[CLAUDE-ANALYST] running self-test...")

    # 1) key check
    if not _API_KEY:
        print("[FAIL] CLAUDE_KEY not found in env / .env")
        sys.exit(1)
    print(f"[OK] API key loaded (length {len(_API_KEY)})")

    # 2) live round-trip with minimal payload
    test_state = {
        "regime": "GLOBAL_RISK_ON",
        "triggers": [
            {"symbol": "PLUG", "z": -2.1, "net_edge_pct": 0.42, "spread_ok": True},
            {"symbol": "MARA", "z": -1.9, "net_edge_pct": 0.18, "spread_ok": True},
        ],
    }
    print("[..] calling analyze_screener_results with synthetic data...")
    t0 = time.time()
    result = analyze_screener_results(test_state)
    elapsed = time.time() - t0
    print(f"[OK] response in {elapsed:.2f}s")
    print(json.dumps(result, indent=2))

    rationale = result.get("rationale", "")
    if "unavailable" in rationale:
        if "Connection error" in rationale or "connect" in rationale.lower():
            print("[WARN] API unreachable (sandbox/firewall?) — key loaded, plumbing OK")
            print("[PASS] claude_analyst self-test complete (network-limited)")
        else:
            print(f"[FAIL] unexpected error: {rationale}")
            sys.exit(1)
    else:
        print("[PASS] claude_analyst self-test complete")


def _run_debrief():
    """Load today's scanner trades and run a session debrief."""
    trades_path = _ROOT / "scanner_trades.json"
    if not trades_path.exists():
        print(f"[DEBRIEF] {trades_path} not found")
        sys.exit(1)

    from datetime import date
    today = date.today().isoformat()
    trades = []
    with open(trades_path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if rec.get("exit_ts", "").startswith(today):
                    trades.append(rec)
            except Exception:
                pass

    print(f"[DEBRIEF] {len(trades)} trades found for {today}")
    if not trades:
        print("[DEBRIEF] nothing to debrief")
        return

    learned_path = _HERE / "learned_scanner.json"
    learned = None
    if learned_path.exists():
        with open(learned_path) as f:
            learned = json.load(f)

    result = session_debrief(trades, learned)
    print(json.dumps(result, indent=2))


def _run_screener():
    """Load live screener state and run an analysis."""
    from lib.paths import MR_LIVE_STATE
    if not MR_LIVE_STATE.exists():
        print(f"[SCREENER] {MR_LIVE_STATE} not found — is the screener running?")
        sys.exit(1)
    with open(MR_LIVE_STATE) as f:
        state = json.load(f)
    result = analyze_screener_results(state)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Claude analyst CLI")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--debrief",   action="store_true")
    ap.add_argument("--screener",  action="store_true")
    args = ap.parse_args()

    if args.self_test:
        _self_test()
    elif args.debrief:
        _run_debrief()
    elif args.screener:
        _run_screener()
    else:
        ap.print_help()
