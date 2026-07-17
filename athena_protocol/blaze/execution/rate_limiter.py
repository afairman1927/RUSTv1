"""
BLAZE Rate Limiter
==================

Public.com Brokerage API rate limiter: 10 requests/second, HARD CEILING.

Under normal operation this limiter NEVER breaks the 10 req/sec ceiling.
When the token bucket is empty, callers BLOCK (sleep) until a token
refills. This is a non-negotiable operational rule: getting rate-limit
banned from Public.com kills the whole brain.

The ONLY way to bypass the limiter is a manual, explicit override — the
"GME emergency" case where a fill is more important than politeness.
Two ways to activate:

    1. `BLAZE_RATE_OVERRIDE=1` environment variable (session-wide)
    2. `with rate_limiter.emergency("reason"):` context manager (scoped)

Every bypass is written to a red audit trail (JSON-lines) so we can
review afterwards how often this rule got broken and why. The brain
itself must NEVER auto-activate the override — that's a human decision.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
logger = logging.getLogger("blaze.rate_limiter")


@dataclass
class RateLimiterStats:
    """Snapshot of limiter state — safe to serialize to JSON for the dashboard."""

    name: str
    capacity: int
    rate_hz: float
    tokens_available: float
    utilization_pct: float
    override_active: bool
    total_calls: int
    total_overrides: int
    total_sleep_seconds: float
    last_override_ts: Optional[str] = None


class RateLimiter:
    """
    Token-bucket rate limiter.

    Contract:
      - Under normal ops, `acquire()` NEVER returns having exceeded rate_hz.
      - If bucket is empty, `acquire()` blocks (sleeps) until a token refills.
      - Override active (env or context) -> `acquire()` returns immediately,
        does NOT decrement bucket, and appends a row to the audit file.
    """

    def __init__(
        self,
        rate_hz: float = 10.0,
        capacity: int = 10,
        name: str = "public_com",
        audit_log_path: Optional[Path] = None,
    ):
        if rate_hz <= 0:
            raise ValueError("rate_hz must be positive")
        if capacity <= 0:
            raise ValueError("capacity must be positive")

        self.rate_hz = float(rate_hz)
        self.capacity = int(capacity)
        self.name = name

        self._tokens = float(capacity)
        self._last_refill = time.monotonic()
        self._lock = threading.Lock()

        self._override_ctx_depth = 0
        self._total_calls = 0
        self._total_overrides = 0
        self._total_sleep_seconds = 0.0
        self._last_override_ts: Optional[str] = None

        # Default audit path lives at repo root
        if audit_log_path is None:
            audit_log_path = (
                Path(__file__).resolve().parent.parent.parent.parent
                / "blaze_rate_override_audit.jsonl"
            )
        self.audit_log_path = Path(audit_log_path)

    # ---- Public API ----------------------------------------------------

    def acquire(self, tokens: int = 1) -> None:
        """
        Consume `tokens` from the bucket. Blocks if bucket lacks capacity.

        If override is active, records the bypass in the audit log and returns
        immediately WITHOUT decrementing the bucket (so once override clears,
        the bucket is right where it should be).
        """
        if self._is_override_active():
            self._record_override(tokens=tokens, reason="override_call")
            return

        # Block until we have enough tokens.
        while True:
            with self._lock:
                self._refill_locked()
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    self._total_calls += 1
                    return
                needed = tokens - self._tokens
                wait_time = needed / self.rate_hz

            # Sleep OUTSIDE the lock so other threads can proceed.
            time.sleep(wait_time)
            self._total_sleep_seconds += wait_time

    def try_acquire(self, tokens: int = 1) -> bool:
        """
        Non-blocking acquire. Returns True if tokens were consumed (or override
        active), False if the bucket lacks capacity right now.
        """
        if self._is_override_active():
            self._record_override(tokens=tokens, reason="override_try_acquire")
            return True

        with self._lock:
            self._refill_locked()
            if self._tokens >= tokens:
                self._tokens -= tokens
                self._total_calls += 1
                return True
            return False

    def emergency(self, reason: str):
        """
        Context manager: scoped GME-emergency override.

        Usage:
            with limiter.emergency("SPX flash crash - flatten NOW"):
                public_client.close_position(...)
                public_client.close_position(...)
        """
        limiter = self

        class _EmergencyContext:
            def __enter__(self_inner):
                with limiter._lock:
                    limiter._override_ctx_depth += 1
                limiter._record_override(
                    tokens=0, reason=f"EMERGENCY_ENTER: {reason}"
                )
                return limiter

            def __exit__(self_inner, exc_type, exc, tb):
                with limiter._lock:
                    limiter._override_ctx_depth = max(0, limiter._override_ctx_depth - 1)
                limiter._record_override(
                    tokens=0, reason=f"EMERGENCY_EXIT: {reason}"
                )
                return False  # do not suppress exceptions

        return _EmergencyContext()

    def status(self) -> RateLimiterStats:
        """Point-in-time snapshot for the monitoring dashboard."""
        with self._lock:
            self._refill_locked()
            tokens = self._tokens
        return RateLimiterStats(
            name=self.name,
            capacity=self.capacity,
            rate_hz=self.rate_hz,
            tokens_available=round(tokens, 3),
            utilization_pct=round((1.0 - tokens / self.capacity) * 100.0, 1),
            override_active=self._is_override_active(),
            total_calls=self._total_calls,
            total_overrides=self._total_overrides,
            total_sleep_seconds=round(self._total_sleep_seconds, 3),
            last_override_ts=self._last_override_ts,
        )

    # ---- Internals -----------------------------------------------------

    def _refill_locked(self) -> None:
        """Add tokens based on elapsed time. Caller must hold self._lock."""
        now = time.monotonic()
        elapsed = now - self._last_refill
        if elapsed <= 0:
            return
        self._tokens = min(self.capacity, self._tokens + elapsed * self.rate_hz)
        self._last_refill = now

    def _is_override_active(self) -> bool:
        return self._override_ctx_depth > 0 or os.environ.get("BLAZE_RATE_OVERRIDE") == "1"

    def _record_override(self, tokens: int, reason: str) -> None:
        """Append a JSON-lines entry to the audit log."""
        ts = datetime.now(ET).isoformat()
        self._total_overrides += 1
        self._last_override_ts = ts

        entry = {
            "timestamp_et": ts,
            "limiter": self.name,
            "tokens_requested": tokens,
            "reason": reason,
            "override_ctx_depth": self._override_ctx_depth,
            "env_override": os.environ.get("BLAZE_RATE_OVERRIDE") == "1",
        }

        try:
            self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.audit_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception as e:
            # Never crash the trading loop over an audit-write failure.
            logger.error(f"[rate_limiter] failed to write override audit: {e}")


# ---- Module-level convenience ------------------------------------------

_default_limiter: Optional[RateLimiter] = None


def default_limiter() -> RateLimiter:
    """
    Process-wide default limiter for Public.com. Constructed lazily on first
    access so importing this module has no side effects.
    """
    global _default_limiter
    if _default_limiter is None:
        _default_limiter = RateLimiter(rate_hz=10.0, capacity=10, name="public_com")
    return _default_limiter
