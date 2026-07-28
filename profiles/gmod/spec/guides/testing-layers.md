# Testing Layers (GMod)

Standardized verification layering for GMod Lua development. From millisecond static checks before commit to production verification.

Readers: developer self-check, trellis-check agent, design phase.

> Related: [testing-guide](./testing-guide.md) (probe orchestrator run modes), [gmod-guardrails](./gmod-guardrails.md) (G1 core-file protection + G2 traps).

---

## Three-layer verification system

```
L1 static + simulation     L2 isolated runtime      L3 production
(commit pre, ms)           (on-demand, min)         (on-demand, sec)
     |                         |                         |
no srcds needed             local srcds               remote testserver
                            (<local_srcds>)           (same structure as prod)
```

### Naming clarification

There are **two independent L1/L2/L3 axes** in a project — do not conflate them:

| Term | Meaning | Source |
|---|---|---|
| **Verification layer L1/L2/L3** | Test stratification defined on this page (static → isolated → production) | This doc |
| **Probe level L1/L2/L3** | Run mode of probe_orchestrator (headless → client → closed-loop) | testing-guide.md |

When this doc says "L1/L2/L3" it means **verification layer**. Probe run levels are described in testing-guide.md as "headless/client/closed-loop".

---

## L1 — static + simulation (commit pre, ms)

**Definition**: verification that does not require a running srcds. Four sub-layers each cover an orthogonal dimension, dispatched uniformly by trellis-check / pre-commit.

### L1a — LuaLS static analysis

| Item | Content |
|---|---|
| **Tool** | `lua-language-server --check` (LuaLS 3.18.2) |
| **Wrapper** | `python tools/luals_check.py` |
| **Principle** | workspace-level cross-file symbol analysis: scans all `.lua`, builds a global symbol table, detects undefined-global / type-mismatch / nil-call / goto, etc. |
| **What it replaced** | E2 (crossfile) and W3 (goto) of `lua_contract_lint.py` — LuaLS is a superset |
| **Config** | `.luarc.json` (LuaJIT runtime + 120+ GMod globals + glua-api-snippets type library + GLua syntax false-positive suppression) |
| **GMod type library** | `library/glua-api-snippets/` (271 GMod API type definitions, downloaded from luttje/glua-api-snippets releases, gitignored) |
| **Install** | `winget install LuaLS.lua-language-server` |
| **Run** | `python tools/luals_check.py` (full) / `--staged` (report staged files only) / `--checklevel Error` (Error level only) |

### L1b — Rust symbolic execution engine

| Item | Content |
|---|---|
| **Tool** | `tools/glua_test/` (Rust, full-moon parse + self-built tree-walking interpreter) |
| **Runner** | `python tools/glua_sim_runner.py` (incremental scan of git-diff `.lua`) |
| **Principle** | parse Lua 5.1 AST → simulate execution → 6 mock domains intercept GMod API → detect behavioral-contract violations (dead_handler / net_unpaired / timer_leak / GM_nil) |
| **What it catches** | bugs that L1a cannot: "syntactically legal but runtime-behavior violates contract" |
| **Integration** | integrated into trellis-check, high-severity anomalies hard-gate |
| **Install** | Windows: prebuilt `bin/glua_test.exe` ships with the profile (drop-in). Linux/mac: `cd tools/glua_test && cargo build --release` (requires Rust toolchain). If the binary is absent the runner degrades gracefully (returns 0, no L1b signal — fix by building). |

### L1c — pure-function unit test

| Item | Content |
|---|---|
| **Tool** | LuaJIT `dofile` + hand-written assertions |
| **Principle** | a by-product of framework unification: the framework's core decision logic (e.g. canActivate / applyActivation) does not call GMod API, so it can be directly `dofile`'d under LuaJIT with synthetic-data assertions |
| **Coverage growth** | as framework core logic is progressively decoupled from GMod API, the pure-function ratio grows → L1c coverage expands linearly |
| **Run** | `luajit tests/<suite>/<test_xxx_logic>.lua` |
| **Example (project-specific)** | a project skill/ability framework with stateType × full-branch coverage (in the jailbreak reference project this was SkillFramework's 4 stateType × all-branches, 45/45 PASS) |

### L1d — lua_contract_lint.py (project conventions)

| Item | Content |
|---|---|
| **Tool** | `tools/lua_contract_lint.py` (Python, regex/AST pattern matching) |
| **Principle** | checks project-specific conventions |
| **What it catches** | E0 missing luajit / E4 G1 core-file protection / W1 submode `hook.Add` / W2 gamemode native timer / W7 broken loadchain / W8 `surface._T` misuse |
| **What was replaced** | E2 (crossfile) → L1a LuaLS / W3 (goto) → L1a LuaLS / W5 (nettrio) → L1b Rust engine |
| **Why kept** | E4 (file protection) and W1/W2 (directory + API conventions) are project policy, not general analysis capability |
| **Integration** | integrated into pre-commit (E-level blocks commit) + trellis-check |

### L1 unified dispatch

```bash
# trellis-check agent calls the unified L1 entry (if present):
python tools/l1_check.py [--staged] [--json] [files...]   # L1a LuaLS / L1b Rust / L1d lint
# — added in 0.2.2 (audit §7 B-arch1); conditional on tools/l1_check.py existing.
#
# Fallback (no l1_check.py, or running layers individually):
python tools/lua_contract_lint.py <changed .lua>     # L1d project conventions
python tools/glua_sim_runner.py --summary <changed>  # L1b behavior simulation
luajit -e "assert(loadfile('<file>'))"               # syntax/compile check
```

---

## L2 — isolated runtime (on-demand, min)

**Definition**: run GLuaTest directly on a local srcds to isolate-verify a modular plugin's real runtime behavior.

### Run recipe

```bash
# prerequisites (one-time):
# 1. GLuaTest addon at <local_srcds>/garrysmod/addons/gluatest/
# 2. project headless-autotest gate (if any) honoring a gluatest_disable_autotest marker
# 3. gluatest/runner.lua patched for synchronous execution (replaces timer.Simple(0))
# 4. test files at lua/tests/<project>/*.lua

# per run:
echo "1" > <local_srcds>/garrysmod/data/gluatest_disable_autotest
cd <local_srcds>
srcds.exe -console -game garrysmod \
  +gamemode <project_gamemode> +map <test_map> +maxplayers 2 \
  +sv_lan 1 -nocrashdialog -condebug \
  +gluatest_server_enable 1 +bot
# wait ~60s, read [GLuaTest] PASS/FAIL from console.log
```

`<local_srcds>` is a **placeholder** — substitute your local GMod dedicated server path (e.g. a Windows srcds install). Do not hardcode a developer-specific path in committed docs.

### Three required patches

| Patch | Reason | File |
|---|---|---|
| `+bot` launch flag | at 0 players srcds hibernates, Tick/timer never fires | srcds launch command |
| `data/gluatest_disable_autotest` marker | project headless autotest (if any) auto-quits after N seconds | autotest gate file |
| runner.lua synchronous execution | `timer.Simple(0)` async chain can't finish before timeout kill | gluatest/runner/runner.lua |

### GLuaTest expect API syntax

```lua
-- correct (CamelCase, no middle .be.):
expect( GAMEMODE ).to.exist()
expect( GAMEMODE.Name ).to.beA( "string" )
expect( skill.stateType ).to.equal( "uses+cooldown" )

-- wrong (reports "attempt to index field 'be'"):
expect( GAMEMODE.Name ).to.be.a( "string" )  -- x
```

---

## L3 — production verification (on-demand, sec)

**Definition**: remote testserver (a Windows srcds isomorphic with prod), verified by injecting probe scripts.

### Tools

| Item | Content |
|---|---|
| **Orchestrator** | `python tools/probe_orchestrator.py` |
| **Principle** | SSH to testserver → `lua_run include("probe.lua")` → read `PROBE:PASS/FAIL` from console.log |
| **Three levels** | headless (run) / client (run --level L2) / closed-loop (loop --max-rounds N) |
| **Integration** | deployed operational |

### Run

```bash
python tools/probe_orchestrator.py run tests/xxx_probe.lua            # headless
python tools/probe_orchestrator.py run tests/xxx_probe.lua --level L2 # client
python tools/probe_orchestrator.py loop tests/xxx_probe.lua           # closed-loop
```

See [testing-guide](./testing-guide.md) for probe orchestration details (headless/client/closed-loop + `OnLuaError` stack + `PROBE:` protocol).

---

## U-track — UI geometry probe (optional)

**Definition**: when the project uses a **declarative UI framework** (layout defined by data/style-tables rather than imperative `surface.Draw*` calls), UI geometry/layout verification is a dedicated track.

| Item | Content |
|---|---|
| **When it applies** | project has a declarative UI framework (component tree + style/scale system). If the project only has imperative `surface.*`/`draw.*` panels, U-track is N/A. |
| **Tool** | UI geometry probe — a probe script that renders the declarative component tree under a GMod client, snapshots geometry (positions/sizes/scale), and asserts against expected layout |
| **Run level** | client (needs GMod client rendering) — invoked via probe_orchestrator `--level L2` or a dedicated UI probe entry |
| **Example (project-specific)** | in the jailbreak reference project this was the Blueprint declarative UI framework + `cl_validate` geometry probe + scale-system assertions |

U-track is triggered when modifying declarative UI; it is optional because not every project has a declarative UI layer.

---

## When to use which layer

| Scenario | Recommended layer | Reason |
|---|---|---|
| quick verify before commit | L1 | ms-level, no srcds needed |
| modular plugin logic verify | L1c + L2 | pure-function assertion + isolated runtime |
| UI geometry/layout verify | U-track (if declarative UI) or L3 | needs GMod client rendering |
| multiplayer interaction / ability effect | L3 | needs real game environment |
| C++ entity / map dependency | L2/L3 | L1 mocks can't cover |
| framework core decision logic | L1c | pure function, LuaJIT direct test |
| cross-file symbol/type | L1a | LuaLS workspace analysis |
| behavioral contract (dead_handler etc.) | L1b | Rust symbolic execution |
| project convention (core-file / submode hook) | L1d | lua_contract_lint policy |

---

## Integration

- `trellis-check` runs L1a + L1d as part of its verification pass.
- Pre-commit hook runs `lua_contract_lint.py --staged` (E-level blocks commit).
- L2/L3 are on-demand (not automated), run when merging risky changes.
- U-track triggered by declarative-UI changes (if the project has one).
