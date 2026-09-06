"""
lib/logging.py — unified logger factory for Athena brain modules.

Replaces the 5+ different logging.basicConfig() calls scattered across
modules.  Each module replaces its setup with:

    from lib.logging import setup_logger
    log = setup_logger(__name__)

Or with a file handler:

    log = setup_logger("GAP", log_file=paths.OVERNIGHT_GAP_LOG)

The format matches the most common existing pattern:
    HH:MM:SS  LEVEL    message
with an optional file handler that uses full timestamps.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional


# Prevent double-initialization if multiple modules call setup_logger().
_INITIALIZED: set[str] = set()

# Console format — matches vix_overnight_gap, intl_regime_tracker, etc.
_CONSOLE_FMT = "%(asctime)s  %(levelname)-7s  %(message)s"
_CONSOLE_DATEFMT = "%H:%M:%S"

# File format — full date for log archaeology.
_FILE_FMT = "%(asctime)s  [%(name)s]  %(levelname)-7s  %(message)s"
_FILE_DATEFMT = "%Y-%m-%d %H:%M:%S"


def setup_logger(
    name: str,
    *,
    level: int = logging.INFO,
    log_file: Optional[Path] = None,
    err_file: Optional[Path] = None,
) -> logging.Logger:
    """Return a configured logger for *name*.

    Args:
        name:      Logger name (typically __name__ or a short alias like "GAP").
        level:     Logging level.  Default INFO.
        log_file:  Optional path for a file handler (INFO+).
        err_file:  Optional path for a separate error-only file handler (WARNING+).

    Returns:
        A Logger instance.  Safe to call multiple times with the same name —
        handlers are attached only once.
    """
    logger = logging.getLogger(name)

    if name in _INITIALIZED:
        return logger

    logger.setLevel(level)
    logger.propagate = False  # avoid duplicate output via root logger

    # ── Console handler ──────────────────────────────────────────────────
    ch = logging.StreamHandler(sys.stderr)
    ch.setLevel(level)
    ch.setFormatter(logging.Formatter(_CONSOLE_FMT, datefmt=_CONSOLE_DATEFMT))
    logger.addHandler(ch)

    # ── File handler (optional) ──────────────────────────────────────────
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(str(log_file), encoding="utf-8")
        fh.setLevel(level)
        fh.setFormatter(logging.Formatter(_FILE_FMT, datefmt=_FILE_DATEFMT))
        logger.addHandler(fh)

    # ── Error file handler (optional) ────────────────────────────────────
    if err_file is not None:
        err_file.parent.mkdir(parents=True, exist_ok=True)
        eh = logging.FileHandler(str(err_file), encoding="utf-8")
        eh.setLevel(logging.WARNING)
        eh.setFormatter(logging.Formatter(_FILE_FMT, datefmt=_FILE_DATEFMT))
        logger.addHandler(eh)

    _INITIALIZED.add(name)
    return logger
