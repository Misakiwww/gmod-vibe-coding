from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from tools.trellis_workspace.db import (
    RequestConflictError,
    RuntimeDatabase,
    RuntimeDatabaseError,
    SCHEMA_VERSION,
)
from tools.trellis_workspace.runtime_recovery import recover_runtime


def test_schema_and_wal(tmp_path: Path) -> None:
    path = tmp_path / "workspace.db"
    with RuntimeDatabase(path) as db:
        db.migrate()
        assert db.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert db.conn.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0] == SCHEMA_VERSION
        tables = {row[0] for row in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"projects", "requests", "events", "health_history", "runtime_entities"} <= tables
    with RuntimeDatabase(path) as reopened:
        reopened.migrate()
        assert reopened.conn.execute("SELECT COUNT(*) FROM schema_meta").fetchone()[0] == 1


def test_idempotent_request_returns_original_result(tmp_path: Path) -> None:
    calls = 0
    with RuntimeDatabase(tmp_path / "workspace.db") as db:
        db.migrate()

        def handler(_conn: sqlite3.Connection) -> dict[str, int]:
            nonlocal calls
            calls += 1
            return {"call": calls}

        kwargs = dict(request_id="r1", session_id="s1", operation="test", fencing_epoch=1, payload={"a": 1})
        assert db.execute_idempotent(handler=handler, **kwargs) == {"call": 1}
        assert db.execute_idempotent(handler=handler, **kwargs) == {"call": 1}
        assert calls == 1
        assert db.conn.execute("SELECT COUNT(*) FROM events WHERE request_id='r1'").fetchone()[0] == 2


def test_request_id_content_conflict(tmp_path: Path) -> None:
    with RuntimeDatabase(tmp_path / "workspace.db") as db:
        db.migrate()
        db.execute_idempotent(
            request_id="r1", session_id="s1", operation="test", fencing_epoch=1,
            payload={"a": 1}, handler=lambda _conn: {"ok": True}
        )
        with pytest.raises(RequestConflictError):
            db.execute_idempotent(
                request_id="r1", session_id="s1", operation="test", fencing_epoch=1,
                payload={"a": 2}, handler=lambda _conn: {"ok": False}
            )


def test_failed_request_is_persisted_and_not_reexecuted(tmp_path: Path) -> None:
    path = tmp_path / "workspace.db"
    calls = 0

    def fail(_conn: sqlite3.Connection) -> None:
        nonlocal calls
        calls += 1
        raise ValueError("boom")

    kwargs = dict(
        request_id="failed-1",
        session_id="s1",
        operation="test.fail",
        fencing_epoch=1,
        payload={"a": 1},
    )
    with RuntimeDatabase(path) as db:
        db.migrate()
        with pytest.raises(ValueError, match="boom"):
            db.execute_idempotent(handler=fail, **kwargs)
        row = db.conn.execute(
            "SELECT status, error_json FROM requests WHERE request_id='failed-1'"
        ).fetchone()
        assert row["status"] == "failed"
        assert "boom" in row["error_json"]
        events = [
            item[0]
            for item in db.conn.execute(
                "SELECT event_type FROM events WHERE request_id='failed-1' ORDER BY sequence"
            )
        ]
        assert events == ["request.accepted", "request.failed"]

    with RuntimeDatabase(path) as db:
        with pytest.raises(RuntimeDatabaseError, match="boom"):
            db.execute_idempotent(handler=fail, **kwargs)
    assert calls == 1


def test_corrupt_database_degrades_without_deletion(tmp_path: Path) -> None:
    path = tmp_path / "workspace.db"
    path.write_bytes(b"not a sqlite database")
    db, report = recover_runtime(path)
    assert db is None
    assert report.state == "degraded"
    assert report.reason_code == "recovery-failed"
    assert path.read_bytes() == b"not a sqlite database"


def test_future_schema_degrades_without_modifying_database(tmp_path: Path) -> None:
    path = tmp_path / "workspace.db"
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE schema_meta(version INTEGER NOT NULL, applied_at TEXT NOT NULL)")
        connection.execute("INSERT INTO schema_meta(version, applied_at) VALUES (99, 'future')")
        connection.execute("CREATE TABLE future_only(value TEXT NOT NULL)")
        connection.commit()
        before_schema = connection.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
    finally:
        connection.close()
    before_hash = hashlib.sha256(path.read_bytes()).hexdigest()

    recovered, report = recover_runtime(path)

    assert recovered is None
    assert report.state == "degraded"
    assert report.reason_code == "schema-incompatible"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before_hash
    with sqlite3.connect(path) as verification:
        after_schema = verification.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
    assert after_schema == before_schema
    assert {row[1] for row in after_schema} == {"future_only", "schema_meta"}


def test_pending_request_degrades_recovery(tmp_path: Path) -> None:
    path = tmp_path / "workspace.db"
    with RuntimeDatabase(path) as db:
        db.migrate()
        now = "2026-01-01T00:00:00+00:00"
        db.conn.execute(
            """INSERT INTO requests(request_id,session_id,operation,fencing_epoch,payload_json,payload_hash,status,created_at,updated_at)
               VALUES ('r1','s1','x',1,'{}','hash','pending',?,?)""", (now, now)
        )
        db.conn.commit()
    recovered, report = recover_runtime(path)
    try:
        assert recovered is not None
        assert report.state == "degraded"
        assert report.pending_requests == ("r1",)
    finally:
        if recovered:
            recovered.close()
