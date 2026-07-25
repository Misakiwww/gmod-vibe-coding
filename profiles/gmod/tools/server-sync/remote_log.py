"""Remote server logging — write to remote + pull back to local.

Shared by all operation-machine entry points that hold a ``RemoteEngine``:
``tools/cli/`` (via ``_engines.py``), ``tools/server-sync/server-sync.py``,
and ``tools/hotreload/stage.py``. ``apply_daemon.py`` runs on the server
itself (no SSH engine) and is intentionally not a consumer.

Two-phase logging, both keyed off the same remote directory
``<Staging_parent>/_serversync_logs/``:

* ``log_remote``    — SSH-append one structured line to the remote daily log.
* ``pull_remote_logs`` — rsync (scp fallback) the remote dir back to
  ``tools/logs/remote/<server>/``.

Convention: operator comes from ``policy.get_operator`` (single source of
truth), branch from git. Remote paths are forced to POSIX (Linux server).
"""

from __future__ import annotations

import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

# policy.py lives next to this module in tools/server-sync/. Callers that
# already put tools/server-sync/ on sys.path (stage.py, server-sync.py) get
# this import for free; _engines.py adds the dir explicitly.
from policy import get_operator


def _project_root() -> str:
    """Derive project root from this script's location (not CWD).

    ``tools/server-sync/remote_log.py`` → repo root three levels up.
    """
    return str(Path(__file__).resolve().parent.parent.parent)


def _git_branch() -> str:
    """Return current git branch name (``"?"`` on any failure)."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=5,
            cwd=_project_root(),
        )
        return result.stdout.strip()
    except Exception:
        return "?"


def remote_log_dir(engine: Any) -> str | None:
    """Derive the remote log directory from the engine's target config.

    Convention: ``<Staging_parent>/_serversync_logs/``
    (e.g. ``/data/testserver/_serversync_logs/``)

    注意:远端是 Linux,路径必须用正斜杠。Windows 的 pathlib 会拼出反斜杠,
    导致 rsync/scp 到远端找不到目录,故强制转 POSIX。
    """
    try:
        staging = engine.tgt.get("Staging") or engine.tgt.get("HotreloadShadow")
        if not staging:
            return None
        return str(Path(staging).parent / "_serversync_logs").replace("\\", "/")
    except (AttributeError, KeyError):
        return None


def log_remote(engine: Any, operation: str, detail: str = "", summary: str | None = None) -> None:
    """Append a structured log entry to the remote server's log file.

    Runs via SSH on the same engine instance.  The log file is at
    ``remote_log_dir(engine) / YYYY-MM-DD.log``.

    Args:
        engine: RemoteEngine instance.
        operation: Machine-oriented operation label (e.g. ``"deploy|live|ok"``).
        detail: Additional machine-oriented details (e.g. ``target=test``).
        summary: Human-readable one-line summary of what was done.
    """
    log_dir = remote_log_dir(engine)
    if not log_dir:
        return

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    op = get_operator()
    branch = _git_branch()
    parts = [f"[{timestamp}] {operation} | operator={op} | branch={branch}"]
    if summary:
        parts.append(f" | summary={summary}")
    if detail:
        parts.append(f" | {detail}")
    log_line = "".join(parts) + "\n"

    # Escape for single-quote SSH safety
    safe_line = log_line.replace("'", "'\\''")
    cmd = (
        f"mkdir -p {log_dir} && "
        f"echo '{safe_line}' >> {log_dir}/{datetime.now():%Y-%m-%d}.log"
    )
    try:
        engine._ssh_exec(cmd)
    except Exception:
        pass  # logging must never block the operation


def pull_remote_logs(engine: Any, server_name: str) -> None:
    """Rsync (or SCP fallback) remote ``_serversync_logs/`` → local.

    Local path: ``tools/logs/remote/<server>/``
    """
    log_dir = remote_log_dir(engine)
    if not log_dir:
        return

    local_log_dir = Path(_project_root()) / "tools" / "logs" / "remote" / server_name
    local_log_dir.mkdir(parents=True, exist_ok=True)

    ssh_alias = getattr(engine, "alias", "?")
    today = datetime.now().strftime("%Y-%m-%d")

    # Try rsync first, fall back to scp
    if shutil.which("rsync"):
        ssh_cfg = getattr(engine, "ssh_config", None)
        ssh_e = f"ssh -F {ssh_cfg}" if ssh_cfg else "ssh"
        try:
            subprocess.run(
                ["rsync", "-rl", "--safe-links", "-e", ssh_e,
                 f"{ssh_alias}:{log_dir}/", str(local_log_dir)],
                capture_output=True, timeout=30,
            )
            return
        except Exception:
            pass

    # Fallback: SCP today's log file only
    try:
        subprocess.run(
            ["scp", f"{ssh_alias}:{log_dir}/{today}.log",
             str(local_log_dir / f"{today}.log")],
            capture_output=True, timeout=30,
        )
    except Exception:
        pass


def log_and_pull(engine: Any, server_name: str, operation: str, detail: str = "", summary: str | None = None) -> None:
    """Convenience: write remote log entry + pull logs back."""
    log_remote(engine, operation, detail=detail, summary=summary)
    pull_remote_logs(engine, server_name)
