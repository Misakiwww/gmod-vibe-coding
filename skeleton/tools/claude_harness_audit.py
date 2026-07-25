from __future__ import annotations

import argparse
import dataclasses
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


SCHEMA_VERSION = 1
SEVERITY_ORDER = {"INFO": 0, "WARN": 1, "HIGH": 2, "CRITICAL": 3}
REQUIRED_HOOKS = {
    "SessionStart": "session-start.py",
    "UserPromptSubmit": "inject-workflow-state.py",
    "SubagentStart": "inject-subagent-context.py",
    "Stop": "stop-quality-gate.py",
}
EXPECTED_SUBAGENT_MATCHER = r"^trellis-(implement|check|research)$"
MUTATING_GIT = re.compile(
    r"^Bash\(git(?:\s+-C\s+\S+)?\s+"
    r"(add|commit|push|checkout|switch|merge|pull|reset|clean)(?::|\s|\*)",
    re.IGNORECASE,
)
HIGH_RISK_GIT = frozenset({"push", "checkout", "switch", "merge", "pull", "reset", "clean"})
SENSITIVE_KEY = re.compile(
    r"(?:^|[_-])(token|secret|password|authorization|api[_-]?key)(?:$|[_-])",
    re.IGNORECASE,
)
SKIP_PERMISSION_KEYS = frozenset(
    {"skipDangerousModePermissionPrompt", "skipAutoPermissionPrompt"}
)


@dataclasses.dataclass(frozen=True)
class Finding:
    code: str
    severity: str
    scope: str
    path: str
    message: str
    remediation: str
    manual: bool


@dataclasses.dataclass(frozen=True)
class LoadedConfig:
    label: str
    scope: str
    value: Mapping[str, Any]


def _finding(
    code: str,
    severity: str,
    scope: str,
    path: str,
    message: str,
    remediation: str,
    *,
    manual: bool = False,
) -> Finding:
    if severity not in SEVERITY_ORDER:
        raise ValueError("invalid finding severity")
    return Finding(code, severity, scope, path, message, remediation, manual)


def _load_config(
    path: Path,
    *,
    label: str,
    scope: str,
    required: bool,
) -> tuple[LoadedConfig | None, list[Finding], bool]:
    if not path.exists():
        if not required:
            return None, [], False
        finding = _finding(
            "config-missing",
            "CRITICAL",
            scope,
            label,
            "Required Claude configuration is missing.",
            "Restore the tracked project configuration before using Claude.",
        )
        return None, [finding], True
    try:
        raw = path.read_text(encoding="utf-8")
        value = json.loads(raw)
    except UnicodeDecodeError:
        finding = _finding(
            "config-invalid-utf8",
            "CRITICAL",
            scope,
            label,
            "Claude configuration is not valid UTF-8.",
            "Re-encode the file as UTF-8 without exposing its contents.",
            manual=scope != "project",
        )
        return None, [finding], True
    except json.JSONDecodeError:
        finding = _finding(
            "config-invalid-json",
            "CRITICAL",
            scope,
            label,
            "Claude configuration is not valid JSON.",
            "Repair the JSON structure without copying secret values into reports.",
            manual=scope != "project",
        )
        return None, [finding], True
    except OSError:
        finding = _finding(
            "config-unreadable",
            "CRITICAL",
            scope,
            label,
            "Claude configuration could not be read.",
            "Check local file permissions and retry the audit.",
            manual=scope != "project",
        )
        return None, [finding], True
    if not isinstance(value, dict):
        finding = _finding(
            "config-root-not-object",
            "CRITICAL",
            scope,
            label,
            "Claude configuration root must be a JSON object.",
            "Replace the root value with the supported settings object shape.",
            manual=scope != "project",
        )
        return None, [finding], True
    return LoadedConfig(label, scope, value), [], False


def _hook_groups(value: Mapping[str, Any], event: str) -> list[Mapping[str, Any]]:
    hooks = value.get("hooks")
    if not isinstance(hooks, dict):
        return []
    groups = hooks.get(event)
    if not isinstance(groups, list):
        return []
    return [group for group in groups if isinstance(group, dict)]


def _hook_commands(groups: Iterable[Mapping[str, Any]]) -> list[str]:
    commands: list[str] = []
    for group in groups:
        handlers = group.get("hooks")
        if not isinstance(handlers, list):
            continue
        for handler in handlers:
            if not isinstance(handler, dict):
                continue
            command = handler.get("command")
            if isinstance(command, str):
                commands.append(command.replace("\\", "/"))
    return commands


def _scan_project_wiring(config: LoadedConfig, repo: Path) -> list[Finding]:
    findings: list[Finding] = []
    value = config.value
    for event, script_name in REQUIRED_HOOKS.items():
        groups = _hook_groups(value, event)
        commands = _hook_commands(groups)
        if not groups or not any(command.endswith(script_name) for command in commands):
            findings.append(
                _finding(
                    "required-hook-missing",
                    "HIGH",
                    "project",
                    config.label,
                    f"Required {event} hook is not wired to {script_name}.",
                    "Restore the project hook registration and rerun the audit.",
                )
            )
    subagent_groups = _hook_groups(value, "SubagentStart")
    matchers = {
        group.get("matcher") for group in subagent_groups if isinstance(group.get("matcher"), str)
    }
    if EXPECTED_SUBAGENT_MATCHER not in matchers:
        findings.append(
            _finding(
                "subagent-matcher-unsafe",
                "HIGH",
                "project",
                config.label,
                "SubagentStart is not using the version-safe anchored Trellis matcher.",
                f"Use {EXPECTED_SUBAGENT_MATCHER} for Claude 2.1.176 compatibility.",
            )
        )
    duplicate = []
    for group in _hook_groups(value, "PreToolUse"):
        matcher = group.get("matcher")
        if isinstance(matcher, str) and matcher.strip().lower() in {"task", "agent"}:
            duplicate.append(matcher.strip())
    if duplicate:
        findings.append(
            _finding(
                "duplicate-subagent-injection",
                "HIGH",
                "project",
                config.label,
                "Claude still wires Task/Agent PreToolUse beside native SubagentStart.",
                "Remove the duplicate live registration while retaining tested fallback code.",
            )
        )
    status_line = value.get("statusLine")
    status_command = status_line.get("command") if isinstance(status_line, dict) else None
    if not isinstance(status_command, str) or not status_command.replace("\\", "/").endswith(
        "statusline.py"
    ):
        findings.append(
            _finding(
                "statusline-missing",
                "HIGH",
                "project",
                config.label,
                "Claude Trellis statusline is not wired.",
                "Restore the project statusline command.",
            )
        )
    for script_name in (*REQUIRED_HOOKS.values(), "statusline.py"):
        script_path = repo / ".claude" / "hooks" / script_name
        if not script_path.is_file():
            findings.append(
                _finding(
                    "hook-script-missing",
                    "CRITICAL",
                    "project",
                    f"project:.claude/hooks/{script_name}",
                    "A registered Claude hook script is missing.",
                    "Restore the tracked hook script before using Claude.",
                )
            )
    sidecar = repo / ".claude" / "settings.json.new"
    if sidecar.exists():
        findings.append(
            _finding(
                "protected-sidecar-present",
                "INFO",
                "project",
                "project:.claude/settings.json.new",
                "A protected Trellis update sidecar is present.",
                "Review it through the update transaction; do not auto-merge or delete it.",
                manual=True,
            )
        )
    return findings


def _walk(value: Any) -> Iterable[tuple[tuple[str, ...], Any]]:
    stack: list[tuple[tuple[str, ...], Any]] = [((), value)]
    while stack:
        path, current = stack.pop()
        yield path, current
        if isinstance(current, dict):
            for key, item in current.items():
                stack.append(((*path, str(key)), item))
        elif isinstance(current, list):
            for index, item in enumerate(current):
                stack.append(((*path, str(index)), item))


def _scan_permissions(config: LoadedConfig) -> list[Finding]:
    findings: list[Finding] = []
    seen_sensitive: set[str] = set()
    for path, value in _walk(config.value):
        key = path[-1] if path else ""
        if key in SKIP_PERMISSION_KEYS and value is True:
            findings.append(
                _finding(
                    "permission-prompt-skip-enabled",
                    "HIGH",
                    config.scope,
                    config.label,
                    f"{key} is enabled in this Claude configuration layer.",
                    "Disable the prompt skip manually after reviewing machine-local workflow needs.",
                    manual=config.scope != "project",
                )
            )
        if key in {"defaultMode", "permissionMode", "permission_mode"} and value in {
            "bypassPermissions",
            "dontAsk",
        }:
            findings.append(
                _finding(
                    "dangerous-permission-mode",
                    "HIGH",
                    config.scope,
                    config.label,
                    "A non-interactive permission bypass mode is configured.",
                    "Use default/plan mode or an explicit narrowly-scoped policy.",
                    manual=config.scope != "project",
                )
            )
        if isinstance(value, str):
            match = MUTATING_GIT.match(value.strip())
            if match:
                command = match.group(1).lower()
                severity = "HIGH" if command in HIGH_RISK_GIT else "WARN"
                findings.append(
                    _finding(
                        "git-mutation-wildcard",
                        severity,
                        config.scope,
                        config.label,
                        f"A wildcard allow rule permits git {command} mutations.",
                        "Remove the wildcard and route mutations through the task/commit coordinator.",
                        manual=config.scope != "project",
                    )
                )
        if key and SENSITIVE_KEY.search(key) and key not in seen_sensitive:
            seen_sensitive.add(key)
            findings.append(
                _finding(
                    "sensitive-setting-present",
                    "INFO",
                    config.scope,
                    config.label,
                    f"Sensitive setting key {key!r} exists; its value was redacted.",
                    "Keep the value machine-local and rotate it if it has been exposed elsewhere.",
                    manual=True,
                )
            )
    return findings


def audit(
    repo: Path,
    claude_home: Path,
    *,
    scope: str,
) -> tuple[dict[str, Any], int]:
    repo = repo.resolve()
    claude_home = claude_home.resolve()
    specs = [
        (repo / ".claude" / "settings.json", "project:.claude/settings.json", "project", True),
    ]
    if scope == "all":
        specs.extend(
            [
                (
                    repo / ".claude" / "settings.local.json",
                    "project-local:.claude/settings.local.json",
                    "project-local",
                    False,
                ),
                (claude_home / "settings.json", "user:.claude/settings.json", "user", False),
                (claude_home.parent / ".claude.json", "user:.claude.json", "user", False),
            ]
        )
    configs: list[LoadedConfig] = []
    findings: list[Finding] = []
    fatal = False
    files_checked: list[str] = []
    for path, label, config_scope, required in specs:
        loaded, load_findings, load_fatal = _load_config(
            path, label=label, scope=config_scope, required=required
        )
        findings.extend(load_findings)
        fatal = fatal or load_fatal
        if loaded is not None:
            configs.append(loaded)
            files_checked.append(label)
    project = next((config for config in configs if config.scope == "project"), None)
    if project is not None:
        findings.extend(_scan_project_wiring(project, repo))
    for config in configs:
        findings.extend(_scan_permissions(config))
    findings.sort(
        key=lambda item: (
            -SEVERITY_ORDER[item.severity],
            item.code,
            item.scope,
            item.path,
            item.message,
        )
    )
    counts = Counter(item.severity for item in findings)
    report = {
        "schema_version": SCHEMA_VERSION,
        "scope": scope,
        "files_checked": sorted(files_checked),
        "findings": [dataclasses.asdict(item) for item in findings],
        "summary": {
            "total": len(findings),
            "info": counts["INFO"],
            "warn": counts["WARN"],
            "high": counts["HIGH"],
            "critical": counts["CRITICAL"],
            "fatal_config_error": fatal,
        },
    }
    if fatal:
        return report, 2
    if counts["HIGH"] or counts["CRITICAL"]:
        return report, 1
    return report, 0


def _text_report(report: Mapping[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "Claude harness audit: "
        f"scope={report['scope']} total={summary['total']} "
        f"high={summary['high']} critical={summary['critical']}"
    ]
    for finding in report["findings"]:
        lines.append(
            f"[{finding['severity']}] {finding['code']} "
            f"({finding['scope']}:{finding['path']}): {finding['message']}"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Audit Claude Harness settings without exposing values.")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--claude-home", type=Path, default=Path.home() / ".claude")
    parser.add_argument("--scope", choices=("project", "all"), default="project")
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        report, exit_code = audit(args.repo, args.claude_home, scope=args.scope)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        else:
            print(_text_report(report))
        return exit_code
    except SystemExit:
        raise
    except Exception:
        print("Claude harness audit failed without exposing configuration details.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
