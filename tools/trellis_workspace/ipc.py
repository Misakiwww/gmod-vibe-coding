from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


PROTOCOL_VERSION = 1
READ_OPERATIONS = frozenset({"health", "status", "list"})


class IPCValidationError(ValueError):
    pass


@dataclass(frozen=True)
class IPCRequest:
    request_id: str
    session_id: str
    operation: str
    fencing_epoch: int
    payload: Any
    protocol_version: int = PROTOCOL_VERSION

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> "IPCRequest":
        required = ("request_id", "session_id", "operation", "fencing_epoch")
        missing = [key for key in required if key not in value]
        if missing:
            raise IPCValidationError(f"missing required fields: {', '.join(missing)}")
        request = cls(
            request_id=value["request_id"],
            session_id=value["session_id"],
            operation=value["operation"],
            fencing_epoch=value["fencing_epoch"],
            payload=value.get("payload", {}),
            protocol_version=value.get("protocol_version", PROTOCOL_VERSION),
        )
        if request.protocol_version != PROTOCOL_VERSION:
            raise IPCValidationError(f"unsupported protocol version {request.protocol_version}")
        if not all(isinstance(item, str) and item for item in (request.request_id, request.session_id, request.operation)):
            raise IPCValidationError("request_id, session_id, and operation must be non-empty strings")
        if not isinstance(request.fencing_epoch, int) or request.fencing_epoch < 0:
            raise IPCValidationError("fencing_epoch must be a non-negative integer")
        return request

    @classmethod
    def decode(cls, data: bytes) -> "IPCRequest":
        try:
            value = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise IPCValidationError(f"invalid JSON request: {exc}") from exc
        if not isinstance(value, dict):
            raise IPCValidationError("request must be a JSON object")
        return cls.from_mapping(value)

    @property
    def is_read(self) -> bool:
        return self.operation in READ_OPERATIONS


def encode_response(*, request_id: str, ok: bool, result: Any = None, error: dict[str, Any] | None = None) -> bytes:
    value = {
        "protocol_version": PROTOCOL_VERSION,
        "request_id": request_id,
        "ok": ok,
        "result": result if ok else None,
        "error": None if ok else error,
    }
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
