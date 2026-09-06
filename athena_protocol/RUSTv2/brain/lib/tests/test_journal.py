"""
Tests for lib/journal.py — JSONL journal utilities.
"""

import json
from pathlib import Path

import pytest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from lib.journal import append_jsonl, read_jsonl, JournalWriter


@pytest.fixture
def tmp_dir(tmp_path):
    return tmp_path


class TestAppendJsonl:
    def test_basic_append(self, tmp_dir):
        path = tmp_dir / "test.jsonl"
        append_jsonl(path, {"schema": "test_v1", "value": 1})
        append_jsonl(path, {"schema": "test_v1", "value": 2})

        lines = path.read_text(encoding="utf-8").strip().split("\n")
        assert len(lines) == 2
        assert json.loads(lines[0])["value"] == 1
        assert json.loads(lines[1])["value"] == 2

    def test_creates_parent_dirs(self, tmp_dir):
        path = tmp_dir / "nested" / "deep" / "journal.jsonl"
        append_jsonl(path, {"schema": "test_v1", "data": True})
        assert path.exists()

    def test_warns_missing_schema(self, tmp_dir, caplog):
        path = tmp_dir / "no_schema.jsonl"
        append_jsonl(path, {"value": 42})
        assert "without 'schema' field" in caplog.text

    def test_no_warn_when_schema_present(self, tmp_dir, caplog):
        path = tmp_dir / "has_schema.jsonl"
        append_jsonl(path, {"schema": "test_v1", "value": 42})
        assert "without 'schema' field" not in caplog.text

    def test_no_warn_when_validation_disabled(self, tmp_dir, caplog):
        path = tmp_dir / "skip_check.jsonl"
        append_jsonl(path, {"value": 42}, validate_schema=False)
        assert "without 'schema' field" not in caplog.text

    def test_default_serializer_handles_special_types(self, tmp_dir):
        """datetime, Path, etc. should serialize via default=str."""
        from datetime import datetime
        path = tmp_dir / "special.jsonl"
        append_jsonl(path, {
            "schema": "test_v1",
            "ts": datetime(2026, 8, 31),
            "path": Path("/tmp/test"),
        })
        record = json.loads(path.read_text(encoding="utf-8").strip())
        assert "2026" in record["ts"]


class TestReadJsonl:
    def test_read_all(self, tmp_dir):
        path = tmp_dir / "read.jsonl"
        for i in range(5):
            append_jsonl(path, {"schema": "test_v1", "i": i})

        records = read_jsonl(path)
        assert len(records) == 5
        assert [r["i"] for r in records] == [0, 1, 2, 3, 4]

    def test_read_last_n(self, tmp_dir):
        path = tmp_dir / "tail.jsonl"
        for i in range(10):
            append_jsonl(path, {"schema": "test_v1", "i": i})

        records = read_jsonl(path, last_n=3)
        assert len(records) == 3
        assert [r["i"] for r in records] == [7, 8, 9]

    def test_missing_file_returns_empty(self, tmp_dir):
        path = tmp_dir / "nope.jsonl"
        assert read_jsonl(path) == []

    def test_skips_malformed_lines(self, tmp_dir):
        path = tmp_dir / "mixed.jsonl"
        path.write_text(
            '{"schema":"v1","ok":true}\n'
            'THIS IS NOT JSON\n'
            '\n'
            '{"schema":"v1","also_ok":true}\n',
            encoding="utf-8",
        )
        records = read_jsonl(path)
        assert len(records) == 2
        assert records[0]["ok"] is True
        assert records[1]["also_ok"] is True

    def test_last_n_larger_than_file(self, tmp_dir):
        path = tmp_dir / "small.jsonl"
        append_jsonl(path, {"schema": "v1", "x": 1})
        records = read_jsonl(path, last_n=100)
        assert len(records) == 1


class TestJournalWriter:
    def test_auto_stamps_schema_and_ts(self, tmp_dir):
        path = tmp_dir / "writer.jsonl"
        writer = JournalWriter(path, "athena_test_v1")
        writer.append({"symbol": "AAPL", "z_score": -2.1})

        records = read_jsonl(path)
        assert len(records) == 1
        assert records[0]["schema"] == "athena_test_v1"
        assert "ts_utc" in records[0]
        assert records[0]["symbol"] == "AAPL"

    def test_caller_can_override_ts(self, tmp_dir):
        path = tmp_dir / "override_ts.jsonl"
        writer = JournalWriter(path, "test_v1")
        writer.append({"ts_utc": "CUSTOM_TIMESTAMP"})

        records = read_jsonl(path)
        assert records[0]["ts_utc"] == "CUSTOM_TIMESTAMP"
