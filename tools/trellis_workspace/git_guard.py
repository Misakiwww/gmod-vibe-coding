from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from uuid import uuid4

if __package__:
    from .db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
else:
    from db import RuntimeDatabase, SCHEMA_VERSION, canonical_json


READ_ONLY = frozenset({"status", "diff", "log", "show", "rev-parse", "ls-files", "ls-tree", "cat-file"})
COORDINATOR = frozenset({"add", "commit", "commit-tree", "write-tree", "update-index", "update-ref"})
HARD_DENY = frozenset({
    "stash", "clean", "reset", "merge", "rebase", "cherry-pick", "revert", "am", "checkout",
    "switch", "restore", "rm", "mv",
})
HOOKS = ("pre-commit", "commit-msg", "pre-merge-commit", "post-commit", "post-rewrite")
TERMINAL_WATCH_STATES = frozenset({"observing", "recovery-required"})


class GitGuardError(RuntimeError):
    pass


class EnvelopeError(GitGuardError):
    pass


@dataclass(frozen=True)
class GuardDecision:
    category: str
    action: str
    command: str | None
    argv: tuple[str, ...]
    reason: str
    route: str | None = None
    receipt_required: bool = False

    def as_mapping(self) -> dict[str, Any]:
        value = dict(self.__dict__)
        value["argv"] = list(self.argv)
        return value


def argv_digest(argv: Iterable[str]) -> str:
    return hashlib.sha256(canonical_json(list(argv)).encode("utf-8")).hexdigest()


def _resolve(value: str, base: Path) -> Path:
    path = Path(value)
    return (base / path).resolve() if not path.is_absolute() else path.resolve()


def classify_git_command(
    argv: Iterable[str], *, repo_root: Path | str, git_dir: Path | str | None = None,
    mode: str = "shared-strict", internal_envelope: bool = False, break_glass: bool = False,
) -> GuardDecision:
    values = tuple(str(item) for item in argv)
    if not values:
        return GuardDecision("unknown", "deny", None, values, "empty Git argv")
    root = Path(repo_root).resolve()
    expected_git = Path(git_dir).resolve() if git_dir is not None else None
    first = values[0]
    if Path(first).is_absolute() or first.casefold() in {"bash", "sh", "cmd", "cmd.exe", "powershell", "pwsh"}:
        return GuardDecision("unknown", "deny", None, values, "absolute Git or shell compound execution bypasses guarded Git")
    index = 1 if first.casefold() in {"git", "git.exe"} else 0
    command: str | None = None
    while index < len(values):
        item = values[index]
        if item == "--":
            index += 1
            break
        if not item.startswith("-"):
            command = item
            index += 1
            break
        if item == "-C":
            if index + 1 >= len(values) or _resolve(values[index + 1], root) != root:
                return GuardDecision("unknown", "deny", None, values, "-C targets another repository")
            index += 2
            continue
        if item.startswith("-C") and len(item) > 2:
            if _resolve(item[2:], root) != root:
                return GuardDecision("unknown", "deny", None, values, "-C targets another repository")
            index += 1
            continue
        if item in {"--git-dir", "--work-tree"}:
            if index + 1 >= len(values):
                return GuardDecision("unknown", "deny", None, values, f"{item} is missing a value")
            target = _resolve(values[index + 1], root)
            expected = expected_git if item == "--git-dir" else root
            if expected is None or target != expected:
                return GuardDecision("unknown", "deny", None, values, f"{item} escapes the guarded repository")
            index += 2
            continue
        if item.startswith("--git-dir=") or item.startswith("--work-tree="):
            option, raw = item.split("=", 1)
            target = _resolve(raw, root)
            expected = expected_git if option == "--git-dir" else root
            if expected is None or target != expected:
                return GuardDecision("unknown", "deny", None, values, f"{option} escapes the guarded repository")
            index += 1
            continue
        if item == "-c":
            if index + 1 >= len(values) or values[index + 1].casefold().startswith("alias."):
                return GuardDecision("unknown", "deny", None, values, "Git alias/config injection is not allowed")
            return GuardDecision("unknown", "deny", None, values, "unapproved per-command Git config is fail-closed")
        if item.startswith("-c") or item.startswith("--config-env") or item in {"--exec-path", "--html-path"}:
            return GuardDecision("unknown", "deny", None, values, "Git executable/config escape is not allowed")
        if item in {"--no-pager", "--literal-pathspecs", "--no-optional-locks"}:
            index += 1
            continue
        return GuardDecision("unknown", "deny", None, values, f"unknown global Git option: {item}")
    if command is None:
        return GuardDecision("unknown", "deny", None, values, "unable to resolve Git subcommand")
    tail = values[index:]
    if break_glass:
        return GuardDecision("break-glass", "allow-once", command, values, "approved break-glass envelope")
    if command in READ_ONLY:
        return GuardDecision("read-only", "allow", command, values, "read-only Git command")
    if command == "branch" and tail == ("--show-current",):
        return GuardDecision("read-only", "allow", command, values, "read-only branch query")
    if command == "config" and tail and tail[0] in {"--get", "--get-all", "--get-regexp"}:
        return GuardDecision("read-only", "allow", command, values, "read-only config query")
    if command in HARD_DENY or (command == "branch" and any(item in {"-D", "-d", "--delete"} for item in tail)) \
            or (command == "tag" and any(item in {"-d", "--delete"} for item in tail)) \
            or (command == "worktree" and any(item in {"remove", "prune"} for item in tail)):
        return GuardDecision("hard-deny", "deny", command, values,
                             "dangerous mutation requires checkpoint/recovery workflow")
    if command in COORDINATOR:
        if internal_envelope:
            return GuardDecision("coordinator-route", "allow-internal", command, values,
                                 "daemon-signed coordinator mutation")
        if mode == "independent-compatible" and command in {"add", "commit"}:
            return GuardDecision("coordinator-route", "allow-compatible", command, values,
                                 "independent worktree native compatibility; receipt still required",
                                 route="task-reconcile-and-receipt", receipt_required=True)
        return GuardDecision("coordinator-route", "route", command, values,
                             "shared mutation must route through CommitCoordinator",
                             route="commit-coordinator", receipt_required=True)
    return GuardDecision("unknown", "deny", command, values, "unknown or alias-resolved mutation is fail-closed")


@dataclass(frozen=True)
class MutationEnvelope:
    envelope_id: str
    kind: str
    repository: str
    session_id: str
    fencing_epoch: int
    argv_hash: str
    target_ref: str | None
    issued_at: str
    expires_at: str
    actor: str
    reason: str
    used: bool = False

    def as_mapping(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "MutationEnvelope":
        return cls(**dict(value))


class EnvelopeStore:
    def __init__(self, db: RuntimeDatabase, *, clock: Callable[[], datetime] | None = None) -> None:
        self.db, self.clock = db, clock

    def _now_value(self) -> datetime:
        value = datetime.now(timezone.utc) if self.clock is None else self.clock()
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

    def _save(self, envelope: MutationEnvelope) -> None:
        payload = canonical_json(envelope.as_mapping())
        with self.db.transaction() as conn:
            conn.execute(
                """INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
                   VALUES ('mutation_envelope',?,?,?,?) ON CONFLICT(entity_type,entity_id) DO UPDATE SET
                   schema_version=excluded.schema_version,state_json=excluded.state_json,updated_at=excluded.updated_at""",
                (envelope.envelope_id, SCHEMA_VERSION, payload, self._now_value().isoformat()),
            )

    def issue(
        self, *, kind: str, repository: str, session_id: str, fencing_epoch: int, argv: Iterable[str],
        target_ref: str | None, expires_at: str, actor: str, reason: str,
    ) -> MutationEnvelope:
        if kind not in {"internal", "break-glass"} or fencing_epoch < 1 or not all((repository, session_id, actor, reason)):
            raise EnvelopeError("valid envelope identity is required")
        envelope = MutationEnvelope(uuid4().hex, kind, str(Path(repository).resolve()), session_id,
                                    fencing_epoch, argv_digest(argv), target_ref,
                                    self._now_value().isoformat(), expires_at, actor, reason)
        if datetime.fromisoformat(expires_at) <= self._now_value():
            raise EnvelopeError("envelope expiry must be in the future")
        self._save(envelope)
        return envelope

    def get(self, envelope_id: str) -> MutationEnvelope:
        row = self.db.conn.execute(
            "SELECT state_json FROM runtime_entities WHERE entity_type='mutation_envelope' AND entity_id=?",
            (envelope_id,),
        ).fetchone()
        if row is None:
            raise EnvelopeError("unknown mutation envelope")
        return MutationEnvelope.from_mapping(json.loads(row["state_json"]))

    def consume(
        self, envelope_id: str, *, repository: str, session_id: str, fencing_epoch: int,
        argv: Iterable[str], target_ref: str | None,
    ) -> MutationEnvelope:
        expected = (str(Path(repository).resolve()), session_id, fencing_epoch, argv_digest(argv), target_ref)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT state_json FROM runtime_entities WHERE entity_type='mutation_envelope' AND entity_id=?",
                (envelope_id,),
            ).fetchone()
            if row is None:
                raise EnvelopeError("unknown mutation envelope")
            envelope = MutationEnvelope.from_mapping(json.loads(row["state_json"]))
            actual = (envelope.repository, envelope.session_id, envelope.fencing_epoch,
                      envelope.argv_hash, envelope.target_ref)
            if envelope.used or actual != expected or datetime.fromisoformat(envelope.expires_at) <= self._now_value():
                raise EnvelopeError("mutation envelope is expired, replayed or identity-mismatched")
            envelope = replace(envelope, used=True)
            changed = conn.execute(
                """UPDATE runtime_entities SET state_json=?,updated_at=?
                   WHERE entity_type='mutation_envelope' AND entity_id=? AND state_json=?""",
                (canonical_json(envelope.as_mapping()), self._now_value().isoformat(),
                 envelope_id, row["state_json"]),
            ).rowcount
            if changed != 1:
                raise EnvelopeError("mutation envelope CAS was lost")
        return envelope


@dataclass(frozen=True)
class HookPlan:
    hooks_path: str
    target_path: str
    hooks: tuple[str, ...]
    existing_chain: tuple[str, ...]
    existing_hook_digests: dict[str, str]
    chain_strategy: str
    content_digest: str

    def as_mapping(self) -> dict[str, Any]:
        return {"hooks_path": self.hooks_path, "target_path": self.target_path,
                "hooks": list(self.hooks), "existing_chain": list(self.existing_chain),
                "existing_hook_digests": self.existing_hook_digests,
                "chain_strategy": self.chain_strategy,
                "content_digest": self.content_digest}


def build_hook_plan(repo_root: Path | str, *, target_path: str = ".githooks") -> HookPlan:
    root = Path(repo_root).resolve()
    result = subprocess.run(["git", "config", "--local", "--get", "core.hooksPath"], cwd=root,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    current = result.stdout.decode("utf-8", "replace").strip() or target_path
    chain: list[str] = []
    digests: dict[str, str] = {}
    current_root = _resolve(current, root)
    target_root = _resolve(target_path, root)
    for hook in HOOKS:
        candidate = current_root / hook
        if candidate.exists():
            digests[candidate.as_posix()] = hashlib.sha256(candidate.read_bytes()).hexdigest()
            if current_root != target_root:
                chain.append(candidate.as_posix())
    strategy = "direct-chain" if current_root != target_root else "backup-existing-before-install"
    payload = {"hooks_path": current, "target_path": target_path, "hooks": list(HOOKS),
               "existing_chain": chain, "existing_hook_digests": digests, "chain_strategy": strategy}
    return HookPlan(current, target_path, HOOKS, tuple(chain), digests, strategy,
                    hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest())


@dataclass(frozen=True)
class WatchIdentity:
    head: str | None
    refs_digest: str
    index_digest: str
    dirty_digest: str

    def as_mapping(self) -> dict[str, str | None]:
        return dict(self.__dict__)


@dataclass(frozen=True)
class WatchState:
    repository: str
    status: str
    baseline: WatchIdentity
    suspected: WatchIdentity | None = None
    rescue: dict[str, Any] | None = None
    source: str | None = None
    audit: dict[str, Any] | None = None
    expected: dict[str, dict[str, Any]] = field(default_factory=dict)
    error: str | None = None

    def as_mapping(self) -> dict[str, Any]:
        return {"repository": self.repository, "status": self.status, "baseline": self.baseline.as_mapping(),
                "suspected": None if self.suspected is None else self.suspected.as_mapping(),
                "rescue": self.rescue, "source": self.source, "audit": self.audit,
                "expected": self.expected, "error": self.error}

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "WatchState":
        data = dict(value)
        data["baseline"] = WatchIdentity(**data["baseline"])
        if data.get("suspected") is not None:
            data["suspected"] = WatchIdentity(**data["suspected"])
        return cls(**data)


class WatcherRuntime:
    def __init__(
        self, db: RuntimeDatabase, repository: Path | str, *,
        freeze: Callable[[str, Mapping[str, Any], Any], None],
        rescue_create: Callable[[str], Mapping[str, Any]],
        rescue_verify: Callable[[Mapping[str, Any]], bool],
        session_validator: Callable[[str, int], bool] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db, self.repository = db, str(Path(repository).resolve())
        self.freeze_callback, self.rescue_create, self.rescue_verify = freeze, rescue_create, rescue_verify
        self.session_validator = session_validator
        self.clock = clock

    def _now(self) -> datetime:
        value = datetime.now(timezone.utc) if self.clock is None else self.clock()
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

    def _expected_valid(self, envelope: MutationEnvelope) -> bool:
        return bool(
            envelope.used and envelope.repository == self.repository
            and datetime.fromisoformat(envelope.expires_at) > self._now()
            and self.session_validator is not None
            and self.session_validator(envelope.session_id, envelope.fencing_epoch)
        )

    def _write(self, conn: Any, state: WatchState) -> None:
        conn.execute(
            """INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
               VALUES ('git_guard',?,?,?,?) ON CONFLICT(entity_type,entity_id) DO UPDATE SET
               schema_version=excluded.schema_version,state_json=excluded.state_json,updated_at=excluded.updated_at""",
            (self.repository.casefold(), SCHEMA_VERSION, canonical_json(state.as_mapping()),
             datetime.now(timezone.utc).isoformat()),
        )

    def _save(self, state: WatchState) -> WatchState:
        with self.db.transaction() as conn:
            self._write(conn, state)
        return state

    def get(self) -> WatchState:
        row = self.db.conn.execute(
            "SELECT state_json FROM runtime_entities WHERE entity_type='git_guard' AND entity_id=?",
            (self.repository.casefold(),),
        ).fetchone()
        if row is None:
            raise GitGuardError("watcher baseline is not initialized")
        return WatchState.from_mapping(json.loads(row["state_json"]))

    def initialize(self, identity: WatchIdentity) -> WatchState:
        return self._save(WatchState(self.repository, "observing", identity))

    def expect(self, envelope: MutationEnvelope, after: WatchIdentity) -> WatchState:
        state = self.get()
        if (
            not self._expected_valid(envelope)
        ):
            raise EnvelopeError("expected mutation requires a consumed, live, repository/session/epoch-valid envelope")
        expected = dict(state.expected)
        expected[envelope.envelope_id] = {"envelope": envelope.as_mapping(), "after": after.as_mapping()}
        return self._save(replace(state, expected=expected))

    def sample(self, identity: WatchIdentity, *, source: str = "external-git") -> WatchState:
        state = self.get()
        if identity == state.baseline:
            return self._save(replace(state, status="observing", suspected=None))
        expected = dict(state.expected)
        invalid_expected = False
        for envelope_id, item in tuple(expected.items()):
            if item.get("after") == identity.as_mapping():
                try:
                    envelope = MutationEnvelope.from_mapping(item["envelope"])
                except (KeyError, TypeError, ValueError):
                    envelope = None
                if envelope is not None and self._expected_valid(envelope):
                    expected.pop(envelope_id, None)
                    return self._save(replace(state, status="observing", baseline=identity,
                                              suspected=None, expected=expected))
                expected.pop(envelope_id, None)
                invalid_expected = True
        if invalid_expected:
            state = self._save(replace(state, expected=expected))
        if state.status == "observing" or state.suspected != identity:
            return self._save(replace(state, status="suspected-external", suspected=identity, source=source))
        evidence = {"before": state.baseline.as_mapping(), "after": identity.as_mapping(), "source": source}
        frozen = replace(state, status="freezing", suspected=identity, source=source)
        try:
            with self.db.transaction() as conn:
                self._write(conn, frozen)
                self.freeze_callback(source, evidence, conn)
                frozen = replace(frozen, status="frozen")
                self._write(conn, frozen)
            rescue = dict(self.rescue_create(source))
            if not self.rescue_verify(rescue):
                raise GitGuardError("external mutation rescue failed verification")
            return self._save(replace(frozen, status="audit-required", rescue=rescue))
        except Exception as exc:
            return self._save(replace(frozen, status="recovery-required", error=str(exc)))

    def audit(self, checks: Mapping[str, bool], *, approved: bool, decision: str) -> WatchState:
        state = self.get()
        if state.status not in {"audit-required", "recovery-required", "frozen"}:
            raise GitGuardError("recovery audit requires a frozen watcher")
        audit = {"checks": dict(checks), "approved": approved, "decision": decision}
        if not approved or not checks or not all(checks.values()) or not decision:
            return self._save(replace(state, status="recovery-required", audit=audit,
                                      error="recovery audit did not authorize unfreeze"))
        if state.suspected is None or state.rescue is None or not self.rescue_verify(state.rescue):
            return self._save(replace(state, status="recovery-required", audit=audit,
                                      error="verified rescue and observed identity are required"))
        return self._save(WatchState(self.repository, "observing", state.suspected, audit=audit))

    def projection(self) -> dict[str, Any]:
        state = self.get()
        return {"schema_version": 1, "repository": self.repository, "status": state.status,
                "frozen": state.status != "observing", "source": state.source,
                "rescue": state.rescue, "audit": state.audit, "error": state.error,
                "expected_mutations": sorted(state.expected)}


class BreakGlassRuntime:
    def __init__(self, watcher: WatcherRuntime, envelopes: EnvelopeStore) -> None:
        self.watcher, self.envelopes = watcher, envelopes

    def authorize(
        self, *, actor: str, session_id: str, fencing_epoch: int, reason: str, argv: Iterable[str],
        target_ref: str | None, expires_at: str, confirmed: bool,
    ) -> MutationEnvelope:
        state = self.watcher.get()
        if not confirmed or state.status not in {"frozen", "audit-required", "recovery-required"}:
            raise GitGuardError("break-glass requires manual confirmation while frozen")
        rescue = dict(self.watcher.rescue_create("break-glass"))
        if not self.watcher.rescue_verify(rescue):
            raise GitGuardError("break-glass global rescue failed verification")
        self.watcher._save(replace(state, status="frozen", rescue=rescue, source="break-glass"))
        return self.envelopes.issue(kind="break-glass", repository=self.watcher.repository,
                                    session_id=session_id, fencing_epoch=fencing_epoch, argv=argv,
                                    target_ref=target_ref, expires_at=expires_at, actor=actor, reason=reason)

    def complete(self, envelope_id: str, *, exit_code: int, after: WatchIdentity,
                 audit_checks: Mapping[str, bool], approved: bool) -> WatchState:
        envelope = self.envelopes.get(envelope_id)
        if envelope.kind != "break-glass" or not envelope.used or exit_code != 0:
            state = self.watcher.get()
            return self.watcher._save(replace(state, status="recovery-required",
                                              error="break-glass kind, execution or one-shot envelope is invalid"))
        state = self.watcher.get()
        self.watcher._save(replace(state, suspected=after, status="audit-required"))
        return self.watcher.audit(audit_checks, approved=approved, decision="break-glass continuation")
