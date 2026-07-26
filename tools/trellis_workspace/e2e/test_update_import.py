from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from tools.trellis_workspace.checkpoint import CheckpointRuntime
from tools.trellis_workspace.commit_coordinator import AuthorizationAdapters, CommitCoordinator, CommitRequest
from tools.trellis_workspace.e2e.fixtures.fault_injector import e2e_receipt
from tools.trellis_workspace.e2e.fixtures.repository_factory import RepositoryFactory, git
from tools.trellis_workspace.harness_safety import (
    E2E_KINDS, SafetySample, WorkspaceSafetyPolicy, digest, evaluate_promotion,
)
from tools.trellis_workspace.local_forks import LocalForkEntry, hash_bytes, hash_path
from tools.trellis_workspace.private_index import GitRepository
from tools.trellis_workspace.rescue import RescueRuntime
from tools.trellis_workspace.update_transaction import (
    MaterializationResult,
    UpdateRequest,
    UpdateTransaction,
    ValidationResult,
)
from tools.trellis_workspace.workspace_enter import WorkspaceLauncher, platform_capability_projection


REAL = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 7, 18, tzinfo=timezone.utc)


def _fixture(tmp_path: Path, seed: int):
    fixture = RepositoryFactory(tmp_path, REAL).create(seed, tracked=1, untracked=1)
    (fixture.root / "managed.txt").write_text("base\n", encoding="utf-8")
    git(fixture.root, "add", "--", "managed.txt")
    git(fixture.root, "commit", "-m", "managed baseline")
    return fixture


def _request(root: Path, update_id: str) -> UpdateRequest:
    baseline = hash_path(root, "managed.txt")
    fork = LocalForkEntry(
        path="managed.txt", upstream_source="trellis", upstream_version="0.6.3",
        baseline_hash=baseline, local_hash=baseline, intent="managed", owner="harness",
    )
    return UpdateRequest(
        update_id, "task-update", "parent", "session", 3, "0.6.4",
        "refs/heads/main", (fork,), "trellis update",
    )


def _runtime(db, root: Path, *, materialize_calls=None) -> UpdateTransaction:
    checkpoints = CheckpointRuntime(db, root)

    def checkpoint_evidence(value):
        report = checkpoints.verify(value.checkpoint_ref.rsplit("/", 1)[-1])
        record = report.record
        return {
            "valid": report.valid, "ref": record.ref, "object_id": record.object_id,
            "task_id": record.task_id, "session_id": record.session_id,
            "fencing_epoch": record.fencing_epoch, "dirty_hash": record.dirty_hash,
        }

    authorization = AuthorizationAdapters(
        lambda value: {
            "session_id": value.session_id, "task_id": value.task_id,
            "fencing_epoch": value.fencing_epoch, "task_role": value.task_role,
            "parent_task_id": value.parent_task_id, "writable": True,
        },
        lambda value: {
            "can_commit": True, "paths": value.paths, "lease_epochs": value.lease_epochs,
            "dirty_hash": value.dirty_hash,
        },
        checkpoint_evidence,
        lambda value: value.validation_digest,
    )
    coordinator = CommitCoordinator(db, root, authorization)

    def materializer(update, _local):
        if materialize_calls is not None:
            materialize_calls.append(update.update_id)
        before = tuple(sorted(
            path.relative_to(root).as_posix() for path in root.rglob("*")
            if path.name.endswith(".new") or ".backup-" in path.name
        ))
        candidate = root / "managed.txt.new"
        candidate.write_bytes(b"upstream\n")
        after = tuple(sorted(set(before) | {"managed.txt.new"}))
        return MaterializationResult(
            {"managed.txt": hash_path(root, "managed.txt.new")}, before, after,
            output_digest=digest({"update_id": update.update_id, "candidate": "upstream"}),
        )

    def validator(_update, assessments):
        result_hashes = {item.entry.path: item.result_hash for item in assessments}
        return ValidationResult(True, ({"command": "e2e-verify", "exit_code": 0},), result_hashes)

    def commit_factory(update, state, validation):
        checkpoint = state.checkpoint
        return CommitRequest(
            request_id=f"commit-{update.update_id}", task_id=update.task_id,
            session_id=update.session_id, fencing_epoch=update.fencing_epoch,
            task_role="leaf", parent_task_id=update.parent_task_id,
            paths=("managed.txt",), lease_epochs={"managed.txt": 1},
            input_hashes={"managed.txt": GitRepository(root).blob_hash("managed.txt")},
            checkpoint_ref=checkpoint["ref"], checkpoint_object=checkpoint["object_id"],
            dirty_hash=checkpoint["dirty_hash"], message=update.message,
            validation_digest=validation.digest, branch_ref=update.branch_ref,
        )

    return UpdateTransaction(
        db, root, checkpoints, coordinator, materializer, validator, commit_factory,
    )


class _Daemon:
    def __init__(self, *, writable=True):
        self.writable = writable

    def health(self, _evidence):
        return {"writable": self.writable}

    def register(self, value):
        binding = None if value["task_id"] is None else {
            "task_id": value["task_id"], "role": value["task_role"],
            "parent_task_id": value["parent_task_id"],
        }
        return {"session_id": "session", "token": "authoritative-session-token",
                "fencing_epoch": 3, "binding": binding}


def test_update_materialize_validate_commit_converge_reopens_real_db_and_preserves_sidecars(tmp_path):
    fixture = _fixture(tmp_path, 7)
    protected = fixture.root / "preexisting.backup-user"
    protected.write_text("keep", encoding="utf-8")
    calls = []
    db = fixture.open_db()
    runtime = _runtime(db, fixture.root, materialize_calls=calls)
    update = _request(fixture.root, "update-reopen")
    state = runtime.discover(update)
    state = runtime._checkpoint(update, state)
    state = runtime._materialize(update, state)
    assert state.status == "materialized" and calls == [update.update_id]
    checkpoint_ref = state.checkpoint["ref"]
    checkpoint_object = state.checkpoint["object_id"]
    db.close()

    reopened = fixture.open_db()
    try:
        restarted = _runtime(reopened, fixture.root, materialize_calls=calls)
        completed = restarted.run(update)
        assert completed.status == "converged" and calls == [update.update_id]
        assert hash_bytes((fixture.root / "managed.txt").read_bytes()) == hash_bytes(b"upstream\n")
        assert (fixture.root / "managed.txt.new").read_bytes() == b"upstream\n"
        assert protected.read_text(encoding="utf-8") == "keep"
        assert git(fixture.root, "rev-parse", checkpoint_ref) == checkpoint_object
        assert git(fixture.root, "rev-parse", "HEAD") == completed.receipt["commit"]
        verified = restarted.coordinator.receipts.verify(completed.receipt["request_id"])
        assert verified.commit == completed.receipt["commit"] == verified.new_head
        assert restarted.projection(update.update_id)["protected_sidecars"] == [
            "managed.txt.new", "preexisting.backup-user"
        ]
    finally:
        reopened.close()


def test_update_rollback_partial_real_rescue_reopens_and_resumes(tmp_path):
    fixture = _fixture(tmp_path, 10)
    protected = fixture.root / "preexisting.new"
    protected.write_text("keep", encoding="utf-8")
    db = fixture.open_db()
    runtime = _runtime(db, fixture.root)
    update = _request(fixture.root, "rollback-reopen")
    checkpointed = runtime._checkpoint(update, runtime.discover(update))
    (fixture.root / "managed.txt").write_text("changed after checkpoint\n", encoding="utf-8")
    rescue = RescueRuntime(runtime.checkpoints)
    partial = runtime.rollback(
        update.update_id, rescue, confirmed=True,
        failure_injector=lambda index, _path: (_ for _ in ()).throw(OSError("injected interruption"))
        if index == 0 else None,
    )
    assert partial.state == "recovery-required"
    assert runtime.projection(update.update_id)["status"] == "recovery-required"
    journal_id = partial.journal_id
    db.close()

    reopened = fixture.open_db()
    try:
        restarted = _runtime(reopened, fixture.root)
        completed = restarted.rollback(update.update_id, RescueRuntime(restarted.checkpoints), confirmed=True)
        assert completed.journal_id == journal_id and completed.state == "applied"
        assert restarted.projection(update.update_id)["status"] == "rolled-back"
        assert (fixture.root / "managed.txt").read_text(encoding="utf-8") == "base\n"
        assert protected.read_text(encoding="utf-8") == "keep"
        assert restarted.checkpoints.verify(checkpointed.checkpoint["checkpoint_id"]).valid
        assert restarted.checkpoints.verify(completed.rescue_checkpoint_id).valid
    finally:
        reopened.close()


def test_platform_launch_contracts_degrade_without_shell_authority_or_executable(tmp_path):
    fixture = RepositoryFactory(tmp_path, REAL).create(9, tracked=1, untracked=0)
    db = fixture.open_db()
    executable = Path(sys.executable).resolve()
    try:
        projection = platform_capability_projection()
        assert projection["platforms"]["shell"]["hooks"] == []
        assert projection["platforms"]["codex"]["shell_pre_hook"] is False
        assert projection["platforms"]["claude"]["bash_matcher"] is False

        launcher = WorkspaceLauncher(db, _Daemon(), guarded_git_dir=tmp_path / "guard")
        missing = launcher.prepare("codex", repo_root=fixture.root,
                                   executable=tmp_path / "missing-codex.exe")
        assert missing.mode == "observe-only" and missing.ticket is None and missing.environment == {}
        degraded = WorkspaceLauncher(db, _Daemon(writable=False), guarded_git_dir=tmp_path / "guard")
        unavailable = degraded.prepare("codex", repo_root=fixture.root, executable=executable)
        assert unavailable.mode == "observe-only" and unavailable.ticket is None
        strict = launcher.prepare(
            "claude", repo_root=fixture.root, executable=executable,
            task_id="task", task_role="leaf", parent_task_id="parent",
        )
        assert strict.mode == "shared-strict" and strict.ticket is not None
        assert strict.environment["TRELLIS_WORKSPACE_MODE"] == "shared-strict"
    finally:
        db.close()


def test_update_crash_receipt_is_bound_only_to_actual_update_evidence(tmp_path):
    fixture = _fixture(tmp_path, 8)
    db = fixture.open_db()
    try:
        runtime = _runtime(db, fixture.root)
        state = runtime.run(_request(fixture.root, "receipt-update"))
        policy = WorkspaceSafetyPolicy(1, 86400, 1, 2, 1, 2)
        evidence = {
            "update_id": state.request["update_id"], "status": state.status,
            "checkpoint_object": state.checkpoint["object_id"],
            "commit": state.receipt["commit"],
            "sidecar_hash": hash_path(fixture.root, "managed.txt.new"),
        }
        receipt = e2e_receipt("update-crash", fixture, policy.policy_hash, evidence, NOW)
        assert receipt["kind"] == "update-crash" and receipt["kind"] in E2E_KINDS
        assert receipt["result"] == "PASS"
        assert receipt["evidence_digest"] == digest(evidence)
        assert receipt["project_id"] == digest(str(fixture.common_dir.resolve()))[:24]
    finally:
        db.close()


def test_six_unique_real_scenario_receipts_satisfy_harness_multi_writer_coverage():
    policy = WorkspaceSafetyPolicy(1, 86400, 1, 2, 1, 2)
    project_id = digest("trellis-workspace-e2e-suite")[:24]
    scenarios = {
        "concurrent-commit": "tools/trellis_workspace/e2e/test_concurrency.py::test_two_sessions_commit_disjoint_paths_linearly_without_index_or_nontarget_leak",
        "cas-race": "tools/trellis_workspace/e2e/test_concurrency.py::test_cas_barrier_preserves_winner_and_rebuilds_or_safely_exhausts_loser",
        "daemon-crash": "tools/trellis_workspace/e2e/test_crash_recovery.py::test_daemon_hard_exit_reopens_wal_and_replays_request_idempotently",
        "checkpoint-crash": "tools/trellis_workspace/e2e/test_crash_recovery.py::test_checkpoint_object_ref_entity_manifest_crash_matrix_reconciles_fail_closed",
        "update-crash": "tools/trellis_workspace/e2e/test_update_import.py::test_update_materialize_validate_commit_converge_reopens_real_db_and_preserves_sidecars",
        "external-git-recovery": "tools/trellis_workspace/e2e/test_crash_recovery.py::test_external_git_freeze_rescue_audit_and_break_glass_crash_matrix",
    }
    assert set(scenarios) == E2E_KINDS
    receipt_time = NOW
    receipts = []
    for kind, node_id in sorted(scenarios.items()):
        process = subprocess.run([sys.executable, "-m", "pytest", node_id, "-q"], cwd=REAL,
                                 capture_output=True, text=True, timeout=180, check=False)
        assert process.returncode == 0, process.stdout + process.stderr
        evidence = {"kind": kind, "node_id": node_id, "returncode": process.returncode,
                    "stdout_digest": digest(process.stdout), "stderr_digest": digest(process.stderr)}
        receipts.append({"receipt_id": uuid4().hex, "kind": kind, "project_id": project_id,
                         "policy_hash": policy.policy_hash, "result": "PASS",
                         "observed_at": receipt_time.isoformat(), "evidence_digest": digest(evidence)})
    assert len({r["receipt_id"] for r in receipts}) == len(E2E_KINDS)
    assert len({r["evidence_digest"] for r in receipts}) == len(E2E_KINDS)

    def sample(index, receipt_values=(), review_values=()):
        observed = NOW - timedelta(days=1-index)
        value = SafetySample(1, f"suite-{index}", project_id, "enforce-single-writer",
                             policy.policy_hash, "suite-head", observed.isoformat(), digest([]), (),
                             "valid", "pending", True, (),
                             tuple({**r, "observed_at": observed.isoformat()} for r in receipt_values), ())
        value = replace(value, report_digest=value.expected_report_digest())
        reviews = tuple({**r, "report_digest": value.report_digest,
                         "observed_at": observed.isoformat()} for r in review_values)
        return replace(value, independent_reviews=reviews)

    review = ({"policy_hash": policy.policy_hash, "project_id": project_id, "result": "APPROVE",
               "independent": True, "reviewer_id": "independent-e2e-review"},)
    history = [sample(0), sample(1, receipts, review)]
    complete = evaluate_promotion(policy, history, current_mode="enforce-single-writer", now=NOW)
    assert complete.eligible and complete.recommended_mode == "enforce-multi-writer"
    missing = evaluate_promotion(policy, [history[0], sample(1, receipts[:-1], review)],
                                 current_mode="enforce-single-writer", now=NOW)
    assert not missing.eligible and any(x.startswith("missing-e2e:") for x in missing.blockers)
    duplicate = list(receipts); duplicate[-1] = {**duplicate[-1], "receipt_id": duplicate[0]["receipt_id"]}
    rejected = evaluate_promotion(policy, [history[0], sample(1, duplicate, review)],
                                  current_mode="enforce-single-writer", now=NOW)
    assert not rejected.eligible and rejected.action == "freeze-and-degrade"
