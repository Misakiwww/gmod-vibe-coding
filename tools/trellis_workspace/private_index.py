from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable, Mapping


class PrivateIndexError(RuntimeError):
    pass


@dataclass(frozen=True)
class GitIdentity:
    default_index_hash: str
    head_ref: str | None
    head_oid: str | None
    stash_oid: str | None
    non_target_hash: str


@dataclass(frozen=True)
class TreeResult:
    tree: str
    blobs: dict[str, str | None]


class GitRepository:
    """Small Git plumbing adapter which never selects the default index for writes."""

    def __init__(self, repo_root: Path | str) -> None:
        self.root = Path(repo_root).resolve()
        if self.run("rev-parse", "--is-inside-work-tree").strip() != b"true":
            raise PrivateIndexError(f"not a Git worktree: {self.root}")
        common = self.text("rev-parse", "--git-common-dir")
        self.common_dir = (self.root / common).resolve() if not Path(common).is_absolute() else Path(common).resolve()

    def run(
        self,
        *args: str,
        env: Mapping[str, str] | None = None,
        input_data: bytes | None = None,
        check: bool = True,
    ) -> bytes:
        process_env = os.environ.copy()
        process_env["GIT_OPTIONAL_LOCKS"] = "0"
        if env:
            process_env.update(env)
        result = subprocess.run(
            ["git", *args], cwd=self.root, env=process_env, input=input_data,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if check and result.returncode:
            detail = result.stderr.decode("utf-8", "replace").strip()
            raise PrivateIndexError(detail or f"git {' '.join(args)} failed")
        return result.stdout

    def text(self, *args: str, **kwargs: object) -> str:
        return self.run(*args, **kwargs).decode("utf-8", "surrogateescape").strip()

    def ref(self, ref: str) -> str | None:
        value = self.run("rev-parse", "--verify", ref, check=False).decode().strip()
        return value or None

    def is_canonical_ref(self, ref: str) -> bool:
        return self.text("check-ref-format", "--normalize", ref, check=False) == ref

    def _safe_path(self, value: str) -> Path:
        pure = PurePosixPath(value)
        if not value or pure.is_absolute() or ".." in pure.parts or "\x00" in value:
            raise PrivateIndexError(f"unsafe repository path: {value!r}")
        path = self.root.joinpath(*pure.parts)
        try:
            path.parent.resolve().relative_to(self.root)
        except ValueError as exc:
            raise PrivateIndexError(f"path escapes repository: {value}") from exc
        return path

    def blob_hash(self, path: str) -> str | None:
        target = self._safe_path(path)
        if target.is_symlink():
            data = os.readlink(target).encode("utf-8", "surrogateescape")
        elif target.is_file():
            data = target.read_bytes()
        else:
            return None
        return self.text("hash-object", "--path", path, "--stdin", input_data=data)

    def default_index_hash(self) -> str:
        index = Path(self.text("rev-parse", "--git-path", "index"))
        if not index.is_absolute():
            index = self.root / index
        return "missing" if not index.exists() else hashlib.sha256(index.read_bytes()).hexdigest()

    def _non_target_hash(self, target_paths: Iterable[str]) -> str:
        excluded = {PurePosixPath(path).as_posix() for path in target_paths}
        digest = hashlib.sha256()
        for path in sorted(self.root.rglob("*"), key=lambda item: item.as_posix()):
            try:
                relative = path.relative_to(self.root).as_posix()
            except ValueError:
                continue
            if relative == ".git" or relative.startswith(".git/") or relative in excluded or path.is_dir():
                continue
            digest.update(relative.encode("utf-8", "surrogateescape") + b"\0")
            if path.is_symlink():
                digest.update(b"L" + os.readlink(path).encode("utf-8", "surrogateescape"))
            else:
                digest.update(b"F" + hashlib.sha256(path.read_bytes()).digest())
        return digest.hexdigest()

    def identity(self, target_paths: Iterable[str]) -> GitIdentity:
        head_ref = self.text("symbolic-ref", "-q", "HEAD") or None
        return GitIdentity(
            self.default_index_hash(), head_ref, self.ref("HEAD"), self.ref("refs/stash"),
            self._non_target_hash(target_paths),
        )

    def assert_identity(
        self, before: GitIdentity, target_paths: Iterable[str], *, expected_head: str | None = None
    ) -> GitIdentity:
        after = self.identity(target_paths)
        expected = before.head_oid if expected_head is None else expected_head
        if (
            after.default_index_hash != before.default_index_hash
            or after.head_ref != before.head_ref
            or after.head_oid != expected
            or after.stash_oid != before.stash_oid
            or after.non_target_hash != before.non_target_hash
        ):
            raise PrivateIndexError(f"Git identity changed outside coordinator allowance: {before!r} -> {after!r}")
        return after


class PrivateIndex:
    def __init__(self, git: GitRepository, base: str | None) -> None:
        self.git, self.base = git, base
        handle, name = tempfile.mkstemp(prefix="trellis-commit-index-")
        os.close(handle)
        self.path = Path(name)
        self.path.unlink(missing_ok=True)
        self.env = {"GIT_INDEX_FILE": str(self.path)}

    def __enter__(self) -> "PrivateIndex":
        self.git.run("read-tree", self.base if self.base is not None else "--empty", env=self.env)
        return self

    def __exit__(self, *_: object) -> None:
        self.path.unlink(missing_ok=True)
        Path(f"{self.path}.lock").unlink(missing_ok=True)

    def materialize(self, paths: Iterable[str]) -> TreeResult:
        normalized = tuple(sorted(set(paths)))
        if not normalized:
            raise PrivateIndexError("at least one commit path is required")
        for path in normalized:
            self.git._safe_path(path)
        self.git.run("add", "-A", "--", *normalized, env=self.env)
        tree = self.git.text("write-tree", env=self.env)
        blobs: dict[str, str | None] = {}
        for path in normalized:
            raw = self.git.run("ls-tree", "-z", tree, "--", path)
            if not raw:
                blobs[path] = None
                continue
            meta = raw.split(b"\t", 1)[0].decode().split()
            blobs[path] = meta[2] if len(meta) == 3 else None
        return TreeResult(tree, blobs)
