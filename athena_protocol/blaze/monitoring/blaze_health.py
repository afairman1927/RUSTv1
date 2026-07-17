"""
BLAZE Health Daemon
===================

Standalone process that periodically polls all BLAZE services and writes
a composite status snapshot to blaze_status.json.

Runs independently of the brain — if the brain dies, the monitor keeps
reporting "brain: down" so you can see what happened. If the monitor
dies, the brain keeps trading; the dashboard just shows stale data.

Cost per cycle: 1 Alpaca REST ping + 1 Public.com API ping (through the
rate limiter) + local reads of heartbeat/journal files. Default cadence
of 10s keeps daily API budget well under any provider quota.

Launch:
    python -m athena_protocol.blaze.monitoring.blaze_health
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ..config import load_config
from ..data.alpaca_client import AlpacaMarketData
from ..execution.public_client import PublicComClient, PublicComError
from ..execution.rate_limiter import RateLimiter
from ..execution.trade_journal import TradeJournal
from .status_emitter import StatusEmitter

ET = ZoneInfo("America/New_York")
logger = logging.getLogger("blaze.health")


def read_heartbeat(path: Path) -> dict:
    """Read blaze_heartbeat.json (written by the brain each loop). Returns {} if absent."""
    if not path.exists():
        return {"running": False, "reason": "no_heartbeat_file"}
    try:
        with open(path, "r", encoding="utf-8") as f:
            hb = json.load(f)
    except Exception as e:
        return {"running": False, "reason": f"parse_error: {e}"}

    last_epoch = hb.get("epoch")
    if not last_epoch:
        return {"running": False, "reason": "heartbeat_missing_epoch", **hb}

    age = time.time() - last_epoch
    hb["seconds_since_heartbeat"] = round(age, 1)
    hb["running"] = age < 60  # brain considered "up" if heartbeat < 60s old
    return hb


def check_alpaca(alpaca: AlpacaMarketData) -> dict:
    """Non-blocking-ish REST ping to Alpaca."""
    if not alpaca.config.is_configured:
        return {"configured": False, "reachable": False, "reason": "no_credentials"}
    ok = alpaca.ping()
    return {
        "configured": True,
        "reachable": ok,
        "feed": alpaca.config.data_feed,
        **alpaca.status(),
    }


def check_public_com(public_client: PublicComClient) -> dict:
    """Rate-limited ping to Public.com. Consumes 1 token (+1 for token refresh if needed)."""
    if not public_client.config.is_configured:
        return {
            "configured": False,
            "reachable": False,
            "reason": "no_credentials",
            "token": public_client.token_status(),
        }
    try:
        public_client.ping()
        return {
            "configured": True,
            "reachable": True,
            "base_url": public_client.config.base_url,
            "token": public_client.token_status(),
        }
    except PublicComError as e:
        return {
            "configured": True,
            "reachable": False,
            "reason": str(e)[:300],
            "token": public_client.token_status(),
        }


async def monitor_loop(cadence_sec: float, single_shot: bool = False) -> None:
    """
    Health poll loop. Set single_shot=True for a one-off snapshot
    (useful for CLI health checks).
    """
    config = load_config()

    rate_limiter = RateLimiter(
        rate_hz=config.public_com.rate_limit_hz,
        capacity=config.public_com.rate_limit_capacity,
        name="public_com",
        audit_log_path=config.rate_override_audit_path,
    )
    alpaca = AlpacaMarketData(config.alpaca)
    public_client = PublicComClient(config.public_com, rate_limiter)
    journal = TradeJournal(config.trade_journal_path)
    emitter = StatusEmitter(config.status_snapshot_path)

    logger.info(f"[blaze.health] monitor started, cadence={cadence_sec}s")
    logger.info(f"[blaze.health] writing status to {config.status_snapshot_path}")

    while True:
        started = time.monotonic()
        try:
            status = {
                "config": config.summary(),
                "brain": read_heartbeat(config.heartbeat_path),
                "alpaca": check_alpaca(alpaca),
                "public_com": check_public_com(public_client),
                "rate_limiter": rate_limiter.status().__dict__,
                "trades": journal.summary(),
            }
            emitter.emit(status)
            logger.debug(
                f"[blaze.health] cycle ok "
                f"brain_up={status['brain'].get('running')} "
                f"alpaca_ok={status['alpaca'].get('reachable')} "
                f"public_ok={status['public_com'].get('reachable')}"
            )
        except Exception as e:
            logger.exception(f"[blaze.health] cycle failed: {e}")

        if single_shot:
            return

        elapsed = time.monotonic() - started
        await asyncio.sleep(max(0.5, cadence_sec - elapsed))


def main() -> None:
    parser = argparse.ArgumentParser(description="BLAZE health monitor daemon")
    parser.add_argument(
        "--cadence", type=float, default=10.0,
        help="Seconds between health checks (default: 10)",
    )
    parser.add_argument(
        "--once", action="store_true",
        help="Emit a single status snapshot and exit (for CLI use)",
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
    print(f"[blaze.health] {datetime.now(ET).isoformat()} starting monitor")
    try:
        asyncio.run(monitor_loop(args.cadence, single_shot=args.once))
    except KeyboardInterrupt:
        print("[blaze.health] shutdown")


if __name__ == "__main__":
    main()
