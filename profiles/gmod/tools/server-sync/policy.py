"""Shared policy loading and filtering functions for server-sync tools."""

import hashlib
import json
import os
import re
import shutil
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

_DEFAULT_POLICY_DIR = Path(__file__).resolve().parent / "policy"
_TARGET_ONLY_KEYS = frozenset({"SshAlias", "Root", "Staging", "HotreloadShadow", "SshConfig"})
_SYNC_MD_HEADER_FIRST_COL = frozenset({"文件", "file", "path", "文件 / path"})


# ---------------------------------------------------------------------------
# File-system helpers (used by sync/deploy/remote)
# ---------------------------------------------------------------------------

def get_files_recursive(root: Path) -> list[Path]:
    """Return sorted paths of all files and directories under root."""
    if not root.exists():
        return []
    return sorted(root.rglob("*"))


def relative_path(root: Path, filepath: Path) -> str:
    """Return filepath relative to root as a string."""
    return str(filepath.relative_to(root))

@dataclass
class Paths:
    server_addons: Path
    server_jb: Path
    project_addons: Path
    project_jb: Path
    project_root: Path
    server_root: Path


def _yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"policy 模块缺失: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        raise ValueError(f"policy file empty/invalid: {path}")
    if not isinstance(data, dict):
        raise ValueError(f"policy file must be a mapping: {path}")
    return data


def _check_scalar_key_conflicts(parts: list[dict[str, Any]]) -> None:
    seen: dict[str, int] = {}
    for part in parts:
        for key in part:
            if key in seen:
                raise ValueError(
                    f"policy 标量/列表键冲突: {key!r} 出现在多个模块文件中"
                )
            seen[key] = 1


def _check_target_only_keys(parts: list[dict[str, Any]]) -> None:
    for part in parts:
        bad = _TARGET_ONLY_KEYS.intersection(part.keys())
        if bad:
            raise ValueError(
                f"policy target 专属键 {sorted(bad)} 只能出现在 policy/targets/*.yaml"
            )


def _load_policy_dir(policy_dir: Path) -> dict[str, Any]:
    base = _yaml(policy_dir / "_base.yaml")
    filters = _yaml(policy_dir / "filters.yaml")
    remote_filters = _yaml(policy_dir / "remote-filters.yaml")
    gluapack = _yaml(policy_dir / "gluapack.yaml")
    test_tgt = _yaml(policy_dir / "targets" / "test.yaml")
    prod_tgt = _yaml(policy_dir / "targets" / "prod.yaml")

    _check_scalar_key_conflicts([base, filters, remote_filters, gluapack])
    _check_target_only_keys([base, filters, remote_filters, gluapack])

    merged: dict[str, Any] = {}
    for part in (base, filters, remote_filters, gluapack):
        merged.update(part)

    merged["RemoteTargets"] = {}
    for name, tgt_cfg in (("test", test_tgt), ("prod", prod_tgt)):
        if tgt_cfg:
            merged["RemoteTargets"][name] = tgt_cfg
    return merged


def load_policy(policy_path: str | None = None) -> dict[str, Any]:
    """Load policy from a single policy.yaml (default) or a modular policy/ dir.

    Resolution order when *policy_path* is None:
      1. ``policy.yaml`` next to this module (generic profile convention).
      2. ``policy/`` directory next to this module (modular layout).
    """
    if policy_path is None:
        single = Path(__file__).resolve().parent / "policy.yaml"
        if single.is_file():
            data = yaml.safe_load(single.read_text(encoding="utf-8"))
            if data is None or not isinstance(data, dict):
                raise ValueError("policy file empty/invalid")
            return data
        return _load_policy_dir(_DEFAULT_POLICY_DIR)
    path = Path(policy_path)
    if path.is_file():
        warnings.warn(
            "single-file policy.yaml deprecated; use policy/ dir",
            DeprecationWarning,
            stacklevel=2,
        )
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if data is None or not isinstance(data, dict):
            raise ValueError("policy file empty/invalid")
        return data
    if path.is_dir():
        return _load_policy_dir(path)
    raise FileNotFoundError(f"policy path not found: {policy_path}")


def _is_sync_md_separator_row(cells: list[str]) -> bool:
    if not cells:
        return True
    for cell in cells:
        s = cell.strip()
        if not s:
            continue
        if all(ch in "-: " for ch in s):
            continue
        return False
    return True


def _is_sync_md_header_row(first_col: str) -> bool:
    key = first_col.strip().lower()
    if key in _SYNC_MD_HEADER_FIRST_COL or key == "#":
        return True
    for token in ("文件", "file", "path", "验证", "方法"):
        if token in key:
            return True
    return False


def parse_sync_md_paths(md_path: str | Path) -> list[str]:
    """Extract repo-relative paths from sync.md table first column (backtick paths).

    Only paths already in repo-relative form (``addons/...`` or ``<project_gamemode>/...``)
    are accepted. Addon-internal shorthand like ``lua/foo.lua`` (relative to an addon
    root, not the repo) is **rejected with a warning** — the sync.md author must write
    the full repo-relative path. This keeps the parser generic rather than overfitting
    to one sample's convention (design §3 / §3.5).
    """
    path = Path(md_path)
    if not path.is_file():
        raise FileNotFoundError(f"sync.md 不可读: {md_path}")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"sync.md 为空: {md_path}")

    result: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        inner = stripped.strip("|").strip()
        cells = [c.strip() for c in inner.split("|")]
        if _is_sync_md_separator_row(cells):
            continue
        if not cells:
            continue
        first = cells[0].strip().strip("`").strip()
        if not first or _is_sync_md_header_row(first):
            continue
        if re.fullmatch(r"\d+", first):
            continue
        try:
            norm = normalize_repo_path(first)
        except ValueError as e:
            warnings.warn(f"sync.md 跳过非法路径 {first!r}: {e}", stacklevel=2)
            continue
        if norm not in seen:
            seen.add(norm)
            result.append(norm)
    return result


def collect_include_paths(
    *,
    path_args: list[str] | None = None,
    file_args: list[str] | None = None,
    sync_md_args: list[str] | None = None,
    project_root: Path | None = None,
) -> list[str]:
    """Merge --path / --file / --sync-md into one deduped include list.

    --path: normalize only (no existence check).
    --file / paths from --sync-md: normalize + must be a regular file under project_root.
    """
    root = (project_root or Path(".")).resolve()
    result: list[str] = []
    seen: set[str] = set()

    def _append(norm: str) -> None:
        if norm not in seen:
            seen.add(norm)
            result.append(norm)

    for raw in normalize_include_paths(path_args):
        _append(raw)

    def _validate_file(norm: str, *, source: str) -> None:
        full = root / Path(*norm.split("/"))
        if full.is_dir():
            raise ValueError(
                f"{source} 指向目录 {norm!r},请用 --path 指定目录或前缀"
            )
        if not full.is_file():
            raise ValueError(f"{source} 文件不存在: {norm}")

    for raw in file_args or []:
        norm = normalize_repo_path(raw)
        _validate_file(norm, source="--file")
        _append(norm)

    for md in sync_md_args or []:
        for norm in parse_sync_md_paths(md):
            _validate_file(norm, source=f"--sync-md ({md})")
            _append(norm)

    return result


# ---------------------------------------------------------------------------
# Structured run logs (human-readable text format)
# ---------------------------------------------------------------------------

# Long lists/arrays are truncated to this many entries in the log to keep it
# readable. The full count is still shown ("… 还有 N 个").
_LOG_LIST_PREVIEW = 10


def _format_value(v: Any) -> str:
    """Format a single field value for human-readable log output."""
    if isinstance(v, bool):
        return "✓" if v else "✗"
    if isinstance(v, (list, tuple)):
        n = len(v)
        if n == 0:
            return "[]"
        # Show preview items, one per line (indented).
        preview = list(v)[:_LOG_LIST_PREVIEW]
        items = "\n".join(f"      {item}" for item in preview)
        if n > _LOG_LIST_PREVIEW:
            items += f"\n      … 还有 {n - _LOG_LIST_PREVIEW} 个"
        return f"[\n{items}\n    ]"
    if isinstance(v, dict):
        if not v:
            return "{}"
        pairs = "\n".join(f"      {k}={val}" for k, val in v.items())
        return f"{{\n{pairs}\n    }}"
    return str(v)


class RunLogger:
    """Best-effort human-readable run logger for deployment scripts.

    Writes plain-text logs (one event per block) that are easy to read in a
    text editor or `tail -f`. Long lists are previewed + truncated.

    All events for the same calendar day go into a single daily file at
    ``log_dir / YYYY-MM-DD.log``, regardless of how many times the tool
    is invoked or which tool (server-sync / hotreload) is writing.
    """

    def __init__(self, log_dir: str | Path, tool: str, mode: str, target: str | None = None) -> None:
        self.tool = tool
        self.mode = mode
        self.target = target or "unknown"
        # 按日期跟踪 header 写入，确保 daemon 跨天后正确写 header 到新日文件
        self._header_date: str | None = None
        self._log_dir: Path | None = None
        try:
            self._log_dir = Path(log_dir)
            self._log_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:  # noqa: BLE001 - logging must never block deploy
            print(f"    [日志] warning: 初始化日志失败: {e}")

    def _daily_path(self) -> Path | None:
        """Return the daily log file path (YYYY-MM-DD.log), or None if
        the log directory could not be created."""
        if self._log_dir is None:
            return None
        return self._log_dir / f"{datetime.now():%Y-%m-%d}.log"

    def _ensure_header(self) -> None:
        """Write an invocation separator header to today's daily file, but
        only once per calendar day per RunLogger instance.

        This lets multiple invocations (and long-running daemons across
        midnight) each produce a clear ``=== tool mode → target ===``
        marker in the daily file.
        """
        if self._log_dir is None:
            return
        today = datetime.now().strftime("%Y-%m-%d")
        if self._header_date == today:
            return
        self._header_date = today
        path = self._daily_path()
        ts = datetime.now().strftime("%H:%M:%S")
        header = f"\n[{ts}] === {self.tool} {self.mode} → {self.target} ===\n"
        try:
            with path.open("a", encoding="utf-8") as f:
                f.write(header)
        except Exception:
            pass

    def event(self, event: str, **fields: Any) -> None:
        if self._log_dir is None:
            return
        self._ensure_header()
        path = self._daily_path()
        ts = datetime.now().strftime("%H:%M:%S")
        parts = [f"[{ts}] {event}"]
        # Format key fields inline (scalar values) or as blocks (lists/dicts).
        for k, v in fields.items():
            formatted = _format_value(v)
            if "\n" in formatted:
                # Multi-line value (list/dict): put key on its own line.
                parts.append(f"    {k} = {formatted}")
            else:
                parts.append(f"    {k} = {formatted}")
        line = "\n".join(parts) + "\n"
        try:
            with path.open("a", encoding="utf-8") as f:
                f.write(line)
        except Exception as e:  # noqa: BLE001
            print(f"    [日志] warning: 写日志失败: {e}")

    def finish(self, result: str, **fields: Any) -> None:
        self.event(f"finish [{result}]", **fields)


_REPORT_KEEP_DEFAULT = 10
_REPORT_RUN_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{6}(?:_\d{3})?_")


def _safe_report_part(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value).strip())
    return safe.strip("-") or "unknown"


def _prune_report_runs(parent: Path, keep: int = _REPORT_KEEP_DEFAULT) -> None:
    """Keep only the newest Markdown report run directories under parent."""
    if keep <= 0 or not parent.is_dir():
        return
    runs = sorted(
        d for d in parent.iterdir()
        if d.is_dir() and _REPORT_RUN_RE.match(d.name)
    )
    for old in runs[:-keep] if len(runs) > keep else []:
        try:
            shutil.rmtree(old)
        except Exception as e:  # noqa: BLE001 - reports must never block deploy
            print(f"    [report] warning: failed to prune old report {old.name}: {e}")


class MarkdownRunReport:
    """Per-execution Markdown report split into section files.

    Terminal output is intentionally kept short. Full lists and command output
    are written here so RTK-compressed terminals do not hide deployment evidence.
    """

    def __init__(
        self,
        log_dir: str | Path,
        tool: str,
        mode: str,
        target: str | None = None,
        keep: int = _REPORT_KEEP_DEFAULT,
    ) -> None:
        self.tool = tool
        self.mode = mode
        self.target = target or "unknown"
        parent = Path(log_dir) / "reports" / _safe_report_part(tool)
        parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        base = f"{stamp}_{_safe_report_part(mode)}_{_safe_report_part(self.target)}"
        run_dir = parent / base
        suffix = 1
        while run_dir.exists():
            run_dir = parent / f"{base}_{suffix:03d}"
            suffix += 1
        run_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir = run_dir
        self.partial_failures: list[str] = []
        _prune_report_runs(parent, keep=keep)

    def path(self) -> Path:
        return self.run_dir

    def _section_path(self, filename: str) -> Path:
        safe = _safe_report_part(filename)
        if not safe.endswith(".md"):
            safe += ".md"
        return self.run_dir / safe

    def write_section(self, filename: str, title: str, content: Any) -> Path:
        path = self._section_path(filename)
        body = self._coerce_markdown(content)
        text = f"# {title}\n\n{body}"
        if not text.endswith("\n"):
            text += "\n"
        path.write_text(text, encoding="utf-8")
        return path

    def write_key_values(self, filename: str, title: str, fields: dict[str, Any]) -> Path:
        lines: list[str] = []
        for key, value in fields.items():
            if isinstance(value, (list, tuple, set)):
                lines.append(f"- `{key}`: {len(value)} items")
            elif isinstance(value, dict):
                lines.append(f"- `{key}`: {len(value)} keys")
            else:
                lines.append(f"- `{key}`: {value}")
        return self.write_section(filename, title, "\n".join(lines) + "\n")

    def write_list(
        self,
        filename: str,
        title: str,
        items: list[Any] | tuple[Any, ...],
        intro: str | None = None,
    ) -> Path:
        lines: list[str] = []
        if intro:
            lines.extend([intro, ""])
        lines.append(f"Total: {len(items)}")
        lines.append("")
        if items:
            lines.append("```text")
            lines.extend(str(item) for item in items)
            lines.append("```")
        else:
            lines.append("(none)")
        return self.write_section(filename, title, "\n".join(lines) + "\n")

    def write_code(
        self,
        filename: str,
        title: str,
        text: str,
        language: str = "text",
        intro: str | None = None,
    ) -> Path:
        lines: list[str] = []
        if intro:
            lines.extend([intro, ""])
        lines.append(f"```{language}")
        lines.append(text.rstrip())
        lines.append("```")
        return self.write_section(filename, title, "\n".join(lines) + "\n")

    def _coerce_markdown(self, content: Any) -> str:
        if isinstance(content, str):
            return content if content.endswith("\n") else content + "\n"
        if isinstance(content, (list, tuple)):
            return "\n".join(str(item) for item in content) + "\n"
        return "```json\n" + json.dumps(content, ensure_ascii=False, indent=2) + "\n```\n"


def try_init_markdown_report(
    log_dir: str | Path,
    tool: str,
    mode: str,
    target: str | None = None,
) -> tuple["MarkdownRunReport | None", str | None]:
    """Create a per-run Markdown report directory (best-effort)."""
    try:
        return MarkdownRunReport(log_dir, tool, mode, target), None
    except Exception as e:  # noqa: BLE001 - reports must never block deploy (caller decides apply)
        return None, str(e)


def report_write_safe(
    report: MarkdownRunReport | None,
    section: str,
    writer,
    *args: Any,
    **kwargs: Any,
) -> bool:
    """Invoke a MarkdownRunReport writer; record partial failures without raising."""
    if report is None:
        return False
    try:
        writer(*args, **kwargs)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"    [report] warning: failed to write {section}: {e}")
        report.partial_failures.append(section)
        return False


def print_report_path(report: MarkdownRunReport | None) -> None:
    if report is not None:
        print(f"\n[report] Markdown 报告: {report.path()}")


def shared_log_dir() -> Path:
    """Return a shared log directory used by both server-sync and hotreload.

    Resolves to ``tools/logs/`` relative to this file
    (``tools/server-sync/policy.py``).
    """
    return Path(__file__).resolve().parent.parent / "logs"


def default_log_dir(tool_dir: str | Path) -> Path:
    return Path(tool_dir).resolve() / "logs"


_OPERATOR_CACHE: str | None = None


def get_operator() -> str:
    """Read the operator identity from env (or repo .env), defaulting to 'Admin'.

    Tool-name-driven env vars (checked in order): ``SERVERSYNC_OPERATOR``,
    ``HOTRELOAD_OPERATOR``, then generic ``OPERATOR``. The first set wins, so
    server-sync and hotreload can share or diverge operator identity as needed.
    """
    global _OPERATOR_CACHE
    if _OPERATOR_CACHE is not None:
        return _OPERATOR_CACHE

    env_keys = ("SERVERSYNC_OPERATOR", "HOTRELOAD_OPERATOR", "OPERATOR")
    value = ""
    for key in env_keys:
        value = os.environ.get(key, "")
        if value:
            break
    if not value:
        env_path = Path(__file__).resolve().parent.parent.parent / ".env"
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                hit = next((k for k in env_keys if line.startswith(k + "=")), None)
                if hit:
                    raw = line.split("=", 1)[1].strip()
                    value = raw.strip("\"'")
                    break
    _OPERATOR_CACHE = value or "Admin"
    return _OPERATOR_CACHE


# ---------------------------------------------------------------------------
# Include path filtering
# ---------------------------------------------------------------------------

# Project gamemode tree name (repo-local directory holding the gamemode).
# Parameterized: RemoteEngine sets this from policy['ProjectGamemode'] at
# init so path helpers below are gamemode-agnostic. Default is a generic
# placeholder; callers that load policy override it via set_project_gamemode().
_project_gamemode = "gamemode"


def set_project_gamemode(name: str) -> None:
    """Set the project gamemode tree name used by path helpers."""
    global _project_gamemode
    _project_gamemode = str(name).strip().strip("/")


def normalize_repo_path(raw: str) -> str:
    """Normalize a user-supplied repo-relative include path."""
    if not raw or not raw.strip():
        raise ValueError("--path 不能为空")
    gm = _project_gamemode
    value = raw.replace("\\", "/").strip().strip("/")
    if value.startswith(f"gamemodes/{gm}/"):
        value = f"{gm}/" + value.removeprefix(f"gamemodes/{gm}/")
    norm = str(PurePosixPath(value))
    if norm in ("", ".") or norm.startswith("../") or norm == ".." or norm.startswith("/"):
        raise ValueError(f"--path 越界: {raw}")
    if not (norm == gm or norm.startswith(gm + "/")
            or norm == "addons" or norm.startswith("addons/")):
        raise ValueError(f"--path 不在 server-sync 管理范围内: {raw}")
    return norm


def normalize_include_paths(paths: list[str] | None) -> list[str]:
    if not paths:
        return []
    seen: set[str] = set()
    normalized: list[str] = []
    for raw in paths:
        norm = normalize_repo_path(raw)
        if norm not in seen:
            seen.add(norm)
            normalized.append(norm)
    return normalized


def path_matches_include(repo_rel: str, include_paths: list[str]) -> bool:
    """Return True when repo_rel is inside any requested include path."""
    if not include_paths:
        return True
    rel = normalize_repo_path(repo_rel)
    for inc in include_paths:
        if rel == inc or rel.startswith(inc.rstrip("/") + "/"):
            return True
    return False


def remote_log_path_for_repo_rel(repo_rel: str) -> str:
    """Map repo-relative path to the path form usually printed by srcds logs.

    The project gamemode tree name is parameterized via policy (set by
    RemoteEngine at init); the remote server hosts it under ``gamemodes/<tree>``.
    """
    gm = _project_gamemode
    rel = normalize_repo_path(repo_rel)
    if rel == gm:
        return f"gamemodes/{gm}"
    if rel.startswith(gm + "/"):
        return f"gamemodes/{gm}/" + rel.removeprefix(gm + "/")
    return rel


def get_paths(
    policy: dict[str, Any],
    project_root: str | None = None,
    server_root: str | None = None,
) -> Paths:
    """Resolve all working paths from policy and overrides."""
    if project_root is None:
        project_root = str(Path(__file__).resolve().parent.parent.parent)
    proj = Path(project_root).resolve()

    srv = Path(server_root or policy["ServerRoot"])
    # On non-Windows, backslash paths from policy won't work; user must override
    # ServerRoot via --server-root with a valid local or remote path.

    return Paths(
        server_addons=srv / policy["AddonsSubpath"],
        server_jb=srv / policy["GamemodeSubpath"],
        project_addons=proj / policy["ProjectAddons"],
        project_jb=proj / policy["ProjectGamemode"],
        project_root=proj,
        server_root=srv,
    )


# ---------------------------------------------------------------------------
# Gluapack helpers
# ---------------------------------------------------------------------------

def gluapack_config(policy: dict[str, Any]) -> dict[str, Any]:
    cfg = dict(policy.get("Gluapack", {}) or {})
    cfg.setdefault("Source", "/mnt/e/work/gluapack-speedy-loading-times-v3.3.1")
    cfg.setdefault("RequiredForClientLua", True)
    cfg.setdefault("PreuploadCommand", "")
    cfg.setdefault("PackDir", "data/gluapack")
    cfg.setdefault("ConsoleLog", "console.log")
    cfg.setdefault("DownloadUrlConVar", "sv_downloadurl")
    cfg.setdefault("Platform", "linux64")
    cfg.setdefault("VerifyTimeoutSeconds", 180)
    cfg.setdefault("PollSeconds", 1.0)
    cfg.setdefault("CdnDownloadChecks", 2)
    cfg.setdefault("CdnCheckIntervalSeconds", 5.0)
    cfg.setdefault("RequireResourceRegistration", True)
    return cfg


def is_pack_relevant_lua(repo_rel: str) -> bool:
    """Heuristic for Lua files that should be present in the client gluapack."""
    rel = normalize_repo_path(repo_rel)
    if not rel.lower().endswith(".lua"):
        return False
    parts = rel.split("/")
    name = parts[-1].lower()
    if name.startswith("sv_"):
        return False
    if name.startswith(("cl_", "sh_")) or name in {"shared.lua", "cl_init.lua"}:
        return True
    gm_prefix = _project_gamemode + "/"
    if rel.startswith(gm_prefix):
        if "/gamemode/gui/" in rel or "/gamemode/languages/" in rel:
            return True
        if "/lua/autorun/server/" in rel:
            return False
        if "/lua/autorun/client/" in rel or "/lua/autorun/" in rel:
            return True
        # Many entity/SWEP/shared files are sent through AddCSLuaFile() without
        # cl_/sh_ prefixes; treat non-sv Lua outside gamemode server files as packable.
        if "/entities/" in rel or "/weapons/" in rel or "/lua/" in rel:
            return True
        return False
    if rel.startswith("addons/"):
        lowered = rel.lower()
        if "/lua/autorun/server/" in lowered:
            return False
        if "/lua/autorun/client/" in lowered or "/lua/autorun/" in lowered:
            return True
        if "/lua/entities/" in lowered or "/lua/weapons/" in lowered:
            return True
    return False


def collect_pack_relevant(paths: list[str]) -> list[str]:
    return [p for p in paths if is_pack_relevant_lua(p)]


def add_gluapack_plugin_files(
    policy: dict[str, Any],
    local_stage: Path,
    *,
    alias: str | None = None,
    live_root: str | None = None,
    ssh_config: str | None = None,
) -> list[str]:
    """Copy external gluapack Linux plugin files into a staging tree.

    alias/live_root/ssh_config are accepted for compatibility with callers
    (e.g. hotreload stage.py) that thread remote context through; the copy
    itself is purely local so they are intentionally unused here.
    """
    _ = (alias, live_root, ssh_config)  # silence linters
    cfg = gluapack_config(policy)
    source = Path(str(cfg["Source"]))
    platform = str(cfg.get("Platform", "linux64"))
    files = [
        (source / "gluapackso.vdf", local_stage / "addons" / "gluapackso.vdf"),
        (
            source / "plugin" / platform / "gmsv_gluapack_plugin.so",
            local_stage / "lua" / "bin" / "gmsv_gluapack_plugin.so",
        ),
        (
            source / "gluapack_license.mdmp",
            local_stage / "lua" / "bin" / "gluapack_license.mdmp",
        ),
    ]
    staged: list[str] = []
    for src, dst in files:
        if not src.is_file():
            raise FileNotFoundError(f"gluapack 文件不存在: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        staged.append(str(dst.relative_to(local_stage)).replace("\\", "/"))
    return staged


# ---------------------------------------------------------------------------
# Addon-level filters
# ---------------------------------------------------------------------------

def _match_any_pattern(name: str, patterns: list[str], flags: int = 0) -> bool:
    for pat in patterns:
        if re.search(pat, name, flags):
            return True
    return False


def is_addon_excluded(name: str, policy: dict[str, Any], *,
                      extra_excludes: list[str] | None = None) -> bool:
    """Check if an addon should be excluded."""
    excludes: list[str] = list(policy.get("ExcludeAddons", []))
    if extra_excludes:
        excludes.extend(extra_excludes)
    if name in excludes:
        return True
    if _match_any_pattern(name, policy.get("ExcludeDirPatterns", [])):
        return True
    return False


def is_addon_included(name: str, policy: dict[str, Any]) -> bool:
    """Check if an addon is in the explicit include list."""
    return name in policy.get("IncludeAddons", [])


def is_addon_deploy_included(name: str, policy: dict[str, Any]) -> bool:
    """Check if an addon should be deployed (whitelist driven)."""
    # IGNORECASE: align with legacy PS1 `-match` semantics so case variants of
    # addon directory names also match the whitelist.
    if _match_any_pattern(name, policy.get("DeployIncludeNamePatterns", []), re.IGNORECASE):
        return True
    # case-insensitive match for DeployIncludeAddons
    for inc in policy.get("DeployIncludeAddons", []):
        if name.lower() == inc.lower():
            return True
    return False


# ---------------------------------------------------------------------------
# File-level filters
# ---------------------------------------------------------------------------

def _policy_ext(path: str) -> str:
    """Extension for policy matching, dotfile-aware.

    os.path.splitext('.gitignore') yields ('.gitignore', '') — no extension —
    so plain splitext misses dotfiles that TextExtensions lists ('.gitignore',
    '.gitattributes'). PowerShell [IO.Path]::GetExtension('.gitignore') returned
    '.gitignore'; keep that behavior: a bare dotfile name counts as its own extension.
    """
    name = os.path.basename(str(path))
    ext = os.path.splitext(name)[1].lower()
    if not ext and name.startswith("."):
        return name.lower()
    return ext


def is_file_excluded(
    rel_path: str,
    policy: dict[str, Any],
    *,
    include_remote_excludes: bool = True,
) -> bool:
    """Check if a file should be excluded from sync/deploy.

    rel_path is a relative path like 'lua/weapons/init.lua'.
    """
    ext = _policy_ext(rel_path)
    if ext in _lower_list(policy.get("ExcludeExtensions", [])):
        return True

    if include_remote_excludes:
        if ext in _lower_list(policy.get("RemoteExcludeExtensions", [])):
            return True

        # Exact filename exclusion (case-insensitive)
        filename = os.path.basename(rel_path).lower()
        remote_names = _lower_list(policy.get("RemoteExcludeFileNames", []))
        if filename in remote_names:
            return True

        # Name patterns: check every path segment
        for seg in rel_path.replace("\\", "/").split("/"):
            if not seg:
                continue
            for pat in policy.get("RemoteExcludeNamePatterns", []):
                if re.search(pat, seg):
                    return True

    return False


def _lower_list(items: list[str]) -> list[str]:
    return [x.lower() for x in items]


# ---------------------------------------------------------------------------
# Content hashing (normalized — line ending agnostic)
# ---------------------------------------------------------------------------

def get_normalized_hash(filepath: str | Path) -> str | None:
    """MD5 hash of file content normalized to LF and BOM stripped."""
    try:
        with open(filepath, encoding="utf-8-sig") as f:
            text = f.read()
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        return hashlib.md5(normalized.encode("utf-8")).hexdigest()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# File copy with line ending conversion
# ---------------------------------------------------------------------------

def _normalize_line_endings(text: str) -> str:
    """Normalize all line endings to LF first."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def copy_with_crlf(src: str | Path, dst: str | Path, policy: dict[str, Any]) -> None:
    """Copy file from src to dst with CRLF line endings (sync direction)."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    ext = _policy_ext(src)
    text_exts = _lower_list(policy.get("TextExtensions", []))
    if ext in text_exts:
        with open(src, encoding="utf-8") as f:
            text = f.read()
        normalized = _normalize_line_endings(text)
        crlf = normalized.replace("\n", "\r\n")
        with open(dst, "w", encoding="utf-8", newline="") as f:
            f.write(crlf)
    else:
        import shutil
        shutil.copy2(src, dst)


def copy_with_lf(src: str | Path, dst: str | Path, policy: dict[str, Any]) -> None:
    """Copy file from src to dst with LF line endings and BOM stripped (deploy direction).

    GMod Lua on Linux does not handle BOM well; this function strips it.
    """
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    ext = _policy_ext(src)
    text_exts = _lower_list(policy.get("TextExtensions", []))
    if ext in text_exts:
        with open(src, encoding="utf-8-sig") as f:
            text = f.read()
        lf = _normalize_line_endings(text)
        with open(dst, "w", encoding="utf-8", newline="\n") as f:
            f.write(lf)
    else:
        import shutil
        shutil.copy2(src, dst)


# ---------------------------------------------------------------------------
# Suspicious patterns (report only)
# ---------------------------------------------------------------------------

def get_suspicious_hint(name: str, policy: dict[str, Any]) -> str | None:
    for pat in policy.get("SuspiciousProjectOnlyPatterns", []):
        if re.search(pat, name):
            return pat
    return None
