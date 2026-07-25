from __future__ import annotations

import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.trellis_workspace.db import RuntimeDatabase
from tools.trellis_workspace.private_index import GitRepository
from tools.trellis_workspace.local_forks import (
    ForkResolution,
    LocalForkEntry,
    LocalForkError,
    TOMBSTONE_HASH,
    assess_entry,
    classify_hashes,
    hash_bytes,
)
from tools.trellis_workspace.update_transaction import (
    MaterializationResult,
    UpdateBlocked,
    UpdateConflict,
    UpdateRequest,
    UpdateTransaction,
    ValidationResult,
)


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)
    if result.returncode:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


@pytest.fixture
def env(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Tests")
    git(root, "config", "user.email", "tests@example.invalid")
    (root / "managed.txt").write_text("base\n", encoding="utf-8")
    git(root, "add", "managed.txt")
    git(root, "commit", "-m", "base")
    db = RuntimeDatabase(tmp_path / "workspace.db").open()
    db.migrate()
    try:
        yield root, db
    finally:
        db.close()


def entry(root: Path, **changes) -> LocalForkEntry:
    baseline = hash_bytes((root / "managed.txt").read_bytes())
    values = dict(path="managed.txt", upstream_source="trellis", upstream_version="0.6.3",
                  baseline_hash=baseline, local_hash=baseline, intent="managed", owner="harness")
    values.update(changes)
    return LocalForkEntry(**values)


def request(root: Path, fork: LocalForkEntry | None = None, update_id: str = "update-1") -> UpdateRequest:
    return UpdateRequest(update_id, "task-update", "parent", "session", 3, "0.6.4",
                         "refs/heads/main", (fork or entry(root),), "trellis update")


@dataclass
class FakeCheckpointRecord:
    checkpoint_id: str
    object_id: str = "c" * 40
    ref: str = "refs/trellis/checkpoints/update"
    task_id: str = "task-update"
    session_id: str = "session"
    fencing_epoch: int = 3
    dirty_hash: str = "dirty"
    reason: str = "update"
    protection: bool = True
    manual_only: bool = True

    def as_mapping(self):
        return dict(self.__dict__)


class FakeCheckpoints:
    def __init__(self):
        self.calls = 0
        self.valid = True
        self.records = {}

    def create(self, **kwargs):
        self.calls += 1
        record = FakeCheckpointRecord(kwargs["checkpoint_id"])
        self.records[record.checkpoint_id] = record
        return record

    def verify(self, value):
        record = self.records[value] if isinstance(value, str) else value
        return SimpleNamespace(valid=self.valid, record=record,
                               manifest={"files": [{"path": "managed.txt"}]})

    @staticmethod
    def manifest(_value):
        return {"files": [{"path": "managed.txt"}]}


class FakeCoordinator:
    def __init__(self, root: Path):
        self.calls = 0
        self.receipts = self
        self.git = GitRepository(root)
        self.values = {}

    def submit(self, value):
        self.calls += 1
        head = self.git.ref(value.branch_ref)
        receipt = SimpleNamespace(
            request_id=value.request_id, request_hash=value.request_hash,
            task_id=value.task_id, session_id=value.session_id, fencing_epoch=value.fencing_epoch,
            parent_task_id=value.parent_task_id, paths=value.paths, input_hashes=value.input_hashes,
            checkpoint_ref=value.checkpoint_ref, checkpoint_object=value.checkpoint_object,
            validation_digest=value.validation_digest, branch_ref=value.branch_ref,
            commit=head, new_head=head,
            as_mapping=lambda: {
                "request_id": value.request_id, "request_hash": value.request_hash,
                "task_id": value.task_id, "session_id": value.session_id,
                "fencing_epoch": value.fencing_epoch, "parent_task_id": value.parent_task_id,
                "paths": list(value.paths), "input_hashes": value.input_hashes,
                "checkpoint_ref": value.checkpoint_ref, "checkpoint_object": value.checkpoint_object,
                "validation_digest": value.validation_digest, "branch_ref": value.branch_ref,
                "commit": head, "new_head": head,
            },
        )
        self.values[value.request_id] = receipt
        return receipt

    def verify(self, value):
        return self.values[value] if isinstance(value, str) else value

    @staticmethod
    def digest(value):
        return hash_bytes(str(sorted(value.as_mapping().items())).encode())


def build(env, *, upstream=None, materializer=None, validator=None):
    root, db = env
    checkpoints, coordinator = FakeCheckpoints(), FakeCoordinator(root)
    def default_materializer(_request, _local):
        candidate = _local["managed.txt"] if upstream is None else upstream
        before = tuple(sorted(path.relative_to(root).as_posix() for path in root.rglob("*")
                              if path.name.endswith(".new") or ".backup-" in path.name))
        candidate_bytes = (root / "managed.txt").read_bytes() if upstream is None else b"upstream\n"
        (root / "managed.txt.new").write_bytes(candidate_bytes)
        after = tuple(sorted(set(before) | {"managed.txt.new"}))
        return MaterializationResult({"managed.txt": candidate}, before, after, output_digest="m")

    def default_validator(_request, assessments):
        hashes = {item.entry.path: item.result_hash for item in assessments}
        return ValidationResult(True, ({"command": "verify", "exit_code": 0},), hashes)

    def factory(update, state, validation):
        from tools.trellis_workspace.commit_coordinator import CommitRequest
        checkpoint = state.checkpoint
        return CommitRequest(
            request_id=f"commit-{update.update_id}", task_id=update.task_id,
            session_id=update.session_id, fencing_epoch=update.fencing_epoch,
            task_role="leaf", parent_task_id=update.parent_task_id,
            paths=("managed.txt",), lease_epochs={"managed.txt": 1},
            input_hashes={"managed.txt": GitRepository(root).blob_hash("managed.txt")}, checkpoint_ref=checkpoint["ref"],
            checkpoint_object=checkpoint["object_id"], dirty_hash=checkpoint["dirty_hash"],
            message=update.message, validation_digest=validation.digest,
            branch_ref=update.branch_ref,
        )

    runtime = UpdateTransaction(db, root, checkpoints, coordinator,
                                materializer or default_materializer,
                                validator or default_validator, factory)
    return runtime, checkpoints, coordinator


def test_hash_classification_matrix_and_allowed_divergence(env) -> None:
    base, local, upstream = "b", "l", "u"
    assert classify_hashes(base, base, base) == "clean"
    assert classify_hashes(base, local, base) == "local-changed"
    assert classify_hashes(base, base, upstream) == "upstream-changed"
    assert classify_hashes(base, local, upstream) == "both-changed"
    assert classify_hashes(base, local, local) == "both-changed"
    assert TOMBSTONE_HASH
    fork = entry(env[0], intent="intentional-divergence", allowed_divergence=True)
    assessed = assess_entry(fork, local_hash="local", upstream_hash=fork.baseline_hash)
    assert assessed.resolved and assessed.result_hash == "local"
    assert assess_entry(fork, local_hash=fork.baseline_hash,
                        upstream_hash=fork.baseline_hash).resolved
    assert assess_entry(fork, local_hash=fork.baseline_hash,
                        upstream_hash="upstream").resolved
    resolution = ForkResolution(fork.path, fork.baseline_hash, "local", "upstream",
                                "result", "human", "merge", "now")
    assert assess_entry(fork, local_hash="local", upstream_hash="upstream",
                        resolution=resolution).resolved
    with pytest.raises(LocalForkError):
        LocalForkEntry(**{**fork.as_mapping(), "intent": "managed"})


def test_resolution_is_manual_and_stale_when_any_input_changes(env) -> None:
    fork = entry(env[0])
    assessment = assess_entry(fork, local_hash="local", upstream_hash="upstream")
    assert assessment.classification == "both-changed" and not assessment.resolved
    stale = ForkResolution(fork.path, fork.baseline_hash, "old", "upstream", "result", "human", "merge", "now")
    assessed = assess_entry(fork, local_hash="local", upstream_hash="upstream", resolution=stale)
    assert "stale" in assessed.blockers[0]


def test_update_checkpoint_must_verify_before_materialize(env) -> None:
    calls = []
    runtime, checkpoints, _ = build(env, materializer=lambda *_: calls.append(True))
    checkpoints.valid = False
    with pytest.raises(UpdateBlocked):
        runtime.run(request(env[0]))
    assert calls == []


def test_checkpoint_identity_mismatch_blocks_materialize(env) -> None:
    calls = []
    runtime, checkpoints, _ = build(env, materializer=lambda *_: calls.append(True))
    original = checkpoints.create
    checkpoints.create = lambda **kwargs: replace(original(**kwargs), reason="other")
    with pytest.raises(UpdateBlocked, match="checkpoint"):
        runtime.run(request(env[0]))
    assert calls == []


def test_sidecars_are_inventory_protected_and_never_deleted_or_merged(env) -> None:
    with pytest.raises(UpdateBlocked):
        MaterializationResult({"managed.txt": "u"}, ("old.new",), ())
    result = MaterializationResult({"managed.txt": "u"}, ("old.new",), ("old.new", "new.backup-x"))
    assert result.sidecars_after == ("new.backup-x", "old.new")


def test_request_replay_mutex_and_payload_conflict(env) -> None:
    runtime, checkpoints, _ = build(env)
    req = request(env[0])
    assert runtime.run(req).status == "converged"
    assert runtime.run(req).status == "converged"
    assert checkpoints.calls == 1
    changed = UpdateRequest(**{**req.as_mapping(), "entries": req.entries, "message": "different"})
    with pytest.raises(UpdateConflict):
        runtime.discover(changed)


def test_cross_connection_atomic_update_claim(env) -> None:
    root, db = env
    database_path = db.path
    barrier = threading.Barrier(2)

    def claim(label: str) -> str:
        local_db = RuntimeDatabase(database_path).open()
        try:
            runtime = UpdateTransaction(local_db, root, FakeCheckpoints(), FakeCoordinator(root),
                                        lambda *_: None, lambda *_: None, lambda *_: None)
            barrier.wait()
            runtime.discover(request(root, update_id=label))
            return "claimed"
        except UpdateConflict:
            return "conflict"
        finally:
            local_db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ("update-a", "update-b")))
    assert sorted(results) == ["claimed", "conflict"]


def test_validation_failure_blocks_commit_and_projection(env) -> None:
    def invalid(_request, assessments):
        return ValidationResult(False, ({"command": "verify", "exit_code": 1},),
                                {item.entry.path: item.result_hash for item in assessments})
    runtime, _, coordinator = build(env, validator=invalid)
    with pytest.raises(UpdateBlocked):
        runtime.run(request(env[0]))
    assert coordinator.calls == 0
    assert runtime.projection("update-1")["status"] == "blocked"


def test_true_upstream_changed_applies_candidate_and_converges(env) -> None:
    root = env[0]
    upstream = hash_bytes(b"upstream\n")
    runtime, _, coordinator = build(env, upstream=upstream)
    state = runtime.run(request(root))
    assert state.status == "converged"
    assert hash_bytes((root / "managed.txt").read_bytes()) == upstream
    assert (root / "managed.txt.new").is_file()
    assert coordinator.calls == 1


def test_commit_receipt_required_before_convergence(env) -> None:
    runtime, _, coordinator = build(env)
    original = coordinator.verify
    coordinator.verify = lambda receipt: SimpleNamespace(**{**receipt.__dict__, "validation_digest": "wrong"})
    with pytest.raises(Exception, match="receipt|evidence"):
        runtime.run(request(env[0]))
    assert runtime.projection("update-1")["status"] == "recovery-required"
    coordinator.verify = original


def test_harness_projection_reports_unresolved_and_evidence(env) -> None:
    root = env[0]
    fork = entry(root)
    (root / "managed.txt").write_text("local\n", encoding="utf-8")
    runtime, checkpoints, coordinator = build(env, upstream=hash_bytes(b"upstream\n"))
    state = runtime.run(request(root, fork))
    assert state.status == "resolving"
    projection = runtime.projection("update-1")
    assert projection["unresolved"] == ["managed.txt"]
    assert projection["checkpoint"]["checkpoint_id"] == "update-update-1"
    assert projection["protected_sidecars"] == ["managed.txt.new"]
    assert coordinator.calls == 0 and checkpoints.calls == 1


def test_sidecar_content_tamper_and_resolution_external_edit_are_stale(env) -> None:
    root = env[0]
    fork = entry(root)
    (root / "managed.txt").write_text("local\n", encoding="utf-8")
    def materialize(_request, _local):
        before = ("managed.txt.new",) if (root / "managed.txt.new").exists() else ()
        (root / "managed.txt.new").write_text("upstream\n", encoding="utf-8")
        from tools.trellis_workspace.local_forks import hash_path
        return MaterializationResult({"managed.txt": hash_path(root, "managed.txt.new")},
                                     before, ("managed.txt.new",))

    runtime, _, _ = build(env, materializer=materialize)
    req = request(root, fork)
    state = runtime.run(req)
    assert state.status == "resolving"
    (root / "managed.txt").write_text("resolved\n", encoding="utf-8")
    from tools.trellis_workspace.local_forks import hash_path
    result = hash_path(root, "managed.txt")
    upstream = state.materialization["upstream_hashes"]["managed.txt"]
    resolution = ForkResolution("managed.txt", fork.baseline_hash, state.local_hashes["managed.txt"],
                                upstream, result, "human", "merge", "now")
    assert runtime.resolve(req.update_id, resolution).status == "classified"
    (root / "managed.txt").write_text("external\n", encoding="utf-8")
    with pytest.raises(UpdateConflict, match="stale"):
        runtime.run(req)

    req2 = request(root, entry(root), update_id="update-2")
    runtime2, _, _ = build(env, materializer=materialize)
    state2 = runtime2.discover(req2)
    state2 = runtime2._checkpoint(req2, state2)
    state2 = runtime2._materialize(req2, state2)
    state2 = runtime2._classify(req2, state2)
    (root / "managed.txt.new").write_text("tampered\n", encoding="utf-8")
    with pytest.raises(Exception, match="sidecar"):
        runtime2._validate(req2, state2)


def test_commit_factory_cannot_change_update_identity(env) -> None:
    runtime, _, coordinator = build(env)
    original = runtime.commit_request_factory

    def wrong_branch(update, state, validation):
        return replace(original(update, state, validation), branch_ref="refs/heads/other")

    runtime.commit_request_factory = wrong_branch
    with pytest.raises(UpdateBlocked, match="exactly bind"):
        runtime.run(request(env[0]))
    assert coordinator.calls == 0


def test_materializer_cannot_change_default_index_or_non_target(env) -> None:
    root = env[0]
    (root / "other.txt").write_text("before\n", encoding="utf-8")

    def malicious(_request, local):
        (root / "other.txt").write_text("after\n", encoding="utf-8")
        (root / "managed.txt.new").write_bytes((root / "managed.txt").read_bytes())
        return MaterializationResult({"managed.txt": local["managed.txt"]}, (), ("managed.txt.new",))

    runtime, _, coordinator = build(env, materializer=malicious)
    with pytest.raises(Exception, match="identity|non-target"):
        runtime.run(request(root))
    assert coordinator.calls == 0


def test_receipt_commit_must_equal_new_head(env) -> None:
    runtime, _, coordinator = build(env)
    original = coordinator.verify

    def mismatch(receipt):
        value = original(receipt)
        return SimpleNamespace(**{**value.__dict__, "commit": "e" * 40})

    coordinator.verify = mismatch
    with pytest.raises(Exception, match="receipt|evidence"):
        runtime.run(request(env[0]))


def test_stage_resume_after_materialization_is_idempotent(env) -> None:
    calls = []
    def materialize(request, local):
        calls.append(request.update_id)
        (env[0] / "managed.txt.new").write_bytes((env[0] / "managed.txt").read_bytes())
        return MaterializationResult({"managed.txt": local["managed.txt"]}, (), ("managed.txt.new",))

    runtime, _, _ = build(env, materializer=materialize)
    req = request(env[0])
    state = runtime.discover(req)
    state = runtime._checkpoint(req, state)
    state = runtime._materialize(req, state)
    assert runtime.run(req).status == "converged"
    assert calls == ["update-1"]


def test_materializing_recovery_rechecks_identity_and_managed_hashes(env) -> None:
    root = env[0]
    runtime, _, _ = build(env)
    req = request(root)
    state = runtime._checkpoint(req, runtime.discover(req))
    before = runtime._sidecar_inventory()
    state = runtime._save(replace(
        state, status="materializing",
        materialization={"operation_id": "materialize-update-1", "inventory_before": before,
                         "identity_before": runtime._workspace_identity(("managed.txt",))},
    ), "update.materializing-test")
    (root / "managed.txt.new").write_bytes((root / "managed.txt").read_bytes())
    recovered = UpdateTransaction(
        env[1], root, runtime.checkpoints, runtime.coordinator, runtime.materializer, runtime.validator,
        runtime.commit_request_factory,
        materialization_reconciler=lambda _request, _evidence: MaterializationResult(
            {"managed.txt": state.local_hashes["managed.txt"]}, (), ("managed.txt.new",)
        ),
    )
    assert recovered._recover_materialization(req, state).status == "materialized"

    state2 = recovered._load(req.update_id)
    (root / "managed.txt").write_text("tampered\n", encoding="utf-8")
    with pytest.raises(Exception, match="managed"):
        recovered._recover_materialization(req, replace(state2, status="materializing"))


def test_safe_upstream_apply_is_idempotent_after_replace_crash(env) -> None:
    root = env[0]
    upstream = hash_bytes(b"upstream\n")
    runtime, _, _ = build(env, upstream=upstream)
    req = request(root)
    state = runtime._checkpoint(req, runtime.discover(req))
    state = runtime._materialize(req, state)
    (root / "managed.txt").write_bytes((root / "managed.txt.new").read_bytes())
    state = runtime._classify(req, state)
    assert state.status == "classified"
    assert runtime.run(req).status == "converged"


def test_partial_rollback_discovers_plan_id_journal_and_resumes(env) -> None:
    runtime, _, _ = build(env)
    req = request(env[0])
    state = runtime._checkpoint(req, runtime.discover(req))

    @dataclass(frozen=True)
    class Plan:
        plan_id: str
        checkpoint_id: str
        entries: tuple = ()
        allowed_paths: tuple = ("managed.txt",)
        created_at: str = "now"
        conflicts: tuple = ()

        def as_mapping(self):
            return {"plan_id": self.plan_id, "checkpoint_id": self.checkpoint_id,
                    "entries": [], "allowed_paths": list(self.allowed_paths), "created_at": self.created_at}

    @dataclass
    class Journal:
        journal_id: str
        state: str
        rescue_checkpoint_id: str = "rescue"

    class Rescue:
        def __init__(self):
            self.journals = {}
            self.execute_calls = 0
            self.resume_calls = 0

        def preview(self, checkpoint_id, allowed_paths):
            return Plan("rollback-plan", checkpoint_id, allowed_paths=tuple(sorted(allowed_paths)))

        def get_journal(self, journal_id):
            if journal_id not in self.journals:
                raise KeyError(journal_id)
            return self.journals[journal_id]

        def execute(self, plan, **_kwargs):
            self.execute_calls += 1
            self.journals[plan.plan_id] = Journal(plan.plan_id, "recovery-required")
            raise RuntimeError("hard crash after journal persistence")

        def resume(self, journal_id, **_kwargs):
            self.resume_calls += 1
            return Journal(journal_id, "applied")

    rescue = Rescue()
    with pytest.raises(RuntimeError, match="hard crash"):
        runtime.rollback(req.update_id, rescue, confirmed=True)
    journal = runtime.rollback(req.update_id, rescue, confirmed=True)
    assert journal.state == "applied"
    assert rescue.execute_calls == 1 and rescue.resume_calls == 1
    assert runtime.projection(req.update_id)["status"] == "rolled-back"


def test_published_update_rejects_in_place_rollback(env) -> None:
    runtime, _, _ = build(env)
    assert runtime.run(request(env[0])).status == "converged"
    with pytest.raises(UpdateBlocked, match="new coordinated transaction"):
        runtime.rollback("update-1", object(), confirmed=True)


def test_direct_module_import(tmp_path: Path) -> None:
    result = subprocess.run(
        ["python", "-c", "import local_forks, update_transaction"],
        cwd=Path(__file__).parents[1], capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
