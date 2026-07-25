from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools.trellis_workspace.checkpoint import CheckpointRuntime
from tools.trellis_workspace.commit_coordinator import (
    AuthorizationAdapters,
    CommitCoordinator,
    CommitRequest,
)
from tools.trellis_workspace.db import RuntimeDatabaseError
from tools.trellis_workspace.e2e.fixtures.fault_injector import e2e_receipt
from tools.trellis_workspace.e2e.fixtures.repository_factory import RepositoryFactory, git
from tools.trellis_workspace.git_guard import (
    BreakGlassRuntime,
    EnvelopeError,
    EnvelopeStore,
    WatchIdentity,
    WatcherRuntime,
)
from tools.trellis_workspace.handoff import HandoffError, HandoffRuntime
from tools.trellis_workspace.ipc import IPCRequest
from tools.trellis_workspace.lease import LeaseRuntime
from tools.trellis_workspace.private_index import GitRepository
from tools.trellis_workspace.task_runtime import SessionTaskRuntime


REAL = Path(__file__).resolve().parents[3]
CLEAR = {"dirty": False, "pending_handoff": False, "pending_commit": False, "unknown": False}
HARD_EXIT = 86


def _hard_exit(script: str, *args: object) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [sys.executable, "-c", script, *(str(arg) for arg in args)],
        cwd=REAL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    assert result.returncode == HARD_EXIT, result.stderr
    return result


def _decode(response: bytes) -> dict[str, object]:
    return json.loads(response.decode("utf-8"))


def _index_digest(root: Path) -> str:
    path = Path(git(root, "rev-parse", "--git-path", "index"))
    if not path.is_absolute():
        path = root / path
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _CommitAuth:
    @staticmethod
    def session(request: CommitRequest) -> dict[str, object]:
        return {
            "session_id": request.session_id,
            "task_id": request.task_id,
            "fencing_epoch": request.fencing_epoch,
            "task_role": request.task_role,
            "parent_task_id": request.parent_task_id,
            "writable": True,
        }

    @staticmethod
    def ownership(request: CommitRequest) -> dict[str, object]:
        return {
            "can_commit": True,
            "paths": request.paths,
            "lease_epochs": request.lease_epochs,
            "dirty_hash": request.dirty_hash,
        }

    @staticmethod
    def checkpoint(request: CommitRequest) -> dict[str, object]:
        return {
            "valid": True,
            "ref": request.checkpoint_ref,
            "object_id": request.checkpoint_object,
            "task_id": request.task_id,
            "session_id": request.session_id,
            "fencing_epoch": request.fencing_epoch,
            "dirty_hash": request.dirty_hash,
        }

    @staticmethod
    def validation(request: CommitRequest) -> str:
        return request.validation_digest

    @classmethod
    def adapters(cls) -> AuthorizationAdapters:
        return AuthorizationAdapters(cls.session, cls.ownership, cls.checkpoint, cls.validation)


def _commit_request(root: Path, request_id: str, path: str) -> CommitRequest:
    blob = GitRepository(root).blob_hash(path)
    return CommitRequest(
        request_id=request_id,
        task_id="leaf",
        session_id="session",
        fencing_epoch=1,
        task_role="leaf",
        parent_task_id="parent",
        paths=(path,),
        lease_epochs={path: 1},
        input_hashes={path: blob},
        checkpoint_ref="refs/trellis/checkpoints/e2e",
        checkpoint_object="c" * 40,
        dirty_hash="dirty",
        message=f"commit {request_id}",
        validation_digest="validation",
        branch_ref="refs/heads/main",
        max_retries=2,
    )


def _register_sessions(db, root: Path) -> tuple[dict[str, object], dict[str, object], LeaseRuntime]:
    tokens = iter(("source-token", "target-token"))
    sessions = SessionTaskRuntime(db, token_factory=lambda: next(tokens))
    registered: dict[str, dict[str, object]] = {}
    for session_id, role, task_id in (
        ("source", "leaf", "leaf"),
        ("target", "integration", "integration"),
    ):
        response = _decode(sessions.dispatch(IPCRequest(
            f"register-{session_id}", session_id, "session.register", 0,
            {"platform": "e2e", "process_id": session_id, "user_id": "tester"},
        )))
        assert response["ok"] is True
        record = response["result"]
        assert isinstance(record, dict)
        bound = _decode(sessions.dispatch(IPCRequest(
            f"bind-{session_id}", session_id, "task.bind", 1,
            {"token": record["token"], "task_id": task_id, "role": role, "parent_task_id": "parent"},
        )))
        assert bound["ok"] is True
        registered[session_id] = bound["result"]  # type: ignore[assignment]
    leases = LeaseRuntime(db, sessions, root)
    claim = _decode(leases.dispatch(IPCRequest(
        "claim-source", "source", "lease.claim", 1,
        {"token": registered["source"]["token"], "blocking_flags": CLEAR,
         "path": "tracked/t-0000.txt", "task_id": "leaf", "mode": "private", "baseline_hash": "base"},
    )))
    assert claim["ok"] is True
    return registered["source"], registered["target"], leases


def _handoff_runtime(db, root: Path) -> tuple[SessionTaskRuntime, LeaseRuntime, HandoffRuntime]:
    sessions = SessionTaskRuntime(db)
    leases = LeaseRuntime(db, sessions, root)
    runtime = HandoffRuntime(
        db,
        sessions,
        leases,
        checkpoint_exists=lambda ref: ref == "refs/trellis/checkpoints/handoff",
        reconciler=lambda handoff, lease: (
            handoff.checkpoint_ref == "refs/trellis/checkpoints/handoff"
            and lease.state == "frozen"
        ),
    )
    return sessions, leases, runtime


def test_daemon_hard_exit_reopens_wal_and_replays_request_idempotently(tmp_path):
    fixture = RepositoryFactory(tmp_path, REAL).create(4, tracked=1, untracked=0)
    child = r'''
import os, sys
from tools.trellis_workspace.db import RuntimeDatabase
mode, path = sys.argv[1], sys.argv[2]
with RuntimeDatabase(path) as db:
    db.migrate()
    if mode == "pending":
        db.execute_idempotent(request_id="pending", session_id="s", operation="daemon",
            fencing_epoch=1, payload={"mode": mode}, handler=lambda _conn: os._exit(86))
    if mode == "failed":
        try:
            db.execute_idempotent(request_id="failed", session_id="s", operation="daemon",
                fencing_epoch=1, payload={"mode": mode},
                handler=lambda _conn: (_ for _ in ()).throw(ValueError("boom")))
        except ValueError:
            os._exit(86)
    result = db.execute_idempotent(request_id="completed", session_id="s", operation="daemon",
        fencing_epoch=1, payload={"mode": mode}, handler=lambda _conn: {"value": 7})
    assert result == {"value": 7}
    os._exit(86)
'''
    _hard_exit(child, "pending", fixture.db_path)
    with fixture.open_db() as reopened:
        invoked = False

        def pending_handler(_conn):
            nonlocal invoked
            invoked = True
            return {"wrong": True}

        with pytest.raises(RuntimeDatabaseError, match="pending recovery"):
            reopened.execute_idempotent(
                request_id="pending", session_id="s", operation="daemon", fencing_epoch=1,
                payload={"mode": "pending"}, handler=pending_handler,
            )
        assert not invoked
        ok, detail = reopened.integrity_check()
        assert ok, detail

    _hard_exit(child, "completed", fixture.db_path)
    with fixture.open_db() as reopened:
        invoked = False

        def completed_handler(_conn):
            nonlocal invoked
            invoked = True
            return {"wrong": True}

        assert reopened.execute_idempotent(
            request_id="completed", session_id="s", operation="daemon", fencing_epoch=1,
            payload={"mode": "completed"}, handler=completed_handler,
        ) == {"value": 7}
        assert not invoked
    _hard_exit(child, "failed", fixture.db_path)
    with fixture.open_db() as reopened:
        with pytest.raises(RuntimeDatabaseError, match="boom"):
            reopened.execute_idempotent(
                request_id="failed", session_id="s", operation="daemon", fencing_epoch=1,
                payload={"mode": "failed"}, handler=lambda _conn: {"wrong": True},
            )
        evidence = [dict(row) for row in reopened.conn.execute(
            "SELECT request_id,status,payload_hash FROM requests ORDER BY request_id"
        ).fetchall()]
    assert {row["status"] for row in evidence} == {"pending", "completed", "failed"}
    assert e2e_receipt("daemon-crash", fixture, "p" * 64, evidence)["result"] == "PASS"


def test_checkpoint_object_ref_entity_manifest_crash_matrix_reconciles_fail_closed(tmp_path):
    fixture = RepositoryFactory(tmp_path, REAL).create(5, tracked=3, untracked=2)
    child = r'''
import os, sys
from tools.trellis_workspace.checkpoint import CheckpointRuntime
from tools.trellis_workspace.db import RuntimeDatabase
with RuntimeDatabase(sys.argv[1]) as db:
    db.migrate()
    record = CheckpointRuntime(db, sys.argv[2]).create(
        task_id="task", session_id="session", fencing_epoch=1,
        reason="manual-only", checkpoint_id="cp-hard-exit")
    assert CheckpointRuntime(db, sys.argv[2]).verify(record).valid
    os._exit(86)
'''
    _hard_exit(child, fixture.db_path, fixture.root)
    evidence: dict[str, object] = {}
    with fixture.open_db() as db:
        runtime = CheckpointRuntime(db, fixture.root)
        hard = runtime.get("cp-hard-exit")
        assert runtime.verify(hard).valid
        assert runtime.create(
            task_id="task", session_id="session", fencing_epoch=1,
            reason="manual-only", checkpoint_id="cp-hard-exit",
        ) == hard

        object_record = runtime.create(
            task_id="task", session_id="session", fencing_epoch=1,
            reason="manual-only", checkpoint_id="cp-object",
        )
        object_report = runtime.verify(replace(object_record, object_id="0" * 40))
        assert not object_report.valid and object_report.state == "invalid"
        evidence["object"] = object_report.detail

        ref_record = runtime.create(
            task_id="task", session_id="session", fencing_epoch=1,
            reason="manual-only", checkpoint_id="cp-ref",
        )
        git(fixture.root, "update-ref", "-d", ref_record.ref)
        ref_report = runtime.verify(ref_record)
        assert not ref_report.valid and "ref/object" in ref_report.detail
        assert runtime.reconcile_refs() == ()
        evidence["ref"] = ref_report.detail

        entity_record = runtime.create(
            task_id="task", session_id="session", fencing_epoch=1,
            reason="manual-only", checkpoint_id="cp-entity",
        )
        with db.transaction() as conn:
            conn.execute(
                "DELETE FROM runtime_entities WHERE entity_type='checkpoint' AND entity_id=?",
                (entity_record.checkpoint_id,),
            )
        recovered = runtime.reconcile_refs()
        assert [record.checkpoint_id for record in recovered] == ["cp-entity"]
        assert runtime.verify(runtime.get("cp-entity")).valid
        evidence["entity"] = recovered[0].object_id

        manifest_record = runtime.create(
            task_id="task", session_id="session", fencing_epoch=1,
            reason="manual-only", checkpoint_id="cp-manifest",
        )
        manifest_report = runtime.verify(replace(manifest_record, manifest_hash="0" * 64))
        assert not manifest_report.valid and "record/manifest" in manifest_report.detail
        evidence["manifest"] = manifest_report.detail

        alias = "refs/trellis/checkpoints/alias-only"
        git(fixture.root, "update-ref", alias, hard.object_id)
        assert all(record.checkpoint_id != "alias-only" for record in runtime.reconcile_refs())
    assert e2e_receipt("checkpoint-crash", fixture, "p" * 64, evidence)["result"] == "PASS"


@pytest.mark.parametrize("crash_point", ("before-cas", "after-cas", "after-receipt"))
def test_commit_build_cas_receipt_crash_matrix_never_duplicates_or_overwrites(tmp_path, crash_point):
    fixture = RepositoryFactory(tmp_path, REAL).create(60 + len(crash_point), tracked=2, untracked=1)
    target = "commit-target.txt"
    (fixture.root / target).write_text(f"{crash_point}\n", encoding="utf-8")
    request_id = f"crash-{crash_point}"
    old_head = git(fixture.root, "rev-parse", "refs/heads/main")
    old_index = _index_digest(fixture.root)
    old_stash = git(fixture.root, "rev-parse", "refs/stash", check=False)
    child = r'''
import os, sys
from tools.trellis_workspace.commit_coordinator import CommitCoordinator
from tools.trellis_workspace.db import RuntimeDatabase
from tools.trellis_workspace.e2e.test_crash_recovery import _CommitAuth, _commit_request
db_path, root, request_id, target, point = sys.argv[1:]
callback = lambda *_args: os._exit(86)
with RuntimeDatabase(db_path) as db:
    db.migrate()
    coordinator = CommitCoordinator(
        db, root, _CommitAuth.adapters(),
        before_cas=callback if point == "before-cas" else None,
        after_cas=callback if point == "after-cas" else None,
    )
    if point == "after-receipt":
        original = coordinator.receipts.create_once
        def crash_after_receipt(receipt):
            original(receipt)
            os._exit(86)
        coordinator.receipts.create_once = crash_after_receipt
    coordinator.submit(_commit_request(__import__('pathlib').Path(root), request_id, target))
    os._exit(86)
'''
    _hard_exit(child, fixture.db_path, fixture.root, request_id, target, crash_point)
    crashed_head = git(fixture.root, "rev-parse", "refs/heads/main")
    if crash_point == "before-cas":
        assert crashed_head == old_head
    else:
        assert crashed_head != old_head

    with fixture.open_db() as db:
        coordinator = CommitCoordinator(db, fixture.root, _CommitAuth.adapters())
        request = _commit_request(fixture.root, request_id, target)
        receipt = coordinator.submit(request)
        assert coordinator.submit(request) == receipt
        assert coordinator.receipts.verify(receipt) == receipt
        rows = db.conn.execute(
            "SELECT COUNT(*) FROM runtime_entities WHERE entity_type='commit_receipt' AND entity_id=?",
            (request_id,),
        ).fetchone()[0]
        assert rows == 1
    assert git(fixture.root, "rev-list", "--count", f"{old_head}..refs/heads/main") == "1"
    assert git(fixture.root, "show", f"{receipt.commit}:{target}") == crash_point
    assert _index_digest(fixture.root) == old_index
    assert git(fixture.root, "rev-parse", "refs/stash", check=False) == old_stash


def test_handoff_each_stage_reopen_and_replay_remains_frozen_until_unique_target_claim(tmp_path):
    fixture = RepositoryFactory(tmp_path, REAL).create(7, tracked=1, untracked=0)
    with fixture.open_db() as db:
        source, target, leases = _register_sessions(db, fixture.root)
        lease_epoch = leases.get("tracked/t-0000.txt").lease_epoch

    request_args = {
        "source_task": "leaf", "source_session": "source", "source_token": source["token"],
        "source_epoch": 1, "lease_epoch": lease_epoch,
        "target_task": "integration", "target_session": "target",
    }
    path = "tracked/t-0000.txt"
    checkpoint_ref = "refs/trellis/checkpoints/handoff"

    with fixture.open_db() as db:
        _, leases, runtime = _handoff_runtime(db, fixture.root)
        frozen = runtime.request(path, **request_args)
        assert frozen.state == "frozen" and runtime.request(path, **request_args) == frozen
        with pytest.raises(HandoffError):
            runtime.release(path, source_token=source["token"], source_epoch=1)
        assert leases.get(path).state == "frozen"

    with fixture.open_db() as db:
        _, leases, runtime = _handoff_runtime(db, fixture.root)
        checkpointed = runtime.checkpoint(path, checkpoint_ref, source_token=source["token"], source_epoch=1)
        assert runtime.checkpoint(path, checkpoint_ref, source_token=source["token"], source_epoch=1) == checkpointed
        with pytest.raises(HandoffError, match="checkpoint replay"):
            runtime.checkpoint(path, checkpoint_ref + "-drift", source_token=source["token"], source_epoch=1)
        assert checkpointed.frozen and leases.get(path).state == "frozen"

    with fixture.open_db() as db:
        _, leases, runtime = _handoff_runtime(db, fixture.root)
        reconciled = runtime.reconcile(path, source_token=source["token"], source_epoch=1)
        assert runtime.reconcile(path, source_token=source["token"], source_epoch=1) == reconciled
        with pytest.raises(HandoffError):
            runtime.accept(path, target_token=target["token"], target_epoch=1)
        assert reconciled.frozen and leases.get(path).state == "frozen"

    with fixture.open_db() as db:
        _, leases, runtime = _handoff_runtime(db, fixture.root)
        released = runtime.release(path, source_token=source["token"], source_epoch=1)
        assert runtime.release(path, source_token=source["token"], source_epoch=1) == released
        with pytest.raises(HandoffError):
            runtime.claim(path, target_token=target["token"], target_epoch=1, baseline_hash="baseline")
        assert released.frozen and leases.get(path).state == "handoff-released"

    with fixture.open_db() as db:
        _, leases, runtime = _handoff_runtime(db, fixture.root)
        accepted = runtime.accept(path, target_token=target["token"], target_epoch=1)
        assert runtime.accept(path, target_token=target["token"], target_epoch=1) == accepted
        assert accepted.frozen and leases.get(path).state == "handoff-released"

    with fixture.open_db() as db:
        _, leases, runtime = _handoff_runtime(db, fixture.root)
        claimed = runtime.claim(path, target_token=target["token"], target_epoch=1, baseline_hash="baseline")
        assert runtime.claim(path, target_token=target["token"], target_epoch=1, baseline_hash="baseline") == claimed
        with pytest.raises(HandoffError, match="baseline_hash"):
            runtime.claim(path, target_token=target["token"], target_epoch=1, baseline_hash="drift")
        lease = leases.get(path)
        assert claimed.state == "claimed" and not claimed.frozen
        assert (lease.owner_session, lease.owner_task, lease.mode, lease.state) == (
            "target", "integration", "shared", "active",
        )


def test_external_git_freeze_rescue_audit_and_break_glass_crash_matrix(tmp_path):
    fixture = RepositoryFactory(tmp_path, REAL).create(6, tracked=1, untracked=0)
    base = WatchIdentity("head-base", "refs-base", "index-base", "dirty-base")
    changed = WatchIdentity("head-changed", "refs-changed", "index-changed", "dirty-changed")
    unexpected = WatchIdentity("head-unexpected", "refs-unexpected", "index-unexpected", "dirty-unexpected")
    fixed = WatchIdentity("head-fixed", "refs-fixed", "index-fixed", "dirty-fixed")
    evidence: dict[str, object] = {}
    with fixture.open_db() as db:
        def fail_freeze(_reason, _evidence, conn):
            conn.execute(
                "INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at) "
                "VALUES ('freeze_partial','x',1,'{}',?)",
                (datetime.now(timezone.utc).isoformat(),),
            )
            raise RuntimeError("atomic freeze failed")

        failed = WatcherRuntime(
            db, fixture.root, freeze=fail_freeze,
            rescue_create=lambda reason: {"reason": reason, "verified": True},
            rescue_verify=lambda rescue: bool(rescue.get("verified")),
            session_validator=lambda _session, _epoch: True,
        )
        failed.initialize(base)
        assert failed.sample(changed).status == "suspected-external"
        assert failed.sample(changed).status == "recovery-required"
        assert db.conn.execute(
            "SELECT 1 FROM runtime_entities WHERE entity_type='freeze_partial'"
        ).fetchone() is None
        evidence["atomic_freeze"] = failed.projection()

        rescue_failed = WatcherRuntime(
            db, fixture.root, freeze=lambda _reason, _evidence, _conn: None,
            rescue_create=lambda reason: {"reason": reason, "verified": False},
            rescue_verify=lambda rescue: bool(rescue.get("verified")),
            session_validator=lambda _session, _epoch: True,
        )
        rescue_failed.initialize(base)
        rescue_failed.sample(changed)
        assert rescue_failed.sample(changed).status == "recovery-required"
        assert rescue_failed.projection()["frozen"] is True
        evidence["rescue_failure"] = rescue_failed.projection()

        watcher = WatcherRuntime(
            db, fixture.root, freeze=lambda _reason, _evidence, _conn: None,
            rescue_create=lambda reason: {"reason": reason, "verified": True},
            rescue_verify=lambda rescue: bool(rescue.get("verified")),
            session_validator=lambda session, epoch: session == "s" and epoch == 1,
        )
        watcher.initialize(base)
        watcher.sample(changed)
        assert watcher.sample(changed).status == "audit-required"
        assert watcher.audit({"head": True, "index": False}, approved=True, decision="accept").status == "recovery-required"
        assert watcher.audit(
            {"head": True, "index": True, "refs": True, "dirty": True},
            approved=True, decision="accept-and-rebase-state",
        ).status == "observing"

        watcher.sample(unexpected)
        assert watcher.sample(unexpected).status == "audit-required"
        envelopes = EnvelopeStore(db)
        break_glass = BreakGlassRuntime(watcher, envelopes)
        expires = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
        envelope = break_glass.authorize(
            actor="admin", session_id="s", fencing_epoch=1, reason="repair",
            argv=("git", "reset"), target_ref=None, expires_at=expires, confirmed=True,
        )
        with pytest.raises(EnvelopeError):
            envelopes.consume(
                envelope.envelope_id, repository=str(fixture.root), session_id="s", fencing_epoch=1,
                argv=("git", "clean"), target_ref=None,
            )
        envelopes.consume(
            envelope.envelope_id, repository=str(fixture.root), session_id="s", fencing_epoch=1,
            argv=("git", "reset"), target_ref=None,
        )
        with pytest.raises(EnvelopeError):
            envelopes.consume(
                envelope.envelope_id, repository=str(fixture.root), session_id="s", fencing_epoch=1,
                argv=("git", "reset"), target_ref=None,
            )
        assert break_glass.complete(
            envelope.envelope_id, exit_code=1, after=fixed, audit_checks={}, approved=False,
        ).status == "recovery-required"

        retry = break_glass.authorize(
            actor="admin", session_id="s", fencing_epoch=1, reason="retry repair",
            argv=("git", "reset"), target_ref=None, expires_at=expires, confirmed=True,
        )
        envelopes.consume(
            retry.envelope_id, repository=str(fixture.root), session_id="s", fencing_epoch=1,
            argv=("git", "reset"), target_ref=None,
        )
        assert break_glass.complete(
            retry.envelope_id, exit_code=0, after=fixed,
            audit_checks={"head": True, "index": True, "refs": True, "dirty": True}, approved=True,
        ).status == "observing"
        evidence["break_glass"] = watcher.projection()
    receipt = e2e_receipt("external-git-recovery", fixture, "p" * 64, evidence)
    assert receipt["result"] == "PASS" and receipt["evidence_digest"]
