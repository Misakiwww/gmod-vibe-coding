from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from ...db import RuntimeDatabase


def git(root: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                            errors="surrogateescape", check=False)
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or "git failed")
    return result.stdout.strip()


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class RepositoryBaseline:
    head: str
    index_digest: str
    stash: str
    tracked: dict[str, str]
    untracked: dict[str, str]


@dataclass
class RepositoryFixture:
    base: Path
    root: Path
    common_dir: Path
    db_path: Path
    nonce: str
    real_repository: Path

    def validate_disposable(self) -> None:
        base, root, common, real = (x.resolve() for x in (self.base, self.root, self.common_dir, self.real_repository))
        root.relative_to(base); common.relative_to(base)
        if root == real or common == real or real in root.parents or root in real.parents:
            raise RuntimeError("E2E repository overlaps the real repository")
        marker = json.loads((root / ".trellis-e2e-disposable.json").read_text(encoding="utf-8"))
        if marker != {"nonce": self.nonce}:
            raise RuntimeError("disposable marker mismatch")

    def open_db(self) -> RuntimeDatabase:
        self.validate_disposable()
        value = RuntimeDatabase(self.db_path).open(); value.migrate(); return value

    def worker_spec(self, operation: str, payload: dict, evidence: Path) -> dict:
        self.validate_disposable()
        return {"operation": operation, "payload": payload, "evidence_path": str(evidence.resolve()),
                "fixture_base": str(self.base.resolve()), "repository": str(self.root.resolve()),
                "common_dir": str(self.common_dir.resolve()), "db_path": str(self.db_path.resolve()),
                "disposable_nonce": self.nonce, "real_repository": str(self.real_repository.resolve())}

    def spawn_worker(self, operation: str, payload: dict, evidence: Path) -> subprocess.Popen[str]:
        spec = evidence.with_suffix(".spec.json")
        spec.write_text(json.dumps(self.worker_spec(operation, payload, evidence), sort_keys=True), encoding="utf-8")
        return subprocess.Popen([sys.executable, "-m", "tools.trellis_workspace.e2e.fixtures.fault_injector",
                                 "--worker-spec", str(spec)], cwd=self.real_repository,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace")

    def baseline(self) -> RepositoryBaseline:
        self.validate_disposable()
        index = Path(git(self.root, "rev-parse", "--git-path", "index"))
        if not index.is_absolute(): index = self.root / index
        tracked = {p: file_digest(self.root / p) for p in filter(None, git(self.root, "ls-files", "-z").split("\0"))
                   if p != ".trellis-e2e-disposable.json"}
        untracked = {}
        raw = git(self.root, "ls-files", "--others", "--exclude-standard", "-z")
        for p in filter(None, raw.split("\0")):
            if p != ".trellis-e2e-disposable.json": untracked[p] = file_digest(self.root / p)
        return RepositoryBaseline(git(self.root, "rev-parse", "HEAD"),
                                  hashlib.sha256(index.read_bytes()).hexdigest(),
                                  git(self.root, "rev-parse", "refs/stash", check=False), tracked, untracked)


class RepositoryFactory:
    def __init__(self, fixture_base: Path, real_repository: Path) -> None:
        self.base, self.real = fixture_base.resolve(), real_repository.resolve()

    def create(self, seed: int, *, tracked: int = 500, untracked: int = 300) -> RepositoryFixture:
        root = self.base / f"repo-{seed}-{uuid4().hex[:8]}"; root.mkdir(parents=True)
        git(root, "init", "-b", "main"); git(root, "config", "user.name", "E2E")
        git(root, "config", "user.email", "e2e@example.invalid")
        nonce = uuid4().hex
        (root / ".trellis-e2e-disposable.json").write_text(json.dumps({"nonce": nonce}), encoding="utf-8")
        special_tracked = ["tracked/space name.txt", "tracked/unicode-路径.txt", "tracked/nested/deep/file.txt"]
        for i in range(tracked):
            relative = special_tracked[i] if i < len(special_tracked) else f"tracked/t-{i:04}.txt"
            path = root / relative; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(f"{seed}:{i}\n", encoding="utf-8")
        git(root, "add", "--", "tracked"); git(root, "commit", "-m", "tracked corpus")
        special_untracked = ["untracked/space item.txt", "untracked/unicode-文件.txt"]
        for i in range(untracked):
            relative = special_untracked[i] if i < len(special_untracked) else f"untracked/u-{i:04}.txt"
            path = root / relative; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(f"u:{seed}:{i}\n", encoding="utf-8")
        common = Path(git(root, "rev-parse", "--git-common-dir"))
        if not common.is_absolute(): common = root / common
        fixture = RepositoryFixture(self.base, root, common.resolve(), self.base / f"runtime-{nonce}.db", nonce, self.real)
        fixture.validate_disposable(); return fixture


class ConvergenceOracle:
    @staticmethod
    def assert_files(baseline: RepositoryBaseline, current: RepositoryBaseline, *, allow_head_change: bool = False) -> None:
        if not allow_head_change and current.head != baseline.head: raise AssertionError("HEAD changed")
        if current.tracked != baseline.tracked or current.untracked != baseline.untracked:
            raise AssertionError("tracked/untracked corpus changed")
        if current.index_digest != baseline.index_digest or current.stash != baseline.stash:
            raise AssertionError("default index or stash changed")
