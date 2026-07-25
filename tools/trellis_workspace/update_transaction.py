from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol
from uuid import uuid4

if __package__:
    from .checkpoint import CheckpointRecord, CheckpointRuntime
    from .commit_coordinator import CommitCoordinator, CommitRequest, RecoveryRequired
    from .db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
    from .local_forks import (
        ForkAssessment,
        ForkResolution,
        LocalForkEntry,
        LocalForkError,
        TOMBSTONE_HASH,
        assess_entry,
        assessment_digest,
        convergence_entries,
        hash_path,
    )
else:
    from checkpoint import CheckpointRecord, CheckpointRuntime
    from commit_coordinator import CommitCoordinator, CommitRequest, RecoveryRequired
    from db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
    from local_forks import (
        ForkAssessment,
        ForkResolution,
        LocalForkEntry,
        LocalForkError,
        TOMBSTONE_HASH,
        assess_entry,
        assessment_digest,
        convergence_entries,
        hash_path,
    )


class UpdateTransactionError(RuntimeError):
    pass


class UpdateConflict(UpdateTransactionError):
    pass


class UpdateBlocked(UpdateTransactionError):
    pass


class UpdateRecoveryRequired(UpdateTransactionError):
    pass


TERMINAL_STATES = frozenset({"converged", "blocked", "recovery-required", "rolled-back"})
STATE_ORDER = (
    "discovered", "checkpointed", "materialized", "classified", "resolving",
    "validated", "committing", "committed", "converged",
)


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def canonical_digest(value: Any) -> str:
    """Public canonical digest shared by update and lifecycle adapters."""
    return _digest(value)


def sidecar_inventory(root: Path | str) -> dict[str, dict[str, str]]:
    """Return canonical evidence for protected .new/.backup-* sidecars."""
    base = Path(root).resolve()
    inventory: dict[str, dict[str, str]] = {}
    stack = [base]
    while stack:
        directory = stack.pop()
        try:
            children = list(os.scandir(directory))
        except FileNotFoundError:
            # Stale worktree junctions can disappear between enumeration and
            # descent; they are not sidecar evidence themselves.
            continue
        except OSError as exc:
            raise UpdateRecoveryRequired(f"cannot inventory sidecar directory: {directory}") from exc
        for child in children:
            path = Path(child.path)
            try:
                relative = path.relative_to(base).as_posix()
            except ValueError:
                continue
            if relative == ".git" or relative.startswith(".git/"):
                continue
            try:
                is_link = child.is_symlink()
                is_dir = child.is_dir(follow_symlinks=False)
                is_file = child.is_file(follow_symlinks=False)
            except OSError as exc:
                raise UpdateRecoveryRequired(f"cannot classify sidecar path: {relative}") from exc
            if is_dir:
                stack.append(path)
            if not (path.name.endswith(".new") or ".backup-" in path.name):
                continue
            if is_link:
                kind = "symlink"
                digest = hashlib.sha256(os.readlink(path).encode("utf-8", "surrogateescape")).hexdigest()
            elif is_file:
                kind, digest = "file", hashlib.sha256(path.read_bytes()).hexdigest()
            elif is_dir:
                rows = []
                for child_root, dirnames, names in os.walk(path, followlinks=False):
                    child_base = Path(child_root)
                    link_dirs = [name for name in dirnames if (child_base / name).is_symlink()]
                    for name in [*names, *link_dirs]:
                        nested = child_base / name
                        if not (nested.is_file() or nested.is_symlink()):
                            continue
                        rel = nested.relative_to(path).as_posix()
                        data = (os.readlink(nested).encode("utf-8", "surrogateescape")
                                if nested.is_symlink() else nested.read_bytes())
                        rows.append((rel, hashlib.sha256(data).hexdigest()))
                rows.sort()
                kind, digest = "directory", _digest(rows)
            else:
                continue
            inventory[relative] = {"kind": kind, "digest": digest}
    return inventory


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class UpdateRequest:
    update_id: str
    task_id: str
    parent_task_id: str
    session_id: str
    fencing_epoch: int
    trellis_version: str
    branch_ref: str
    entries: tuple[LocalForkEntry, ...]
    message: str

    def __post_init__(self) -> None:
        if not all((self.update_id, self.task_id, self.parent_task_id, self.session_id,
                    self.trellis_version, self.branch_ref, self.message)):
            raise ValueError("update request identity fields are required")
        if self.fencing_epoch < 1 or not self.entries:
            raise ValueError("positive epoch and local-fork entries are required")
        if any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_." for char in self.update_id):
            raise ValueError("unsafe update id")
        paths = tuple(item.path for item in self.entries)
        if paths != tuple(sorted(set(paths))):
            raise ValueError("local-fork entries must use sorted unique paths")

    def as_mapping(self) -> dict[str, Any]:
        value = dict(self.__dict__)
        value["entries"] = [item.as_mapping() for item in self.entries]
        return value

    @property
    def request_hash(self) -> str:
        return _digest(self.as_mapping())


@dataclass(frozen=True)
class MaterializationResult:
    upstream_hashes: dict[str, str]
    sidecars_before: tuple[str, ...]
    sidecars_after: tuple[str, ...]
    command: tuple[str, ...] = ("trellis", "update", "--create-new")
    exit_code: int = 0
    output_digest: str = ""

    def __post_init__(self) -> None:
        before, after = tuple(sorted(set(self.sidecars_before))), tuple(sorted(set(self.sidecars_after)))
        object.__setattr__(self, "sidecars_before", before)
        object.__setattr__(self, "sidecars_after", after)
        if not set(before).issubset(after):
            raise UpdateBlocked("materializer deleted a protected sidecar")
        if self.exit_code != 0:
            raise UpdateBlocked(f"trellis materialization failed with exit code {self.exit_code}")

    def as_mapping(self) -> dict[str, Any]:
        value = dict(self.__dict__)
        value["command"] = list(self.command)
        value["sidecars_before"], value["sidecars_after"] = list(self.sidecars_before), list(self.sidecars_after)
        return value


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    commands: tuple[dict[str, Any], ...]
    result_hashes: dict[str, str]

    @property
    def digest(self) -> str:
        return _digest({"valid": self.valid, "commands": self.commands, "result_hashes": self.result_hashes})

    def as_mapping(self) -> dict[str, Any]:
        return {"valid": self.valid, "commands": list(self.commands),
                "result_hashes": self.result_hashes, "digest": self.digest}


class Materializer(Protocol):
    def __call__(self, request: UpdateRequest, local_hashes: Mapping[str, str]) -> MaterializationResult: ...


class Validator(Protocol):
    def __call__(self, request: UpdateRequest, assessments: tuple[ForkAssessment, ...]) -> ValidationResult: ...


@dataclass(frozen=True)
class UpdateState:
    request: dict[str, Any]
    request_hash: str
    status: str
    checkpoint: dict[str, Any] | None = None
    local_hashes: dict[str, str] = field(default_factory=dict)
    materialization: dict[str, Any] | None = None
    resolutions: dict[str, dict[str, Any]] = field(default_factory=dict)
    assessments: tuple[dict[str, Any], ...] = ()
    assessment_digest: str | None = None
    validation: dict[str, Any] | None = None
    receipt: dict[str, Any] | None = None
    convergence: tuple[dict[str, Any], ...] = ()
    rollback: dict[str, Any] | None = None
    error: str | None = None
    revision: int = 0

    def as_mapping(self) -> dict[str, Any]:
        value = dict(self.__dict__)
        value["assessments"], value["convergence"] = list(self.assessments), list(self.convergence)
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "UpdateState":
        data = dict(value)
        data["assessments"] = tuple(data.get("assessments", ()))
        data["convergence"] = tuple(data.get("convergence", ()))
        return cls(**data)


_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _repo_lock(root: Path) -> threading.RLock:
    key = str(root.resolve()).casefold()
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


class UpdateTransaction:
    def __init__(
        self,
        db: RuntimeDatabase,
        repo_root: Path | str,
        checkpoints: CheckpointRuntime,
        coordinator: CommitCoordinator,
        materializer: Materializer,
        validator: Validator,
        commit_request_factory: Callable[[UpdateRequest, UpdateState, ValidationResult], CommitRequest],
        *,
        materialization_reconciler: Callable[[UpdateRequest, Mapping[str, Any]], MaterializationResult] | None = None,
        clock: Callable[[], str] | None = None,
    ) -> None:
        self.db, self.root, self.checkpoints = db, Path(repo_root).resolve(), checkpoints
        self.coordinator, self.materializer, self.validator = coordinator, materializer, validator
        self.commit_request_factory, self.materialization_reconciler = commit_request_factory, materialization_reconciler
        self.clock = clock
        self.lock = _repo_lock(self.root)

    def _now(self) -> str:
        return self.clock() if self.clock else _now()

    def _load(self, update_id: str) -> UpdateState | None:
        row = self.db.conn.execute(
            "SELECT state_json FROM runtime_entities WHERE entity_type='update_transaction' AND entity_id=?",
            (update_id,),
        ).fetchone()
        return None if row is None else UpdateState.from_mapping(json.loads(row["state_json"]))

    def _save(self, state: UpdateState, event: str, *, expected_revision: int | None = None) -> UpdateState:
        expected = state.revision if expected_revision is None else expected_revision
        state = replace(state, revision=expected + 1)
        payload = canonical_json(state.as_mapping())
        update_id = state.request["update_id"]
        conn = self.db.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT state_json FROM runtime_entities WHERE entity_type='update_transaction' AND entity_id=?",
                (update_id,),
            ).fetchone()
            if row is None:
                if expected != 0:
                    raise UpdateConflict("update state disappeared during compare-and-swap")
                conn.execute(
                    "INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at) VALUES ('update_transaction',?,?,?,?)",
                    (update_id, SCHEMA_VERSION, payload, self._now()),
                )
            else:
                current = UpdateState.from_mapping(json.loads(row["state_json"]))
                if current.revision != expected or current.request_hash != state.request_hash:
                    raise UpdateConflict("stale update state revision")
                conn.execute(
                    "UPDATE runtime_entities SET schema_version=?,state_json=?,updated_at=? WHERE entity_type='update_transaction' AND entity_id=?",
                    (SCHEMA_VERSION, payload, self._now(), update_id),
                )
            conn.execute(
                "INSERT INTO events(event_id,request_id,event_type,schema_version,payload_json,created_at) VALUES (?,?,?,?,?,?)",
                (uuid4().hex, None, event, SCHEMA_VERSION, payload, self._now()),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return state

    @staticmethod
    def _sidecar_name(path: Path) -> bool:
        return path.name.endswith(".new") or ".backup-" in path.name

    def _sidecar_inventory(self) -> dict[str, dict[str, str]]:
        return sidecar_inventory(self.root)

    def _workspace_identity(self, managed_paths: tuple[str, ...]) -> dict[str, str | None]:
        excluded = set(managed_paths)
        digest = hashlib.sha256()
        for path in sorted(self.root.rglob("*"), key=lambda item: item.as_posix()):
            relative = path.relative_to(self.root).as_posix()
            if (relative == ".git" or relative.startswith(".git/") or relative in excluded
                    or self._sidecar_name(path) or path.is_dir()):
                continue
            digest.update(relative.encode("utf-8", "surrogateescape") + b"\0")
            data = os.readlink(path).encode("utf-8", "surrogateescape") if path.is_symlink() else path.read_bytes()
            digest.update(hashlib.sha256(data).digest())
        git = self.coordinator.git
        return {"default_index_hash": git.default_index_hash(), "head_ref": git.text("symbolic-ref", "-q", "HEAD") or None,
                "head_oid": git.ref("HEAD"), "stash_oid": git.ref("refs/stash"),
                "non_target_hash": digest.hexdigest()}

    @staticmethod
    def _assert_preserved(before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
        changed = [path for path, evidence in before.items() if after.get(path) != evidence]
        if changed:
            raise UpdateRecoveryRequired(f"protected sidecars changed or disappeared: {', '.join(changed)}")

    def _active_other(self, update_id: str) -> str | None:
        rows = self.db.conn.execute(
            "SELECT entity_id,state_json FROM runtime_entities WHERE entity_type='update_transaction' AND entity_id<>?",
            (update_id,),
        ).fetchall()
        for row in rows:
            status = json.loads(row["state_json"]).get("status")
            if status not in TERMINAL_STATES:
                return str(row["entity_id"])
        return None

    @staticmethod
    def _request(state: UpdateState) -> UpdateRequest:
        data = dict(state.request)
        data["entries"] = tuple(LocalForkEntry.from_mapping(item) for item in data["entries"])
        return UpdateRequest(**data)

    def discover(self, request: UpdateRequest) -> UpdateState:
        with self.lock:
            conn = self.db.conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing_row = conn.execute(
                    "SELECT state_json FROM runtime_entities WHERE entity_type='update_transaction' AND entity_id=?",
                    (request.update_id,),
                ).fetchone()
                if existing_row:
                    existing = UpdateState.from_mapping(json.loads(existing_row["state_json"]))
                    if existing.request_hash != request.request_hash:
                        raise UpdateConflict("update_id reused with different payload")
                    conn.commit()
                    return existing
                rows = conn.execute(
                    "SELECT entity_id,state_json FROM runtime_entities WHERE entity_type='update_transaction'",
                ).fetchall()
                for row in rows:
                    if json.loads(row["state_json"]).get("status") not in TERMINAL_STATES:
                        raise UpdateConflict(f"another update transaction is active: {row['entity_id']}")
                local = {entry.path: hash_path(self.root, entry.path) for entry in request.entries}
                state = UpdateState(request.as_mapping(), request.request_hash, "discovered",
                                    local_hashes=local, revision=1)
                payload = canonical_json(state.as_mapping())
                conn.execute(
                    "INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at) VALUES ('update_transaction',?,?,?,?)",
                    (request.update_id, SCHEMA_VERSION, payload, self._now()),
                )
                conn.execute(
                    "INSERT INTO events(event_id,request_id,event_type,schema_version,payload_json,created_at) VALUES (?,?,?,?,?,?)",
                    (uuid4().hex, None, "update.discovered", SCHEMA_VERSION, payload, self._now()),
                )
                conn.commit()
                return state
            except Exception:
                conn.rollback()
                raise

    def _checkpoint(self, request: UpdateRequest, state: UpdateState) -> UpdateState:
        if state.checkpoint is not None:
            report = self.checkpoints.verify(state.checkpoint["checkpoint_id"])
            persisted_record = {key: value for key, value in state.checkpoint.items() if key != "managed_paths"}
            if (not report.valid or report.record.as_mapping() != persisted_record
                    or tuple(state.checkpoint.get("managed_paths", ())) != tuple(entry.path for entry in request.entries)):
                raise UpdateRecoveryRequired("persisted update checkpoint no longer verifies")
            return replace(state, status="checkpointed")
        checkpoint = self.checkpoints.create(
            task_id=request.task_id, session_id=request.session_id, fencing_epoch=request.fencing_epoch,
            reason="update", protection=True, manual_only=True,
            checkpoint_id=f"update-{request.update_id}", paths=tuple(entry.path for entry in request.entries),
        )
        report = self.checkpoints.verify(checkpoint)
        manifest = getattr(report, "manifest", None) or self.checkpoints.manifest(report.record)
        expected_paths = {entry.path for entry in request.entries}
        manifest_paths = {item["path"] for item in manifest.get("files", ())}
        record = report.record
        if (not report.valid or record.task_id != request.task_id or record.session_id != request.session_id
                or record.fencing_epoch != request.fencing_epoch or record.reason != "update"
                or record.protection is not True or record.manual_only is not True
                or not expected_paths.issubset(manifest_paths)):
            raise UpdateBlocked("update checkpoint failed verification")
        checkpoint_evidence = report.record.as_mapping()
        checkpoint_evidence["managed_paths"] = [entry.path for entry in request.entries]
        return self._save(replace(state, status="checkpointed", checkpoint=checkpoint_evidence),
                          "update.checkpointed")

    def _materialize(self, request: UpdateRequest, state: UpdateState) -> UpdateState:
        if state.materialization is not None:
            current = self._sidecar_inventory()
            before = state.materialization.get("inventory_before", {})
            after = state.materialization.get("inventory_after", {})
            self._assert_preserved(before, current)
            if current != after:
                raise UpdateRecoveryRequired("materialized sidecar inventory changed after persistence")
            return replace(state, status="materialized")
        inventory_before = self._sidecar_inventory()
        managed_paths = tuple(entry.path for entry in request.entries)
        identity_before = self._workspace_identity(managed_paths)
        state = self._save(replace(state, status="materializing",
                                   materialization={"operation_id": f"materialize-{request.update_id}",
                                                    "inventory_before": inventory_before,
                                                    "identity_before": identity_before}),
                           "update.materializing")
        result = self.materializer(request, state.local_hashes)
        if {entry.path: hash_path(self.root, entry.path) for entry in request.entries} != state.local_hashes:
            raise UpdateRecoveryRequired("materializer changed managed files during non-destructive materialization")
        inventory_after = self._sidecar_inventory()
        self._assert_preserved(inventory_before, inventory_after)
        if self._workspace_identity(managed_paths) != identity_before:
            raise UpdateRecoveryRequired("materializer changed Git identity or non-target files")
        expected = {entry.path for entry in request.entries}
        if set(result.upstream_hashes) != expected:
            raise UpdateBlocked("materializer did not produce exactly one upstream hash per managed path")
        evidence = result.as_mapping()
        evidence["operation_id"] = f"materialize-{request.update_id}"
        evidence["inventory_before"], evidence["inventory_after"] = inventory_before, inventory_after
        evidence["inventory_digest"] = _digest(inventory_after)
        if set(result.sidecars_before) != set(inventory_before) or set(result.sidecars_after) != set(inventory_after):
            raise UpdateRecoveryRequired("materializer sidecar report disagrees with runtime inventory")
        return self._save(replace(state, status="materialized", materialization=evidence),
                          "update.materialized")

    def _recover_materialization(self, request: UpdateRequest, state: UpdateState) -> UpdateState:
        if state.materialization is None:
            raise UpdateRecoveryRequired("materializing state lacks pre-inventory evidence")
        before = state.materialization.get("inventory_before", {})
        after = self._sidecar_inventory()
        self._assert_preserved(before, after)
        managed_paths = tuple(entry.path for entry in request.entries)
        if self._workspace_identity(managed_paths) != state.materialization.get("identity_before"):
            raise UpdateRecoveryRequired("interrupted materializer changed Git identity or non-target files")
        if {entry.path: hash_path(self.root, entry.path) for entry in request.entries} != state.local_hashes:
            raise UpdateRecoveryRequired("interrupted materializer changed managed files")
        if self.materialization_reconciler is not None:
            result = self.materialization_reconciler(request, state.materialization)
            if set(result.upstream_hashes) != {entry.path for entry in request.entries}:
                raise UpdateRecoveryRequired("materialization reconciler returned incomplete candidates")
            evidence = result.as_mapping()
            evidence.update(dict(state.materialization))
            evidence.update({"inventory_after": after, "inventory_digest": _digest(after), "recovered": True})
            return self._save(replace(state, status="materialized", materialization=evidence),
                              "update.materialization-recovered")
        upstream: dict[str, str] = {}
        for entry in request.entries:
            candidate = self.root / f"{entry.path}.new"
            if not candidate.is_file():
                raise UpdateRecoveryRequired(
                    f"cannot reconcile interrupted materialization without candidate: {entry.path}.new"
                )
            upstream[entry.path] = hashlib.sha256(candidate.read_bytes()).hexdigest()
        evidence = dict(state.materialization)
        evidence.update({"upstream_hashes": upstream, "sidecars_before": sorted(before),
                         "sidecars_after": sorted(after), "inventory_after": after,
                         "inventory_digest": _digest(after), "recovered": True})
        return self._save(replace(state, status="materialized", materialization=evidence),
                          "update.materialization-recovered")

    def _assess(self, request: UpdateRequest, state: UpdateState) -> tuple[ForkAssessment, ...]:
        if state.materialization is None:
            raise UpdateRecoveryRequired("classification lacks materialization evidence")
        upstream = state.materialization["upstream_hashes"]
        resolutions = {path: ForkResolution.from_mapping(value) for path, value in state.resolutions.items()}
        return tuple(assess_entry(entry, local_hash=state.local_hashes[entry.path],
                                  upstream_hash=upstream[entry.path], resolution=resolutions.get(entry.path))
                     for entry in request.entries)

    def _verify_live_evidence(self, assessments: tuple[ForkAssessment, ...], state: UpdateState) -> dict[str, str]:
        if state.materialization is None:
            raise UpdateRecoveryRequired("live verification lacks materialization evidence")
        current_inventory = self._sidecar_inventory()
        self._assert_preserved(state.materialization.get("inventory_before", {}), current_inventory)
        if _digest(current_inventory) != state.materialization.get("inventory_digest"):
            raise UpdateRecoveryRequired("protected sidecar content changed after classification")
        for item in assessments:
            candidate = self.root / f"{item.entry.path}.new"
            if candidate.is_file() and hashlib.sha256(candidate.read_bytes()).hexdigest() != item.upstream_hash:
                raise UpdateRecoveryRequired(f"upstream candidate hash changed: {item.entry.path}.new")
        current = {item.entry.path: hash_path(self.root, item.entry.path) for item in assessments}
        stale = [item.entry.path for item in assessments
                 if item.result_hash is not None and current[item.entry.path] != item.result_hash]
        if stale:
            raise UpdateConflict(f"resolved worktree hashes are stale: {', '.join(stale)}")
        return current

    def _classify(self, request: UpdateRequest, state: UpdateState) -> UpdateState:
        assessments = list(self._assess(request, state))
        for index, item in enumerate(tuple(assessments)):
            if item.classification != "upstream-changed" or item.resolution is not None:
                continue
            candidate = self.root / f"{item.entry.path}.new"
            if item.upstream_hash == TOMBSTONE_HASH:
                assessments[index] = replace(item, result_hash=None,
                                             blockers=("upstream deletion requires explicit manual resolution",))
                continue
            if not candidate.is_file() or hashlib.sha256(candidate.read_bytes()).hexdigest() != item.upstream_hash:
                assessments[index] = replace(item, result_hash=None,
                                             blockers=("upstream candidate file is missing or changed",))
                continue
            current_hash = hash_path(self.root, item.entry.path)
            if current_hash == item.upstream_hash:
                continue
            if current_hash != item.baseline_hash:
                assessments[index] = replace(item, result_hash=None,
                                             blockers=("local file changed before safe upstream apply",))
                continue
            target = self.root / item.entry.path
            target.parent.mkdir(parents=True, exist_ok=True)
            handle, name = tempfile.mkstemp(prefix=f".{target.name}.trellis-update-", dir=target.parent)
            try:
                with os.fdopen(handle, "wb") as stream:
                    stream.write(candidate.read_bytes())
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(name, target)
            finally:
                Path(name).unlink(missing_ok=True)
        assessments = tuple(assessments)
        mapped = tuple(item.as_mapping() for item in assessments)
        status = "resolving" if any(item.blockers for item in assessments) else "classified"
        return self._save(replace(state, status=status, assessments=mapped,
                                  assessment_digest=assessment_digest(assessments)), "update.classified")

    def resolve(self, update_id: str, resolution: ForkResolution) -> UpdateState:
        with self.lock:
            state = self._load(update_id)
            if state is None or state.status not in {"classified", "resolving"}:
                raise UpdateConflict("update is not accepting resolutions")
            request = self._request(state)
            if resolution.path not in {item.path for item in request.entries}:
                raise UpdateConflict("resolution path is outside the update manifest")
            updated = dict(state.resolutions)
            updated[resolution.path] = resolution.as_mapping()
            state = replace(state, resolutions=updated)
            assessments = self._assess(request, state)
            if any("stale" in blocker for item in assessments for blocker in item.blockers):
                raise UpdateConflict("manual resolution is stale")
            self._verify_live_evidence(assessments, state)
            status = "classified" if not any(item.blockers for item in assessments) else "resolving"
            return self._save(replace(state, status=status,
                                      assessments=tuple(item.as_mapping() for item in assessments),
                                      assessment_digest=assessment_digest(assessments)), "update.resolved")

    def _validate(self, request: UpdateRequest, state: UpdateState) -> UpdateState:
        assessments = self._assess(request, state)
        if any(item.blockers for item in assessments):
            raise UpdateBlocked("unresolved local forks block validation")
        live_hashes = self._verify_live_evidence(assessments, state)
        result = self.validator(request, assessments)
        expected = {item.entry.path: item.result_hash for item in assessments}
        if not result.valid or result.result_hashes != expected or result.result_hashes != live_hashes:
            raise UpdateBlocked("validation failed or result hashes changed")
        return self._save(replace(state, status="validated", validation=result.as_mapping()), "update.validated")

    def _commit(self, request: UpdateRequest, state: UpdateState) -> UpdateState:
        if state.validation is None:
            raise UpdateRecoveryRequired("commit lacks validation evidence")
        validation = ValidationResult(bool(state.validation["valid"]), tuple(state.validation["commands"]),
                                      dict(state.validation["result_hashes"]))
        assessments = self._assess(request, state)
        self._verify_live_evidence(assessments, state)
        commit_request = self.commit_request_factory(request, state, validation)
        expected_paths = tuple(item.path for item in request.entries)
        expected_inputs = {path: self.coordinator.git.blob_hash(path) for path in expected_paths}
        checkpoint = state.checkpoint or {}
        expected = {
            "task_id": request.task_id, "session_id": request.session_id,
            "fencing_epoch": request.fencing_epoch, "parent_task_id": request.parent_task_id,
            "paths": expected_paths, "input_hashes": expected_inputs,
            "checkpoint_ref": checkpoint.get("ref"), "checkpoint_object": checkpoint.get("object_id"),
            "branch_ref": request.branch_ref, "validation_digest": validation.digest,
        }
        if any(getattr(commit_request, key) != value for key, value in expected.items()):
            raise UpdateBlocked("commit request does not exactly bind update evidence")
        state = self._save(replace(state, status="committing"), "update.committing")
        try:
            receipt = self.coordinator.submit(commit_request)
            verified = self.coordinator.receipts.verify(receipt)
        except RecoveryRequired as exc:
            self._save(replace(state, status="recovery-required", error=str(exc)), "update.recovery-required")
            raise UpdateRecoveryRequired(str(exc)) from exc
        receipt_expected = {
            "request_id": commit_request.request_id, "request_hash": commit_request.request_hash,
            "task_id": request.task_id, "session_id": request.session_id,
            "fencing_epoch": request.fencing_epoch, "parent_task_id": request.parent_task_id,
            "paths": expected_paths, "input_hashes": expected_inputs,
            "checkpoint_ref": checkpoint.get("ref"), "checkpoint_object": checkpoint.get("object_id"),
            "validation_digest": validation.digest, "branch_ref": request.branch_ref,
        }
        if (any(getattr(verified, key) != value for key, value in receipt_expected.items())
                or verified.commit != verified.new_head):
            self._save(replace(state, status="recovery-required", error="receipt evidence mismatch"),
                       "update.recovery-required")
            raise UpdateRecoveryRequired("commit receipt does not bind update evidence")
        receipt_mapping = verified.as_mapping()
        receipt_mapping["receipt_hash"] = self.coordinator.receipts.digest(verified)
        return self._save(replace(state, status="committed", receipt=receipt_mapping), "update.committed")

    def _converge(self, request: UpdateRequest, state: UpdateState) -> UpdateState:
        if state.receipt is None or state.validation is None:
            raise UpdateRecoveryRequired("convergence requires verified receipt and validation")
        verified = self.coordinator.receipts.verify(state.receipt["request_id"])
        if (self.coordinator.receipts.digest(verified) != state.receipt.get("receipt_hash")
                or verified.commit != state.receipt.get("commit")
                or self.coordinator.git.ref(request.branch_ref) != verified.new_head):
            raise UpdateRecoveryRequired("canonical receipt/ref changed before convergence")
        assessments = self._assess(request, state)
        self._verify_live_evidence(assessments, state)
        entries = convergence_entries(assessments, task_id=request.task_id,
                                      receipt_id=state.receipt["receipt_hash"], trellis_version=request.trellis_version)
        return self._save(replace(state, status="converged",
                                  convergence=tuple(item.as_mapping() for item in entries)), "update.converged")

    def run(self, request: UpdateRequest) -> UpdateState:
        with self.lock:
            state = self.discover(request)
            if state.status in TERMINAL_STATES:
                if state.status == "converged":
                    return state
                raise UpdateRecoveryRequired(f"update is persisted as {state.status}")
            try:
                if state.status == "discovered":
                    state = self._checkpoint(request, state)
                if state.status == "checkpointed":
                    state = self._materialize(request, state)
                if state.status == "materializing":
                    state = self._recover_materialization(request, state)
                if state.status == "materialized":
                    state = self._classify(request, state)
                if state.status == "resolving":
                    return state
                if state.status == "classified":
                    state = self._validate(request, state)
                if state.status in {"validated", "committing"}:
                    state = self._commit(request, state)
                if state.status == "committed":
                    state = self._converge(request, state)
                return state
            except UpdateRecoveryRequired:
                raise
            except Exception as exc:
                current = self._load(request.update_id) or state
                self._save(replace(current, status="blocked", error=str(exc)), "update.blocked")
                raise

    def projection(self, update_id: str) -> dict[str, Any]:
        state = self._load(update_id)
        if state is None:
            raise UpdateTransactionError(f"unknown update: {update_id}")
        return {
            "schema_version": 1,
            "update_id": update_id,
            "task_id": state.request["task_id"],
            "status": state.status,
            "checkpoint": state.checkpoint,
            "paths": list(state.assessments),
            "protected_sidecars": [] if state.materialization is None else sorted(
                state.materialization.get("inventory_after", {})
            ),
            "validation": state.validation,
            "receipt": state.receipt,
            "convergence": list(state.convergence),
            "unresolved": [item["entry"]["path"] for item in state.assessments if item["blockers"]],
            "error": state.error,
        }

    def rollback(self, update_id: str, rescue: Any, *, confirmed: bool = False,
                 failure_injector: Callable[[int, str], None] | None = None) -> Any:
        with self.lock:
            state = self._load(update_id)
            if state is None or state.checkpoint is None:
                raise UpdateTransactionError("rollback requires a persisted update checkpoint")
            if state.status in {"committing", "committed", "converged"}:
                raise UpdateBlocked("published updates must roll back as a new coordinated transaction")
            paths = {item["path"] for item in state.request["entries"]}
            persisted = state.rollback or {}
            journal_id = persisted.get("journal_id") or persisted.get("plan_id")
            if journal_id:
                try:
                    rescue.get_journal(journal_id)
                except Exception:
                    pass
                else:
                    journal = rescue.resume(journal_id, failure_injector=failure_injector)
                    status = "rolled-back" if journal.state == "applied" else "recovery-required"
                    self._save(replace(state, status=status, rollback={"state": journal.state,
                                                                       "journal_id": journal.journal_id,
                                                                       "rescue_checkpoint_id": journal.rescue_checkpoint_id}),
                               f"update.{status}")
                    return journal
            fresh = rescue.preview(state.checkpoint["checkpoint_id"], allowed_paths=paths)
            if persisted.get("plan"):
                expected_plan = dict(persisted["plan"])
                comparable = fresh.as_mapping()
                for key in ("plan_id", "created_at"):
                    expected_plan.pop(key, None)
                    comparable.pop(key, None)
                if comparable != expected_plan:
                    raise UpdateBlocked("rollback preview is stale")
                plan = replace(fresh, plan_id=persisted["plan_id"])
            else:
                plan = fresh
                state = self._save(replace(state, rollback={"state": "rollback-previewed",
                                                            "plan_id": plan.plan_id,
                                                            "checkpoint_id": plan.checkpoint_id,
                                                            "plan": plan.as_mapping()}),
                                   "update.rollback-previewed")
            if not confirmed:
                raise UpdateBlocked("rollback requires explicit confirmation")
            state = self._save(replace(state, rollback={**dict(state.rollback or {}),
                                                        "state": "rollback-confirmed"}),
                               "update.rollback-confirmed")
            state = self._save(replace(state, rollback={**dict(state.rollback or {}),
                                                        "state": "rollback-applying",
                                                        "journal_id": plan.plan_id}),
                               "update.rollback-applying")
            journal = rescue.execute(plan, task_id=state.request["task_id"],
                                     session_id=state.request["session_id"],
                                     fencing_epoch=state.request["fencing_epoch"], confirmed=True,
                                     failure_injector=failure_injector)
            status = "rolled-back" if journal.state == "applied" else "recovery-required"
            self._save(replace(state, status=status, rollback={"state": journal.state,
                                                               "journal_id": journal.journal_id,
                                                               "rescue_checkpoint_id": journal.rescue_checkpoint_id}),
                       f"update.{status}")
            return journal
