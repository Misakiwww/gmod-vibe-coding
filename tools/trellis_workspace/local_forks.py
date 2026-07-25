from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping

if __package__:
    from .db import canonical_json
else:
    from db import canonical_json


TOMBSTONE_HASH = hashlib.sha256(b"trellis-workspace:tombstone:v1").hexdigest()
HASH_CLASSES = frozenset({"clean", "local-changed", "upstream-changed", "both-changed"})
INTENTS = frozenset({"managed", "intentional-divergence"})


class LocalForkError(RuntimeError):
    pass


def _path(value: str) -> str:
    pure = PurePosixPath(value)
    if not value or pure.is_absolute() or ".." in pure.parts or "\x00" in value:
        raise LocalForkError(f"unsafe local-fork path: {value!r}")
    return pure.as_posix()


def hash_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def hash_path(root: Path | str, relative: str) -> str:
    path = Path(root).resolve().joinpath(*PurePosixPath(_path(relative)).parts)
    try:
        path.parent.resolve().relative_to(Path(root).resolve())
    except ValueError as exc:
        raise LocalForkError(f"path escapes repository: {relative}") from exc
    if path.is_symlink():
        return hash_bytes(b"link\0" + path.readlink().as_posix().encode("utf-8", "surrogateescape"))
    if not path.is_file():
        return TOMBSTONE_HASH
    return hash_bytes(path.read_bytes())


def classify_hashes(baseline: str, local: str, upstream: str) -> str:
    if not all(isinstance(item, str) and item for item in (baseline, local, upstream)):
        raise LocalForkError("baseline/local/upstream hashes must be non-empty strings")
    local_changed, upstream_changed = local != baseline, upstream != baseline
    if not local_changed and not upstream_changed:
        return "clean"
    if local_changed and not upstream_changed:
        return "local-changed"
    if not local_changed and upstream_changed:
        return "upstream-changed"
    return "both-changed"


@dataclass(frozen=True)
class LocalForkEntry:
    path: str
    upstream_source: str
    upstream_version: str
    baseline_hash: str
    local_hash: str
    intent: str
    owner: str
    allowed_divergence: bool = False
    platform_mirrors: tuple[str, ...] = ()
    verify_commands: tuple[str, ...] = ()
    rollback: str = "checkpoint"
    last_update_task: str | None = None
    last_update_receipt: str | None = None

    def __post_init__(self) -> None:
        normalized = _path(self.path)
        object.__setattr__(self, "path", normalized)
        if not all((self.upstream_source, self.upstream_version, self.baseline_hash,
                    self.local_hash, self.owner, self.rollback)):
            raise LocalForkError("local-fork identity, hashes, owner and rollback are required")
        if self.intent not in INTENTS:
            raise LocalForkError(f"unknown local-fork intent: {self.intent}")
        if self.allowed_divergence and self.intent != "intentional-divergence":
            raise LocalForkError("allowed_divergence requires intentional-divergence intent")
        mirrors = tuple(sorted({_path(item) for item in self.platform_mirrors}))
        commands = tuple(dict.fromkeys(self.verify_commands))
        if any(not command.strip() for command in commands):
            raise LocalForkError("verify commands must be non-empty")
        object.__setattr__(self, "platform_mirrors", mirrors)
        object.__setattr__(self, "verify_commands", commands)

    def as_mapping(self) -> dict[str, Any]:
        value = dict(self.__dict__)
        value["platform_mirrors"] = list(self.platform_mirrors)
        value["verify_commands"] = list(self.verify_commands)
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "LocalForkEntry":
        data = dict(value)
        data["platform_mirrors"] = tuple(data.get("platform_mirrors", ()))
        data["verify_commands"] = tuple(data.get("verify_commands", ()))
        return cls(**data)


@dataclass(frozen=True)
class ForkResolution:
    path: str
    baseline_hash: str
    local_hash: str
    upstream_hash: str
    result_hash: str
    operator: str
    reason: str
    resolved_at: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", _path(self.path))
        if not all((self.baseline_hash, self.local_hash, self.upstream_hash, self.result_hash,
                    self.operator, self.reason, self.resolved_at)):
            raise LocalForkError("manual resolution requires hashes, operator, reason and time")

    def as_mapping(self) -> dict[str, str]:
        return dict(self.__dict__)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ForkResolution":
        return cls(**dict(value))


@dataclass(frozen=True)
class ForkAssessment:
    entry: LocalForkEntry
    baseline_hash: str
    local_hash: str
    upstream_hash: str
    classification: str
    result_hash: str | None
    resolution: ForkResolution | None
    blockers: tuple[str, ...]

    @property
    def resolved(self) -> bool:
        return self.result_hash is not None and not self.blockers

    def as_mapping(self) -> dict[str, Any]:
        return {
            "entry": self.entry.as_mapping(), "baseline_hash": self.baseline_hash,
            "local_hash": self.local_hash, "upstream_hash": self.upstream_hash,
            "classification": self.classification, "result_hash": self.result_hash,
            "resolution": None if self.resolution is None else self.resolution.as_mapping(),
            "blockers": list(self.blockers), "resolved": self.resolved,
        }


def assess_entry(
    entry: LocalForkEntry,
    *,
    local_hash: str,
    upstream_hash: str,
    resolution: ForkResolution | None = None,
) -> ForkAssessment:
    classification = classify_hashes(entry.baseline_hash, local_hash, upstream_hash)
    blockers: list[str] = []
    result_hash: str | None = None
    if resolution is not None:
        expected = (entry.path, entry.baseline_hash, local_hash, upstream_hash)
        actual = (resolution.path, resolution.baseline_hash, resolution.local_hash, resolution.upstream_hash)
        if actual != expected:
            blockers.append("manual resolution is stale for current base/local/upstream hashes")
        else:
            result_hash = resolution.result_hash
    if resolution is None:
        if classification == "clean":
            result_hash = local_hash
        elif classification == "upstream-changed":
            result_hash = upstream_hash
        elif classification == "local-changed" and entry.allowed_divergence:
            result_hash = local_hash
        elif classification == "both-changed":
            blockers.append("both-changed requires explicit manual resolution")
        elif entry.intent == "intentional-divergence":
            blockers.append("intentional divergence is not registered as allowed")
        else:
            blockers.append("local change requires explicit manual resolution")
    return ForkAssessment(entry, entry.baseline_hash, local_hash, upstream_hash,
                          classification, result_hash, resolution, tuple(blockers))


def assessment_digest(assessments: Iterable[ForkAssessment]) -> str:
    payload = [item.as_mapping() for item in sorted(assessments, key=lambda item: item.entry.path)]
    return hash_bytes(canonical_json(payload).encode("utf-8"))


def convergence_entries(
    assessments: Iterable[ForkAssessment], *, task_id: str, receipt_id: str, trellis_version: str
) -> tuple[LocalForkEntry, ...]:
    result: list[LocalForkEntry] = []
    for item in sorted(assessments, key=lambda value: value.entry.path):
        if not item.resolved or item.result_hash is None:
            raise LocalForkError(f"cannot converge unresolved local fork: {item.entry.path}")
        result.append(LocalForkEntry(
            path=item.entry.path, upstream_source=item.entry.upstream_source,
            upstream_version=trellis_version, baseline_hash=item.upstream_hash,
            local_hash=item.result_hash, intent=item.entry.intent, owner=item.entry.owner,
            allowed_divergence=item.entry.allowed_divergence,
            platform_mirrors=item.entry.platform_mirrors, verify_commands=item.entry.verify_commands,
            rollback=item.entry.rollback, last_update_task=task_id, last_update_receipt=receipt_id,
        ))
    return tuple(result)
