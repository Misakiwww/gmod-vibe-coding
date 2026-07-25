from __future__ import annotations

import hashlib
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from tools.trellis_workspace.commit_coordinator import (
    AuthorizationAdapters,
    AuthorizationError,
    CasRetryExhausted,
    CommitCoordinator,
    CommitRequest,
    RecoveryRequired,
    RequestConflictError,
)
from tools.trellis_workspace.db import RuntimeDatabase, canonical_json
from tools.trellis_workspace.private_index import GitRepository


def git(repo: Path, *args: str, input_data: bytes | None = None, check: bool = True) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, input=input_data, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, check=False,
    )
    if check and result.returncode:
        raise AssertionError(result.stderr.decode("utf-8", "replace"))
    return result.stdout.decode("utf-8", "surrogateescape").strip()


def write(repo: Path, path: str, data: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(data, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Tests")
    git(root, "config", "user.email", "tests@example.invalid")
    write(root, "base.txt", "base\n")
    write(root, "delete.txt", "delete\n")
    write(root, "rename-old.txt", "rename\n")
    git(root, "add", "base.txt", "delete.txt", "rename-old.txt")
    git(root, "commit", "-m", "base")
    return root


@pytest.fixture
def db(tmp_path: Path) -> RuntimeDatabase:
    value = RuntimeDatabase(tmp_path / "workspace.db").open()
    value.migrate()
    try:
        yield value
    finally:
        value.close()


class Auth:
    def __init__(self) -> None:
        self.valid = True
        self.calls = 0
        self.invalidate_on: int | None = None

    def session(self, request: CommitRequest) -> dict[str, object]:
        self.calls += 1
        writable = self.valid and self.calls != self.invalidate_on
        return {
            "session_id": request.session_id, "task_id": request.task_id,
            "fencing_epoch": request.fencing_epoch, "task_role": request.task_role,
            "parent_task_id": request.parent_task_id, "writable": writable,
        }

    @staticmethod
    def ownership(request: CommitRequest) -> dict[str, object]:
        return {
            "can_commit": True, "paths": request.paths,
            "lease_epochs": request.lease_epochs, "dirty_hash": request.dirty_hash,
        }

    @staticmethod
    def checkpoint(request: CommitRequest) -> dict[str, object]:
        return {
            "valid": True, "ref": request.checkpoint_ref, "object_id": request.checkpoint_object,
            "task_id": request.task_id, "session_id": request.session_id,
            "fencing_epoch": request.fencing_epoch, "dirty_hash": request.dirty_hash,
        }

    @staticmethod
    def validation(request: CommitRequest) -> str:
        return request.validation_digest

    def adapters(self) -> AuthorizationAdapters:
        return AuthorizationAdapters(self.session, self.ownership, self.checkpoint, self.validation)


def request(repo: Path, request_id: str, paths: tuple[str, ...], **changes: object) -> CommitRequest:
    paths = tuple(sorted(paths))
    hashes = {path: GitRepository(repo).blob_hash(path) for path in paths}
    values: dict[str, object] = {
        "request_id": request_id, "task_id": f"task-{request_id}", "session_id": "session-1",
        "fencing_epoch": 7, "task_role": "leaf", "parent_task_id": "parent",
        "paths": paths, "lease_epochs": {path: 3 for path in paths}, "input_hashes": hashes,
        "checkpoint_ref": "refs/trellis/checkpoints/cp", "checkpoint_object": "a" * 40,
        "dirty_hash": "dirty-1", "message": f"commit {request_id}",
        "validation_digest": "validation-1", "branch_ref": "refs/heads/main", "max_retries": 3,
    }
    values.update(changes)
    return CommitRequest(**values)  # type: ignore[arg-type]


def tree_paths(repo: Path, commit: str) -> set[str]:
    raw = git(repo, "ls-tree", "-r", "--name-only", "-z", commit)
    return {item for item in raw.split("\0") if item}


def default_identity(repo: Path, targets: tuple[str, ...]) -> tuple[str, str | None, str, str]:
    adapter = GitRepository(repo)
    identity = adapter.identity(targets)
    return identity.default_index_hash, identity.stash_oid, identity.non_target_hash, identity.head_ref or ""


def winner(repo: Path, old: str, label: str) -> str:
    tree = git(repo, "show", "-s", "--format=%T", old)
    commit = git(repo, "commit-tree", tree, "-p", old, input_data=f"winner {label}\n".encode())
    git(repo, "update-ref", "refs/heads/main", commit, old)
    return commit


def test_private_index_preserves_default_git_identity_and_handles_path_kinds(repo: Path, db: RuntimeDatabase) -> None:
    write(repo, "staged-only.txt", "other staged\n")
    git(repo, "add", "staged-only.txt")
    write(repo, "non-target.txt", "dirty other\n")
    (repo / "delete.txt").unlink()
    (repo / "rename-old.txt").rename(repo / "renamed.txt")
    write(repo, "untracked.txt", "new\n")
    paths = ("delete.txt", "rename-old.txt", "renamed.txt", "untracked.txt")
    old_head = git(repo, "rev-parse", "HEAD")
    before = default_identity(repo, paths)
    receipt = CommitCoordinator(db, repo, Auth().adapters()).submit(request(repo, "kinds", paths))
    after = default_identity(repo, paths)
    assert before == after
    assert tree_paths(repo, receipt.commit) == {"base.txt", "renamed.txt", "untracked.txt"}
    assert git(repo, "diff", "--cached", "--name-only", old_head) == "staged-only.txt"


def test_parallel_requests_build_disjoint_latest_head_trees(repo: Path, db: RuntimeDatabase) -> None:
    write(repo, "a.txt", "a\n")
    write(repo, "b.txt", "b\n")
    requests = [request(repo, "a", ("a.txt",)), request(repo, "b", ("b.txt",))]

    def submit(value: CommitRequest):
        worker_db = RuntimeDatabase(db.path).open()
        try:
            return CommitCoordinator(worker_db, repo, Auth().adapters()).submit(value)
        finally:
            worker_db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(submit, requests))
    final_paths = tree_paths(repo, git(repo, "rev-parse", "refs/heads/main"))
    assert final_paths == {"base.txt", "delete.txt", "rename-old.txt", "a.txt", "b.txt"}
    assert {receipt.request_id for receipt in receipts} == {"a", "b"}
    assert all("a.txt" not in receipt.paths or "b.txt" not in receipt.paths for receipt in receipts)


def test_request_idempotency_and_payload_conflict(repo: Path, db: RuntimeDatabase) -> None:
    write(repo, "one.txt", "one\n")
    coordinator = CommitCoordinator(db, repo, Auth().adapters())
    original = request(repo, "same", ("one.txt",))
    first = coordinator.submit(original)
    assert coordinator.submit(original) == first
    with pytest.raises(RequestConflictError):
        coordinator.submit(replace(original, message="changed"))


def test_cas_retry_rebuilds_latest_head(repo: Path, db: RuntimeDatabase) -> None:
    write(repo, "ours.txt", "ours\n")
    winners: list[str] = []

    def race(_request: CommitRequest, attempt: int, old: str, _commit: str) -> None:
        if attempt == 1:
            winners.append(winner(repo, old, "first"))

    receipt = CommitCoordinator(db, repo, Auth().adapters(), before_cas=race).submit(
        request(repo, "retry", ("ours.txt",))
    )
    assert receipt.attempt_count == 2
    assert git(repo, "show", "-s", "--format=%P", receipt.commit) == winners[0]
    assert "ours.txt" in tree_paths(repo, receipt.commit)


def test_cas_retry_exhaustion_preserves_winner_head(repo: Path, db: RuntimeDatabase) -> None:
    write(repo, "ours.txt", "ours\n")
    winners: list[str] = []

    def race(_request: CommitRequest, attempt: int, old: str, _commit: str) -> None:
        winners.append(winner(repo, old, str(attempt)))

    coordinator = CommitCoordinator(db, repo, Auth().adapters(), before_cas=race)
    with pytest.raises(CasRetryExhausted):
        coordinator.submit(request(repo, "exhaust", ("ours.txt",), max_retries=2))
    assert git(repo, "rev-parse", "refs/heads/main") == winners[-1]
    assert len(winners) == 3


def test_pre_cas_revalidation_rejects_fenced_or_changed_inputs(repo: Path, db: RuntimeDatabase) -> None:
    write(repo, "ours.txt", "ours\n")
    auth = Auth()
    auth.invalidate_on = 2
    before = git(repo, "rev-parse", "refs/heads/main")
    with pytest.raises(AuthorizationError):
        CommitCoordinator(db, repo, auth.adapters()).submit(request(repo, "fenced", ("ours.txt",)))
    assert git(repo, "rev-parse", "refs/heads/main") == before


def test_ref_updated_receipt_missing_rebuilds_once(repo: Path, db: RuntimeDatabase) -> None:
    write(repo, "ours.txt", "ours\n")
    crashed = False

    def crash(_request: CommitRequest, _commit: str) -> None:
        nonlocal crashed
        if not crashed:
            crashed = True
            raise RuntimeError("simulated crash")

    coordinator = CommitCoordinator(db, repo, Auth().adapters(), after_cas=crash)
    req = request(repo, "recover", ("ours.txt",))
    with pytest.raises(RuntimeError, match="simulated crash"):
        coordinator.submit(req)
    head = git(repo, "rev-parse", "refs/heads/main")
    receipt = coordinator.submit(req)
    assert receipt.commit == head
    assert coordinator.receipts.verify(receipt) == receipt
    assert coordinator.submit(req) == receipt


def test_receipt_file_only_crash_rebuilds_identical_content(repo: Path, db: RuntimeDatabase) -> None:
    write(repo, "ours.txt", "ours\n")
    coordinator = CommitCoordinator(db, repo, Auth().adapters())
    req = request(repo, "file-only", ("ours.txt",))
    original = coordinator.receipts.create_once
    crashed = False

    def crash_after_file(receipt):
        nonlocal crashed
        if not crashed:
            crashed = True
            target = coordinator.receipts.path_for(receipt.request_id)
            coordinator.receipts.directory.mkdir(parents=True, exist_ok=True)
            target.write_bytes((canonical_json(receipt.as_mapping()) + "\n").encode("utf-8"))
            raise RuntimeError("simulated file-only receipt crash")
        return original(receipt)

    coordinator.receipts.create_once = crash_after_file  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="file-only"):
        coordinator.submit(req)
    receipt = coordinator.submit(req)
    assert coordinator.receipts.verify(receipt) == receipt


def test_ref_or_receipt_mismatch_enters_recovery_required_without_second_update(repo: Path, db: RuntimeDatabase) -> None:
    write(repo, "ours.txt", "ours\n")
    coordinator = CommitCoordinator(
        db, repo, Auth().adapters(), after_cas=lambda *_: (_ for _ in ()).throw(RuntimeError("crash"))
    )
    req = request(repo, "mismatch", ("ours.txt",))
    with pytest.raises(RuntimeError):
        coordinator.submit(req)
    committed = git(repo, "rev-parse", "refs/heads/main")
    external = winner(repo, committed, "external")
    with pytest.raises(RecoveryRequired):
        coordinator.submit(req)
    assert git(repo, "rev-parse", "refs/heads/main") == external


def test_receipt_tamper_is_detected(repo: Path, db: RuntimeDatabase) -> None:
    write(repo, "ours.txt", "ours\n")
    coordinator = CommitCoordinator(db, repo, Auth().adapters())
    req = request(repo, "tamper", ("ours.txt",))
    receipt = coordinator.submit(req)
    coordinator.receipts.path_for(req.request_id).write_text("{}\n", encoding="utf-8")
    with pytest.raises(Exception, match="receipt"):
        coordinator.submit(req)
    assert git(repo, "rev-parse", "refs/heads/main") == receipt.commit


def test_max_retries_range_and_direct_import(repo: Path) -> None:
    write(repo, "ours.txt", "ours\n")
    with pytest.raises(ValueError, match="0..10"):
        request(repo, "range", ("ours.txt",), max_retries=11)
    with pytest.raises(ValueError, match="request_id"):
        request(repo, "../unsafe", ("ours.txt",))
    with pytest.raises(ValueError, match="branch_ref"):
        request(repo, "bad-ref", ("ours.txt",), branch_ref="HEAD")
    coordinator = CommitCoordinator(RuntimeDatabase(repo / "runtime.db").open(), repo, Auth().adapters())
    try:
        with pytest.raises(ValueError, match="check-ref-format"):
            coordinator.submit(request(repo, "bad-format", ("ours.txt",), branch_ref="refs/heads/bad..name"))
    finally:
        coordinator.db.close()
    module_dir = Path(__file__).parents[1]
    result = subprocess.run(
        [sys.executable, "-c", "import private_index, receipt, commit_coordinator"],
        cwd=module_dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    assert result.returncode == 0, result.stderr.decode()
