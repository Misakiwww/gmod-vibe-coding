# Testing Layers (GMod)

Standardized verification layering for GMod Lua development. From millisecond
static checks before commit to production verification.

Readers: developer self-check, trellis-check agent, design phase.

---

## Three-layer verification system

```
L1 static + simulation       L2 isolated runtime         L3 production
(commit pre, ms)             (on-demand, min)            (on-demand, sec)
│                            │                            │
no srcds needed              local srcds (or dedicated)   remote prod server
```

### L1 — static + simulation (no server needed)

| Sub-layer | Tool | What it catches |
|---|---|---|
| **L1a** LuaLS | `lua-language-server --check` via `tools/luals_check.py` | undefined-global, type-mismatch, nil-call, duplicate-set-field on every `.lua` |
| **L1b** GLuaTest / full-moon | `tools/glua_sim_runner.py` (incremental scan) or `glua_test` (full AST) | Lua 5.1 syntax errors, missing GMod API symbols, loadchain breaks |
| **L1c** contract lint | `tools/lua_contract_lint.py` | project conventions: core-file touch (E4), submode `hook.Add` (W1), native timer in gamemode (W2), loadchain (W7), surface._T misuse (W8) |

Run L1 before every commit. `lua_contract_lint.py --staged` scans only staged
`.lua` files (pre-commit hook).

### L2 — isolated runtime (local srcds)

Run on a local or dedicated GMod server (same structure as prod, not player-facing).

- Load the gamemode / addon, exercise the feature via concommand or automated
  bot script, observe console + logs.
- `tools/server-sync/` can push a staging build to a test server if configured.

### L3 — production verification (remote prod)

- Deploy to prod (after L1+L2 pass), observe live behavior, watch for errors.
- Hot-reload (`tools/hotreload/`) can apply a Lua change without a full map
  change for quick verification (gamemode Lua only; entity/SWEP/map changes need
  a map change or restart).

## Naming clarification

A project may have **two** L1/L2/L3 meanings — keep them distinct:

| Term | Meaning | Source |
|---|---|---|
| **verification L1/L2/L3** | this document's test layers (static → isolated → prod) | this doc |
| **probe L1/L2/L3** (if you use probe_orchestrator) | probe run modes (headless → client → closed-loop) | your probe tooling |

When this doc says "L1/L2/L3" it means the **verification** layer.

## Integration

- `trellis-check` runs L1a + L1c as part of its verification pass.
- Pre-commit hook runs `lua_contract_lint.py --staged` (E-level blocks commit).
- L2/L3 are on-demand (not automated) — run them before merging risky changes.
