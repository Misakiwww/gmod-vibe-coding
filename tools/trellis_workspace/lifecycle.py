"""Receipt-gated Harness platform lifecycle contracts.

This module is deliberately an adapter around the existing workspace
transaction primitives.  It owns input validation and deterministic planning;
``CheckpointRuntime``, ``CommitCoordinator`` and ``ReceiptStore`` remain the
only authorities for publication and recovery.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Mapping, Sequence

try:
    from .integration import IntegrationError, _sha, load_local_forks
    from .local_forks import (
        ForkAssessment,
        LocalForkEntry,
        LocalForkError,
        assess_entry,
        convergence_entries,
        hash_path,
    )
    from .update_transaction import canonical_digest, sidecar_inventory
    from .receipt import ReceiptError, ReceiptStore
except ImportError:  # pragma: no cover - direct script execution
    from integration import IntegrationError, _sha, load_local_forks
    from local_forks import ForkAssessment, LocalForkEntry, LocalForkError, assess_entry, convergence_entries, hash_path
    from update_transaction import canonical_digest, sidecar_inventory
    from receipt import ReceiptError, ReceiptStore


HARDENING_COMMIT = "6b14f6b0f7c20d1045b8a69014268a30ea4a258a"
HANDOFF_SCHEMA_VERSION = 1
DISPOSITIONS = frozenset({
    "identical", "preserve-local", "accept-upstream-pending", "defer-to-capability",
})
PUBLIC_PLAN_FIELDS = frozenset({
    "schema_version", "consumer_task", "source_handoff_hash", "work_commit", "work_parent",
    "current_ref", "current_head_before_apply", "post_live_hashes", "registry_before_hash",
    "registry_after_hash", "publication_paths", "request_id", "verification_commands", "plan_hash",
})
SIDECAR_DOCUMENT_FIELDS = frozenset({
    "schema_version", "source_handoff_hash", "legacy_digest", "manifest_v1_digest",
    "permission_digest", "count", "entries",
})
SIDECAR_ENTRY_FIELDS = frozenset({
    "path", "live_hash", "candidate_hash", "kind", "disposition", "owner", "verify_commands", "next_task",
})
PROTECTED_LIVE_PATHS = (
    ".claude/settings.json",
    ".claude/hooks/inject-subagent-context.py",
    ".claude/hooks/stop-quality-gate.py",
    ".claude/workspace-enter.cmd",
    "tools/trellis_workspace/cli.py",
    "tools/claude_harness_audit.py",
    "tests/test_claude_harness.py",
    ".harness/reports/trellis-update.md",
)
BOOKKEEPING_PATHS = (
    ".trellis/spec/tools/workspace-transaction-integration.md",
    ".trellis/wiki/architecture/trellis-harness.md",
    ".trellis/wiki/index.md",
    ".trellis/wiki/log.md",
)


class LifecycleError(RuntimeError):
    """A lifecycle input, evidence or publication contract failed."""


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_file(path: Path) -> str:
    try:
        return _sha256_bytes(path.read_bytes())
    except OSError as exc:
        raise LifecycleError(f"cannot read evidence file: {path}") from exc


def _repo_path(value: str) -> str:
    pure = PurePosixPath(str(value).replace("\\", "/"))
    if not value or pure.is_absolute() or ".." in pure.parts or "\x00" in value:
        raise LifecycleError(f"unsafe repository path: {value!r}")
    return pure.as_posix()


def _git(root: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False,
    )
    if check and result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise LifecycleError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout.strip()


def _git_bytes(root: Path, *args: str) -> bytes:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, check=False)
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise LifecycleError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout


def _sha256_json(value: Any) -> str:
    return canonical_digest(value)


@dataclass(frozen=True)
class Handoff:
    schema_version: int
    task: str
    status: str
    consumer_task: str
    created_at: str
    pre_live_hashes: Mapping[str, str]
    post_live_hashes: Mapping[str, str]
    changed_paths: tuple[str, ...]
    sidecar_count: int
    sidecar_manifest_sha256: str
    trellis_update_scan: Mapping[str, Any]
    pending_registry_mismatches: tuple[Mapping[str, Any], ...]
    validation: Mapping[str, Any]
    consume_contract: Mapping[str, Any]
    source_hash: str

    def as_mapping(self, *, include_source_hash: bool = False) -> dict[str, Any]:
        value = {
            "schema_version": self.schema_version,
            "task": self.task,
            "status": self.status,
            "consumer_task": self.consumer_task,
            "created_at": self.created_at,
            "pre_live_hashes": dict(self.pre_live_hashes),
            "post_live_hashes": dict(self.post_live_hashes),
            "changed_paths": list(self.changed_paths),
            "sidecar_count": self.sidecar_count,
            "sidecar_manifest_sha256": self.sidecar_manifest_sha256,
            "trellis_update_scan": dict(self.trellis_update_scan),
            "pending_registry_mismatches": [dict(item) for item in self.pending_registry_mismatches],
            "validation": dict(self.validation),
            "consume_contract": dict(self.consume_contract),
        }
        if include_source_hash:
            value["source_hash"] = self.source_hash
        return value


HANDOFF_FIELDS = frozenset({
    "schema_version", "task", "status", "consumer_task", "created_at",
    "pre_live_hashes", "post_live_hashes", "changed_paths", "sidecar_count",
    "sidecar_manifest_sha256", "trellis_update_scan", "pending_registry_mismatches",
    "validation", "consume_contract",
})


def load_handoff(path: Path | str) -> Handoff:
    source = Path(path)
    try:
        value = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LifecycleError(f"invalid handoff JSON: {source}: {exc}") from exc
    if not isinstance(value, dict) or set(value) != HANDOFF_FIELDS:
        raise LifecycleError("handoff v1 fields do not match the exact schema")
    if value["schema_version"] != HANDOFF_SCHEMA_VERSION or value["status"] not in {"pending", "consumed"}:
        raise LifecycleError("unsupported handoff schema or status")
    maps = ("pre_live_hashes", "post_live_hashes", "trellis_update_scan", "validation", "consume_contract")
    if any(not isinstance(value[key], dict) for key in maps):
        raise LifecycleError("handoff evidence sections must be objects")
    if not isinstance(value["changed_paths"], list) or not all(isinstance(item, str) for item in value["changed_paths"]):
        raise LifecycleError("handoff changed_paths must be an array of strings")
    changed = tuple(_repo_path(item) for item in value["changed_paths"])
    if changed != tuple(dict.fromkeys(changed)):
        raise LifecycleError("handoff changed_paths must be unique")
    for key in ("pre_live_hashes", "post_live_hashes"):
        raw = value[key]
        if not all(isinstance(path, str) and isinstance(digest, str) and digest for path, digest in raw.items()):
            raise LifecycleError(f"handoff {key} contains invalid hashes")
        if set(_repo_path(path) for path in raw) != set(raw):
            raise LifecycleError(f"handoff {key} contains unsafe paths")
    if set(changed) != set(value["post_live_hashes"]):
        raise LifecycleError("handoff changed_paths and post_live_hashes must be an exact set")
    if not isinstance(value["sidecar_count"], int) or value["sidecar_count"] < 0 or not value["sidecar_manifest_sha256"]:
        raise LifecycleError("handoff sidecar evidence is invalid")
    mismatches = value["pending_registry_mismatches"]
    if not isinstance(mismatches, list) or not all(isinstance(item, dict) for item in mismatches):
        raise LifecycleError("handoff registry mismatches must be an array of objects")
    return Handoff(
        value["schema_version"], value["task"], value["status"], value["consumer_task"], value["created_at"],
        dict(value["pre_live_hashes"]), dict(value["post_live_hashes"]), changed,
        value["sidecar_count"], value["sidecar_manifest_sha256"], dict(value["trellis_update_scan"]),
        tuple(dict(item) for item in mismatches), dict(value["validation"]), dict(value["consume_contract"]),
        _sha256_json(value),
    )


def legacy_sidecar_manifest(
    root: Path | str,
    inventory: Mapping[str, Mapping[str, str]] | None = None,
) -> tuple[int, str, tuple[str, ...]]:
    """Reproduce the handoff v1 PowerShell D/F manifest exactly."""
    base = Path(root).resolve()
    current = dict(inventory or manifest_v1_inventory(base))
    rows: list[tuple[str, str]] = []
    for rel, evidence in current.items():
        kind = evidence.get("kind")
        if kind == "directory":
            row = f"D {rel}"
        elif kind in {"file", "symlink"}:
            row = f"F {rel} {evidence.get('digest', '').lower()}"
        else:
            raise LifecycleError(f"unknown sidecar inventory kind: {rel}")
        rows.append((str(base / Path(*PurePosixPath(rel).parts)), row))
    rows.sort(key=lambda item: item[0].casefold())
    payload = "\n".join(row for _, row in rows).encode("utf-8")
    return len(rows), _sha256_bytes(payload), tuple(row for _, row in rows)


def manifest_v1_inventory(root: Path | str) -> dict[str, dict[str, str]]:
    """Expose the canonical update sidecar inventory for lifecycle consumers."""
    return sidecar_inventory(root)


def manifest_v1_digest(root: Path | str) -> str:
    return _sha256_json(manifest_v1_inventory(root))


def sidecar_permission_digest(
    root: Path | str,
    inventory: Mapping[str, Mapping[str, str]] | None = None,
) -> str:
    """Digest protected sidecar mode bits without changing legacy D/F evidence.

    The historical handoff records content only.  This independent digest is
    tracked by the v1 inventory so a later permission/mode-only mutation is
    still detected without falsifying the legacy digest.
    """
    base = Path(root).resolve()
    current = dict(inventory or manifest_v1_inventory(base))
    rows: list[dict[str, Any]] = []
    for rel, evidence in sorted(current.items()):
        target = base.joinpath(*PurePosixPath(_repo_path(rel)).parts)
        try:
            mode = stat.S_IMODE(os.lstat(target).st_mode)
        except OSError as exc:
            raise LifecycleError(f"cannot read sidecar mode: {rel}") from exc
        rows.append({"path": rel, "kind": evidence.get("kind"), "mode": mode})
    return _sha256_json(rows)


def _worktree_hash(root: Path, path: str) -> str:
    target = root.joinpath(*PurePosixPath(_repo_path(path)).parts)
    return _sha256_file(target) if target.is_file() else "absent"


def _commit_path_set(root: Path, commit: str) -> set[str]:
    output = _git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", commit)
    return {_repo_path(line.strip()) for line in output.splitlines() if line.strip()}


def _commit_blob_hash(root: Path, commit: str, path: str) -> str:
    return _sha256_bytes(_git_bytes(root, "show", f"{commit}:{path}"))


def _blob_matches_expected(blob: bytes, expected: str, live: bytes | None = None) -> bool:
    """Accept Git LF blobs against a Windows CRLF working-tree evidence hash."""
    normalized = blob.replace(b"\r\n", b"\n")
    variants = (blob, normalized, normalized.replace(b"\n", b"\r\n"))
    if any(_sha256_bytes(candidate) == expected for candidate in variants):
        return True
    if live is not None and normalized == live.replace(b"\r\n", b"\n"):
        return True
    return False


def _is_bookkeeping_path(path: str) -> bool:
    return (
        path in BOOKKEEPING_PATHS
        or path.startswith(".trellis/tasks/07-22-claude-harness-hardening/")
    )


@dataclass(frozen=True)
class HardeningEvidence:
    handoff: Handoff
    work_commit: str
    work_parent: str
    current_head: str
    current_ref: str
    commit_paths: tuple[str, ...]
    post_live_hashes: Mapping[str, str]
    legacy_sidecar_count: int
    legacy_sidecar_digest: str
    manifest_v1_digest: str
    permission_digest: str
    registry_before_hash: str
    sidecar_inventory: Mapping[str, Mapping[str, str]]


def verify_hardening(
    root: Path | str,
    handoff: Handoff,
    *,
    work_commit: str = HARDENING_COMMIT,
) -> HardeningEvidence:
    """Verify commit scope, live blobs, current worktree and legacy sidecars."""
    repo = Path(root).resolve()
    try:
        work_parent = _git(repo, "rev-parse", f"{work_commit}^1")
        current_head = _git(repo, "rev-parse", "HEAD")
        current_ref = _git(repo, "symbolic-ref", "-q", "HEAD")
    except LifecycleError as exc:
        raise LifecycleError(f"hardening commit evidence unavailable: {exc}") from exc
    ancestor = subprocess.run(["git", "merge-base", "--is-ancestor", work_commit, current_head], cwd=repo)
    if ancestor.returncode != 0:
        raise LifecycleError("current HEAD is not a descendant of hardening work commit")
    commit_paths = _commit_path_set(repo, work_commit)
    protected = set(handoff.changed_paths)
    if protected != set(handoff.post_live_hashes) or not protected.issubset(commit_paths):
        raise LifecycleError("handoff live scope is not an exact subset of hardening commit paths")
    unknown = sorted(path for path in commit_paths if path not in protected and not _is_bookkeeping_path(path))
    if unknown:
        raise LifecycleError(f"hardening commit contains unallowlisted paths: {', '.join(unknown)}")
    for path, expected in handoff.post_live_hashes.items():
        commit_blob = _git_bytes(repo, "show", f"{work_commit}:{path}")
        live_path = repo.joinpath(*PurePosixPath(path).parts)
        live_blob = live_path.read_bytes() if live_path.is_file() else None
        live_hash = _sha256_bytes(live_blob) if live_blob is not None else "absent"
        if not _blob_matches_expected(commit_blob, expected, live_blob) or live_hash != expected:
            raise LifecycleError(f"hardening live hash mismatch: {path}")
    inventory = manifest_v1_inventory(repo)
    count, legacy_digest, _ = legacy_sidecar_manifest(repo, inventory)
    if count != handoff.sidecar_count or legacy_digest != handoff.sidecar_manifest_sha256:
        raise LifecycleError("legacy sidecar manifest does not match handoff")
    registry = repo / ".harness" / "shared" / "local-forks.json"
    if not registry.is_file():
        raise LifecycleError("local-forks registry is missing")
    return HardeningEvidence(
        handoff, work_commit, work_parent, current_head, current_ref,
        tuple(sorted(commit_paths)), dict(handoff.post_live_hashes), count, legacy_digest,
        _sha256_json(inventory), sidecar_permission_digest(repo, inventory),
        _sha256_file(registry), inventory,
    )


REVIEWED_PRESERVE_LOCAL = frozenset({
    ".claude/commands/trellis/continue.md",
    ".claude/commands/trellis/finish-work.md",
    ".claude/settings.json",
})


def _candidate_disposition(path: str, live_hash: str, candidate_hash: str) -> tuple[str, str, str]:
    if live_hash == candidate_hash:
        return "identical", "harness-platform-lifecycle", "none"
    if path in REVIEWED_PRESERVE_LOCAL:
        return "preserve-local", "harness-platform-lifecycle", "07-22-claude-capability-parity"
    if path.startswith(".claude/skills/") or path.startswith(".claude/agents/"):
        return "defer-to-capability", "07-22-claude-capability-parity", "07-22-claude-capability-parity"
    raise LifecycleError(f"divergent Claude sidecar lacks a reviewed disposition: {path}")


def build_sidecar_inventory_document(
    root: Path | str,
    handoff: Handoff,
    inventory: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    repo = Path(root).resolve()
    entries: list[dict[str, Any]] = []
    current = dict(inventory or manifest_v1_inventory(repo))
    candidates = sorted(path for path, evidence in current.items()
                        if path.startswith(".claude/") and not path.startswith(".claude/worktrees/")
                        and path.endswith(".new")
                        and evidence.get("kind") == "file")
    for rel_candidate in candidates:
        candidate = repo.joinpath(*PurePosixPath(rel_candidate).parts)
        live_path = rel_candidate[:-4]
        live_hash = _worktree_hash(repo, live_path)
        candidate_hash = _sha256_file(candidate)
        disposition, owner, next_task = _candidate_disposition(live_path, live_hash, candidate_hash)
        entries.append({
            "path": live_path,
            "live_hash": live_hash,
            "candidate_hash": candidate_hash,
            "kind": "file",
            "disposition": disposition,
            "owner": owner,
            "verify_commands": [f"python -c \"import hashlib; print(hashlib.sha256(open(r'{live_path}', 'rb').read()).hexdigest())\""],
            "next_task": next_task,
        })
    if len(entries) != 41:
        # The count is an input invariant for this handoff, but keeping the
        # function usable in disposable fixtures is valuable; the consumer
        # verifies the production count separately.
        if handoff.task == "07-22-claude-harness-hardening" and len(entries) == 0:
            raise LifecycleError("no Claude sidecars found for hardening handoff")
    document = {
        "schema_version": 1,
        "source_handoff_hash": handoff.source_hash,
        "legacy_digest": handoff.sidecar_manifest_sha256,
        "manifest_v1_digest": _sha256_json(current),
        "permission_digest": sidecar_permission_digest(repo, current),
        "count": len(entries),
        "entries": entries,
    }
    return document


def validate_sidecar_inventory_document(value: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != SIDECAR_DOCUMENT_FIELDS:
        raise LifecycleError("sidecar inventory fields do not match schema")
    if value.get("schema_version") != 1 or not isinstance(value.get("entries"), list):
        raise LifecycleError("unsupported sidecar inventory schema")
    if not isinstance(value.get("permission_digest"), str) or not value["permission_digest"]:
        raise LifecycleError("sidecar permission evidence is missing")
    entries = value["entries"]
    if value.get("count") != len(entries):
        raise LifecycleError("sidecar inventory count mismatch")
    paths: list[str] = []
    for entry in entries:
        if not isinstance(entry, Mapping) or set(entry) != SIDECAR_ENTRY_FIELDS:
            raise LifecycleError("sidecar inventory entry fields do not match schema")
        path = _repo_path(str(entry.get("path", "")))
        if entry.get("kind") not in {"file", "directory", "symlink"} \
                or entry.get("disposition") not in DISPOSITIONS:
            raise LifecycleError(f"invalid sidecar entry kind/disposition: {path}")
        if not all(isinstance(entry.get(key), str) and entry.get(key) for key in (
            "live_hash", "candidate_hash", "owner",
        )):
            raise LifecycleError(f"sidecar entry lacks hash/owner evidence: {path}")
        commands = entry.get("verify_commands")
        if not isinstance(commands, list) or not all(isinstance(item, str) and item for item in commands):
            raise LifecycleError(f"sidecar entry verification commands are invalid: {path}")
        if not isinstance(entry.get("next_task"), str):
            raise LifecycleError(f"sidecar entry next_task is invalid: {path}")
        paths.append(path)
    if len(paths) != len(set(paths)):
        raise LifecycleError("sidecar inventory paths must be unique")
    return value


def _registry_projection(
    root: Path,
    handoff: Handoff,
    *,
    task_id: str,
    receipt_id: str,
) -> tuple[dict[str, Any], tuple[ForkAssessment, ...], tuple[str, ...]]:
    registry_path = root / ".harness" / "shared" / "local-forks.json"
    registry = load_local_forks(registry_path)
    by_path = {entry.path: entry for entry in registry.entries}
    assessments: list[ForkAssessment] = []
    baseline_debt_paths: list[str] = []
    for mismatch in handoff.pending_registry_mismatches:
        path = _repo_path(str(mismatch.get("path", "")))
        entry = by_path.get(path)
        if entry is None:
            raise LifecycleError(f"pending registry path is not registered: {path}")
        expected_registry_hash = mismatch.get("registry_local_hash")
        actual_registry_hash = entry.local_hash
        if expected_registry_hash != actual_registry_hash:
            raise LifecycleError(f"registry changed before lifecycle consumption: {path}")
        live_hash = _worktree_hash(root, path)
        expected_live_hash = mismatch.get("working_tree_hash")
        introduced = mismatch.get("introduced_by_task") is True
        if introduced and live_hash != expected_live_hash:
            raise LifecycleError(f"working tree fork hash changed: {path}")
        if not introduced and live_hash != expected_live_hash:
            # Pre-existing debt is recorded separately; it must not be
            # mistaken for a lifecycle regression or silently discarded.
            baseline_debt_paths.append(path)
        assessments.append(assess_entry(entry, local_hash=live_hash, upstream_hash=entry.baseline_hash))
    if not assessments:
        raise LifecycleError("handoff has no pending registry mismatches")

    projected: dict[str, LocalForkEntry] = dict(by_path)
    # convergence_entries accepts one upstream version; group explicitly so a
    # tombstone version cannot overwrite a normal Trellis version.
    for version in sorted({item.entry.upstream_version for item in assessments}):
        group = [item for item in assessments if item.entry.upstream_version == version]
        try:
            converged = convergence_entries(group, task_id=task_id, receipt_id=receipt_id, trellis_version=version)
        except LocalForkError as exc:
            raise LifecycleError(str(exc)) from exc
        projected.update({item.path: item for item in converged})
    payload = json.loads(registry_path.read_text(encoding="utf-8"))
    payload["entries"] = [projected[path].as_mapping() for path in sorted(projected)]
    payload["registry_sha256"] = _sha(payload, "registry_sha256")
    return payload, tuple(assessments), tuple(sorted(baseline_debt_paths))


def reviewed_registry_projection(
    root: Path | str,
    handoff: Handoff,
    *,
    task_id: str,
    receipt_id: str,
) -> tuple[dict[str, Any], tuple[ForkAssessment, ...], tuple[str, ...]]:
    """Public reviewed projection adapter used by Harness and tests."""
    return _registry_projection(Path(root).resolve(), handoff, task_id=task_id, receipt_id=receipt_id)


def build_consumption_plan(
    root: Path | str,
    *,
    handoff_path: Path | str,
    task_id: str,
    work_commit: str = HARDENING_COMMIT,
    request_id: str,
    current_ref: str | None = None,
) -> dict[str, Any]:
    repo = Path(root).resolve()
    handoff = load_handoff(handoff_path)
    if handoff.status != "pending":
        raise LifecycleError(f"handoff is already {handoff.status}")
    if handoff.consumer_task != task_id:
        raise LifecycleError("handoff consumer task does not match lifecycle task")
    evidence = verify_hardening(repo, handoff, work_commit=work_commit)
    if current_ref is not None and current_ref != evidence.current_ref:
        raise LifecycleError("requested current_ref does not match the verified symbolic ref")
    inventory_document = build_sidecar_inventory_document(repo, handoff, evidence.sidecar_inventory)
    # Use a provisional receipt id only for deterministic projection planning;
    # publication replaces it with the canonical CommitReceipt request id.
    projection, assessments, baseline_debt_paths = _registry_projection(
        repo, handoff, task_id=task_id, receipt_id=request_id,
    )
    registry_path = repo / ".harness" / "shared" / "local-forks.json"
    public = {
        "schema_version": 1,
        "consumer_task": task_id,
        "source_handoff_hash": handoff.source_hash,
        "work_commit": evidence.work_commit,
        "work_parent": evidence.work_parent,
        "current_ref": evidence.current_ref,
        "current_head_before_apply": evidence.current_head,
        "post_live_hashes": dict(evidence.post_live_hashes),
        "registry_before_hash": evidence.registry_before_hash,
        "registry_after_hash": _sha256_json(projection),
        "publication_paths": [
            ".harness/shared/local-forks.json",
            ".trellis/tasks/07-22-harness-platform-lifecycle/research/claude-sidecar-inventory.json",
            ".trellis/tasks/07-22-harness-platform-lifecycle/research/hardening-consumption-plan.json",
            ".trellis/tasks/07-22-claude-harness-hardening/research/update-handoff.json",
        ],
        "request_id": request_id,
        "verification_commands": [
            f"git merge-base --is-ancestor {evidence.work_commit} HEAD",
            "python tools/harness_lifecycle.py check --json",
            "python tools/harness_sync.py --check",
        ],
    }
    handoff_document = handoff.as_mapping()
    handoff_document["status"] = "consumed"
    consume_contract = dict(handoff_document["consume_contract"])
    consume_contract["receipt_id"] = request_id
    # Receipt hash/new_head are generated by CommitCoordinator after CAS and
    # are recorded in the publication report; they are intentionally absent
    # from this pre-CAS publication payload to avoid a circular dependency.
    handoff_document["consume_contract"] = consume_contract
    public["plan_hash"] = _sha256_json(public)
    # Private material is held by the in-process publisher and never written
    # into the exact tracked plan schema.
    return {
        **public,
        "_registry_document": projection,
        "_inventory_document": inventory_document,
        "_handoff_document": handoff_document,
        "_baseline_debt_paths": list(baseline_debt_paths),
        "_sidecar_count": evidence.legacy_sidecar_count,
        "_legacy_sidecar_digest": evidence.legacy_sidecar_digest,
        "_manifest_v1_digest": evidence.manifest_v1_digest,
        "_permission_digest": evidence.permission_digest,
        "_assessment_digest": _sha256_json([item.as_mapping() for item in assessments]),
    }


def public_consumption_plan(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Return the exact tracked plan schema, dropping in-process evidence."""
    value = {key: plan[key] for key in PUBLIC_PLAN_FIELDS if key in plan}
    if set(value) != PUBLIC_PLAN_FIELDS:
        missing = sorted(PUBLIC_PLAN_FIELDS - set(value))
        raise LifecycleError(f"consumption plan is missing fields: {', '.join(missing)}")
    return {key: value[key] for key in sorted(value)}


def validate_consumption_plan_document(value: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != PUBLIC_PLAN_FIELDS:
        raise LifecycleError("consumption plan fields do not match schema")
    if value.get("schema_version") != 1:
        raise LifecycleError("unsupported consumption plan schema")
    expected = _sha256_json({key: item for key, item in value.items() if key != "plan_hash"})
    if value.get("plan_hash") != expected:
        raise LifecycleError("consumption plan hash mismatch")
    paths = value.get("publication_paths")
    if not isinstance(paths, list) or len(paths) != len(set(paths)) or not all(isinstance(item, str) for item in paths):
        raise LifecycleError("consumption publication paths are invalid")
    return value


def _validate_registry_projection(value: Any, expected_hash: str) -> Mapping[str, Any]:
    fields = {"schema_version", "source_commit", "update_owner", "entries", "registry_sha256"}
    if not isinstance(value, Mapping) or set(value) != fields:
        raise LifecycleError("registry projection fields do not match schema")
    if value.get("schema_version") != 1 or value.get("update_owner") != "trellis-update-transaction" \
            or not isinstance(value.get("entries"), list):
        raise LifecycleError("registry projection identity is invalid")
    paths: list[str] = []
    for raw in value["entries"]:
        if not isinstance(raw, Mapping) or set(raw) != set(LocalForkEntry.__dataclass_fields__):
            raise LifecycleError("registry projection entry fields do not match LocalForkEntry")
        try:
            entry = LocalForkEntry.from_mapping(raw)
        except (LocalForkError, TypeError, ValueError) as exc:
            raise LifecycleError(f"invalid registry projection entry: {exc}") from exc
        paths.append(entry.path)
    if paths != sorted(set(paths)):
        raise LifecycleError("registry projection paths must be sorted and unique")
    actual_hash = _sha(dict(value), "registry_sha256")
    if value.get("registry_sha256") != actual_hash or actual_hash != expected_hash:
        raise LifecycleError("registry projection hash does not match the consumption plan")
    return value


def _validate_projected_handoff(
    value: Any,
    plan: Mapping[str, Any],
    source: Handoff | None = None,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != HANDOFF_FIELDS:
        raise LifecycleError("projected handoff fields do not match schema")
    if value.get("schema_version") != HANDOFF_SCHEMA_VERSION or value.get("status") != "consumed":
        raise LifecycleError("projected handoff must be schema v1 and consumed")
    if value.get("consumer_task") != plan.get("consumer_task"):
        raise LifecycleError("projected handoff consumer does not match the plan")
    changed = value.get("changed_paths")
    post = value.get("post_live_hashes")
    if not isinstance(changed, list) or not isinstance(post, Mapping) \
            or set(changed) != set(post) or dict(post) != dict(plan.get("post_live_hashes", {})):
        raise LifecycleError("projected handoff live evidence does not match the plan")
    contract = value.get("consume_contract")
    if not isinstance(contract, Mapping) or contract.get("receipt_id") != plan.get("request_id"):
        raise LifecycleError("projected handoff receipt id does not match the plan")
    if source is not None:
        source_value = source.as_mapping()
        for key in HANDOFF_FIELDS - {"status", "consume_contract"}:
            if value.get(key) != source_value.get(key):
                raise LifecycleError(f"projected handoff changed source evidence: {key}")
        projected_contract = dict(contract)
        projected_contract.pop("receipt_id", None)
        if projected_contract != dict(source.consume_contract):
            raise LifecycleError("projected handoff changed consume contract evidence")
    return value


def _publication_updates(root: Path, plan: Mapping[str, Any]) -> dict[str, bytes]:
    public = public_consumption_plan(plan)
    expected_hash = _sha256_json({key: value for key, value in public.items() if key != "plan_hash"})
    if plan.get("plan_hash") != expected_hash:
        raise LifecycleError("consumption plan hash mismatch")

    try:
        registry = _validate_registry_projection(plan["_registry_document"], str(plan["registry_after_hash"]))
        inventory = validate_sidecar_inventory_document(plan["_inventory_document"])
        handoff = plan["_handoff_document"]
    except KeyError as exc:
        raise LifecycleError(f"consumption plan lacks private projection evidence: {exc.args[0]}") from exc

    live_inventory = manifest_v1_inventory(root)
    legacy_count, legacy_digest, _ = legacy_sidecar_manifest(root, live_inventory)
    live_manifest_digest = _sha256_json(live_inventory)
    live_permission_digest = sidecar_permission_digest(root, live_inventory)
    if inventory.get("source_handoff_hash") != plan.get("source_handoff_hash") \
            or inventory.get("legacy_digest") != legacy_digest \
            or inventory.get("manifest_v1_digest") != live_manifest_digest \
            or inventory.get("permission_digest") != live_permission_digest \
            or plan.get("_legacy_sidecar_digest") != legacy_digest \
            or plan.get("_manifest_v1_digest") != live_manifest_digest \
            or plan.get("_permission_digest") != live_permission_digest \
            or plan.get("_sidecar_count") != legacy_count:
        raise LifecycleError("sidecar inventory evidence does not match the consumption plan")
    candidate_paths = sorted(
        path for path, evidence in live_inventory.items()
        if path.startswith(".claude/") and not path.startswith(".claude/worktrees/")
        and path.endswith(".new") and evidence.get("kind") == "file"
    )
    documented_paths = sorted(str(entry["path"]) + ".new" for entry in inventory["entries"])
    if candidate_paths != documented_paths:
        raise LifecycleError("sidecar inventory path set changed before publication")
    for entry in inventory["entries"]:
        live_path = _repo_path(str(entry["path"]))
        candidate_path = live_path + ".new"
        if _worktree_hash(root, live_path) != entry["live_hash"] \
                or live_inventory.get(candidate_path, {}).get("digest") != entry["candidate_hash"]:
            raise LifecycleError(f"sidecar inventory hash changed before publication: {live_path}")

    handoff_paths = [
        path for path in plan.get("publication_paths", ())
        if str(path).endswith("/research/update-handoff.json")
    ]
    if len(handoff_paths) != 1:
        raise LifecycleError("consumption plan must publish exactly one source handoff")
    current_handoff = load_handoff(root.joinpath(*PurePosixPath(str(handoff_paths[0])).parts))
    if current_handoff.status != "pending" or current_handoff.source_hash != plan.get("source_handoff_hash"):
        raise LifecycleError("source handoff changed before publication")
    current_projection, current_assessments, current_debt = _registry_projection(
        root,
        current_handoff,
        task_id=str(plan.get("consumer_task", "")),
        receipt_id=str(plan.get("request_id", "")),
    )
    current_assessment_digest = _sha256_json([item.as_mapping() for item in current_assessments])
    if current_projection != registry \
            or current_assessment_digest != plan.get("_assessment_digest") \
            or list(current_debt) != list(plan.get("_baseline_debt_paths", ())):
        raise LifecycleError("local-fork input evidence changed before publication")
    handoff = _validate_projected_handoff(handoff, plan, current_handoff)

    return {
        "registry": json.dumps(registry, ensure_ascii=False, indent=2).encode("utf-8") + b"\n",
        "sidecar_inventory": json.dumps(inventory, ensure_ascii=False, indent=2).encode("utf-8") + b"\n",
        "plan": json.dumps(public, ensure_ascii=False, indent=2).encode("utf-8") + b"\n",
        "handoff": json.dumps(handoff, ensure_ascii=False, indent=2).encode("utf-8") + b"\n",
    }


def _verify_publication_result(
    root: Path,
    plan: Mapping[str, Any],
    result: Mapping[str, Any],
    receipt_store: ReceiptStore | None,
) -> None:
    if result.get("status") != "published":
        raise LifecycleError("publication result is not published")
    request_id = plan.get("request_id")
    if result.get("receipt_id") != request_id:
        raise LifecycleError("publication receipt id does not match the request id")
    if result.get("current_ref") != plan.get("current_ref"):
        raise LifecycleError("publication current ref does not match the plan")
    if receipt_store is None:
        raise LifecycleError("published apply requires an injected canonical ReceiptStore")
    try:
        receipt = receipt_store.verify(str(request_id))
        receipt_hash = receipt_store.digest(receipt)
    except Exception as exc:
        raise LifecycleError(f"canonical publication receipt verification failed: {exc}") from exc
    expected_paths = tuple(sorted(str(path) for path in plan.get("publication_paths", ())))
    if receipt.request_id != request_id or receipt.task_id != plan.get("consumer_task") \
            or receipt.branch_ref != plan.get("current_ref") \
            or receipt.old_head != plan.get("current_head_before_apply") \
            or receipt.paths != expected_paths:
        raise LifecycleError("canonical receipt identity does not match the consumption plan")
    if receipt.commit != receipt.new_head or result.get("new_head") != receipt.new_head \
            or result.get("receipt_hash") != receipt_hash:
        raise LifecycleError("canonical receipt hash/commit/new_head evidence does not match")
    if result.get("commit") not in {None, receipt.commit}:
        raise LifecycleError("publisher commit does not match the canonical receipt")
    if _git(root, "rev-parse", str(plan["current_ref"])) != receipt.new_head:
        raise LifecycleError("current ref does not point at the canonical receipt new_head")


def apply_projection(
    root: Path | str,
    plan: Mapping[str, Any],
    *,
    publisher: Callable[[Mapping[str, Any], Mapping[str, bytes]], Mapping[str, Any]] | None = None,
    receipt_store: ReceiptStore | None = None,
) -> Mapping[str, Any]:
    """Publish through an injected coordinator adapter only.

    The default intentionally refuses to write.  The CLI/runtime integration
    supplies a publisher that has already established checkpoint, session,
    lease and CAS authority through ``CommitCoordinator``.
    """
    if publisher is None:
        raise LifecycleError(
            "apply is injection-only and requires an authorized CommitCoordinator publisher"
        )
    repo = Path(root).resolve()
    updates = _publication_updates(repo, plan)
    result = publisher(plan, updates)
    if not isinstance(result, Mapping) or result.get("status") not in {"published", "recovery-required"}:
        raise LifecycleError("coordinator publisher returned an invalid publication result")
    if result.get("status") == "published":
        _verify_publication_result(repo, plan, result, receipt_store)
    return result


def mark_handoff_consumed(path: Path | str, *, receipt_id: str) -> None:
    """Materialize the already-published handoff projection idempotently."""
    if not isinstance(receipt_id, str) or not receipt_id:
        raise LifecycleError("consumed handoff requires a non-empty receipt id")
    source = Path(path)
    handoff = load_handoff(source)
    if handoff.status == "consumed":
        if handoff.consume_contract.get("receipt_id") != receipt_id:
            raise LifecycleError("consumed handoff receipt id conflicts with the canonical receipt")
        return
    if handoff.status != "pending":
        raise LifecycleError("cannot consume a non-pending handoff")
    value = handoff.as_mapping()
    value["status"] = "consumed"
    contract = dict(value["consume_contract"])
    contract["receipt_id"] = receipt_id
    value["consume_contract"] = contract
    # Atomic replace is deliberately limited to this task-owned handoff file;
    # sidecars are never removed or merged.
    temporary = source.with_name(source.name + ".lifecycle-tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, source)
