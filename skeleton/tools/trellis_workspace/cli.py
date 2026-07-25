from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .harness_safety import EvidenceAdapter, EvidenceAdapters, EvidenceSnapshot, SafetySample, digest
from .integration import (
    IntegrationError,
    IntegrationFacade,
    current_head,
    load_local_forks,
    load_promotion_policy,
    load_update_contract,
)


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return {key: _jsonable(item) for key, item in asdict(value).items()}
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    return value


def envelope(command: str, *, ok: bool, mode: str, degraded: bool, result: Any = None,
             warnings: Sequence[str] = (), error: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "command": command,
        "ok": ok,
        "mode": mode,
        "degraded": degraded,
        "result": _jsonable(result),
        "warnings": list(warnings),
        "error": None if error is None else dict(error),
    }


def _emit(value: Mapping[str, Any], json_output: bool) -> None:
    if json_output:
        print(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        return
    print(f"{value['command']}: mode={value['mode']} degraded={str(value['degraded']).lower()}")
    for warning in value["warnings"]:
        print(f"warning: {warning}")
    if value["result"] is not None:
        print(json.dumps(value["result"], ensure_ascii=False, indent=2, sort_keys=True))


def _safe_launch_result(context: Any, dry_run: bool) -> dict[str, Any]:
    environment = {
        key: ("<redacted>" if key in {"TRELLIS_WORKSPACE_TOKEN", "TRELLIS_WORKSPACE_PROCESS_NONCE"} else value)
        for key, value in context.environment.items()
    }
    return {
        "argv": list(context.argv), "environment": environment,
        "ticket": None if context.ticket is None else {
            "present": True, "mode": context.ticket.mode,
            "activated": context.ticket.activated,
        },
        "reason": context.reason, "dry_run": dry_run,
    }


def _spawn_argv(argv: Sequence[str]) -> list[str]:
    if os.name == "nt" and argv and Path(argv[0]).suffix.lower() in {".cmd", ".bat"}:
        command = subprocess.list2cmdline(list(argv))
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", command]
    return list(argv)


def _normalize_child_args(
    values: Sequence[str],
    *,
    dry_run: bool,
    strip_launcher_dry_run_prefix: bool,
) -> list[str]:
    """Normalize child argv passed through an explicit platform launcher.

    Windows batch ``shift`` does not rewrite ``%*``.  A launcher that consumes
    a leading ``--dry-run`` therefore forwards the original token after the
    argparse ``--`` separator.  Only an explicit private launcher flag may
    remove that one duplicated token; direct CLI callers keep their child argv
    byte-for-byte equivalent at the argument level.
    """
    extra = list(values)
    if extra and extra[0] == "--":
        extra.pop(0)
    if not strip_launcher_dry_run_prefix:
        return extra
    if not dry_run or not extra or extra[0] != "--dry-run":
        raise ValueError("invalid launcher dry-run sentinel")
    extra.pop(0)
    return extra


class _UnavailableEvidence(EvidenceAdapter):
    def __init__(self, source: str, project_id: str, source_commit: str) -> None:
        self.source, self.project_id, self.source_commit = source, project_id, source_commit

    def read(self, snapshot_at: datetime) -> EvidenceSnapshot:
        return EvidenceSnapshot(1, self.source, "unavailable", self.project_id,
                                snapshot_at.astimezone(timezone.utc).isoformat(), self.source_commit,
                                {}, None, "runtime adapter is unavailable")


def _unavailable_adapters(project_id: str, source_commit: str) -> EvidenceAdapters:
    names = EvidenceAdapters.__dataclass_fields__
    return EvidenceAdapters(**{
        name: _UnavailableEvidence(name, project_id, source_commit) for name in names
    })


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trellis-workspace")
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status")
    status.add_argument("--repo", type=Path, required=True)
    status.add_argument("--json", action="store_true")

    enter = sub.add_parser("enter")
    enter.add_argument("--repo", type=Path, required=True)
    enter.add_argument("platform", choices=("zcode", "codex", "claude", "shell"))
    enter.add_argument("--executable", type=Path)
    enter.add_argument("--task-id")
    enter.add_argument("--task-role")
    enter.add_argument("--parent-task-id")
    enter.add_argument("--dry-run", action="store_true")
    enter.add_argument(
        "--strip-launcher-dry-run-prefix",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    enter.add_argument("--json", action="store_true")
    enter.add_argument("args", nargs="*")

    report = sub.add_parser("report")
    report.add_argument("--repo", type=Path, required=True)
    report.add_argument("--policy", type=Path, required=True)
    report.add_argument("--history", type=Path, required=True)
    report.add_argument("--source-commit", required=True)
    report.add_argument("--snapshot-at")
    report.add_argument("--output", type=Path)
    report.add_argument("--json", action="store_true")

    update = sub.add_parser("update-plan")
    update.add_argument("--repo", type=Path, required=True)
    update.add_argument("--update-id", required=True)
    update.add_argument("--manifest", type=Path, required=True)
    update.add_argument("--contract", type=Path, required=True)
    update.add_argument("--json", action="store_true")
    return parser


def _load_history(path: Path) -> tuple[SafetySample, ...]:
    rows: list[SafetySample] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        value = json.loads(line)
        for key in ("finding_records", "provenance", "e2e_receipts", "independent_reviews"):
            if key in value:
                value[key] = tuple(value[key])
        rows.append(SafetySample(**value))
    return tuple(rows)


def run(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        with IntegrationFacade.open(args.repo) as facade:
            if args.command == "status":
                projection = facade.status()
                value = envelope("status", ok=True, mode=projection.mode,
                                 degraded=projection.degraded, result=projection,
                                 warnings=projection.warnings)
            elif args.command == "enter":
                extra = _normalize_child_args(
                    args.args,
                    dry_run=args.dry_run,
                    strip_launcher_dry_run_prefix=args.strip_launcher_dry_run_prefix,
                )
                context = facade.prepare_enter(
                    args.platform, executable=args.executable, args=extra,
                    task_id=args.task_id, task_role=args.task_role,
                    parent_task_id=args.parent_task_id,
                )
                degraded = context.mode == "observe-only"
                result = _safe_launch_result(context, args.dry_run)
                value = envelope("enter", ok=True, mode=context.mode, degraded=degraded,
                                 result=result, warnings=(context.reason,) if degraded else ())
                _emit(value, args.json)
                if not args.dry_run and context.argv:
                    child_env = os.environ.copy()
                    child_env.update(context.environment)
                    if context.ticket is not None and facade.launcher is not None:
                        facade.launcher.tickets.activate(
                            context.ticket.ticket_id,
                            token=context.environment["TRELLIS_WORKSPACE_TOKEN"],
                            executable=context.argv[0], parent_pid=context.ticket.parent_pid,
                            fencing_epoch=context.ticket.fencing_epoch,
                        )
                    return subprocess.run(_spawn_argv(context.argv), env=child_env, check=False).returncode
                return 0
            elif args.command == "report":
                policy = load_promotion_policy(args.policy)
                snapshot = datetime.fromisoformat(args.snapshot_at) if args.snapshot_at else datetime.now(timezone.utc)
                status = facade.status()
                report, decision = facade.workspace_report(
                    policy=policy,
                    adapters=_unavailable_adapters(status.project_id, args.source_commit),
                    history=_load_history(args.history), source_commit=args.source_commit,
                    snapshot_at=snapshot,
                )
                value = envelope("report", ok=True, mode="observe", degraded=not report.sample.valid,
                                 result={"report": report, "promotion": decision},
                                 warnings=decision.blockers)
                if args.output is not None:
                    args.output.parent.mkdir(parents=True, exist_ok=True)
                    args.output.write_text(
                        json.dumps(_jsonable(report), ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":")) + "\n",
                        encoding="utf-8",
                    )
            else:
                manifest = load_local_forks(args.manifest)
                contract = load_update_contract(args.contract)
                plan = facade.update_plan(args.update_id, manifest, contract)
                value = envelope("update-plan", ok=True, mode="observe", degraded=False, result=plan)
        _emit(value, args.json)
        return 0
    except (IntegrationError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        value = envelope(args.command, ok=False, mode="observe-only", degraded=True,
                         error={"code": type(exc).__name__, "message": str(exc)})
        if getattr(args, "json", False):
            print(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        return 2


def main() -> int:
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
