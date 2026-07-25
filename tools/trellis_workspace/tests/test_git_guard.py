from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools.trellis_workspace.db import RuntimeDatabase
from tools.trellis_workspace.git_guard import (
    BreakGlassRuntime,
    EnvelopeError,
    EnvelopeStore,
    GitGuardError,
    WatchIdentity,
    WatcherRuntime,
    argv_digest,
    build_hook_plan,
    classify_git_command,
)
from tools.trellis_workspace.workspace_enter import (
    TicketStore,
    WorkspaceEnterError,
    WorkspaceLauncher,
    detect_worktree,
    platform_capability_projection,
)


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise AssertionError(result.stderr.decode("utf-8", "replace"))
    return result.stdout.decode("utf-8", "surrogateescape").strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Tests")
    git(root, "config", "user.email", "tests@example.invalid")
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    git(root, "add", "a.txt")
    git(root, "commit", "-m", "base")
    git(root, "config", "core.hooksPath", ".githooks")
    return root


@pytest.fixture
def db(tmp_path: Path) -> RuntimeDatabase:
    value = RuntimeDatabase(tmp_path / "runtime.db").open()
    value.migrate()
    try:
        yield value
    finally:
        value.close()


def identity(label: str) -> WatchIdentity:
    return WatchIdentity(f"head-{label}", f"refs-{label}", f"index-{label}", f"dirty-{label}")


def test_command_matrix_and_global_option_escape_detection(repo: Path) -> None:
    git_dir = Path(git(repo, "rev-parse", "--git-dir"))
    if not git_dir.is_absolute():
        git_dir = repo / git_dir
    assert classify_git_command(["git", "status"], repo_root=repo).action == "allow"
    assert classify_git_command(["git", "branch", "--show-current"], repo_root=repo).category == "read-only"
    assert classify_git_command(["git", "add", "a.txt"], repo_root=repo).action == "route"
    assert classify_git_command(["git", "update-ref", "x", "y"], repo_root=repo,
                                internal_envelope=True).action == "allow-internal"
    for command in ("stash", "clean", "reset", "merge", "rebase", "cherry-pick", "checkout", "switch"):
        assert classify_git_command(["git", command], repo_root=repo).category == "hard-deny"
    assert classify_git_command(["git", "-C", str(repo), "status"], repo_root=repo).action == "allow"
    assert classify_git_command(["git", "-C", str(repo.parent), "status"], repo_root=repo).action == "deny"
    assert classify_git_command(["git", "--git-dir", str(git_dir), "status"], repo_root=repo,
                                git_dir=git_dir).action == "allow"
    assert classify_git_command(["git", "--git-dir", str(repo.parent), "status"], repo_root=repo,
                                git_dir=git_dir).action == "deny"
    assert classify_git_command(["git", "-c", "alias.x=!evil", "x"], repo_root=repo).action == "deny"
    assert classify_git_command([str(Path(sys.executable).resolve()), "status"], repo_root=repo).action == "deny"
    assert classify_git_command(["sh", "-c", "git status; git reset --hard"], repo_root=repo).action == "deny"
    compatible = classify_git_command(["git", "commit"], repo_root=repo, mode="independent-compatible")
    assert compatible.action == "allow-compatible" and compatible.receipt_required
    assert classify_git_command(["git", "reset"], repo_root=repo, break_glass=True).action == "allow-once"


def test_shared_direct_launch_is_observe_only_but_independent_is_compatible(repo: Path, tmp_path: Path) -> None:
    shared = detect_worktree(repo)
    assert shared.detected_mode == "shared-strict"
    branch = tmp_path / "worktree"
    git(repo, "worktree", "add", "-b", "secondary", str(branch))
    assert detect_worktree(branch).detected_mode == "independent-compatible"
    launcher = WorkspaceLauncher.__new__(WorkspaceLauncher)
    direct = WorkspaceLauncher.observe_direct(launcher, repo, "zcode")
    assert direct.mode == "observe-only" and direct.ticket is None


class Daemon:
    def __init__(self, *, writable: bool = True, epoch: int = 3) -> None:
        self.writable, self.epoch, self.registered = writable, epoch, []

    def health(self, evidence):
        return {"writable": self.writable, "project": evidence["common_dir"]}

    def register(self, payload):
        self.registered.append(payload)
        binding = None
        if payload.get("task_id"):
            binding = {"task_id": payload["task_id"], "role": payload["task_role"],
                       "parent_task_id": payload["parent_task_id"]}
        return {"session_id": "session-1", "fencing_epoch": self.epoch,
                "token": "authority-token", "binding": binding}


def test_launch_ticket_binds_project_process_platform_token_epoch_ttl_and_child_tree(
    repo: Path, db: RuntimeDatabase, tmp_path: Path
) -> None:
    parents = {101: 100, 102: 101}
    launcher = WorkspaceLauncher(db, Daemon(), guarded_git_dir=tmp_path / "guard",
                                 process_parent=lambda pid: parents.get(pid))
    context = launcher.prepare("codex", repo_root=repo, executable=sys.executable,
                               parent_pid=100, task_id="task", task_role="leaf", parent_task_id="parent")
    assert context.mode == "shared-strict" and context.ticket is not None
    ticket = context.ticket
    assert ticket.project_id == context.environment["TRELLIS_WORKSPACE_PROJECT"]
    assert ticket.platform == "codex" and ticket.fencing_epoch == 3 and ticket.parent_pid == 100
    assert context.environment["PATH"].split(os.pathsep)[0].endswith("guard")
    activated = launcher.tickets.activate(ticket.ticket_id, token=context.environment["TRELLIS_WORKSPACE_TOKEN"],
                                          executable=sys.executable, parent_pid=100, fencing_epoch=3)
    assert activated.activated
    delegated = launcher.tickets.validate_child(
        ticket.ticket_id, token=context.environment["TRELLIS_WORKSPACE_TOKEN"], child_pid=102, fencing_epoch=3,
    )
    assert delegated.ticket.ticket_id != ticket.ticket_id and delegated.token != context.environment["TRELLIS_WORKSPACE_TOKEN"]
    assert launcher.tickets.get(ticket.ticket_id).delegated
    with pytest.raises(WorkspaceEnterError):
        launcher.tickets.validate_child(ticket.ticket_id, token=context.environment["TRELLIS_WORKSPACE_TOKEN"],
                                        child_pid=102, fencing_epoch=3)


def test_invalid_expired_replayed_token_and_old_epoch_fail_closed(repo: Path, db: RuntimeDatabase) -> None:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    clock = [now]
    store = TicketStore(db, clock=lambda: clock[0], process_parent=lambda pid: 1 if pid == 2 else None)
    evidence = detect_worktree(repo)
    session = {"session_id": "s", "fencing_epoch": 2, "binding": None}
    ticket = store.create(evidence, session=session, platform="shell", parent_pid=1,
                          executable=sys.executable, token="secret", ttl=timedelta(seconds=2))
    with pytest.raises(WorkspaceEnterError):
        store.activate(ticket.ticket_id, token="wrong", executable=sys.executable, parent_pid=1, fencing_epoch=2)
    store.activate(ticket.ticket_id, token="secret", executable=sys.executable, parent_pid=1, fencing_epoch=2)
    with pytest.raises(WorkspaceEnterError):
        store.activate(ticket.ticket_id, token="secret", executable=sys.executable, parent_pid=1, fencing_epoch=2)
    with pytest.raises(WorkspaceEnterError):
        store.validate_child(ticket.ticket_id, token="secret", child_pid=2, fencing_epoch=1)
    clock[0] += timedelta(seconds=3)
    with pytest.raises(WorkspaceEnterError):
        store.validate_child(ticket.ticket_id, token="secret", child_pid=2, fencing_epoch=2)


def test_zcode_no_hooks_and_codex_claude_missing_shell_hooks_keep_launcher_authoritative() -> None:
    projection = platform_capability_projection()
    assert projection["authority"].startswith("workspace-launcher")
    assert projection["platforms"]["zcode"] == {"hooks": [], "pull_based": True, "launcher_required": True}
    assert projection["platforms"]["codex"]["shell_pre_hook"] is False
    assert projection["platforms"]["claude"]["bash_matcher"] is False


def test_daemon_degraded_or_launcher_crash_never_inherits_write_mode(repo: Path, db: RuntimeDatabase, tmp_path: Path) -> None:
    launcher = WorkspaceLauncher(db, Daemon(writable=False), guarded_git_dir=tmp_path / "guard")
    context = launcher.prepare("zcode", repo_root=repo, executable=sys.executable)
    assert context.mode == "observe-only" and context.ticket is None
    healthy = WorkspaceLauncher(db, Daemon(), guarded_git_dir=tmp_path / "guard2")
    issued = healthy.prepare("shell", repo_root=repo, executable=sys.executable, parent_pid=10)
    assert issued.ticket is not None and not healthy.tickets.get(issued.ticket.ticket_id).activated
    with pytest.raises(WorkspaceEnterError):
        healthy.tickets.validate_child(issued.ticket.ticket_id,
                                       token=issued.environment["TRELLIS_WORKSPACE_TOKEN"], child_pid=10,
                                       fencing_epoch=issued.ticket.fencing_epoch)

    class WrongBinding(Daemon):
        def register(self, payload):
            value = super().register(payload)
            value["binding"] = {"task_id": "other", "role": "leaf", "parent_task_id": "parent"}
            return value

    mismatched = WorkspaceLauncher(db, WrongBinding(), guarded_git_dir=tmp_path / "guard3").prepare(
        "codex", repo_root=repo, executable=sys.executable,
        task_id="task", task_role="leaf", parent_task_id="parent",
    )
    assert mismatched.mode == "observe-only" and mismatched.ticket is None


def test_hook_plan_preserves_existing_hookspath_chain_and_internal_envelope_is_one_shot(
    repo: Path, db: RuntimeDatabase
) -> None:
    hooks = repo / ".githooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text("existing", encoding="utf-8")
    plan = build_hook_plan(repo)
    assert plan.hooks_path == ".githooks" and plan.existing_chain == ()
    assert plan.chain_strategy == "backup-existing-before-install"
    assert any(path.endswith("pre-commit") for path in plan.existing_hook_digests)
    (hooks / "pre-commit").write_text("changed", encoding="utf-8")
    assert build_hook_plan(repo).content_digest != plan.content_digest
    now = datetime.now(timezone.utc)
    store = EnvelopeStore(db)
    argv = ("git", "update-ref", "refs/heads/main", "new", "old")
    envelope = store.issue(kind="internal", repository=str(repo), session_id="s", fencing_epoch=2,
                           argv=argv, target_ref="refs/heads/main",
                           expires_at=(now + timedelta(minutes=1)).isoformat(), actor="daemon", reason="commit")
    assert store.consume(envelope.envelope_id, repository=str(repo), session_id="s", fencing_epoch=2,
                         argv=argv, target_ref="refs/heads/main").used
    with pytest.raises(EnvelopeError):
        store.consume(envelope.envelope_id, repository=str(repo), session_id="s", fencing_epoch=2,
                      argv=argv, target_ref="refs/heads/main")


def watcher(db: RuntimeDatabase, repo: Path, *, verify: bool = True, clock=None, validator=None):
    frozen = []
    rescues = []

    def freeze(reason, evidence, conn):
        frozen.append((reason, evidence))
        conn.execute(
            "INSERT OR REPLACE INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at) VALUES (?,?,?,?,?)",
            ("freeze_marker", str(repo), 1, "{}", datetime.now(timezone.utc).isoformat()),
        )

    def create(reason):
        record = {"checkpoint_id": f"cp-{len(rescues)}", "reason": reason, "valid": verify}
        rescues.append(record)
        return record

    runtime = WatcherRuntime(db, repo, freeze=freeze, rescue_create=create,
                             rescue_verify=lambda record: bool(record.get("valid")),
                             session_validator=validator or (lambda session_id, epoch: session_id == "s" and epoch == 1),
                             clock=clock)
    runtime.initialize(identity("base"))
    return runtime, frozen, rescues


def test_watcher_expected_mutation_suppression_and_external_head_index_ref_dirty_detection(
    repo: Path, db: RuntimeDatabase
) -> None:
    runtime, frozen, _ = watcher(db, repo)
    now = datetime.now(timezone.utc)
    envelope = EnvelopeStore(db).issue(kind="internal", repository=str(repo), session_id="s", fencing_epoch=1,
                                       argv=("git", "update-ref"), target_ref=None,
                                       expires_at=(now + timedelta(minutes=1)).isoformat(), actor="daemon", reason="commit")
    envelope = EnvelopeStore(db).consume(
        envelope.envelope_id, repository=str(repo), session_id="s", fencing_epoch=1,
        argv=("git", "update-ref"), target_ref=None,
    )
    runtime.expect(envelope, identity("expected"))
    assert runtime.sample(identity("expected")).status == "observing" and not frozen
    changed = WatchIdentity("other", "refs-other", "index-other", "dirty-other")
    assert runtime.sample(changed).status == "suspected-external"
    assert runtime.sample(changed).status == "audit-required"
    assert frozen and runtime.projection()["frozen"]
    marker = db.conn.execute("SELECT 1 FROM runtime_entities WHERE entity_type='freeze_marker'").fetchone()
    assert marker is not None


def test_external_git_freeze_rescue_failure_and_recovery_audit_unfreeze_gate(repo: Path, db: RuntimeDatabase) -> None:
    runtime, _, _ = watcher(db, repo, verify=False)
    runtime.sample(identity("bad"))
    assert runtime.sample(identity("bad")).status == "recovery-required"
    assert runtime.audit({"head": True}, approved=True, decision="accept").status == "recovery-required"
    runtime2, _, _ = watcher(db, repo, verify=True)
    runtime2.sample(identity("good"))
    assert runtime2.sample(identity("good")).status == "audit-required"
    assert runtime2.audit({"head": True, "index": True, "dirty": True},
                          approved=True, decision="accept-and-rebase-state").status == "observing"


def test_gui_absolute_git_and_ide_write_project_to_external_recovery_chain(repo: Path, db: RuntimeDatabase) -> None:
    runtime, _, _ = watcher(db, repo)
    runtime.sample(identity("ide"), source="external-write")
    state = runtime.sample(identity("ide"), source="external-write")
    assert state.status == "audit-required" and state.source == "external-write"
    assert state.rescue and state.rescue["reason"] == "external-write"


def test_break_glass_requires_confirmation_verified_global_rescue_and_post_audit(repo: Path, db: RuntimeDatabase) -> None:
    runtime, _, _ = watcher(db, repo)
    runtime.sample(identity("external"))
    runtime.sample(identity("external"))
    store = EnvelopeStore(db)
    break_glass = BreakGlassRuntime(runtime, store)
    expires = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    with pytest.raises(GitGuardError):
        break_glass.authorize(actor="admin", session_id="s", fencing_epoch=1, reason="repair",
                              argv=("git", "reset"), target_ref=None, expires_at=expires, confirmed=False)
    envelope = break_glass.authorize(actor="admin", session_id="s", fencing_epoch=1, reason="repair",
                                     argv=("git", "reset"), target_ref=None, expires_at=expires, confirmed=True)
    store.consume(envelope.envelope_id, repository=str(repo), session_id="s", fencing_epoch=1,
                  argv=("git", "reset"), target_ref=None)
    state = break_glass.complete(envelope.envelope_id, exit_code=0, after=identity("fixed"),
                                 audit_checks={"head": True, "index": True}, approved=True)
    assert state.status == "observing"


def test_break_glass_crash_or_argv_drift_stays_frozen_and_envelope_cannot_replay(repo: Path, db: RuntimeDatabase) -> None:
    runtime, _, _ = watcher(db, repo)
    runtime.sample(identity("external")); runtime.sample(identity("external"))
    store = EnvelopeStore(db)
    bg = BreakGlassRuntime(runtime, store)
    envelope = bg.authorize(actor="admin", session_id="s", fencing_epoch=1, reason="repair",
                            argv=("git", "reset"), target_ref=None,
                            expires_at=(datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(), confirmed=True)
    with pytest.raises(EnvelopeError):
        store.consume(envelope.envelope_id, repository=str(repo), session_id="s", fencing_epoch=1,
                      argv=("git", "clean"), target_ref=None)
    assert bg.complete(envelope.envelope_id, exit_code=1, after=identity("unknown"),
                       audit_checks={}, approved=False).status == "recovery-required"


def test_envelope_consume_and_ticket_activate_are_atomic_cas(repo: Path, db: RuntimeDatabase) -> None:
    expires = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    envelope = EnvelopeStore(db).issue(
        kind="internal", repository=str(repo), session_id="s", fencing_epoch=1,
        argv=("git", "update-ref"), target_ref=None, expires_at=expires, actor="daemon", reason="commit",
    )

    def consume_once(_value):
        worker = RuntimeDatabase(db.path).open()
        try:
            return EnvelopeStore(worker).consume(
                envelope.envelope_id, repository=str(repo), session_id="s", fencing_epoch=1,
                argv=("git", "update-ref"), target_ref=None,
            ).used
        except EnvelopeError:
            return False
        finally:
            worker.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(consume_once, range(2))) == [False, True]

    evidence = detect_worktree(repo)
    ticket = TicketStore(db).create(
        evidence, session={"session_id": "s", "fencing_epoch": 1, "binding": None},
        platform="shell", parent_pid=10, executable=sys.executable, token="token",
        ttl=timedelta(minutes=1),
    )

    def activate_once(_value):
        worker = RuntimeDatabase(db.path).open()
        try:
            return TicketStore(worker).activate(
                ticket.ticket_id, token="token", executable=sys.executable,
                parent_pid=10, fencing_epoch=1,
            ).activated
        except WorkspaceEnterError:
            return False
        finally:
            worker.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(activate_once, range(2))) == [False, True]


def test_expected_mutation_requires_consumed_live_matching_envelope(repo: Path, db: RuntimeDatabase) -> None:
    runtime, _, _ = watcher(db, repo)
    expires = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    store = EnvelopeStore(db)
    envelope = store.issue(kind="internal", repository=str(repo), session_id="s", fencing_epoch=1,
                           argv=("git", "update-ref"), target_ref=None, expires_at=expires,
                           actor="daemon", reason="commit")
    with pytest.raises(EnvelopeError):
        runtime.expect(envelope, identity("after"))
    consumed = store.consume(envelope.envelope_id, repository=str(repo), session_id="s", fencing_epoch=1,
                             argv=("git", "update-ref"), target_ref=None)
    runtime.expect(consumed, identity("after"))
    wrong = replace(consumed, repository=str(repo.parent))
    with pytest.raises(EnvelopeError):
        runtime.expect(wrong, identity("after2"))
    wrong_epoch = replace(consumed, envelope_id="other", fencing_epoch=2)
    with pytest.raises(EnvelopeError):
        runtime.expect(wrong_epoch, identity("after3"))


def test_expected_mutation_expiry_at_sample_falls_through_to_external_chain(repo: Path, db: RuntimeDatabase) -> None:
    current = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    runtime, frozen, _ = watcher(db, repo, clock=lambda: current[0])
    store = EnvelopeStore(db, clock=lambda: current[0])
    argv = ("git", "update-ref")
    envelope = store.issue(
        kind="internal", repository=str(repo), session_id="s", fencing_epoch=1, argv=argv,
        target_ref=None, expires_at=(current[0] + timedelta(seconds=1)).isoformat(),
        actor="daemon", reason="commit",
    )
    consumed = store.consume(envelope.envelope_id, repository=str(repo), session_id="s",
                             fencing_epoch=1, argv=argv, target_ref=None)
    runtime.expect(consumed, identity("after"))
    current[0] += timedelta(seconds=2)
    state = runtime.sample(identity("after"))
    assert state.status == "suspected-external" and state.baseline == identity("base")
    assert consumed.envelope_id not in state.expected and not frozen
    assert runtime.sample(identity("after")).status == "audit-required"


def test_expected_mutation_session_fencing_at_sample_falls_through_to_external_chain(
    repo: Path, db: RuntimeDatabase
) -> None:
    valid = [True]
    runtime, frozen, _ = watcher(
        db, repo, validator=lambda session_id, epoch: valid[0] and session_id == "s" and epoch == 1,
    )
    store = EnvelopeStore(db)
    argv = ("git", "update-ref")
    envelope = store.issue(
        kind="internal", repository=str(repo), session_id="s", fencing_epoch=1, argv=argv,
        target_ref=None, expires_at=(datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(),
        actor="daemon", reason="commit",
    )
    consumed = store.consume(envelope.envelope_id, repository=str(repo), session_id="s",
                             fencing_epoch=1, argv=argv, target_ref=None)
    runtime.expect(consumed, identity("after"))
    valid[0] = False
    state = runtime.sample(identity("after"))
    assert state.status == "suspected-external" and state.baseline == identity("base")
    assert consumed.envelope_id not in state.expected and not frozen
    assert runtime.sample(identity("after")).status == "audit-required"


def test_freeze_adapter_and_guard_state_share_atomic_transaction(repo: Path, db: RuntimeDatabase) -> None:
    def fail_freeze(_reason, _evidence, conn):
        conn.execute(
            "INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at) VALUES (?,?,?,?,?)",
            ("freeze_partial", "x", 1, "{}", datetime.now(timezone.utc).isoformat()),
        )
        raise RuntimeError("freeze failed")

    runtime = WatcherRuntime(
        db, repo, freeze=fail_freeze, rescue_create=lambda reason: {"reason": reason, "valid": True},
        rescue_verify=lambda record: True, session_validator=lambda _session, _epoch: True,
    )
    runtime.initialize(identity("base"))
    runtime.sample(identity("changed"))
    assert runtime.sample(identity("changed")).status == "recovery-required"
    assert db.conn.execute("SELECT 1 FROM runtime_entities WHERE entity_type='freeze_partial'").fetchone() is None


def test_break_glass_complete_rejects_internal_envelope_kind(repo: Path, db: RuntimeDatabase) -> None:
    runtime, _, _ = watcher(db, repo)
    runtime.sample(identity("external")); runtime.sample(identity("external"))
    store = EnvelopeStore(db)
    expires = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    envelope = store.issue(kind="internal", repository=str(repo), session_id="s", fencing_epoch=1,
                           argv=("git", "reset"), target_ref=None, expires_at=expires,
                           actor="daemon", reason="wrong kind")
    store.consume(envelope.envelope_id, repository=str(repo), session_id="s", fencing_epoch=1,
                  argv=("git", "reset"), target_ref=None)
    assert BreakGlassRuntime(runtime, store).complete(
        envelope.envelope_id, exit_code=0, after=identity("changed"),
        audit_checks={"head": True}, approved=True,
    ).status == "recovery-required"


def test_direct_module_imports() -> None:
    module_dir = Path(__file__).parents[1]
    result = subprocess.run([sys.executable, "-c", "import git_guard, workspace_enter"], cwd=module_dir,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    assert result.returncode == 0, result.stderr.decode()
