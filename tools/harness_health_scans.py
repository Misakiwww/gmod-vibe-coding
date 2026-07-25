# scans
from __future__ import annotations
import difflib,filecmp,hashlib,json,os,re,stat
from datetime import date
from pathlib import Path
try:
    from . import harness_health as hh
except ImportError:  # pragma: no cover - direct execution from tools/
    import harness_health as hh
try:
    from tools.trellis_workspace.integration import IntegrationError, load_platform_lifecycle, load_update_contract
except ImportError:  # pragma: no cover - direct execution from tools/
    from trellis_workspace.integration import IntegrationError, load_platform_lifecycle, load_update_contract
REPO_ROOT=hh.REPO_ROOT
TASKS_DIR=hh.TASKS_DIR
Finding=hh.Finding
_read_text=hh._read_text
_run_git=hh._run_git
_git_check_ignore=hh._git_check_ignore
_file_sha256=hh._file_sha256
_parse_frontmatter_name=hh._parse_frontmatter_name
_list_task_dirs=hh._list_task_dirs
_load_task_status=hh._load_task_status
_parse_change_list_paths=hh._parse_change_list_paths
_parse_budget_lines=hh._parse_budget_lines
_numstat_total_since=hh._numstat_total_since
_extract_yaml_list=hh._extract_yaml_list
_skill_dir_names=hh._skill_dir_names
TYPO_BOOTSTRAP=hh.TYPO_BOOTSTRAP
ROOT_MISC_STALE=hh.ROOT_MISC_STALE
SKIP_WALK=hh.SKIP_WALK
TEMPLATE_HASHES=hh.TEMPLATE_HASHES


def _lifecycle_path():
    return REPO_ROOT / ".harness" / "shared" / "platform-lifecycle.json"


def _load_lifecycle_for_scan(*, allow_fixture=True):
    path = _lifecycle_path()
    try:
        return load_platform_lifecycle(path)
    except IntegrationError:
        # Disposable scanner fixtures may intentionally exercise legacy policy
        # fallback; the production repository must fail closed instead.
        if allow_fixture and REPO_ROOT.resolve() != hh.DEFAULT_REPO_ROOT.resolve() and not path.exists():
            return None
        raise


def _load_semantic_lifecycle():
    """Use fixture fallback only outside the production repository."""
    try:
        return _load_lifecycle_for_scan()
    except IntegrationError:
        if REPO_ROOT.resolve() != hh.DEFAULT_REPO_ROOT.resolve() and not _lifecycle_path().exists():
            return None
        raise


def _lifecycle_required_surfaces(policy):
    lifecycle = _load_lifecycle_for_scan()
    if lifecycle is None:
        return list(policy["skill_budget"]["required_surfaces"])
    platform_surface = {"claude": "claude", "codex": "agents", "zcode": "zcode"}
    configured = list(policy["skill_budget"]["required_surfaces"])
    return [
        surface for surface in configured
        if any(platform_surface.get(name) == surface and entry.health_required
               for name, entry in lifecycle.platforms.items())
    ]


def scan_platform_lifecycle():
    """Validate the canonical platform lifecycle and its routing redlines."""
    domain = "platform_lifecycle"
    lifecycle = _load_lifecycle_for_scan(allow_fixture=False)
    findings = []
    update_contract = load_update_contract(REPO_ROOT / ".harness" / "shared" / "update-contract.json")
    if ".zcode" not in update_contract.preserved_legacy_roots:
        findings.append(Finding(
            domain, "platform-lifecycle-legacy-root", "DRIFT", "ZCode legacy root is not preserved",
            [".harness/shared/update-contract.json"], "category-gated",
        ))
    else:
        findings.append(Finding(
            domain, "platform-lifecycle-legacy-root", "OK", ".zcode preserved",
            [".harness/shared/update-contract.json"], "suppress",
        ))
    findings.append(Finding(
        domain, "platform-lifecycle-schema", "OK", "canonical lifecycle validated",
        [".harness/shared/platform-lifecycle.json"], "suppress",
    ))
    findings.append(Finding(
        domain, "platform-lifecycle-primary", "OK",
        f"primary={lifecycle.primary} fallbacks={','.join(lifecycle.fallbacks) or '(none)'}",
        [".harness/shared/platform-lifecycle.json"], "suppress",
    ))
    sync_targets = lifecycle.sync_platforms()
    if lifecycle.primary not in sync_targets:
        findings.append(Finding(
            domain, "platform-lifecycle-primary-sync", "DRIFT",
            "primary is not a sync target", [".harness/shared/platform-lifecycle.json"],
            "category-gated",
        ))
    else:
        findings.append(Finding(
            domain, "platform-lifecycle-primary-sync", "OK",
            ",".join(sync_targets), [".harness/shared/platform-lifecycle.json"], "suppress",
        ))

    for name, entry in sorted(lifecycle.platforms.items()):
        if entry.state in {"compatibility", "retired"}:
            if entry.sync or (entry.state == "retired" and (entry.health_required or entry.launch_allowed)):
                findings.append(Finding(
                    domain, "platform-lifecycle-redline", "DRIFT",
                    f"{name}={entry.state} has forbidden live capability",
                    [".harness/shared/platform-lifecycle.json"], "category-gated",
                ))
            else:
                findings.append(Finding(
                    domain, "platform-lifecycle-preservation", "OK",
                    f"{name}={entry.state} remains non-sync",
                    [".harness/shared/platform-lifecycle.json"], "suppress",
                ))

        if entry.state == "retired":
            # A retired platform may only be mentioned by explicit legacy
            # preservation/verification routes; live fan-out references are a
            # governance finding rather than an automatic edit.
            hits = []
            for root in (REPO_ROOT / ".harness", REPO_ROOT / ".claude", REPO_ROOT / ".codex", REPO_ROOT / ".zcode"):
                if not root.exists():
                    continue
                for path in root.rglob("*"):
                    if not path.is_file() or ".git" in path.parts or path.name.endswith((".new", ".pyc")):
                        continue
                    if path == _lifecycle_path():
                        continue
                    text = _read_text(path)
                    if re.search(rf"(?i)(?:platform|fan[-_ ]?out|launch|sync)[^\n]*\b{re.escape(name)}\b", text):
                        hits.append(path.relative_to(REPO_ROOT).as_posix())
            if hits:
                findings.append(Finding(
                    domain, "platform-lifecycle-retired-route", "DRIFT",
                    f"retired {name} has live route references", sorted(set(hits)), "category-gated",
                ))
    return findings

TASK_HYGIENE_CANDIDATE_IDS = {
    "C5-completed-not-archived", "C5-task-age-candidate",
    "C5-task-artifact-gap", "C5-task-created-at", "C5-task-invalid-json",
    "C5-task-orphan-directory", "C5-task-parent-child",
    "C5-task-status-closure", "task-invalid-status",
}

def _task_age_bucket(created_at, today=None):
    if not isinstance(created_at, str) or not created_at: return None, "missing"
    try: created = date.fromisoformat(created_at)
    except ValueError: return None, "invalid"
    age_days = ((today or date.today()) - created).days
    if age_days < 0: return None, "future"
    if age_days >= 90: return "90d+", None
    if age_days >= 30: return "30-89d", None
    return None, None

def _task_json(task_dir):
    try: data = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError): return None
    return data if isinstance(data, dict) else None

def _task_dirs(root):
    return sorted({p.parent for p in root.rglob("task.json")}) if root.is_dir() else []

def _task_index():
    active_dirs = sorted(p for p in TASKS_DIR.iterdir() if p.is_dir() and p.name != "archive") if TASKS_DIR.is_dir() else []
    archived_dirs = _task_dirs(TASKS_DIR / "archive")
    records = {}
    # Active tasks win over historical duplicate archive directory names.
    for task_dir in archived_dirs + active_dirs:
        data = _task_json(task_dir) if (task_dir / "task.json").is_file() else None
        if data is not None: records[task_dir.name] = (task_dir, data, task_dir in archived_dirs)
    return active_dirs, records

def _task_rel(task_dir): return task_dir.relative_to(REPO_ROOT).as_posix()

def _artifact_gap(findings, task_dir, data):
    rel, status = _task_rel(task_dir), data.get("status")
    prd, impl = task_dir / "prd.md", task_dir / "implement.md"
    design, review = task_dir / "design.md", task_dir / "review.md"
    if not prd.is_file(): findings.append(Finding("task", "C5-task-artifact-gap", "DRIFT", "missing prd.md", [rel], "category-gated"))
    elif status == "planning" and "(必填" in _read_text(prd): findings.append(Finding("task", "C5-task-artifact-gap", "DRIFT", "prd template incomplete", [rel], "category-gated"))
    if status in {"in_progress", "review"} and not impl.is_file(): findings.append(Finding("task", "C5-task-artifact-gap", "DRIFT", "missing implement.md", [rel], "category-gated"))
    complex_candidate = impl.is_file() and len(_parse_change_list_paths(impl)) > 3
    if complex_candidate and not design.is_file(): findings.append(Finding("task", "C5-task-artifact-gap", "DRIFT", "complex candidate missing design.md", [rel], "category-gated"))
    if complex_candidate and status in {"in_progress", "review"} and "VERDICT: APPROVE" not in _read_text(review): findings.append(Finding("task", "C5-task-artifact-gap", "DRIFT", "complex candidate missing approved review", [rel], "category-gated"))
    if status == "completed" and not data.get("completedAt"): findings.append(Finding("task", "C5-task-artifact-gap", "DRIFT", "completedAt missing", [rel], "category-gated"))

def _relationship_findings(findings, task_dir, data, records):
    rel, parent = _task_rel(task_dir), data.get("parent")
    children = data.get("children") or []
    if parent is not None and not isinstance(parent, str):
        findings.append(Finding("task", "C5-task-parent-child", "DRIFT", "parent is not a string", [rel], "category-gated")); parent = None
    if not isinstance(children, list):
        findings.append(Finding("task", "C5-task-parent-child", "DRIFT", "children is not a list", [rel], "category-gated")); children = []
    if parent:
        record = records.get(parent)
        if record is None: findings.append(Finding("task", "C5-task-parent-child", "DRIFT", "parent target missing", [rel], "category-gated"))
        else:
            parent_children = record[1].get("children") or []
            if not isinstance(parent_children, list) or task_dir.name not in parent_children: findings.append(Finding("task", "C5-task-parent-child", "DRIFT", "parent missing reverse child", [rel, _task_rel(record[0])], "category-gated"))
            if record[2]: findings.append(Finding("task", "C5-task-status-closure", "DRIFT", "active child has archived parent", [rel, _task_rel(record[0])], "category-gated"))
    for child in children:
        if not isinstance(child, str) or not child:
            findings.append(Finding("task", "C5-task-parent-child", "DRIFT", "child reference is not a string", [rel], "category-gated")); continue
        record = records.get(child)
        if record is None: findings.append(Finding("task", "C5-task-parent-child", "DRIFT", "child target missing", [rel], "category-gated")); continue
        child_data = record[1]
        if child_data.get("parent") != task_dir.name: findings.append(Finding("task", "C5-task-parent-child", "DRIFT", "child missing reverse parent", [rel, _task_rel(record[0])], "category-gated"))
        if data.get("status") == "completed" and not record[2] and child_data.get("status") != "completed": findings.append(Finding("task", "C5-task-status-closure", "DRIFT", "completed parent has active child", [rel, _task_rel(record[0])], "category-gated"))

def scan_task_tree():
    findings, domain = [], "task"
    active = []
    task_dirs, records = _task_index()
    for td in task_dirs:
        rel = _task_rel(td)
        if not (td / "task.json").is_file():
            findings.append(Finding(domain, "C5-task-orphan-directory", "DRIFT", "missing task.json", [rel], "category-gated")); continue
        data = _task_json(td)
        if data is None:
            findings.append(Finding(domain, "C5-task-invalid-json", "DRIFT", "invalid task.json", [rel], "category-gated")); continue
        st = data.get("status") if data.get("status") in hh.VALID_TASK_STATUS else None
        if st is None:
            findings.append(Finding(domain, "task-invalid-status", "DRIFT", "invalid", [rel], "category-gated"))
            continue
        bucket, created_error = _task_age_bucket(data.get("createdAt"))
        if created_error: findings.append(Finding(domain, "C5-task-created-at", "DRIFT", created_error, [rel], "category-gated"))
        elif bucket: findings.append(Finding(domain, "C5-task-age-candidate", "INFO", bucket, [rel], "suppress"))
        _artifact_gap(findings, td, data)
        _relationship_findings(findings, td, data, records)
        if st == "completed":
            findings.append(Finding(domain, "C5-completed-not-archived", "INFO", "archive hint", [rel], "suppress"))
        impl = td / "implement.md"
        if st in {"in_progress", "review"} and impl.is_file():
            decl = _parse_change_list_paths(impl)
            if decl:
                active.append((td.name, decl))
            if not re.search(r"^##\s*\d*\.?\s*自报改动预算\s*$", _read_text(impl), re.M):
                findings.append(Finding(domain, "C7-reconcile-budget-section", "DRIFT", "no budget", [rel], "category-gated"))
    for i, (na, sa) in enumerate(active):
        for nb, sb in active[i + 1 :]:
            ov = sa & sb
            if ov:
                findings.append(Finding(domain, "C6-active-task-overlap", "DRIFT", na + " vs " + nb, sorted(ov), "category-gated"))
    g = REPO_ROOT / ".trellis" / "scripts" / "common" / "gates.py"
    ok = g.is_file() and "_numstat_since" in _read_text(g)
    findings.append(Finding(domain, "C7-reconcile-numstat", "OK" if ok else "DRIFT", "numstat", [".trellis/scripts/common/gates.py"], "suppress" if ok else "category-gated"))
    findings.append(Finding(domain, "C6-stash-hint", "INFO", "stash", [], "suppress"))
    return findings


def scan_files():
    findings, domain = [], "files"
    for root in (REPO_ROOT / ".claude", REPO_ROOT / ".cursor", REPO_ROOT / ".opencode", REPO_ROOT / ".codex"):
        if not root.is_dir():
            continue
        for sub in ("hooks", "agents", "skills", "settings.json"):
            base = root / sub
            if base.is_file():
                candidates = [base]
            elif base.is_dir():
                candidates = [p for p in base.rglob("*") if p.is_file()]
            else:
                continue
            for path in candidates:
                if ".backup" in path.name or path.name.endswith(".pyc") or path.name.endswith(".new"):
                    continue
                if _git_check_ignore(path):
                    findings.append(Finding(domain, "C1-gitignore-channel", "DRIFT", "ignored", [path.relative_to(REPO_ROOT).as_posix()], "category-gated"))
    fl = REPO_ROOT / "tools" / "server-sync" / "policy" / "filters.yaml"
    if fl.is_file():
        t = _read_text(fl)
        inc = set(re.findall(r"^\s*-\s*(\S+)\s*$", _extract_yaml_list(t, "DeployIncludeAddons"), re.M))
        exc = set(re.findall(r"^\s*-\s*(\S+)\s*$", _extract_yaml_list(t, "ExcludeAddons"), re.M))
        if inc & exc:
            findings.append(Finding(domain, "C1-deploy-include-exclude", "DRIFT", "overlap", ["tools/server-sync/policy/filters.yaml"], "category-gated"))
    if TYPO_BOOTSTRAP.is_dir():
        findings.append(Finding(domain, "files-typo-bootstrap-dir", "DRIFT", "typo", [TYPO_BOOTSTRAP.relative_to(REPO_ROOT).as_posix()], "safe-auto"))
    for m in ROOT_MISC_STALE:
        if m.is_file():
            findings.append(Finding(domain, "files-stale-misc", "STALE", m.name, [m.relative_to(REPO_ROOT).as_posix()], "safe-auto"))
    return findings


def scan_agents_skills():
    findings, domain = [], "spec_wiring"
    zd, cd = REPO_ROOT / ".zcode" / "cli" / "agents", REPO_ROOT / ".claude" / "agents"
    zm, cm = {}, {}
    if zd.is_dir():
        for pth in zd.glob("jb-*.md"):
            lg = pth.stem[3:] if pth.stem.startswith("jb-") else pth.stem
            zm[lg] = pth
    if cd.is_dir():
        for pth in cd.glob("*.md"): cm[pth.stem] = pth
    declared_claude = _manifest_agent_keys("claude")
    declared_zcode = _manifest_agent_keys("zcode")
    for lg in sorted(set(zm) | set(cm)):
        zp, cp = zm.get(lg), cm.get(lg)
        if zp and cp and not filecmp.cmp(zp, cp, shallow=False):
            paths = [zp.relative_to(REPO_ROOT).as_posix(), cp.relative_to(REPO_ROOT).as_posix()]
            declared = lg in declared_claude and lg in declared_zcode
            findings.append(Finding(
                domain,
                "cross-platform-agent-drift",
                "OK" if declared else "DRIFT",
                f"{lg} declared divergence" if declared else lg,
                paths,
                "suppress" if declared else "accept-and-update",
            ))
    return findings


def _manifest_agent_keys(platform):
    path = REPO_ROOT / ".harness" / "overlays" / platform / "manifest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    keys = set()
    for entry in data.get("overrides", []):
        raw = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(raw, str):
            continue
        parts = raw.replace("\\", "/").split("/")
        if len(parts) == 2 and parts[0] == "agents":
            name = parts[1]
            if name.endswith(".md"):
                name = name[:-3]
            keys.add(name[3:] if name.startswith("jb-") else name)
    return keys

def scan_hook_wiring():
    findings, domain = [], "spec_wiring"
    ch = REPO_ROOT / ".cursor" / "hooks" / "inject-workflow-state.py"
    if ch.is_file() and ".current-task" in _read_text(ch):
        findings.append(Finding(domain, "C4-writer-dead-pointer", "DRIFT", "cursor", [ch.relative_to(REPO_ROOT).as_posix()], "category-gated"))
    hd = REPO_ROOT / ".claude" / "hooks"
    stp = REPO_ROOT / ".claude" / "settings.json"
    reg = set()
    if stp.is_file():
        try: data = json.loads(_read_text(stp))
        except json.JSONDecodeError: data = {}
        for entries in (data.get("hooks") or {}).values():
            if not isinstance(entries, list): continue
            for entry in entries:
                if not isinstance(entry, dict): continue
                for h in entry.get("hooks") or []:
                    if isinstance(h, dict):
                        cmd = (h.get("command") or "").replace(chr(92), "/")
                        m = re.search(r"\.claude/hooks/([\w.-]+\.py)", cmd)
                        if m: reg.add(m.group(1))
        status_line = data.get("statusLine") or {}
        if isinstance(status_line, dict):
            cmd = (status_line.get("command") or "").replace(chr(92), "/")
            m = re.search(r"\.claude/hooks/([\w.-]+\.py)", cmd)
            if m: reg.add(m.group(1))
    if hd.is_dir():
        for py in hd.glob("*.py"):
            if py.name not in reg:
                findings.append(Finding(domain, "C4-registry-9", "DRIFT", py.name, [py.relative_to(REPO_ROOT).as_posix()], "category-gated"))

    # Lifecycle-aware semantic wiring.  Claude primary must have one live
    # registration for each required event; statusLine is a top-level setting,
    # not a hook event.  Do not register the old Task/Agent PreToolUse fallback
    # alongside native SubagentStart.
    lifecycle = _load_semantic_lifecycle()
    claude = lifecycle is None or lifecycle.platforms["claude"].health_required
    if claude:
        settings = {}
        try:
            settings = json.loads(_read_text(stp)) if stp.is_file() else {}
        except json.JSONDecodeError:
            settings = {}
        hooks = settings.get("hooks") if isinstance(settings, dict) else None
        hooks = hooks if isinstance(hooks, dict) else {}
        required = ("SessionStart", "SubagentStart", "UserPromptSubmit", "Stop")
        required_commands = {
            "SessionStart": "session-start.py",
            "SubagentStart": "inject-subagent-context.py",
            "UserPromptSubmit": "inject-workflow-state.py",
            "Stop": "stop-quality-gate.py",
        }
        for event in required:
            entries = hooks.get(event)
            if not isinstance(entries, list) or not entries:
                findings.append(Finding(
                    domain, "platform-hook-required", "DRIFT", f"Claude missing {event}",
                    [".claude/settings.json"], "category-gated",
                ))
                continue
            commands = [
                str(hook.get("command", ""))
                for item in entries if isinstance(item, dict)
                for hook in (item.get("hooks", []) if isinstance(item.get("hooks"), list) else [])
                if isinstance(hook, dict)
            ]
            expected = required_commands[event]
            if not any(expected in command for command in commands):
                findings.append(Finding(
                    domain, "platform-hook-semantic", "DRIFT",
                    f"{event} is not wired to {expected}", [".claude/settings.json"], "category-gated",
                ))
        status_line = settings.get("statusLine")
        if not isinstance(status_line, dict) or not isinstance(status_line.get("command"), str):
            findings.append(Finding(
                domain, "platform-hook-required", "DRIFT", "Claude missing statusLine",
                [".claude/settings.json"], "category-gated",
            ))
        for event in ("SubagentStart", "UserPromptSubmit", "Stop"):
            for item in hooks.get(event, []) if isinstance(hooks.get(event), list) else []:
                matcher = item.get("matcher") if isinstance(item, dict) else None
                if event == "SubagentStart" and matcher != "^trellis-(implement|check|research)$":
                    findings.append(Finding(
                        domain, "platform-hook-semantic", "DRIFT",
                        "SubagentStart matcher must target trellis agents", [".claude/settings.json"],
                        "category-gated",
                    ))
                if event == "UserPromptSubmit" and not any(
                    "inject-workflow-state.py" in str(h.get("command", ""))
                    for h in (item.get("hooks", []) if isinstance(item, dict) else [])
                    if isinstance(h, dict)
                ):
                    findings.append(Finding(
                        domain, "platform-hook-semantic", "DRIFT",
                        "UserPromptSubmit is not wired to workflow-state", [".claude/settings.json"],
                        "category-gated",
                    ))
        if "PreToolUse" in hooks:
            for item in hooks.get("PreToolUse") or []:
                matcher = str(item.get("matcher", "")) if isinstance(item, dict) else ""
                if matcher in {"Task", "Agent"} or re.search(r"\b(Task|Agent)\b", matcher):
                    findings.append(Finding(
                        domain, "platform-hook-duplicate", "DRIFT",
                        "legacy Task/Agent PreToolUse registered with native SubagentStart",
                        [".claude/settings.json"], "category-gated",
                    ))

    codex = lifecycle is not None and lifecycle.platforms["codex"].health_required
    if codex:
        codex_settings = REPO_ROOT / ".codex" / "hooks.json"
        try:
            codex_data = json.loads(_read_text(codex_settings)) if codex_settings.is_file() else {}
        except json.JSONDecodeError:
            codex_data = {}
        codex_hooks = codex_data.get("hooks") if isinstance(codex_data, dict) else None
        codex_hooks = codex_hooks if isinstance(codex_hooks, dict) else {}
        for event in ("SessionStart", "UserPromptSubmit"):
            if not isinstance(codex_hooks.get(event), list) or not codex_hooks[event]:
                findings.append(Finding(
                    domain, "platform-fallback-wiring", "DRIFT", f"Codex missing {event}",
                    [".codex/hooks.json"], "category-gated",
                ))
        if not (REPO_ROOT / ".agents" / "skills").is_dir():
            findings.append(Finding(
                domain, "platform-fallback-wiring", "DRIFT", "Codex shared skill surface missing",
                [".agents/skills"], "category-gated",
            ))

    workflow = REPO_ROOT / ".trellis" / "workflow.md"
    finish = REPO_ROOT / ".claude" / "commands" / "trellis" / "finish-work.md"
    workflow_text = _read_text(workflow)
    finish_text = _read_text(finish)
    if "task.py complete" not in workflow_text or (claude and "task.py complete" not in finish_text):
        findings.append(Finding(
            domain, "platform-finish-complete", "DRIFT", "task.py complete is not wired",
            [".trellis/workflow.md", ".claude/commands/trellis/finish-work.md"], "category-gated",
        ))
    else:
        findings.append(Finding(
            domain, "platform-finish-complete", "OK", "task.py complete", [".trellis/workflow.md"], "suppress",
        ))
    required_states = ("[workflow-state:planning]", "[workflow-state:in_progress]", "[workflow-state:finishing]")
    missing_states = [state for state in required_states if state not in workflow_text]
    if missing_states:
        findings.append(Finding(
            domain, "platform-phase-routing", "DRIFT", "missing " + ",".join(missing_states),
            [".trellis/workflow.md"], "category-gated",
        ))
    else:
        findings.append(Finding(
            domain, "platform-phase-routing", "OK", "planning/in_progress/finishing",
            [".trellis/workflow.md"], "suppress",
        ))
    return findings

def scan_zcode_pull_protocol():
    findings, domain = [], "spec_wiring"
    lifecycle = _load_semantic_lifecycle()
    if lifecycle is not None and lifecycle.platforms["zcode"].state in {"compatibility", "retired"}:
        contract = REPO_ROOT / ".harness" / "shared" / "update-contract.json"
        text = _read_text(contract)
        if '".zcode"' not in text:
            findings.append(Finding(
                domain, "zcode-legacy-preservation", "DRIFT", "update contract omits .zcode",
                [".harness/shared/update-contract.json"], "category-gated",
            ))
        else:
            findings.append(Finding(
                domain, "zcode-legacy-preservation", "OK", "explicit legacy preservation route",
                [".harness/shared/update-contract.json", "tools/harness_sync.py"], "suppress",
            ))
        return findings
    sk = REPO_ROOT / ".zcode" / "skills" / "trellis-start" / "SKILL.md"
    if not sk.is_file():
        findings.append(Finding(domain, "zcode-pull-step5", "DRIFT", "missing", [".zcode/skills/trellis-start/SKILL.md"], "category-gated"))
    else:
        t = _read_text(sk)
        if "Step 5" not in t or "task.py current" not in t:
            findings.append(Finding(domain, "zcode-pull-step5", "DRIFT", "step5", [sk.relative_to(REPO_ROOT).as_posix()], "category-gated"))
    sd, gd = REPO_ROOT / ".zcode" / "cli" / "agents", Path.home() / ".zcode" / "agents"
    if sd.is_dir():
        for src in sd.glob("jb-*.md"):
            dst = gd / src.name
            if not dst.is_file():
                findings.append(Finding(domain, "zcode-global-sync", "DRIFT", src.name, [src.relative_to(REPO_ROOT).as_posix()], "category-gated"))
            elif not filecmp.cmp(src, dst, shallow=False):
                findings.append(Finding(domain, "zcode-global-sync", "DRIFT", src.name, [src.relative_to(REPO_ROOT).as_posix()], "accept-and-update"))
    return findings

def scan_unmanaged():
    return [Finding("spec_wiring", "C4-unmanaged", "INFO", "stage2", [], "suppress")]

def scan_spec_wiring():
    out = []
    for fn in (scan_agents_skills, scan_hook_wiring, scan_zcode_pull_protocol, scan_unmanaged):
        out.extend(fn())
    return out

def scan_references():
    findings, domain = [], "references"
    sk = _skill_dir_names()
    for ap in list((REPO_ROOT / ".zcode" / "cli" / "agents").glob("jb-*.md")) + list((REPO_ROOT / ".claude" / "agents").glob("*.md")):
        if re.search(r"wiki-query", _read_text(ap), re.I) and "wiki-query" not in sk:
            if not (REPO_ROOT / ".cursor" / "skills" / "wiki-query").is_dir():
                findings.append(Finding(domain, "ref-wiki-query", "DRIFT", "wiki", [ap.relative_to(REPO_ROOT).as_posix()], "category-gated"))
    return findings

def _n1_dotnew_original(path):
    name = path.name
    if not name.endswith(".new"):
        return None
    return path.with_name(name[:-4])


def _n1_dotnew_diff_summary(new_path, orig_path, max_lines=8):
    if not orig_path.is_file():
        return "no-original"
    if filecmp.cmp(new_path, orig_path, shallow=False):
        return "identical"
    try:
        a = _read_text(orig_path).splitlines()
        b = _read_text(new_path).splitlines()
    except OSError:
        return "read-error"
    diff = list(difflib.unified_diff(a, b, fromfile=orig_path.name, tofile=new_path.name, lineterm="", n=2))
    if not diff:
        return "identical"
    body = diff[: max_lines + 2]
    if len(diff) > len(body):
        body.append("...(truncated)")
    return "; ".join(body)


def scan_trellis_update():
    findings, domain = [], "trellis_update"
    nf = sorted(
        [x for x in REPO_ROOT.rglob("*.new") if not any(part in x.parts for part in SKIP_WALK)],
        key=lambda p: p.as_posix(),
    )
    if nf:
        findings.append(Finding(domain, "N1-dotnew-pending", "DRIFT", str(len(nf)), [x.relative_to(REPO_ROOT).as_posix() for x in nf], "accept-and-update"))
    for new_path in nf[:40]:
        rel_new = new_path.relative_to(REPO_ROOT).as_posix()
        orig = _n1_dotnew_original(new_path)
        if orig is None:
            continue
        rel_orig = orig.relative_to(REPO_ROOT).as_posix() if orig.is_file() else rel_new + " (missing base)"
        summary = _n1_dotnew_diff_summary(new_path, orig)
        sev = "OK" if summary == "identical" else "DRIFT"
        findings.append(Finding(domain, "N1-dotnew-diff", sev, summary[:500], [rel_new, rel_orig], "accept-and-update"))
    backup_dirs = []
    for root in (REPO_ROOT / ".codex", REPO_ROOT / ".claude", REPO_ROOT / ".cursor", REPO_ROOT / ".opencode", REPO_ROOT / ".zcode"):
        if not root.is_dir():
            continue
        for child in root.iterdir():
            if child.is_dir() and child.name.startswith(".backup-"):
                backup_dirs.append(child)
    for d in sorted(backup_dirs, key=lambda p: p.name):
        findings.append(Finding(domain, "N1-backup-dir", "STALE", "old backup may be removable after review", [d.relative_to(REPO_ROOT).as_posix()], "accept-and-update"))
    if TEMPLATE_HASHES.is_file():
        try: exp = json.loads(_read_text(TEMPLATE_HASHES))
        except json.JSONDecodeError: exp = {}
        bad = []
        if isinstance(exp, dict):
            for rel, want in exp.items():
                if not isinstance(want, str): continue
                path = REPO_ROOT / rel.replace(chr(92), "/")
                if not path.is_file(): bad.append("missing:" + rel)
                elif _file_sha256(path) != want: bad.append(rel)
        if bad:
            findings.append(Finding(domain, "N1-template-hash-drift", "DRIFT", "hash", bad, "category-gated"))
    return findings

def scan_knowledge_sync():
    findings, domain = [], "knowledge_sync"
    r = _run_git(["diff", "--name-only", "HEAD"])
    if r.returncode == 0:
        ch = [ln.strip().replace(chr(92), "/") for ln in r.stdout.splitlines() if ln.strip()]
        code = [x for x in ch if x.startswith(("src/", "lib/", "tools/", "scripts/"))]
        if code:
            findings.append(Finding(domain, "N2-spec-gap-hint", "INFO", "diff", code, "accept-and-update"))
    if not (REPO_ROOT / ".zcode" / "skills" / "wiki-sync" / "SKILL.md").is_file():
        findings.append(Finding(domain, "N2-wiki-sync-skill", "DRIFT", "wiki-sync", [".zcode/skills/wiki-sync/SKILL.md"], "category-gated"))
    return findings

def scan_wiki_coverage():
    """Coverage-driven wiki health: how many active logic files are documented?

    Complements knowledge_sync (diff-driven, per-commit) with a periodic/global
    view. All INFO severity — measures gaps, never blocks (100% is not steady-state;
    new code always has doc lag). architect reads report to recommend wiki-ingest.
    """
    findings, domain = [], "wiki_coverage"
    import sys as _sys
    _tools = str(REPO_ROOT / "tools")
    if _tools not in _sys.path:
        _sys.path.insert(0, _tools)
    from wiki_coverage_audit import compute_coverage
    result = compute_coverage()

    findings.append(Finding(
        domain, "coverage-summary", "INFO",
        "{} / {} ({}%) gap={}".format(
            result["covered"], result["total_active"], result["coverage_pct"], result["gap"]),
        [], "accept-and-update"))

    for group, files in sorted(result["gaps_by_group"].items(), key=lambda x: -len(x[1])):
        if files:
            findings.append(Finding(
                domain, "gap-" + group, "INFO",
                "{} uncovered in {}".format(len(files), group),
                files, "accept-and-update"))
    return findings

def scan_tool_unification():
    findings, domain = [], "tool_unification"
    roots = [
        REPO_ROOT / ".zcode",
        REPO_ROOT / ".claude",
        REPO_ROOT / ".cursor",
        REPO_ROOT / ".opencode",
        REPO_ROOT / ".trellis",
        REPO_ROOT / "docs",
    ]
    extra = [REPO_ROOT / "AGENTS.md", REPO_ROOT / "CLAUDE.md"]
    seen = set()
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*.md"):
            if any(part in SKIP_WALK for part in path.parts) or path.name.endswith(".new") or _is_historical_context7(path):
                continue
            rel = path.relative_to(REPO_ROOT).as_posix()
            if rel in seen:
                continue
            seen.add(rel)
            tx = _read_text(path)
            if re.search(r"context7", tx, re.I):
                findings.append(Finding(domain, "N3-context7-text", "DRIFT", "c7", [rel], "category-gated"))
            if "mcp__context7__" in tx:
                findings.append(Finding(domain, "N3-context7-frontmatter", "DRIFT", "mcp", [rel], "category-gated"))
    for path in extra:
        if not path.is_file():
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel in seen:
            continue
        tx = _read_text(path)
        if re.search(r"context7", tx, re.I):
            findings.append(Finding(domain, "N3-context7-text", "DRIFT", "c7", [rel], "category-gated"))
        if "mcp__context7__" in tx:
            findings.append(Finding(domain, "N3-context7-frontmatter", "DRIFT", "mcp", [rel], "category-gated"))
    return findings

def scan_root_hygiene():
    findings, domain = [], "root_hygiene"
    allowed = {".env", ".gitattributes", ".gitignore", "AGENTS.md", "CLAUDE.md", "README.md", "LICENSE"}
    for pth in REPO_ROOT.iterdir():
        if pth.is_dir() or pth.name in allowed: continue
        if pth.suffix.lower() == ".zip":
            findings.append(Finding(domain, "N5-root-zip", "DRIFT", "zip", [pth.name], "category-gated"))
        elif pth.name.lower() in {"readme.txt", "nul"}:
            findings.append(Finding(domain, "N5-root-scatter", "STALE", pth.name, [pth.name], "safe-auto"))
    return findings


def _is_historical_context7(path):
    try:
        rel = path.relative_to(REPO_ROOT).as_posix().split("/")
    except ValueError:
        return False
    return tuple(rel[:2]) in ((".claude", "worktrees"), (".trellis", "tasks"))


def _load_policy():
    return hh._load_policy()


def _policy_skill_roots(policy):
    roots = policy["skill_budget"]["live_roots"]
    return {name: REPO_ROOT / rel for name, rel in roots.items()}


def _skill_dirs(root):
    if not root.is_dir():
        return {}
    return {
        child.name: child
        for child in root.iterdir()
        if child.is_dir() and (child / "SKILL.md").is_file()
    }


def _tree_hashes(root):
    if not root.is_dir():
        return None
    result = {}
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        rel = path.relative_to(root).as_posix()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        result[rel] = digest
    return result


def _frontmatter_description(path):
    text = _read_text(path)
    match = re.search(r"^description:\s*(.*)$", text, re.M)
    if not match:
        return ""
    value = match.group(1).strip()
    if value in {"|", ">"}:
        lines = []
        for line in text[match.end():].splitlines():
            if not line.startswith((" ", "\t")):
                break
            lines.append(line.strip())
        value = " ".join(lines)
    return value.strip('"\' ')


def _skill_identity_error(path, expected_name):
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "invalid UTF-8"
    except OSError:
        return "unreadable SKILL.md"
    match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", text, re.S)
    if not match:
        return "missing or invalid frontmatter"
    frontmatter = match.group(1)
    name_match = re.search(r"^name:\s*(.*?)\s*$", frontmatter, re.M)
    name = name_match.group(1).strip('"\' ') if name_match else ""
    if not name:
        return "missing name"
    if name != expected_name:
        return f"name={name} expected={expected_name}"
    description_match = re.search(r"^description:\s*(.*?)\s*$", frontmatter, re.M)
    description = description_match.group(1).strip('"\' ') if description_match else ""
    if description in {"|", ">"} and description_match:
        lines = []
        for line in frontmatter[description_match.end():].splitlines():
            if not line.startswith((" ", "\t")):
                break
            lines.append(line.strip())
        description = " ".join(lines).strip()
    if not description:
        return "missing description"
    return None


def _description_tokens(value):
    return set(re.findall(r"[\w\u4e00-\u9fff]+", value.lower(), re.UNICODE))


def _manifest_skill_keys(platform):
    path = REPO_ROOT / ".harness" / "overlays" / platform / "manifest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    keys = set()
    for entry in data.get("overrides", []):
        raw = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(raw, str):
            continue
        parts = raw.replace("\\", "/").split("/")
        if len(parts) >= 2 and parts[0] == "skills":
            keys.add(parts[1])
    return keys


def scan_skill_budget():
    policy = _load_policy()
    budget = policy["skill_budget"]
    promotions = policy["promotions"]
    roots = _policy_skill_roots(policy)
    inventory = {surface: _skill_dirs(root) for surface, root in roots.items()}
    findings, domain = [], "skill_budget"
    required_surfaces = _lifecycle_required_surfaces(policy)
    for surface in ("agents", "claude", "zcode"):
        for name, directory in sorted(inventory.get(surface, {}).items()):
            skill_path = directory / "SKILL.md"
            error = _skill_identity_error(skill_path, name)
            if error:
                findings.append(Finding(
                    domain,
                    "skill-frontmatter-contract",
                    "DRIFT",
                    f"{surface}:{name} {error}",
                    [skill_path.relative_to(REPO_ROOT).as_posix()],
                    "category-gated",
                ))
    canonical = inventory.get("shared", {})
    canonical_count = len(canonical)
    max_count = budget["canonical_max"]
    findings.append(Finding(
        domain,
        "skill-canonical-count",
        "OK" if canonical_count <= max_count else "DRIFT",
        f"canonical={canonical_count} max={max_count}",
        [roots["shared"].relative_to(REPO_ROOT).as_posix()],
        "suppress" if canonical_count <= max_count else "category-gated",
    ))

    logical_names = sorted(set().union(*(set(items) for items in inventory.values())))
    descriptions = {}
    description_paths = {}
    for name in logical_names:
        present = {surface: items[name] for surface, items in inventory.items() if name in items}
        paths = [(path / "SKILL.md").relative_to(REPO_ROOT).as_posix() for path in present.values()]
        preferred = present.get("shared") or present.get("agents") or next(iter(present.values()))
        descriptions[name] = _frontmatter_description(preferred / "SKILL.md")
        description_paths[name] = (preferred / "SKILL.md").relative_to(REPO_ROOT).as_posix()
        record = promotions.get(name)
        if name not in canonical:
            findings.append(Finding(domain, "skill-no-canonical-owner", "DRIFT", name, paths, "category-gated"))
            if not record or record.get("decision") != "PASS":
                findings.append(Finding(domain, "skill-promotion-missing", "DRIFT", name, paths, "category-gated"))
            continue

        canonical_dir = canonical[name]
        router = canonical_dir / "SKILL.md"
        router_size = router.stat().st_size
        findings.append(Finding(
            domain,
            "skill-router-budget",
            "OK" if router_size <= budget["router_max_bytes"] else "DRIFT",
            f"{name} bytes={router_size} max={budget['router_max_bytes']}",
            [router.relative_to(REPO_ROOT).as_posix()],
            "suppress" if router_size <= budget["router_max_bytes"] else "category-gated",
        ))
        if not record or record.get("decision") != "PASS":
            findings.append(Finding(domain, "skill-promotion-missing", "DRIFT", name, paths, "category-gated"))

        canonical_hashes = _tree_hashes(canonical_dir)
        for surface in required_surfaces:
            root = roots.get(surface)
            live_dir = inventory.get(surface, {}).get(name)
            if root is None or live_dir is None:
                findings.append(Finding(
                    domain,
                    "skill-canonical-coverage",
                    "DRIFT",
                    f"{name} missing on {surface}",
                    [(root / name).relative_to(REPO_ROOT).as_posix()] if root else [],
                    "category-gated",
                ))
                continue
            if _tree_hashes(live_dir) == canonical_hashes:
                findings.append(Finding(
                    domain, "skill-canonical-coverage", "OK", f"{name} byte-equal on {surface}",
                    [(live_dir / "SKILL.md").relative_to(REPO_ROOT).as_posix()], "suppress"
                ))
                continue
            divergent = surface in {"claude", "zcode"} and name in _manifest_skill_keys(surface)
            adapter = live_dir / "SKILL.md"
            adapter_name = _parse_frontmatter_name(adapter)
            adapter_size = adapter.stat().st_size if adapter.is_file() else 0
            if divergent and adapter.is_file() and adapter_name == name:
                severity = "OK" if adapter_size <= budget["adapter_max_bytes"] else "DRIFT"
                findings.append(Finding(
                    domain,
                    "skill-adapter-budget",
                    severity,
                    f"{name} {surface} bytes={adapter_size} max={budget['adapter_max_bytes']}",
                    [adapter.relative_to(REPO_ROOT).as_posix()],
                    "suppress" if severity == "OK" else "category-gated",
                ))
            else:
                findings.append(Finding(
                    domain,
                    "skill-canonical-coverage",
                    "DRIFT",
                    f"{name} differs on {surface} without valid declared adapter",
                    [adapter.relative_to(REPO_ROOT).as_posix()],
                    "accept-and-update",
                ))

    threshold = float(budget["semantic_similarity_threshold"])
    for index, left in enumerate(logical_names):
        for right in logical_names[index + 1:]:
            left_record = promotions.get(left, {})
            right_record = promotions.get(right, {})
            if right in left_record.get("delegates", []) or left in right_record.get("delegates", []):
                continue
            left_desc, right_desc = descriptions[left], descriptions[right]
            left_tokens, right_tokens = _description_tokens(left_desc), _description_tokens(right_desc)
            union = left_tokens | right_tokens
            score = len(left_tokens & right_tokens) / len(union) if union else 0.0
            exact = bool(left_desc and left_desc.strip().lower() == right_desc.strip().lower())
            if exact or score >= threshold:
                findings.append(Finding(
                    domain,
                    "skill-semantic-duplicate",
                    "DRIFT",
                    f"{left} vs {right} similarity={score:.2f}",
                    [description_paths[left], description_paths[right]],
                    "category-gated",
                ))
    return findings


def scan_context_budget():
    policy = _load_policy()
    budget = policy["context_budget"]
    findings, domain = [], "context_budget"
    for rel, config in budget["surfaces"].items():
        path = REPO_ROOT / rel
        current = len(_read_text(path))
        baseline = int(config.get("baseline_chars", 0))
        max_growth = int(config.get("max_growth", budget["always_loaded_default_growth"]))
        allowed = baseline + max_growth
        severity = "OK" if current <= allowed else "DRIFT"
        findings.append(Finding(
            domain,
            "context-always-loaded-growth",
            severity,
            f"{rel} chars={current} allowed={allowed}",
            [rel],
            "suppress" if severity == "OK" else "category-gated",
        ))

    workflow = REPO_ROOT / ".trellis" / "workflow.md"
    text = _read_text(workflow)
    pattern = re.compile(
        r"(?m)^\[workflow-state:([^\]]+)\]\s*$\n(.*?)^\[/workflow-state:\1\]\s*$",
        re.S,
    )
    limit = int(budget["breadcrumb_max_chars"])
    for match in pattern.finditer(text):
        name, body = match.group(1), match.group(2)
        size = len(body)
        severity = "OK" if size <= limit else "DRIFT"
        findings.append(Finding(
            domain,
            "context-breadcrumb-budget",
            severity,
            f"{name} chars={size} max={limit}",
            [workflow.relative_to(REPO_ROOT).as_posix()],
            "suppress" if severity == "OK" else "category-gated",
        ))
    return findings


def _yaml_scalar(text, key):
    match = re.search(r"^" + re.escape(key) + r":\s*(.*?)\s*$", text, re.M)
    if not match:
        return None
    return match.group(1).strip().strip('"\'')


def _is_reparse_point(path):
    try:
        attrs = getattr(path.lstat(), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _path_matches_host(path_value):
    is_windows_path = bool(re.match(r"^[A-Za-z]:[\\/]", path_value))
    return (os.name == "nt" and is_windows_path) or (os.name != "nt" and not is_windows_path)


def _load_assay_events(root):
    events = []
    event_dir = root / "events"
    if not event_dir.is_dir():
        return events
    for path in sorted(event_dir.glob("*.jsonl")):
        for line in _read_text(path).splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                events.append(value)
    return events


def scan_assay_health():
    findings, domain = [], "assay_health"
    root = REPO_ROOT / ".assay"
    manifest_path = root / "manifest.json"
    registry_path = root / "systems-registry.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [Finding(domain, "assay-manifest-invalid", "DRIFT", str(exc), [
            manifest_path.relative_to(REPO_ROOT).as_posix(),
            registry_path.relative_to(REPO_ROOT).as_posix(),
        ], "category-gated")]

    layout = manifest.get("layout", {})
    layout_ok = layout.get("mode") == "overlay" and layout.get("privacy") == "private-git"
    findings.append(Finding(
        domain, "assay-layout", "OK" if layout_ok else "DRIFT",
        f"mode={layout.get('mode')} privacy={layout.get('privacy')}",
        [manifest_path.relative_to(REPO_ROOT).as_posix()],
        "suppress" if layout_ok else "category-gated",
    ))

    systems = registry.get("systems", {})
    active = [value for value in systems.values() if isinstance(value, dict) and value.get("status") == "active"]
    if len(active) != 1:
        findings.append(Finding(domain, "assay-active-system", "DRIFT", f"active={len(active)}", [
            registry_path.relative_to(REPO_ROOT).as_posix()
        ], "category-gated"))
        active_system = None
    else:
        active_system = active[0]
        findings.append(Finding(domain, "assay-active-system", "OK", active_system.get("name", "active"), [
            registry_path.relative_to(REPO_ROOT).as_posix()
        ], "suppress"))

    if active_system:
        raw_path = str(active_system.get("path", ""))
        if not _path_matches_host(raw_path):
            findings.append(Finding(domain, "assay-link-not-applicable", "INFO", "external path belongs to another OS", [
                registry_path.relative_to(REPO_ROOT).as_posix()
            ], "suppress"))
        else:
            clone = Path(raw_path)
            clone_ok = clone.is_dir() and (clone / ".git").exists()
            findings.append(Finding(domain, "assay-clone-link", "OK" if clone_ok else "DRIFT", "clone present" if clone_ok else "clone missing", [raw_path], "suppress" if clone_ok else "category-gated"))
            if clone_ok:
                head = _run_git(["-C", str(clone), "rev-parse", "HEAD"])
                actual_ref = head.stdout.strip() if head.returncode == 0 else ""
                expected_ref = str(active_system.get("vcs_ref", ""))
                ref_ok = bool(actual_ref) and actual_ref == expected_ref
                findings.append(Finding(domain, "assay-clone-ref", "OK" if ref_ok else "DRIFT", "registered ref matches" if ref_ok else "registered ref differs", [raw_path], "suppress" if ref_ok else "accept-and-update"))
                launcher = clone / "skills" / "assay-builder" / "scripts" / "assay.mjs"
                dist = clone / "packages" / "assay-cli" / "dist" / "cli.js"
                for check_id, path in (("assay-skill-launcher", launcher), ("assay-cli-build", dist)):
                    ok = path.is_file()
                    findings.append(Finding(domain, check_id, "OK" if ok else "DRIFT", "present" if ok else "missing", [path.as_posix()], "suppress" if ok else "category-gated"))
                link = Path.home() / ".agents" / "skills" / "assay-builder"
                expected_target = (clone / "skills" / "assay-builder").resolve()
                link_ok = link.exists() and _is_reparse_point(link) and link.resolve() == expected_target
                findings.append(Finding(domain, "assay-skill-junction", "OK" if link_ok else "DRIFT", "junction valid" if link_ok else "junction missing or wrong target", [link.as_posix()], "suppress" if link_ok else "category-gated"))

    git_ok = (root / ".git").exists()
    findings.append(Finding(domain, "assay-private-git", "OK" if git_ok else "DRIFT", "independent git present" if git_ok else "independent git missing", [root.as_posix()], "suppress" if git_ok else "category-gated"))
    if git_ok:
        remote = _run_git(["-C", str(root), "remote"])
        remote_ok = remote.returncode == 0 and bool(remote.stdout.strip())
        findings.append(Finding(domain, "assay-private-remote", "OK" if remote_ok else "DRIFT", "remote present" if remote_ok else "remote missing", [root.as_posix()], "suppress" if remote_ok else "category-gated"))
        dirty = _run_git(["-C", str(root), "status", "--porcelain"])
        dirty_count = len([line for line in dirty.stdout.splitlines() if line.strip()]) if dirty.returncode == 0 else -1
        findings.append(Finding(domain, "assay-private-git-dirty", "OK" if dirty_count == 0 else "DRIFT", f"dirty_paths={dirty_count}", [root.as_posix()], "suppress" if dirty_count == 0 else "accept-and-update"))

    events = _load_assay_events(root)
    closed_iterations = {str(event.get("path", "")).replace("\\", "/") for event in events if event.get("event") == "iteration.closed"}
    for source_dir in sorted((root / "references").iterdir()) if (root / "references").is_dir() else []:
        source_file = source_dir / "source.yaml"
        if not source_file.is_file():
            continue
        source_text = _read_text(source_file)
        if _yaml_scalar(source_text, "status") != "active":
            continue
        latest = _yaml_scalar(source_text, "latest_observation")
        observation = source_dir / latest if latest else None
        observation_ok = bool(observation and observation.is_file())
        findings.append(Finding(domain, "assay-latest-observation", "OK" if observation_ok else "DRIFT", source_dir.name, [source_file.relative_to(REPO_ROOT).as_posix()], "suppress" if observation_ok else "category-gated"))
        if observation_ok:
            obs_text = _read_text(observation)
            analysis_path = _yaml_scalar(obs_text, "analysis_path")
            analysis_status = _yaml_scalar(obs_text, "analysis_status")
            analysis_exit = _yaml_scalar(obs_text, "analysis_exit")
            analysis_ok = analysis_status == "closed" and analysis_exit in {"adopt", "reject", "experiment", "adr"} and bool(analysis_path) and (REPO_ROOT / analysis_path).is_file()
            findings.append(Finding(domain, "assay-analysis-closed", "OK" if analysis_ok else "DRIFT", source_dir.name, [observation.relative_to(REPO_ROOT).as_posix()], "suppress" if analysis_ok else "category-gated"))

    iterations = root / "iterations"
    if iterations.is_dir():
        for iteration in sorted(path for path in iterations.iterdir() if path.is_dir()):
            rel = iteration.relative_to(REPO_ROOT).as_posix()
            closed = rel in closed_iterations
            findings.append(Finding(domain, "assay-iteration-closed", "OK" if closed else "DRIFT", iteration.name, [rel], "suppress" if closed else "category-gated"))

    knowledge = root / "knowledge"
    if knowledge.is_dir():
        for page in sorted(knowledge.rglob("*.md")):
            text = _read_text(page)
            refs = re.findall(r"^- from (?:analysis|iteration):\s*(.*?)\s*$", text, re.M)
            for ref in refs:
                clean = ref.strip().strip('"\'')
                ok = clean.lower() not in {"null", "none", ""} and (REPO_ROOT / clean).exists()
                findings.append(Finding(domain, "assay-knowledge-provenance", "OK" if ok else "DRIFT", page.name, [page.relative_to(REPO_ROOT).as_posix(), clean], "suppress" if ok else "category-gated"))
    return findings


def scan_promotion_gate():
    policy = _load_policy()
    findings, domain = [], "promotion_gate"
    for name, record in policy["promotions"].items():
        evidence_paths = [REPO_ROOT / rel for rel in record["evidence"]]
        missing = [path.relative_to(REPO_ROOT).as_posix() for path in evidence_paths if not path.is_file()]
        findings.append(Finding(
            domain,
            "promotion-evidence",
            "OK" if not missing else "DRIFT",
            name,
            missing or [path.relative_to(REPO_ROOT).as_posix() for path in evidence_paths],
            "suppress" if not missing else "category-gated",
        ))
        decision = record["decision"]
        if decision == "PASS":
            owner = REPO_ROOT / record["canonical_owner"]
            owner_ok = owner.is_dir() and (owner / "SKILL.md").is_file()
            findings.append(Finding(
                domain,
                "promotion-pass-owner-missing",
                "OK" if owner_ok else "DRIFT",
                name,
                [record["canonical_owner"]],
                "suppress" if owner_ok else "category-gated",
            ))
            if name == "evidence-research":
                required = set(policy["tool_boundaries"])
                delegates_ok = required.issubset(set(record["delegates"]))
                findings.append(Finding(
                    domain,
                    "promotion-tool-boundary",
                    "OK" if delegates_ok else "DRIFT",
                    name,
                    [hh._display_path(hh.POLICY_PATH)],
                    "suppress" if delegates_ok else "category-gated",
                ))
        else:
            for rel in record.get("forbidden_live_paths", []):
                path = REPO_ROOT / rel
                exists = path.exists()
                findings.append(Finding(
                    domain,
                    "promotion-forbidden-live-skill",
                    "DRIFT" if exists else "OK",
                    f"{name}: {rel}",
                    [rel],
                    "category-gated" if exists else "suppress",
                ))
    return findings
