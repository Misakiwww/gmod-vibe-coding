from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Mapping
from uuid import uuid4

if __package__:
    from .db import RuntimeDatabase, SCHEMA_VERSION, canonical_json
else:  # Direct module-directory import used by script-style callers.
    from db import RuntimeDatabase, SCHEMA_VERSION, canonical_json


MANIFEST_VERSION = 1
CHECKPOINT_KINDS = frozenset({"checkpoint", "rescue"})
MANUAL_REASONS = frozenset({"rescue", "break-glass", "update", "manual-only", "gc-protection", "restore-before-restore"})


class CheckpointError(RuntimeError):
    pass


class CheckpointVerificationError(CheckpointError):
    pass


@dataclass(frozen=True)
class CheckpointRecord:
    checkpoint_id: str
    ref: str
    object_id: str
    manifest_object: str
    manifest_hash: str
    head: str | None
    index_tree: str
    dirty_hash: str
    task_id: str
    session_id: str
    fencing_epoch: int
    reason: str
    kind: str
    state: str
    created_at: str
    protection: bool = False
    manual_only: bool = False
    released: bool = False

    def __post_init__(self) -> None:
        if not all((self.checkpoint_id, self.ref, self.object_id, self.manifest_object, self.manifest_hash,
                    self.index_tree, self.dirty_hash, self.task_id, self.session_id, self.reason)):
            raise ValueError("checkpoint identity fields must be non-empty")
        if self.kind not in CHECKPOINT_KINDS or self.fencing_epoch < 1:
            raise ValueError("invalid checkpoint kind or fencing epoch")

    def as_mapping(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "CheckpointRecord":
        return cls(**dict(value))


@dataclass(frozen=True)
class VerificationReport:
    valid: bool
    state: str
    detail: str
    record: CheckpointRecord
    manifest: Mapping[str, Any] | None = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _decode_z(data: bytes) -> list[str]:
    return [part.decode("utf-8", "surrogateescape") for part in data.split(b"\0") if part]


class GitObjects:
    """Git plumbing limited to object writes, private indexes and Trellis refs."""

    def __init__(self, repo_root: Path | str) -> None:
        self.root = Path(repo_root).resolve()
        if self.run("rev-parse", "--is-inside-work-tree").strip() != b"true":
            raise CheckpointError(f"not a Git worktree: {self.root}")

    def run(self, *args: str, input_data: bytes | None = None, env: Mapping[str, str] | None = None,
            check: bool = True) -> bytes:
        process_env = os.environ.copy()
        process_env["GIT_OPTIONAL_LOCKS"] = "0"
        if env:
            process_env.update(env)
        result = subprocess.run(["git", *args], cwd=self.root, env=process_env, input=input_data,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if check and result.returncode:
            raise CheckpointError(result.stderr.decode("utf-8", "replace").strip() or f"git {' '.join(args)} failed")
        return result.stdout

    def text(self, *args: str, **kwargs: Any) -> str:
        return self.run(*args, **kwargs).decode("utf-8", "surrogateescape").strip()

    def head(self) -> str | None:
        value = self.run("rev-parse", "--verify", "HEAD", check=False)
        return value.decode().strip() or None

    def ref(self, name: str) -> str | None:
        value = self.run("rev-parse", "--verify", name, check=False)
        return value.decode().strip() or None

    def safe_path(self, relative: str) -> Path:
        pure = PurePosixPath(relative)
        if not relative or pure.is_absolute() or ".." in pure.parts or "\x00" in relative:
            raise CheckpointError(f"unsafe repository path: {relative!r}")
        path = self.root.joinpath(*pure.parts)
        try:
            path.parent.resolve().relative_to(self.root)
        except ValueError as exc:
            raise CheckpointError(f"path parent escapes repository: {relative}") from exc
        return path

    def tree_entries(self, treeish: str | None) -> dict[str, tuple[str, str]]:
        if treeish is None:
            return {}
        raw = self.run("ls-tree", "-rz", "--full-tree", treeish)
        result: dict[str, tuple[str, str]] = {}
        for item in raw.split(b"\0"):
            if not item:
                continue
            meta, raw_path = item.split(b"\t", 1)
            mode, _kind, oid = meta.decode().split(" ", 2)
            result[raw_path.decode("utf-8", "surrogateescape")] = (mode, oid)
        return result

    def index_entries(self) -> tuple[dict[str, tuple[str, str]], bytes]:
        raw = self.run("ls-files", "--stage", "-z")
        entries: dict[str, tuple[str, str]] = {}
        for item in raw.split(b"\0"):
            if not item:
                continue
            meta, raw_path = item.split(b"\t", 1)
            mode, oid, stage = meta.decode().split(" ")
            if stage != "0":
                raise CheckpointError("unmerged index entries require recovery before checkpoint")
            entries[raw_path.decode("utf-8", "surrogateescape")] = (mode, oid)
        return entries, raw

    def hash_bytes(self, data: bytes, path: str | None = None) -> str:
        args = ["hash-object", "-w"]
        if path is not None:
            args.extend(["--path", path])
        return self.text(*args, "--stdin", input_data=data)

    def current_blob(self, relative: str, fallback: tuple[str, str] | None = None) -> tuple[str, str] | None:
        path = self.safe_path(relative)
        if path.is_symlink():
            return "120000", self.hash_bytes(os.readlink(path).encode("utf-8", "surrogateescape"))
        if path.is_file():
            mode = "100755" if os.access(path, os.X_OK) and os.name != "nt" else "100644"
            return mode, self.hash_bytes(path.read_bytes(), relative)
        if path.is_dir() and fallback and fallback[0] == "160000":
            return fallback
        return None

    def private_index_tree(self, entries: Mapping[str, tuple[str, str]]) -> str:
        handle, name = tempfile.mkstemp(prefix="trellis-index-")
        os.close(handle)
        Path(name).unlink(missing_ok=True)
        try:
            env = {"GIT_INDEX_FILE": name}
            self.run("read-tree", "--empty", env=env)
            payload = b"".join(f"{mode} {oid}\t".encode() + path.encode("utf-8", "surrogateescape") + b"\0"
                               for path, (mode, oid) in sorted(entries.items()))
            if payload:
                self.run("update-index", "-z", "--index-info", input_data=payload, env=env)
            return self.text("write-tree", env=env)
        finally:
            Path(name).unlink(missing_ok=True)

    def index_tree(self) -> str:
        index_path = Path(self.text("rev-parse", "--git-path", "index"))
        if not index_path.is_absolute():
            index_path = self.root / index_path
        with tempfile.TemporaryDirectory(prefix="trellis-index-copy-") as directory:
            copy = Path(directory) / "index"
            if index_path.exists():
                shutil.copyfile(index_path, copy)
            else:
                self.run("read-tree", "--empty", env={"GIT_INDEX_FILE": str(copy)})
            return self.text("write-tree", env={"GIT_INDEX_FILE": str(copy)})


class CheckpointRuntime:
    def __init__(self, db: RuntimeDatabase, repo_root: Path | str, *, clock: Callable[[], datetime] | None = None,
                 owner_validator: Callable[[str, str, int], bool] | None = None) -> None:
        self.db, self.git = db, GitObjects(repo_root)
        self.clock, self.owner_validator = clock, owner_validator

    def _now(self) -> str:
        if self.clock is None:
            return _utc_now()
        value = self.clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()

    def _save(self, conn: sqlite3.Connection, record: CheckpointRecord, event: str) -> None:
        payload = canonical_json(record.as_mapping())
        conn.execute("""INSERT INTO runtime_entities(entity_type,entity_id,schema_version,state_json,updated_at)
                        VALUES ('checkpoint',?,?,?,?) ON CONFLICT(entity_type,entity_id) DO UPDATE SET
                        schema_version=excluded.schema_version,state_json=excluded.state_json,updated_at=excluded.updated_at""",
                     (record.checkpoint_id, SCHEMA_VERSION, payload, self._now()))
        conn.execute("INSERT INTO events(event_id,request_id,event_type,schema_version,payload_json,created_at) VALUES (?,?,?,?,?,?)",
                     (uuid4().hex, None, event, SCHEMA_VERSION, payload, self._now()))

    def _load(self, checkpoint_id: str) -> CheckpointRecord | None:
        row = self.db.conn.execute("SELECT state_json FROM runtime_entities WHERE entity_type='checkpoint' AND entity_id=?",
                                   (checkpoint_id,)).fetchone()
        return None if row is None else CheckpointRecord.from_mapping(json.loads(row["state_json"]))

    def get(self, checkpoint_id: str) -> CheckpointRecord:
        record = self._load(checkpoint_id)
        if record is None:
            raise CheckpointError(f"unknown checkpoint: {checkpoint_id}")
        return record

    def list(self, *, task_id: str | None = None, session_id: str | None = None,
             reason: str | None = None, include_swept: bool = False) -> tuple[CheckpointRecord, ...]:
        rows = self.db.conn.execute("SELECT state_json FROM runtime_entities WHERE entity_type='checkpoint'").fetchall()
        records = [CheckpointRecord.from_mapping(json.loads(row["state_json"])) for row in rows]
        return tuple(sorted((r for r in records if (task_id is None or r.task_id == task_id)
                            and (session_id is None or r.session_id == session_id)
                            and (reason is None or r.reason == reason)
                            and (include_swept or r.state != "swept")), key=lambda r: (r.created_at, r.checkpoint_id)))

    def _collect(self, extra_paths: Iterable[str] = ()) -> tuple[dict[str, Any], dict[str, tuple[str, str]]]:
        head = self.git.head()
        head_entries = self.git.tree_entries(head)
        index_entries, raw_index = self.git.index_entries()
        untracked = _decode_z(self.git.run("ls-files", "--others", "--exclude-standard", "-z"))
        paths = sorted(set(head_entries) | set(index_entries) | set(untracked) | set(extra_paths))
        snapshot: dict[str, tuple[str, str]] = {}
        file_entries: list[dict[str, Any]] = []
        for path in paths:
            base = index_entries.get(path) or head_entries.get(path)
            current = self.git.current_blob(path, base)
            if current is not None:
                snapshot[path] = current
            head_value = head_entries.get(path)
            if current is None:
                status = "deleted"
            elif head_value is None:
                status = "added"
            elif current != head_value:
                status = "modified"
            else:
                status = "clean"
            file_entries.append({"path": path, "mode": None if current is None else current[0],
                                 "blob": None if current is None else current[1],
                                 "head_mode": None if head_value is None else head_value[0],
                                 "head_blob": None if head_value is None else head_value[1], "status": status,
                                 "boundary": "submodule" if base and base[0] == "160000" else None})
        deleted = {e["head_blob"]: e["path"] for e in file_entries if e["status"] == "deleted" and e["head_blob"]}
        renames = [{"old_path": deleted[e["blob"]], "path": e["path"]} for e in file_entries
                   if e["status"] == "added" and e["blob"] in deleted]
        if deleted:
            # Snapshot blobs intentionally preserve raw worktree bytes, while HEAD blobs may have passed
            # through Git's CRLF clean filter. Use a comparison-only normalized digest for rename evidence.
            normalized_deleted = {hashlib.sha256(self.git.run("cat-file", "blob", oid).replace(b"\r\n", b"\n")).digest(): path
                                  for oid, path in deleted.items()}
            known_targets = {item["path"] for item in renames}
            for entry in file_entries:
                if entry["status"] != "added" or entry["path"] in known_targets or entry["mode"] == "160000":
                    continue
                path = self.git.safe_path(entry["path"])
                data = os.readlink(path).encode("utf-8", "surrogateescape") if path.is_symlink() else path.read_bytes()
                old_path = normalized_deleted.get(hashlib.sha256(data.replace(b"\r\n", b"\n")).digest())
                if old_path is not None:
                    renames.append({"old_path": old_path, "path": entry["path"]})
        index_digest = hashlib.sha256(raw_index).hexdigest()
        return {"head": head, "index_digest": index_digest, "files": file_entries, "renames": renames}, snapshot

    def create(self, *, task_id: str, session_id: str, fencing_epoch: int, reason: str,
               kind: str = "checkpoint", protection: bool = False, manual_only: bool | None = None,
               checkpoint_id: str | None = None, paths: Iterable[str] = ()) -> CheckpointRecord:
        if not task_id or not session_id or not reason or fencing_epoch < 1 or kind not in CHECKPOINT_KINDS:
            raise CheckpointError("known Task/session/reason, positive epoch and valid kind are required")
        if self.owner_validator is not None and not self.owner_validator(task_id, session_id, fencing_epoch):
            raise CheckpointError("unknown or fenced checkpoint owner")
        checkpoint_id = checkpoint_id or uuid4().hex
        existing = self._load(checkpoint_id)
        if existing is not None:
            supplied = (task_id, session_id, fencing_epoch, reason, kind)
            persisted = (existing.task_id, existing.session_id, existing.fencing_epoch, existing.reason, existing.kind)
            if supplied != persisted:
                raise CheckpointError("checkpoint id replay changed identity")
            return existing
        normalized_paths = tuple(self.git.safe_path(path).relative_to(self.git.root).as_posix() for path in paths)
        collected, snapshot = self._collect(normalized_paths)
        tree = self.git.private_index_tree(snapshot)
        index_tree = self.git.index_tree()
        dirty_hash = hashlib.sha256(canonical_json(collected["files"]).encode()).hexdigest()
        manual = reason in MANUAL_REASONS if manual_only is None else manual_only
        prefix = "rescue" if kind == "rescue" else "checkpoints"
        ref = f"refs/trellis/{prefix}/{checkpoint_id}"
        manifest = {"version": MANIFEST_VERSION, "tree": tree, "checkpoint_id": checkpoint_id, "ref": ref,
                    "task_id": task_id, "session_id": session_id,
                    "fencing_epoch": fencing_epoch, "reason": reason, "kind": kind, "created_at": self._now(),
                    "index_tree": index_tree, "protection": protection, "manual_only": manual, **collected}
        manifest_json = canonical_json(manifest).encode("utf-8")
        manifest_object = self.git.hash_bytes(manifest_json)
        manifest_hash = hashlib.sha256(manifest_json).hexdigest()
        message = f"trellis-workspace-checkpoint-v1\nmanifest {manifest_object}\nmanifest-sha256 {manifest_hash}\n".encode()
        args = ["commit-tree", tree]
        if collected["head"]:
            args.extend(["-p", collected["head"]])
        object_id = self.git.text(*args, input_data=message)
        self.git.run("update-ref", ref, object_id, "0" * len(object_id))
        record = CheckpointRecord(checkpoint_id, ref, object_id, manifest_object, manifest_hash, collected["head"],
                                  index_tree, dirty_hash,
                                  task_id, session_id, fencing_epoch, reason, kind, "active", manifest["created_at"],
                                  protection, manual)
        with self.db.transaction() as conn:
            self._save(conn, record, "checkpoint.created")
        report = self.verify(record)
        if not report.valid:
            raise CheckpointVerificationError(report.detail)
        return report.record

    def _manifest_from_object(self, object_id: str) -> tuple[dict[str, Any], str, str, str]:
        raw = self.git.run("cat-file", "commit", object_id).decode("utf-8", "replace")
        header, _, message = raw.partition("\n\n")
        tree_line = next((line for line in header.splitlines() if line.startswith("tree ")), "")
        manifest_line = next((line for line in message.splitlines() if line.startswith("manifest ")), "")
        hash_line = next((line for line in message.splitlines() if line.startswith("manifest-sha256 ")), "")
        if not tree_line or not manifest_line or not hash_line:
            raise CheckpointVerificationError("checkpoint commit metadata is incomplete")
        tree, manifest_object, expected_hash = tree_line.split()[1], manifest_line.split()[1], hash_line.split()[1]
        manifest_bytes = self.git.run("cat-file", "blob", manifest_object)
        actual_hash = hashlib.sha256(manifest_bytes).hexdigest()
        if actual_hash != expected_hash:
            raise CheckpointVerificationError("manifest hash mismatch")
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        if manifest.get("version") != MANIFEST_VERSION or manifest.get("tree") != tree:
            raise CheckpointVerificationError("manifest version/tree mismatch")
        parents = [line.split()[1] for line in header.splitlines() if line.startswith("parent ")]
        expected_parents = [] if manifest.get("head") is None else [manifest["head"]]
        if parents != expected_parents:
            raise CheckpointVerificationError("manifest/commit parent mismatch")
        return manifest, tree, manifest_object, actual_hash

    def verify(self, value: CheckpointRecord | str, *, require_ref: bool = True) -> VerificationReport:
        record = self.get(value) if isinstance(value, str) else value
        try:
            target = self.git.ref(record.ref)
            if target != record.object_id and (require_ref or target is not None):
                raise CheckpointVerificationError("ref/object mismatch")
            manifest, tree, manifest_object, manifest_hash = self._manifest_from_object(record.object_id)
            if (manifest_object, manifest_hash) != (record.manifest_object, record.manifest_hash):
                raise CheckpointVerificationError("record/manifest mismatch")
            dirty_hash = hashlib.sha256(canonical_json(manifest.get("files", [])).encode()).hexdigest()
            expected = (record.checkpoint_id, record.ref, record.task_id, record.session_id,
                        record.fencing_epoch, record.reason, record.kind,
                        record.created_at, record.head, record.index_tree, record.dirty_hash,
                        record.protection, record.manual_only)
            actual = (manifest.get("checkpoint_id"), manifest.get("ref"), manifest.get("task_id"),
                      manifest.get("session_id"), manifest.get("fencing_epoch"),
                      manifest.get("reason"), manifest.get("kind"), manifest.get("created_at"),
                      manifest.get("head"), manifest.get("index_tree"), dirty_hash,
                      manifest.get("protection"), manifest.get("manual_only"))
            if actual != expected:
                raise CheckpointVerificationError("manifest/entity metadata mismatch")
            if self.owner_validator is not None and not self.owner_validator(record.task_id, record.session_id, record.fencing_epoch):
                raise CheckpointVerificationError("checkpoint owner is unknown or fenced")
            tree_entries = self.git.tree_entries(tree)
            expected_entries = {entry["path"]: (entry["mode"], entry["blob"])
                                for entry in manifest.get("files", []) if entry.get("blob") is not None}
            if tree_entries != expected_entries:
                raise CheckpointVerificationError("manifest/tree entries mismatch")
            return VerificationReport(True, record.state, "verified", record, manifest)
        except (CheckpointError, ValueError, KeyError, json.JSONDecodeError) as exc:
            invalid = replace(record, state="invalid")
            try:
                with self.db.transaction() as conn:
                    self._save(conn, invalid, "checkpoint.invalid")
            except Exception:
                pass
            return VerificationReport(False, "invalid", str(exc), invalid, None)

    def manifest(self, value: CheckpointRecord | str) -> Mapping[str, Any]:
        report = self.verify(value)
        if not report.valid or report.manifest is None:
            raise CheckpointVerificationError(report.detail)
        return report.manifest

    def reconcile_refs(self) -> tuple[CheckpointRecord, ...]:
        recovered: list[CheckpointRecord] = []
        raw = self.git.run("for-each-ref", "--format=%(refname)%00%(objectname)",
                           "refs/trellis/checkpoints", "refs/trellis/rescue")
        for line in raw.splitlines():
            if b"\0" not in line:
                continue
            ref_raw, oid_raw = line.split(b"\0", 1)
            ref, oid = ref_raw.decode(), oid_raw.decode()
            checkpoint_id = ref.rsplit("/", 1)[-1]
            if self._load(checkpoint_id) is not None:
                continue
            try:
                manifest, _tree, manifest_object, manifest_hash = self._manifest_from_object(oid)
                if (manifest.get("checkpoint_id"), manifest.get("ref")) != (checkpoint_id, ref):
                    raise CheckpointVerificationError("manifest/ref identity mismatch")
                record = CheckpointRecord(checkpoint_id, ref, oid, manifest_object, manifest_hash, manifest.get("head"),
                                          manifest.get("index_tree", "unknown"),
                                          hashlib.sha256(canonical_json(manifest.get("files", [])).encode()).hexdigest(),
                                          manifest["task_id"], manifest["session_id"], manifest["fencing_epoch"],
                                          manifest["reason"], manifest["kind"], "active", manifest["created_at"],
                                          bool(manifest.get("protection")), bool(manifest.get("manual_only")))
                with self.db.transaction() as conn:
                    self._save(conn, record, "checkpoint.recovered")
                recovered.append(record)
            except Exception:
                continue
        return tuple(recovered)


CheckpointStore = CheckpointRuntime
