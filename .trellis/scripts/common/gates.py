#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Trellis 门禁层唯一逻辑处（项目护栏 G4/G8 配套，弱模型批次2）。

TRELLIS_GATES_OFF=1 全局停用所有门禁入口（check_artifacts / cmd_reconcile /
cmd_complete），回滚到纯提示词模式。write_baseline / parse_change_list 是
纯工具函数（记录与解析，非拒绝机制），不受开关影响。

Provides:
    gates_off          - TRELLIS_GATES_OFF=1 检查
    check_artifacts    - start 前产物门禁（prd 五节 / implement.md / design.md / review.md）
    write_baseline     - 写 {TASK_DIR}/baseline.txt（已存在不覆写）
    parse_change_list  - 解析 implement.md「改动清单」节的文件路径
    cmd_reconcile      - G4 对账：git diff vs 改动清单 vs baseline 脏名单
    cmd_complete       - reconcile + lint 通过后置 status=completed
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from .io import read_json, write_json
from .log import Colors, colored
from .paths import FILE_TASK_JSON, get_repo_root
from .tasks import iter_active_tasks

BASELINE_NAME = "baseline.txt"

PLANNING_LIFECYCLE_ROOT_FILES = frozenset({
    "task.json", "prd.md", "design.md", "implement.md", "implement.jsonl",
    "check.jsonl", "baseline.txt", "review.md", "review-secondary.md",
    "dispatch_brief.md", "dirty-files.md", "sync.md", "final-audit.md",
})
PLANNING_RESEARCH_EXTENSIONS = frozenset({
    ".md", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".csv", ".log",
})

# prd.md 六节规范名（与 task_store._default_prd_content 模板、PRD 模板一致）
PRD_SECTIONS = ("目标", "非目标", "用户可见行为", "验收标准", "影响面初判", "架构决策")

# G1 core-files list — filled by gmod profile (ST3). Empty = no project-critical
# file gating until a profile populates it.
G1_CORE_FILES = (
    "gamemodes/*/gamemode/shared.lua",
    "gamemodes/*/gamemode/init.lua",
    "gamemodes/*/gamemode/cl_init.lua",
    "gamemodes/*/gamemode/sv_hooks.lua",
)

# 改动清单节定位（容忍编号前缀/后缀，兼容「## 改动清单」与「## 1. 改动清单（按顺序）」）
RE_CHANGE_SECTION = re.compile(r"^##\s*\d*\.?\s*改动清单.*$", re.M)

# 反引号 token 判为路径的已知扩展名（含 / 的 token 不依赖此表）
KNOWN_EXTS = (
    ".lua", ".py", ".md", ".json", ".jsonl", ".sh", ".yaml", ".yml",
    ".txt", ".ps1", ".js", ".ts", ".cfg", ".vmt", ".vtf",
)

# token 含这些字符 = 明显非路径（正则片段/命令行/shebang/占位符），过滤误报源
_BAD_PATH_CHARS = set(" \t()\"'*?<>|{}$,；;：:#!")


def gates_off() -> bool:
    """TRELLIS_GATES_OFF=1 → 全部门禁停用（回滚到纯提示词模式）。"""
    return os.environ.get("TRELLIS_GATES_OFF") == "1"


# =============================================================================
# start 门禁
# =============================================================================

def _extract_section(text: str, section: str) -> str:
    """提取 `## <section>` 节正文（到下一个 `## ` 为止）；未找到返回空串。"""
    m = re.search(r"^##\s*\d*\.?\s*%s\s*$" % re.escape(section), text, re.M)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^##\s", rest, re.M)
    return rest[: nxt.start()] if nxt else rest


def check_artifacts(task_dir: Path | str) -> list[str]:
    """start 前产物门禁。返回缺失项列表（空 = 通过）。

    检查（项目护栏 G4 轻量条款 + G8-A1）：
      - prd.md 存在、PRD_SECTIONS 六节齐全、无 "(必填" 占位残留
      - implement.md 存在且含「改动清单」节
      - 复杂任务（改动清单 >3 文件，或 prd 影响面初判声明触碰 G1）另查 design.md
      - review.md 审阅凭证（G8 凭证落盘，批次7）：复杂任务须含 `VERDICT: APPROVE` 行，
        轻量任务仅查存在且非空（内联自查格式自由）

    容错：task.json / prd.md 缺失不得 traceback（盘点 9a：05-12 目录无 task.json）。
    """
    if gates_off():
        return []

    task_dir = Path(task_dir)
    missing: list[str] = []

    prd_path = task_dir / "prd.md"
    prd_text = ""
    if not prd_path.is_file():
        missing.append("prd.md 不存在")
    else:
        try:
            prd_text = prd_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            prd_text = ""
        for sec in PRD_SECTIONS:
            if not re.search(r"^##\s*%s\s*$" % re.escape(sec), prd_text, re.M):
                missing.append("prd.md 缺节: ## %s" % sec)
        if "(必填" in prd_text:
            missing.append("prd.md 含 \"(必填\" 占位残留——模板尚未填完")

    impl_path = task_dir / "implement.md"
    change_files: set[str] = set()
    if not impl_path.is_file():
        missing.append("implement.md 不存在（G4：无改动清单就没有对账基准，不得派发实施）")
    else:
        try:
            impl_text = impl_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            impl_text = ""
        if not RE_CHANGE_SECTION.search(impl_text):
            missing.append("implement.md 缺「改动清单」节")
        else:
            change_files = parse_change_list(impl_path)

    # 复杂任务判定（G8-A3 机械标准的可静态判定子集）：
    # 改动清单 >3 文件，或 prd 影响面初判声明触碰 G1 core-files → design.md 必须存在
    complex_task = len(change_files) > 3
    if not complex_task and prd_text:
        impact = _extract_section(prd_text, "影响面初判")
        for core in G1_CORE_FILES:
            if core in impact or os.path.basename(core) in impact:
                complex_task = True
                break
    if complex_task and not (task_dir / "design.md").is_file():
        missing.append("design.md 不存在（复杂任务：改动清单 >3 文件或触碰 G1，需技术设计）")

    # 调研凭证门禁（弱模型批次10）：复杂任务须有 research/ 实证落盘（*.md ≥1）。
    # create 不建该目录——「目录缺失」与「*.md 计数 0」同判缺失。凭证 = 落盘文件，
    # 不限定产出者（主会话深调研落盘同样合法，拦的是不落盘的印象流）。
    if complex_task:
        research_dir = task_dir / "research"
        has_research = research_dir.is_dir() and any(research_dir.glob("*.md"))
        if not has_research:
            missing.append(
                "research/ 无调研落盘（复杂任务需调研凭证：派 gmod-explore→trellis-research "
                "写入 research/*.md（或主会话深调研落盘）后重试；--force 留痕放行）"
            )

    # 审阅凭证门禁（G8 凭证落盘，弱模型批次7）：裁决由主会话写 {TASK_DIR}/review.md。
    # 复杂任务须含 "VERDICT: APPROVE" 行（大小写敏感）；轻量任务仅查存在且非空。
    review_path = task_dir / "review.md"
    review_text = ""
    if review_path.is_file():
        try:
            review_text = review_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            review_text = ""
    if not review_text.strip():
        if complex_task:
            missing.append(
                "review.md 不存在或为空（G8 凭证：复杂任务审阅裁决须落盘。模板——\n"
                "      # G8 审阅记录：<task>\n"
                "      - 第 1 轮（agent <id>）：<裁决 + REVISE 条目/收敛说明>\n"
                "      VERDICT: APPROVE\n"
                "    REVISE 未收敛不得写 APPROVE）"
            )
        else:
            missing.append(
                "review.md 不存在或为空（G8 凭证：轻量任务内联自查结论须落盘。模板——\n"
                "      内联自查：G8 A 组轻量形态 + D 组过查,无异常。VERDICT: APPROVE）"
            )
    elif complex_task and "VERDICT: APPROVE" not in review_text:
        missing.append(
            "review.md 缺 `VERDICT: APPROVE` 行（复杂任务凭证：审阅收敛后由主会话在"
            "末行写入 `VERDICT: APPROVE`；REVISE 未收敛不得写）"
        )

    return missing


# =============================================================================
# baseline
# =============================================================================

def write_baseline(task_dir: Path | str) -> Path:
    """写 {TASK_DIR}/baseline.txt（G4 基线）。已存在则原样返回（不覆写——
    start 会被每个新 session 重复调用，覆写会把基线刷成实施中途状态）。

    格式：首行 = `git rev-parse HEAD`（40 位 hash），其后 = `git status
    --porcelain` 快照（基线时已脏文件 = 对账排除名单）。
    """
    task_dir = Path(task_dir)
    path = task_dir / BASELINE_NAME
    if path.is_file():
        return path

    repo_root = get_repo_root()
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, cwd=repo_root, timeout=30,
        )
        porcelain = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            capture_output=True, text=True, cwd=repo_root, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as e:
        print(colored("Warning: baseline 写入失败（git 不可用: %s）" % e, Colors.YELLOW),
              file=sys.stderr)
        return path

    if head.returncode != 0 or not head.stdout.strip():
        print(colored("Warning: baseline 写入失败（git rev-parse HEAD 失败）", Colors.YELLOW),
              file=sys.stderr)
        return path

    content = head.stdout.strip() + "\n" + (porcelain.stdout or "")
    try:
        path.write_text(content, encoding="utf-8", newline="\n")
        print(colored("✓ baseline 写入: %s" % path, Colors.GREEN))
    except OSError as e:
        print(colored("Warning: baseline 写入失败: %s" % e, Colors.YELLOW), file=sys.stderr)
    return path


# =============================================================================
# 改动清单解析
# =============================================================================

def _looks_like_path(token: str) -> bool:
    if not token or any(c in _BAD_PATH_CHARS for c in token):
        return False
    if "/" in token:
        return True
    return token.lower().endswith(KNOWN_EXTS)


def parse_change_list(implement_md: Path | str) -> set[str]:
    """解析 implement.md「改动清单」节，返回 repo 相对路径集合。

    兼容两种实物格式（盘点第 3 节）：
      A. markdown 表格 `| # | 文件 | 改动 |`（路径在反引号内）
      B. Step 列表 `**文件**: \\`path\\``
    策略：节内提取所有反引号包裹、且（含 / 或以已知扩展名结尾）的 token；
    `\\` → `/` 归一化；明显非路径字符（空格/括号/引号/通配/占位符花括号）过滤。
    """
    try:
        text = Path(implement_md).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()

    m = RE_CHANGE_SECTION.search(text)
    if not m:
        return set()
    rest = text[m.end():]
    nxt = re.search(r"^##\s", rest, re.M)
    body = rest[: nxt.start()] if nxt else rest

    out: set[str] = set()
    for tok in re.findall(r"`([^`\n]+)`", body):
        tok = tok.strip().replace("\\", "/")
        if _looks_like_path(tok):
            # 仅剥前缀 "./"（不可用 lstrip("./")——charset 语义会吃掉 .claude 的点）
            while tok.startswith("./"):
                tok = tok[2:]
            stripped = tok.lstrip("/")
            # 窄签名复检（批次5 D4）：lstrip("/") 实际剥过字符 且 剥后不含 /
            # 且无已知扩展名尾缀 → 原 token 仅靠前导 "/" 被误判为路径
            # （如 `/trellis-` 命令名前缀），丢弃。真实路径无一同时具备三条件。
            if (stripped != tok and "/" not in stripped
                    and not stripped.lower().endswith(KNOWN_EXTS)):
                continue
            out.add(stripped)
    return out


def collect_active_task_declared(
    repo_root: Path,
    exclude: Path | None = None,
) -> tuple[set[str], list[str]]:
    """枚举其他 active task（in_progress/review/completed）的 implement.md 改动清单并集。

    用于多任务并行 reconcile：其他 active task 清单内改动不再被误判为当前
    task 的漂移（extra_self），而是归入 extra_other 软提示。

    Args:
        repo_root: 仓库根（用于定位 .trellis/tasks/）。
        exclude: 当前 task 目录路径（绝对或相对），其清单从并集中排除
                （当前 task 清单由调用方单独传入，不在此重复）。
                按 resolve 后的绝对路径比较。

    Returns:
        (union_declared, tasks_without_impl):
          - union_declared: 其他 active task 清单内文件路径集合（repo 相对）。
          - tasks_without_impl: 无 implement.md 或缺「改动清单」节的 active task
            目录名列表（用于 D3 软提示）。
    """
    tasks_dir = repo_root / ".trellis" / "tasks"
    exclude_resolved = exclude.resolve() if exclude is not None else None
    union_declared: set[str] = set()
    tasks_without_impl: list[str] = []
    for t in iter_active_tasks(tasks_dir):
        # D1：当前优先——排除当前 task（resolve 后绝对路径比较）
        if exclude_resolved is not None and t.directory.resolve() == exclude_resolved:
            continue
        if t.status == "planning":
            is_junction = getattr(t.directory, "is_junction", lambda: False)
            if t.directory.is_symlink() or is_junction():
                continue
            task_root = t.directory.resolve()
            repo_resolved = repo_root.resolve()
            if task_root.parent != tasks_dir.resolve():
                continue
            for path in t.directory.rglob("*"):
                if not path.is_file() or path.is_symlink():
                    continue
                resolved = path.resolve()
                try:
                    relative = resolved.relative_to(task_root)
                    repo_relative = resolved.relative_to(repo_resolved).as_posix()
                except ValueError:
                    continue
                if len(relative.parts) == 1 and relative.name in PLANNING_LIFECYCLE_ROOT_FILES:
                    union_declared.add(repo_relative)
                elif (relative.parts[0] == "research"
                      and resolved.suffix.lower() in PLANNING_RESEARCH_EXTENSIONS):
                    union_declared.add(repo_relative)
            continue
        # planning 不解析 change list；只有 writer-capable 状态可声明实现路径。
        if t.status not in {"in_progress", "review", "completed"}:
            continue
        # Parallel active Tasks own their own lifecycle artifacts. The current
        # Task gets the same directory whitelist in cmd_reconcile; without this
        # mirror, a sibling's newly generated baseline/review files look orphaned.
        try:
            union_declared |= {
                path.resolve().relative_to(repo_root.resolve()).as_posix()
                for path in t.directory.rglob("*") if path.is_file()
            }
        except ValueError:
            tasks_without_impl.append(t.dir_name)
            continue
        impl = t.directory / "implement.md"
        try:
            impl_text = impl.read_text(encoding="utf-8", errors="replace")
        except OSError:
            # D3：读取异常 → 当作无清单（不抛）
            tasks_without_impl.append(t.dir_name)
            continue
        # D3：无「改动清单」节 → 跳过 + 软提示（不抛、不进并集）
        if not RE_CHANGE_SECTION.search(impl_text):
            tasks_without_impl.append(t.dir_name)
            continue
        union_declared |= parse_change_list(impl)
    return union_declared, tasks_without_impl


# =============================================================================
# reconcile（G4 对账命令化）
# =============================================================================

def _mark_phase_finishing(task_dir: Path) -> None:
    """task.json 写 phase="finishing"（design C-C1：跑过 reconcile/complete 即
    进入收尾语境，不论判定结果）。phase 为只增可选字段：缺失=旧行为；
    status 值集不动。task.json 缺失/不可读时静默跳过（不影响门禁判定）。
    """
    task_json_path = Path(task_dir) / FILE_TASK_JSON
    data = read_json(task_json_path) if task_json_path.is_file() else None
    if not data:
        return
    if data.get("phase") != "finishing":
        data["phase"] = "finishing"
        write_json(task_json_path, data)


def parse_budget_lines(implement_md: Path | str) -> int | None:
    """解析 implement.md「自报改动预算」节的自报行数（盘点 9.3 四级优先级）。

    优先级（命中即停）：
      ① ``约 N 行``（b1/b2 主流格式）
      ② ``+N/-M 行`` → 相加（retrofit 格式）
      ③ ``≤N 行``（bug 固定预算，G4）
      ④ 兜底：节内 ``~N 行`` findall 求和（表格式）
    全不中 / 节缺失 → None（调用方 exit 1 并输出可粘贴补节模板，批次5 收紧；
    凡能跑到预算判定的任务必有 baseline.txt = 新制度任务，"旧任务兼容"前提为假）。
    """
    try:
        text = Path(implement_md).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    body = _extract_section(text, "自报改动预算")
    if not body:
        return None
    m = re.search(r"约\s*(\d+)\s*行", body)
    if m:
        return int(m.group(1))
    m = re.search(r"[+＋](\d+)\s*/\s*[-−－](\d+)\s*行", body)
    if m:
        return int(m.group(1)) + int(m.group(2))
    m = re.search(r"[≤<=≦]\s*(\d+)\s*行", body)
    if m:
        return int(m.group(1))
    nums = re.findall(r"~?(\d+)\s*行", body)
    if nums:
        return sum(int(n) for n in nums)
    return None


def _numstat_since(base: str, repo_root: Path) -> dict[str, int] | None:
    """``git diff --numstat <base>`` → {path: add+del}。binary 行（``-``）计 0。"""
    r = subprocess.run(
        ["git", "diff", "--numstat", base],
        capture_output=True, text=True, cwd=repo_root, timeout=60,
    )
    if r.returncode != 0:
        print(colored("Error: git diff --numstat %s 失败: %s"
                      % (base, (r.stderr or "").strip()), Colors.RED), file=sys.stderr)
        return None
    out: dict[str, int] = {}
    for ln in r.stdout.splitlines():
        parts = ln.split("\t")
        if len(parts) < 3:
            continue
        add, dele, path = parts[0].strip(), parts[1].strip(), parts[2].strip()
        path = path.replace("\\", "/")
        n = (int(add) if add.isdigit() else 0) + (int(dele) if dele.isdigit() else 0)
        out[path] = out.get(path, 0) + n
    return out


def _load_baseline(task_dir: Path) -> tuple[str | None, set[str], str]:
    """读 baseline.txt → (基线 hash, 脏文件排除名单, 错误信息)。"""
    path = task_dir / BASELINE_NAME
    if not path.is_file():
        return None, set(), "no-baseline"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        return None, set(), "baseline.txt 读取失败: %s" % e
    if not lines or not re.fullmatch(r"[0-9a-fA-F]{40}", lines[0].strip()):
        return None, set(), "baseline.txt 首行不是 40 位 commit hash"
    base = lines[0].strip()
    dirty: set[str] = set()
    for ln in lines[1:]:
        # porcelain v1: `XY path` / `XY old -> new`（取 new 侧）
        if len(ln) > 3:
            p = ln[3:].strip().strip('"')
            if " -> " in p:
                p = p.split(" -> ")[-1].strip().strip('"')
            if p:
                dirty.add(p.replace("\\", "/"))
    return base, dirty, ""


def _is_baseline_dirty(path: str, dirty: set[str]) -> bool:
    """Match both file-level and legacy directory-level baseline entries."""
    if path in dirty:
        return True
    return any(entry.endswith("/") and path.startswith(entry) for entry in dirty)


def _diff_since(base: str, repo_root: Path) -> set[str] | None:
    r = subprocess.run(
        ["git", "diff", "--name-only", base],
        capture_output=True, text=True, cwd=repo_root, timeout=60,
    )
    if r.returncode != 0:
        print(colored("Error: git diff --name-only %s 失败: %s"
                      % (base, (r.stderr or "").strip()), Colors.RED), file=sys.stderr)
        return None
    return {ln.strip().replace("\\", "/") for ln in r.stdout.splitlines() if ln.strip()}


def _worktree_changes(repo_root: Path) -> set[str] | None:
    """Return paths that still differ from HEAD, including untracked files."""
    tracked = subprocess.run(
        ["git", "diff", "--name-only", "HEAD"],
        capture_output=True, text=True, cwd=repo_root, timeout=60,
    )
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        capture_output=True, text=True, cwd=repo_root, timeout=60,
    )
    if tracked.returncode != 0 or untracked.returncode != 0:
        print(colored("Error: failed to collect current HEAD-to-worktree paths", Colors.RED),
              file=sys.stderr)
        return None
    return {
        line.strip().replace("\\", "/")
        for output in (tracked.stdout, untracked.stdout)
        for line in output.splitlines()
        if line.strip()
    }


def _pending_since(base: str, repo_root: Path) -> set[str] | None:
    """Return baseline-era paths that still need attribution in the worktree.

    Commits made by parallel Tasks after ``base`` are historical changes, but
    once their paths equal current HEAD they are no longer pending work for the
    current Task. Untracked paths are included even without intent-to-add.
    """
    historical = _diff_since(base, repo_root)
    pending = _worktree_changes(repo_root)
    if historical is None or pending is None:
        return None
    return (historical | pending) & pending


def _task_rel(task_dir: Path, repo_root: Path) -> str | None:
    try:
        return task_dir.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return None


def cmd_reconcile(task_dir: Path | str) -> int:
    """G4 对账：git diff（自基线）vs implement.md 改动清单，双向差集。

    - 无 implement.md → exit 1（无对账基准）
    - 无 baseline.txt → exit 0 + 警告（旧任务，跳过对账）
    - 清单外改动 → exit 1 逐文件列出（G4：无条件还原或补清单）
    - 清单内未动 → 仅警告（G4：实施方解释）
    - 缺「自报改动预算」节 → exit 1 + 可粘贴补节模板（批次5 收紧）
    - {TASK_DIR}/ 自身路径白名单豁免
    """
    if gates_off():
        print(colored("TRELLIS_GATES_OFF=1 — 跳过对账（纯提示词模式）", Colors.YELLOW))
        return 0

    task_dir = Path(task_dir)
    repo_root = get_repo_root()

    # phase=finishing：gates_off 检查之后、判定之前写入（不论判定结果，design C-C1）
    _mark_phase_finishing(task_dir)

    impl_path = task_dir / "implement.md"
    if not impl_path.is_file():
        print(colored("Error: 无对账基准——implement.md 不存在（G4：任何任务派发实施前必须存在 implement.md）",
                      Colors.RED), file=sys.stderr)
        return 1

    base, dirty, err = _load_baseline(task_dir)
    if base is None:
        if err == "no-baseline":
            print(colored("Warning: 无 baseline.txt，跳过对账（旧任务）。新任务由 task.py start 自动写入。",
                          Colors.YELLOW))
            return 0
        print(colored("Error: %s" % err, Colors.RED), file=sys.stderr)
        return 1

    changed = _pending_since(base, repo_root)
    if changed is None:
        return 1

    task_rel = _task_rel(task_dir, repo_root)

    def _whitelisted(p: str) -> bool:
        return bool(task_rel) and (p == task_rel or p.startswith(task_rel + "/"))

    effective = {p for p in changed if not _is_baseline_dirty(p, dirty) and not _whitelisted(p)}
    declared = parse_change_list(impl_path)
    # 多任务感知：枚举其他 active task 清单，拆 extra 为「无主」与「并行 task」两类
    other_declared, tasks_no_impl = collect_active_task_declared(repo_root, exclude=task_dir)

    # D1 当前优先：先减当前 declared，再判其他 task declared
    extra_self = sorted(effective - declared - other_declared)      # 无主 = 真漂移
    extra_other = sorted((effective - declared) & other_declared)   # 其他 active task 清单内
    undone = sorted(declared - changed)

    if undone:
        print(colored("Warning: 清单内未动的文件（实施方需说明哪条没做、为什么）：", Colors.YELLOW))
        for p in undone:
            print(colored("  - %s" % p, Colors.YELLOW))

    if extra_self:
        print(colored("Error: 清单外改动（不属于任何 active task 清单，G4：还原或补清单）：",
                      Colors.RED), file=sys.stderr)
        for p in extra_self:
            print(colored("  + %s" % p, Colors.RED), file=sys.stderr)
        return 1

    # 软提示（不拦截）：并行任务 work + 其他 active task 缺 implement.md
    if extra_other:
        print(colored("ℹ 并行任务 work %d 文件（属其他 active task 清单，已忽略）：" % len(extra_other),
                      Colors.CYAN))
        for p in extra_other[:10]:
            print(colored("  ~ %s" % p, Colors.CYAN))
    if tasks_no_impl:
        print(colored("ℹ task %s 无 implement.md，其改动若存在将算未管理" % ", ".join(tasks_no_impl),
                      Colors.YELLOW))

    # --- 行数对账（批次3 numstat，G4 自报制：实测 > 自报×1.5 → exit 1）---
    budget = parse_budget_lines(impl_path)
    if budget is None:
        print(colored("Error: implement.md 缺「自报改动预算」节（或节内未匹配到行数）——"
                      "G4 轻量两节缺一不可。把以下两行粘贴进 implement.md 后重跑：",
                      Colors.RED), file=sys.stderr)
        print("## 自报改动预算", file=sys.stderr)
        print("约 N 行 diff(超 1.5 倍时停下说明)", file=sys.stderr)
        return 1
    else:
        stats = _numstat_since(base, repo_root)
        if stats is None:
            return 1
        # 行数 actual 只统计当前 task declared 清单内 且 非dirty 非whitelisted 文件。
        # 必须保留原 dirty/whitelisted 过滤——单任务等价性前提（design §5.1 / G8-2 条目 2）：
        # stats keys 含 dirty/whitelisted 文件，仅加 `p in declared` 会纳入它们 →
        # 单任务下 actual 变大，可能从通过变 exit 1，违反 prd.md:59。
        # 注意：用 `p not in dirty`（精确匹配），与哨兵 _drift_sentry 单源一致（G4）。
        actual = sum(n for p, n in stats.items()
                     if p in declared
                     and not _is_baseline_dirty(p, dirty)
                     and not _whitelisted(p))
        if actual > budget * 1.5:
            print(colored("Error: 自报 %d 行，实测 %d 行（>1.5×）——更新 implement.md 自报预算并说明，"
                          "或确认清单后重跑" % (budget, actual), Colors.RED), file=sys.stderr)
            return 1
        print(colored("✓ 行数对账通过：实测 %d 行 ≤ 自报 %d 行 ×1.5" % (actual, budget),
                      Colors.GREEN))

    print(colored("✓ reconcile 通过：%d 个改动文件均在清单内（基线 %s）"
                  % (len(effective), base[:8]), Colors.GREEN))
    return 0


# =============================================================================
# complete（状态机缺失路径）
# =============================================================================

def _task_lua_files(task_dir: Path, repo_root: Path) -> tuple[list[str], bool]:
    """Return current-Task Lua paths and whether a usable baseline exists."""
    base, dirty, _err = _load_baseline(task_dir)
    if base is None:
        return [], False
    changed = _pending_since(base, repo_root)
    if changed is None:
        raise RuntimeError("git diff failed while collecting Task Lua files")
    declared = parse_change_list(task_dir)
    return [
        str(repo_root / path)
        for path in sorted(changed)
        if path in declared and not _is_baseline_dirty(path, dirty) and path.endswith(".lua")
        and (repo_root / path).is_file()
    ], True


def cmd_complete(task_dir: Path | str) -> int:
    """reconcile + 改动集 .lua lint 全过 → task.json status=completed。

    与 `task.py finish`（仅清会话指针，状态不变）不同：complete 是状态机
    in_progress → completed 的唯一校验入口（archive 要求 completed/review）。
    """
    task_dir = Path(task_dir)
    repo_root = get_repo_root()
    task_json_path = task_dir / FILE_TASK_JSON

    data = read_json(task_json_path) if task_json_path.is_file() else None
    if not data:
        print(colored("Error: task.json 不存在或不可读: %s" % task_json_path, Colors.RED),
              file=sys.stderr)
        return 1

    if gates_off():
        print(colored("TRELLIS_GATES_OFF=1 — 跳过校验，直接置 completed（纯提示词模式）",
                      Colors.YELLOW))
    else:
        rc = cmd_reconcile(task_dir)
        if rc != 0:
            print(colored("complete: reconcile 未通过，status 不变", Colors.RED), file=sys.stderr)
            return 1

        # 改动集中的 .lua 跑契约 lint（无基线时改动集未知 → 跳过并注明）
        try:
            lua_files, has_baseline = _task_lua_files(task_dir, repo_root)
        except RuntimeError as exc:
            print(colored("complete: %s" % exc, Colors.RED), file=sys.stderr)
            return 1
        if not has_baseline:
            print(colored("complete: 无基线，改动集未知——lint 跳过（旧任务）", Colors.YELLOW))

        if lua_files:
            lint = repo_root / "tools" / "lua_contract_lint.py"
            if not lint.is_file():
                # Lua lint is an optional GMod-profile concern (design §6).
                # Generic dist projects have no lua_contract_lint.py — skip
                # rather than crash the subprocess. GMod projects that want
                # the gate install it via add:gmod.
                print(colored(
                    "complete: 改动集含 .lua 但 tools/lua_contract_lint.py 不存在"
                    "——lint 跳过（GMod 项目可通过 add:gmod 启用）", Colors.YELLOW))
            else:
                r = subprocess.run(
                    [sys.executable, str(lint), *lua_files],
                    capture_output=True, text=True, cwd=repo_root, timeout=300,
                )
                if r.stdout:
                    print(r.stdout.rstrip())
                if r.returncode != 0:
                    if r.stderr:
                        print(r.stderr.rstrip(), file=sys.stderr)
                    print(colored("complete: lua_contract_lint E 级未过，status 不变", Colors.RED),
                          file=sys.stderr)
                    return 1
        elif has_baseline:
            print("complete: 改动集无 .lua，lint 跳过")

    data["status"] = "completed"
    # phase=finishing（design C-C1）：非 gates_off 路径已由 cmd_reconcile 写入，
    # 此处同步进 data 快照防止覆写丢失；gates_off 路径由本行落盘。
    data["phase"] = "finishing"
    if not write_json(task_json_path, data):
        print(colored("Error: task.json 写入失败", Colors.RED), file=sys.stderr)
        return 1
    print(colored("✓ Status → completed: %s" % task_dir.name, Colors.GREEN))
    return 0
