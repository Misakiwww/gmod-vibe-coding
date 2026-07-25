from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from uuid import uuid4

if __package__:
    from .db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
    from .private_index import GitRepository, PrivateIndex, TreeResult
    from .receipt import CommitReceipt, ReceiptStore
else:
    from db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
    from private_index import GitRepository, PrivateIndex, TreeResult
    from receipt import CommitReceipt, ReceiptStore


class CommitCoordinatorError(RuntimeError):
    code = "COMMIT_COORDINATOR_ERROR"


class AuthorizationError(CommitCoordinatorError):
    code = "AUTHORIZATION_FAILED"


class RequestConflictError(CommitCoordinatorError):
    code = "REQUEST_CONFLICT"


class CasRetryExhausted(CommitCoordinatorError):
    code = "CAS_RETRY_EXHAUSTED"


class RecoveryRequired(CommitCoordinatorError):
    code = "RECOVERY_REQUIRED"


@dataclass(frozen=True)
class CommitRequest:
    request_id: str
    task_id: str
    session_id: str
    fencing_epoch: int
    task_role: str
    parent_task_id: str | None
    paths: tuple[str, ...]
    lease_epochs: dict[str, int]
    input_hashes: dict[str, str | None]
    checkpoint_ref: str
    checkpoint_object: str
    dirty_hash: str
    message: str
    validation_digest: str
    branch_ref: str
    max_retries: int = 3

    def __post_init__(self) -> None:
        if not all((self.request_id, self.task_id, self.session_id, self.checkpoint_ref,
                    self.checkpoint_object, self.dirty_hash, self.message,
                    self.validation_digest, self.branch_ref)):
            raise ValueError("commit request identity fields must be non-empty")
        if self.fencing_epoch < 1 or self.task_role not in {"leaf", "integration"}:
            raise ValueError("commit requests require a writable Task role and positive epoch")
        if self.task_role in {"leaf", "integration"} and not self.parent_task_id:
            raise ValueError("writable Task roles require parent_task_id")
        if not isinstance(self.max_retries, int) or not 0 <= self.max_retries <= 10:
            raise ValueError("max_retries must be in range 0..10")
        if any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_." for char in self.request_id):
            raise ValueError("request_id is unsafe for persistent storage")
        if not self.branch_ref.startswith("refs/heads/") or self.branch_ref.endswith("/"):
            raise ValueError("branch_ref must name a canonical local branch")
        paths = tuple(sorted(set(self.paths)))
        if not paths or paths != self.paths or set(paths) != set(self.lease_epochs) or set(paths) != set(self.input_hashes):
            raise ValueError("sorted unique paths, lease epochs and input hashes must have identical keys")
        if any(not isinstance(epoch, int) or epoch < 1 for epoch in self.lease_epochs.values()):
            raise ValueError("lease epochs must be positive integers")

    def as_mapping(self) -> dict[str, Any]:
        value = dict(self.__dict__)
        value["paths"] = list(self.paths)
        return value

    @property
    def request_hash(self) -> str:
        return hashlib.sha256(canonical_json(self.as_mapping()).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AuthorizationAdapters:
    session_task: Callable[[CommitRequest], Mapping[str, Any]]
    lease_dirty: Callable[[CommitRequest], Mapping[str, Any]]
    checkpoint: Callable[[CommitRequest], Mapping[str, Any]]
    validation: Callable[[CommitRequest], str]


@dataclass(frozen=True)
class RequestState:
    request: dict[str, Any]
    request_hash: str
    status: str
    attempts: int = 0
    old_head: str | None = None
    expected_commit: str | None = None
    tree: str | None = None
    output_hashes: dict[str, str | None] = field(default_factory=dict)
    recovery_attempted: bool = False
    receipt_created_at: str | None = None
    error_code: str | None = None

    def as_mapping(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "RequestState":
        return cls(**dict(value))


_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(path: Path) -> threading.RLock:
    key = str(path.resolve()).casefold()
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


class CommitCoordinator:
    def __init__(
        self,
        db: RuntimeDatabase,
        repo_root: Path | str,
        adapters: AuthorizationAdapters,
        *,
        before_cas: Callable[[CommitRequest, int, str, str], None] | None = None,
        after_cas: Callable[[CommitRequest, str], None] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db, self.git, self.adapters = db, GitRepository(repo_root), adapters
        self.receipts = ReceiptStore(db, self.git.common_dir)
        self.before_cas, self.after_cas, self.clock = before_cas, after_cas, clock
        self.lock = _lock_for(self.git.common_dir / "trellis-workspace" / "commit.lock")

    def _now(self) -> str:
        value = datetime.now(timezone.utc) if self.clock is None else self.clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()

    def _load(self, request_id: str) -> RequestState | None:
        row = self.db.conn.execute(
            "SELECT state_json FROM runtime_entities WHERE entity_type='commit_request' AND entity_id=?",
            (request_id,),
        ).fetchone()
        return None if row is None else RequestState.from_mapping(json.loads(row["state_json"]))

    def _save(self, state: RequestState, event: str) -> None:
        payload = canonical_json(state.as_mapping())
        with self.db.transaction() as conn:
            conn.execute(
                """INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
                   VALUES ('commit_request',?,?,?,?) ON CONFLICT(entity_type,entity_id) DO UPDATE SET
                   schema_version=excluded.schema_version,state_json=excluded.state_json,updated_at=excluded.updated_at""",
                (state.request["request_id"], SCHEMA_VERSION, payload, self._now()),
            )
            conn.execute(
                "INSERT INTO events(event_id,request_id,event_type,schema_version,payload_json,created_at) VALUES (?,?,?,?,?,?)",
                (uuid4().hex, None, event, SCHEMA_VERSION, payload, self._now()),
            )

    def _authorize(self, request: CommitRequest) -> None:
        session = self.adapters.session_task(request)
        expected_session = {
            "session_id": request.session_id, "task_id": request.task_id,
            "fencing_epoch": request.fencing_epoch, "task_role": request.task_role,
            "parent_task_id": request.parent_task_id, "writable": True,
        }
        if any(session.get(key) != value for key, value in expected_session.items()):
            raise AuthorizationError("session/Task adapter rejected current identity")
        ownership = self.adapters.lease_dirty(request)
        if (
            ownership.get("can_commit") is not True
            or tuple(ownership.get("paths", ())) != request.paths
            or ownership.get("lease_epochs") != request.lease_epochs
            or ownership.get("dirty_hash") != request.dirty_hash
        ):
            raise AuthorizationError("declaration/lease/dirty adapter rejected current paths")
        checkpoint = self.adapters.checkpoint(request)
        expected_checkpoint = {
            "valid": True, "ref": request.checkpoint_ref, "object_id": request.checkpoint_object,
            "task_id": request.task_id, "session_id": request.session_id,
            "fencing_epoch": request.fencing_epoch, "dirty_hash": request.dirty_hash,
        }
        if any(checkpoint.get(key) != value for key, value in expected_checkpoint.items()):
            raise AuthorizationError("checkpoint adapter rejected current checkpoint")
        if self.adapters.validation(request) != request.validation_digest:
            raise AuthorizationError("validation digest changed")
        actual_hashes = {path: self.git.blob_hash(path) for path in request.paths}
        if actual_hashes != request.input_hashes:
            raise AuthorizationError("worktree input hashes changed")

    def _commit(self, request: CommitRequest, old_head: str, tree: TreeResult) -> str:
        message = (
            f"{request.message.rstrip()}\n\n"
            f"Trellis-Request-ID: {request.request_id}\n"
            f"Trellis-Request-Hash: {request.request_hash}\n"
        ).encode("utf-8")
        env = {
            "GIT_AUTHOR_NAME": os.environ.get("GIT_AUTHOR_NAME", "Trellis Workspace"),
            "GIT_AUTHOR_EMAIL": os.environ.get("GIT_AUTHOR_EMAIL", "trellis-workspace@local"),
            "GIT_COMMITTER_NAME": os.environ.get("GIT_COMMITTER_NAME", "Trellis Workspace"),
            "GIT_COMMITTER_EMAIL": os.environ.get("GIT_COMMITTER_EMAIL", "trellis-workspace@local"),
        }
        return self.git.text("commit-tree", tree.tree, "-p", old_head, input_data=message, env=env)

    def _receipt(self, request: CommitRequest, state: RequestState) -> CommitReceipt:
        if not all((state.old_head, state.expected_commit, state.tree)):
            raise RecoveryRequired("persisted request lacks ref-update evidence")
        return CommitReceipt(
            request.request_id, request.request_hash, request.task_id, request.session_id,
            request.fencing_epoch, request.task_role, request.parent_task_id, request.paths,
            request.lease_epochs, request.input_hashes, state.output_hashes,
            request.checkpoint_ref, request.checkpoint_object, request.dirty_hash,
            request.validation_digest, request.branch_ref, state.old_head,
            state.expected_commit, state.tree, state.expected_commit, state.attempts,
            state.receipt_created_at or self._now(),
        )

    def _commit_matches(self, request: CommitRequest, state: RequestState) -> bool:
        if not state.expected_commit or self.git.ref(request.branch_ref) != state.expected_commit:
            return False
        raw = self.git.run("cat-file", "commit", state.expected_commit).decode("utf-8", "replace")
        header, _, message = raw.partition("\n\n")
        tree = next((line.split()[1] for line in header.splitlines() if line.startswith("tree ")), None)
        parents = [line.split()[1] for line in header.splitlines() if line.startswith("parent ")]
        return (
            tree == state.tree and parents == [state.old_head]
            and f"Trellis-Request-ID: {request.request_id}" in message
            and f"Trellis-Request-Hash: {request.request_hash}" in message
        )

    def _recover(self, request: CommitRequest, state: RequestState) -> CommitReceipt:
        if state.recovery_attempted or not self._commit_matches(request, state):
            failed = replace(state, status="recovery-required", error_code=RecoveryRequired.code)
            self._save(failed, "commit.recovery-required")
            raise RecoveryRequired("ref/commit/request marker mismatch during receipt recovery")
        state = replace(state, recovery_attempted=True)
        self._save(state, "commit.receipt-recovery-started")
        try:
            receipt = self._receipt(request, state)
            self.receipts.create_once(receipt)
        except Exception as exc:
            self._save(replace(state, status="recovery-required", error_code=RecoveryRequired.code),
                       "commit.recovery-required")
            raise RecoveryRequired(f"receipt recovery failed: {exc}") from exc
        self._save(replace(state, status="completed"), "commit.completed")
        return receipt

    def submit(self, request: CommitRequest) -> CommitReceipt:
        if not self.git.is_canonical_ref(request.branch_ref):
            raise ValueError("branch_ref must satisfy git check-ref-format")
        with self.lock:
            state = self._load(request.request_id)
            if state is not None:
                if state.request_hash != request.request_hash:
                    raise RequestConflictError("request_id was reused with different content")
                if state.status == "completed":
                    receipt = self.receipts.verify(request.request_id)
                    if receipt.request_hash != request.request_hash or not self._commit_matches(request, state):
                        raise RecoveryRequired("completed receipt/ref/commit evidence mismatch")
                    return receipt
                if state.status == "ref-updated":
                    return self._recover(request, state)
                if state.status in {"failed", "recovery-required"}:
                    raise RecoveryRequired(f"request is persisted as {state.status}")
            else:
                state = RequestState(request.as_mapping(), request.request_hash, "queued")
                self._save(state, "commit.queued")

            identity = self.git.identity(request.paths)
            for attempt in range(1, request.max_retries + 2):
                old_head = self.git.ref(request.branch_ref)
                if old_head is None:
                    failed = replace(state, status="failed", error_code="MISSING_BRANCH")
                    self._save(failed, "commit.failed")
                    raise CommitCoordinatorError(f"target branch does not exist: {request.branch_ref}")
                self._authorize(request)
                self.git.assert_identity(identity, request.paths, expected_head=old_head if identity.head_ref == request.branch_ref else identity.head_oid)
                with PrivateIndex(self.git, old_head) as private:
                    tree = private.materialize(request.paths)
                commit = self._commit(request, old_head, tree)
                state = replace(state, status="running", attempts=attempt, old_head=old_head,
                                expected_commit=commit, tree=tree.tree, output_hashes=tree.blobs)
                self._save(state, "commit.attempt-built")
                self._authorize(request)
                self.git.assert_identity(identity, request.paths, expected_head=old_head if identity.head_ref == request.branch_ref else identity.head_oid)
                if self.before_cas is not None:
                    self.before_cas(request, attempt, old_head, commit)
                result = self.git.run("update-ref", request.branch_ref, commit, old_head, check=False)
                if self.git.ref(request.branch_ref) != commit:
                    if attempt > request.max_retries:
                        failed = replace(state, status="failed", error_code=CasRetryExhausted.code)
                        self._save(failed, "commit.cas-retry-exhausted")
                        raise CasRetryExhausted("CAS retries exhausted; winner ref preserved")
                    state = replace(state, status="cas-retry")
                    self._save(state, "commit.cas-retry")
                    current = self.git.ref(request.branch_ref)
                    self.git.assert_identity(identity, request.paths,
                                             expected_head=current if identity.head_ref == request.branch_ref else identity.head_oid)
                    continue
                state = replace(state, status="ref-updated", receipt_created_at=self._now())
                self._save(state, "commit.ref-updated")
                self.git.assert_identity(identity, request.paths,
                                         expected_head=commit if identity.head_ref == request.branch_ref else identity.head_oid)
                if self.after_cas is not None:
                    self.after_cas(request, commit)
                receipt = self._receipt(request, state)
                self.receipts.create_once(receipt)
                self._save(replace(state, status="completed"), "commit.completed")
                return receipt
            raise AssertionError("unreachable")
