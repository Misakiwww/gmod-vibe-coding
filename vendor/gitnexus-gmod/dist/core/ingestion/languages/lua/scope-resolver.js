/**
 * Lua (GMod) ScopeResolver — glua-intel fork (#1 taint/PDG).
 *
 * Minimal resolver whose sole purpose is to route Lua files through
 * `runScopeResolution` so the opt-in `--pdg` PDG-emit block executes for Lua
 * (BasicBlock nodes + CFG/CDG/REACHING_DEF/TAINT edges from the worker-built
 * `cfgSideChannel`). GMod has no static import system and no class inheritance,
 * so every scope-resolution hook here is a no-op / empty — Lua contributes zero
 * IMPORTS / CALLS / heritage edges through scope-resolution. GMod CALLS edges
 * are emitted by the dedicated `gmodCallsPhase` (scope-resolution's
 * @reference.call capture path is not wired for Lua).
 *
 * Without this registration Lua is absent from `SCOPE_RESOLVERS`, so
 * `scopeResolutionPhase`'s main loop (`for (const [lang, provider] of
 * SCOPE_RESOLVERS)`) never calls `runScopeResolution` for Lua, and the PDG-emit
 * block inside that run never executes — leaving Lua with no PDG substrate
 * even under `--pdg`, even though the Lua CFG visitor builds valid CFGs.
 *
 * The resolver is intentionally inert: scope extraction for Lua produces empty
 * scope trees (luaProvider ships no `emitScopeCaptures`), so resolution passes
 * are no-ops, and the run reaches the PDG-emit block which keys only on
 * `pf.cfgSideChannel` + the graph's Function/Method nodes — neither of which
 * depends on scope-resolution output.
 */
import { SupportedLanguages } from '../../../../_shared/index.js';
import { luaProvider } from '../lua.js';
export const luaScopeResolver = {
    language: SupportedLanguages.Lua,
    languageProvider: luaProvider,
    // GMod autoloads lua/autorun + include() is runtime — no static import DAG.
    importEdgeReason: 'lua-autoload',
    resolveImportTarget: () => null,
    // GMod: all globals visible; no import/namespace tiers — incoming (local) wins.
    mergeBindings: (_existing, incoming) => [...incoming],
    arityCompatibility: () => 'unknown',
    // GMod: metatable duck-typing, no static class inheritance to linearize.
    buildMro: () => new Map(),
    // GMod: no class-body ownership reconciliation (methods are table fields).
    populateOwners: () => {
        /* no-op */
    },
    isSuperReceiver: () => false,
};
