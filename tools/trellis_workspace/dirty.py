from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Protocol

if __package__:
    from .lease import DeclarationSet, LeaseRecord, PathNormalizer, PathValidationError
else:  # Direct module-directory import used by script-style callers.
    from lease import DeclarationSet, LeaseRecord, PathNormalizer, PathValidationError


KNOWN_STATUSES = frozenset({"added", "modified", "deleted", "renamed", "untracked"})
OWNED_CATEGORIES = frozenset({"owned", "shared"})


@dataclass(frozen=True)
class GitChange:
    status: str
    path: str
    old_path: str | None = None
    ignored: bool = False
    submodule: bool = False
    generated: bool = False


class GitStatusAdapter(Protocol):
    def changes(self) -> Iterable[GitChange]: ...


@dataclass(frozen=True)
class DirtyEntry:
    status: str
    path: str
    old_path: str | None
    category: str
    reason: str


@dataclass(frozen=True)
class ReconcileResult:
    entries: tuple[DirtyEntry, ...]
    committable_paths: tuple[str, ...]
    blocking_flags: dict[str, bool]

    @property
    def can_commit(self) -> bool:
        return bool(self.committable_paths) and not any(
            self.blocking_flags[key] for key in ("pending_handoff", "pending_commit", "unknown")
        )


def _path_category(
    path: str,
    *,
    task_id: str, session_id: str, fencing_epoch: int, task_role: str,
    declarations: DeclarationSet,
    leases: dict[str, LeaseRecord],
    normalizer: PathNormalizer,
    now: datetime,
) -> tuple[str, str, str]:
    normalized = normalizer.normalize(path)
    if not declarations.declares(normalized):
        return normalized.path, "orphan", "path is not an exact Task declaration"
    lease = leases.get(normalized.key)
    if lease is None:
        return normalized.path, "orphan", "declared path has no runtime lease"
    if lease.path != normalized.path:
        return normalized.path, "conflict", f"case collision with leased path {lease.path}"
    if lease.state != "active":
        return normalized.path, "conflict", f"lease is {lease.state}"
    if datetime.fromisoformat(lease.expires_at) <= now:
        return normalized.path, "conflict", "lease is expired"
    if lease.owner_task != task_id or lease.owner_session != session_id:
        return normalized.path, "conflict", "lease belongs to another Task or session"
    if lease.fencing_epoch != fencing_epoch:
        return normalized.path, "conflict", "lease belongs to a stale session epoch"
    if task_role != ("integration" if lease.mode == "shared" else "leaf"):
        return normalized.path, "conflict", "current Task binding role cannot hold this lease mode"
    category = "shared" if lease.mode == "shared" else "owned"
    return normalized.path, category, "declaration and active lease agree"


def reconcile_dirty(
    changes: Iterable[GitChange],
    *,
    task_id: str, session_id: str, fencing_epoch: int, task_role: str,
    declarations: DeclarationSet,
    leases: Iterable[LeaseRecord],
    normalizer: PathNormalizer,
    pending_handoff: bool = False,
    pending_commit: bool = False,
    now: datetime | None = None,
) -> ReconcileResult:
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    lease_map = {record.path_key: record for record in leases}
    entries: list[DirtyEntry] = []
    committable: set[str] = set()
    seen_case: dict[str, str] = {}
    for change in changes:
        try:
            current = normalizer.normalize(change.path)
        except PathValidationError as exc:
            entries.append(DirtyEntry(change.status, change.path, change.old_path, "conflict", str(exc)))
            continue
        previous_case = seen_case.get(current.key)
        if previous_case is not None and previous_case != current.path:
            entries.append(DirtyEntry(change.status, current.path, change.old_path, "conflict", "dirty paths collide by case"))
            continue
        seen_case[current.key] = current.path
        if change.ignored or change.submodule:
            marker = "ignored" if change.ignored else "submodule"
            entries.append(DirtyEntry(change.status, current.path, change.old_path, "conflict", f"explicit {marker} boundary"))
            continue
        if change.generated:
            entries.append(DirtyEntry(change.status, current.path, change.old_path, "generated", "explicit generated marker"))
            continue
        if change.status not in KNOWN_STATUSES:
            entries.append(DirtyEntry(change.status, current.path, change.old_path, "conflict", "unknown Git status"))
            continue
        path, category, reason = _path_category(
            change.path, task_id=task_id, session_id=session_id, fencing_epoch=fencing_epoch, task_role=task_role,
            declarations=declarations,
            leases=lease_map, normalizer=normalizer, now=current_time,
        )
        if change.status == "renamed":
            if not change.old_path:
                category, reason = "conflict", "rename is missing old_path"
            else:
                try:
                    old_path, old_category, old_reason = _path_category(
                        change.old_path, task_id=task_id, session_id=session_id, fencing_epoch=fencing_epoch,
                        task_role=task_role, declarations=declarations,
                        leases=lease_map, normalizer=normalizer, now=current_time,
                    )
                except PathValidationError as exc:
                    old_path, old_category, old_reason = change.old_path, "conflict", str(exc)
                if old_category not in OWNED_CATEGORIES or category not in OWNED_CATEGORIES:
                    category = "conflict" if "conflict" in {old_category, category} else "orphan"
                    reason = f"rename source {old_path}: {old_reason}; target: {reason}"
        entries.append(DirtyEntry(change.status, path, change.old_path, category, reason))
        if category in OWNED_CATEGORIES:
            committable.add(path)
            if change.old_path:
                committable.add(normalizer.normalize(change.old_path).path)
    unknown = any(entry.category in {"orphan", "conflict"} for entry in entries)
    return ReconcileResult(
        entries=tuple(entries),
        committable_paths=tuple(sorted(committable)),
        blocking_flags={
            "dirty": bool(entries),
            "pending_handoff": bool(pending_handoff),
            "pending_commit": bool(pending_commit),
            "unknown": unknown,
        },
    )


def scan_dirty(adapter: GitStatusAdapter, **kwargs: object) -> ReconcileResult:
    return reconcile_dirty(adapter.changes(), **kwargs)  # type: ignore[arg-type]
