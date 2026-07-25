from __future__ import annotations

import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    if len(sys.argv) < 2:
        print("workspace_bridge requires an operation", file=sys.stderr)
        return 2
    operation, rest = sys.argv[1], sys.argv[2:]
    if operation in {"enter", "status", "report", "update-plan"}:
        return subprocess.run(
            [sys.executable, "-m", "tools.trellis_workspace.cli", operation, *rest],
            cwd=REPO_ROOT, check=False,
        ).returncode
    if operation == "task-current":
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / ".trellis" / "scripts" / "task.py"), "current", *rest],
            cwd=REPO_ROOT, check=False,
        ).returncode
    if operation == "task-bind":
        print("task-bind is performed atomically by workspace enter registration", file=sys.stderr)
        return 1
    print(f"unsupported workspace bridge operation: {operation}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
