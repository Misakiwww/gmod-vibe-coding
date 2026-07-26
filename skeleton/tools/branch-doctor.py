#!/usr/bin/env python3
"""branch-doctor - project branch hygiene reporter.

Reads remote branches via `git ls-remote` + `gh pr list`, classifies them by
prefix per `.trellis/spec/guides/branch-naming.md`, and emits a self-contained
markdown report with copy-paste delete / rename commands.

The tool is READ-ONLY: it never invokes `git push --delete`, `git push --force`,
or `git branch -m`. Every cleanup action is a manual copy-paste step.

Usage:
    python tools/branch-doctor.py
    python tools/branch-doctor.py --output tools/reports/branch-doctor-2026-05-16.md
    python tools/branch-doctor.py --remote origin --base main
    python tools/branch-doctor.py --no-render    # only .md + .mmd, skip SVG/PNG

By default, four artifacts are produced (same basename, different extensions):
    branch-doctor-YYYY-MM-DD.md   (markdown report)
    branch-doctor-YYYY-MM-DD.mmd  (mermaid source)
    branch-doctor-YYYY-MM-DD.svg  (vector render via npx mmdc)
    branch-doctor-YYYY-MM-DD.png  (raster render via npx mmdc, --scale 4)

When `npx` is unavailable the SVG/PNG are skipped and a stderr notice is printed
(the tool still exits 0).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Prefix taxonomy (mirrors .trellis/spec/guides/branch-naming.md)
# ---------------------------------------------------------------------------

CORE_DELETE_ON_MERGE = {"feat", "fix", "chore", "addon", "map"}
PERMANENT = {"backup", "release"}
SPECIAL = {"autopull", "claude", "prep"}

AUTOPULL_DAYS = 7
STALE_DAYS = 30
EXPIRED_DAYS = 90
PREP_STALE_DAYS = 60


# ---------------------------------------------------------------------------
# Shell helpers
# ---------------------------------------------------------------------------

def run(cmd: list[str], check: bool = True) -> str:
    """Run a command, return stdout (text). Raises on non-zero unless check=False."""
    result = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"Command failed: {' '.join(cmd)}\nstderr: {result.stderr.strip()}"
        )
    return result.stdout


def shell_quote(name: str) -> str:
    """POSIX-safe quoting for branch names (handles Chinese / digits / dots)."""
    if re.fullmatch(r"[A-Za-z0-9_\-./]+", name):
        return name
    return shlex.quote(name)


# ---------------------------------------------------------------------------
# Branch data collection
# ---------------------------------------------------------------------------

class Branch:
    __slots__ = (
        "name", "sha", "prefix", "age_days", "last_commit_date",
        "ahead", "behind", "merge_kind", "cherry_plus", "cherry_minus",
        "has_open_pr", "pr_number", "pr_url",
        "verdict", "reason", "impact",
    )

    def __init__(self, name: str, sha: str) -> None:
        self.name = name
        self.sha = sha
        self.prefix = self._compute_prefix(name)
        self.age_days: int = -1
        self.last_commit_date: str = ""
        self.ahead: int = -1
        self.behind: int = -1
        # merge_kind: strict | squash_residual | partial | unmerged | unrelated_history
        # - strict: ahead == 0 (FF / merge-commit)
        # - squash_residual: ahead > 0, +=0, ->0 (all patch-equivalent via squash/rebase/cherry)
        # - partial: ahead > 0, +>0, ->0 (some commits merged via patch, some not)
        # - unmerged: ahead > 0, -=0 with common ancestor (truly diverged from base)
        # - unrelated_history: no common ancestor with base (git merge-base returns empty)
        self.merge_kind: str = "unmerged"
        self.cherry_plus: int = 0
        self.cherry_minus: int = 0
        self.has_open_pr: bool = False
        self.pr_number: Optional[int] = None
        self.pr_url: str = ""
        self.verdict: str = "keep"  # keep|deletable|stale|expired|violation|rename|permanent
        self.reason: str = ""
        self.impact: str = ""

    @property
    def merged(self) -> bool:
        """Backwards-compatible boolean: True if branch contents are in base.

        Covers both classic FF/merge-commit (strict) and squash/rebase/cherry
        residuals (squash_residual). Callers that only care 'is it in main?'
        can keep using this property unchanged."""
        return self.merge_kind in {"strict", "squash_residual"}

    @staticmethod
    def _compute_prefix(name: str) -> str:
        if "/" not in name:
            return ""  # bare name → violation
        return name.split("/", 1)[0]


def list_remote_branches(remote: str) -> list[Branch]:
    out = run(["git", "ls-remote", "--heads", remote])
    branches: list[Branch] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        sha, ref = line.split("\t", 1)
        name = ref.removeprefix("refs/heads/")
        branches.append(Branch(name, sha))
    return branches


def enrich_branch(b: Branch, remote: str, base: str, skip_pr: bool = False) -> None:
    base_ref = f"{remote}/{base}"
    # Last commit date (committer date, ISO)
    try:
        iso = run(["git", "log", "-1", "--format=%cI", b.sha]).strip()
        # Store YYYY-MM-DD only (first 10 chars of ISO string)
        b.last_commit_date = iso[:10] if iso else ""
        if iso:
            # Python 3.9 fromisoformat doesn't accept 'Z' suffix
            iso_norm = iso.replace("Z", "+00:00") if iso.endswith("Z") else iso
            commit_dt = dt.datetime.fromisoformat(iso_norm)
            now = dt.datetime.now(commit_dt.tzinfo)
            b.age_days = (now - commit_dt).days
    except Exception:
        b.age_days = -1

    # ahead / behind vs base
    try:
        rl = run(["git", "rev-list", "--left-right", "--count",
                  f"{b.sha}...{base_ref}"]).strip()
        if rl:
            ahead_str, behind_str = rl.split()
            b.ahead = int(ahead_str)
            b.behind = int(behind_str)
    except Exception:
        pass

    # Unrelated-history check (must precede git cherry which needs common ancestor).
    # git merge-base returns empty + exit 1 when no common ancestor exists.
    try:
        mb = run(["git", "merge-base", base_ref, b.sha], check=False).strip()
        if not mb:
            b.merge_kind = "unrelated_history"
    except Exception:
        pass

    # patch-id equivalence detection (catches squash / rebase / cherry residuals).
    # `git cherry` compares patch-ids between branch and base, classifying each
    # commit as `+` (not yet in base) or `-` (patch-equivalent in base via
    # squash-merge / rebase-and-merge / cherry-pick). Run regardless of
    # --skip-pr because this is local-only and has no GitHub dependency.
    if b.merge_kind == "unrelated_history":
        pass  # cherry meaningless without common ancestor; leave plus/minus = 0
    elif b.ahead == 0:
        b.merge_kind = "strict"
    else:
        try:
            out = run(["git", "cherry", base_ref, b.sha], check=False)
            plus = sum(1 for l in out.splitlines() if l.startswith("+"))
            minus = sum(1 for l in out.splitlines() if l.startswith("-"))
            b.cherry_plus = plus
            b.cherry_minus = minus
            if plus == 0 and minus > 0:
                b.merge_kind = "squash_residual"
            elif plus > 0 and minus > 0:
                b.merge_kind = "partial"
            else:
                b.merge_kind = "unmerged"
        except Exception:
            b.merge_kind = "unmerged"

    # Open PR check via gh
    if skip_pr:
        return
    try:
        out = run([
            "gh", "pr", "list", "--head", b.name,
            "--state", "open", "--json", "number,url"
        ], check=False)
        if out.strip():
            data = json.loads(out)
            if isinstance(data, list) and data:
                b.has_open_pr = True
                b.pr_number = data[0].get("number")
                b.pr_url = data[0].get("url", "")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Classification (mirrors spec pseudo-code)
# ---------------------------------------------------------------------------

def classify(b: Branch, base: str) -> None:
    if b.name == base:
        b.verdict = "keep"
        b.reason = "base branch"
        b.impact = "[安全]"
        return

    if b.prefix in PERMANENT:
        b.verdict = "permanent"
        b.reason = f"{b.prefix}/* 永久保留"
        b.impact = "[安全]"
        return

    if b.prefix == "claude":
        b.verdict = "violation"
        b.reason = "claude/* 仅本地，不应推远程"
        b.impact = "[违规·建议立删]"
        return

    # Unrelated history: no common ancestor with base → can never auto-merge.
    # Applies regardless of prefix (except claude/* which is caught above as violation,
    # and except permanent/base branches already handled).
    if b.merge_kind == "unrelated_history":
        b.verdict = "unrelated"
        b.reason = (f"与 {base} 无共同祖先（独立历史线），无法 fast-forward/merge；"
                    f"建议 cherry-pick 有用 commit 后 git push --delete")
        b.impact = "[需人工抉择]"
        return

    if b.prefix == "":
        b.verdict = "rename"
        b.reason = "裸名分支，无前缀；建议归入对应前缀大类"
        b.impact = _impact_for_rename(b)
        return

    if b.prefix == "autopull":
        if b.age_days > AUTOPULL_DAYS:
            b.verdict = "deletable"
            b.reason = f"autopull/* 机器人分支，{b.age_days}d 未活动 (>{AUTOPULL_DAYS}d)"
            b.impact = "[已合并·零风险]" if b.merged else "[超期·建议联系作者]"
        else:
            b.verdict = "keep"
            b.reason = f"autopull/* 近期 ({b.age_days}d) 活动"
            b.impact = "[安全]"
        return

    if b.prefix == "prep":
        if b.has_open_pr:
            b.verdict = "keep"
            b.reason = f"prep/* 有 open PR #{b.pr_number}"
            b.impact = "[需通知]"
        elif b.age_days > PREP_STALE_DAYS:
            b.verdict = "stale"
            b.reason = f"prep/* {b.age_days}d 未活动 (>{PREP_STALE_DAYS}d)，建议作者归档"
            b.impact = "[需通知]"
        else:
            b.verdict = "keep"
            b.reason = f"prep/* 活跃集成准备分支 ({b.age_days}d)"
            b.impact = "[安全]"
        return

    if b.prefix in CORE_DELETE_ON_MERGE:
        if b.has_open_pr:
            b.verdict = "keep"
            b.reason = f"有 open PR #{b.pr_number}"
            b.impact = "[需通知]"
            return
        if b.merge_kind == "squash_residual":
            b.verdict = "deletable"
            b.reason = (
                f"全部 {b.cherry_minus} 个 commit 已 patch-equiv 进 {base}"
                f"（squash/rebase/cherry 残留），可安全删除"
            )
            b.impact = "[已合并·零风险]"
            return
        if b.merge_kind == "partial":
            b.verdict = "stale"
            b.reason = (
                f"部分合并：{b.cherry_minus} 已进 {base} / "
                f"{b.cherry_plus} 未合并；请 rebase 或重新规划"
            )
            b.impact = "[需通知]"
            return
        if b.merged:
            b.verdict = "deletable"
            b.reason = f"已合并入 {base} (ahead=0)"
            b.impact = "[已合并·零风险]"
            return
        if b.age_days > EXPIRED_DAYS:
            b.verdict = "expired"
            b.reason = f"{b.age_days}d 未活动且未合并 (ahead={b.ahead})"
            b.impact = "[超期·建议联系作者]"
            return
        if b.age_days > STALE_DAYS:
            b.verdict = "stale"
            b.reason = f"{b.age_days}d 未活动 (>{STALE_DAYS}d, ahead={b.ahead})"
            b.impact = "[需通知]"
            return
        b.verdict = "keep"
        b.reason = f"活跃分支 ({b.age_days}d, ahead={b.ahead})"
        b.impact = "[安全]"
        return

    # Unknown prefix → violation
    b.verdict = "rename"
    b.reason = f"未知前缀 {b.prefix}/*，不在 11 前缀清单内"
    b.impact = _impact_for_rename(b)


def _impact_for_rename(b: Branch) -> str:
    if b.ahead <= 0 and b.age_days > STALE_DAYS:
        return "[安全]"
    if b.age_days >= 0 and b.age_days <= STALE_DAYS:
        return "[需通知]"
    return "[需通知]"


def suggest_rename(b: Branch) -> str:
    """Heuristic: map bare/unknown names to a sensible target prefix."""
    name = b.name
    low = name.lower()
    if re.match(r"^\d+(\.\d+)+", name):
        return f"release/{name}"
    if "main" in low and name != "main":
        return f"backup/{name}"
    if low in {"release-snapshot", "map-tool-update"}:
        return f"release/{name}"
    if b.prefix == "misc":
        return f"chore/{name.split('/', 1)[1]}"
    return f"chore/{name.replace('/', '-')}"


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------

VERDICT_LABEL = {
    "keep": "保留",
    "deletable": "可删",
    "stale": "待确认",
    "expired": "过期",
    "violation": "违规",
    "rename": "重命名",
    "permanent": "永久",
    "unrelated": "历史断裂",
}


def render_report(branches: list[Branch], remote: str, base: str, today: dt.date) -> str:
    lines: list[str] = []
    # 1. Header / overview
    lines.append(f"# Branch Doctor Report — {today.isoformat()}")
    lines.append("")
    lines.append(f"- 仓库远程: `{remote}` · 基准分支: `{base}`")
    lines.append(f"- 远程分支总数: **{len(branches)}**")
    lines.append("- 规范来源: [`.trellis/spec/guides/branch-naming.md`](../../.trellis/spec/guides/branch-naming.md)")
    lines.append("")
    lines.append("## 1. 概览")
    # by prefix
    prefix_counts: dict[str, int] = {}
    verdict_counts: dict[str, int] = {}
    for b in branches:
        key = b.prefix or "(bare)"
        prefix_counts[key] = prefix_counts.get(key, 0) + 1
        verdict_counts[b.verdict] = verdict_counts.get(b.verdict, 0) + 1
    lines.append("### 按前缀统计")
    lines.append("")
    lines.append("| 前缀 | 数量 |")
    lines.append("|---|---:|")
    for k in sorted(prefix_counts):
        lines.append(f"| `{k}` | {prefix_counts[k]} |")
    lines.append("")
    lines.append("### 按处置建议统计")
    lines.append("")
    lines.append("| 处置 | 数量 |")
    lines.append("|---|---:|")
    for k in sorted(verdict_counts):
        lines.append(f"| {VERDICT_LABEL.get(k, k)} | {verdict_counts[k]} |")
    lines.append("")

    # 2. Detail table
    lines.append("## 2. 明细表")
    lines.append("")
    lines.append("| 分支 | 前缀 | age (d) | last commit (UTC) | ahead | +/- | merged | open PR | 处置 | 原因 |")
    lines.append("|---|---|---:|---|---:|---:|:-:|:-:|---|---|")
    # merged column is now 5-state:
    #   ✓ = strict (ahead=0, FF/merge-commit)
    #   ≈ = squash_residual (all commits patch-equivalent in base)
    #   ~ = partial (some commits patch-equivalent, some not)
    #   ⚠ = unrelated_history (no common ancestor with base)
    #   "" = unmerged (truly diverged)
    merged_glyph = {
        "strict": "✓",
        "squash_residual": "≈",
        "partial": "~",
        "unrelated_history": "⚠",
        "unmerged": "",
    }
    for b in sorted(branches, key=lambda x: (x.prefix, x.name)):
        age = b.age_days if b.age_days >= 0 else "?"
        ahead = b.ahead if b.ahead >= 0 else "?"
        # +/- column: '—' when merge_kind=strict (cherry not run/meaningful)
        if b.merge_kind == "strict":
            cherry = "—"
        else:
            cherry = f"+{b.cherry_plus}/-{b.cherry_minus}"
        merged = merged_glyph.get(b.merge_kind, "")
        pr = f"#{b.pr_number}" if b.has_open_pr else ""
        last_date = b.last_commit_date or "?"
        lines.append(
            f"| `{b.name}` | `{b.prefix or '(bare)'}` | {age} | {last_date} | {ahead} | "
            f"{cherry} | {merged} | {pr} | {VERDICT_LABEL.get(b.verdict, b.verdict)} | {b.reason} |"
        )
    lines.append("")

    # 3. 🟢 deletable (merged)
    deletable = [b for b in branches if b.verdict == "deletable"]
    lines.append("## 3. 🟢 可立即删除（已合并 / 短命机器人分支）")
    lines.append("")
    if not deletable:
        lines.append("_无候选。_")
    else:
        lines.append("```bash")
        lines.append("# ===== 🟢 可立即删除 =====")
        for b in deletable:
            lines.append(f"# {b.impact} {b.name} — {b.reason}")
            lines.append(f"git push origin --delete {shell_quote(b.name)}")
        lines.append("```")
    lines.append("")

    # 4. 🟡 stale
    stale = [b for b in branches if b.verdict == "stale"]
    lines.append("## 4. 🟡 待人工确认（30–90 天未合并 / 长期 prep）")
    lines.append("")
    if not stale:
        lines.append("_无候选。_")
    else:
        lines.append("```bash")
        lines.append("# ===== 🟡 待人工确认（复制前请联系作者！） =====")
        for b in stale:
            lines.append(f"# {b.impact} {b.name} — {b.reason}")
            lines.append(f"# git push origin --delete {shell_quote(b.name)}   # 取消注释执行")
        lines.append("```")
    lines.append("")

    # 5. 🚧 unrelated history
    unrelated = [b for b in branches if b.verdict == "unrelated"]
    lines.append("## 5. 🚧 历史断裂分支（无共同祖先，需人工抉择）")
    lines.append("")
    if not unrelated:
        lines.append("_无候选。_")
    else:
        lines.append("```bash")
        lines.append("# ===== 🚧 历史断裂分支（无共同祖先；建议 cherry-pick 有用 commit 后删除） =====")
        for b in unrelated:
            lines.append(f"# {b.impact} {b.name} — {b.reason}")
            lines.append(f"# 检查可 cherry-pick 的 commit: git log --oneline {b.sha} | head -20")
            lines.append(f"# 确认无价值后删除:")
            lines.append(f"git push origin --delete {shell_quote(b.name)}")
        lines.append("```")
    lines.append("")

    # 6. 🔴 expired
    expired = [b for b in branches if b.verdict == "expired"]
    lines.append("## 6. 🔴 过期警告（90+ 天未合并）")
    lines.append("")
    if not expired:
        lines.append("_无候选。_")
    else:
        lines.append("```bash")
        lines.append("# ===== 🔴 过期分支（强烈建议联系作者后删除） =====")
        for b in expired:
            lines.append(f"# {b.impact} {b.name} — {b.reason}")
            lines.append(f"# git push origin --delete {shell_quote(b.name)}   # 取消注释执行")
        lines.append("```")
    lines.append("")

    # 7. ❌ violations / renames
    violations = [b for b in branches if b.verdict in {"violation", "rename"}]
    lines.append("## 7. ❌ 命名违规 / 建议重命名")
    lines.append("")
    if not violations:
        lines.append("_无候选。_")
    else:
        lines.append("```bash")
        lines.append("# ===== ❌ 命名违规 / 重命名建议 =====")
        for b in violations:
            target = suggest_rename(b)
            lines.append(f"# {b.impact} {b.name} → {target}")
            lines.append(f"#   原因: {b.reason}")
            if b.verdict == "violation":
                lines.append(
                    f"# 建议直接删除（claude/* 不应推远程）："
                )
                lines.append(f"# git push origin --delete {shell_quote(b.name)}")
            else:
                old_q = shell_quote(b.name)
                new_q = shell_quote(target)
                lines.append(
                    f"# git push origin :{old_q} && "
                    f"git push origin {b.sha}:refs/heads/{new_q}"
                )
                lines.append(
                    f"# 协作者操作: git fetch && git branch -m {old_q} {new_q} && "
                    f"git push -u origin {new_q}"
                )
        lines.append("```")
    lines.append("")

    # 8. Appendix
    lines.append("## 8. 附录")
    lines.append("")
    lines.append("### 判定逻辑摘要")
    lines.append("")
    lines.append("```text")
    lines.append("# merge_kind 五态：strict / squash_residual / partial / unmerged / unrelated_history")
    lines.append("for branch in remote_branches:")
    lines.append("  if prefix in {backup, release}: skip (permanent)")
    lines.append("  if prefix == claude/*: violation (should not be on remote)")
    lines.append("  if merge_kind == unrelated_history: unrelated (cherry-pick advised, do not auto-age)")
    lines.append(f"  if prefix == autopull/* and age > {AUTOPULL_DAYS}d: deletable")
    lines.append("  if prefix in {feat,fix,chore,addon,map}:")
    lines.append("    if has_open_pr: keep")
    lines.append("    elif merge_kind == squash_residual: deletable (patch-equiv residual)")
    lines.append("    elif merge_kind == partial: stale (partial cherry residual)")
    lines.append("    elif ahead == 0: deletable (merged via FF/merge-commit)")
    lines.append(f"    elif age > {EXPIRED_DAYS}d: expired")
    lines.append(f"    elif age > {STALE_DAYS}d: stale")
    lines.append("  if prefix == prep/*:")
    lines.append(f"    if age > {PREP_STALE_DAYS}d: stale")
    lines.append("  if no prefix or unknown prefix: rename suggestion")
    lines.append("```")
    lines.append("")
    lines.append("### 协作者影响速查表")
    lines.append("")
    lines.append("| 标签 | 含义 |")
    lines.append("|---|---|")
    lines.append("| `[安全]` | 无未合并改动 / 无近期活动，删/改无害 |")
    lines.append("| `[需通知]` | 30 天内有活动 / 单作者持有，建议 @ 作者后操作 |")
    lines.append("| `[需协调]` | 多人 worktree 引用，必须协调后操作 |")
    lines.append("| `[已合并·零风险]` | ahead=0 且无 open PR，删之无害 |")
    lines.append("| `[超期·建议联系作者]` | 90+ 天未推进，先沟通再删 |")
    lines.append("| `[违规·建议立删]` | `claude/*` 等不该上远程的前缀 |")
    lines.append("| `[需人工抉择]` | 与 base 无共同祖先（独立历史线），需 cherry-pick 后删除 |")
    lines.append("")
    lines.append("### 安全声明")
    lines.append("")
    lines.append("> 本报告由 `tools/branch-doctor.py` **只读**生成。")
    lines.append("> 工具绝不执行 `git push --delete` / `git push --force` / `git branch -m`。")
    lines.append("> 所有命令需人工复制后手动执行。")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Mermaid rendering
# ---------------------------------------------------------------------------

MMD_CLASSDEF = [
    "classDef header fill:#2d3748,stroke:#1a202c,color:#fff,stroke-width:2px,font-weight:bold",
    "classDef green fill:#c6f6d5,stroke:#2f855a,color:#22543d,stroke-width:2px",
    "classDef red fill:#fed7d7,stroke:#c53030,color:#742a2a,stroke-width:2px",
    "classDef yellow fill:#fefcbf,stroke:#b7791f,color:#744210,stroke-width:2px",
    "classDef yellowSub fill:#fef3c7,stroke:#d69e2e,color:#744210,stroke-width:1px,font-style:italic",
    "classDef yellowNote fill:#fffbeb,stroke:#d69e2e,color:#744210,stroke-dasharray:5 3",
    "classDef keep fill:#bee3f8,stroke:#2c5282,color:#1a365d,stroke-width:2px",
    "classDef keepSub fill:#edf2f7,stroke:#a0aec0,color:#4a5568,stroke-width:1px,font-style:italic",
    "classDef safety fill:#e9d8fd,stroke:#6b46c1,color:#322659,stroke-width:1px,stroke-dasharray:3 3",
]


def _esc(text: str) -> str:
    """Escape a piece of text for use inside a mermaid double-quoted label.
    We only escape `&` and `"`; `<>` are safe because branch names never contain
    them and our `<br/>` line breaks are injected after escaping."""
    return text.replace("&", "&amp;").replace('"', "&quot;")


def _label(*lines: str) -> str:
    """Join label lines with mermaid `<br/>` after per-line escaping."""
    return "<br/>".join(_esc(l) for l in lines)


def _nid(letter: str, b: Branch) -> str:
    """Stable identifier-safe node ID from verdict letter + sha prefix."""
    return f"{letter}_{b.sha[:7]}"


def render_mermaid(branches: list[Branch], remote: str, today: dt.date) -> str:
    """Produce the .mmd source for the branch-doctor flowchart.

    Replicates the 4-group structure of tools/reports/branch-doctor-2026-05-16.mmd
    (🟢 deletable / ❌ violation / 🟡 rename / ✅ keep) and conditionally adds
    🟠 stale, 🔴 expired, and 🚧 unrelated_history groups when non-empty.
    """
    deletable = [b for b in branches if b.verdict == "deletable"]
    violation = [b for b in branches if b.verdict == "violation"]
    rename    = [b for b in branches if b.verdict == "rename"]
    keep      = [b for b in branches if b.verdict in {"keep", "permanent"}]
    stale     = [b for b in branches if b.verdict == "stale"]
    expired   = [b for b in branches if b.verdict == "expired"]
    unrelated = [b for b in branches if b.verdict == "unrelated"]

    L: list[str] = []
    L.append("---")
    L.append(f"title: Branch Doctor — {today.isoformat()} 清理清单")
    L.append("---")
    L.append("flowchart TB")
    L.append(f"    Root([📊 远程分支 {len(branches)} 个 / {remote}]):::header")
    L.append("")

    # Top-level group anchors (always render the canonical 4)
    L.append(f'    Root --> G1[/"🟢 可立即删除 ({len(deletable)})<br/>已合并入 main，零风险"/]:::green')
    L.append(f'    Root --> R1[/"❌ 违规·建议立删 ({len(violation)})<br/>claude/* 不应在远程"/]:::red')
    L.append(f'    Root --> Y1[/"🟡 命名违规·建议重命名 ({len(rename)})<br/>需通知协作者后操作"/]:::yellow')
    L.append(f'    Root --> K1[/"✅ 保留 ({len(keep)})<br/>活跃 / base / 当前任务"/]:::keep')
    if stale:
        L.append(f'    Root --> S1[/"🟠 待人工确认 ({len(stale)})<br/>30+ 天未活动，联系作者后定夺"/]:::yellow')
    if expired:
        L.append(f'    Root --> E1[/"🔴 过期警告 ({len(expired)})<br/>90+ 天未合并，先沟通"/]:::red')
    if unrelated:
        L.append(f'    Root --> U1[/"🚧 历史断裂 ({len(unrelated)})<br/>与 main 无共同祖先<br/>需人工 cherry-pick 后删除"/]:::red')
    L.append("")

    # 🟢 deletable
    L.append("    %% ============= 🟢 可立即删除 =============")
    if deletable:
        for b in deletable:
            # ♻️ prefix flags patch-equivalent residuals (squash/rebase/cherry)
            # vs strict-merged branches (FF or merge-commit).
            is_residual = (b.merge_kind == "squash_residual")
            name_line = ("♻️ " + b.name) if is_residual else b.name
            L.append(
                f'    G1 --> {_nid("D", b)}["'
                f'{_label(name_line, f"({b.last_commit_date or chr(63)})", "━━━━━━━━━━━━━━━", "git push origin --delete", b.name)}'
                f'"]:::green'
            )
    else:
        L.append('    G1 --> G_EMPTY["_无候选_"]:::keepSub')
    L.append("")

    # ❌ violation
    L.append("    %% ============= ❌ 违规立删 =============")
    if violation:
        for b in violation:
            lines = [b.name, f"({b.last_commit_date or '?'})", "━━━━━━━━━━━━━━━"]
            if b.has_open_pr and b.pr_number:
                lines.append(f"⚠️ PR #{b.pr_number} 仍 open")
            lines.append("git push origin --delete")
            lines.append(b.name)
            L.append(f'    R1 --> {_nid("X", b)}["{_label(*lines)}"]:::red')
    else:
        L.append('    R1 --> R_EMPTY["_无候选_"]:::keepSub')
    L.append("")

    # 🟡 rename (二级分组 by target prefix)
    L.append("    %% ============= 🟡 重命名 =============")
    if rename:
        by_target: dict[str, list[tuple[Branch, str]]] = {}
        for b in rename:
            target = suggest_rename(b)
            tgt_prefix = target.split("/", 1)[0] if "/" in target else "other"
            by_target.setdefault(tgt_prefix, []).append((b, target))

        group_id: dict[str, str] = {}
        for i, prefix in enumerate(sorted(by_target), start=1):
            gid = f"RN_GROUP{i}"
            group_id[prefix] = gid
            L.append(f'    Y1 --> {gid}[{prefix}/ 分组]:::yellowSub')
        for prefix in sorted(by_target):
            gid = group_id[prefix]
            for b, target in by_target[prefix]:
                L.append(
                    f'    {gid} --> {_nid("RN", b)}["'
                    f'{_label(b.name, f"({b.last_commit_date or chr(63)})", f"→ {target}")}'
                    f'"]:::yellow'
                )
        # Shared rename template node
        tpl = (
            "重命名模板:<br/>"
            "git push origin :OLD &amp;&amp;<br/>"
            "git push origin SHA:refs/heads/NEW<br/>"
            "<br/>"
            "协作者本地:<br/>"
            "git fetch --prune<br/>"
            "git branch -m OLD NEW<br/>"
            "git push -u origin NEW"
        )
        L.append(f'    RN_TEMPLATE[/"{tpl}"/]:::yellowNote')
        L.append("    Y1 -.-> RN_TEMPLATE")
    else:
        L.append('    Y1 --> Y_EMPTY["_无候选_"]:::keepSub')
    L.append("")

    # ✅ keep + permanent
    L.append("    %% ============= ✅ 保留 =============")
    if keep:
        for b in keep:
            L.append(
                f'    K1 --> {_nid("K", b)}["'
                f'{_label(b.name, f"({b.last_commit_date or chr(63)})", "━━━━━━━━━━━━━━━", b.reason or "活跃")}'
                f'"]:::keep'
            )
    else:
        L.append('    K1 --> K_EMPTY["_无候选_"]:::keepSub')
    L.append("")

    # 🟠 stale (conditional)
    if stale:
        L.append("    %% ============= 🟠 待人工确认 =============")
        for b in stale:
            L.append(
                f'    S1 --> {_nid("S", b)}["'
                f'{_label(b.name, f"({b.last_commit_date or chr(63)})", "━━━━━━━━━━━━━━━", b.reason or "")}'
                f'"]:::yellow'
            )
        L.append("")

    # 🔴 expired (conditional)
    if expired:
        L.append("    %% ============= 🔴 过期警告 =============")
        for b in expired:
            L.append(
                f'    E1 --> {_nid("E", b)}["'
                f'{_label(b.name, f"({b.last_commit_date or chr(63)})", "━━━━━━━━━━━━━━━", b.reason or "")}'
                f'"]:::red'
            )
        L.append("")

    # 🚧 unrelated history (conditional)
    if unrelated:
        L.append("    %% ============= 🚧 历史断裂 =============")
        for b in unrelated:
            L.append(
                f'    U1 --> {_nid("U", b)}["'
                f'{_label(b.name, f"({b.last_commit_date or chr(63)})", "━━━━━━━━━━━━━━━", "无共同祖先", "git push origin --delete", b.name)}'
                f'"]:::red'
            )
        L.append("")

    # Safety statement
    L.append("    %% ============= 安全声明 =============")
    L.append(
        f'    Safety["{_label("🔒 安全声明", "━━━━━━━━━━━━━━━", "branch-doctor.py 只读生成", "不执行 push/delete/rename", "所有命令需人工复制执行")}"]:::safety'
    )
    L.append("    Root -.-> Safety")
    L.append("")

    for line in MMD_CLASSDEF:
        L.append(f"    {line}")
    return "\n".join(L) + "\n"


def _invoke_mmdc(mmd_path: Path, svg_path: Path, png_path: Path) -> tuple[bool, bool]:
    """Render SVG and PNG from a mermaid source via `npx -y @mermaid-js/mermaid-cli`.

    Returns (svg_ok, png_ok). Missing `npx` is not a hard error: prints a
    stderr notice and returns (False, False). Exit code of the parent process
    is unaffected.

    A puppeteer config with `--no-sandbox` is always passed so the same command
    works under root (containers, CI) and non-root.
    """
    if shutil.which("npx") is None:
        print(
            "[branch-doctor] npx not found, skipping SVG/PNG render. "
            "Install Node.js to enable rendering.",
            file=sys.stderr,
        )
        return (False, False)

    print(
        "[branch-doctor] running mmdc via npx (first run may download ~200MB / ~60s)…",
        file=sys.stderr,
    )

    # Puppeteer needs --no-sandbox under root (containers/CI). Harmless otherwise.
    pp_cfg = mmd_path.with_suffix(".puppeteer.json")
    pp_cfg.write_text(
        json.dumps({"args": ["--no-sandbox", "--disable-setuid-sandbox"]}),
        encoding="utf-8",
    )

    def _mmdc(output: Path, extra: list[str]) -> bool:
        res = subprocess.run(
            ["npx", "-y", "@mermaid-js/mermaid-cli",
             "-i", str(mmd_path), "-o", str(output),
             "-p", str(pp_cfg), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if res.returncode == 0:
            print(f"[branch-doctor] wrote {output}", file=sys.stderr)
            return True
        print(f"[branch-doctor] mmdc {output.suffix} failed:\n{res.stderr.strip()}",
              file=sys.stderr)
        return False

    svg_ok = _mmdc(svg_path, [])
    png_ok = _mmdc(png_path, ["--scale", "4"])

    try:
        pp_cfg.unlink()
    except OSError:
        pass

    return (svg_ok, png_ok)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="project branch hygiene reporter")
    parser.add_argument("--remote", default="origin", help="git remote name")
    parser.add_argument("--base", default="main", help="base branch name")
    parser.add_argument("--output", default=None, help="output markdown path")
    parser.add_argument("--stdout", action="store_true", help="print report to stdout")
    parser.add_argument("--skip-pr", action="store_true",
                        help="skip gh pr list lookups (useful for CI fast path)")
    parser.add_argument("--no-render", action="store_true",
                        help="skip mermaid SVG/PNG rendering (only emit .md + .mmd)")
    args = parser.parse_args(argv)

    today = dt.date.today()
    out_path = (Path(args.output) if args.output
                else Path("tools/reports") / f"branch-doctor-{today.isoformat()}.md")

    print(f"[branch-doctor] fetching {args.remote} …", file=sys.stderr)
    run(["git", "fetch", args.remote, "--quiet"], check=False)

    branches = list_remote_branches(args.remote)
    print(f"[branch-doctor] {len(branches)} remote branches", file=sys.stderr)

    for b in branches:
        enrich_branch(b, args.remote, args.base, skip_pr=args.skip_pr)
        classify(b, args.base)

    report = render_report(branches, args.remote, args.base, today)

    if args.stdout:
        sys.stdout.write(report)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")
    print(f"[branch-doctor] wrote {out_path}", file=sys.stderr)

    # Always emit .mmd alongside .md (lightweight, no external deps)
    mmd_path = out_path.with_suffix(".mmd")
    mmd_path.write_text(
        render_mermaid(branches, args.remote, today), encoding="utf-8"
    )
    print(f"[branch-doctor] wrote {mmd_path}", file=sys.stderr)

    # SVG/PNG via npx mmdc (skipped by --no-render or when npx is absent)
    if not args.no_render:
        svg_path = out_path.with_suffix(".svg")
        png_path = out_path.with_suffix(".png")
        _invoke_mmdc(mmd_path, svg_path, png_path)

    return 0


if __name__ == "__main__":
    sys.exit(main())
