"""
Alpaca Market Data Client (SCAFFOLD)
====================================

Primary data source for BLAZE. Alpaca provides REST snapshots + a
WebSocket stream for real-time bars and quotes on US equities,
including all leveraged/inverse ETFs that IBKR restricts.

Uses the official `alpaca-py` SDK. Import is deferred to instantiation
so the scaffold can be loaded (for tests / dashboard) without the SDK
installed.

TODO(creds): populate ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY in .env
TODO(feed): if you have a SIP subscription, flip data_feed to "sip"
TODO(streaming): wire subscribe_bars() to feed into MarketSnapshot
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable, Dict, List, Optional

from ..config import AlpacaConfig

logger = logging.getLogger("blaze.alpaca_client")


class AlpacaClientError(Exception):
    pass


class AlpacaMarketData:
    """
    Facade over Alpaca's historical + real-time data APIs.

    Kept intentionally thin so the actual signal logic doesn't leak SDK
    types. Everything returns plain dicts / floats.
    """

    def __init__(self, config: AlpacaConfig):
        self.config = config
        self._rest_client = None      # StockHistoricalDataClient
        self._stream_client = None    # StockDataStream
        self._last_bar_ts: Dict[str, float] = {}
        self._last_quote: Dict[str, dict] = {}

    # ---- Lazy SDK import ---------------------------------------------

    def _rest(self):
        if self._rest_client is None:
            if not self.config.is_configured:
                raise AlpacaClientError(
                    "Alpaca not configured. Set ALPACA_API_KEY_ID and "
                    "ALPACA_API_SECRET_KEY in .env at repo root."
                )
            try:
                from alpaca.data.historical import StockHistoricalDataClient
            except ImportError as e:
                raise AlpacaClientError(
                    "alpaca-py not installed. Run: pip install alpaca-py"
                ) from e
            self._rest_client = StockHistoricalDataClient(
                api_key=self.config.api_key,
                secret_key=self.config.api_secret,
            )
        return self._rest_client

    def _stream(self):
        if self._stream_client is None:
            if not self.config.is_configured:
                raise AlpacaClientError("Alpaca not configured.")
            try:
                from alpaca.data.live import StockDataStream
            except ImportError as e:
                raise AlpacaClientError("alpaca-py not installed.") from e
            self._stream_client = StockDataStream(
                api_key=self.config.api_key,
                secret_key=self.config.api_secret,
                feed=self.config.data_feed,
            )
        return self._stream_client

    # ---- Health -------------------------------------------------------

    def ping(self) -> bool:
        """Cheap connectivity check. True if credentials work."""
        try:
            self._rest()
            # A trivial request that costs nothing meaningful.
            from alpaca.data.requests import StockLatestQuoteRequest
            req = StockLatestQuoteRequest(symbol_or_symbols=["SPY"])
            self._rest().get_stock_latest_quote(req)
            return True
        except Exception as e:
            logger.warning(f"[alpaca] ping failed: {e}")
            return False

    # ---- Snapshots ----------------------------------------------------

    def latest_quote(self, symbol: str) -> Optional[dict]:
        """Latest quote for a single symbol. Returns None on failure."""
        try:
            from alpaca.data.requests import StockLatestQuoteRequest
            req = StockLatestQuoteRequest(symbol_or_symbols=[symbol])
            resp = self._rest().get_stock_latest_quote(req)
            q = resp.get(symbol)
            if not q:
                return None
            quote = {
                "symbol": symbol,
                "bid": float(q.bid_price),
                "ask": float(q.ask_price),
                "bid_size": int(q.bid_size),
                "ask_size": int(q.ask_size),
                "timestamp": q.timestamp.isoformat() if q.timestamp else None,
            }
            self._last_quote[symbol] = quote
            return quote
        except Exception as e:
            logger.warning(f"[alpaca] latest_quote({symbol}) failed: {e}")
            return None

    def latest_bar(self, symbol: str) -> Optional[dict]:
        """Latest 1-minute bar for a symbol."""
        try:
            from alpaca.data.requests import StockLatestBarRequest
            req = StockLatestBarRequest(symbol_or_symbols=[symbol])
            resp = self._rest().get_stock_latest_bar(req)
            b = resp.get(symbol)
            if not b:
                return None
            self._last_bar_ts[symbol] = time.time()
            return {
                "symbol": symbol,
                "o": float(b.open),
                "h": float(b.high),
                "l": float(b.low),
                "c": float(b.close),
                "v": int(b.volume),
                "timestamp": b.timestamp.isoformat() if b.timestamp else None,
            }
        except Exception as e:
            logger.warning(f"[alpaca] latest_bar({symbol}) failed: {e}")
            return None

    # ---- Streaming ---------------------------------------------------

    async def subscribe_bars(
        self,
        symbols: List[str],
        on_bar: Callable[[dict], None],
    ) -> None:
        """
        Subscribe to real-time minute bars. Runs until cancelled.
        `on_bar` is called with a dict {symbol, o, h, l, c, v, timestamp}.
        """
        stream = self._stream()

        async def _handler(bar):
            try:
                on_bar({
                    "symbol": bar.symbol,
                    "o": float(bar.open),
                    "h": float(bar.high),
                    "l": float(bar.low),
                    "c": float(bar.close),
                    "v": int(bar.volume),
                    "timestamp": bar.timestamp.isoformat() if bar.timestamp else None,
                })
                self._last_bar_ts[bar.symbol] = time.time()
            except Exception as e:
                logger.error(f"[alpaca] on_bar handler failed: {e}")

        stream.subscribe_bars(_handler, *symbols)
        # NOTE: alpaca-py's stream.run() is blocking; wrap in an executor
        # if you want to keep the asyncio loop responsive.
        await asyncio.get_event_loop().run_in_executor(None, stream.run)

    # ---- Introspection for monitor -----------------------------------

    def status(self) -> dict:
        now = time.time()
        return {
            "configured": self.config.is_configured,
            "feed": self.config.data_feed,
            "symbols_with_recent_bars": [
                sym for sym, ts in self._last_bar_ts.items() if now - ts < 120
            ],
            "seconds_since_last_bar": {
                sym: round(now - ts, 1) for sym, ts in self._last_bar_ts.items()
            },
        }
