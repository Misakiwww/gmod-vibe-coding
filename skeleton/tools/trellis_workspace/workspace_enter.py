from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

if __package__:
    from .db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
else:
    from db import RuntimeDatabase, SCHEMA_VERSION, canonical_json


PLATFORMS = frozenset({"zcode", "codex", "claude", "shell"})


class WorkspaceEnterError(RuntimeError):
    pass


@dataclass(frozen=True)
class WorktreeEvidence:
    project_root: str
    common_dir: str
    worktree_git_dir: str
    head: str | None
    head_ref: str | None
    primary_worktree: str
    detected_mode: str
    policy_digest: str

    @property
    def project_id(self) -> str:
        return hashlib.sha256(self.common_dir.casefold().encode("utf-8")).hexdigest()

    def as_mapping(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _git(root: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=root, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False)
    if check and result.returncode:
        raise WorkspaceEnterError(result.stderr.decode("utf-8", "replace").strip())
    return result.stdout.decode("utf-8", "surrogateescape").strip()


def detect_worktree(repo_root: Path | str, *, policy: Mapping[str, Any] | None = None) -> WorktreeEvidence:
    requested = Path(repo_root).resolve()
    root = Path(_git(requested, "rev-parse", "--show-toplevel")).resolve()
    common_raw = _git(root, "rev-parse", "--git-common-dir")
    git_raw = _git(root, "rev-parse", "--git-dir")
    common = (root / common_raw).resolve() if not Path(common_raw).is_absolute() else Path(common_raw).resolve()
    git_dir = (root / git_raw).resolve() if not Path(git_raw).is_absolute() else Path(git_raw).resolve()
    worktrees = _git(root, "worktree", "list", "--porcelain").splitlines()
    primary_line = next((line for line in worktrees if line.startswith("worktree ")), "")
    if not primary_line:
        raise WorkspaceEnterError("unable to identify primary Git worktree")
    primary = Path(primary_line.split(" ", 1)[1]).resolve()
    configured_mode = None if policy is None else str(policy.get("default_mode", "observe"))
    if configured_mode is None:
        mode = "shared-strict" if root == primary else "independent-compatible"
    elif configured_mode == "observe":
        mode = "observe-only"
    elif configured_mode == "enforce-single-writer":
        mode = "shared-strict"
    elif configured_mode == "enforce-multi-writer":
        mode = "shared-strict" if root == primary else "independent-compatible"
    else:
        mode = "observe-only"
    policy_digest = hashlib.sha256(canonical_json(dict(policy or {})).encode("utf-8")).hexdigest()
    return WorktreeEvidence(str(root), str(common), str(git_dir),
                            _git(root, "rev-parse", "--verify", "HEAD", check=False) or None,
                            _git(root, "symbolic-ref", "-q", "HEAD", check=False) or None,
                            str(primary), mode, policy_digest)


@dataclass(frozen=True)
class LaunchTicket:
    ticket_id: str
    project_id: str
    project_root: str
    common_dir: str
    worktree_git_dir: str
    session_id: str
    platform: str
    process_nonce: str
    token_digest: str
    fencing_epoch: int
    mode: str
    issued_at: str
    expires_at: str
    parent_pid: int
    allowed_executable: str
    policy_digest: str
    task_id: str | None
    task_role: str | None
    parent_task_id: str | None
    activated: bool = False
    delegated: bool = False

    def as_mapping(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "LaunchTicket":
        return cls(**dict(value))


@dataclass(frozen=True)
class LaunchContext:
    mode: str
    argv: tuple[str, ...]
    environment: dict[str, str]
    ticket: LaunchTicket | None
    reason: str


@dataclass(frozen=True)
class ChildDelegation:
    ticket: LaunchTicket
    token: str


class TicketStore:
    def __init__(
        self, db: RuntimeDatabase, *, clock: Callable[[], datetime] | None = None,
        process_parent: Callable[[int], int | None] | None = None,
    ) -> None:
        self.db, self.clock = db, clock
        self.process_parent = process_parent or (lambda _pid: None)

    def _now(self) -> datetime:
        value = datetime.now(timezone.utc) if self.clock is None else self.clock()
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

    def _save(self, ticket: LaunchTicket) -> LaunchTicket:
        with self.db.transaction() as conn:
            conn.execute(
                """INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
                   VALUES ('launch_ticket',?,?,?,?) ON CONFLICT(entity_type,entity_id) DO UPDATE SET
                   schema_version=excluded.schema_version,state_json=excluded.state_json,updated_at=excluded.updated_at""",
                (ticket.ticket_id, SCHEMA_VERSION, canonical_json(ticket.as_mapping()), self._now().isoformat()),
            )
        return ticket

    def create(
        self, evidence: WorktreeEvidence, *, session: Mapping[str, Any], platform: str,
        parent_pid: int, executable: Path | str, token: str, ttl: timedelta,
    ) -> LaunchTicket:
        if platform not in PLATFORMS or ttl <= timedelta(0):
            raise WorkspaceEnterError("known platform and positive ticket TTL are required")
        binding = session.get("binding") or {}
        issued = self._now()
        ticket = LaunchTicket(
            secrets.token_hex(16), evidence.project_id, evidence.project_root, evidence.common_dir,
            evidence.worktree_git_dir, str(session["session_id"]), platform, secrets.token_hex(16),
            hashlib.sha256(token.encode("utf-8")).hexdigest(), int(session["fencing_epoch"]),
            evidence.detected_mode, issued.isoformat(), (issued + ttl).isoformat(), parent_pid,
            str(Path(executable).resolve()), evidence.policy_digest, binding.get("task_id"),
            binding.get("role"), binding.get("parent_task_id"), False, False,
        )
        return self._save(ticket)

    def get(self, ticket_id: str) -> LaunchTicket:
        row = self.db.conn.execute(
            "SELECT state_json FROM runtime_entities WHERE entity_type='launch_ticket' AND entity_id=?",
            (ticket_id,),
        ).fetchone()
        if row is None:
            raise WorkspaceEnterError("unknown launch ticket")
        return LaunchTicket.from_mapping(json.loads(row["state_json"]))

    def activate(
        self, ticket_id: str, *, token: str, executable: Path | str,
        parent_pid: int, fencing_epoch: int,
    ) -> LaunchTicket:
        supplied = (hashlib.sha256(token.encode("utf-8")).hexdigest(), str(Path(executable).resolve()),
                    parent_pid, fencing_epoch)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT state_json FROM runtime_entities WHERE entity_type='launch_ticket' AND entity_id=?",
                (ticket_id,),
            ).fetchone()
            if row is None:
                raise WorkspaceEnterError("unknown launch ticket")
            ticket = LaunchTicket.from_mapping(json.loads(row["state_json"]))
            expected = (ticket.token_digest, ticket.allowed_executable, ticket.parent_pid, ticket.fencing_epoch)
            if (ticket.activated or ticket.delegated or supplied != expected
                    or datetime.fromisoformat(ticket.expires_at) <= self._now()):
                raise WorkspaceEnterError("launch ticket expired, replayed, fenced or process-mismatched")
            ticket = replace(ticket, activated=True)
            changed = conn.execute(
                """UPDATE runtime_entities SET state_json=?,updated_at=?
                   WHERE entity_type='launch_ticket' AND entity_id=? AND state_json=?""",
                (canonical_json(ticket.as_mapping()), self._now().isoformat(), ticket_id, row["state_json"]),
            ).rowcount
            if changed != 1:
                raise WorkspaceEnterError("launch ticket activation CAS was lost")
        return ticket

    def validate_child(
        self, ticket_id: str, *, token: str, child_pid: int, fencing_epoch: int,
    ) -> ChildDelegation:
        ticket = self.get(ticket_id)
        if (
            not ticket.activated or ticket.delegated
            or hashlib.sha256(token.encode("utf-8")).hexdigest() != ticket.token_digest
            or fencing_epoch != ticket.fencing_epoch or datetime.fromisoformat(ticket.expires_at) <= self._now()
        ):
            raise WorkspaceEnterError("child delegation has invalid ticket identity")
        cursor, seen = child_pid, set()
        while cursor not in seen:
            if cursor == ticket.parent_pid:
                break
            seen.add(cursor)
            parent = self.process_parent(cursor)
            if parent is None:
                break
            cursor = parent
        if cursor != ticket.parent_pid:
            raise WorkspaceEnterError("child process is outside the registered launch tree")
        new_token = secrets.token_urlsafe(32)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT state_json FROM runtime_entities WHERE entity_type='launch_ticket' AND entity_id=?",
                (ticket_id,),
            ).fetchone()
            current = None if row is None else LaunchTicket.from_mapping(json.loads(row["state_json"]))
            if current != ticket or current is None or current.delegated:
                raise WorkspaceEnterError("child delegation ticket CAS was lost")
            old = replace(current, delegated=True)
            changed = conn.execute(
                """UPDATE runtime_entities SET state_json=?,updated_at=?
                   WHERE entity_type='launch_ticket' AND entity_id=? AND state_json=?""",
                (canonical_json(old.as_mapping()), self._now().isoformat(), ticket_id, row["state_json"]),
            ).rowcount
            if changed != 1:
                raise WorkspaceEnterError("child delegation ticket CAS was lost")
            delegated = replace(
                current, ticket_id=secrets.token_hex(16), process_nonce=secrets.token_hex(16),
                token_digest=hashlib.sha256(new_token.encode("utf-8")).hexdigest(),
                parent_pid=child_pid, activated=True, delegated=False,
            )
            conn.execute(
                """INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
                   VALUES ('launch_ticket',?,?,?,?)""",
                (delegated.ticket_id, SCHEMA_VERSION, canonical_json(delegated.as_mapping()), self._now().isoformat()),
            )
        return ChildDelegation(delegated, new_token)


class WorkspaceLauncher:
    def __init__(
        self, db: RuntimeDatabase, daemon: Any, *, guarded_git_dir: Path | str,
        clock: Callable[[], datetime] | None = None,
        process_parent: Callable[[int], int | None] | None = None,
        ttl: timedelta = timedelta(minutes=5),
        policy: Mapping[str, Any] | None = None,
    ) -> None:
        self.daemon, self.guarded_git_dir, self.ttl = daemon, Path(guarded_git_dir).resolve(), ttl
        self.policy = None if policy is None else dict(policy)
        self.tickets = TicketStore(db, clock=clock, process_parent=process_parent)

    def prepare(
        self, platform: str, *, repo_root: Path | str, executable: Path | str | None,
        args: tuple[str, ...] = (), parent_pid: int | None = None, user_id: str = "local",
        task_id: str | None = None, task_role: str | None = None,
        parent_task_id: str | None = None, policy: Mapping[str, Any] | None = None,
    ) -> LaunchContext:
        if platform not in PLATFORMS:
            raise WorkspaceEnterError(f"unknown platform: {platform}")
        effective_policy = self.policy if policy is None else dict(policy)
        evidence = detect_worktree(repo_root, policy=effective_policy)
        argv = () if executable is None else (str(Path(executable).resolve()), *args)
        if executable is None or not Path(executable).exists():
            return LaunchContext("observe-only", argv, {}, None, "platform executable is unavailable")
        health = self.daemon.health(evidence.as_mapping())
        if health.get("writable") is not True:
            return LaunchContext("observe-only", argv, {}, None, "daemon is degraded or not writable")
        if effective_policy is not None and evidence.detected_mode == "observe-only":
            return LaunchContext("observe-only", argv, {}, None,
                                 "canonical workspace policy has not authorized enforcement")
        guarded_git = self.guarded_git_dir / ("git.cmd" if os.name == "nt" else "git")
        if effective_policy is not None and not guarded_git.is_file():
            return LaunchContext("observe-only", argv, {}, None,
                                 "verified guarded Git entrypoint is unavailable")
        pid = os.getpid() if parent_pid is None else parent_pid
        session = self.daemon.register({
            "platform": platform, "process_id": str(pid), "user_id": user_id,
            "task_id": task_id, "task_role": task_role,
            "parent_task_id": parent_task_id, "project_id": evidence.project_id,
        })
        token = str(session.get("token", ""))
        if int(session.get("fencing_epoch", 0)) < 1 or not session.get("session_id") or not token:
            return LaunchContext("observe-only", argv, {}, None, "daemon returned an invalid session")
        expected_binding = None if task_id is None else {
            "task_id": task_id, "role": task_role, "parent_task_id": parent_task_id,
        }
        if session.get("binding") != expected_binding:
            return LaunchContext("observe-only", argv, {}, None,
                                 "daemon Task binding does not exactly match launcher request")
        ticket = self.tickets.create(evidence, session=session, platform=platform, parent_pid=pid,
                                     executable=executable, token=token, ttl=self.ttl)
        path = os.pathsep.join((str(self.guarded_git_dir), os.environ.get("PATH", "")))
        env = {
            "TRELLIS_WORKSPACE_TICKET": ticket.ticket_id,
            "TRELLIS_WORKSPACE_TOKEN": token,
            "TRELLIS_WORKSPACE_EPOCH": str(ticket.fencing_epoch),
            "TRELLIS_WORKSPACE_MODE": ticket.mode,
            "TRELLIS_WORKSPACE_PROJECT": ticket.project_id,
            "TRELLIS_WORKSPACE_SESSION": ticket.session_id,
            "TRELLIS_WORKSPACE_PLATFORM": platform,
            "TRELLIS_WORKSPACE_PROCESS_NONCE": ticket.process_nonce,
            "PATH": path,
        }
        return LaunchContext(ticket.mode, argv, env, ticket, "registered launcher handshake")

    def observe_direct(self, repo_root: Path | str, platform: str) -> LaunchContext:
        detect_worktree(repo_root)
        return LaunchContext("observe-only", (), {"TRELLIS_WORKSPACE_MODE": "observe-only",
                                                   "TRELLIS_WORKSPACE_PLATFORM": platform},
                             None, "direct launch has no valid process-bound ticket")


def platform_capability_projection() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "authority": "workspace-launcher+guarded-git+watcher",
        "platforms": {
            "zcode": {"hooks": [], "pull_based": True, "launcher_required": True},
            "codex": {"hooks": ["SessionStart", "UserPromptSubmit"], "shell_pre_hook": False,
                      "launcher_required": True},
            "claude": {"hooks": ["SessionStart", "UserPromptSubmit", "Stop"],
                       "pre_tool_use_matchers": ["Task", "Agent"], "bash_matcher": False,
                       "launcher_required": True},
            "shell": {"hooks": [], "launcher_required": True},
        },
        "windows_boundary": "absolute Git, GUI and file APIs are detected and recovered, not fully prevented",
    }
