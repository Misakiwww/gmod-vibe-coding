from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping


SESSION_STATES = frozenset(
    {"active", "suspect", "reclaimed", "reconnected", "frozen", "recovery-required", "closed"}
)
TASK_ROLES = frozenset({"parent", "leaf", "integration"})


class SessionError(RuntimeError):
    pass


class FencedError(SessionError):
    def __init__(self) -> None:
        super().__init__("FENCED")


class InvalidTransitionError(SessionError):
    pass


@dataclass(frozen=True)
class BlockingFlags:
    dirty: bool = False
    pending_handoff: bool = False
    pending_commit: bool = False
    unknown: bool = True

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any] | None) -> "BlockingFlags":
        keys = ("dirty", "pending_handoff", "pending_commit", "unknown")
        if (
            value is None
            or set(value) != set(keys)
            or any(not isinstance(value[key], bool) for key in keys)
        ):
            return cls(unknown=True)
        return cls(**{key: value[key] for key in keys})

    @property
    def clear(self) -> bool:
        return not (self.dirty or self.pending_handoff or self.pending_commit or self.unknown)

    def as_mapping(self) -> dict[str, bool]:
        return {
            "dirty": self.dirty,
            "pending_handoff": self.pending_handoff,
            "pending_commit": self.pending_commit,
            "unknown": self.unknown,
        }


@dataclass(frozen=True)
class TaskBinding:
    task_id: str
    role: str
    parent_task_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id or self.role not in TASK_ROLES:
            raise ValueError("task_id and a valid task role are required")
        if self.parent_task_id is not None and (
            not isinstance(self.parent_task_id, str) or not self.parent_task_id
        ):
            raise ValueError("parent_task_id must be a non-empty string when provided")
        if self.role == "parent" and self.parent_task_id is not None:
            raise ValueError("parent task bindings cannot declare parent_task_id")
        if self.role in {"leaf", "integration"} and not self.parent_task_id:
            raise ValueError(f"{self.role} task bindings require parent_task_id")
        if self.parent_task_id == self.task_id:
            raise ValueError("a task cannot be its own parent")

    def as_mapping(self) -> dict[str, str | None]:
        return {"task_id": self.task_id, "role": self.role, "parent_task_id": self.parent_task_id}


@dataclass(frozen=True)
class SessionRecord:
    session_id: str
    platform: str
    process_id: str
    user_id: str
    token: str
    fencing_epoch: int
    state: str
    registered_at: str
    last_seen: str
    suspect_since: str | None = None
    binding: TaskBinding | None = None
    blocking_flags: BlockingFlags = BlockingFlags()

    def __post_init__(self) -> None:
        if not all((self.session_id, self.platform, self.process_id, self.user_id, self.token)):
            raise ValueError("session identity fields must be non-empty")
        if self.fencing_epoch < 1 or self.state not in SESSION_STATES:
            raise ValueError("invalid session epoch or state")

    def assert_identity(self, token: str, epoch: int) -> None:
        if token != self.token or epoch != self.fencing_epoch:
            raise FencedError()

    def rotate(self, *, token: str, state: str, **changes: Any) -> "SessionRecord":
        if state not in SESSION_STATES:
            raise ValueError(f"invalid session state: {state}")
        return replace(self, token=token, fencing_epoch=self.fencing_epoch + 1, state=state, **changes)

    def as_mapping(self) -> dict[str, Any]:
        value = dict(self.__dict__)
        value["binding"] = None if self.binding is None else self.binding.as_mapping()
        value["blocking_flags"] = self.blocking_flags.as_mapping()
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "SessionRecord":
        data = dict(value)
        if data.get("binding") is not None:
            data["binding"] = TaskBinding(**data["binding"])
        data["blocking_flags"] = BlockingFlags.from_mapping(data.get("blocking_flags"))
        return cls(**data)
