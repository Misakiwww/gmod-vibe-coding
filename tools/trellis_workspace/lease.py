from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePath
from typing import Any, Callable, Iterable, Mapping
from uuid import uuid4

if __package__:
    from .db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
    from .ipc import IPCRequest, encode_response
    from .session import FencedError, SessionRecord
    from .task_runtime import SessionTaskRuntime
else:  # Direct module-directory import used by script-style callers.
    from db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
    from ipc import IPCRequest, encode_response
    from session import FencedError, SessionRecord
    from task_runtime import SessionTaskRuntime


LEASE_MODES = frozenset({"private", "shared"})
LEASE_STATES = frozenset({"active", "frozen", "handoff-released", "released"})
_PATH_TOKEN = re.compile(r"`([^`]+)`")


class LeaseError(RuntimeError):
    pass


class PathValidationError(LeaseError):
    pass


class LeaseConflictError(LeaseError):
    pass


@dataclass(frozen=True)
class NormalizedPath:
    path: str
    key: str


class PathNormalizer:
    def __init__(self, repo_root: Path | str) -> None:
        self.repo_root = Path(repo_root).resolve()

    def normalize(self, value: Path | str) -> NormalizedPath:
        raw = os.fspath(value)
        if not raw or "\x00" in raw:
            raise PathValidationError("path must be a non-empty filesystem path")
        candidate = Path(raw)
        if any(part == ".." for part in PurePath(raw.replace("\\", "/")).parts):
            raise PathValidationError(f"parent traversal is not allowed: {raw}")
        absolute = candidate if candidate.is_absolute() else self.repo_root / candidate
        resolved = absolute.resolve(strict=False)
        try:
            relative = resolved.relative_to(self.repo_root)
        except ValueError as exc:
            raise PathValidationError(f"path escapes repository root: {raw}") from exc
        if relative == Path("."):
            raise PathValidationError("repository root is not a file declaration")
        path = relative.as_posix()
        return NormalizedPath(path=path, key=path.casefold())


@dataclass(frozen=True)
class DeclarationSet:
    exact: Mapping[str, str]
    directories: Mapping[str, str]

    def declares(self, value: NormalizedPath) -> bool:
        return value.key in self.exact

    def directory_candidates(self, paths: Iterable[NormalizedPath]) -> tuple[str, ...]:
        prefixes = tuple(f"{key.rstrip('/')}/" for key in self.directories)
        return tuple(item.path for item in paths if any(item.key.startswith(prefix) for prefix in prefixes))


def parse_implement_declarations(markdown: str, normalizer: PathNormalizer) -> DeclarationSet:
    match = re.search(r"(?ms)^## 改动清单\s*$\n(.*?)(?=^## |\Z)", markdown)
    if match is None:
        raise LeaseError("implement.md is missing the exact '## 改动清单' section")
    declaration_block = re.split(r"\n\s*\n", match.group(1).strip(), maxsplit=1)[0]
    exact: dict[str, str] = {}
    directories: dict[str, str] = {}
    for raw in _PATH_TOKEN.findall(declaration_block):
        if any(char in raw for char in "*?[]{}"):
            raise PathValidationError(f"glob declarations are not allowed: {raw}")
        item = normalizer.normalize(raw.rstrip("/\\"))
        target = directories if raw.endswith(("/", "\\")) or (normalizer.repo_root / item.path).is_dir() else exact
        previous_exact, previous_directory = exact.get(item.key), directories.get(item.key)
        if (target is exact and previous_directory is not None) or (target is directories and previous_exact is not None):
            raise PathValidationError(f"overlapping file/directory declarations: {item.path}")
        previous = previous_exact or previous_directory
        if previous is not None:
            if previous != item.path:
                raise PathValidationError(f"case-colliding declarations: {previous} and {item.path}")
            continue
        target[item.key] = item.path
    if not exact and not directories:
        raise LeaseError("the change list contains no path declarations")
    for file_key, file_path in exact.items():
        for directory_key, directory_path in directories.items():
            if file_key.startswith(f"{directory_key}/") or directory_key.startswith(f"{file_key}/"):
                raise PathValidationError(f"overlapping file/directory declarations: {file_path} and {directory_path}")
    return DeclarationSet(exact=exact, directories=directories)


@dataclass(frozen=True)
class LeaseRecord:
    path: str
    path_key: str
    owner_task: str
    owner_session: str
    fencing_epoch: int
    lease_epoch: int
    mode: str
    state: str
    baseline_hash: str
    expires_at: str
    updated_at: str

    def __post_init__(self) -> None:
        if not all((self.path, self.path_key, self.owner_task, self.owner_session, self.baseline_hash)):
            raise ValueError("lease identity and baseline fields must be non-empty")
        if self.fencing_epoch < 1 or self.lease_epoch < 1:
            raise ValueError("lease epochs must be positive")
        if self.mode not in LEASE_MODES or self.state not in LEASE_STATES:
            raise ValueError("invalid lease mode or state")

    def as_mapping(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "LeaseRecord":
        return cls(**dict(value))


class LeaseRuntime:
    def __init__(
        self,
        db: RuntimeDatabase,
        sessions: SessionTaskRuntime,
        repo_root: Path | str,
        *,
        clock: Callable[[], datetime] | None = None,
        ttl: timedelta = timedelta(minutes=5),
    ) -> None:
        self.db = db
        self.sessions = sessions
        self.paths = PathNormalizer(repo_root)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.ttl = ttl

    def _now_value(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _now(self) -> str:
        return self._now_value().isoformat()

    def _load(self, conn: sqlite3.Connection, path_key: str) -> LeaseRecord | None:
        row = conn.execute(
            "SELECT state_json FROM runtime_entities WHERE entity_type='lease' AND entity_id=?", (path_key,)
        ).fetchone()
        return None if row is None else LeaseRecord.from_mapping(json.loads(row["state_json"]))

    def get(self, path: Path | str) -> LeaseRecord | None:
        normalized = self.paths.normalize(path)
        return self._load(self.db.conn, normalized.key)

    def list(self) -> tuple[LeaseRecord, ...]:
        rows = self.db.conn.execute(
            "SELECT state_json FROM runtime_entities WHERE entity_type='lease' ORDER BY entity_id"
        ).fetchall()
        return tuple(LeaseRecord.from_mapping(json.loads(row["state_json"])) for row in rows)

    def _save(self, conn: sqlite3.Connection, record: LeaseRecord) -> None:
        conn.execute(
            """INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
               VALUES ('lease',?,?,?,?) ON CONFLICT(entity_type,entity_id) DO UPDATE SET
               schema_version=excluded.schema_version,state_json=excluded.state_json,updated_at=excluded.updated_at""",
            (record.path_key, SCHEMA_VERSION, canonical_json(record.as_mapping()), self._now()),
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

    def _authorize(self, request: IPCRequest, payload: Mapping[str, Any]) -> SessionRecord:
        return self.sessions.authorize_write(
            request.session_id,
            token=str(payload.get("token", "")),
            epoch=request.fencing_epoch,
            blocking_flags=payload.get("blocking_flags"),
        )

    def _handle(self, conn: sqlite3.Connection, request: IPCRequest) -> dict[str, Any]:
        if not isinstance(request.payload, Mapping):
            raise LeaseError("payload must be an object")
        session = self._authorize(request, request.payload)
        operation = request.operation
        if operation == "lease.claim":
            record = self._claim(conn, request, session)
        elif operation == "lease.renew":
            record = self._renew(conn, request, session)
        elif operation == "lease.release":
            record = self._release(conn, request, session)
        else:
            raise LeaseError(f"unsupported lease operation: {operation}")
        return record.as_mapping()

    def _binding(self, session: SessionRecord, task_id: str, mode: str) -> None:
        binding = session.binding
        if binding is None or binding.task_id != task_id:
            raise LeaseError("session is not bound to the requested task")
        required_role = "integration" if mode == "shared" else "leaf"
        if binding.role != required_role:
            raise LeaseError(f"{mode} leases require a {required_role} Task binding")

    def _claim(self, conn: sqlite3.Connection, request: IPCRequest, session: SessionRecord) -> LeaseRecord:
        payload = request.payload
        path = self.paths.normalize(str(payload.get("path", "")))
        task_id, mode = str(payload.get("task_id", "")), str(payload.get("mode", ""))
        self._binding(session, task_id, mode)
        baseline_hash = str(payload.get("baseline_hash", ""))
        if not baseline_hash:
            raise LeaseError("baseline_hash is required")
        previous = self._load(conn, path.key)
        expired = previous is not None and datetime.fromisoformat(previous.expires_at) <= self._now_value()
        if previous is not None and previous.state != "released" and (previous.state != "active" or not expired):
            self._audit(conn, request.request_id, "lease.claim-conflict", {"path": path.path, "holder": previous.as_mapping()})
            raise LeaseConflictError(f"path already has a writer: {previous.path}")
        epoch = 1 if previous is None else previous.lease_epoch + 1
        now = self._now_value()
        record = LeaseRecord(
            path.path, path.key, task_id, session.session_id, session.fencing_epoch, epoch, mode, "active",
            baseline_hash, (now + self.ttl).isoformat(), now.isoformat(),
        )
        self._save(conn, record)
        self._audit(conn, request.request_id, "lease.claimed", record.as_mapping())
        return record

    def _owned(self, conn: sqlite3.Connection, request: IPCRequest, session: SessionRecord) -> LeaseRecord:
        path = self.paths.normalize(str(request.payload.get("path", "")))
        record = self._load(conn, path.key)
        if record is None:
            raise LeaseError(f"unknown lease: {path.path}")
        if record.path != path.path:
            raise LeaseConflictError(f"path casing differs from leased path: {record.path}")
        supplied_epoch = request.payload.get("lease_epoch")
        if record.owner_session != session.session_id or record.fencing_epoch != session.fencing_epoch:
            raise FencedError()
        if not isinstance(supplied_epoch, int) or supplied_epoch != record.lease_epoch:
            raise FencedError()
        return record

    def _renew(self, conn: sqlite3.Connection, request: IPCRequest, session: SessionRecord) -> LeaseRecord:
        record = self._owned(conn, request, session)
        self._binding(session, record.owner_task, record.mode)
        if record.state != "active" or datetime.fromisoformat(record.expires_at) <= self._now_value():
            raise LeaseError("only an unexpired active lease can be renewed")
        now = self._now_value()
        record = replace(record, lease_epoch=record.lease_epoch + 1, expires_at=(now + self.ttl).isoformat(), updated_at=now.isoformat())
        self._save(conn, record)
        self._audit(conn, request.request_id, "lease.renewed", record.as_mapping())
        return record

    def _release(self, conn: sqlite3.Connection, request: IPCRequest, session: SessionRecord) -> LeaseRecord:
        record = self._owned(conn, request, session)
        self._binding(session, record.owner_task, record.mode)
        if record.state != "active":
            raise LeaseError("only an active lease can be released directly")
        record = self._transition(conn, record, "released", request.request_id, "lease.released")
        return record

    def _transition(
        self, conn: sqlite3.Connection, record: LeaseRecord, state: str, request_id: str | None, event: str
    ) -> LeaseRecord:
        record = replace(record, state=state, lease_epoch=record.lease_epoch + 1, updated_at=self._now())
        self._save(conn, record)
        self._audit(conn, request_id, event, record.as_mapping())
        return record

    def freeze_for_handoff(
        self, conn: sqlite3.Connection, record: LeaseRecord, *, session: SessionRecord, request_id: str | None
    ) -> LeaseRecord:
        if record.owner_session != session.session_id or record.fencing_epoch != session.fencing_epoch:
            raise FencedError()
        if record.state != "active":
            raise LeaseError("handoff requires an active source lease")
        return self._transition(conn, record, "frozen", request_id, "lease.handoff-frozen")

    def release_for_handoff(
        self, conn: sqlite3.Connection, record: LeaseRecord, *, request_id: str | None
    ) -> LeaseRecord:
        if record.state != "frozen":
            raise LeaseError("handoff release requires a frozen lease")
        return self._transition(conn, record, "handoff-released", request_id, "lease.handoff-released")

    def claim_from_handoff(
        self,
        conn: sqlite3.Connection,
        record: LeaseRecord,
        *,
        target: SessionRecord,
        task_id: str,
        baseline_hash: str,
        request_id: str | None,
    ) -> LeaseRecord:
        self._binding(target, task_id, "shared")
        if not baseline_hash:
            raise LeaseError("baseline_hash is required")
        if record.state != "handoff-released":
            raise LeaseError("handoff target cannot claim before source release")
        now = self._now_value()
        claimed = replace(
            record, owner_task=task_id, owner_session=target.session_id, fencing_epoch=target.fencing_epoch,
            lease_epoch=record.lease_epoch + 1, mode="shared", state="active", baseline_hash=baseline_hash,
            expires_at=(now + self.ttl).isoformat(), updated_at=now.isoformat(),
        )
        self._save(conn, claimed)
        self._audit(conn, request_id, "lease.handoff-claimed", claimed.as_mapping())
        return claimed
