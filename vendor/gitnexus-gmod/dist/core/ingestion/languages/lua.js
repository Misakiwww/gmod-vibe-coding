/**
 * Lua (GMod GLua / LuaJIT 2.x) Language Provider — glua-intel fork.
 *
 * F1.1 minimal scaffolding: enables tree-sitter parsing of `.lua` files so
 * analyze produces Function/Method nodes. GMod-specific scope-resolution
 * (emitScopeCaptures / receiverBinding / metatype) lands in F1.3; string
 * routing (gmodRoutesPhase) lands in F1.2.
 *
 * Grammar: @tree-sitter-grammars/tree-sitter-lua@0.2.0 (pinned, see S1).
 *
 * GMod has NO import system (autoloaded by engine via lua/ autorun + include()),
 * so importResolver/interpretImport are no-ops. MRO is 'none' (metatable
 * duck-typing, no multiple inheritance).
 */
import { SupportedLanguages } from '../../../_shared/index.js';
import { defineLanguage } from '../language-provider.js';
import { LUA_QUERIES } from '../tree-sitter-lua-queries.js';
import { createCallExtractor } from '../call-extractors/generic.js';
import { countCallArguments } from '../utils/call-analysis.js';
import { createLuaCfgVisitor } from '../cfg/visitors/lua.js';
const luaCallConfig = {
    language: SupportedLanguages.Lua,
    // Lua call extraction — generic call-analysis utils only know JS/Python AST
    // field names (object/value/operand), not Lua's (table/field/method). This
    // Path 1 hook owns all three Lua call forms; the @call capture is the whole
    // function_call node (see tree-sitter-lua-queries.ts), so the hook reads the
    // name child itself and never falls through to generic Path 2.
    extractLanguageCallSite: (callNode) => {
        if (callNode.type !== 'function_call')
            return null;
        const nameNode = callNode.childForFieldName('name');
        if (!nameNode)
            return null;
        const argCount = countCallArguments(callNode);
        // free call: func(args)
        if (nameNode.type === 'identifier') {
            return { calledName: nameNode.text, callForm: 'free', argCount };
        }
        // member call: obj:method(args) [method_index_expression, 'method' field]
        //            / obj.field(args) [dot_index_expression, 'field' field]
        if (nameNode.type === 'method_index_expression' || nameNode.type === 'dot_index_expression') {
            const memberField = nameNode.childForFieldName(nameNode.type === 'method_index_expression' ? 'method' : 'field');
            const calledName = memberField?.text;
            if (!calledName)
                return null;
            const tableNode = nameNode.childForFieldName('table');
            // receiver only when it's a simple identifier; complex receivers
            // (GetConVar("x"):GetInt()) have no static name — deferred to later.
            const receiverName = tableNode?.type === 'identifier' ? tableNode.text : undefined;
            return {
                calledName,
                callForm: 'member',
                ...(receiverName !== undefined ? { receiverName } : {}),
                argCount,
            };
        }
        return null;
    },
};
// #1 taint/PDG: minimal scope-capture emitter. extractParsedFile short-circuits
// to undefined when emitScopeCaptures is absent (scope-extractor-bridge L49), so
// without this Lua would never produce a ParsedFile — and the worker-built
// cfgSideChannel (per-function CFGs) would never reach the PDG-emit block.
// GMod scope/CALLS edges come from gmodCallsPhase/gmodMetatypePhase, not
// scope-resolution, so we emit no scope captures here; the empty list still
// yields a ParsedFile shell that carries cfgSideChannel through to PDG emit.
const emitLuaScopeCaptures = () => [];
export const luaProvider = defineLanguage({
    id: SupportedLanguages.Lua,
    extensions: ['.lua'],
    entryPointPatterns: [],
    astFrameworkPatterns: [],
    treeSitterQueries: LUA_QUERIES,
    // F1.1: minimal type config (Lua is dynamically typed; LuaLS annotations
    // consumed in F1.3 via interpretTypeBinding).
    typeConfig: {
        declarationNodeTypes: new Set(['function_declaration', 'local_declaration']),
        extractDeclaration: () => null,
        extractParameter: () => null,
    },
    // GMod: everything is globally visible (autoload); no export concept.
    exportChecker: () => true,
    // GMod: no import system — include() is runtime, not statically resolvable.
    importResolver: () => null,
    callExtractor: createCallExtractor(luaCallConfig),
    // #1 taint/PDG: per-function CFG visitor — drives `--pdg` control/data
    // dependence (reaching-defs, CDG) + taint for Lua. Null when --pdg is off.
    cfgVisitor: createLuaCfgVisitor(),
    emitScopeCaptures: emitLuaScopeCaptures,
    mroStrategy: 'none',
    builtInNames: new Set([
        // GMod engine globals — filtered from call graph noise
        'print', 'pairs', 'ipairs', 'tostring', 'tonumber', 'type', 'next',
        'select', 'error', 'assert', 'pcall', 'xpcall', 'setmetatable',
        'getmetatable', 'rawget', 'rawset', 'rawequal', 'rawlen', 'unpack',
        'require', 'include', 'AddCSLuaFile',
    ]),
    // ── Scope-resolution hooks: F1.3 fills these in ──────────────────────
    // (omitted for F1.1 — emitScopeCaptures/receiverBinding/etc. land with the
    // GMod metatype + engine-signature work. Pipeline tolerates their absence:
    // the central extractor reads capture sub-tags, and a provider without
    // emitScopeCaptures simply emits no scope edges.)
});
