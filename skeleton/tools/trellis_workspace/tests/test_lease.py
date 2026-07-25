from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools.trellis_workspace.db import RuntimeDatabase
from tools.trellis_workspace.dirty import GitChange, reconcile_dirty
from tools.trellis_workspace.handoff import HandoffError, HandoffRuntime
from tools.trellis_workspace.ipc import IPCRequest
from tools.trellis_workspace.lease import (
    LeaseConflictError, LeaseRuntime, PathNormalizer, PathValidationError, parse_implement_declarations,
)
from tools.trellis_workspace.session import FencedError, SessionRecord, TaskBinding
from tools.trellis_workspace.task_runtime import SessionTaskRuntime


NOW = datetime(2026, 7, 18, tzinfo=timezone.utc)
CLEAR = {"dirty": False, "pending_handoff": False, "pending_commit": False, "unknown": False}
@pytest.fixture
def env(tmp_path: Path):
    db = RuntimeDatabase(tmp_path / "runtime.db").open()
    db.migrate()
    sessions = SessionTaskRuntime(db, clock=lambda: NOW)
    leases = LeaseRuntime(db, sessions, tmp_path, clock=lambda: NOW)
    records = {
        "source": SessionRecord("source", "test", "1", "u", "source-token", 1, "active", NOW.isoformat(),
                                NOW.isoformat(), binding=TaskBinding("leaf", "leaf", "parent")),
        "other": SessionRecord("other", "test", "2", "u", "other-token", 1, "active", NOW.isoformat(),
                               NOW.isoformat(), binding=TaskBinding("other", "leaf", "parent")),
        "target": SessionRecord("target", "test", "3", "u", "target-token", 1, "active", NOW.isoformat(),
                                NOW.isoformat(), binding=TaskBinding("integration", "integration", "parent")),
    }
    with db.transaction() as conn:
        for record in records.values():
            sessions._save(conn, record)
    yield tmp_path, db, sessions, leases, records
    db.close()
def request(session, operation, **payload):
    payload.setdefault("token", session.token)
    payload.setdefault("blocking_flags", CLEAR)
    return IPCRequest(None, session.session_id, operation, session.fencing_epoch, payload)
def claim(db, leases, session, path="owned.txt", task="leaf", mode="private", baseline="base"):
    req = request(session, "lease.claim", path=path, task_id=task, mode=mode, baseline_hash=baseline)
    with db.transaction() as conn:
        return leases._claim(conn, req, session)
def declarations(root: Path, *paths: str):
    body = "、".join(f"`{path}`" for path in paths)
    return parse_implement_declarations(f"## 改动清单\n\n{body}\n\n## 下一节\n", PathNormalizer(root))


def test_path_normalization_declarations_and_symlink_escape(tmp_path: Path):
    normalizer = PathNormalizer(tmp_path)
    assert normalizer.normalize("Dir/File.lua").key == normalizer.normalize("dir/file.lua").key
    outside = tmp_path.parent / "outside.txt"
    for invalid in ("../escape", str(outside), str(tmp_path)):
        with pytest.raises(PathValidationError):
            normalizer.normalize(invalid)
    link = tmp_path / "link"
    try:
        link.symlink_to(tmp_path.parent, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(PathValidationError):
        normalizer.normalize("link/escape.txt")
    (tmp_path / "dir").mkdir()
    parsed = declarations(tmp_path, "a.txt", "dir/")
    assert parsed.declares(normalizer.normalize("a.txt"))
    assert parsed.directory_candidates([normalizer.normalize("dir/new.txt")]) == ("dir/new.txt",)
    assert not parsed.declares(normalizer.normalize("dir/new.txt"))
    for bad in (("*.txt",), ("a.txt", "A.txt"), ("ghost", "ghost/"), ("dir/", "dir/new.txt")):
        with pytest.raises(PathValidationError):
            declarations(tmp_path, *bad)
    plan = "## 改动清单\n\n`a.txt`\n\n1. reuse `implement.md`\n\n## 下一节\n"
    assert tuple(parse_implement_declarations(plan, normalizer).exact.values()) == ("a.txt",)
def test_lease_conflict_fencing_expiry_and_shared_role(env):
    root, db, _, leases, sessions = env
    first = claim(db, leases, sessions["source"])
    with pytest.raises(LeaseConflictError):
        claim(db, leases, sessions["other"], path="OWNED.txt", task="other")
    stale = request(sessions["source"], "lease.renew", path=first.path, lease_epoch=first.lease_epoch - 1)
    with db.transaction() as conn, pytest.raises(FencedError):
        leases._renew(conn, stale, sessions["source"])
    with db.transaction() as conn:
        leases._save(conn, replace(first, expires_at=(NOW - timedelta(seconds=1)).isoformat()))
    assert claim(db, leases, sessions["other"], task="other").lease_epoch == first.lease_epoch + 1
    with pytest.raises(Exception, match="integration"):
        claim(db, leases, sessions["source"], path="shared.txt", mode="shared")
    shared = claim(db, leases, sessions["target"], path="shared.txt", task="integration", mode="shared")
    assert shared.mode == "shared"
def test_dirty_classification_and_commit_contract(env):
    root, db, _, leases, sessions = env
    owned = claim(db, leases, sessions["source"])
    extra = claim(db, leases, sessions["source"], path="old.txt")
    declared = declarations(root, "owned.txt", "old.txt", "new.txt")
    auth = {"fencing_epoch": 1, "task_role": "leaf"}
    new_lease = replace(extra, path="new.txt", path_key="new.txt", lease_epoch=1)
    changes = [GitChange("modified", "owned.txt"), GitChange("renamed", "new.txt", "old.txt"),
               GitChange("added", "gen.txt", generated=True), GitChange("modified", "ignored", ignored=True),
               GitChange("modified", "module", submodule=True), GitChange("mystery", "owned.txt")]
    result = reconcile_dirty(changes, task_id="leaf", session_id="source", declarations=declared, **auth,
                             leases=[owned, extra, new_lease], normalizer=leases.paths, now=NOW)
    assert [entry.category for entry in result.entries] == ["owned", "owned", "generated", "conflict", "conflict", "conflict"]
    assert result.blocking_flags["unknown"] and not result.can_commit
    clean = reconcile_dirty([GitChange("deleted", "owned.txt")], task_id="leaf", session_id="source", **auth,
                            declarations=declared, leases=[owned], normalizer=leases.paths, now=NOW)
    assert clean.can_commit and clean.committable_paths == ("owned.txt",)
    for override in ({"pending_handoff": True}, {"fencing_epoch": 2}, {"task_role": "integration"}):
        blocked_auth = auth | override
        assert not reconcile_dirty([GitChange("modified", "owned.txt")], task_id="leaf", session_id="source",
                                   declarations=declared, leases=[owned], normalizer=leases.paths,
                                   now=NOW, **blocked_auth).can_commit
def test_handoff_persists_order_restarts_and_claims(env):
    _, db, sessions, leases, records = env
    source = claim(db, leases, records["source"])
    runtime = HandoffRuntime(db, sessions, leases, checkpoint_exists=lambda ref: ref == "cp:1",
                             reconciler=lambda handoff, lease: handoff.checkpoint_ref == "cp:1")
    args = dict(source_task="leaf", source_session="source", source_token="source-token", source_epoch=1,
                lease_epoch=source.lease_epoch, target_task="integration", target_session="target")
    frozen = runtime.request("owned.txt", **args)
    assert runtime.request("owned.txt", **args) == frozen
    assert frozen.frozen and leases.get("owned.txt").state == "frozen"
    with pytest.raises(FencedError):
        runtime.checkpoint("owned.txt", "cp:1", source_token="stale", source_epoch=1)
    with pytest.raises(HandoffError):
        runtime.release("owned.txt", source_token="source-token", source_epoch=1)
    with pytest.raises(HandoffError):
        runtime.checkpoint("owned.txt", "missing", source_token="source-token", source_epoch=1)
    checkpointed = runtime.checkpoint("owned.txt", "cp:1", source_token="source-token", source_epoch=1)
    assert runtime.checkpoint("owned.txt", "cp:1", source_token="source-token", source_epoch=1) == checkpointed
    restarted = HandoffRuntime(db, sessions, leases, checkpoint_exists=lambda _: True,
                               reconciler=lambda *_: True)
    reconciled = restarted.reconcile("owned.txt", source_token="source-token", source_epoch=1)
    assert restarted.reconcile("owned.txt", source_token="source-token", source_epoch=1) == reconciled
    released = restarted.release("owned.txt", source_token="source-token", source_epoch=1)
    assert restarted.release("owned.txt", source_token="source-token", source_epoch=1) == released
    with pytest.raises(FencedError):
        restarted.accept("owned.txt", target_token="stale", target_epoch=1)
    assert leases.get("owned.txt").state == "handoff-released" and restarted.get("owned.txt").frozen
    accepted = restarted.accept("owned.txt", target_token="target-token", target_epoch=1)
    assert restarted.accept("owned.txt", target_token="target-token", target_epoch=1) == accepted
    final = restarted.claim("owned.txt", target_token="target-token", target_epoch=1, baseline_hash="cp-hash")
    assert restarted.claim("owned.txt", target_token="target-token", target_epoch=1, baseline_hash="cp-hash") == final
    lease = leases.get("owned.txt")
    assert final.state == "claimed" and not final.frozen
    assert (lease.owner_session, lease.owner_task, lease.mode, lease.state) == ("target", "integration", "shared", "active")
def test_handoff_timeout_and_reconcile_failure_stay_frozen(env):
    _, db, sessions, leases, records = env
    source = claim(db, leases, records["source"])
    clock = [NOW]
    runtime = HandoffRuntime(db, sessions, leases, checkpoint_exists=lambda _: True,
                             reconciler=lambda *_: False, clock=lambda: clock[0], timeout=timedelta(seconds=1))
    runtime.request("owned.txt", source_task="leaf", source_session="source", source_token="source-token",
                    source_epoch=1, lease_epoch=source.lease_epoch, target_task="integration", target_session="target")
    with db.transaction() as conn: leases._save(conn, replace(leases.get("owned.txt"), expires_at=(NOW - timedelta(1)).isoformat()))
    with pytest.raises(LeaseConflictError): claim(db, leases, records["other"], task="other")
    runtime.checkpoint("owned.txt", "cp", source_token="source-token", source_epoch=1)
    with pytest.raises(HandoffError, match="reconciliation"):
        runtime.reconcile("owned.txt", source_token="source-token", source_epoch=1)
    assert runtime.get("owned.txt").state == "checkpointed" and leases.get("owned.txt").state == "frozen"
    clock[0] += timedelta(seconds=2)
    with pytest.raises(HandoffError, match="timed out"):
        runtime.reconcile("owned.txt", source_token="source-token", source_epoch=1)
    assert runtime.get("owned.txt").frozen and leases.get("owned.txt").state == "frozen"
