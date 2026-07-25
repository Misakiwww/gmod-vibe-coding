from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import uuid4


SCHEMA_VERSION = 1


class RuntimeDatabaseError(RuntimeError):
    """Base error for runtime persistence failures."""


class SchemaVersionError(RuntimeDatabaseError):
    pass


class RequestConflictError(RuntimeDatabaseError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class RuntimeDatabase:
    def __init__(self, path: Path | str, *, read_only: bool = False) -> None:
        self.path = Path(path).resolve()
        self.read_only = read_only
        self.connection: sqlite3.Connection | None = None

    def open(self) -> "RuntimeDatabase":
        if self.connection is not None:
            return self
        if self.read_only:
            uri = f"{self.path.as_uri()}?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(str(self.path), timeout=5.0)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            if not self.read_only:
                connection.execute("PRAGMA synchronous = FULL")
        except Exception:
            connection.close()
            raise
        self.connection = connection
        return self

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def __enter__(self) -> "RuntimeDatabase":
        return self.open()

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def conn(self) -> sqlite3.Connection:
        if self.connection is None:
            raise RuntimeDatabaseError("database is not open")
        return self.connection

    def migrate(self) -> None:
        if self.read_only:
            raise RuntimeDatabaseError("cannot migrate a read-only database")
        has_schema_meta = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'"
        ).fetchone()
        rows = []
        if has_schema_meta is not None:
            rows = self.conn.execute("SELECT version FROM schema_meta ORDER BY version").fetchall()
            if rows and rows[-1][0] != SCHEMA_VERSION:
                raise SchemaVersionError(
                    f"database schema {rows[-1][0]} is incompatible with runtime {SCHEMA_VERSION}"
                )

        mode = self.conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            raise RuntimeDatabaseError(f"unable to enable WAL mode: {mode}")
        schema_path = Path(__file__).with_name("schema.sql")
        with self.conn:
            self.conn.executescript(schema_path.read_text(encoding="utf-8"))
            if not rows:
                self.conn.execute(
                    "INSERT INTO schema_meta(version, applied_at) VALUES (?, ?)",
                    (SCHEMA_VERSION, utc_now()),
                )

    def verify_schema(self) -> None:
        row = self.conn.execute("SELECT MAX(version) FROM schema_meta").fetchone()
        if row is None or row[0] != SCHEMA_VERSION:
            raise SchemaVersionError(f"expected schema {SCHEMA_VERSION}, found {None if row is None else row[0]}")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        if self.read_only:
            raise RuntimeDatabaseError("transactional writes are disabled")
        with self.conn:
            yield self.conn

    def integrity_check(self) -> tuple[bool, str]:
        try:
            result = self.conn.execute("PRAGMA integrity_check").fetchone()[0]
            return result == "ok", str(result)
        except sqlite3.DatabaseError as exc:
            return False, str(exc)

    def record_health(self, state: str, reason_code: str | None = None, detail: str | None = None) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO health_history(state, reason_code, detail, recorded_at) VALUES (?, ?, ?, ?)",
                (state, reason_code, detail, utc_now()),
            )

    def execute_idempotent(
        self,
        *,
        request_id: str,
        session_id: str,
        operation: str,
        fencing_epoch: int,
        payload: Any,
        handler: Callable[[sqlite3.Connection], Any],
    ) -> Any:
        if not request_id or not session_id or not operation or fencing_epoch < 0:
            raise ValueError("request_id, session_id, operation, and non-negative fencing_epoch are required")
        payload_json = canonical_json(payload)
        payload_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        now = utc_now()
        with self.transaction() as conn:
            existing = conn.execute("SELECT * FROM requests WHERE request_id = ?", (request_id,)).fetchone()
            if existing is not None:
                identity = (existing["session_id"], existing["operation"], existing["fencing_epoch"], existing["payload_hash"])
                supplied = (session_id, operation, fencing_epoch, payload_hash)
                if identity != supplied:
                    raise RequestConflictError(f"request_id {request_id} was reused with different content")
                if existing["status"] == "completed":
                    return json.loads(existing["result_json"])
                if existing["status"] == "failed":
                    raise RuntimeDatabaseError(json.loads(existing["error_json"])["message"])
                raise RuntimeDatabaseError(f"request {request_id} remains pending recovery")

            conn.execute(
                """INSERT INTO requests
                   (request_id, session_id, operation, fencing_epoch, payload_json, payload_hash,
                    status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                (request_id, session_id, operation, fencing_epoch, payload_json, payload_hash, now, now),
            )
            conn.execute(
                """INSERT INTO events(event_id, request_id, event_type, schema_version, payload_json, created_at)
                   VALUES (?, ?, 'request.accepted', ?, ?, ?)""",
                (str(uuid4()), request_id, SCHEMA_VERSION, payload_json, now),
            )

        try:
            with self.transaction() as conn:
                result = handler(conn)
                result_json = canonical_json(result)
                conn.execute(
                    "UPDATE requests SET status='completed', result_json=?, updated_at=? WHERE request_id=?",
                    (result_json, utc_now(), request_id),
                )
                conn.execute(
                    """INSERT INTO events(event_id, request_id, event_type, schema_version, payload_json, created_at)
                       VALUES (?, ?, 'request.completed', ?, ?, ?)""",
                    (str(uuid4()), request_id, SCHEMA_VERSION, result_json, utc_now()),
                )
            return result
        except Exception as exc:
            error_json = canonical_json({"type": type(exc).__name__, "message": str(exc)})
            with self.transaction() as conn:
                conn.execute(
                    """UPDATE requests
                       SET status='failed', error_json=?, updated_at=?
                       WHERE request_id=? AND status='pending'""",
                    (error_json, utc_now(), request_id),
                )
                conn.execute(
                    """INSERT INTO events(event_id, request_id, event_type, schema_version, payload_json, created_at)
                       VALUES (?, ?, 'request.failed', ?, ?, ?)""",
                    (str(uuid4()), request_id, SCHEMA_VERSION, error_json, utc_now()),
                )
            raise
