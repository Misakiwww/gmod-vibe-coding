from __future__ import annotations

import hashlib
import subprocess
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools.trellis_workspace.checkpoint import CheckpointRuntime
from tools.trellis_workspace.db import RuntimeDatabase
from tools.trellis_workspace.gc import CheckpointGC, GCError
from tools.trellis_workspace.rescue import RESCUE_REASONS, RescueRuntime, RestoreError


def git(root: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=root, text=True, encoding="utf-8",
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if check and result.returncode:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


def identity(root: Path) -> tuple[str, str, str]:
    index = root / git(root, "rev-parse", "--git-path", "index")
    return hashlib.sha256(index.read_bytes()).hexdigest(), git(root, "rev-parse", "HEAD"), git(root, "rev-parse", "refs/stash", check=False)


@pytest.fixture
def repo(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "user.name", "Checkpoint Test")
    (root / "base.txt").write_text("base\n", encoding="utf-8")
    (root / "delete.txt").write_text("delete\n", encoding="utf-8")
    (root / "old.txt").write_text("rename\n", encoding="utf-8")
    git(root, "add", "--", "base.txt", "delete.txt", "old.txt")
    git(root, "commit", "-m", "base")
    (root / "base.txt").write_text("stash source\n", encoding="utf-8")
    git(root, "stash", "push", "-m", "existing")
    db = RuntimeDatabase(tmp_path / "runtime.db").open()
    db.migrate()
    runtime = CheckpointRuntime(db, root)
    yield root, db, runtime
    db.close()


def test_large_checkpoint_manifest_verify_and_git_identity(repo) -> None:
    root, _, runtime = repo
    for index in range(500):
        path = root / "tracked" / f"t-{index:03}.txt"
        path.parent.mkdir(exist_ok=True)
        path.write_text(str(index), encoding="utf-8")
    git(root, "add", "--", "tracked")
    git(root, "commit", "-m", "tracked corpus")
    for index in range(300):
        path = root / "untracked" / f"u-{index:03}.txt"
        path.parent.mkdir(exist_ok=True)
        path.write_text(str(index), encoding="utf-8")
    (root / "base.txt").write_text("modified\n", encoding="utf-8")
    (root / "sp ace-雪.txt").write_text("special", encoding="utf-8")
    (root / "old.txt").rename(root / "renamed.txt")
    (root / "delete.txt").unlink()
    (root / "staged.txt").write_text("index", encoding="utf-8")
    git(root, "add", "--", "staged.txt")
    (root / "staged.txt").write_text("worktree", encoding="utf-8")
    before = identity(root)
    record = runtime.create(task_id="leaf", session_id="s1", fencing_epoch=1, reason="manual")
    report = runtime.verify(record)
    assert report.valid and identity(root) == before
    assert len(report.manifest["files"]) >= 804
    assert {item["status"] for item in report.manifest["files"]} >= {"added", "deleted", "modified", "clean"}
    assert {tuple(item.values()) for item in report.manifest["renames"]} >= {("old.txt", "renamed.txt")}
    assert runtime.list(task_id="leaf", session_id="s1", reason="manual") == (record,)
    alias = "refs/trellis/checkpoints/alias"
    git(root, "update-ref", alias, record.object_id)
    assert runtime.reconcile_refs() == ()
    git(root, "update-ref", "-d", alias)
    tampered = runtime.create(task_id="leaf", session_id="s1", fencing_epoch=1, reason="identity")
    assert not runtime.verify(replace(tampered, reason="changed")).valid
    git(root, "update-ref", record.ref, record.head)
    invalid = runtime.verify(record)
    assert not invalid.valid and invalid.state == "invalid" and identity(root) == before


def test_restore_preview_rescue_partial_apply_resume_and_rollback(repo) -> None:
    root, _, runtime = repo
    (root / "a.txt").write_text("one", encoding="utf-8")
    (root / "b.txt").write_text("two", encoding="utf-8")
    checkpoint = runtime.create(task_id="leaf", session_id="s1", fencing_epoch=1, reason="handoff")
    (root / "a.txt").write_text("changed", encoding="utf-8")
    (root / "b.txt").unlink()
    rescue = RescueRuntime(runtime)
    plan = rescue.preview(checkpoint, allowed_paths={"a.txt", "b.txt"})
    assert {(entry.path, entry.action) for entry in plan.entries} == {("a.txt", "update"), ("b.txt", "create")}
    (root / "a.txt").write_text("stale", encoding="utf-8")
    with pytest.raises(RestoreError, match="changed|stale"):
        rescue.execute(plan, task_id="leaf", session_id="s1", fencing_epoch=1, confirmed=True)
    (root / "a.txt").write_text("changed", encoding="utf-8")
    plan = rescue.preview(checkpoint, allowed_paths={"a.txt", "b.txt"})
    with pytest.raises(RestoreError):
        rescue.execute(plan, task_id="leaf", session_id="s1", fencing_epoch=1)
    journal = rescue.execute(plan, task_id="leaf", session_id="s1", fencing_epoch=1, confirmed=True,
                             failure_injector=lambda index, _path: (_ for _ in ()).throw(OSError("stop")) if index == 1 else None)
    assert journal.state == "recovery-required" and len(journal.applied) == 1 and len(journal.pending) == 1
    assert runtime.get(journal.rescue_checkpoint_id).manual_only
    completed = rescue.resume(journal.journal_id)
    assert completed.state == "applied" and not completed.pending
    assert (root / "a.txt").read_text() == "one" and (root / "b.txt").read_text() == "two"
    rolled_back = rescue.rollback(journal.journal_id, task_id="leaf", session_id="s1", fencing_epoch=1, confirmed=True)
    assert rolled_back.state == "applied" and (root / "a.txt").read_text() == "changed" and not (root / "b.txt").exists()


def test_rescue_reasons_and_scope_fail_closed(repo) -> None:
    root, _, runtime = repo
    rescue = RescueRuntime(runtime)
    expected = {"kill", "interruption", "external-reset", "external-clean", "handoff", "update", "restore-before-restore"}
    assert expected <= RESCUE_REASONS
    record = rescue.create(task_id="leaf", session_id="s1", fencing_epoch=1, reason="break-glass")
    (root / "base.txt").write_text("changed", encoding="utf-8")
    plan = rescue.preview(record, allowed_paths={"not-base.txt"})
    assert plan.conflicts
    with pytest.raises(RestoreError, match="scope"):
        rescue.execute(plan, task_id="leaf", session_id="s1", fencing_epoch=1, confirmed=True)


def test_gc_requires_protection_and_replays_ref_first_entity_second(repo) -> None:
    root, db, runtime = repo
    past_runtime = CheckpointRuntime(db, root, clock=lambda: datetime.now(timezone.utc) - timedelta(days=60))
    old = past_runtime.create(task_id="done", session_id="s1", fencing_epoch=1, reason="ordinary")
    manual = past_runtime.create(task_id="done", session_id="s1", fencing_epoch=1, reason="update", kind="rescue")
    gc = CheckpointGC(runtime, retention=timedelta(days=30), per_task=0)
    plan = gc.mark({"done": "archived"})
    assert plan.candidates == (old.checkpoint_id,)
    assert next(item for item in plan.decisions if item.checkpoint_id == manual.checkpoint_id).action == "protect"
    with pytest.raises(GCError):
        gc.sweep(plan, task_id="gc", session_id="s1", fencing_epoch=1)
    with pytest.raises(GCError, match="stale|protected"):
        gc.sweep(plan, task_id="gc", session_id="s1", fencing_epoch=1,
                 task_states={"done": "in_progress"}, confirmed=True)
    assert gc.release_manual(manual.checkpoint_id, confirmed=True).released
    journal = gc.sweep(plan, task_id="gc", session_id="s1", fencing_epoch=1,
                       task_states={"done": "archived"}, confirmed=True,
                       failure_injector=lambda _index, phase: (_ for _ in ()).throw(OSError("after ref")) if phase == "after-ref" else None)
    assert journal.state == "recovery-required" and runtime.git.ref(old.ref) is None
    assert runtime.get(old.checkpoint_id).state == "active"
    completed = gc.resume(journal.journal_id, task_states={"done": "archived"})
    assert completed.state == "completed" and runtime.get(old.checkpoint_id).state == "swept"
    protection = runtime.get(completed.protection_checkpoint_id)
    assert protection.protection and protection.manual_only and runtime.verify(protection).valid
    with pytest.raises(GCError, match="cannot be released"):
        gc.release_manual(protection.checkpoint_id, confirmed=True)
