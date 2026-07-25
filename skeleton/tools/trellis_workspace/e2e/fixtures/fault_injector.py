from __future__ import annotations

import json
import os
import argparse
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from ...harness_safety import E2E_KINDS, digest
from .repository_factory import RepositoryFixture


class InjectedFault(RuntimeError): pass


@dataclass
class FaultInjector:
    point: str
    occurrence: int = 1
    mode: str = "raise"
    calls: int = 0

    def __call__(self, *evidence: Any) -> None:
        self.calls += 1
        if self.calls != self.occurrence: return
        if self.mode == "raise": raise InjectedFault(self.point)
        if self.mode == "hard-exit": os._exit(86)
        raise ValueError("unknown fault mode")


@dataclass(frozen=True)
class FileBarrier:
    root: Path
    barrier_id: str
    timeout: float = 10.0

    def _write_exclusive(self, path: Path, value: dict[str, Any]) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(path, flags)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True); stream.flush(); os.fsync(stream.fileno())

    def arrive(self, worker: str, sequence: int, evidence: Path | None = None) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        event = {"event": "arrived", "barrier_id": self.barrier_id, "worker": worker,
                 "sequence": sequence, "pid": os.getpid()}
        self._write_exclusive(self.root / f"{self.barrier_id}.{worker}.arrived", event)
        if evidence: append_evidence(evidence, event)
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if (self.root / f"{self.barrier_id}.release").exists():
                if evidence: append_evidence(evidence, {**event, "event": "released", "sequence": sequence + 1})
                return
            if (self.root / f"{self.barrier_id}.abort").exists():
                if evidence: append_evidence(evidence, {**event, "event": "aborted", "sequence": sequence + 1})
                raise InjectedFault("barrier-abort")
            time.sleep(0.02)
        (self.root / f"{self.barrier_id}.{worker}.timeout").write_text("timeout", encoding="utf-8")
        if evidence: append_evidence(evidence, {**event, "event": "timeout", "sequence": sequence + 1})
        raise InjectedFault("barrier-timeout")

    def release(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._write_exclusive(self.root / f"{self.barrier_id}.release", {"event": "release", "sequence": 0})

    def wait_for(self, workers: list[str]) -> None:
        deadline = time.monotonic() + self.timeout
        wanted = [self.root / f"{self.barrier_id}.{worker}.arrived" for worker in workers]
        while time.monotonic() < deadline:
            if all(path.exists() for path in wanted): return
            time.sleep(0.02)
        self.abort(); raise InjectedFault("barrier-controller-timeout")

    def abort(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        try: self._write_exclusive(self.root / f"{self.barrier_id}.abort", {"event": "abort", "sequence": 0})
        except FileExistsError: pass


def append_evidence(path: Path, event: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, sort_keys=True) + "\n"); stream.flush(); os.fsync(stream.fileno())


def validate_worker(fixture: RepositoryFixture, fixture_base: Path, nonce: str, evidence: Path) -> None:
    if fixture.base.resolve() != fixture_base.resolve() or fixture.nonce != nonce:
        raise RuntimeError("worker fixture identity mismatch")
    fixture.validate_disposable(); evidence.resolve().relative_to(fixture_base.resolve())


def _contained(child: Path, parent: Path) -> Path:
    value, base = child.resolve(), parent.resolve(); value.relative_to(base); return value


def run_worker(spec_path: Path) -> int:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    base = Path(spec["fixture_base"]).resolve(); root = _contained(Path(spec["repository"]), base)
    common = _contained(Path(spec["common_dir"]), base); evidence = _contained(Path(spec["evidence_path"]), base)
    db_path = _contained(Path(spec["db_path"]), base); real = Path(spec["real_repository"]).resolve()
    if base == real or root == real or common == real or real in root.parents or root in real.parents:
        raise RuntimeError("worker disposable boundary violation")
    marker = json.loads((root / ".trellis-e2e-disposable.json").read_text(encoding="utf-8"))
    if marker != {"nonce": spec["disposable_nonce"]}:
        raise RuntimeError("worker disposable nonce mismatch")
    actual_common = Path(subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=root,
                                        capture_output=True, text=True, check=True).stdout.strip())
    if not actual_common.is_absolute(): actual_common = root / actual_common
    if actual_common.resolve() != common: raise RuntimeError("worker common-dir mismatch")
    payload = spec["payload"]; operation = spec["operation"]
    append_evidence(evidence, {"event": "validated", "sequence": 0, "pid": os.getpid(), "operation": operation})
    barrier = payload.get("barrier")
    if barrier:
        FileBarrier(Path(barrier["root"]), barrier["id"], float(barrier.get("timeout", 10))).arrive(
            payload["worker"], 1, evidence)
    if operation == "commit":
        from ...commit_coordinator import AuthorizationAdapters, CommitCoordinator, CommitRequest
        from ...checkpoint import CheckpointRuntime
        from ...lease import LeaseRuntime
        from ...private_index import GitRepository
        from ...task_runtime import SessionTaskRuntime
        path = payload["path"]; blob = GitRepository(root).blob_hash(path)
        from ...db import RuntimeDatabase
        with RuntimeDatabase(db_path) as db:
            db.migrate(); sessions = SessionTaskRuntime(db); leases = LeaseRuntime(db, sessions, root)
            checkpoints = CheckpointRuntime(db, root)
            def session_auth(r):
                record = sessions.authorize_write(r.session_id, token=payload["token"], epoch=r.fencing_epoch,
                                                  blocking_flags=payload["blocking_flags"])
                binding = record.binding
                return {"session_id": record.session_id, "task_id": binding.task_id,
                        "fencing_epoch": record.fencing_epoch, "task_role": binding.role,
                        "parent_task_id": binding.parent_task_id, "writable": True}
            def ownership_auth(r):
                records = [leases.get(item) for item in r.paths]
                valid = all(item is not None and item.owner_session == r.session_id and
                            item.owner_task == r.task_id and item.fencing_epoch == r.fencing_epoch and
                            item.lease_epoch == r.lease_epochs[item.path] and item.state == "active" for item in records)
                return {"can_commit": valid, "paths": r.paths, "lease_epochs": r.lease_epochs,
                        "dirty_hash": r.dirty_hash}
            def checkpoint_auth(r):
                record = checkpoints.get(payload["checkpoint_id"]); report = checkpoints.verify(record)
                return {"valid": report.valid, "ref": record.ref, "object_id": record.object_id,
                        "task_id": record.task_id, "session_id": record.session_id,
                        "fencing_epoch": record.fencing_epoch, "dirty_hash": record.dirty_hash}
            auth = AuthorizationAdapters(session_auth, ownership_auth, checkpoint_auth, lambda r: r.validation_digest)
            req = CommitRequest(payload["request_id"], payload["task_id"], payload["session_id"], payload["epoch"],
                "leaf", "parent", (path,), {path: payload["lease_epoch"]}, {path: blob}, payload["checkpoint_ref"],
                payload["checkpoint_object"], payload["checkpoint_dirty_hash"], payload["message"], "validation",
                "refs/heads/main", 5)
            append_evidence(evidence, {"event": "authority-verified", "sequence": 2,
                "session_id": payload["session_id"], "task_id": payload["task_id"], "path": path,
                "lease_epoch": payload["lease_epoch"], "checkpoint_id": payload["checkpoint_id"]})
            receipt = CommitCoordinator(db, root, auth).submit(req)
        append_evidence(evidence, {"event": "committed", "sequence": 3, "commit": receipt.commit,
                                   "attempt_count": receipt.attempt_count})
    else: raise ValueError(f"unknown worker operation: {operation}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(); parser.add_argument("--worker-spec", type=Path, required=True)
    return run_worker(parser.parse_args().worker_spec)


def e2e_receipt(kind: str, fixture: RepositoryFixture, policy_hash: str, evidence: Any,
                observed_at: datetime | None = None) -> dict[str, Any]:
    if kind not in E2E_KINDS: raise ValueError("unknown E2E kind")
    when = observed_at or datetime.now(timezone.utc)
    return {"receipt_id": uuid4().hex, "kind": kind,
            "project_id": digest(str(fixture.common_dir.resolve()))[:24],
            "policy_hash": policy_hash, "result": "PASS",
            "observed_at": when.astimezone(timezone.utc).isoformat(),
            "evidence_digest": digest(evidence)}


if __name__ == "__main__":
    raise SystemExit(main())
