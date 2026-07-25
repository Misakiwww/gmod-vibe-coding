#!/usr/bin/env python3
"""Harness health scanner: drift detection, reports, safe fixes (stdlib only)."""
from __future__ import annotations
import argparse, dataclasses, filecmp, hashlib, json, os, re, shutil, subprocess, sys
from datetime import datetime, timezone
from pathlib import Path
DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = DEFAULT_REPO_ROOT
REPORTS_DIR = REPO_ROOT / ".harness" / "reports"
POLICY_PATH = REPO_ROOT / ".harness" / "policy" / "health-policy.json"
BASELINE_PATH = REPO_ROOT / ".harness" / "baselines" / "health-baseline.json"
TEMPLATE_HASHES = REPO_ROOT / ".trellis" / ".template-hashes.json"
TASKS_DIR = REPO_ROOT / ".trellis" / "tasks"
VALID_TASK_STATUS = frozenset({"planning", "in_progress", "review", "completed"})
TYPO_BOOTSTRAP = REPO_ROOT / ".agents" / "skills" / "trellis-spec-bootstarp"
CORRECT_BOOTSTRAP = REPO_ROOT / ".agents" / "skills" / "trellis-spec-bootstrap"
ROOT_MISC_STALE = (REPO_ROOT / "Readme.txt", REPO_ROOT / "nul")
SKIP_WALK = frozenset({".git", "node_modules", ".worktrees", "archive", ".mindfs", ".omx"})
REPORT_FILES = {"task": "task.md", "files": "files.md", "spec_wiring": "spec-wiring.md", "references": "references.md", "trellis_update": "trellis-update.md", "knowledge_sync": "knowledge-sync.md", "tool_unification": "tool-unification.md", "root_hygiene": "root-hygiene.md", "skill_budget": "skill-budget.md", "context_budget": "context-budget.md", "assay_health": "assay-health.md", "promotion_gate": "promotion-gate.md", "wiki_coverage": "wiki-coverage.md", "platform_lifecycle": "platform-lifecycle.md"}

try:
    from harness_health_policy import (
        PolicyError,
        classify_instances,
        expand_finding_instances,
        load_json,
        policy_sha256,
        summarize_classification,
        validate_baseline,
        validate_policy,
    )
except ImportError:  # pragma: no cover - package import for unit tests
    from tools.harness_health_policy import (
        PolicyError,
        classify_instances,
        expand_finding_instances,
        load_json,
        policy_sha256,
        summarize_classification,
        validate_baseline,
        validate_policy,
    )
@dataclasses.dataclass
class Finding:
    domain: str; check_id: str; severity: str; detail: str; paths: list; fix_category: str
    def to_dict(self): return dataclasses.asdict(self)

def _run_git(args, cwd=None):
    return subprocess.run(["git", *args], capture_output=True, text=True, cwd=cwd or REPO_ROOT, timeout=120)
def _git_check_ignore(path):
    return _run_git(["check-ignore", "-q", path.relative_to(REPO_ROOT).as_posix()]).returncode == 0
def _read_text(path):
    try: return path.read_text(encoding="utf-8", errors="replace")
    except OSError: return ""


def _display_path(path):
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()
def _file_sha256(path):
    try:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""): h.update(chunk)
        return h.hexdigest()
    except OSError: return None
def _parse_frontmatter_name(path):
    m = re.search(r"^name:\s*(\S+)", _read_text(path), re.M)
    return m.group(1) if m else None
def _list_task_dirs():
    return sorted(p for p in TASKS_DIR.iterdir() if p.is_dir() and (p/"task.json").is_file()) if TASKS_DIR.is_dir() else []
def _load_task_status(task_dir):
    try: s = json.loads((task_dir/"task.json").read_text(encoding="utf-8")).get("status")
    except (OSError, json.JSONDecodeError): return None
    return s if s in VALID_TASK_STATUS else None
_TICK_PAT = re.compile('`([^`\n]+)`')
def _parse_change_list_paths(implement_md):
    text = _read_text(implement_md)
    m = re.search(r"^##\s*\d*\.?\s*改动清单.*$", text, re.M)
    if not m: return set()
    rest = text[m.end():]; nxt = re.search(r"^##\s", rest, re.M)
    body = rest[:nxt.start()] if nxt else rest
    out = set()
    for tok in _TICK_PAT.findall(body):
        tok = tok.strip().replace("\\", "/")
        while tok.startswith("./"): tok = tok[2:]
        if "/" in tok or tok.endswith((".lua",".py",".md",".json",".jsonl")): out.add(tok.lstrip("/"))
    return out
def _parse_budget_lines(implement_md):
    text = _read_text(implement_md)
    m = re.search(r"^##\s*\d*\.?\s*自报改动预算\s*$", text, re.M)
    if not m: return None
    rest = text[m.end():]; nxt = re.search(r"^##\s", rest, re.M); body = rest[:nxt.start()] if nxt else rest
    m2 = re.search(r"约\s*(\d+)\s*行", body)
    if m2: return int(m2.group(1))
    nums = re.findall(r"~?(\d+)\s*行", body); return sum(int(n) for n in nums) if nums else None
def _numstat_total_since(base):
    r = _run_git(["diff", "--numstat", base])
    if r.returncode != 0: return None
    t = 0
    for ln in r.stdout.splitlines():
        p = ln.split(chr(9))
        if len(p) < 3: continue
        for c in p[:2]:
            if c.isdigit(): t += int(c)
    return t
def _extract_yaml_list(yaml_text, key):
    lines = yaml_text.splitlines()
    out = []
    in_list = False
    for line in lines:
        if line.startswith(key + ":"):
            in_list = True
            continue
        if in_list:
            if line.startswith("  -") or line.startswith("    -"):
                out.append(line)
            elif line and not line[0].isspace():
                break
    return chr(10).join(out) + (chr(10) if out else "")

def _skill_dir_names():
    n = set()
    for root in (REPO_ROOT/".agents"/"skills", REPO_ROOT/".zcode"/"skills", REPO_ROOT/".claude"/"skills", REPO_ROOT/".cursor"/"skills"):
        if root.is_dir():
            n |= {x.name for x in root.iterdir() if x.is_dir() and (x/"SKILL.md").is_file()}
    return n

def _scanners():
    try:
        from . import harness_health_scans as s
    except ImportError:  # pragma: no cover - direct script invocation
        import harness_health_scans as s
    return {
        "task": s.scan_task_tree,
        "files": s.scan_files,
        "spec_wiring": s.scan_spec_wiring,
        "references": s.scan_references,
        "trellis_update": s.scan_trellis_update,
        "knowledge_sync": s.scan_knowledge_sync,
        "tool_unification": s.scan_tool_unification,
        "root_hygiene": s.scan_root_hygiene,
        "skill_budget": s.scan_skill_budget,
        "context_budget": s.scan_context_budget,
        "assay_health": s.scan_assay_health,
        "promotion_gate": s.scan_promotion_gate,
        "wiki_coverage": s.scan_wiki_coverage,
        "platform_lifecycle": s.scan_platform_lifecycle,
    }

def _report_sections(items):
    order = ("new_regression", "baseline_debt", "resolved", "current_ok")
    labels = {
        "new_regression": "New regressions",
        "baseline_debt": "Baseline debt",
        "resolved": "Resolved",
        "current_ok": "Current OK / INFO",
    }
    body = []
    for classification in order:
        selected = [item for item in items if item.get("classification") == classification]
        body.extend(["## " + labels[classification], ""])
        if not selected:
            body.extend(["None.", ""])
            continue
        for item in selected:
            detail = " ".join(str(item.get("detail", "")).splitlines()).strip()
            heading = "### [%s] %s" % (
                item.get("severity", "INFO"), item.get("check_id", "unknown")
            )
            if detail:
                heading += " — " + detail
            body.append(heading)
            if item.get("path"):
                body.append("- path: " + str(item["path"]))
            body.append("- classification: " + classification)
            body.append("- fix: " + str(item.get("fix_category", "suppress")))
            body.append("")
    return body


def _render_report_lines(lines):
    """Render Markdown with exactly one trailing newline."""
    return "\n".join(lines).rstrip() + "\n"


def write_reports(all_findings, classified_findings=None, baseline=None, selected_domains=None):
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    classified_findings = classified_findings or []
    by = {k: [] for k in REPORT_FILES}
    for item in classified_findings:
        if item.get("domain") in by:
            by[item["domain"]].append(item)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    domains_to_write = list(REPORT_FILES) if selected_domains is None else list(selected_domains)
    if selected_domains is None:
        lines = [
            "# Harness Health Report — " + now,
            "",
            "| 域 | Current | Baseline debt | New regressions | Resolved | 详情 |",
            "|---|---:|---:|---:|---:|---|",
        ]
        for dom, fn in REPORT_FILES.items():
            current = [x for x in by[dom] if x.get("classification") != "resolved"]
            debt = [x for x in by[dom] if x.get("classification") == "baseline_debt"]
            regressions = [x for x in by[dom] if x.get("classification") == "new_regression"]
            resolved = [x for x in by[dom] if x.get("classification") == "resolved"]
            lines.append("| %s | %s | %s | %s | %s | [%s](%s) |" % (
                dom, len(current), len(debt), len(regressions), len(resolved), fn, fn
            ))
        lines.append("")
        if baseline:
            lines.append("Baseline: `%s` captured `%s` from `%s`." % (
                _display_path(BASELINE_PATH),
                baseline.get("captured_at", "unknown"),
                baseline.get("source_commit", "unknown"),
            ))
            lines.append("")
        lines.append("Generated by: harness_health.py --check")
        (REPORTS_DIR / "index.md").write_text(_render_report_lines(lines), encoding="utf-8")
    for dom in domains_to_write:
        fn = REPORT_FILES[dom]
        body = ["# %s Report" % dom, ""] + _report_sections(by[dom])
        (REPORTS_DIR / fn).write_text(_render_report_lines(body), encoding="utf-8")


def run_scan(domain):
    reg = _scanners()
    findings, err = [], 0
    dom = (domain or "").strip().replace("-", "_") or None

    def call(fn):
        nonlocal err
        try:
            findings.extend(fn())
        except Exception as e:
            err = 2
            findings.append(Finding("scan", "scan-error", "DRIFT", str(e), [], "category-gated"))

    if dom:
        if dom not in reg:
            print("ERROR: unknown domain", file=sys.stderr)
            return [], 2
        call(reg[dom])
    else:
        for fn in reg.values():
            call(fn)
    return findings, err


def exit_code_for(classified_findings, scan_error):
    if scan_error:
        return 2
    if any(item.get("classification") == "new_regression" for item in classified_findings):
        return 1
    return 0


def _load_policy():
    return validate_policy(load_json(POLICY_PATH, "health policy"))


def _load_baseline(policy):
    baseline = validate_baseline(load_json(BASELINE_PATH, "health baseline"))
    expected = policy_sha256(policy)
    if baseline.get("policy_sha256") != expected:
        raise PolicyError("health baseline policy_sha256 does not match current policy")
    return baseline


def _overlay_inventory():
    result = {}
    for platform in ("claude", "zcode"):
        path = REPO_ROOT / ".harness" / "overlays" / platform / "manifest.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            result[platform] = []
            continue
        result[platform] = sorted(
            entry.get("path") for entry in data.get("overrides", [])
            if isinstance(entry, dict) and isinstance(entry.get("path"), str)
        )
    return result


def _skill_inventory():
    roots = {
        "shared": REPO_ROOT / ".harness" / "shared" / "skills",
        "agents": REPO_ROOT / ".agents" / "skills",
        "claude": REPO_ROOT / ".claude" / "skills",
        "zcode": REPO_ROOT / ".zcode" / "skills",
        "cursor": REPO_ROOT / ".cursor" / "skills",
    }
    return {
        name: sorted(
            child.name for child in root.iterdir()
            if child.is_dir() and (child / "SKILL.md").is_file()
        ) if root.is_dir() else []
        for name, root in roots.items()
    }


def _context_inventory():
    result = {}
    for rel in ("AGENTS.md", "CLAUDE.md", ".trellis/workflow.md"):
        path = REPO_ROOT / rel
        text_value = _read_text(path)
        result[rel] = {
            "chars": len(text_value),
            "sha256": hashlib.sha256(text_value.encode("utf-8")).hexdigest(),
        }
    return result


def build_baseline_candidate(policy, findings):
    head = _run_git(["rev-parse", "HEAD"])
    source_commit = head.stdout.strip() if head.returncode == 0 else "unknown"
    instances = expand_finding_instances(findings)
    stored = [
        {key: item.get(key) for key in (
            "key", "domain", "check_id", "severity", "severity_rank",
            "fix_category", "path",
        )}
        for item in instances
    ]
    skills = _skill_inventory()
    return {
        "schema_version": 1,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "source_commit": source_commit,
        "policy_sha256": policy_sha256(policy),
        "generator": "harness_health.py",
        "inventory": {
            "canonical_skills": skills.get("shared", []),
            "logical_skills_by_surface": skills,
            "overlay_keys": _overlay_inventory(),
            "always_loaded_context": _context_inventory(),
        },
        "finding_instances": stored,
    }


def _dirs_tree_equal(dir1, dir2):
    dcmp = filecmp.dircmp(str(dir1), str(dir2))
    if dcmp.left_only or dcmp.right_only or dcmp.funny_files:
        return False
    _, mismatch, errors = filecmp.cmpfiles(str(dir1), str(dir2), dcmp.common_files, shallow=False)
    if mismatch or errors:
        return False
    for sub in dcmp.common_dirs:
        if not _dirs_tree_equal(dir1 / sub, dir2 / sub):
            return False
    return True


def apply_safe_fixes():
    actions = []
    for misc in ROOT_MISC_STALE:
        try:
            if misc.exists() or misc.name.lower() == "nul":
                os.remove(str(misc))
                actions.append("delete " + misc.name)
        except OSError:
            pass
    if TYPO_BOOTSTRAP.is_dir():
        if CORRECT_BOOTSTRAP.is_dir():
            shutil.rmtree(TYPO_BOOTSTRAP)
            actions.append("remove trellis-spec-bootstarp (correct dir exists)")
        else:
            actions.append("skip typo dir — correct dir missing, needs review")
    return actions


def read_report(name):
    path = REPORTS_DIR / ("index.md" if name in ("index", "index.md") else (name if name.endswith(".md") else name + ".md"))
    if not path.is_file():
        print("ERROR: report not found", path, file=sys.stderr)
        return 2
    print(_read_text(path))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--domain")
    ap.add_argument("--fix", action="store_true")
    ap.add_argument("--safe", action="store_true")
    ap.add_argument("--read-report")
    ap.add_argument("--emit-baseline", action="store_true")
    args = ap.parse_args()
    if args.read_report:
        return read_report(args.read_report)
    if args.fix and not args.safe:
        print("ERROR: --fix requires --safe", file=sys.stderr)
        return 2
    if args.fix and args.safe:
        ac = apply_safe_fixes()
        print("nothing to fix — safe whitelist had no targets." if not ac else "safe fixes:\n" + "\n".join(ac))
        return 0
    if args.emit_baseline:
        if args.domain or args.check or args.json or args.fix or args.read_report:
            print("ERROR: --emit-baseline must be used alone", file=sys.stderr)
            return 2
        try:
            policy = _load_policy()
        except PolicyError as exc:
            print("ERROR:", exc, file=sys.stderr)
            return 2
        findings, err = run_scan(None)
        if err:
            return 2
        print(json.dumps(build_baseline_candidate(policy, findings), ensure_ascii=False, indent=2))
        return 0
    if not (args.check or args.json or args.domain):
        args.check = True
    findings, err = run_scan(args.domain)
    try:
        policy = _load_policy()
        baseline = _load_baseline(policy)
        instances = expand_finding_instances(findings)
        baseline_instances = baseline.get("finding_instances", [])
        selected_domain = (args.domain or "").strip().replace("-", "_") or None
        if selected_domain:
            baseline_instances = [
                item for item in baseline_instances if item.get("domain") == selected_domain
            ]
        classified = classify_instances(
            instances,
            baseline_instances,
            policy.get("always_gate_check_ids", []),
        )
    except PolicyError as exc:
        print("ERROR:", exc, file=sys.stderr)
        return 2
    write_reports(
        findings,
        classified,
        baseline,
        selected_domains=[selected_domain] if selected_domain else None,
    )
    code = exit_code_for(classified, err)
    summary = summarize_classification(classified)
    summary["exit_code"] = code
    if args.json:
        print(json.dumps({
            "raw_findings": [f.to_dict() for f in findings],
            "classified_findings": classified,
            "summary": summary,
            "baseline": {
                "path": _display_path(BASELINE_PATH),
                "captured_at": baseline.get("captured_at"),
                "source_commit": baseline.get("source_commit"),
                "policy_sha256": baseline.get("policy_sha256"),
            },
            "exit": code,
        }, ensure_ascii=False, indent=2))
    else:
        d = sum(1 for f in findings if f.severity == "DRIFT")
        s = sum(1 for f in findings if f.severity == "STALE")
        print("harness_health: %s findings (%s DRIFT, %s STALE)" % (len(findings), d, s))
        print("classification: %s baseline debt, %s new regressions, %s resolved" % (
            summary["baseline_debt"], summary["new_regression"], summary["resolved"]
        ))
        print("reports:", REPORTS_DIR / "index.md")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
