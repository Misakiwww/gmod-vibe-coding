from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from uuid import uuid4

if __package__:
    from .checkpoint import MANUAL_REASONS, CheckpointError, CheckpointRecord, CheckpointRuntime
    from .db import SCHEMA_VERSION, canonical_json
else:  # Direct module-directory import used by script-style callers.
    from checkpoint import MANUAL_REASONS, CheckpointError, CheckpointRecord, CheckpointRuntime
    from db import SCHEMA_VERSION, canonical_json


class GCError(RuntimeError):
    pass


def _manual_hold(record: CheckpointRecord) -> bool:
    if record.reason == "gc-protection":
        return True
    return (record.protection or record.kind == "rescue" or record.manual_only or record.reason in MANUAL_REASONS) \
        and not record.released


@dataclass(frozen=True)
class GCDecision:
    checkpoint_id: str
    action: str
    reason: str

    def as_mapping(self) -> dict[str, str]:
        return dict(self.__dict__)


@dataclass(frozen=True)
class GCPlan:
    plan_id: str
    decisions: tuple[GCDecision, ...]
    created_at: str

    @property
    def candidates(self) -> tuple[str, ...]:
        return tuple(item.checkpoint_id for item in self.decisions if item.action == "candidate")

    def as_mapping(self) -> dict[str, Any]:
        return {"plan_id": self.plan_id, "decisions": [item.as_mapping() for item in self.decisions],
                "created_at": self.created_at}


@dataclass(frozen=True)
class GCJournal:
    journal_id: str
    protection_checkpoint_id: str
    state: str
    candidates: tuple[str, ...]
    swept: tuple[str, ...]
    pending: tuple[str, ...]
    created_at: str
    updated_at: str
    error: str | None = None

    def as_mapping(self) -> dict[str, Any]:
        value = dict(self.__dict__)
        value["candidates"], value["swept"], value["pending"] = list(self.candidates), list(self.swept), list(self.pending)
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "GCJournal":
        data = dict(value)
        for key in ("candidates", "swept", "pending"):
            data[key] = tuple(data[key])
        return cls(**data)


class CheckpointGC:
    def __init__(self, checkpoints: CheckpointRuntime, *, retention: timedelta = timedelta(days=30),
                 per_task: int = 20) -> None:
        self.checkpoints, self.db, self.git = checkpoints, checkpoints.db, checkpoints.git
        self.retention, self.per_task = retention, per_task

    def release_manual(self, checkpoint_id: str, *, confirmed: bool = False) -> CheckpointRecord:
        if not confirmed:
            raise GCError("manual-only checkpoint release requires explicit confirmation")
        record = self.checkpoints.get(checkpoint_id)
        if record.reason == "gc-protection":
            raise GCError("mandatory GC protection checkpoints cannot be released")
        released = replace(record, released=True)
        with self.db.transaction() as conn:
            self.checkpoints._save(conn, released, "checkpoint.manual-released")
        return released

    def mark(self, task_states: Mapping[str, str] | Callable[[str], str | None], *,
             now: datetime | None = None) -> GCPlan:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        records = self.checkpoints.list(include_swept=False)
        by_task: dict[str, list[CheckpointRecord]] = {}
        for record in records:
            by_task.setdefault(record.task_id, []).append(record)
        newest = {record.checkpoint_id for values in by_task.values()
                  for record in sorted((item for item in values if item.kind == "checkpoint"
                                        and not item.protection and not item.manual_only
                                        and item.reason not in MANUAL_REASONS),
                                       key=lambda item: item.created_at, reverse=True)[:self.per_task]}
        decisions: list[GCDecision] = []
        for record in records:
            state = task_states(record.task_id) if callable(task_states) else task_states.get(record.task_id)
            age = current.astimezone(timezone.utc) - datetime.fromisoformat(record.created_at).astimezone(timezone.utc)
            if record.state != "active":
                decision = GCDecision(record.checkpoint_id, "protect", f"checkpoint state is {record.state}")
            elif state is None or state not in {"archived", "completed"}:
                decision = GCDecision(record.checkpoint_id, "protect", "Task is unknown, active, failed, or unarchived")
            elif _manual_hold(record):
                decision = GCDecision(record.checkpoint_id, "protect", "manual-only/protection checkpoint is unreleased")
            elif age <= self.retention:
                decision = GCDecision(record.checkpoint_id, "protect", "inside retention window")
            elif record.checkpoint_id in newest:
                decision = GCDecision(record.checkpoint_id, "protect", "inside per-Task recent checkpoint floor")
            else:
                decision = GCDecision(record.checkpoint_id, "candidate", "ordinary released checkpoint exceeded retention")
            decisions.append(decision)
        return GCPlan(uuid4().hex, tuple(decisions), self.checkpoints._now())

    def _save(self, conn: sqlite3.Connection, journal: GCJournal, event: str) -> None:
        payload = canonical_json(journal.as_mapping())
        conn.execute("""INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
                        VALUES ('gc_journal',?,?,?,?) ON CONFLICT(entity_type,entity_id) DO UPDATE SET
                        schema_version=excluded.schema_version,state_json=excluded.state_json,updated_at=excluded.updated_at""",
                     (journal.journal_id, SCHEMA_VERSION, payload, journal.updated_at))
        conn.execute("INSERT INTO events(event_id,request_id,event_type,schema_version,payload_json,created_at) VALUES (?,?,?,?,?,?)",
                     (uuid4().hex, None, event, SCHEMA_VERSION, payload, journal.updated_at))

    def get_journal(self, journal_id: str) -> GCJournal:
        row = self.db.conn.execute("SELECT state_json FROM runtime_entities WHERE entity_type='gc_journal' AND entity_id=?",
                                   (journal_id,)).fetchone()
        if row is None:
            raise GCError(f"unknown GC journal: {journal_id}")
        return GCJournal.from_mapping(json.loads(row["state_json"]))

    def _apply(self, journal: GCJournal, failure_injector: Callable[[int, str], None] | None) -> GCJournal:
        swept = list(journal.swept)
        for index, checkpoint_id in enumerate(tuple(journal.pending)):
            record = self.checkpoints.get(checkpoint_id)
            try:
                if _manual_hold(record):
                    raise GCError(f"protected checkpoint entered sweep: {checkpoint_id}")
                target = self.git.ref(record.ref)
                if target is not None and target != record.object_id:
                    raise GCError(f"ref/object mismatch during sweep: {checkpoint_id}")
                report = self.checkpoints.verify(record, require_ref=target is not None)
                if not report.valid:
                    raise GCError(f"checkpoint failed verification during sweep: {checkpoint_id}")
                if failure_injector:
                    failure_injector(index, "before-ref")
                if target is not None:
                    self.git.run("update-ref", "-d", record.ref, record.object_id)
                if failure_injector:
                    failure_injector(index, "after-ref")
                swept_record = replace(record, state="swept")
                with self.db.transaction() as conn:
                    self.checkpoints._save(conn, swept_record, "checkpoint.swept")
                swept.append(checkpoint_id)
                pending = tuple(item for item in journal.pending if item not in swept)
                journal = replace(journal, swept=tuple(swept), pending=pending,
                                  updated_at=self.checkpoints._now(), error=None)
                with self.db.transaction() as conn:
                    self._save(conn, journal, "gc.progress")
            except Exception as exc:
                failed = replace(journal, state="recovery-required", swept=tuple(swept),
                                 pending=tuple(item for item in journal.pending if item not in swept),
                                 updated_at=self.checkpoints._now(), error=str(exc))
                with self.db.transaction() as conn:
                    self._save(conn, failed, "gc.recovery-required")
                return failed
        completed = replace(journal, state="completed", pending=(), updated_at=self.checkpoints._now(), error=None)
        with self.db.transaction() as conn:
            self._save(conn, completed, "gc.completed")
        return completed

    def sweep(self, plan: GCPlan, *, task_id: str, session_id: str, fencing_epoch: int,
              task_states: Mapping[str, str] | Callable[[str], str | None] | None = None,
              confirmed: bool = False, failure_injector: Callable[[int, str], None] | None = None) -> GCJournal:
        if not confirmed:
            raise GCError("GC sweep requires explicit confirmation")
        if plan.candidates:
            if task_states is None:
                raise GCError("GC sweep requires current Task states")
            live = {item.checkpoint_id for item in self.mark(task_states).decisions if item.action == "candidate"}
            if any(checkpoint_id not in live for checkpoint_id in plan.candidates):
                raise GCError("GC plan is stale or contains a protected checkpoint")
        protection = self.checkpoints.create(task_id=task_id, session_id=session_id, fencing_epoch=fencing_epoch,
                                             reason="gc-protection", kind="rescue", protection=True, manual_only=True)
        if not self.checkpoints.verify(protection).valid:
            raise GCError("mandatory GC protection checkpoint failed verification")
        now = self.checkpoints._now()
        journal = GCJournal(plan.plan_id, protection.checkpoint_id, "sweeping", plan.candidates, (), plan.candidates,
                            now, now)
        with self.db.transaction() as conn:
            self._save(conn, journal, "gc.started")
        return self._apply(journal, failure_injector)

    def resume(self, journal_id: str, *, task_states: Mapping[str, str] | Callable[[str], str | None] | None = None,
               failure_injector: Callable[[int, str], None] | None = None) -> GCJournal:
        journal = self.get_journal(journal_id)
        if journal.state not in {"sweeping", "recovery-required"}:
            return journal
        if not self.checkpoints.verify(journal.protection_checkpoint_id).valid:
            raise GCError("GC protection checkpoint is invalid")
        if journal.pending:
            if task_states is None:
                raise GCError("GC resume requires current Task states")
            live = {item.checkpoint_id for item in self.mark(task_states).decisions if item.action == "candidate"}
            for checkpoint_id in journal.pending:
                if self.checkpoints.get(checkpoint_id).state != "swept" and checkpoint_id not in live:
                    raise GCError("GC journal contains a checkpoint that is no longer eligible")
        return self._apply(replace(journal, state="sweeping", error=None), failure_injector)


CheckpointGarbageCollector = CheckpointGC
