"""
BLAZE Trade Journal
===================

Persists trade records to a JSON file at repo root, using the same
sub-second ET-ISO schema as Athena's vix_trades.json so the same
backtest replay pipeline can consume both.

Schema (per trade record):
    entry_timestamp     ET ISO8601 with microseconds
    exit_timestamp      ET ISO8601 with microseconds
    timestamp           back-compat alias for exit_timestamp
    symbol              ticker (e.g. "TQQQ")
    side                "BUY" or "SELL_SHORT"
    quantity            shares/contracts
    entry_price         fill price at entry
    exit_price          fill price at exit (may be None if still open)
    entry_reason        strategy signal that triggered entry
    exit_reason         strategy signal or gate that triggered exit
    pnl                 gross P&L (before commissions)
    hold_seconds        exit_epoch - entry_epoch
    order_id            Public.com order id (or "<paper>" for paper trades)
    strategy            strategy name (e.g. "noop", "leveraged_momentum")

Records that represent SIGNALS ONLY (no execution) get:
    order_id = "<signal-only>"
    exit_timestamp = entry_timestamp
    entry_price / exit_price / pnl = None

That lets us differentiate signal-generation from actual fills in the
same journal for post-hoc analysis.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
logger = logging.getLogger("blaze.trade_journal")


class TradeJournal:
    """Append-only JSON list of trade records."""

    def __init__(self, journal_path: Path):
        self.path = Path(journal_path)
        self._lock = threading.Lock()

    def log(self, record: dict) -> None:
        """Append one trade record. Never raises — logs errors instead."""
        with self._lock:
            try:
                existing = []
                if self.path.exists():
                    with open(self.path, "r", encoding="utf-8") as f:
                        existing = json.load(f)
                existing.append(record)
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "w", encoding="utf-8") as f:
                    json.dump(existing, f, indent=2)
            except Exception as e:
                logger.error(f"[trade_journal] failed to persist trade: {e}")

    def log_signal(
        self,
        symbol: str,
        side: str,
        entry_reason: str,
        strategy: str,
        note: Optional[str] = None,
        extra: Optional[dict] = None,
    ) -> None:
        """Convenience: log a signal-only record (no execution)."""
        ts = datetime.now(ET).isoformat()
        record = {
            "entry_timestamp": ts,
            "exit_timestamp": ts,
            "timestamp": ts,
            "symbol": symbol,
            "side": side,
            "quantity": None,
            "entry_price": None,
            "exit_price": None,
            "entry_reason": entry_reason,
            "exit_reason": "signal_only",
            "pnl": None,
            "hold_seconds": 0,
            "order_id": "<signal-only>",
            "strategy": strategy,
            "note": note,
        }
        if extra:
            record.update(extra)
        self.log(record)

    def log_trade(
        self,
        symbol: str,
        side: str,
        quantity: float,
        entry_price: float,
        exit_price: float,
        entry_reason: str,
        exit_reason: str,
        entry_epoch: float,
        exit_epoch: float,
        order_id: str,
        strategy: str,
        extra: Optional[dict] = None,
    ) -> None:
        """Log a completed round-trip trade with real fills."""
        entry_ts = datetime.fromtimestamp(entry_epoch, ET).isoformat()
        exit_ts = datetime.fromtimestamp(exit_epoch, ET).isoformat()

        # P&L convention: BUY = long, SELL_SHORT = short
        sign = 1 if side.upper() == "BUY" else -1
        pnl = sign * (exit_price - entry_price) * quantity

        record = {
            "entry_timestamp": entry_ts,
            "exit_timestamp": exit_ts,
            "timestamp": exit_ts,
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "entry_price": entry_price,
            "exit_price": exit_price,
            "entry_reason": entry_reason,
            "exit_reason": exit_reason,
            "pnl": round(pnl, 4),
            "hold_seconds": round(exit_epoch - entry_epoch, 3),
            "order_id": order_id,
            "strategy": strategy,
        }
        if extra:
            record.update(extra)
        self.log(record)

    def load_all(self) -> list:
        """Return the full journal as a list of dicts."""
        with self._lock:
            if not self.path.exists():
                return []
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"[trade_journal] failed to read journal: {e}")
                return []

    def summary(self) -> dict:
        """Aggregate stats for the dashboard."""
        trades = self.load_all()
        filled = [t for t in trades if t.get("order_id") != "<signal-only>"]
        wins = [t for t in filled if (t.get("pnl") or 0) > 0]
        losses = [t for t in filled if (t.get("pnl") or 0) < 0]
        total_pnl = sum((t.get("pnl") or 0) for t in filled)
        return {
            "journal_path": str(self.path),
            "total_records": len(trades),
            "filled_trades": len(filled),
            "signal_only": len(trades) - len(filled),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": round(100.0 * len(wins) / len(filled), 1) if filled else 0.0,
            "total_pnl": round(total_pnl, 2),
        }
