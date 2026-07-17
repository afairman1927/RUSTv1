"""
No-op Strategy (SCAFFOLD PLACEHOLDER)
=====================================

Emits no live signals. Useful during scaffold phase so the brain loop
runs end-to-end (data ingestion + monitoring + heartbeat) without any
actual entries firing.

Replace with a real strategy module (e.g. `leveraged_momentum.py`) once
the entry/exit logic is defined.
"""

from __future__ import annotations

from typing import List

from ..data.market_snapshot import MarketSnapshot


class Signal:
    def __init__(self, symbol: str, side: str, reason: str, quantity: float = 0.0):
        self.symbol = symbol
        self.side = side              # "BUY" | "SELL_SHORT"
        self.reason = reason
        self.quantity = quantity


class NoopStrategy:
    """Emits no signals. Just prints a heartbeat line each loop for visibility."""

    name = "noop"

    def __init__(self):
        self._loop_count = 0

    def evaluate(self, snapshot: MarketSnapshot) -> List[Signal]:
        self._loop_count += 1
        # Intentionally return no signals — this is scaffold-only.
        return []

    def status(self) -> dict:
        return {
            "name": self.name,
            "loops_evaluated": self._loop_count,
            "note": "Placeholder strategy — no signals will ever fire.",
        }
