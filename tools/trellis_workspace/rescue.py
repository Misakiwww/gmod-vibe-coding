from __future__ import annotations

import json
import os
import sqlite3
import stat
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping
from uuid import uuid4

if __package__:
    from .checkpoint import CheckpointError, CheckpointRecord, CheckpointRuntime
    from .db import SCHEMA_VERSION, canonical_json
else:  # Direct module-directory import used by script-style callers.
    from checkpoint import CheckpointError, CheckpointRecord, CheckpointRuntime
    from db import SCHEMA_VERSION, canonical_json


RESCUE_REASONS = frozenset({
    "kill", "interruption", "external-reset", "external-clean", "external-git", "handoff",
    "update", "break-glass", "restore-before-restore", "gc-protection", "manual-only",
})


class RestoreError(RuntimeError):
    pass


@dataclass(frozen=True)
class RestoreEntry:
    path: str
    action: str
    current: str | None
    target: str | None
    mode: str | None
    conflict: str | None = None

    def as_mapping(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass(frozen=True)
class RestorePlan:
    plan_id: str
    checkpoint_id: str
    entries: tuple[RestoreEntry, ...]
    allowed_paths: tuple[str, ...]
    created_at: str

    @property
    def conflicts(self) -> tuple[RestoreEntry, ...]:
        return tuple(entry for entry in self.entries if entry.conflict)

    def as_mapping(self) -> dict[str, Any]:
        return {"plan_id": self.plan_id, "checkpoint_id": self.checkpoint_id,
                "entries": [entry.as_mapping() for entry in self.entries],
                "allowed_paths": list(self.allowed_paths), "created_at": self.created_at}


@dataclass(frozen=True)
class RestoreJournal:
    journal_id: str
    checkpoint_id: str
    rescue_checkpoint_id: str
    state: str
    entries: tuple[RestoreEntry, ...]
    applied: tuple[str, ...]
    pending: tuple[str, ...]
    created_at: str
    updated_at: str
    error: str | None = None

    def as_mapping(self) -> dict[str, Any]:
        value = dict(self.__dict__)
        value["entries"] = [entry.as_mapping() for entry in self.entries]
        value["applied"], value["pending"] = list(self.applied), list(self.pending)
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "RestoreJournal":
        data = dict(value)
        data["entries"] = tuple(RestoreEntry(**entry) for entry in data["entries"])
        data["applied"], data["pending"] = tuple(data["applied"]), tuple(data["pending"])
        return cls(**data)


class RescueRuntime:
    def __init__(self, checkpoints: CheckpointRuntime) -> None:
        self.checkpoints = checkpoints
        self.db, self.git = checkpoints.db, checkpoints.git

    def create(self, *, task_id: str, session_id: str, fencing_epoch: int, reason: str,
               checkpoint_id: str | None = None, paths: tuple[str, ...] = ()) -> CheckpointRecord:
        if reason not in RESCUE_REASONS:
            raise CheckpointError(f"unknown rescue reason: {reason}")
        return self.checkpoints.create(task_id=task_id, session_id=session_id, fencing_epoch=fencing_epoch,
                                       reason=reason, kind="rescue", protection=True, manual_only=True,
                                       checkpoint_id=checkpoint_id, paths=paths)

    def _current(self, path: str) -> tuple[str | None, str | None]:
        value = self.git.current_blob(path)
        return (None, None) if value is None else (f"{value[0]}:{value[1]}", value[0])

    def preview(self, checkpoint: CheckpointRecord | str, *, allowed_paths: set[str] | None = None) -> RestorePlan:
        record = self.checkpoints.get(checkpoint) if isinstance(checkpoint, str) else checkpoint
        manifest = self.checkpoints.manifest(record)
        allowed = None if allowed_paths is None else {self.git.safe_path(path).relative_to(self.git.root).as_posix()
                                                     for path in allowed_paths}
        entries: list[RestoreEntry] = []
        for item in manifest["files"]:
            path, target_blob, mode = item["path"], item.get("blob"), item.get("mode")
            current, _current_mode = self._current(path)
            target = None if target_blob is None else f"{mode}:{target_blob}"
            if current == target:
                continue
            action = "delete" if target is None else ("create" if current is None else "update")
            conflict = None if allowed is None or path in allowed else "path is outside the approved restore scope"
            entries.append(RestoreEntry(path, action, current, target, mode, conflict))
        scope = tuple(sorted(allowed if allowed is not None else (entry.path for entry in entries)))
        return RestorePlan(uuid4().hex, record.checkpoint_id, tuple(entries), scope, self.checkpoints._now())

    def _save(self, conn: sqlite3.Connection, journal: RestoreJournal, event: str) -> None:
        payload = canonical_json(journal.as_mapping())
        conn.execute("""INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
                        VALUES ('restore_journal',?,?,?,?) ON CONFLICT(entity_type,entity_id) DO UPDATE SET
                        schema_version=excluded.schema_version,state_json=excluded.state_json,updated_at=excluded.updated_at""",
                     (journal.journal_id, SCHEMA_VERSION, payload, journal.updated_at))
        conn.execute("INSERT INTO events(event_id,request_id,event_type,schema_version,payload_json,created_at) VALUES (?,?,?,?,?,?)",
                     (uuid4().hex, None, event, SCHEMA_VERSION, payload, journal.updated_at))

    def get_journal(self, journal_id: str) -> RestoreJournal:
        row = self.db.conn.execute("SELECT state_json FROM runtime_entities WHERE entity_type='restore_journal' AND entity_id=?",
                                   (journal_id,)).fetchone()
        if row is None:
            raise RestoreError(f"unknown restore journal: {journal_id}")
        return RestoreJournal.from_mapping(json.loads(row["state_json"]))

    def _write_target(self, entry: RestoreEntry) -> None:
        path = self.git.safe_path(entry.path)
        if entry.action == "delete":
            if path.is_dir() and not path.is_symlink():
                raise RestoreError(f"refusing to delete directory boundary: {entry.path}")
            path.unlink(missing_ok=True)
            return
        if entry.target is None or entry.mode is None:
            raise RestoreError(f"missing target for {entry.path}")
        blob = entry.target.split(":", 1)[1]
        data = self.git.run("cat-file", "blob", blob)
        path.parent.mkdir(parents=True, exist_ok=True)
        if entry.mode == "120000":
            target = data.decode("utf-8", "surrogateescape")
            temporary = path.with_name(f".{path.name}.trellis-{uuid4().hex}")
            os.symlink(target, temporary)
            os.replace(temporary, path)
            return
        handle, name = tempfile.mkstemp(prefix=f".{path.name}.trellis-", dir=path.parent)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if entry.mode == "100755":
                os.chmod(name, os.stat(name).st_mode | stat.S_IXUSR)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)

    def _apply(self, journal: RestoreJournal, failure_injector: Callable[[int, str], None] | None) -> RestoreJournal:
        applied = list(journal.applied)
        entry_by_path = {entry.path: entry for entry in journal.entries}
        for index, path in enumerate(tuple(journal.pending)):
            entry = entry_by_path[path]
            current, _ = self._current(path)
            if current == entry.target:
                applied.append(path)
                journal = replace(journal, applied=tuple(applied),
                                  pending=tuple(item for item in journal.pending if item not in applied),
                                  updated_at=self.checkpoints._now(), error=None)
                with self.db.transaction() as conn:
                    self._save(conn, journal, "restore.progress")
                continue
            if current != entry.current:
                failed = replace(journal, state="recovery-required", applied=tuple(applied),
                                 pending=tuple(item for item in journal.pending if item not in applied),
                                 updated_at=self.checkpoints._now(), error=f"workspace changed before apply: {path}")
                with self.db.transaction() as conn:
                    self._save(conn, failed, "restore.recovery-required")
                return failed
            try:
                if failure_injector:
                    failure_injector(index, path)
                self._write_target(entry)
            except Exception as exc:
                failed = replace(journal, state="recovery-required", applied=tuple(applied),
                                 pending=tuple(item for item in journal.pending if item not in applied),
                                 updated_at=self.checkpoints._now(), error=str(exc))
                with self.db.transaction() as conn:
                    self._save(conn, failed, "restore.recovery-required")
                return failed
            applied.append(path)
            remaining = tuple(item for item in journal.pending if item not in applied)
            journal = replace(journal, applied=tuple(applied), pending=remaining, updated_at=self.checkpoints._now())
            with self.db.transaction() as conn:
                self._save(conn, journal, "restore.progress")
        mismatched = [entry.path for entry in journal.entries if self._current(entry.path)[0] != entry.target]
        if mismatched:
            failed = replace(journal, state="recovery-required", updated_at=self.checkpoints._now(),
                             error=f"restored paths changed before verification: {', '.join(mismatched)}")
            with self.db.transaction() as conn:
                self._save(conn, failed, "restore.recovery-required")
            return failed
        completed = replace(journal, state="applied", pending=(), updated_at=self.checkpoints._now(), error=None)
        with self.db.transaction() as conn:
            self._save(conn, completed, "restore.applied")
        return completed

    def execute(self, plan: RestorePlan, *, task_id: str, session_id: str, fencing_epoch: int,
                confirmed: bool = False, failure_injector: Callable[[int, str], None] | None = None) -> RestoreJournal:
        if not confirmed:
            raise RestoreError("restore requires explicit confirmation")
        if plan.conflicts or any(entry.path not in set(plan.allowed_paths) for entry in plan.entries):
            raise RestoreError("restore plan contains paths outside the approved scope")
        if not self.checkpoints.verify(plan.checkpoint_id).valid:
            raise RestoreError("source checkpoint failed verification")
        fresh = self.preview(plan.checkpoint_id, allowed_paths=set(plan.allowed_paths))
        if fresh.entries != plan.entries or fresh.allowed_paths != plan.allowed_paths:
            raise RestoreError("restore plan is stale or tampered")
        rescue = self.create(task_id=task_id, session_id=session_id, fencing_epoch=fencing_epoch,
                             reason="restore-before-restore", paths=tuple(entry.path for entry in plan.entries))
        if not self.checkpoints.verify(rescue).valid:
            raise RestoreError("rescue-before-restore failed verification")
        now = self.checkpoints._now()
        pending = tuple(entry.path for entry in plan.entries)
        journal = RestoreJournal(plan.plan_id, plan.checkpoint_id, rescue.checkpoint_id, "applying", plan.entries,
                                 (), pending, now, now)
        with self.db.transaction() as conn:
            self._save(conn, journal, "restore.started")
        return self._apply(journal, failure_injector)

    def resume(self, journal_id: str, *, failure_injector: Callable[[int, str], None] | None = None) -> RestoreJournal:
        journal = self.get_journal(journal_id)
        if journal.state not in {"applying", "recovery-required"}:
            return journal
        if not self.checkpoints.verify(journal.rescue_checkpoint_id).valid:
            raise RestoreError("restore rescue checkpoint is no longer valid")
        return self._apply(replace(journal, state="applying", error=None), failure_injector)

    def rollback(self, journal_id: str, *, task_id: str, session_id: str, fencing_epoch: int,
                 confirmed: bool = False) -> RestoreJournal:
        journal = self.get_journal(journal_id)
        plan = self.preview(journal.rescue_checkpoint_id, allowed_paths={entry.path for entry in journal.entries})
        return self.execute(plan, task_id=task_id, session_id=session_id, fencing_epoch=fencing_epoch,
                            confirmed=confirmed)


RestoreRuntime = RescueRuntime
