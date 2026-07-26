# GMod 工作流扩展：Phase 2.5 测试

> GMod 项目在通用 Trellis workflow（Phase 1 Plan / Phase 2 Execute / Phase 3 Finish）基础上，Phase 2 与 Phase 3 之间插入 **Phase 2.5 测试**（五层验证矩阵）。
>
> dist 用上游 `@mindfoldhq/trellis` 通用 workflow（不 fork），Phase 2.5 作为 GMod profile 的扩展约定，由本文件 + `testing-layers.md` + `testing-guide.md` 定义。

## Phase 2.5 定位

```
Phase 1: Plan     → 规划产物（prd / design / implement）
Phase 2: Execute  → trellis-implement 实现 + trellis-check 质量检查
Phase 2.5: Test   → 五层验证矩阵（GMod 特有，本文件）
Phase 3: Finish   → spec 更新 + commit + archive
```

## 五层验证矩阵

Phase 2.5 跑五层验证（详见 [testing-layers.md](./testing-layers.md)）：

| 层 | 子层 | 工具 | srcds | 门禁 |
|---|---|---|---|---|
| **L1** 静态+模拟 | L1a LuaLS | `luals_check.py` + `.luarc.json` | 不需要 | 软引导 |
| | L1b Rust 引擎 | `glua_sim_runner.py` | 不需要 | 硬阻塞（high anomaly） |
| | L1c 纯函数 | LuaJIT `dofile` + 断言 | 不需要 | 软引导 |
| | L1d lint | `lua_contract_lint.py` | 不需要 | 硬阻塞（E 级，pre-commit） |
| **L2** 隔离运行时 | — | GLuaTest 本机 `<local_srcds>` | 本机 srcds | 硬阻塞（FAIL=真 bug） |
| **L3** 生产 | — | `probe_orchestrator.py` + `<testserver>` | 远程 testserver | 硬阻塞 |
| **U轨**（可选） | — | 声明式 UI 框架几何 probe | 本机 srcds（L2 客户端） | 硬阻塞（同 C 轨） |

## 何时跑

- Phase 2 `trellis-check` 通过后、Phase 3 收尾前
- 改了 `.lua` 逻辑 / 技能 / 游戏行为 → **必跑**
- 文档 / 注释 / 配置 / 版本号 / 紧急热修 → 豁免（热修事后补测）
- 决策树（改了什么 → 走哪条）见 [testing-guide.md](./testing-guide.md)

## 门禁总则

- **L1 全层不需 srcds**（ms 级，commit 前跑）
- **L2 需本机 srcds**（分钟级，按需）
- **L3 需远程 testserver**（秒级，和 prod 同构，按需）
- L1d lint E 级 + L1b high anomaly + L3 probe FAIL = 硬阻塞，必须修才进 Phase 3

## 核心信条

> mock 假环境与真机 GMod 行为不一致 → 测了不可信 → 凡沾 GMod 的一律真机；零 GMod 依赖的纯函数本地 LuaJIT。

详见 [testing-guide.md](./testing-guide.md)。
