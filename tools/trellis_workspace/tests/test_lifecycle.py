from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

import tools.trellis_workspace.lifecycle as lifecycle
from tools.trellis_workspace.db import canonical_json
from tools.trellis_workspace.lifecycle import (
    LifecycleError,
    _registry_projection,
    _validate_projected_handoff,
    _verify_publication_result,
    apply_projection,
    build_consumption_plan,
    build_sidecar_inventory_document,
    legacy_sidecar_manifest,
    load_handoff,
    manifest_v1_inventory,
    mark_handoff_consumed,
    sidecar_permission_digest,
)


def _handoff(**overrides):
    value = {
        "schema_version": 1,
        "task": "source",
        "status": "pending",
        "consumer_task": "consumer",
        "created_at": "2026-01-01T00:00:00Z",
        "pre_live_hashes": {"live.txt": "before"},
        "post_live_hashes": {"live.txt": "after"},
        "changed_paths": ["live.txt"],
        "sidecar_count": 0,
        "sidecar_manifest_sha256": hashlib.sha256(b"").hexdigest(),
        "trellis_update_scan": {},
        "pending_registry_mismatches": [],
        "validation": {},
        "consume_contract": {},
    }
    value.update(overrides)
    return value


def _write_handoff(path: Path, **overrides):
    path.write_text(json.dumps(_handoff(**overrides)), encoding="utf-8")


def test_handoff_loader_is_exact_and_hashes_source(tmp_path: Path):
    path = tmp_path / "handoff.json"
    _write_handoff(path)
    value = load_handoff(path)
    assert value.status == "pending"
    assert value.source_hash == hashlib.sha256(canonical_json(_handoff()).encode()).hexdigest()
    malformed = _handoff(unknown=True)
    path.write_text(json.dumps(malformed), encoding="utf-8")
    with pytest.raises(LifecycleError):
        load_handoff(path)


def test_sidecar_inventory_and_legacy_manifest_are_distinct_but_reproducible(tmp_path: Path):
    (tmp_path / "a.new").write_bytes(b"a")
    backup = tmp_path / "x.backup-1"
    backup.mkdir()
    (backup / "nested.txt").write_bytes(b"b")
    inventory = manifest_v1_inventory(tmp_path)
    assert set(inventory) == {"a.new", "x.backup-1"}
    count, digest, rows = legacy_sidecar_manifest(tmp_path, inventory)
    assert count == 2 and digest == hashlib.sha256("\n".join(rows).encode()).hexdigest()
    assert rows[0].startswith("F a.new ")


def test_sidecar_permission_digest_is_independent_of_legacy_content_digest(tmp_path: Path):
    sidecar = tmp_path / "a.new"
    sidecar.write_bytes(b"a")
    inventory = manifest_v1_inventory(tmp_path)
    original_permission = sidecar_permission_digest(tmp_path, inventory)
    original_legacy = legacy_sidecar_manifest(tmp_path, inventory)[1]
    real_lstat = os.lstat
    with mock.patch(
        "tools.trellis_workspace.lifecycle.os.lstat",
        side_effect=lambda path: SimpleNamespace(st_mode=real_lstat(path).st_mode ^ 0o100),
    ):
        changed_permission = sidecar_permission_digest(tmp_path, inventory)
        changed_legacy = legacy_sidecar_manifest(tmp_path, inventory)[1]
    assert changed_permission != original_permission
    assert changed_legacy == original_legacy


def test_sidecar_inventory_excludes_claude_worktrees_and_requires_reviewed_disposition(tmp_path: Path):
    handoff = type("Handoff", (), {"source_hash": "source", "sidecar_manifest_sha256": "legacy", "task": "source"})()
    worktree_candidate = tmp_path / ".claude" / "worktrees" / "old" / "settings.json.new"
    worktree_candidate.parent.mkdir(parents=True)
    worktree_candidate.write_text("old\n", encoding="utf-8")
    document = build_sidecar_inventory_document(tmp_path, handoff)
    assert document["count"] == 0

    unknown_candidate = tmp_path / ".claude" / "commands" / "other.md.new"
    unknown_candidate.parent.mkdir(parents=True)
    unknown_candidate.write_text("candidate\n", encoding="utf-8")
    (tmp_path / ".claude" / "commands" / "other.md").write_text("local\n", encoding="utf-8")
    with pytest.raises(LifecycleError, match="reviewed disposition"):
        build_sidecar_inventory_document(tmp_path, handoff)


def test_apply_projection_is_fail_closed_without_coordinator(tmp_path: Path):
    with pytest.raises(LifecycleError, match="injection-only"):
        apply_projection(tmp_path, {"plan_hash": "x"})


def test_consumption_plan_rejects_forged_current_ref(tmp_path: Path, monkeypatch):
    handoff_path = tmp_path / "handoff.json"
    _write_handoff(handoff_path, consumer_task="consumer")
    monkeypatch.setattr(
        lifecycle,
        "verify_hardening",
        lambda *_args, **_kwargs: SimpleNamespace(current_ref="refs/heads/main"),
    )
    with pytest.raises(LifecycleError, match="verified symbolic ref"):
        build_consumption_plan(
            tmp_path,
            handoff_path=handoff_path,
            task_id="consumer",
            request_id="request",
            current_ref="refs/heads/forged",
        )


def test_projected_handoff_cannot_change_source_evidence(tmp_path: Path):
    path = tmp_path / "handoff.json"
    _write_handoff(path)
    source = load_handoff(path)
    projected = source.as_mapping()
    projected["status"] = "consumed"
    projected["consume_contract"] = {"receipt_id": "request"}
    projected["pre_live_hashes"] = {"live.txt": "forged"}
    plan = {
        "consumer_task": "consumer",
        "request_id": "request",
        "post_live_hashes": {"live.txt": "after"},
    }
    with pytest.raises(LifecycleError, match="source evidence"):
        _validate_projected_handoff(projected, plan, source)


def test_mark_handoff_consumed_rejects_empty_receipt_id(tmp_path: Path):
    path = tmp_path / "handoff.json"
    _write_handoff(path)
    with pytest.raises(LifecycleError, match="non-empty receipt id"):
        mark_handoff_consumed(path, receipt_id="")


def _public_plan(**overrides):
    value = {
        "schema_version": 1,
        "consumer_task": "consumer",
        "source_handoff_hash": "source",
        "work_commit": "work",
        "work_parent": "parent",
        "current_ref": "refs/heads/main",
        "current_head_before_apply": "old",
        "post_live_hashes": {"live.txt": "hash"},
        "registry_before_hash": "before",
        "registry_after_hash": "after",
        "publication_paths": ["a", "b"],
        "request_id": "request",
        "verification_commands": ["verify"],
        "plan_hash": "",
    }
    value.update(overrides)
    value["plan_hash"] = hashlib.sha256(
        canonical_json({key: item for key, item in value.items() if key != "plan_hash"}).encode()
    ).hexdigest()
    return value


def test_apply_projection_rejects_private_registry_tamper_before_publisher(tmp_path: Path):
    plan = _public_plan()
    plan["_registry_document"] = {
        "schema_version": 1,
        "source_commit": "source",
        "update_owner": "trellis-update-transaction",
        "entries": [],
        "registry_sha256": "forged",
    }
    called = False

    def publisher(_plan, _updates):
        nonlocal called
        called = True
        return {"status": "published"}

    with pytest.raises(LifecycleError, match="registry projection hash"):
        apply_projection(tmp_path, plan, publisher=publisher)
    assert called is False


def _receipt():
    from tools.trellis_workspace.receipt import CommitReceipt
    return CommitReceipt(
        "request", "request-hash", "consumer", "session", 1, "integration", "parent",
        ("a", "b"), {"a": 1, "b": 1}, {"a": "in-a", "b": "in-b"},
        {"a": "out-a", "b": "out-b"}, "checkpoint-ref", "checkpoint-object",
        "dirty", "validation", "refs/heads/main", "old", "new", "tree", "new", 1,
        "2026-01-01T00:00:00Z",
    )


def test_publication_result_requires_canonical_receipt_and_current_ref(monkeypatch, tmp_path: Path):
    receipt = _receipt()

    class Store:
        def verify(self, request_id):
            assert request_id == "request"
            return receipt

        @staticmethod
        def digest(_receipt):
            return "receipt-hash"

    plan = _public_plan(
        publication_paths=["a", "b"],
        current_head_before_apply="old",
    )
    result = {
        "status": "published",
        "receipt_id": "request",
        "receipt_hash": "receipt-hash",
        "current_ref": "refs/heads/main",
        "new_head": "new",
        "commit": "new",
    }
    monkeypatch.setattr(lifecycle, "_git", lambda *_args, **_kwargs: "new")
    _verify_publication_result(tmp_path, plan, result, Store())

    with pytest.raises(LifecycleError, match="receipt id"):
        _verify_publication_result(tmp_path, plan, {**result, "receipt_id": "other"}, Store())
    monkeypatch.setattr(lifecycle, "_git", lambda *_args, **_kwargs: "moved")
    with pytest.raises(LifecycleError, match="current ref"):
        _verify_publication_result(tmp_path, plan, result, Store())


def test_registry_projection_preserves_mixed_upstream_versions(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
    (root / "AGENTS.md").write_text("current\n", encoding="utf-8")
    launcher = root / ".claude" / "workspace-enter.cmd"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("launcher\n", encoding="utf-8")
    def digest(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    entries = [
        {
            "path": "AGENTS.md", "upstream_source": "trellis", "upstream_version": "0.6.4",
            "baseline_hash": "a" * 64, "local_hash": "b" * 64,
            "intent": "intentional-divergence", "owner": "owner", "allowed_divergence": True,
            "platform_mirrors": [], "verify_commands": ["verify"], "rollback": "revert",
            "last_update_task": None, "last_update_receipt": None,
        },
        {
            "path": ".claude/workspace-enter.cmd", "upstream_source": "tombstone",
            "upstream_version": "absent@1", "baseline_hash": "c" * 64, "local_hash": "d" * 64,
            "intent": "intentional-divergence", "owner": "owner", "allowed_divergence": True,
            "platform_mirrors": [], "verify_commands": ["verify"], "rollback": "revert",
            "last_update_task": None, "last_update_receipt": None,
        },
    ]
    registry = {"schema_version": 1, "source_commit": "source", "update_owner": "trellis-update-transaction",
                "entries": entries, "registry_sha256": ""}
    registry["registry_sha256"] = hashlib.sha256(canonical_json({k: v for k, v in registry.items() if k != "registry_sha256"}).encode()).hexdigest()
    reg_path = root / ".harness" / "shared" / "local-forks.json"
    reg_path.parent.mkdir(parents=True)
    reg_path.write_text(json.dumps(registry), encoding="utf-8")
    handoff = type("Handoff", (), {
        "pending_registry_mismatches": (
            {"path": "AGENTS.md", "registry_local_hash": "b" * 64, "working_tree_hash": "old", "introduced_by_task": False},
            {"path": ".claude/workspace-enter.cmd", "registry_local_hash": "d" * 64,
             "working_tree_hash": digest(launcher), "introduced_by_task": True},
        )
    })()
    projection, assessments, debt = _registry_projection(root, handoff, task_id="consumer", receipt_id="receipt")
    assert {item["upstream_version"] for item in projection["entries"]} == {"0.6.4", "absent@1"}
    assert debt == ("AGENTS.md",)
    assert all(item.entry.last_update_receipt is None for item in assessments)
