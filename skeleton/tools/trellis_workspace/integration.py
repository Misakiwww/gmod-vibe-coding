from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping, Sequence
from uuid import uuid4

from .checkpoint import CheckpointRuntime
from .daemon import WorkspaceDaemon, project_id_for, resolve_common_dir
from .db import canonical_json
from .harness_safety import (
    EvidenceAdapters,
    PromotionDecision,
    SafetyReport,
    SafetySample,
    WorkspaceSafetyPolicy,
    build_report,
    evaluate_promotion,
)
from .ipc import IPCRequest
from .lease import LeaseRuntime
from .local_forks import LocalForkEntry
from .task_runtime import SessionTaskRuntime
from .workspace_enter import LaunchContext, WorkspaceLauncher, platform_capability_projection


class IntegrationError(RuntimeError):
    pass


def _sha(value: Mapping[str, Any], hash_key: str) -> str:
    body = {key: item for key, item in value.items() if key != hash_key}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def _load_exact(path: Path | str, fields: set[str], hash_key: str) -> dict[str, Any]:
    source = Path(path)
    try:
        value = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IntegrationError(f"invalid canonical JSON {source}: {exc}") from exc
    if not isinstance(value, dict) or set(value) != fields:
        raise IntegrationError(f"canonical JSON fields do not match schema: {source}")
    if value.get("schema_version") != 1 or not value.get("source_commit"):
        raise IntegrationError(f"unsupported schema or missing source commit: {source}")
    if value.get(hash_key) != _sha(value, hash_key):
        raise IntegrationError(f"canonical JSON hash mismatch: {source}")
    return value


@dataclass(frozen=True)
class WorkspacePolicy:
    schema_version: int
    source_commit: str
    default_mode: str
    allowed_modes: tuple[str, ...]
    daemon_required: bool
    launcher_required: bool
    direct_launch_mode: str
    degraded_mode: str
    policy_sha256: str


def load_workspace_policy(path: Path | str) -> WorkspacePolicy:
    fields = {
        "schema_version", "source_commit", "default_mode", "allowed_modes",
        "daemon_required", "launcher_required", "direct_launch_mode", "degraded_mode",
        "policy_sha256",
    }
    value = _load_exact(path, fields, "policy_sha256")
    if value["default_mode"] != "observe" or value["direct_launch_mode"] != "observe-only" \
            or value["degraded_mode"] != "observe-only":
        raise IntegrationError("workspace policy must default and degrade to observe")
    value["allowed_modes"] = tuple(value["allowed_modes"])
    return WorkspacePolicy(**value)


@dataclass(frozen=True)
class UpdateContract:
    schema_version: int
    source_commit: str
    owner: str
    managed_roots: tuple[str, ...]
    preserved_legacy_roots: tuple[str, ...]
    preserve_patterns: tuple[str, ...]
    checkpoint_required: bool
    receipt_required: bool
    convergence_required: bool
    contract_sha256: str


def load_update_contract(path: Path | str) -> UpdateContract:
    fields = {
        "schema_version", "source_commit", "owner", "managed_roots", "preserved_legacy_roots",
        "preserve_patterns",
        "checkpoint_required", "receipt_required", "convergence_required", "contract_sha256",
    }
    value = _load_exact(path, fields, "contract_sha256")
    gate_keys = ("checkpoint_required", "receipt_required", "convergence_required")
    if value["owner"] != "trellis-update-transaction" or not all(
        value[key] is True for key in gate_keys
    ):
        raise IntegrationError("update contract must retain transactional ownership and gates")
    if not isinstance(value["managed_roots"], list) or not isinstance(value["preserved_legacy_roots"], list) \
            or not isinstance(value["preserve_patterns"], list):
        raise IntegrationError("update contract roots and preserve patterns must be arrays")
    patterns = tuple(value["preserve_patterns"])
    if not all(isinstance(item, str) and item for item in patterns):
        raise IntegrationError("update preserve patterns must be non-empty strings")
    if not any(".new" in item for item in patterns) or not any(".backup" in item for item in patterns):
        raise IntegrationError("update contract must preserve .new and .backup-* sidecars")
    managed = tuple(value["managed_roots"])
    legacy = tuple(value["preserved_legacy_roots"])
    if not managed or not all(isinstance(item, str) and item for item in managed) \
            or len(set(managed)) != len(managed):
        raise IntegrationError("managed roots must be unique non-empty strings")
    if not legacy or not all(isinstance(item, str) and item for item in legacy) \
            or len(set(legacy)) != len(legacy) or not set(legacy).issubset(set(managed)):
        raise IntegrationError("preserved legacy roots must be a non-empty managed-roots subset")
    value["managed_roots"] = managed
    value["preserved_legacy_roots"] = legacy
    value["preserve_patterns"] = patterns
    return UpdateContract(**value)


PLATFORM_STATES = frozenset({"primary", "fallback", "compatibility", "retired"})
PLATFORM_NAMES = frozenset({"claude", "codex", "zcode"})


@dataclass(frozen=True)
class PlatformLifecycleEntry:
    state: str
    sync: bool
    health_required: bool
    launch_allowed: bool


@dataclass(frozen=True)
class PlatformLifecycle:
    schema_version: int
    source_commit: str
    primary: str
    fallbacks: tuple[str, ...]
    platforms: Mapping[str, PlatformLifecycleEntry]
    policy_sha256: str

    def sync_platforms(self) -> tuple[str, ...]:
        return tuple(sorted(name for name, entry in self.platforms.items() if entry.sync))

    def health_platforms(self) -> tuple[str, ...]:
        return tuple(sorted(name for name, entry in self.platforms.items() if entry.health_required))


def load_platform_lifecycle(path: Path | str) -> PlatformLifecycle:
    value = _load_exact(
        path,
        {"schema_version", "source_commit", "primary", "fallbacks", "platforms", "policy_sha256"},
        "policy_sha256",
    )
    primary = value["primary"]
    raw_fallbacks = value["fallbacks"]
    raw_platforms = value["platforms"]
    if not isinstance(primary, str) or primary not in PLATFORM_NAMES:
        raise IntegrationError("platform lifecycle primary must be a known platform")
    if not isinstance(raw_fallbacks, list) or not all(
        isinstance(name, str) and name in PLATFORM_NAMES for name in raw_fallbacks
    ):
        raise IntegrationError("platform lifecycle fallbacks must be an array of known platforms")
    if not isinstance(raw_platforms, dict) or set(raw_platforms) != PLATFORM_NAMES:
        raise IntegrationError("platform lifecycle requires exact claude/codex/zcode entries")
    entries: dict[str, PlatformLifecycleEntry] = {}
    fields = {"state", "sync", "health_required", "launch_allowed"}
    for name, raw in raw_platforms.items():
        if not isinstance(raw, dict) or set(raw) != fields:
            raise IntegrationError(f"platform lifecycle fields do not match schema: {name}")
        if not isinstance(raw["state"], str) or raw["state"] not in PLATFORM_STATES or not all(
            isinstance(raw[key], bool) for key in ("sync", "health_required", "launch_allowed")
        ):
            raise IntegrationError(f"invalid platform lifecycle entry: {name}")
        entries[name] = PlatformLifecycleEntry(**raw)

    fallbacks = tuple(raw_fallbacks)
    state_primary = tuple(sorted(name for name, entry in entries.items() if entry.state == "primary"))
    state_fallbacks = tuple(sorted(name for name, entry in entries.items() if entry.state == "fallback"))
    if state_primary != (primary,) or tuple(sorted(fallbacks)) != state_fallbacks:
        raise IntegrationError("primary/fallback lifecycle fields do not match platform states")
    if len(fallbacks) != len(set(fallbacks)) or any(name not in PLATFORM_NAMES for name in fallbacks):
        raise IntegrationError("fallback lifecycle list must contain unique known platforms")
    primary_entry = entries[primary]
    if not (primary_entry.sync and primary_entry.health_required and primary_entry.launch_allowed):
        raise IntegrationError("primary platform must enable sync, health and launch")
    for name, entry in entries.items():
        if entry.state == "retired" and (entry.sync or entry.health_required or entry.launch_allowed):
            raise IntegrationError(f"retired platform must disable sync, health and launch: {name}")
        if entry.state == "compatibility" and entry.sync:
            raise IntegrationError(f"compatibility platform cannot default to sync: {name}")
    return PlatformLifecycle(
        value["schema_version"], value["source_commit"], primary, fallbacks,
        MappingProxyType(entries), value["policy_sha256"],
    )


@dataclass(frozen=True)
class LocalForkRegistry:
    schema_version: int
    source_commit: str
    update_owner: str
    entries: tuple[LocalForkEntry, ...]
    registry_sha256: str


def load_local_forks(path: Path | str) -> LocalForkRegistry:
    value = _load_exact(
        path,
        {"schema_version", "source_commit", "update_owner", "entries", "registry_sha256"},
        "registry_sha256",
    )
    if value["update_owner"] != "trellis-update-transaction" or not isinstance(value["entries"], list):
        raise IntegrationError("invalid local fork registry owner or entries")
    entry_fields = set(LocalForkEntry.__dataclass_fields__)
    entries: list[LocalForkEntry] = []
    for raw in value["entries"]:
        if not isinstance(raw, dict) or set(raw) != entry_fields:
            raise IntegrationError("local fork entry fields do not match LocalForkEntry")
        normalized = dict(raw)
        normalized["platform_mirrors"] = tuple(normalized["platform_mirrors"])
        normalized["verify_commands"] = tuple(normalized["verify_commands"])
        entries.append(LocalForkEntry(**normalized))
    return LocalForkRegistry(1, value["source_commit"], value["update_owner"], tuple(entries),
                             value["registry_sha256"])


def load_promotion_policy(path: Path | str) -> WorkspaceSafetyPolicy:
    core = set(WorkspaceSafetyPolicy.__dataclass_fields__)
    fields = core | {"source_commit", "manual_approval_required", "policy_sha256"}
    value = _load_exact(path, fields, "policy_sha256")
    if value["manual_approval_required"] is not True:
        raise IntegrationError("promotion policy must require manual approval")
    payload = {key: value[key] for key in core}
    payload["required_e2e"] = tuple(payload["required_e2e"])
    payload["manual_only_checks"] = tuple(payload["manual_only_checks"])
    return WorkspaceSafetyPolicy.from_mapping(payload)


def _decode_response(raw: bytes) -> dict[str, Any]:
    value = json.loads(raw.decode("utf-8"))
    if not value.get("ok"):
        error = value.get("error") or {}
        raise IntegrationError(str(error.get("message", error.get("code", "runtime request failed"))))
    result = value.get("result")
    if not isinstance(result, dict):
        raise IntegrationError("runtime returned a non-object result")
    return result


class RuntimeDaemonAdapter:
    def __init__(self, daemon: WorkspaceDaemon, session_runtime: SessionTaskRuntime) -> None:
        self.daemon = daemon
        self.sessions = session_runtime

    def health(self, evidence: Mapping[str, Any]) -> Mapping[str, Any]:
        health = self.daemon.health()
        expected_common = str(Path(str(evidence.get("common_dir", ""))).resolve())
        if Path(health.common_dir).resolve() != Path(expected_common).resolve() \
                or project_id_for(health.common_dir) != self.daemon.project_id:
            return {**asdict(health), "writable": False, "reason_code": "project-mismatch"}
        return asdict(health)

    def register(self, payload_without_token: Mapping[str, Any]) -> Mapping[str, Any]:
        session_id = uuid4().hex
        register = IPCRequest(
            request_id=uuid4().hex,
            session_id=session_id,
            operation="session.register",
            fencing_epoch=0,
            payload={
                "platform": payload_without_token.get("platform"),
                "process_id": payload_without_token.get("process_id"),
                "user_id": payload_without_token.get("user_id"),
            },
        )
        session = _decode_response(self.sessions.dispatch(register))
        task_id = payload_without_token.get("task_id")
        if task_id:
            bind = IPCRequest(
                request_id=uuid4().hex,
                session_id=session_id,
                operation="task.bind",
                fencing_epoch=int(session["fencing_epoch"]),
                payload={
                    "token": session["token"],
                    "task_id": task_id,
                    "role": payload_without_token.get("task_role"),
                    "parent_task_id": payload_without_token.get("parent_task_id"),
                },
            )
            session = _decode_response(self.sessions.dispatch(bind))
        return session


@dataclass(frozen=True)
class IntegrationProjection:
    schema_version: int
    project_id: str
    repository: str
    mode: str
    degraded: bool
    health: Mapping[str, Any]
    runtime: Mapping[str, Any]
    platforms: Mapping[str, Any]
    warnings: tuple[str, ...] = ()


class IntegrationFacade:
    def __init__(self, repo_root: Path, daemon: WorkspaceDaemon | None,
                 sessions: SessionTaskRuntime | None, launcher: WorkspaceLauncher | None,
                 *, workspace_policy: WorkspacePolicy | None = None,
                 runtime_adapters: Mapping[str, Any] | None = None, error: str | None = None) -> None:
        self.repo_root = repo_root
        self.daemon, self.sessions, self.launcher = daemon, sessions, launcher
        self.runtime_adapters = dict(runtime_adapters or {})
        self.workspace_policy = workspace_policy
        self.error = error

    @classmethod
    def open(cls, repo_root: Path | str, *, daemon_factory: Callable[[Path], WorkspaceDaemon] = WorkspaceDaemon,
             session_runtime_factory: Callable[[Any], SessionTaskRuntime] = SessionTaskRuntime,
             runtime_adapters: Mapping[str, Any] | None = None, clock: Callable[[], datetime] | None = None) -> "IntegrationFacade":
        root = Path(repo_root).resolve()
        try:
            workspace_policy = load_workspace_policy(root / ".harness" / "shared" / "workspace-policy.json")
            daemon = daemon_factory(root)
            health = daemon.start()
            if daemon.db is None or not health.writable:
                return cls(root, daemon, None, None, workspace_policy=workspace_policy,
                           runtime_adapters=runtime_adapters, error=health.detail)
            sessions = session_runtime_factory(daemon.db)
            adapter = RuntimeDaemonAdapter(daemon, sessions)
            launcher = WorkspaceLauncher(
                daemon.db, adapter, guarded_git_dir=root / "tools" / "trellis_workspace" / "guarded_git",
                clock=clock, policy=asdict(workspace_policy),
            )
            return cls(root, daemon, sessions, launcher, workspace_policy=workspace_policy,
                       runtime_adapters=runtime_adapters)
        except Exception as exc:
            return cls(root, None, None, None, runtime_adapters=runtime_adapters, error=str(exc))

    def __enter__(self) -> "IntegrationFacade":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        if self.daemon is not None:
            self.daemon.stop()

    def status(self) -> IntegrationProjection:
        common = resolve_common_dir(self.repo_root)
        health = asdict(self.daemon.health()) if self.daemon is not None else {
            "state": "degraded", "writable": False, "detail": self.error or "runtime unavailable",
        }
        entities: dict[str, int] = {}
        if self.daemon is not None and self.daemon.db is not None:
            rows = self.daemon.db.conn.execute(
                "SELECT entity_type, COUNT(*) AS count FROM runtime_entities GROUP BY entity_type"
            ).fetchall()
            entities = {str(row["entity_type"]): int(row["count"]) for row in rows}
        degraded = health.get("writable") is not True
        return IntegrationProjection(
            1, project_id_for(common), str(self.repo_root), "observe-only" if degraded else "observe",
            degraded, health, {"entities": entities}, platform_capability_projection(),
            () if not degraded else (str(health.get("detail", "runtime degraded")),),
        )

    def prepare_enter(self, platform: str, *, executable: Path | str | None,
                      args: Sequence[str] = (), task_id: str | None = None,
                      task_role: str | None = None, parent_task_id: str | None = None,
                      parent_pid: int | None = None) -> LaunchContext:
        if self.launcher is None:
            launcher = WorkspaceLauncher.__new__(WorkspaceLauncher)
            return launcher.observe_direct(self.repo_root, platform)
        return self.launcher.prepare(
            platform, repo_root=self.repo_root, executable=executable, args=tuple(args),
            task_id=task_id, task_role=task_role, parent_task_id=parent_task_id,
            parent_pid=parent_pid,
        )

    def workspace_report(self, *, policy: WorkspaceSafetyPolicy, adapters: EvidenceAdapters,
                         history: Sequence[SafetySample], source_commit: str,
                         snapshot_at: datetime) -> tuple[SafetyReport, PromotionDecision]:
        report = build_report(policy, adapters, mode="observe", source_commit=source_commit,
                              snapshot_at=snapshot_at, generated_at=snapshot_at)
        decision = evaluate_promotion(policy, history, current_mode="observe", now=snapshot_at)
        return report, decision

    def update_plan(self, update_id: str, manifest: LocalForkRegistry,
                    contract: UpdateContract) -> Mapping[str, Any]:
        runtime = self.runtime_adapters.get("update")
        projection = None if runtime is None else runtime.projection(update_id)
        return {
            "schema_version": 1,
            "update_id": update_id,
            "owner": contract.owner,
            "manifest_source_commit": manifest.source_commit,
            "projection": projection,
            "action": "manual-convergence-required",
            "read_only": True,
        }


def current_head(repo_root: Path | str) -> str:
    result = subprocess.run(["git", "-C", str(Path(repo_root)), "rev-parse", "HEAD"],
                            capture_output=True, text=True, check=True)
    return result.stdout.strip()
