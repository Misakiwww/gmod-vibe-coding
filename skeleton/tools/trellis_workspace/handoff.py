from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from uuid import uuid4

if __package__:
    from .db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
    from .lease import LeaseError, LeaseRecord, LeaseRuntime
    from .session import FencedError, SessionRecord
    from .task_runtime import SessionTaskRuntime
else:
    from db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
    from lease import LeaseError, LeaseRecord, LeaseRuntime
    from session import FencedError, SessionRecord
    from task_runtime import SessionTaskRuntime


HANDOFF_STATES = ("frozen", "checkpointed", "reconciled", "released", "accepted", "claimed")


class HandoffError(RuntimeError):
    pass
@dataclass(frozen=True)
class HandoffRecord:
    handoff_id: str
    path: str
    path_key: str
    source_task: str
    source_session: str
    target_task: str
    target_session: str
    source_fencing_epoch: int
    source_lease_epoch: int
    state: str
    checkpoint_ref: str | None
    deadline: str
    updated_at: str

    def __post_init__(self) -> None:
        if not all((self.handoff_id, self.path, self.path_key, self.source_task, self.source_session,
                    self.target_task, self.target_session)):
            raise ValueError("handoff identity fields must be non-empty")
        if self.state not in HANDOFF_STATES or self.source_fencing_epoch < 1 or self.source_lease_epoch < 1:
            raise ValueError("invalid handoff state or epoch")

    def as_mapping(self) -> dict[str, Any]:
        return dict(self.__dict__)
    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "HandoffRecord":
        return cls(**dict(value))
    @property
    def frozen(self) -> bool:
        return self.state != "claimed"
class HandoffRuntime:
    """Persist each handoff boundary so a crash can only leave a non-writable lease."""

    def __init__(
        self,
        db: RuntimeDatabase,
        sessions: SessionTaskRuntime,
        leases: LeaseRuntime,
        *,
        checkpoint_exists: Callable[[str], bool],
        reconciler: Callable[[HandoffRecord, LeaseRecord], bool],
        clock: Callable[[], datetime] | None = None,
        timeout: timedelta = timedelta(minutes=10),
    ) -> None:
        self.db, self.sessions, self.leases = db, sessions, leases
        self.checkpoint_exists, self.reconciler = checkpoint_exists, reconciler
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.timeout = timeout
    def _now_value(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    def _now(self) -> str:
        return self._now_value().isoformat()
    def _load(self, conn: sqlite3.Connection, path_key: str) -> HandoffRecord | None:
        row = conn.execute(
            "SELECT state_json FROM runtime_entities WHERE entity_type='handoff' AND entity_id=?", (path_key,)
        ).fetchone()
        return None if row is None else HandoffRecord.from_mapping(json.loads(row["state_json"]))
    def get(self, path: str) -> HandoffRecord | None:
        normalized = self.leases.paths.normalize(path)
        return self._load(self.db.conn, normalized.key)
    def _save(self, conn: sqlite3.Connection, record: HandoffRecord, event: str) -> None:
        payload = canonical_json(record.as_mapping())
        conn.execute(
            """INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
               VALUES ('handoff',?,?,?,?) ON CONFLICT(entity_type,entity_id) DO UPDATE SET
               schema_version=excluded.schema_version,state_json=excluded.state_json,updated_at=excluded.updated_at""",
            (record.path_key, SCHEMA_VERSION, payload, self._now()),
        )
        conn.execute(
            "INSERT INTO events(event_id,request_id,event_type,schema_version,payload_json,created_at) VALUES (?,?,?,?,?,?)",
            (str(uuid4()), None, event, SCHEMA_VERSION, payload, self._now()),
        )
    def _session(self, session_id: str, token: str, epoch: int, task_id: str, role: str | None = None,
                 conn: sqlite3.Connection | None = None) -> SessionRecord:
        session = self.sessions.get_session(session_id) if conn is None else self.sessions._load(conn, session_id)
        session.assert_identity(token, epoch)
        if session.state not in {"active", "reconnected"}:
            raise HandoffError(f"session is not writable from {session.state}")
        if session.binding is None or session.binding.task_id != task_id:
            raise HandoffError("session is not bound to the handoff Task")
        if role is not None and session.binding.role != role:
            raise HandoffError(f"handoff target requires a {role} Task binding")
        return session
    def _step(self, conn: sqlite3.Connection, path: str, expected: str, replay: str) -> HandoffRecord:
        normalized = self.leases.paths.normalize(path)
        record = self._load(conn, normalized.key)
        if record is None:
            raise HandoffError(f"unknown handoff: {normalized.path}")
        if record.state == replay:
            return record
        if record.state != expected:
            raise HandoffError(f"handoff step requires {expected}, found {record.state}")
        if datetime.fromisoformat(record.deadline) <= self._now_value():
            raise HandoffError("handoff timed out; lease remains frozen")
        return record
    def _source(self, conn: sqlite3.Connection, record: HandoffRecord, token: str, epoch: int) -> None:
        if epoch != record.source_fencing_epoch:
            raise FencedError()
        self._session(record.source_session, token, epoch, record.source_task, conn=conn)
    def request(
        self, path: str, *, source_task: str, source_session: str, source_token: str,
        source_epoch: int, lease_epoch: int, target_task: str, target_session: str,
    ) -> HandoffRecord:
        normalized = self.leases.paths.normalize(path)
        with self.db.transaction() as conn:
            source = self._session(source_session, source_token, source_epoch, source_task, conn=conn)
            existing = self._load(conn, normalized.key)
            if existing is not None and existing.state == "frozen" and (
                existing.source_task, existing.source_session, existing.target_task, existing.target_session,
                existing.source_fencing_epoch, existing.source_lease_epoch,
            ) == (source_task, source_session, target_task, target_session, source_epoch, lease_epoch + 1):
                return existing
            if existing is not None and existing.frozen:
                raise HandoffError("path already has a pending handoff")
            lease = self.leases._load(conn, normalized.key)
            if lease is None or lease.owner_task != source_task or lease.lease_epoch != lease_epoch:
                raise FencedError()
            frozen = self.leases.freeze_for_handoff(conn, lease, session=source, request_id=None)
            now = self._now_value()
            record = HandoffRecord(
                uuid4().hex, frozen.path, frozen.path_key, source_task, source_session, target_task,
                target_session, source_epoch, frozen.lease_epoch, "frozen", None,
                (now + self.timeout).isoformat(), now.isoformat(),
            )
            self._save(conn, record, "handoff.frozen")
            return record
    def checkpoint(self, path: str, checkpoint_ref: str, *, source_token: str, source_epoch: int) -> HandoffRecord:
        with self.db.transaction() as conn:
            record = self._step(conn, path, "frozen", "checkpointed")
            self._source(conn, record, source_token, source_epoch)
            if record.state == "checkpointed":
                if record.checkpoint_ref != checkpoint_ref:
                    raise HandoffError("checkpoint replay does not match persisted checkpoint_ref")
                return record
            if not checkpoint_ref or not self.checkpoint_exists(checkpoint_ref):
                raise HandoffError("checkpoint_ref does not exist")
            record = replace(record, state="checkpointed", checkpoint_ref=checkpoint_ref, updated_at=self._now())
            self._save(conn, record, "handoff.checkpointed")
            return record
    def reconcile(self, path: str, *, source_token: str, source_epoch: int) -> HandoffRecord:
        with self.db.transaction() as conn:
            record = self._step(conn, path, "checkpointed", "reconciled")
            self._source(conn, record, source_token, source_epoch)
            if record.state == "reconciled":
                return record
            lease = self.leases._load(conn, record.path_key)
            if lease is None or lease.state != "frozen" or lease.lease_epoch != record.source_lease_epoch:
                raise HandoffError("frozen source lease no longer matches the handoff")
            if not self.reconciler(record, lease):
                raise HandoffError("handoff reconciliation failed")
            record = replace(record, state="reconciled", updated_at=self._now())
            self._save(conn, record, "handoff.reconciled")
            return record
    def release(self, path: str, *, source_token: str, source_epoch: int) -> HandoffRecord:
        with self.db.transaction() as conn:
            record = self._step(conn, path, "reconciled", "released")
            self._source(conn, record, source_token, source_epoch)
            if record.state == "released":
                return record
            lease = self.leases._load(conn, record.path_key)
            if lease is None or lease.lease_epoch != record.source_lease_epoch:
                raise HandoffError("source lease changed before release")
            self.leases.release_for_handoff(conn, lease, request_id=None)
            record = replace(record, state="released", updated_at=self._now())
            self._save(conn, record, "handoff.released")
            return record
    def accept(self, path: str, *, target_token: str, target_epoch: int) -> HandoffRecord:
        with self.db.transaction() as conn:
            record = self._step(conn, path, "released", "accepted")
            self._session(record.target_session, target_token, target_epoch, record.target_task, "integration", conn)
            if record.state == "accepted":
                return record
            record = replace(record, state="accepted", updated_at=self._now())
            self._save(conn, record, "handoff.accepted")
            return record
    def claim(self, path: str, *, target_token: str, target_epoch: int, baseline_hash: str) -> HandoffRecord:
        with self.db.transaction() as conn:
            record = self._step(conn, path, "accepted", "claimed")
            target = self._session(record.target_session, target_token, target_epoch, record.target_task, "integration", conn)
            lease = self.leases._load(conn, record.path_key)
            if lease is None:
                raise LeaseError("handoff source lease disappeared")
            if record.state == "claimed":
                if lease.baseline_hash != baseline_hash:
                    raise HandoffError("claim replay does not match persisted baseline_hash")
                return record
            self.leases.claim_from_handoff(
                conn, lease, target=target, task_id=record.target_task,
                baseline_hash=baseline_hash, request_id=None,
            )
            record = replace(record, state="claimed", updated_at=self._now())
            self._save(conn, record, "handoff.claimed")
            return record
