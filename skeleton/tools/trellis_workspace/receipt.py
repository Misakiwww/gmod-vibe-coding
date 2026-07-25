from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

if __package__:
    from .db import RuntimeDatabase, SCHEMA_VERSION, canonical_json, utc_now
else:
    from db import RuntimeDatabase, SCHEMA_VERSION, canonical_json, utc_now


class ReceiptError(RuntimeError):
    pass


@dataclass(frozen=True)
class CommitReceipt:
    request_id: str
    request_hash: str
    task_id: str
    session_id: str
    fencing_epoch: int
    task_role: str
    parent_task_id: str | None
    paths: tuple[str, ...]
    lease_epochs: dict[str, int]
    input_hashes: dict[str, str | None]
    output_hashes: dict[str, str | None]
    checkpoint_ref: str
    checkpoint_object: str
    dirty_hash: str
    validation_digest: str
    branch_ref: str
    old_head: str
    new_head: str
    tree: str
    commit: str
    attempt_count: int
    created_at: str

    def as_mapping(self) -> dict[str, Any]:
        value = dict(self.__dict__)
        value["paths"] = list(self.paths)
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "CommitReceipt":
        data = dict(value)
        data["paths"] = tuple(data["paths"])
        return cls(**data)


class ReceiptStore:
    def __init__(self, db: RuntimeDatabase, common_dir: Path | str) -> None:
        self.db = db
        self.directory = Path(common_dir) / "trellis-workspace" / "receipts"

    @staticmethod
    def digest(receipt: CommitReceipt) -> str:
        return hashlib.sha256(canonical_json(receipt.as_mapping()).encode("utf-8")).hexdigest()

    def path_for(self, request_id: str) -> Path:
        if not request_id or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_." for char in request_id):
            raise ReceiptError("request_id is unsafe for receipt storage")
        return self.directory / f"{request_id}.json"

    def _entity(self, request_id: str) -> Mapping[str, Any] | None:
        row = self.db.conn.execute(
            "SELECT state_json FROM runtime_entities WHERE entity_type='commit_receipt' AND entity_id=?",
            (request_id,),
        ).fetchone()
        return None if row is None else json.loads(row["state_json"])

    def _save_entity(self, conn: sqlite3.Connection, receipt: CommitReceipt, digest: str) -> None:
        state = {"hash": digest, "receipt": receipt.as_mapping()}
        existing = conn.execute(
            "SELECT state_json FROM runtime_entities WHERE entity_type='commit_receipt' AND entity_id=?",
            (receipt.request_id,),
        ).fetchone()
        payload = canonical_json(state)
        if existing is not None and existing["state_json"] != payload:
            raise ReceiptError("receipt DB entity conflicts with immutable content")
        conn.execute(
            """INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
               VALUES ('commit_receipt',?,?,?,?) ON CONFLICT(entity_type,entity_id) DO NOTHING""",
            (receipt.request_id, SCHEMA_VERSION, payload, utc_now()),
        )
        conn.execute(
            "INSERT INTO events(event_id,request_id,event_type,schema_version,payload_json,created_at) VALUES (?,?,?,?,?,?)",
            (uuid4().hex, None, "commit.receipt-created", SCHEMA_VERSION, payload, utc_now()),
        )

    def create_once(self, receipt: CommitReceipt) -> str:
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.path_for(receipt.request_id)
        payload = (canonical_json(receipt.as_mapping()) + "\n").encode("utf-8")
        digest = hashlib.sha256(payload.rstrip(b"\n")).hexdigest()
        if target.exists():
            if target.read_bytes() != payload:
                raise ReceiptError("receipt file conflicts with immutable content")
        else:
            handle, name = tempfile.mkstemp(prefix=f".{receipt.request_id}-", dir=self.directory)
            try:
                with os.fdopen(handle, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(name, target)
                except FileExistsError:
                    if target.read_bytes() != payload:
                        raise ReceiptError("receipt file was concurrently created with different content")
            finally:
                Path(name).unlink(missing_ok=True)
        with self.db.transaction() as conn:
            self._save_entity(conn, receipt, digest)
        self.verify(receipt)
        return digest

    def load(self, request_id: str) -> CommitReceipt:
        target = self.path_for(request_id)
        if not target.is_file():
            raise ReceiptError("receipt file is missing")
        try:
            return CommitReceipt.from_mapping(json.loads(target.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise ReceiptError("receipt file is invalid or incomplete") from exc

    def verify(self, expected: CommitReceipt | str) -> CommitReceipt:
        receipt = self.load(expected) if isinstance(expected, str) else expected
        target = self.path_for(receipt.request_id)
        actual = self.load(receipt.request_id)
        if actual != receipt:
            raise ReceiptError("receipt file content mismatch")
        file_hash = hashlib.sha256(target.read_bytes().rstrip(b"\n")).hexdigest()
        entity = self._entity(receipt.request_id)
        if entity is None or entity.get("hash") != file_hash or entity.get("receipt") != receipt.as_mapping():
            raise ReceiptError("receipt file/hash/DB entity mismatch")
        return receipt
