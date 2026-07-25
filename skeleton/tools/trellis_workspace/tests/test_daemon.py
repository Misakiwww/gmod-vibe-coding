from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tools.trellis_workspace.daemon import (
    DaemonAlreadyRunning,
    WorkspaceDaemon,
    project_id_for,
    resolve_common_dir,
)
from tools.trellis_workspace.ipc import IPCRequest


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def make_repo(path: Path) -> Path:
    path.mkdir()
    git("init", cwd=path)
    git("config", "user.email", "test@example.invalid", cwd=path)
    git("config", "user.name", "Test", cwd=path)
    (path / "README").write_text("test", encoding="utf-8")
    git("add", "README", cwd=path)
    git("commit", "-m", "init", cwd=path)
    return path


def test_single_instance_and_restart(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    first = WorkspaceDaemon(repo)
    assert first.start().state == "healthy"
    second = WorkspaceDaemon(repo)
    with pytest.raises(DaemonAlreadyRunning):
        second.start()
    first.stop()
    assert second.start().state == "healthy"
    second.stop()


def test_clone_project_ids_are_isolated(tmp_path: Path) -> None:
    origin = make_repo(tmp_path / "origin")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", str(origin), str(clone)], check=True, capture_output=True)
    assert project_id_for(resolve_common_dir(origin)) != project_id_for(resolve_common_dir(clone))


def test_worktree_shares_common_dir(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    worktree = tmp_path / "worktree"
    git("worktree", "add", "-b", "other", str(worktree), cwd=repo)
    assert resolve_common_dir(repo) == resolve_common_dir(worktree)
    assert WorkspaceDaemon(repo).project_id == WorkspaceDaemon(worktree).project_id


def test_read_available_and_write_idempotent(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    daemon = WorkspaceDaemon(repo)
    daemon.start()
    try:
        health = IPCRequest.from_mapping({
            "request_id": "health-1", "session_id": "s1", "operation": "health", "fencing_epoch": 0
        })
        assert json.loads(daemon.dispatch(health))["result"]["state"] == "healthy"
        calls = []
        request = IPCRequest.from_mapping({
            "request_id": "r1", "session_id": "s1", "operation": "extension.test",
            "fencing_epoch": 2, "payload": {"value": 3}
        })
        handler = lambda payload: calls.append(payload) or {"accepted": payload["value"]}
        assert json.loads(daemon.dispatch(request, {"extension.test": handler}))["ok"] is True
        assert json.loads(daemon.dispatch(request, {"extension.test": handler}))["ok"] is True
        assert calls == [{"value": 3}]
    finally:
        daemon.stop()


def test_degraded_runtime_rejects_write_but_serves_health(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    runtime = resolve_common_dir(repo) / "trellis-workspace"
    runtime.mkdir()
    (runtime / "workspace.db").write_bytes(b"corrupt")
    daemon = WorkspaceDaemon(repo)
    assert daemon.start().state == "degraded"
    try:
        with pytest.raises(DaemonAlreadyRunning):
            WorkspaceDaemon(repo).start()
        health = IPCRequest.from_mapping({
            "request_id": "h", "session_id": "s", "operation": "health", "fencing_epoch": 0
        })
        write = IPCRequest.from_mapping({
            "request_id": "w", "session_id": "s", "operation": "extension.test", "fencing_epoch": 1
        })
        assert json.loads(daemon.dispatch(health))["ok"] is True
        response = json.loads(daemon.dispatch(write, {"extension.test": lambda _: {}}))
        assert response["ok"] is False
        assert response["error"]["code"] == "runtime-degraded"
        assert (runtime / "workspace.db").read_bytes() == b"corrupt"
    finally:
        daemon.stop()
    replacement = WorkspaceDaemon(repo)
    assert replacement.start().state == "degraded"
    replacement.stop()
