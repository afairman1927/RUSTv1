"""
lib/journal.py — JSONL journal utilities for Athena brain modules.

Replaces the duplicate _append_jsonl functions in spread_capture_book.py (:171)
and mean_reversion_screener.py (:724), and the similar inline patterns
elsewhere.

Enforces the CLAUDE.md rule:
    "Journals are append-only JSONL with a schema field. Books never share one."

Usage:
    from lib.journal import append_jsonl, read_jsonl, JournalWriter

    # One-shot append
    append_jsonl(MR_TRIGGERS, {"schema": "athena_mr_trigger_v1", ...})

    # Convenience writer that auto-stamps schema + ts_utc
    writer = JournalWriter(MR_TRIGGERS, "athena_mr_trigger_v1")
    writer.append({"symbol": "AAPL", "z_score": -2.1, ...})

    # Read last 50 records
    records = read_jsonl(MR_TRIGGERS, last_n=50)
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import logging

log = logging.getLogger(__name__)


def append_jsonl(path: Path, record: dict, *, validate_schema: bool = True) -> None:
    """Append a single JSON record as one line to the JSONL file at *path*.

    Args:
        path:             Target journal file.
        record:           Dict to serialize.  Must contain a "schema" field
                          unless *validate_schema* is False.
        validate_schema:  If True (default), warn when the record has no
                          "schema" field — per CLAUDE.md convention.
    """
    if validate_schema and "schema" not in record:
        log.warning(
            "journal append to %s without 'schema' field — "
            "CLAUDE.md requires all journal records to carry a schema tag",
            path.name,
        )
    try:
        line = json.dumps(record, default=str) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception as exc:
        log.error("journal write failed (%s): %s", path.name, exc)


def read_jsonl(
    path: Path,
    *,
    last_n: Optional[int] = None,
) -> list[dict]:
    """Read records from a JSONL file.

    Args:
        path:    Source journal file.
        last_n:  If set, return only the last N records.  Uses a naive
                 approach (read all, slice) which is fine for the file sizes
                 in this project (< 5 MB journals).

    Returns:
        List of parsed dicts.  Silently skips blank or malformed lines.
    """
    if not path.exists():
        return []

    records: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    # Skip malformed lines — don't crash the reader.
                    continue
    except OSError as exc:
        log.warning("cannot read journal %s: %s", path.name, exc)
        return []

    if last_n is not None:
        return records[-last_n:]
    return records


class JournalWriter:
    """Convenience wrapper that auto-stamps schema + ts_utc on every record.

    Usage:
        writer = JournalWriter(MR_TRIGGERS, "athena_mr_trigger_v1")
        writer.append({"symbol": "AAPL", "z_score": -2.1})
        # → writes {"schema": "athena_mr_trigger_v1", "ts_utc": "...", "symbol": "AAPL", ...}
    """

    def __init__(self, path: Path, schema: str) -> None:
        self.path = path
        self.schema = schema

    def append(self, record: dict) -> None:
        """Append *record* with schema and timestamp pre-filled."""
        stamped = {
            "schema": self.schema,
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            **record,  # caller's fields override if they supply their own ts
        }
        append_jsonl(self.path, stamped, validate_schema=False)
