from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tools.trellis_workspace.commit_coordinator import AuthorizationAdapters, CommitCoordinator, CommitRequest
from tools.trellis_workspace.private_index import GitRepository
from tools.trellis_workspace.e2e.fixtures.repository_factory import ConvergenceOracle, RepositoryFactory, git
from tools.trellis_workspace.e2e.fixtures.fault_injector import FileBarrier, InjectedFault, e2e_receipt
from tools.trellis_workspace.checkpoint import CheckpointRuntime
from tools.trellis_workspace.db import RuntimeDatabase
from tools.trellis_workspace.ipc import IPCRequest
from tools.trellis_workspace.lease import LeaseRuntime
from tools.trellis_workspace.session import SessionRecord, TaskBinding
from tools.trellis_workspace.task_runtime import SessionTaskRuntime


REAL = Path(__file__).resolve().parents[3]


def auth() -> AuthorizationAdapters:
    return AuthorizationAdapters(
        lambda r: {"session_id": r.session_id, "task_id": r.task_id, "fencing_epoch": r.fencing_epoch,
                   "task_role": r.task_role, "parent_task_id": r.parent_task_id, "writable": True},
        lambda r: {"can_commit": True, "paths": r.paths, "lease_epochs": r.lease_epochs,
                   "dirty_hash": r.dirty_hash},
        lambda r: {"valid": True, "ref": r.checkpoint_ref, "object_id": r.checkpoint_object,
                   "task_id": r.task_id, "session_id": r.session_id, "fencing_epoch": r.fencing_epoch,
                   "dirty_hash": r.dirty_hash},
        lambda r: r.validation_digest,
    )


def request(root: Path, rid: str, path: str) -> CommitRequest:
    blob = GitRepository(root).blob_hash(path)
    return CommitRequest(rid, f"task-{rid}", f"session-{rid}", 1, "leaf", "parent", (path,),
                         {path: 1}, {path: blob}, "refs/trellis/checkpoints/cp", "c"*40,
                         "dirty", f"commit {rid}", "validation", "refs/heads/main", 3)


def test_two_sessions_commit_disjoint_paths_linearly_without_index_or_nontarget_leak(tmp_path):
    fixture = RepositoryFactory(tmp_path, REAL).create(1, tracked=3, untracked=2)
    baseline = fixture.baseline()
    paths = ["tracked/space name.txt", "tracked/unicode-路径.txt"]
    for path, value in zip(paths, ("a\n", "b\n")): (fixture.root/path).write_text(value, encoding="utf-8")
    db = fixture.open_db(); now = datetime.now(timezone.utc); sessions = SessionTaskRuntime(db)
    session_records = []
    for index in range(2):
        record = SessionRecord(f"session-{index}", "test", str(index), "u", f"token-{index}", 1, "active",
            now.isoformat(), now.isoformat(), binding=TaskBinding(f"task-{index}", "leaf", "parent"))
        session_records.append(record)
    with db.transaction() as conn:
        for record in session_records: sessions._save(conn, record)
    leases = LeaseRuntime(db, sessions, fixture.root)
    checkpoint_runtime = CheckpointRuntime(db, fixture.root)
    authority = []
    for index, (record, path) in enumerate(zip(session_records, paths)):
        response = json.loads(leases.dispatch(IPCRequest(f"lease-{index}", record.session_id, "lease.claim", 1,
            {"token": record.token, "blocking_flags": {"dirty": False, "pending_handoff": False,
             "pending_commit": False, "unknown": False}, "path": path, "task_id": record.binding.task_id,
             "mode": "private", "baseline_hash": "base"})))
        assert response["ok"]
        checkpoint = checkpoint_runtime.create(task_id=record.binding.task_id, session_id=record.session_id,
            fencing_epoch=1, reason="manual", checkpoint_id=f"cp-{index}", paths=(path,))
        authority.append((record, response["result"], checkpoint))
    db.close()
    barrier = FileBarrier(tmp_path/"barrier", "commit-race", timeout=15)
    workers = []
    for index, (path, auth_data) in enumerate(zip(paths, authority)):
        record, lease, checkpoint = auth_data
        payload = {"request_id": f"r{index}", "task_id": f"task-{index}", "session_id": f"session-{index}",
                   "epoch": 1, "path": path, "message": f"commit {index}", "worker": f"w{index}",
                   "token": record.token, "blocking_flags": {"dirty": False, "pending_handoff": False,
                   "pending_commit": False, "unknown": False}, "lease_epoch": lease["lease_epoch"],
                   "checkpoint_id": checkpoint.checkpoint_id, "checkpoint_ref": checkpoint.ref,
                   "checkpoint_object": checkpoint.object_id, "checkpoint_dirty_hash": checkpoint.dirty_hash,
                   "barrier": {"root": str(barrier.root), "id": barrier.barrier_id, "timeout": 15}}
        workers.append((fixture.spawn_worker("commit", payload, tmp_path/f"worker-{index}.jsonl"), f"w{index}"))
    barrier.wait_for([name for _, name in workers]); barrier.release()
    for process, _ in workers:
        stdout, stderr = process.communicate(timeout=30)
        assert process.returncode == 0, (stdout, stderr)
    events = [json.loads(line) for index in range(2) for line in (tmp_path/f"worker-{index}.jsonl").read_text().splitlines()]
    commits = {event["commit"] for event in events if event["event"] == "committed"}
    assert len(commits) == 2 and git(fixture.root, "rev-list", "--count", "HEAD") == "3"
    current = fixture.baseline()
    assert current.index_digest == baseline.index_digest and current.untracked == baseline.untracked
    assert current.tracked["tracked/nested/deep/file.txt"] == baseline.tracked["tracked/nested/deep/file.txt"]
    authority_events = [event for event in events if event["event"] == "authority-verified"]
    assert len(authority_events) == 2
    receipt = e2e_receipt("concurrent-commit", fixture, "policy-e2e", events)
    (tmp_path/"concurrent-commit.receipt.json").write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
    assert json.loads((tmp_path/"concurrent-commit.receipt.json").read_text())["kind"] == "concurrent-commit"


def test_file_barrier_timeout_and_abort_emit_ordered_json_evidence(tmp_path):
    timeout_evidence = tmp_path / "timeout.jsonl"
    timeout_barrier = FileBarrier(tmp_path / "timeout-barrier", "timeout", timeout=0.05)
    with pytest.raises(InjectedFault, match="barrier-timeout"):
        timeout_barrier.arrive("worker-timeout", 4, timeout_evidence)
    timeout_events = [json.loads(line) for line in timeout_evidence.read_text().splitlines()]
    assert [(event["event"], event["sequence"]) for event in timeout_events] == [("arrived", 4), ("timeout", 5)]
    assert (timeout_barrier.root / "timeout.worker-timeout.timeout").exists()

    abort_evidence = tmp_path / "abort.jsonl"; abort_barrier = FileBarrier(tmp_path / "abort-barrier", "abort")
    abort_barrier.abort()
    with pytest.raises(InjectedFault, match="barrier-abort"):
        abort_barrier.arrive("worker-abort", 7, abort_evidence)
    abort_events = [json.loads(line) for line in abort_evidence.read_text().splitlines()]
    assert [(event["event"], event["sequence"]) for event in abort_events] == [("arrived", 7), ("aborted", 8)]


def test_same_path_second_writer_and_old_epoch_are_rejected(tmp_path):
    fixture = RepositoryFactory(tmp_path, REAL).create(11, tracked=1, untracked=0)
    db = fixture.open_db(); now = datetime.now(timezone.utc)
    sessions = SessionTaskRuntime(db)
    records = [SessionRecord(f"s{i}", "test", str(i), "u", f"token-{i}", 1, "active", now.isoformat(),
              now.isoformat(), binding=TaskBinding(f"leaf-{i}", "leaf", "parent")) for i in range(2)]
    with db.transaction() as conn:
        for record in records: sessions._save(conn, record)
    leases = LeaseRuntime(db, sessions, fixture.root)
    clear = {"dirty": False, "pending_handoff": False, "pending_commit": False, "unknown": False}
    def claim(record, rid, epoch=1):
        return json.loads(leases.dispatch(IPCRequest(rid, record.session_id, "lease.claim", epoch,
            {"token": record.token, "blocking_flags": clear, "path": "tracked/space name.txt",
             "task_id": record.binding.task_id, "mode": "private", "baseline_hash": "base"})))
    assert claim(records[0], "first")["ok"]
    second = claim(records[1], "second")
    stale = claim(records[0], "stale", epoch=0)
    assert not second["ok"] and second["error"]["code"] == "LeaseConflictError"
    assert not stale["ok"] and stale["error"]["code"] == "FENCED"
    lease = leases.get("tracked/space name.txt")
    assert (lease.owner_session, lease.fencing_epoch) == ("s0", 1)
    db.close()


def test_cas_barrier_preserves_winner_and_rebuilds_or_safely_exhausts_loser(tmp_path):
    fixture = RepositoryFactory(tmp_path, REAL).create(2, tracked=2, untracked=0)
    (fixture.root/"tracked/t-0000.txt").write_text("changed\n", encoding="utf-8")
    db = fixture.open_db(); fired = []
    def race(req, attempt, old, _commit):
        if not fired:
            fired.append(True)
            tree = git(fixture.root, "show", "-s", "--format=%T", old)
            result = __import__("subprocess").run(["git", "commit-tree", tree, "-p", old], cwd=fixture.root,
                                                   input="winner\n", text=True, capture_output=True, check=True)
            winner = result.stdout.strip()
            git(fixture.root, "update-ref", "refs/heads/main", winner, old)
    try:
        receipt = CommitCoordinator(db, fixture.root, auth(), before_cas=race).submit(
            request(fixture.root, "race", "tracked/t-0000.txt"))
        assert git(fixture.root, "rev-parse", "HEAD") == receipt.commit
        assert receipt.attempt_count >= 2
        evidence = {"winner": receipt.commit, "attempt_count": receipt.attempt_count,
                    "head": git(fixture.root, "rev-parse", "HEAD")}
        harness_receipt = e2e_receipt("cas-race", fixture, "policy-e2e", evidence)
        (tmp_path/"cas-race.receipt.json").write_text(json.dumps(harness_receipt, sort_keys=True), encoding="utf-8")
        assert json.loads((tmp_path/"cas-race.receipt.json").read_text())["kind"] == "cas-race"
    finally: db.close()


def test_500_tracked_300_untracked_checkpoint_commit_and_recovery_preserve_all_hashes(tmp_path):
    fixture = RepositoryFactory(tmp_path, REAL).create(3)
    before = fixture.baseline()
    assert len(before.tracked) == 500 and len(before.untracked) == 300
    target = "tracked/space name.txt"; (fixture.root/target).write_text("changed large corpus\n", encoding="utf-8")
    db = fixture.open_db()
    checkpoint = CheckpointRuntime(db, fixture.root).create(task_id="task-large", session_id="session-large",
        fencing_epoch=1, reason="manual", paths=(target,))
    receipt = CommitCoordinator(db, fixture.root, auth()).submit(request(fixture.root, "large", target))
    assert receipt.commit == git(fixture.root, "rev-parse", "HEAD")
    db.close()
    reopened = fixture.open_db()
    verified = CheckpointRuntime(reopened, fixture.root).verify(checkpoint)
    assert verified.valid
    after = fixture.baseline()
    assert len(after.tracked) == 500 and len(after.untracked) == 300
    assert after.untracked == before.untracked and after.index_digest == before.index_digest and after.stash == before.stash
    for path, digest in before.tracked.items():
        if path != target: assert after.tracked[path] == digest
    assert "tracked/unicode-路径.txt" in after.tracked and "untracked/unicode-文件.txt" in after.untracked
    reopened.close()
