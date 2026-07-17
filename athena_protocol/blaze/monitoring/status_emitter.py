"""
BLAZE Status Emitter
====================

Writes composite BLAZE state to a JSON file at repo root. The web
dashboard reads this file (or hits an API endpoint that reads it) to
render the status page.

Structure of blaze_status.json:
    {
      "generated_at_et": "2026-05-07T06:12:34.123456-04:00",
      "brain": {
        "running": true,
        "last_heartbeat_et": "...",
        "seconds_since_heartbeat": 3.2,
        "strategy": {"name": "noop", "loops_evaluated": 128}
      },
      "alpaca":     { "configured": true, "reachable": true, ... },
      "public_com": { "configured": false, "reachable": false, ... },
      "rate_limiter": { "tokens_available": 10.0, ... },
      "snapshot":   { "universe_size": 11, "symbols": [...] },
      "trades":     { "total_records": 0, "wins": 0, ... }
    }
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
logger = logging.getLogger("blaze.status_emitter")


class StatusEmitter:
    def __init__(self, snapshot_path: Path):
        self.path = Path(snapshot_path)

    def emit(self, status: Dict[str, Any]) -> None:
        """Atomically write a status snapshot."""
        payload = {"generated_at_et": datetime.now(ET).isoformat(), **status}
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, default=str)
            tmp.replace(self.path)
        except Exception as e:
            logger.error(f"[status_emitter] failed to write status: {e}")

    def read(self) -> Dict[str, Any]:
        """Read the most recent snapshot. Returns {} if missing."""
        if not self.path.exists():
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"[status_emitter] failed to read status: {e}")
            return {}
