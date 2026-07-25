from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from uuid import uuid4

if __package__:
    from .db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
    from .ipc import IPCRequest, encode_response
    from .session import (
        BlockingFlags, FencedError, InvalidTransitionError, SessionError, SessionRecord, TaskBinding,
    )
else:  # Direct module-directory import used by script-style callers.
    from db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
    from ipc import IPCRequest, encode_response
    from session import (
        BlockingFlags, FencedError, InvalidTransitionError, SessionError, SessionRecord, TaskBinding,
    )


RECOVERY_ACTIONS = frozenset({"resume-session", "handoff", "abandon-and-recover"})


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


class SessionTaskRuntime:
    def __init__(
        self,
        db: RuntimeDatabase,
        *,
        clock: Callable[[], datetime] | None = None,
        token_factory: Callable[[], str] | None = None,
        heartbeat_timeout: timedelta = timedelta(seconds=30),
        suspect_grace: timedelta = timedelta(minutes=2),
    ) -> None:
        self.db = db
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.token_factory = token_factory or (lambda: uuid4().hex)
        self.heartbeat_timeout = heartbeat_timeout
        self.suspect_grace = suspect_grace
        self.started_at = self._clock_now()

    def _clock_now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _now(self) -> str:
        return self._clock_now().isoformat()

    def _new_token(self, previous: str | None = None) -> str:
        token = self.token_factory()
        if not token or token == previous:
            raise SessionError("token factory must return a new non-empty token")
        return token

    def _load(self, conn: sqlite3.Connection, session_id: str) -> SessionRecord:
        row = conn.execute(
            "SELECT state_json FROM runtime_entities WHERE entity_type='session' AND entity_id=?",
            (session_id,),
        ).fetchone()
        if row is None:
            raise SessionError(f"unknown session: {session_id}")
        return SessionRecord.from_mapping(json.loads(row["state_json"]))

    def get_session(self, session_id: str) -> SessionRecord:
        return self._load(self.db.conn, session_id)

    def _save(self, conn: sqlite3.Connection, record: SessionRecord) -> None:
        conn.execute(
            """INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
               VALUES ('session',?,?,?,?) ON CONFLICT(entity_type,entity_id) DO UPDATE SET
               schema_version=excluded.schema_version,state_json=excluded.state_json,updated_at=excluded.updated_at""",
            (record.session_id, SCHEMA_VERSION, canonical_json(record.as_mapping()), self._now()),
        )

    def _audit(self, conn: sqlite3.Connection, request_id: str | None, event: str, payload: Any) -> None:
        conn.execute(
            "INSERT INTO events(event_id,request_id,event_type,schema_version,payload_json,created_at) VALUES (?,?,?,?,?,?)",
            (str(uuid4()), request_id, event, SCHEMA_VERSION, canonical_json(payload), self._now()),
        )

    def dispatch(self, request: IPCRequest) -> bytes:
        try:
            result = self.db.execute_idempotent(
                request_id=request.request_id,
                session_id=request.session_id,
                operation=request.operation,
                fencing_epoch=request.fencing_epoch,
                payload=request.payload,
                handler=lambda conn: self._handle(conn, request),
            )
            return encode_response(request_id=request.request_id, ok=True, result=result)
        except Exception as exc:
            code = "FENCED" if isinstance(exc, FencedError) or str(exc) == "FENCED" else type(exc).__name__
            return encode_response(request_id=request.request_id, ok=False, error={"code": code, "message": str(exc)})

    def _handle(self, conn: sqlite3.Connection, request: IPCRequest) -> dict[str, Any]:
        payload = request.payload
        if not isinstance(payload, Mapping):
            raise SessionError("payload must be an object")
        operation = request.operation
        if operation == "session.register":
            return self._register(conn, request, payload).as_mapping()
        record = self._load(conn, request.session_id)
        record.assert_identity(str(payload.get("token", "")), request.fencing_epoch)
        if operation == "session.heartbeat":
            if record.state not in {"active", "reconnected"}:
                raise InvalidTransitionError(f"heartbeat is not allowed from {record.state}")
            record = replace(record, state="active", last_seen=self._now())
        elif operation == "session.reconnect":
            if record.state != "suspect":
                raise InvalidTransitionError(f"reconnect is not allowed from {record.state}")
            record = record.rotate(token=self._new_token(record.token), state="reconnected", last_seen=self._now(), suspect_since=None)
        elif operation == "session.close":
            if record.state in {"closed", "reclaimed"}:
                raise InvalidTransitionError(f"close is not allowed from {record.state}")
            record = record.rotate(token=self._new_token(record.token), state="closed")
        elif operation == "session.recover":
            record = self._recover(record, payload)
        elif operation == "task.bind":
            if record.state not in {"active", "reconnected"}:
                raise InvalidTransitionError(f"task binding is not allowed from {record.state}")
            record = replace(record, binding=TaskBinding(
                task_id=str(payload.get("task_id", "")), role=str(payload.get("role", "")),
                parent_task_id=payload.get("parent_task_id"),
            ))
        else:
            raise SessionError(f"unsupported session operation: {operation}")
        self._save(conn, record)
        self._audit(conn, request.request_id, operation, record.as_mapping())
        return record.as_mapping()

    def _register(self, conn: sqlite3.Connection, request: IPCRequest, payload: Mapping[str, Any]) -> SessionRecord:
        if request.fencing_epoch != 0:
            raise FencedError()
        exists = conn.execute(
            "SELECT 1 FROM runtime_entities WHERE entity_type='session' AND entity_id=?", (request.session_id,)
        ).fetchone()
        if exists:
            raise SessionError(f"session already exists: {request.session_id}")
        now = self._now()
        record = SessionRecord(
            session_id=request.session_id, platform=str(payload.get("platform", "")),
            process_id=str(payload.get("process_id", "")), user_id=str(payload.get("user_id", "")),
            token=self._new_token(), fencing_epoch=1, state="active", registered_at=now, last_seen=now,
        )
        self._save(conn, record)
        self._audit(conn, request.request_id, "session.registered", record.as_mapping())
        return record

    def _recover(self, record: SessionRecord, payload: Mapping[str, Any]) -> SessionRecord:
        if record.state not in {"frozen", "recovery-required"}:
            raise InvalidTransitionError(f"recovery is not allowed from {record.state}")
        flags = BlockingFlags.from_mapping(payload.get("blocking_flags"))
        action = payload.get("action")
        if not flags.clear or action not in RECOVERY_ACTIONS:
            raise SessionError("recovery requires an explicit action and all blocking flags clear")
        return replace(record, state="suspect", blocking_flags=flags)

    def mark_suspects(self) -> list[SessionRecord]:
        changed: list[SessionRecord] = []
        now = _parse_time(self._now())
        if now - self.started_at < self.heartbeat_timeout:
            return changed
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT state_json FROM runtime_entities WHERE entity_type='session'").fetchall()
            for row in rows:
                record = SessionRecord.from_mapping(json.loads(row["state_json"]))
                if record.state in {"active", "reconnected"} and now - _parse_time(record.last_seen) >= self.heartbeat_timeout:
                    record = replace(record, state="suspect", suspect_since=now.isoformat())
                    self._save(conn, record)
                    self._audit(conn, None, "session.suspect", record.as_mapping())
                    changed.append(record)
        return changed

    def evaluate_suspect(self, session_id: str, blocking_flags: Mapping[str, Any] | None) -> SessionRecord:
        with self.db.transaction() as conn:
            record = self._load(conn, session_id)
            if record.state != "suspect" or record.suspect_since is None:
                raise InvalidTransitionError(f"reclaim evaluation is not allowed from {record.state}")
            if _parse_time(self._now()) - _parse_time(record.suspect_since) < self.suspect_grace:
                return record
            flags = BlockingFlags.from_mapping(blocking_flags)
            state = "reclaimed" if flags.clear else ("recovery-required" if flags.unknown else "frozen")
            record = record.rotate(token=self._new_token(record.token), state=state, blocking_flags=flags)
            self._save(conn, record)
            self._audit(conn, None, f"session.{state}", record.as_mapping())
            return record

    def authorize_write(
        self, session_id: str, *, token: str, epoch: int, blocking_flags: Mapping[str, Any] | None
    ) -> SessionRecord:
        record = self.get_session(session_id)
        record.assert_identity(token, epoch)
        if record.state not in {"active", "reconnected"} or not BlockingFlags.from_mapping(blocking_flags).clear:
            raise SessionError("transactional write blocked")
        return record
