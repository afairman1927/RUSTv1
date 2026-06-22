"""
Athena In-Session Learning Layer  —  the "teaches on its toes" spine
=====================================================================
A telemetry + adjustment layer that bolts onto the existing engine WITHOUT
changing how it trades. It is deliberately a separate, optional process: the
brain and tracker run identically whether or not this is ever invoked.

What it does
------------
1. TELEMETRY (read-only)
   - Ingests the trade log the brain already writes (`vix_trades.json`, now
     stamped with `entry_regime` per trade — see brain patch 2026-06-03).
   - Ingests the live regime mirror (`intl_regime_profile.json`).
   - Computes per-regime outcome stats: trade count, win rate, total premium
     P&L, profit factor, average hold.

2. ADJUSTMENT (guardrailed)
   - Proposes a `position_size_mult` per regime, biased toward regimes that are
     actually making money THIS session and away from ones that are bleeding.
   - Every proposal is clamped to hard [MIN, MAX] guardrails. The adjuster
     physically cannot push a knob outside the bounds in GUARDRAILS below.
   - Requires a minimum sample size per regime before it will move anything;
     below that it leaves the knob at its default (no learning on noise — the
     same philosophy as the regime noise-floor fix).

3. MEMORY (durable)
   - Writes proposals + the evidence behind them to `learned_overrides.json`.
   - Every change is timestamped and logged with the before/after value and the
     stats that justified it. Full audit trail; nothing changes silently.

4. ON-CALL
   - `python -m brain.athena_learn`            → run one learn cycle, apply within guardrails
   - `python -m brain.athena_learn --dry-run`  → compute + show proposals, write nothing
   - `python -m brain.athena_learn --report`   → just print the per-regime scoreboard
   - Importable: `from athena_learn import LearningEngine; LearningEngine().learn_now()`
     so the brain (or you) can trigger a cycle mid-session on demand.

Autonomy model: AUTO WITHIN GUARDRAILS. It applies overrides live (writes the
override file the tracker/brain can read) but only inside hard bounds, and logs
every move. It will never flip a kill switch, never widen size beyond MAX, never
act on fewer than MIN_TRADES_PER_REGIME samples.

This is the spine, not the final brain. Tune the guardrails and the scoring
function as you gather live data — the structure is built to be adjusted.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

# ── Paths ────────────────────────────────────────────────────────────────────
_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent
TRADES_LOG       = Path(os.getenv("ATHENA_TRADES_LOG", _REPO / "vix_trades.json"))
REGIME_MIRROR    = Path(os.getenv("ATHENA_INTL_PROFILE_PATH", _REPO / "intl_regime_profile.json"))
OVERRIDES_OUT    = Path(os.getenv("ATHENA_LEARNED_OVERRIDES", _HERE / "learned_overrides.json"))
LEARN_LOG        = Path(os.getenv("ATHENA_LEARN_LOG", _REPO / "_athena_learn.log"))

# ── Guardrails ───────────────────────────────────────────────────────────────
# The adjuster CANNOT move a parameter outside these bounds, full stop. These
# are the hard rails the "auto" autonomy mode lives inside. Widen them only
# deliberately once you trust the layer.
GUARDRAILS: dict[str, dict[str, float]] = {
    # position_size_mult: scales POSITION_CONTRACTS. 1.0 = neutral.
    # Never let the layer size up past 1.25x or starve a regime below 0.40x.
    "position_size_mult": {"min": 0.40, "max": 1.25, "default": 1.0},
}

# Minimum closed trades attributed to a regime before the layer will adjust its
# knob. Below this we have no signal — leave the default (don't learn on noise).
MIN_TRADES_PER_REGIME = int(os.getenv("ATHENA_LEARN_MIN_TRADES", "8"))

# How hard a single learn cycle is allowed to move a knob toward its target.
# 0.25 = move a quarter of the way from current to the score-implied target per
# cycle. Keeps adjustments gradual instead of lurching on one good/bad streak.
LEARN_RATE = float(os.getenv("ATHENA_LEARN_RATE", "0.25"))

# Regimes that must never be sized UP by the learner regardless of P&L — these
# are defensive states where the human-set defaults are intentional caution.
NEVER_SIZE_UP = {"GLOBAL_STRESS", "FLIGHT_TO_QUALITY", "USD_STRESS", "UNKNOWN"}


# ── Logging ──────────────────────────────────────────────────────────────────
def _log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    print(line)
    try:
        with open(LEARN_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ── Telemetry: load + summarise trades ───────────────────────────────────────
def load_trades() -> list[dict[str, Any]]:
    """Load the brain's trade log. Returns [] if absent/unreadable — the layer
    must degrade gracefully, never crash the operator's session."""
    if not TRADES_LOG.exists():
        _log(f"[LEARN] no trade log at {TRADES_LOG} — nothing to learn from yet.")
        return []
    try:
        with open(TRADES_LOG, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError) as e:
        _log(f"[LEARN] trade log unreadable ({e}) — skipping cycle.")
        return []


def summarise_by_regime(trades: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per-regime outcome stats. Uses premium_pnl (the REAL exit-minus-entry
    P&L the brain records), not the directional VIX proxy."""
    buckets: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        regime = t.get("entry_regime", "UNKNOWN") or "UNKNOWN"
        buckets[regime].append(t)

    summary: dict[str, dict[str, Any]] = {}
    for regime, ts in buckets.items():
        pnls = [float(t.get("premium_pnl", 0.0)) for t in ts]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        gross_win = sum(wins)
        gross_loss = abs(sum(losses))
        profit_factor = (gross_win / gross_loss) if gross_loss > 0 else float("inf") if gross_win > 0 else 0.0
        holds = [float(t.get("held_min", 0.0)) for t in ts]
        summary[regime] = {
            "trades": len(ts),
            "win_rate": (len(wins) / len(ts) * 100.0) if ts else 0.0,
            "total_pnl": round(sum(pnls), 2),
            "avg_pnl": round(sum(pnls) / len(ts), 4) if ts else 0.0,
            "profit_factor": round(profit_factor, 2) if profit_factor != float("inf") else 999.0,
            "avg_hold_min": round(sum(holds) / len(holds), 1) if holds else 0.0,
        }
    return summary


# ── Adjustment: score → guardrailed proposal ─────────────────────────────────
def _clamp(value: float, knob: str) -> float:
    g = GUARDRAILS[knob]
    return max(g["min"], min(g["max"], value))


def propose_size_mult(regime: str, stats: dict[str, Any], current: float) -> tuple[float, str]:
    """Propose a new position_size_mult for one regime, clamped to guardrails.

    Scoring logic (intentionally simple — this is the bones):
      - Profit factor > 1.5 and positive total P&L → lean size UP (toward MAX).
      - Negative total P&L → lean size DOWN (toward MIN).
      - In between → drift gently toward neutral (1.0).
    The move is scaled by LEARN_RATE so no single cycle lurches the knob, then
    hard-clamped. NEVER_SIZE_UP regimes can only ever be reduced.

    Returns (new_value, human-readable rationale).
    """
    g = GUARDRAILS["position_size_mult"]
    n = stats["trades"]

    if n < MIN_TRADES_PER_REGIME:
        return current, f"held at {current:.2f} — only {n} trades (< {MIN_TRADES_PER_REGIME} min sample)"

    pf = stats["profit_factor"]
    total = stats["total_pnl"]

    # Pick a target based on performance.
    if total > 0 and pf >= 1.5:
        target = g["max"]
        why = f"winning (PF {pf:.2f}, P&L ${total:+.0f}) → size toward {target:.2f}"
    elif total < 0:
        target = g["min"]
        why = f"losing (PF {pf:.2f}, P&L ${total:+.0f}) → size toward {target:.2f}"
    else:
        target = g["default"]
        why = f"flat (PF {pf:.2f}, P&L ${total:+.0f}) → drift toward neutral {target:.2f}"

    # Defensive regimes never sized up — only the downward target survives.
    if regime in NEVER_SIZE_UP and target > current:
        return current, f"held at {current:.2f} — {regime} is defensive, never sized up"

    # Gradual move toward target, then clamp.
    proposed = current + LEARN_RATE * (target - current)
    proposed = round(_clamp(proposed, "position_size_mult"), 3)
    return proposed, why


# ── Memory: load/save overrides with audit trail ─────────────────────────────
def load_overrides() -> dict[str, Any]:
    if not OVERRIDES_OUT.exists():
        return {"version": 1, "regimes": {}, "history": []}
    try:
        with open(OVERRIDES_OUT, encoding="utf-8") as f:
            d = json.load(f)
        d.setdefault("regimes", {})
        d.setdefault("history", [])
        return d
    except (json.JSONDecodeError, OSError):
        return {"version": 1, "regimes": {}, "history": []}


def save_overrides(ov: dict[str, Any]) -> None:
    tmp = OVERRIDES_OUT.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(ov, f, indent=2)
    os.replace(tmp, OVERRIDES_OUT)  # atomic


# ── The engine ───────────────────────────────────────────────────────────────
class LearningEngine:
    """One learn cycle = ingest trades → score per regime → propose guardrailed
    size mults → (optionally) persist. Call learn_now() from anywhere."""

    def __init__(self, dry_run: bool = False):
        self.dry_run = dry_run

    def scoreboard(self) -> dict[str, dict[str, Any]]:
        return summarise_by_regime(load_trades())

    def learn_now(self) -> dict[str, Any]:
        trades = load_trades()
        summary = summarise_by_regime(trades)
        overrides = load_overrides()
        current_regimes = overrides["regimes"]

        changes: list[dict[str, Any]] = []
        for regime, stats in sorted(summary.items()):
            cur = float(current_regimes.get(regime, {}).get(
                "position_size_mult", GUARDRAILS["position_size_mult"]["default"]))
            new, why = propose_size_mult(regime, stats, cur)
            moved = abs(new - cur) > 1e-6
            if moved:
                changes.append({
                    "regime": regime, "knob": "position_size_mult",
                    "from": cur, "to": new, "rationale": why,
                    "evidence": stats,
                })
                if not self.dry_run:
                    current_regimes[regime] = {
                        "position_size_mult": new,
                        "updated": datetime.now(timezone.utc).isoformat(),
                        "rationale": why,
                        "evidence": stats,
                    }
            _log(f"[LEARN] {regime:18s} size {cur:.2f} → {new:.2f}  ({why})")

        if changes and not self.dry_run:
            overrides["history"].append({
                "ts": datetime.now(timezone.utc).isoformat(),
                "changes": changes,
            })
            # Keep history bounded.
            overrides["history"] = overrides["history"][-200:]
            save_overrides(overrides)
            _log(f"[LEARN] applied {len(changes)} change(s) → {OVERRIDES_OUT.name}")
        elif changes and self.dry_run:
            _log(f"[LEARN] DRY-RUN: {len(changes)} change(s) proposed, nothing written.")
        else:
            _log("[LEARN] no changes — every regime within tolerance or below sample floor.")

        return {"summary": summary, "changes": changes,
                "applied": bool(changes and not self.dry_run)}


# ── Pretty report ────────────────────────────────────────────────────────────
def print_report(summary: dict[str, dict[str, Any]]) -> None:
    if not summary:
        print("No trades logged yet — scoreboard is empty.")
        return
    print()
    print("  Athena per-regime scoreboard")
    print("  " + "=" * 78)
    print(f"  {'Regime':18s} {'Trades':>6s} {'Win%':>6s} {'TotP&L':>10s} "
          f"{'PF':>6s} {'AvgHold':>8s}")
    print("  " + "-" * 78)
    for regime, s in sorted(summary.items(), key=lambda kv: -kv[1]["total_pnl"]):
        print(f"  {regime:18s} {s['trades']:>6d} {s['win_rate']:>5.1f}% "
              f"{s['total_pnl']:>10.2f} {s['profit_factor']:>6.2f} "
              f"{s['avg_hold_min']:>7.1f}m")
    print("  " + "=" * 78)


# ── Read-side helper (for the brain, when you choose to wire it in) ──────────
def learned_size_mult(regime: str) -> float:
    """Return the learned position_size_mult for a regime, or 1.0 (no-op) if no
    override exists. SAFE TO CALL FROM THE BRAIN: always guardrail-clamped, never
    raises, defaults to neutral. Wiring this into live contract sizing is a
    deliberate step — until you do, the learner only *recommends*.

    Example (NOT yet active in the brain):
        from athena_learn import learned_size_mult
        mult = learned_size_mult(self.intl_regime.value)
        contracts = max(1, round(POSITION_CONTRACTS * mult))
    """
    try:
        ov = load_overrides()
        v = float(ov.get("regimes", {}).get(regime, {}).get(
            "position_size_mult", GUARDRAILS["position_size_mult"]["default"]))
        return _clamp(v, "position_size_mult")
    except Exception:
        return GUARDRAILS["position_size_mult"]["default"]


# ── CLI ──────────────────────────────────────────────────────────────────────
def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Athena in-session learning layer")
    ap.add_argument("--dry-run", action="store_true",
                    help="compute + show proposals, write nothing")
    ap.add_argument("--report", action="store_true",
                    help="just print the per-regime scoreboard and exit")
    args = ap.parse_args(argv)

    if args.report:
        print_report(summarise_by_regime(load_trades()))
        return 0

    eng = LearningEngine(dry_run=args.dry_run)
    result = eng.learn_now()
    print_report(result["summary"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
