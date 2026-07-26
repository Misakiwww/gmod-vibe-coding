#!/usr/bin/env python3
"""console_probe_summary.py — console.log probe 相关行预处理分类工具。

读 testserver console.log(远程 grep,非本地拉全量)→ 按 PROBE_RUN_START 分段 →
分类 probe_result/probe_fail/lua_error/run_marker → 输出紧凑 markdown 摘要。

目的:减少 LLM 读 console.log 的 token 消耗(全量 ~56KB/~14k token → 摘要 <1KB)。

用法:
    python tools/console_probe_summary.py                    # 读最新 run(默认 testserver)
    python tools/console_probe_summary.py --all-runs         # 所有 run 分段摘要
    python tools/console_probe_summary.py --alias prodserver  # 指定服务器
    python tools/console_probe_summary.py --log-path /path/to/console.log  # 显式覆盖路径
    python tools/console_probe_summary.py --raw              # 原始 probe 行(不分类)

默认 console.log 路径按 alias 推断(见 DEFAULT_LOG_PATHS);--log-path 可显式覆盖。
生产服路径因部署而异,请用 --log-path 指定,勿依赖默认值。

依赖:tools/mcp_ssh 的 SessionManager(复用 SSH 连接)。
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# 复用项目 SSH 工具
sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcp_ssh.session_manager import SessionManager  # noqa: E402

# probe 相关行的前缀(grep 过滤用,避开 gluapack/stage 加载噪音)
PROBE_GREP_PATTERN = r"PROBE_RUN_START|PROBE:|PROBE_STACK:|BLUEPRINT_PROBE:|BLUEPRINT_PROBE_FAIL|\[probe\]|PROBE_STATE:|OnLuaError|attempt to"

# 默认 console.log 路径(按 alias 推断)。路径因部署而异,请用 --log-path 覆盖。
# testserver 指向本地/常规测试部署示例;prod 路径必须由 --log-path 显式提供。
DEFAULT_LOG_PATHS: dict[str, str] = {
    "testserver": "/data/my-test-server/garrysmod/console.log",
}

# 分类正则
RE_RUN_START = re.compile(r"=== PROBE_RUN_START (\S+) (\S+) ===")
RE_PROBE_FINAL = re.compile(r"^(?:BLUEPRINT_)?PROBE:\s*(PASS|FAIL)", re.MULTILINE)
RE_PROBE_FAIL_DETAIL = re.compile(r"BLUEPRINT_PROBE_FAIL\s+id=(\S+)\s+kind=(\S+)\s+detail=(.+)")
RE_PROBE_STACK = re.compile(r"PROBE_STACK:\s*(.+)")
RE_LUA_ERROR = re.compile(r"Lua error:\s*(.+)")


@dataclass
class RunSummary:
    """单个 probe run 的摘要。"""
    timestamp: str = ""
    probe_file: str = ""
    lines: list[str] = field(default_factory=list)
    verdict: str = ""  # PASS / FAIL / (空=未完成)
    fail_details: list[dict] = field(default_factory=list)
    lua_errors: list[str] = field(default_factory=list)
    stacks: list[str] = field(default_factory=list)
    probe_markers: list[str] = field(default_factory=list)  # PROBE_STATE / [probe] 等


def fetch_probe_lines(alias: str, log_path: str | None = None) -> list[str]:
    """远程 grep console.log 提取 probe 相关行(不拉全量 log)。

    log_path: 显式 console.log 路径;None 时按 alias 查 DEFAULT_LOG_PATHS。
    """
    sm = SessionManager()
    sid = sm.connect(alias, timeout=30)
    if not log_path:
        log_path = DEFAULT_LOG_PATHS.get(alias, "console.log")
    # grep -E 提取 probe 行(远端执行,只回传匹配行)
    res = sm.exec(sid, f'grep -nE "{PROBE_GREP_PATTERN}" "{log_path}" 2>/dev/null || true', timeout=30)
    sm.disconnect(sid)
    stdout = res.get("stdout", "")
    if not stdout.strip():
        return []
    # grep -n 输出格式: 行号:内容;去掉行号前缀
    lines = []
    for ln in stdout.splitlines():
        # 去掉 "12345:" 前缀
        idx = ln.find(":")
        if idx > 0 and ln[:idx].isdigit():
            lines.append(ln[idx + 1:])
        else:
            lines.append(ln)
    return lines


def parse_runs(lines: list[str]) -> list[RunSummary]:
    """按 PROBE_RUN_START 标记分段。无标记的行归入一个 "pre-run" 段。"""
    runs: list[RunSummary] = []
    current = RunSummary(timestamp="(pre-run)", probe_file="")
    for ln in lines:
        stripped = ln.strip()
        m = RE_RUN_START.search(stripped)
        if m:
            # 保存前一段
            if current.lines:
                runs.append(current)
            current = RunSummary(timestamp=m.group(1), probe_file=m.group(2))
            current.lines.append(stripped)
            continue
        current.lines.append(stripped)
    if current.lines:
        runs.append(current)
    return runs


def classify_run(run: RunSummary) -> None:
    """对单个 run 的行分类。"""
    for ln in run.lines:
        # run marker
        if "PROBE_RUN_START" in ln:
            continue
        # final verdict
        m = RE_PROBE_FINAL.search(ln)
        if m:
            if "client:" in ln:
                run.verdict = m.group(1) + " (client)"
            else:
                run.verdict = m.group(1)
            run.probe_markers.append(ln)
            continue
        # fail detail
        m = RE_PROBE_FAIL_DETAIL.search(ln)
        if m:
            run.fail_details.append({"id": m.group(1), "kind": m.group(2), "detail": m.group(3)})
            continue
        # stack
        m = RE_PROBE_STACK.search(ln)
        if m:
            run.stacks.append(m.group(1))
            continue
        # lua error
        m = RE_LUA_ERROR.search(ln)
        if m:
            run.lua_errors.append(m.group(1))
            continue
        # other probe marker ([probe] / PROBE_STATE)
        run.probe_markers.append(ln)


def format_summary(runs: list[RunSummary], all_runs: bool) -> str:
    """输出紧凑 markdown 摘要。"""
    out = []
    # 只展示最新 run(除非 --all-runs)
    show = runs if all_runs else (runs[-1:] if runs else [])
    if not show:
        return "[console_probe_summary] 无 probe 相关行(console.log 无 PROBE 标记)"
    out.append(f"# console probe 摘要({'全部 runs' if all_runs else '最新 run'})\n")
    for run in show:
        out.append(f"## run {run.timestamp} | {run.probe_file or '(未知)'}")
        verdict_str = run.verdict or "(未完成/超时)"
        out.append(f"- **verdict**: {verdict_str}")
        if run.lua_errors:
            out.append(f"- **lua_errors** ({len(run.lua_errors)}):")
            for e in run.lua_errors[:5]:
                out.append(f"  - {e[:120]}")
        if run.fail_details:
            out.append(f"- **fail_details** ({len(run.fail_details)}):")
            for d in run.fail_details[:10]:
                out.append(f"  - id={d['id']} kind={d['kind']} detail={d['detail'][:100]}")
        if run.stacks:
            out.append(f"- **stacks** ({len(run.stacks)}):")
            for s in run.stacks[:3]:
                out.append(f"  - {s[:150]}")
        if run.probe_markers:
            out.append(f"- **markers** ({len(run.probe_markers)}):")
            for m in run.probe_markers[:8]:
                out.append(f"  - {m[:120]}")
        out.append("")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--alias", default="testserver", help="服务器别名(默认 testserver)")
    parser.add_argument("--log-path", default=None, help="显式 console.log 路径(覆盖 alias 默认;生产服必填)")
    parser.add_argument("--all-runs", action="store_true", help="展示所有 run(默认只最新)")
    parser.add_argument("--raw", action="store_true", help="原始 probe 行(不分类)")
    args = parser.parse_args()

    lines = fetch_probe_lines(args.alias, log_path=args.log_path)
    if not lines:
        print("[console_probe_summary] 无 probe 相关行")
        return 0

    if args.raw:
        for ln in lines:
            print(ln)
        return 0

    runs = parse_runs(lines)
    for r in runs:
        classify_run(r)
    print(format_summary(runs, args.all_runs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
