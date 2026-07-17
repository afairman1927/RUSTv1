"""
BLAZE Brain (SCAFFOLD ENTRY POINT)
==================================

Brain Logic Automated Zenith Execution — Public.com trading of leveraged
and inverse equity products IBKR restricts.

This is the scaffold entry point. It wires together:

    Alpaca REST/WS  ->  MarketSnapshot  ->  Strategy  ->  PublicComClient
                                                (rate-limited to 10/sec)
                                     |
                                     v
                               TradeJournal  (ET-ISO records for backtest replay)

Also emits a heartbeat file (blaze_heartbeat.json) every loop so the
health daemon can tell whether the brain is alive.

Launch (from repo root):
    python -m athena_protocol.blaze.blaze_brain
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import logging
import signal
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import BlazeConfig, load_config
from .data.alpaca_client import AlpacaMarketData, AlpacaClientError
from .data.market_snapshot import MarketSnapshot
from .execution.public_client import PublicComClient
from .execution.rate_limiter import RateLimiter
from .execution.trade_journal import TradeJournal

ET = ZoneInfo("America/New_York")
logger = logging.getLogger("blaze.brain")


class BlazeBrain:
    """
    Top-level brain lifecycle: connects services, runs the signal loop,
    writes heartbeat, delegates entries/exits to the strategy module.
    """

    def __init__(self, config: BlazeConfig, strategy_name: str = "noop"):
        self.config = config

        # Rate limiter is the ONE rule that must never break.
        self.rate_limiter = RateLimiter(
            rate_hz=config.public_com.rate_limit_hz,
            capacity=config.public_com.rate_limit_capacity,
            name="public_com",
            audit_log_path=config.rate_override_audit_path,
        )

        # Data + execution facades
        self.alpaca = AlpacaMarketData(config.alpaca)
        self.public_client = PublicComClient(config.public_com, self.rate_limiter)
        self.journal = TradeJournal(config.trade_journal_path)
        self.snapshot = MarketSnapshot(config.universe)

        # Strategy: load by name from strategy/ subpackage
        self.strategy = self._load_strategy(strategy_name)

        self._shutdown = asyncio.Event()
        self._loop_count = 0
        self._started_epoch = time.time()

    def _load_strategy(self, name: str):
        """Import strategy/<name>_strategy.py -> <Name>Strategy class."""
        module_path = f"athena_protocol.blaze.strategy.{name}_strategy"
        try:
            module = importlib.import_module(module_path)
        except ImportError as e:
            raise SystemExit(
                f"[blaze] strategy '{name}' not found ({module_path}): {e}"
            )
        class_name = name.capitalize() + "Strategy"
        klass = getattr(module, class_name, None)
        if klass is None:
            raise SystemExit(f"[blaze] {module_path} has no class {class_name}")
        logger.info(f"[blaze] loaded strategy: {name} -> {klass.__name__}")
        return klass()

    # ---- Heartbeat -----------------------------------------------------

    def _write_heartbeat(self) -> None:
        """Write a small JSON so the health monitor knows we're alive."""
        hb = {
            "epoch": time.time(),
            "timestamp_et": datetime.now(ET).isoformat(),
            "loop_count": self._loop_count,
            "uptime_seconds": round(time.time() - self._started_epoch, 1),
            "strategy": self.strategy.status() if hasattr(self.strategy, "status") else {},
            "snapshot_summary": {
                "universe_size": len(self.snapshot.states),
                "last_update_epoch": self.snapshot.last_update_epoch,
            },
        }
        try:
            self.config.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.config.heartbeat_path, "w", encoding="utf-8") as f:
                json.dump(hb, f, indent=2)
        except Exception as e:
            logger.warning(f"[blaze] failed to write heartbeat: {e}")

    # ---- Data ingestion (Alpaca -> snapshot) --------------------------

    async def _stream_bars(self) -> None:
        """Subscribe to Alpaca bar stream. Runs until shutdown."""
        if not self.config.alpaca.is_configured:
            logger.warning(
                "[blaze] Alpaca not configured; streaming disabled. "
                "Set ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY in .env."
            )
            return

        def on_bar(bar: dict) -> None:
            self.snapshot.ingest_bar(bar)

        try:
            await self.alpaca.subscribe_bars(self.config.universe, on_bar)
        except AlpacaClientError as e:
            logger.error(f"[blaze] Alpaca stream failed: {e}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f"[blaze] Alpaca stream crashed: {e}")

    # ---- Signal loop --------------------------------------------------

    async def _signal_loop(self) -> None:
        logger.info("[blaze] signal loop started")
        while not self._shutdown.is_set():
            self._loop_count += 1
            try:
                signals = self.strategy.evaluate(self.snapshot)
                for sig in signals:
                    # Scaffold behavior: log the signal to the journal but
                    # DO NOT execute. Real strategies will call
                    # self.public_client.place_market_order(...) here, which
                    # is automatically rate-limited.
                    self.journal.log_signal(
                        symbol=sig.symbol,
                        side=sig.side,
                        entry_reason=sig.reason,
                        strategy=self.strategy.name,
                        note="scaffold: signal captured, no order placed",
                    )
                    logger.info(
                        f"[blaze] SIGNAL {sig.side} {sig.symbol} reason={sig.reason}"
                    )
            except Exception as e:
                logger.exception(f"[blaze] signal eval failed: {e}")

            self._write_heartbeat()

            try:
                await asyncio.wait_for(
                    self._shutdown.wait(), timeout=self.config.signal_loop_sec
                )
            except asyncio.TimeoutError:
                pass  # normal path — timeout means "next loop"

        logger.info("[blaze] signal loop stopped")

    # ---- Lifecycle ----------------------------------------------------

    def request_shutdown(self, *_: object) -> None:
        logger.info("[blaze] shutdown requested")
        self._shutdown.set()

    async def run(self) -> None:
        logger.info("=" * 70)
        logger.info(
            f"BLAZE brain starting at {datetime.now(ET).isoformat()} — "
            f"strategy={self.strategy.name} universe={len(self.config.universe)} symbols"
        )
        logger.info(
            f"Rate limit: {self.config.public_com.rate_limit_hz}/sec HARD "
            f"(GME override via BLAZE_RATE_OVERRIDE=1 or emergency() context)"
        )
        logger.info("=" * 70)

        # Register signal handlers for clean shutdown (SIGINT / SIGTERM).
        loop = asyncio.get_event_loop()
        for sig_name in ("SIGINT", "SIGTERM"):
            sig_obj = getattr(signal, sig_name, None)
            if sig_obj is None:
                continue
            try:
                loop.add_signal_handler(sig_obj, self.request_shutdown)
            except NotImplementedError:
                # Windows: add_signal_handler unsupported for asyncio loop.
                # SIGINT still delivers to the main thread via KeyboardInterrupt.
                pass

        # Stream bars in the background; run signal loop in foreground.
        stream_task = asyncio.create_task(self._stream_bars(), name="alpaca-stream")
        signal_task = asyncio.create_task(self._signal_loop(), name="signal-loop")

        await self._shutdown.wait()

        stream_task.cancel()
        signal_task.cancel()
        for task in (stream_task, signal_task):
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

        logger.info(f"[blaze] shutdown complete after {self._loop_count} loops")


def main() -> None:
    parser = argparse.ArgumentParser(description="BLAZE brain (Public.com)")
    parser.add_argument(
        "--strategy", default="noop",
        help="Strategy module name (loads strategy/<name>_strategy.py). Default: noop",
    )
    parser.add_argument(
        "--log-level", default="INFO",
        help="Log level (DEBUG, INFO, WARNING, ERROR)",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=args.log_level.upper(),
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    config = load_config()
    if not config.alpaca.is_configured:
        print("[blaze] WARNING: Alpaca credentials missing. Streaming disabled.")
    if not config.public_com.is_configured:
        print("[blaze] WARNING: Public.com credentials missing. Order calls will error.")

    brain = BlazeBrain(config, strategy_name=args.strategy)
    try:
        asyncio.run(brain.run())
    except KeyboardInterrupt:
        print("[blaze] interrupted")


if __name__ == "__main__":
    main()
