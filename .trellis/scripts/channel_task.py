#!/usr/bin/env python3
"""Project-local safe wrapper for Trellis channel tasks.

This wrapper intentionally supports only Codex and Claude providers. It keeps
channel usage tied to Trellis task artifacts and preserves project guardrails.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = ROOT / ".trellis" / "tasks"
ALLOWED_PROVIDERS = {"claude", "codex"}
ROLE_JSONL = {
    "research": "check.jsonl",
    "review": "check.jsonl",
    "check": "check.jsonl",
    "implement": "implement.jsonl",
}
ROLE_TIMEOUT = {
    "research": "30m",
    "review": "30m",
    "check": "30m",
    "implement": "45m",
}


class ChannelTaskError(RuntimeError):
    pass


def run(cmd: list[str], *, dry_run: bool = False, capture: bool = False) -> subprocess.CompletedProcess[str]:
    if dry_run:
        print("+ " + " ".join(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")
    return subprocess.run(
        cmd,
        cwd=ROOT,
        text=True,
        check=True,
        capture_output=capture,
    )


def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ChannelTaskError(f"missing file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ChannelTaskError(f"invalid json: {path}: {exc}") from exc


def resolve_task(value: str) -> Path:
    raw = Path(value)
    candidates = []
    if raw.is_absolute():
        candidates.append(raw)
    else:
        candidates.append((ROOT / raw).resolve())
        candidates.append((TASKS_DIR / value).resolve())
        matches = sorted(TASKS_DIR.glob(f"*-{value}"))
        candidates.extend(p.resolve() for p in matches)

    for candidate in candidates:
        if (candidate / "task.json").exists():
            return candidate
    raise ChannelTaskError(f"could not resolve task: {value}")


def rel(path: Path) -> str:
    return path.resolve().relative_to(ROOT).as_posix()


def sanitize_channel_name(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"^\d{2}-\d{2}-", "", text)
    text = re.sub(r"[^a-z0-9._-]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-")
    return text or "trellis-channel"


def channel_name_for(task_dir: Path, explicit: str | None) -> str:
    if explicit:
        return sanitize_channel_name(explicit)
    task = load_json(task_dir / "task.json")
    return sanitize_channel_name(str(task.get("id") or task.get("name") or task_dir.name))


def validate_provider(provider: str) -> str:
    if provider not in ALLOWED_PROVIDERS:
        allowed = ", ".join(sorted(ALLOWED_PROVIDERS))
        raise ChannelTaskError(f"unsupported provider '{provider}'. Allowed: {allowed}")
    return provider


def channel_exists(name: str) -> bool:
    try:
        proc = run(["trellis", "channel", "list", "--scope", "project", "--json"], capture=True)
    except subprocess.CalledProcessError:
        return False
    try:
        channels = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return False
    return any(item.get("name") == name for item in channels)


def ensure_channel(task_dir: Path, name: str, *, dry_run: bool = False, force: bool = False) -> None:
    if not dry_run and channel_exists(name) and not force:
        return
    cmd = [
        "trellis",
        "channel",
        "create",
        name,
        "--scope",
        "project",
        "--task",
        rel(task_dir),
        "--cwd",
        str(ROOT),
        "--description",
        f"Trellis task channel for {task_dir.name}",
    ]
    if force:
        cmd.append("--force")
    run(cmd, dry_run=dry_run)


def require_review_ready(task_dir: Path) -> None:
    missing = [name for name in ("prd.md", "implement.md") if not (task_dir / name).exists()]
    if missing:
        raise ChannelTaskError(f"review requires task artifacts: {', '.join(missing)}")


def require_implement_ready(task_dir: Path) -> None:
    task = load_json(task_dir / "task.json")
    status = task.get("status")
    if status != "in_progress":
        raise ChannelTaskError(f"implement requires task status in_progress; got {status!r}")
    if not (task_dir / "implement.md").exists():
        raise ChannelTaskError("implement requires implement.md")
    review = task_dir / "review.md"
    if "VERDICT: APPROVE" not in review.read_text(encoding="utf-8") if review.exists() else True:
        raise ChannelTaskError("implement requires review.md containing 'VERDICT: APPROVE'")


def role_prompt(role: str, task_dir: Path) -> str:
    active = f"Active task: {rel(task_dir)}"
    common = (
        f"{active}\n\n"
        "Use the task artifacts on disk. Follow .trellis/spec/guides/channel-workflow.md "
        "and the project guardrails guide. Do not spawn workers."
    )
    if role == "research":
        return (
            common
            + "\n\nRead-only research. Gather grep-backed evidence with file:line citations. "
            "Do not edit files. Report findings to this channel."
        )
    if role == "review":
        return (
            common
            + "\n\nRead-only G8 review. Return APPROVE/REVISE advice only. "
            "Do not write review.md; the main session owns review credentials."
        )
    if role == "check":
        return (
            common
            + "\n\nReview current uncommitted diff against task artifacts and specs. "
            "Report guardrail violations clearly. Do not broaden scope."
        )
    if role == "implement":
        return (
            common
            + "\n\nImplement only the files listed in implement.md. G7 applies verbatim: "
            "no change-list escapes, no opportunistic refactors, no placeholder implementation. "
            "Stop and report if blocked."
        )
    raise ChannelTaskError(f"unknown role: {role}")


def spawn_role(args: argparse.Namespace, role: str) -> None:
    task_dir = resolve_task(args.task)
    provider = validate_provider(args.provider)
    name = channel_name_for(task_dir, args.name)
    if role == "review":
        require_review_ready(task_dir)
    if role == "implement":
        require_implement_ready(task_dir)

    ensure_channel(task_dir, name, dry_run=args.dry_run, force=args.force)

    spawn_cmd = [
        "trellis",
        "channel",
        "spawn",
        name,
        "--scope",
        "project",
        "--agent",
        role,
        "--provider",
        provider,
        "--as",
        role,
        "--cwd",
        str(ROOT),
        "--timeout",
        args.timeout or ROLE_TIMEOUT[role],
    ]
    manifest = task_dir / ROLE_JSONL[role]
    if manifest.exists():
        spawn_cmd.extend(["--jsonl", rel(manifest)])
    run(spawn_cmd, dry_run=args.dry_run)

    send_cmd = [
        "trellis",
        "channel",
        "send",
        name,
        role_prompt(role, task_dir),
        "--scope",
        "project",
        "--as",
        "main",
        "--to",
        role,
        "--delivery-mode",
        "requireKnownWorker",
    ]
    run(send_cmd, dry_run=args.dry_run)


def cmd_open(args: argparse.Namespace) -> None:
    task_dir = resolve_task(args.task)
    name = channel_name_for(task_dir, args.name)
    ensure_channel(task_dir, name, dry_run=args.dry_run, force=args.force)
    if args.dry_run:
        return
    print(name)


def cmd_collect(args: argparse.Namespace) -> None:
    task_dir = resolve_task(args.task)
    name = channel_name_for(task_dir, args.name)
    cmd = ["trellis", "channel", "messages", name, "--scope", "project", "--no-progress"]
    if args.raw:
        cmd.append("--raw")
    if args.last:
        cmd.extend(["--last", str(args.last)])
    run(cmd)


def cmd_close(args: argparse.Namespace) -> None:
    task_dir = resolve_task(args.task)
    name = channel_name_for(task_dir, args.name)
    run(["trellis", "channel", "rm", name, "--scope", "project"], dry_run=args.dry_run)


def cmd_list(args: argparse.Namespace) -> None:
    cmd = ["trellis", "channel", "list", "--scope", "project"]
    if args.json:
        cmd.append("--json")
    run(cmd)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Safe Trellis channel wrapper for Codex/Claude task workflows")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_task_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("task", help="Task dir, task name, or repo-relative task path")
        p.add_argument("--name", help="Override channel name")
        p.add_argument("--dry-run", action="store_true", help="Print commands without executing")

    open_p = sub.add_parser("open", help="Create or ensure a project-scoped channel for a task")
    add_task_common(open_p)
    open_p.add_argument("--force", action="store_true", help="Overwrite an existing channel")
    open_p.set_defaults(func=cmd_open)

    for role in ("research", "review", "check", "implement"):
        p = sub.add_parser(role, help=f"Spawn {role} worker and send the task prompt")
        add_task_common(p)
        p.add_argument("--provider", default="claude", choices=sorted(ALLOWED_PROVIDERS))
        p.add_argument("--timeout", help=f"Worker timeout (default {ROLE_TIMEOUT[role]})")
        p.add_argument("--force", action="store_true", help="Recreate channel before spawning")
        p.set_defaults(func=lambda ns, r=role: spawn_role(ns, r))

    collect_p = sub.add_parser("collect", help="Print channel messages for a task")
    collect_p.add_argument("task", help="Task dir, task name, or repo-relative task path")
    collect_p.add_argument("--name", help="Override channel name")
    collect_p.add_argument("--last", type=int, help="Show only the last N events")
    collect_p.add_argument("--raw", action="store_true", help="Print raw JSON events")
    collect_p.set_defaults(func=cmd_collect)

    close_p = sub.add_parser("close", help="Remove a task channel")
    add_task_common(close_p)
    close_p.set_defaults(func=cmd_close)

    list_p = sub.add_parser("list", help="List project-scoped channels")
    list_p.add_argument("--json", action="store_true", help="Emit JSON")
    list_p.set_defaults(func=cmd_list)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
        return 0
    except ChannelTaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as exc:
        print(f"error: command failed with exit {exc.returncode}: {' '.join(exc.cmd)}", file=sys.stderr)
        if exc.stdout:
            print(exc.stdout, file=sys.stderr)
        if exc.stderr:
            print(exc.stderr, file=sys.stderr)
        return exc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
