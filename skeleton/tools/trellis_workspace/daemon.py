from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from .ipc import IPCRequest, encode_response
from .runtime_recovery import RecoveryReport, recover_runtime

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class DaemonAlreadyRunning(RuntimeError):
    pass


def resolve_common_dir(repository: Path | str) -> Path:
    root = Path(repository).resolve()
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
    )
    common = Path(result.stdout.strip())
    if not common.is_absolute():
        common = root / common
    return common.resolve()


def project_id_for(common_dir: Path | str) -> str:
    normalized = os.path.normcase(str(Path(common_dir).resolve())).replace("\\", "/")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class DaemonLock:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.handle: Any = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            handle.seek(0)
            if os.name == "nt":
                if handle.read(1) == b"":
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, IOError) as exc:
            handle.close()
            raise DaemonAlreadyRunning(f"daemon lock is held: {self.path}") from exc
        # Do not truncate or replace the locked byte on Windows: doing so can
        # invalidate the byte-range lock and make a later unlock fail.
        self.handle = handle

    def release(self) -> None:
        if self.handle is None:
            return
        handle = self.handle
        self.handle = None
        try:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


@dataclass(frozen=True)
class DaemonHealth:
    state: str
    project_id: str
    common_dir: str
    writable: bool
    reason_code: str | None
    detail: str
    pending_requests: tuple[str, ...]


class WorkspaceDaemon:
    def __init__(self, repository: Path | str) -> None:
        self.common_dir = resolve_common_dir(repository)
        self.project_id = project_id_for(self.common_dir)
        self.runtime_dir = self.common_dir / "trellis-workspace"
        self.lock = DaemonLock(self.runtime_dir / "daemon.lock")
        self.db = None
        self.recovery = RecoveryReport("stopped", None, "daemon not started")

    def start(self) -> DaemonHealth:
        if self.lock.handle is not None:
            return self.health()
        self.lock.acquire()
        try:
            self.db, self.recovery = recover_runtime(self.runtime_dir / "workspace.db")
            return self.health()
        except Exception:
            self.lock.release()
            raise

    def stop(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None
        self.recovery = RecoveryReport("stopped", None, "daemon stopped")
        self.lock.release()

    def health(self) -> DaemonHealth:
        return DaemonHealth(
            state=self.recovery.state,
            project_id=self.project_id,
            common_dir=str(self.common_dir),
            writable=self.recovery.writable,
            reason_code=self.recovery.reason_code,
            detail=self.recovery.detail,
            pending_requests=self.recovery.pending_requests,
        )

    def dispatch(self, request: IPCRequest, handlers: dict[str, Callable[[Any], Any]] | None = None) -> bytes:
        if request.operation in {"health", "status"}:
            return encode_response(request_id=request.request_id, ok=True, result=asdict(self.health()))
        if request.operation == "list":
            return encode_response(request_id=request.request_id, ok=True, result=[])
        if not self.recovery.writable or self.db is None:
            return encode_response(
                request_id=request.request_id,
                ok=False,
                error={"code": "runtime-degraded", "message": self.recovery.detail},
            )
        handler = (handlers or {}).get(request.operation)
        if handler is None:
            return encode_response(
                request_id=request.request_id,
                ok=False,
                error={"code": "unsupported-operation", "message": request.operation},
            )
        try:
            result = self.db.execute_idempotent(
                request_id=request.request_id,
                session_id=request.session_id,
                operation=request.operation,
                fencing_epoch=request.fencing_epoch,
                payload=request.payload,
                handler=lambda _conn: handler(request.payload),
            )
            return encode_response(request_id=request.request_id, ok=True, result=result)
        except Exception as exc:
            return encode_response(
                request_id=request.request_id,
                ok=False,
                error={"code": type(exc).__name__, "message": str(exc)},
            )
