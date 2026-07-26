#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GMod 标准化测试运行器 (Phase 2.5 测试阶段).

形态模型 (B3 砍 mock 后, 详见 .trellis/spec/guides/testing-guide.md):
  A. 纯 Lua spec    — 零 GMod 依赖纯函数, 本地 LuaJIT (GMod 同款引擎) 跑
  C. in-game probe  — 沾 GMod 的逻辑, 人工到 test 服跑 (本运行器不执行, 仅 probe-collect 汇总)

本运行器只负责形态 A 的本地执行 + 形态 C 的人工结果汇总.
历史 25 个 tests/test_*.py (Python+mock) 标 legacy, 默认跳过 (--legacy-mock 显式跑).

子命令:
  (默认)                          跑零依赖 tests/*_spec.lua (grep 守门后)
  --legacy-mock                   显式跑历史 tests/test_*.py
  probe-collect <file|line>       解析 probe 末行 PROBE: PASS/FAIL 汇入报告
  --help                          帮助

grep 守门: 跑 spec 前扫描 spec 自身 + 它 dofile 的被测模块的 GMod 全局.
  - spec 自身命中 (除 Color/color_white/math.* 纯数据 stub) -> SKIP + 提示转 probe
  - 被测模块命中 -> WARN (不拒, 文件级无法区分被测函数纯/不纯)
防 "伪纯函数" (悄悄沾 GMod 却当纯函数本地跑).

退出码: 有 FAIL -> 1; 否则 0.
纯 stdlib: argparse/subprocess/glob/re/sys. 无第三方依赖.
"""

from __future__ import annotations

import argparse
import glob
import os
import re
import subprocess
import sys

# ── GMod 全局白名单 (命中即视为依赖) ──────────────────────────────────
# 经实测校准 (见 research/gmod-debug-channels.md + design.md §2).
# 含: 玩家/实体方法入口, hook/timer/net, 构造器, 时间, 资源, UI, 渲染, 等.
_GMOD_GLOBAL_RE = re.compile(
    r"Player\(|hook\.|timer\.|net\.|IsValid|SERVER|CLIENT|util\.|surface\.|"
    r"draw\.|team\.|ents\.|concommand\.|cvars\.|engine\.|game\.|Color\(|"
    r"color_white|Angle\(|Vector\(|Material\(|sound\.|Sound\(|CurTime|"
    r"RealTime|FrameTime|resource\.|file\.|sql\.|gui\.|input\.|vgui\.|"
    r"render\.|cam\.|PrintMessage|notification"
)

# spec 自身允许的 "纯数据 stub" (不算 GMod 依赖) — 这些是 spec 为了让模块能 load
# 而提供的最小纯实现, 本身不依赖 GMod 运行时.
_PURE_STUB_RE = re.compile(
    r"Color\s*=\s*Color\s*or\s*function|"
    r"color_white\s*=\s*color_white\s*or|"
    r"math\.(Clamp|Round)\s*=\s*math\.(Clamp|Round)\s*or\s*function"
)

# dofile(...) 参数提取 (确定被测模块路径)
_DOFILE_RE = re.compile(r'dofile\s*\(\s*["\']([^"\']+)["\']\s*\)')

# probe 末行协议
# 注意: 状态与 reason 之间的分隔用 [ \t]* 而非 \s* — \s* 会跨行吞掉换行,
# 导致 "PROBE: PASS\nPROBE: FAIL x" 被误匹配成单条 PASS(reason="PROBE: FAIL x"),
# 漏掉后续 FAIL 行。限定为同行空白避免跨行吞噬。
_PROBE_RE = re.compile(r"^[ \t]*PROBE:[ \t]*(PASS|FAIL)[ \t]*(.*)$", re.MULTILINE)
# 双轨制:MANUAL 行与 PROBE 同构,分轨计数。纯 PROBE 输入的输出逐字节不变。
_MANUAL_RE = re.compile(r"^[ \t]*MANUAL:[ \t]*(PASS|FAIL)[ \t]*(.*)$", re.MULTILINE)
# 三轨制:UI_PROBE 行(UI 几何断言;与 PROBE 同构,分轨计数)。
# 纯 PROBE 输入的输出逐字节不变(仅在输入含 UI_PROBE 行时输出该轨)。
_UI_PROBE_RE = re.compile(r"^[ \t]*UI_PROBE:[ \t]*(PASS|FAIL)[ \t]*(.*)$", re.MULTILINE)

# Lua 解释器探测顺序 (GMod 用 LuaJIT, 本地优先 luajit)
_LUA_CANDIDATES = ["luajit", "lua", "lua5.1"]


def _find_lua() -> str | None:
    """返回可用的 Lua 解释器可执行名, 无则 None."""
    for cand in _LUA_CANDIDATES:
        try:
            r = subprocess.run(
                [cand, "-v"], capture_output=True, text=True, timeout=5
            )
            if r.returncode == 0 or r.stderr:
                # luajit -v 把版本打到 stderr 也能用
                return cand
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
    return None


def _scan_gmod_globals(path: str) -> list[str]:
    """扫描文件, 返回命中的 GMod 全局片段 (去重保序). 空 = 零依赖."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    hits = _GMOD_GLOBAL_RE.findall(text)
    # 去重保序
    seen: set[str] = set()
    uniq: list[str] = []
    for h in hits:
        if h not in seen:
            seen.add(h)
            uniq.append(h)
    return uniq


def _strip_lua_comment(line: str) -> str:
    """剥离 Lua 行注释 (-- ...). 保留 --[[ 块注释边界处理简化为单行."""
    # 注意: --[[ ]] 多行块注释此处简化; 对守门足够 (绝大多数 GMod 调用在代码行)
    idx = line.find("--")
    if idx == -1:
        return line
    # 排除字符串内的 -- (简化: 若 -- 前有奇数个未配对引号, 视为字符串内, 不剥)
    # 对守门场景, 保守起见: 只剥 -- 前面没有引号 或 引号已配对的情况
    before = line[:idx]
    if before.count('"') % 2 == 0 and before.count("'") % 2 == 0:
        return before
    return line


def _spec_self_gmod_hits(spec_path: str) -> list[str]:
    """spec 自身的 GMod 命中, 扣除注释行/纯数据 stub 行/dofile 路径行."""
    try:
        with open(spec_path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return []
    hits: list[str] = []
    for raw in lines:
        line = _strip_lua_comment(raw)
        # 跳过 dofile("...") 路径行 (路径里的 draw.lua 不是 API 调用)
        if _DOFILE_RE.search(line):
            continue
        if _PURE_STUB_RE.search(line):
            continue  # 纯数据 stub, 不算
        m = _GMOD_GLOBAL_RE.findall(line)
        for g in m:
            if g not in hits:
                hits.append(g)
    return hits


def _find_dofile_targets(spec_path: str) -> list[str]:
    """从 spec 里提取 dofile("...") 的被测模块路径 (相对 repo 根)."""
    try:
        with open(spec_path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    return _DOFILE_RE.findall(text)


def _run_lua_spec(lua_bin: str, spec_path: str) -> tuple[str, str, int]:
    """跑一个 lua spec, 返回 (stdout, stderr, returncode)."""
    try:
        r = subprocess.run(
            [lua_bin, spec_path], capture_output=True, text=True, timeout=30
        )
        return r.stdout, r.stderr, r.returncode
    except subprocess.TimeoutExpired:
        return "", "TIMEOUT (>30s)", 124
    except OSError as e:
        return "", f"exec error: {e}", 127


def cmd_default(args, repo_root: str) -> int:
    """默认: 跑零依赖 tests/*_spec.lua (grep 守门后)."""
    lua_bin = _find_lua()
    specs = sorted(
        p for p in glob.glob("tests/*_spec.lua", root_dir=repo_root)
        if "_template" not in p
    )
    # 用相对 repo_root 的路径执行
    spec_paths = [os.path.join(repo_root, p) for p in specs]

    if not lua_bin:
        print("[!] 未找到 luajit/lua 解释器, 形态 A 全部 SKIP. 路径探测:", _LUA_CANDIDATES)
    if not spec_paths:
        print("[i] 无 tests/*_spec.lua 可跑.")

    passed: list[str] = []
    failed: list[tuple[str, str]] = []
    skipped: list[tuple[str, str]] = []
    warnings: list[tuple[str, str]] = []

    for sp in spec_paths:
        rel = os.path.relpath(sp, repo_root)
        name = os.path.basename(sp)

        # grep 守门: spec 自身
        self_hits = _spec_self_gmod_hits(sp)
        if self_hits:
            skipped.append((rel, f"spec 自身沾 GMod 全局: {self_hits} -> 转 probe (形态 C)"))
            continue

        # grep 守门: 被测模块 (WARN, 不拒)
        for tgt in _find_dofile_targets(sp):
            tgt_full = os.path.join(repo_root, tgt) if not os.path.isabs(tgt) else tgt
            if os.path.exists(tgt_full):
                tgt_hits = _scan_gmod_globals(tgt_full)
                if tgt_hits:
                    warnings.append(
                        (rel, f"被测模块 {tgt} 含 GMod 全局 {tgt_hits[:4]} — 仅当被测函数本身不碰时可信, 否则转 probe")
                    )

        if not lua_bin:
            skipped.append((rel, "luajit/lua 缺失"))
            continue

        out, err, rc = _run_lua_spec(lua_bin, sp)
        # 末行 : ok 判定
        out_stripped = out.strip()
        last_line = out_stripped.splitlines()[-1] if out_stripped else ""
        if rc == 0 and last_line.endswith(": ok"):
            passed.append(rel)
        else:
            detail = (err.strip().splitlines()[-1] if err.strip() else "") or out_stripped[-200:]
            failed.append((rel, detail))

    _print_summary(passed, failed, skipped, warnings, legacy_skipped=None)
    return 1 if failed else 0


def cmd_legacy_mock(args, repo_root: str) -> int:
    """显式跑历史 tests/test_*.py (标 legacy)."""
    py_tests = sorted(
        p for p in glob.glob("tests/test_*.py", root_dir=repo_root)
        if "_template" not in p
    )
    if not py_tests:
        print("[i] 无 tests/test_*.py (legacy).")
        return 0

    # 用 unittest discovery 跑单个目录
    tests_dir = os.path.join(repo_root, "tests")
    print(f"[i] 跑 legacy mock 测试: {len(py_tests)} 个 (tests/test_*.py)")
    try:
        r = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", tests_dir,
             "-p", "test_*.py", "-v"],
            cwd=repo_root, capture_output=True, text=True, timeout=180,
        )
        print(r.stdout[-2000:])
        if r.stderr:
            # unittest 把详细输出打到 stderr
            tail = r.stderr.strip().splitlines()[-5:]
            for line in tail:
                print("  " + line)
        return r.returncode
    except subprocess.TimeoutExpired:
        print("[!] legacy mock 测试超时 (>180s)")
        return 1
    except OSError as e:
        print(f"[!] exec error: {e}")
        return 1


def cmd_probe_collect(args, repo_root: str) -> int:
    """解析 probe 末行 PROBE: PASS/FAIL 汇入报告."""
    arg = args.target
    content = ""
    # arg 可能是末行字符串, 也可能是含 PROBE: 行的文件路径
    if os.path.isfile(arg):
        try:
            with open(arg, encoding="utf-8", errors="replace") as f:
                content = f.read()
        except OSError as e:
            print(f"[!] 读文件失败 {arg}: {e}")
            return 2
    else:
        content = arg

    matches = _PROBE_RE.findall(content)
    manual_matches = _MANUAL_RE.findall(content)
    ui_matches = _UI_PROBE_RE.findall(content)
    if not matches and not manual_matches and not ui_matches:
        print(f'[!] 未找到 PROBE: / MANUAL: / UI_PROBE: 行')
        print(f'    输入: {arg[:100]}{"..." if len(arg) > 100 else ""}')
        return 2

    passed = failed = 0
    for status, reason in matches:
        if status == "PASS":
            passed += 1
            print(f"[probe] PASS")
        else:
            failed += 1
            print(f"[probe] FAIL — {reason.strip()}")

    # MANUAL 分轨(仅在输入含 MANUAL 行时输出,纯 PROBE 输入逐字节不变)
    m_passed = m_failed = 0
    has_manual = bool(manual_matches)
    if has_manual:
        for status, reason in manual_matches:
            if status == "PASS":
                m_passed += 1
                print(f"[manual] PASS")
            else:
                m_failed += 1
                print(f"[manual] FAIL — {reason.strip()}")

    # UI_PROBE 分轨(仅在输入含 UI_PROBE 行时输出)
    bp_passed = bp_failed = 0
    has_ui_probe = bool(ui_matches)
    if has_ui_probe:
        for status, reason in ui_matches:
            if status == "PASS":
                bp_passed += 1
                print(f"[ui] PASS")
            else:
                bp_failed += 1
                print(f"[ui] FAIL — {reason.strip()}")

    print("\n===== Probe Summary =====")
    print(f"PASS: {passed}  FAIL: {failed}", end="")
    if has_manual:
        print(f"  |  MANUAL PASS: {m_passed}  FAIL: {m_failed}", end="")
    if has_ui_probe:
        print(f"  |  UI PASS: {bp_passed}  FAIL: {bp_failed}", end="")
    print()
    return 1 if (failed or m_failed or bp_failed) else 0


def _print_summary(passed, failed, skipped, warnings, legacy_skipped=None):
    """统一汇总输出."""
    print("\n===== Test Summary =====")
    print(f"PASS: {len(passed)}  FAIL: {len(failed)}  SKIP: {len(skipped)}", end="")
    if legacy_skipped is not None:
        print(f"  (LEGACY-MOCK skipped: {legacy_skipped})", end="")
    print()

    if failed:
        print("\n[FAILURES]")
        for path, detail in failed:
            print(f"  - {path}")
            print(f"      {detail}")
    if skipped:
        print("\n[SKIPPED]")
        for path, reason in skipped:
            print(f"  - {path} — {reason}")
    if warnings:
        print("\n[WARN — 被测模块沾 GMod, 自行确认被测函数是否纯]")
        for path, msg in warnings:
            print(f"  - {path} — {msg}")


def main():
    parser = argparse.ArgumentParser(
        prog="run_tests",
        description="GMod 标准化测试运行器 (Phase 2.5). 默认跑零依赖 lua spec (grep 守门后).",
    )
    sub = parser.add_subparsers(dest="cmd")

    # 默认模式无需额外参数; --legacy-mock 是 flag
    parser.add_argument(
        "--legacy-mock", action="store_true",
        help="显式跑历史 tests/test_*.py (默认跳过, 标 legacy)",
    )

    p_probe = sub.add_parser(
        "probe-collect", help="解析 probe 末行 PROBE: PASS/FAIL 汇入报告"
    )
    p_probe.add_argument("target", help='末行字符串 (如 "PROBE: PASS") 或含 PROBE: 行的文件路径')

    args = parser.parse_args()
    repo_root = os.getcwd()

    if args.cmd == "probe-collect":
        sys.exit(cmd_probe_collect(args, repo_root))
    elif args.legacy_mock:
        sys.exit(cmd_legacy_mock(args, repo_root))
    else:
        sys.exit(cmd_default(args, repo_root))


if __name__ == "__main__":
    main()
