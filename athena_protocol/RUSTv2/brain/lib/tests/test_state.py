"""
Tests for lib/state.py — atomic JSON state persistence.
"""

import json
import os
import tempfile
from pathlib import Path

import pytest

# Ensure brain/ is on sys.path so `from lib.state import ...` works
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from lib.state import load_state, save_state


@pytest.fixture
def tmp_dir(tmp_path):
    """Provide a temporary directory for test state files."""
    return tmp_path


class TestLoadState:
    def test_missing_file_returns_default(self, tmp_dir):
        path = tmp_dir / "does_not_exist.json"
        assert load_state(path) is None
        assert load_state(path, default={"fallback": True}) == {"fallback": True}

    def test_empty_file_returns_default(self, tmp_dir):
        path = tmp_dir / "empty.json"
        path.write_text("", encoding="utf-8")
        assert load_state(path, default=[]) == []

    def test_whitespace_only_returns_default(self, tmp_dir):
        path = tmp_dir / "whitespace.json"
        path.write_text("   \n  \n", encoding="utf-8")
        assert load_state(path, default={}) == {}

    def test_corrupt_json_returns_default(self, tmp_dir):
        path = tmp_dir / "corrupt.json"
        path.write_text("{not valid json", encoding="utf-8")
        assert load_state(path, default="fallback") == "fallback"

    def test_valid_dict(self, tmp_dir):
        path = tmp_dir / "valid.json"
        expected = {"regime": "RISK_ON", "vix": 15.3}
        path.write_text(json.dumps(expected), encoding="utf-8")
        assert load_state(path) == expected

    def test_valid_list(self, tmp_dir):
        path = tmp_dir / "trades.json"
        expected = [{"side": "CALL"}, {"side": "PUT"}]
        path.write_text(json.dumps(expected), encoding="utf-8")
        assert load_state(path) == expected

    def test_valid_scalar(self, tmp_dir):
        path = tmp_dir / "scalar.json"
        path.write_text("42", encoding="utf-8")
        assert load_state(path) == 42

    def test_quiet_suppresses_warning(self, tmp_dir, caplog):
        path = tmp_dir / "corrupt_quiet.json"
        path.write_text("{bad", encoding="utf-8")
        load_state(path, quiet=True)
        assert "corrupt state file" not in caplog.text


class TestSaveState:
    def test_basic_save_and_reload(self, tmp_dir):
        path = tmp_dir / "state.json"
        data = {"vix": 18.5, "regime": "STRESS", "ts": 1716737420}
        save_state(path, data)
        assert load_state(path) == data

    def test_atomic_no_truncation(self, tmp_dir):
        """The file should never contain partial data."""
        path = tmp_dir / "atomic.json"
        # Write initial state
        save_state(path, {"version": 1})
        # Overwrite with larger state
        save_state(path, {"version": 2, "data": list(range(100))})
        result = load_state(path)
        assert result["version"] == 2
        assert len(result["data"]) == 100

    def test_creates_parent_directories(self, tmp_dir):
        path = tmp_dir / "nested" / "deep" / "state.json"
        save_state(path, {"ok": True})
        assert load_state(path) == {"ok": True}

    def test_overwrites_existing(self, tmp_dir):
        path = tmp_dir / "overwrite.json"
        save_state(path, {"v": 1})
        save_state(path, {"v": 2})
        assert load_state(path) == {"v": 2}

    def test_no_tmp_file_left_on_success(self, tmp_dir):
        path = tmp_dir / "clean.json"
        save_state(path, {"ok": True})
        tmp_files = [f for f in tmp_dir.iterdir() if f.suffix == ".tmp"]
        assert len(tmp_files) == 0

    def test_custom_default_serializer(self, tmp_dir):
        """Datetime and Path objects should serialize via default=str."""
        from datetime import datetime
        path = tmp_dir / "defaults.json"
        save_state(path, {"ts": datetime(2026, 8, 31, 12, 0), "path": Path("/tmp")})
        result = load_state(path)
        assert "2026" in result["ts"]
