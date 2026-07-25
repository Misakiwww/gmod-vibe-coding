from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tools.trellis_workspace.daemon import WorkspaceDaemon
from tools.trellis_workspace.db import canonical_json
from tools.trellis_workspace.integration import (
    IntegrationError,
    IntegrationFacade,
    RuntimeDaemonAdapter,
    load_local_forks,
    load_platform_lifecycle,
    load_promotion_policy,
    load_update_contract,
    load_workspace_policy,
)
from tools.trellis_workspace.session import SessionError
from tools.trellis_workspace.task_runtime import SessionTaskRuntime
from tools.trellis_workspace.workspace_enter import WorkspaceLauncher


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Tests")
    git(root, "config", "user.email", "tests@example.invalid")
    (root / "tracked.txt").write_text("base\n", encoding="utf-8")
    git(root, "add", "tracked.txt")
    git(root, "commit", "-m", "base")
    shared = root / ".harness" / "shared"
    shared.mkdir(parents=True)
    _write_hashed(shared / "workspace-policy.json", {
        "schema_version": 1, "source_commit": "test", "default_mode": "observe",
        "allowed_modes": ["observe", "enforce-single-writer", "enforce-multi-writer"],
        "daemon_required": True, "launcher_required": True,
        "direct_launch_mode": "observe-only", "degraded_mode": "observe-only",
        "policy_sha256": "",
    }, "policy_sha256")
    return root


def _write_hashed(path: Path, value: dict, key: str) -> None:
    body = {name: item for name, item in value.items() if name != key}
    value[key] = hashlib.sha256(canonical_json(body).encode()).hexdigest()
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def test_runtime_daemon_adapter_uses_authoritative_session_token_and_returns_exact_binding_for_launcher_ticket_env(
    repo: Path, tmp_path: Path,
) -> None:
    daemon = WorkspaceDaemon(repo)
    daemon.start()
    try:
        assert daemon.db is not None
        sessions = SessionTaskRuntime(daemon.db)
        launcher = WorkspaceLauncher(daemon.db, RuntimeDaemonAdapter(daemon, sessions),
                                     guarded_git_dir=tmp_path / "guard")
        context = launcher.prepare(
            "codex", repo_root=repo, executable=sys.executable, parent_pid=100,
            task_id="leaf", task_role="leaf", parent_task_id="parent",
        )
        assert context.ticket is not None
        persisted = sessions.get_session(context.ticket.session_id)
        assert context.environment["TRELLIS_WORKSPACE_TOKEN"] == persisted.token
        assert persisted.binding is not None and persisted.binding.as_mapping() == {
            "task_id": "leaf", "role": "leaf", "parent_task_id": "parent",
        }
        authorized = sessions.authorize_write(
            persisted.session_id, token=persisted.token, epoch=persisted.fencing_epoch,
            blocking_flags={"dirty": False, "pending_handoff": False,
                            "pending_commit": False, "unknown": False},
        )
        assert authorized.session_id == persisted.session_id
        with pytest.raises(SessionError):
            sessions.authorize_write(
                persisted.session_id, token="old-or-forged", epoch=persisted.fencing_epoch,
                blocking_flags={"dirty": False, "pending_handoff": False,
                                "pending_commit": False, "unknown": False},
            )
    finally:
        daemon.stop()


def test_facade_status_and_degraded_enter_are_read_only(repo: Path) -> None:
    with IntegrationFacade.open(repo) as facade:
        status = facade.status()
        assert status.schema_version == 1 and status.health["writable"] is True
        direct = facade.prepare_enter("zcode", executable=None)
        assert direct.mode == "observe-only" and direct.ticket is None


def test_facade_canonical_observe_policy_never_issues_strong_ticket(repo: Path) -> None:
    with IntegrationFacade.open(repo) as facade:
        context = facade.prepare_enter("codex", executable=sys.executable)
        assert context.mode == "observe-only" and context.ticket is None
        assert "not authorized enforcement" in context.reason


def test_canonical_loaders_are_exact_hashed_and_fail_closed(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace.json"
    _write_hashed(workspace, {
        "schema_version": 1, "source_commit": "abc", "default_mode": "observe",
        "allowed_modes": ["observe", "enforce-single-writer", "enforce-multi-writer"],
        "daemon_required": True, "launcher_required": True,
        "direct_launch_mode": "observe-only", "degraded_mode": "observe-only",
        "policy_sha256": "",
    }, "policy_sha256")
    assert load_workspace_policy(workspace).default_mode == "observe"

    update = tmp_path / "update.json"
    _write_hashed(update, {
        "schema_version": 1, "source_commit": "abc", "owner": "trellis-update-transaction",
        "managed_roots": [".trellis", ".codex"],
        "preserved_legacy_roots": [".codex"],
        "preserve_patterns": ["**/*.new", "**/.backup-*"],
        "checkpoint_required": True, "receipt_required": True,
        "convergence_required": True, "contract_sha256": "",
    }, "contract_sha256")
    assert load_update_contract(update).receipt_required

    forks = tmp_path / "forks.json"
    _write_hashed(forks, {
        "schema_version": 1, "source_commit": "abc", "update_owner": "trellis-update-transaction",
        "entries": [{
            "path": "AGENTS.md", "upstream_source": "trellis", "upstream_version": "1",
            "baseline_hash": "b", "local_hash": "l", "intent": "intentional-divergence", "owner": "repo",
            "allowed_divergence": True, "platform_mirrors": [], "verify_commands": [],
            "rollback": "git revert", "last_update_task": None, "last_update_receipt": None,
        }], "registry_sha256": "",
    }, "registry_sha256")
    assert load_local_forks(forks).entries[0].path == "AGENTS.md"

    promotion = tmp_path / "promotion.json"
    _write_hashed(promotion, {
        "schema_version": 1, "source_commit": "abc", "cadence_seconds": 3600,
        "single_days": 7, "single_samples": 100, "multi_days": 14, "multi_samples": 500,
        "required_e2e": ["concurrent-commit", "cas-race", "daemon-crash", "checkpoint-crash",
                         "update-crash", "external-git-recovery"],
        "manual_only_checks": [], "manual_approval_required": True, "policy_sha256": "",
    }, "policy_sha256")
    assert load_promotion_policy(promotion).single_samples == 100
    bad = json.loads(workspace.read_text(encoding="utf-8"))
    bad["unknown"] = True
    workspace.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(IntegrationError):
        load_workspace_policy(workspace)


def test_platform_lifecycle_loader_rejects_state_and_hash_drift(tmp_path: Path) -> None:
    lifecycle = {
        "schema_version": 1, "source_commit": "abc", "primary": "claude", "fallbacks": ["codex"],
        "platforms": {
            "claude": {"state": "primary", "sync": True, "health_required": True, "launch_allowed": True},
            "codex": {"state": "fallback", "sync": False, "health_required": True, "launch_allowed": True},
            "zcode": {"state": "compatibility", "sync": False, "health_required": False, "launch_allowed": True},
        }, "policy_sha256": "",
    }
    _write_hashed(tmp_path / "lifecycle.json", lifecycle, "policy_sha256")
    assert load_platform_lifecycle(tmp_path / "lifecycle.json").primary == "claude"
    bad = json.loads((tmp_path / "lifecycle.json").read_text(encoding="utf-8"))
    bad["platforms"]["zcode"]["sync"] = True
    (tmp_path / "lifecycle.json").write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(IntegrationError):
        load_platform_lifecycle(tmp_path / "lifecycle.json")


def test_cli_exact_json_envelope_and_observe_only_exit_zero(repo: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "tools.trellis_workspace.cli", "enter", "--repo", str(repo),
         "zcode", "--dry-run", "--json"],
        cwd=Path(__file__).parents[3], capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert set(payload) == {"schema_version", "command", "ok", "mode", "degraded",
                            "result", "warnings", "error"}
    assert payload["mode"] == "observe-only" and payload["degraded"] is True
    encoded = json.dumps(payload)
    assert "TRELLIS_WORKSPACE_TOKEN" not in encoded or "<redacted>" in encoded


def test_cli_redacts_authority_secrets_and_builds_cmd_invocation():
    from tools.trellis_workspace.cli import _safe_launch_result, _spawn_argv
    context = type("Context", (), {
        "argv": ("tool.cmd", "arg with space"),
        "environment": {"TRELLIS_WORKSPACE_TOKEN": "secret", "TRELLIS_WORKSPACE_PROCESS_NONCE": "nonce"},
        "ticket": type("Ticket", (), {"mode": "shared-strict", "activated": False})(),
        "reason": "ok",
    })()
    result = _safe_launch_result(context, True)
    assert "secret" not in json.dumps(result) and "nonce" not in json.dumps(result)
    argv = _spawn_argv(context.argv)
    if sys.platform == "win32":
        assert argv[1:4] == ["/d", "/s", "/c"] and "tool.cmd" in argv[4]
    else:
        assert argv == list(context.argv)


def test_persisted_report_can_recompute_all_digests(tmp_path: Path) -> None:
    from tools.trellis_workspace.harness_safety import SafetySample, digest
    report_path = Path(__file__).parents[3] / ".harness/reports/workspace-transaction/report.json"
    value = json.loads(report_path.read_text(encoding="utf-8"))
    sample_value = dict(value["sample"])
    for key in ("finding_records", "provenance", "e2e_receipts", "independent_reviews"):
        sample_value[key] = tuple(sample_value[key])
    sample = SafetySample(**sample_value)
    assert sample.findings_digest == digest(sample._stable_findings())
    assert sample.report_digest == sample.expected_report_digest() == value["report_digest"]


def test_workspace_bridge_forwards_status(repo: Path) -> None:
    result = subprocess.run(
        [sys.executable, ".trellis/scripts/workspace_bridge.py", "status", "--repo", str(repo), "--json"],
        cwd=Path(__file__).parents[3], capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["command"] == "status"


def test_repository_canonical_policies_local_forks_reports_and_zcode_mirrors_are_wired():
    root = Path(__file__).parents[3]
    assert load_workspace_policy(root / ".harness/shared/workspace-policy.json").default_mode == "observe"
    assert load_update_contract(root / ".harness/shared/update-contract.json").convergence_required
    lifecycle = load_platform_lifecycle(root / ".harness/shared/platform-lifecycle.json")
    assert lifecycle.primary == "claude"
    assert lifecycle.fallbacks == ("codex",)
    assert lifecycle.sync_platforms() == ("claude",)
    assert load_promotion_policy(root / ".harness/shared/promotion-policy.json").multi_samples == 500
    registry = load_local_forks(root / ".harness/shared/local-forks.json")
    paths = {entry.path for entry in registry.entries}
    required = {
        "AGENTS.md", ".zcode/skills/trellis-start/SKILL.md", ".zcode/commands/trellis/start.md",
        ".codex/hooks/session-start.py", ".claude/hooks/session-start.py",
        ".zcode/workspace-enter.cmd", ".codex/workspace-enter.cmd", ".claude/workspace-enter.cmd",
    }
    assert required <= paths
    by_path = {entry.path: entry for entry in registry.entries}
    for path in required:
        assert (root / path).is_file()
        assert hashlib.sha256((root / path).read_bytes()).hexdigest() == by_path[path].local_hash
    reports = root / ".harness/reports/workspace-transaction"
    assert {p.name for p in reports.iterdir()} == {
        "index.md", "workspace-safety.md", "update-convergence.md", "transaction-convergence.md",
        "report.json",
    }
    skill = (root / ".zcode/skills/trellis-start/SKILL.md").read_text(encoding="utf-8")
    command = (root / ".zcode/commands/trellis/start.md").read_text(encoding="utf-8")
    marker = "## Workspace launcher protocol"
    assert marker in skill and marker in command
    assert skill.split(marker, 1)[1].split("---", 1)[0] == command.split(marker, 1)[1].split("---", 1)[0]


def test_session_start_hooks_are_detection_only_and_do_not_leak_secrets():
    root = Path(__file__).parents[3]
    for relative in (".codex/hooks/session-start.py", ".claude/hooks/session-start.py"):
        text = (root / relative).read_text(encoding="utf-8")
        assert "TRELLIS_WORKSPACE_MODE" in text
        assert "SessionTaskRuntime" not in text and ".activate(" not in text and ".register(" not in text
        env = {**__import__("os").environ, "TRELLIS_WORKSPACE_TOKEN": "super-secret-token",
               "TRELLIS_WORKSPACE_MODE": "shared-strict"}
        result = subprocess.run([sys.executable, str(root / relative)], input="{}", text=True,
                                encoding="utf-8", errors="replace",
                                capture_output=True, env=env, check=False)
        assert "super-secret-token" not in (result.stdout or "") + (result.stderr or "")
