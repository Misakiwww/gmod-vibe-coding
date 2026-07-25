from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools.trellis_workspace.db import RuntimeDatabase
from tools.trellis_workspace.ipc import IPCRequest
from tools.trellis_workspace.session import FencedError, SessionError
from tools.trellis_workspace.task_runtime import SessionTaskRuntime


CLEAR = {"dirty": False, "pending_handoff": False, "pending_commit": False, "unknown": False}


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 7, 16, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, **kwargs: int) -> None:
        self.value += timedelta(**kwargs)


def request(runtime: SessionTaskRuntime, request_id: str, session_id: str, operation: str, epoch: int, **payload: object) -> dict:
    raw = runtime.dispatch(IPCRequest(request_id, session_id, operation, epoch, payload))
    return json.loads(raw)


@pytest.fixture
def runtime(tmp_path: Path):
    clock = Clock()
    tokens = iter(f"token-{index}" for index in range(20))
    with RuntimeDatabase(tmp_path / "workspace.db") as db:
        db.migrate()
        yield SessionTaskRuntime(db, clock=clock, token_factory=lambda: next(tokens)), clock, db


def register(runtime: SessionTaskRuntime, session_id: str = "s1") -> dict:
    response = request(runtime, "register-" + session_id, session_id, "session.register", 0,
                       platform="zcode", process_id="42", user_id="developer")
    assert response["ok"] is True
    return response["result"]


def test_register_bind_heartbeat_and_restart_recovery(runtime) -> None:
    service, clock, db = runtime
    session = register(service)
    bound = request(service, "bind", "s1", "task.bind", 1, token=session["token"],
                    task_id="07-16-leaf", role="leaf", parent_task_id="07-16-parent")
    assert bound["result"]["binding"]["task_id"] == "07-16-leaf"
    clock.advance(seconds=10)
    assert request(service, "beat", "s1", "session.heartbeat", 1, token=session["token"])["ok"]
    restarted = SessionTaskRuntime(db, clock=clock, token_factory=lambda: "restart-token")
    assert restarted.mark_suspects() == []
    assert restarted.get_session("s1").binding.role == "leaf"


def test_restart_has_fresh_heartbeat_window(runtime) -> None:
    service, clock, db = runtime
    register(service)
    clock.advance(minutes=5)
    restarted = SessionTaskRuntime(db, clock=clock, token_factory=lambda: "restart-token")
    assert restarted.mark_suspects() == []
    clock.advance(seconds=29)
    assert restarted.mark_suspects() == []
    clock.advance(seconds=1)
    assert restarted.mark_suspects()[0].state == "suspect"


def test_two_minute_grace_clean_reclaim_and_epoch_fencing(runtime) -> None:
    service, clock, _ = runtime
    session = register(service)
    clock.advance(seconds=30)
    assert service.mark_suspects()[0].state == "suspect"
    clock.advance(seconds=119)
    assert service.evaluate_suspect("s1", CLEAR).state == "suspect"
    clock.advance(seconds=1)
    reclaimed = service.evaluate_suspect("s1", CLEAR)
    assert reclaimed.state == "reclaimed" and reclaimed.fencing_epoch == 2
    fenced = request(service, "old-beat", "s1", "session.heartbeat", 1, token=session["token"])
    assert fenced["error"]["code"] == "FENCED"


@pytest.mark.parametrize(
    ("flags", "state"),
    [
        ({**CLEAR, "dirty": True}, "frozen"),
        ({"dirty": False}, "recovery-required"),
        ({**CLEAR, "future_flag": False}, "recovery-required"),
        (None, "recovery-required"),
    ],
)
def test_blocking_flags_fail_closed(runtime, flags, state) -> None:
    service, clock, _ = runtime
    session = register(service)
    clock.advance(seconds=30)
    service.mark_suspects()
    clock.advance(minutes=2)
    blocked = service.evaluate_suspect("s1", flags)
    assert blocked.state == state
    with pytest.raises(SessionError, match="blocked"):
        service.authorize_write("s1", token=blocked.token, epoch=blocked.fencing_epoch, blocking_flags=flags)
    assert blocked.token != session["token"]


@pytest.mark.parametrize(
    "payload",
    [
        {"task_id": "leaf", "role": "leaf"},
        {"task_id": "parent", "role": "parent", "parent_task_id": "root"},
        {"task_id": "same", "role": "integration", "parent_task_id": "same"},
        {"task_id": "leaf", "role": "leaf", "parent_task_id": 7},
    ],
)
def test_task_binding_rejects_invalid_parent_relationships(runtime, payload) -> None:
    service, _, _ = runtime
    session = register(service)
    response = request(service, "bad-bind", "s1", "task.bind", 1, token=session["token"], **payload)
    assert response["ok"] is False
    assert service.get_session("s1").binding is None


def test_reconnect_rotates_identity_and_recovery_requires_clear_flags(runtime) -> None:
    service, clock, _ = runtime
    session = register(service)
    clock.advance(seconds=30)
    service.mark_suspects()
    connected = request(service, "reconnect", "s1", "session.reconnect", 1, token=session["token"])["result"]
    assert connected["state"] == "reconnected" and connected["fencing_epoch"] == 2
    with pytest.raises(FencedError):
        service.authorize_write("s1", token=session["token"], epoch=1, blocking_flags=CLEAR)
    assert service.authorize_write("s1", token=connected["token"], epoch=2, blocking_flags=CLEAR).state == "reconnected"

    clock.advance(seconds=30)
    service.mark_suspects()
    clock.advance(minutes=2)
    frozen = service.evaluate_suspect("s1", {**CLEAR, "pending_commit": True})
    failed = request(service, "bad-recover", "s1", "session.recover", frozen.fencing_epoch,
                     token=frozen.token, action="resume-session", blocking_flags={**CLEAR, "unknown": True})
    assert failed["ok"] is False
    recovered = request(service, "recover", "s1", "session.recover", frozen.fencing_epoch,
                        token=frozen.token, action="resume-session", blocking_flags=CLEAR)
    assert recovered["result"]["state"] == "suspect"
    closed = request(service, "close", "s1", "session.close", frozen.fencing_epoch,
                     token=frozen.token)
    assert closed["result"]["state"] == "closed" and closed["result"]["fencing_epoch"] == 4
