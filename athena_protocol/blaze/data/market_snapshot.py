"""
BLAZE Market Snapshot
=====================

Rolling state for the leveraged/inverse universe BLAZE trades.

Not the same shape as Athena's VolSnapshot (which is single-instrument
VIX-focused). This tracks a MULTI-symbol universe (TQQQ, SPXL, SVXY,
etc.) with per-symbol rolling buffers.

Wire subscribe_bars() from AlpacaMarketData -> snapshot.ingest_bar() to
keep this live.
"""

from __future__ import annotations

import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional


@dataclass
class SymbolState:
    symbol: str
    last_price: float = 0.0
    last_bar_ts: Optional[str] = None
    last_bar_epoch: float = 0.0
    close_buffer: Deque[float] = field(default_factory=lambda: deque(maxlen=60))
    volume_buffer: Deque[int] = field(default_factory=lambda: deque(maxlen=60))

    def ingest_bar(self, bar: dict) -> None:
        self.last_price = float(bar["c"])
        self.last_bar_ts = bar.get("timestamp")
        self.last_bar_epoch = time.time()
        self.close_buffer.append(self.last_price)
        self.volume_buffer.append(int(bar.get("v", 0)))

    def zscore(self) -> Optional[float]:
        if len(self.close_buffer) < 20:
            return None
        mean = statistics.fmean(self.close_buffer)
        try:
            sd = statistics.stdev(self.close_buffer)
        except statistics.StatisticsError:
            return None
        if sd == 0:
            return 0.0
        return (self.last_price - mean) / sd

    def summary(self) -> dict:
        return {
            "symbol": self.symbol,
            "last_price": round(self.last_price, 4),
            "last_bar_ts": self.last_bar_ts,
            "buffer_len": len(self.close_buffer),
            "zscore": (round(z, 3) if (z := self.zscore()) is not None else None),
            "seconds_since_last_bar": (
                round(time.time() - self.last_bar_epoch, 1)
                if self.last_bar_epoch
                else None
            ),
        }


class MarketSnapshot:
    """
    Universe-wide snapshot. One SymbolState per ticker in the universe.
    Provides one place for the strategy loop to read from.
    """

    def __init__(self, universe: List[str]):
        self.states: Dict[str, SymbolState] = {s: SymbolState(symbol=s) for s in universe}
        self.last_update_epoch: float = 0.0

    def ingest_bar(self, bar: dict) -> None:
        sym = bar.get("symbol")
        if not sym or sym not in self.states:
            return
        self.states[sym].ingest_bar(bar)
        self.last_update_epoch = time.time()

    def summary(self) -> dict:
        return {
            "universe_size": len(self.states),
            "seconds_since_any_update": (
                round(time.time() - self.last_update_epoch, 1)
                if self.last_update_epoch
                else None
            ),
            "symbols": [s.summary() for s in self.states.values()],
        }
