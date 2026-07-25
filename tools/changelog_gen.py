#!/usr/bin/env python3
"""changelog_gen — 项目每日 changelog 生成器（混合式）。

设计（见 .trellis/tasks/06-07-ai-changelog/prd.md）：
  - **开发者版**完全由脚本机械生成：跨所有分支采集当天 commit，按 conventional-commit
    的 type/scope 分类分组，hash / 分支 / 作者 100% 来自 git，绝不经 AI（不会被编造）。
  - **概览主线 + 玩家版**由 DeepSeek 生成（通俗、面向玩家）。无 API key 或 --no-ai 时
    优雅降级：开发者版照常输出，玩家版留占位。

风格沿用 changelogs/2026-06-03.md / 2026-06-06.md 的两段式（一、开发者版；二、玩家版）。

用法：
    python tools/changelog_gen.py                      # 生成「昨天」的 changelog
    python tools/changelog_gen.py --date 2026-06-06    # 指定日期
    python tools/changelog_gen.py --no-ai              # 跳过 DeepSeek，玩家版留占位
    python tools/changelog_gen.py --stdout             # 同时打印到 stdout
    python tools/changelog_gen.py --no-fetch           # 跳过 git fetch（用本地已有 refs）

DeepSeek API key（任一即可，env 优先）：
    1) 环境变量 DEEPSEEK_API_KEY
    2) 本地 tools/changelog_gen.config.json（gitignored）：{"deepseek_api_key": "sk-..."}
       模板见 tools/changelog_gen.config.example.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.request
import urllib.error
from pathlib import Path
from typing import Optional

DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = "deepseek-chat"

# conventional-commit type → 开发者版分区
FEATURE_TYPES = {"feat"}
FIX_TYPES = {"fix"}
# 其余（chore/docs/refactor/test/ci/build/style/perf…）归「内部 / 工程」，玩家版不体现
CHORE_TYPES = {"chore", "docs", "refactor", "test", "ci", "build", "style", "perf", "revert"}

CONV_RE = re.compile(r"^(?P<type>\w+)(?:\((?P<scope>[^)]*)\))?(?P<bang>!)?:\s*(?P<subj>.+)$")
US = "\x1f"  # git pretty 字段分隔符（unit separator，避免与正文冲突）


# --------------------------------------------------------------------------- #
# shell helpers
# --------------------------------------------------------------------------- #

def run(cmd: list[str], check: bool = True) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"命令失败: {' '.join(cmd)}\n{r.stderr.strip()}")
    return r.stdout


# --------------------------------------------------------------------------- #
# commit 采集 + 分类
# --------------------------------------------------------------------------- #

class Commit:
    __slots__ = ("sha", "short", "author", "date", "subject",
                 "type", "scope", "branch", "in_main", "files")

    def __init__(self, sha, author, date, subject):
        self.sha = sha
        self.short = sha[:7]
        self.author = author
        self.date = date            # YYYY-MM-DD HH:MM
        self.subject = subject
        m = CONV_RE.match(subject)
        if m:
            self.type = m.group("type").lower()
            self.scope = (m.group("scope") or "").strip()
            self.subject = m.group("subj").strip()
        else:
            self.type = "other"
            self.scope = ""
        self.branch = ""
        self.in_main = False
        self.files: list[str] = []


def collect_commits(date: str, remote: str, base: str) -> list[Commit]:
    """采集 date 当天（committer date）跨所有分支的非 merge commit。

    旧签名/行为保留（bot 现有 `!日志` 仍调它）；内部委托给区间版（start==end）。
    """
    return collect_commits_range(date, date, remote, base)


def collect_commits_range(start: str, end: str, remote: str, base: str) -> list[Commit]:
    """采集 [start, end] 区间（含两端，committer date）跨所有分支的非 merge commit。

    同时采集每个 commit 的改动文件路径，存入 Commit.files。
    """
    fmt = US.join(["%H", "%an", "%cI", "%s"])
    out = run([
        "git", "log", "--all", "--no-merges",
        f"--since={start} 00:00:00", f"--until={end} 23:59:59",
        f"--pretty=format:{fmt}",
    ], check=False)
    commits: list[Commit] = []
    seen = set()
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split(US)
        if len(parts) != 4:
            continue
        sha, author, ciso, subject = parts
        if sha in seen:
            continue
        seen.add(sha)
        # ciso 例 2026-06-06T19:22:33+08:00 → 截 YYYY-MM-DD HH:MM
        disp = ciso[:16].replace("T", " ")
        commits.append(Commit(sha, author, disp, subject))

    base_ref = f"{remote}/{base}"
    for c in commits:
        # in_main：是否已在主分支谱系
        c.in_main = subprocess.run(
            ["git", "merge-base", "--is-ancestor", c.sha, base_ref]
        ).returncode == 0
        c.branch = _branch_label(c, remote, base)
        # 采集改动文件路径（区间提交通常几十个，性能可接受）
        diff = run(["git", "diff-tree", "--no-commit-id", "--name-only", "-r", c.sha],
                   check=False)
        c.files = [ln.strip() for ln in diff.splitlines() if ln.strip()]
    # 按时间排序（早→晚），稳定可读
    commits.sort(key=lambda x: x.date)
    return commits


def is_server_mode_commit(c: Commit) -> bool:
    """commit 是否与核心源码直接相关：改动路径任一落在
    项目核心源码前缀即 True；空 files → False。

    核心源码前缀由项目配置(默认 src/ 与 lib/)。"""
    CORE_PREFIXES = ("src/", "lib/")
    for f in c.files:
        if f.startswith(CORE_PREFIXES):
            return True
    return False


def _branch_label(c: Commit, remote: str, base: str) -> str:
    """该 commit 的代表分支：优先非 main 的 feature 分支，否则 main。"""
    if c.in_main:
        # 在 main 谱系，但也可能同时在某 feature 分支；main 的提交统一记 base
        return base
    out = run(["git", "branch", "-r", "--contains", c.sha,
               "--format=%(refname:short)"], check=False)
    cands = []
    for ln in out.splitlines():
        ln = ln.strip()
        if not ln or "->" in ln:           # 跳过 origin/HEAD -> origin/main
            continue
        name = ln.split("/", 1)[1] if "/" in ln else ln   # 去掉 remote/ 前缀
        if name in (base, "HEAD"):
            continue
        cands.append(name)
    return cands[0] if cands else "(未知分支)"


# --------------------------------------------------------------------------- #
# 开发者版（机械生成）
# --------------------------------------------------------------------------- #

def _clean_subject(s: str) -> str:
    return s.strip()


def _group_by_scope(items: list[Commit]) -> list[tuple[str, list[Commit]]]:
    groups: dict[str, list[Commit]] = {}
    for c in items:
        key = c.scope or "(无 scope)"
        groups.setdefault(key, []).append(c)
    # 按组内提交数降序
    return sorted(groups.items(), key=lambda kv: -len(kv[1]))


def render_dev(commits: list[Commit], default_branch: str, default_author: str) -> list[str]:
    feats = [c for c in commits if c.type in FEATURE_TYPES]
    fixes = [c for c in commits if c.type in FIX_TYPES]
    chores = [c for c in commits if c.type in CHORE_TYPES]
    others = [c for c in commits if c.type == "other"]

    L: list[str] = []
    L.append("# 一、开发者版（技术）")
    L.append("")
    L.append(f"> 除特别标注外，均在分支 `{default_branch}`，作者 {default_author}。")
    L.append("")

    def emit_section(title: str, items: list[Commit]):
        if not items:
            return
        L.append(f"## {title}")
        L.append("")
        for scope, cs in _group_by_scope(items):
            L.append(f"### {scope}")
            for c in cs:
                tag = ""
                # 与默认不同的分支/作者才内联标注
                if c.branch != default_branch or c.author != default_author:
                    tag = f" — 分支 `{c.branch}`，作者 **{c.author}**"
                L.append(f"- {_clean_subject(c.subject)} `{c.short}`{tag}")
            L.append("")

    emit_section("新功能 (Features)", feats)
    emit_section("修复 (Fixes)", fixes)
    if others:
        emit_section("其他", others)
    if chores:
        L.append("## 内部 / 工程（chore · docs 等）")
        L.append("")
        for c in chores:
            tag = ""
            if c.branch != default_branch or c.author != default_author:
                tag = f" — 分支 `{c.branch}`，作者 **{c.author}**"
            L.append(f"- {c.type}{('(' + c.scope + ')') if c.scope else ''}：{_clean_subject(c.subject)} `{c.short}`{tag}")
        L.append("")
    return L


def render_branch_summary(commits: list[Commit]) -> list[str]:
    by_branch: dict[str, int] = {}
    for c in commits:
        by_branch[c.branch] = by_branch.get(c.branch, 0) + 1
    L = ["## 分支状态汇总", "", "| 分支 | 提交数 | 说明 |", "|------|--------|------|"]
    for br, n in sorted(by_branch.items(), key=lambda kv: -kv[1]):
        L.append(f"| `{br}` | {n} | — |")
    L.append("")
    return L


# --------------------------------------------------------------------------- #
# DeepSeek（概览主线 + 玩家版）
# --------------------------------------------------------------------------- #

def load_api_key() -> Optional[str]:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if key:
        return key
    cfg = Path(__file__).parent / "changelog_gen.config.json"
    if cfg.exists():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            k = str(data.get("deepseek_api_key", "")).strip()
            if k and not k.startswith("<"):
                return k
        except Exception:
            pass
    return None


def call_deepseek(api_key: str, date: str, commits: list[Commit]) -> Optional[dict]:
    """返回 {"overview": str, "player_lines": [str,...]}；失败返回 None。"""
    # 只喂面向玩家有意义的提交（feat/fix），chore/docs 不进玩家版
    rel = [c for c in commits if c.type in FEATURE_TYPES | FIX_TYPES]
    listing = "\n".join(
        f"- [{c.type}{('/' + c.scope) if c.scope else ''}] {c.subject}" for c in rel
    )
    system = (
        "你是项目的发版助手。根据当天提交列表，"
        "输出两样东西，面向【玩家】：\n"
        "1. overview：一句话当天主线概览（中文，点出当天主要做了什么）。\n"
        "2. player_lines：玩家能看懂的更新清单（中文，每条一句话，具体直给）。\n"
        "硬性风格：不要 emoji；不要客套话；不要出现内部库名/文件名/分支名/commit hash/"
        "技术黑话（如 hook、patch-id、staging）；把技术改动翻译成玩家视角的体验变化；"
        "合并同类项，别一条 commit 一条。只输出 JSON：{\"overview\": \"...\", "
        "\"player_lines\": [\"...\", \"...\"]}。"
    )
    user = f"日期：{date}\n当天面向玩家相关提交：\n{listing}"
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.4,
        "response_format": {"type": "json_object"},
        "stream": False,
    }
    req = urllib.request.Request(
        DEEPSEEK_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"]
        data = json.loads(content)
        overview = str(data.get("overview", "")).strip()
        lines = [str(x).strip() for x in data.get("player_lines", []) if str(x).strip()]
        if not overview and not lines:
            return None
        return {"overview": overview, "player_lines": lines}
    except urllib.error.HTTPError as e:
        print(f"[changelog_gen] DeepSeek HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}",
              file=sys.stderr)
    except Exception as e:
        print(f"[changelog_gen] DeepSeek 调用失败: {e}", file=sys.stderr)
    return None


def fallback_overview(commits: list[Commit]) -> str:
    scopes: dict[str, int] = {}
    for c in commits:
        if c.type in FEATURE_TYPES | FIX_TYPES and c.scope:
            scopes[c.scope] = scopes.get(c.scope, 0) + 1
    top = [s for s, _ in sorted(scopes.items(), key=lambda kv: -kv[1])[:5]]
    return "当天主线：" + ("、".join(top) if top else "见下方明细") + "。"


# --------------------------------------------------------------------------- #
# 组装
# --------------------------------------------------------------------------- #

def cn_date(date: str) -> str:
    y, m, d = date.split("-")
    return f"{y}年{int(m)}月{int(d)}日"


def build_document(date: str, commits: list[Commit], ai: Optional[dict]) -> str:
    authors = sorted({c.author for c in commits})
    # 默认分支/作者 = 出现最多者
    def most_common(vals):
        cnt: dict[str, int] = {}
        for v in vals:
            cnt[v] = cnt.get(v, 0) + 1
        return max(cnt, key=cnt.get) if cnt else "-"
    default_branch = most_common([c.branch for c in commits])
    default_author = most_common([c.author for c in commits])

    overview = ai["overview"] if (ai and ai.get("overview")) else fallback_overview(commits)

    L: list[str] = []
    L.append(f"# 更新日志 — {cn_date(date)}")
    L.append("")
    L.append("> 本日志分两部分：**一、开发者版**（技术细节）；**二、玩家版**（通俗简述，给玩家看）。")
    L.append("")
    L.append("## 概览")
    L.append("")
    contrib = "、".join(f"**{a}**" for a in authors)
    L.append(f"{cn_date(date)}共计 **{len(commits)} 个提交**，贡献者：{contrib}。")
    L.append(overview if overview.startswith("当天主线") or "主线" in overview else f"当天主线：{overview}")
    L.append("")
    L.append("---")
    L.append("")

    L += render_dev(commits, default_branch, default_author)
    L.append("---")
    L.append("")
    L += render_branch_summary(commits)
    L.append("---")
    L.append("")

    # 玩家版
    L.append("# 二、玩家版")
    L.append("")
    short = date[5:].replace("-", ".")  # 06-06 → 06.06
    L.append(f"-{short}")
    if ai and ai.get("player_lines"):
        for i, line in enumerate(ai["player_lines"], 1):
            L.append(f"{i}.{line}")
    else:
        L.append("_(待人工补充；或配置 DEEPSEEK_API_KEY 后重跑本脚本自动生成)_")
    L.append("")
    return "\n".join(L)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="项目每日 changelog 生成器（混合: 脚本出开发者版 + DeepSeek 出玩家版）")
    p.add_argument("--date", default=None, help="目标日期 YYYY-MM-DD（默认昨天）")
    p.add_argument("--output", default=None, help="输出路径（默认 changelogs/<date>.md）")
    p.add_argument("--remote", default="origin")
    p.add_argument("--base", default="main")
    p.add_argument("--no-ai", action="store_true", help="跳过 DeepSeek，玩家版留占位")
    p.add_argument("--no-fetch", action="store_true", help="跳过 git fetch")
    p.add_argument("--stdout", action="store_true", help="同时打印到 stdout")
    args = p.parse_args(argv)

    if args.date:
        date = args.date
    else:
        date = (dt.date.today() - dt.timedelta(days=1)).isoformat()

    if not args.no_fetch:
        print(f"[changelog_gen] git fetch {args.remote} …", file=sys.stderr)
        run(["git", "fetch", args.remote, "--prune", "--quiet"], check=False)

    print(f"[changelog_gen] 采集 {date} 跨所有分支的提交 …", file=sys.stderr)
    commits = collect_commits(date, args.remote, args.base)
    if not commits:
        print(f"[changelog_gen] {date} 当天没有提交，未生成。", file=sys.stderr)
        return 1
    print(f"[changelog_gen] {len(commits)} 个提交", file=sys.stderr)

    ai = None
    if not args.no_ai:
        key = load_api_key()
        if not key:
            print("[changelog_gen] 未找到 DEEPSEEK_API_KEY（env 或 tools/changelog_gen.config.json），"
                  "玩家版将留占位。", file=sys.stderr)
        else:
            print("[changelog_gen] 调用 DeepSeek 生成概览 + 玩家版 …", file=sys.stderr)
            ai = call_deepseek(key, date, commits)

    doc = build_document(date, commits, ai)

    out_path = Path(args.output) if args.output else Path("changelogs") / f"{date}.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
    print(f"[changelog_gen] 已写入 {out_path}", file=sys.stderr)
    if args.stdout:
        sys.stdout.write(doc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
