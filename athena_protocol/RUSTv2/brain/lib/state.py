"""
lib/state.py — atomic JSON state persistence for Athena brain modules.

Replaces the ad-hoc json.load / json.dump patterns found in 27+ files.
Handles the common failure modes: missing file, corrupt JSON, crash during
write.

Usage:
    from lib.state import load_state, save_state

    # Safe load — returns default on missing/corrupt file
    data = load_state(VIX_BRAIN_STATE, default={})

    # Atomic save — write to .tmp, then os.replace (crash-safe)
    save_state(VIX_BRAIN_STATE, data)
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

import logging

log = logging.getLogger(__name__)


def load_state(
    path: Path,
    default: Any = None,
    *,
    quiet: bool = False,
) -> Any:
    """Safely load JSON from *path*.

    Returns *default* if the file is missing, empty, or contains invalid JSON.
    Logs a warning on corruption unless *quiet* is True.
    """
    try:
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            return default
        return json.loads(text)
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        if not quiet:
            log.warning("corrupt state file %s: %s — returning default", path.name, exc)
        return default
    except OSError as exc:
        if not quiet:
            log.warning("cannot read %s: %s — returning default", path.name, exc)
        return default


def save_state(
    path: Path,
    data: Any,
    *,
    indent: int = 2,
    default: Any = str,
) -> None:
    """Atomically write *data* as JSON to *path*.

    Uses write-to-tmp + os.replace so a crash mid-write never leaves a
    truncated file.  The tmp file is created in the same directory as *path*
    so os.replace is always an atomic rename on the same filesystem.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, indent=indent, default=default)

    # Write to a temp file in the same directory, then atomic rename.
    fd, tmp_path = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.stem}_",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, str(path))
    except BaseException:
        # Clean up the temp file on any failure.
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
