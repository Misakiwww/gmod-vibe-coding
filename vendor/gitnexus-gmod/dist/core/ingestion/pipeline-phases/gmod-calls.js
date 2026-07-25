/**
 * Phase: gmod-calls (glua-intel fork — F2.3/F2.4 Lua CALLS edges)
 *
 * GitNexus's generic scope-resolution (which emits CALLS edges) does not run
 * for Lua — the provider ships mroStrategy:'none' + no-op importResolver, so
 * scope-resolution skips Lua entirely. Result: parse already builds 11k+
 * Function / 6k+ Method nodes, but ZERO CALLS edges connect them, which
 * cripples the platform's core value (impact / context / process / trace) on
 * Lua repos.
 *
 * This dedicated phase fills the gap by resolving Lua calls to their defining
 * nodes, covering BOTH free functions and member methods:
 *   - free call: `func(args)` -> Function node defining `func` (F2.3)
 *   - member call: `obj:method()` / `obj.field()` -> Method node defining that
 *     method (F2.4). Engine built-ins (ply:GetArmor etc.) are auto-filtered:
 *     only methods DEFINED in the indexed code resolve, so no noise from the
 *     thousands of C++ engine methods.
 *
 * It mirrors gmodMetatype (self-contained re-parse + global registry +
 * resolution), and complements META_CALL (which covers typed-receiver
 * `ply:method()` where ply's type is known). Member calls where the receiver
 * type is unknown still link to the same-named Method def — a honest signal.
 *
 * Caller granularity: a synthetic CodeElement per call site (file:line), like
 * META_CALL — Function-precise caller linkage needs scope-resolution wiring.
 *
 * @deps parse (allPaths + Function/Method nodes built)
 * @reads all .lua sources (re-parsed with the Lua grammar)
 * @writes graph: CALLS edges (caller CodeElement -> callee Function/Method)
 */
import { getPhaseOutput } from './types.js';
import { readFileContents } from '../filesystem-walker.js';
import { createParserForLanguage } from '../../tree-sitter/parser-loader.js';
import { parseSourceSafe } from '../../tree-sitter/safe-parse.js';
import { SupportedLanguages } from '../../../_shared/index.js';
import { generateId } from '../../../lib/utils.js';
import { isDev } from '../utils/env.js';
import { logger } from '../../logger.js';
const LUA_EXT = /\.lua$/i;
// Built-in / engine names never resolve to a user node — skip to avoid noise.
const BUILTIN_GMOD = new Set([
    'print', 'printTable', 'pairs', 'ipairs', 'next', 'type', 'tonumber', 'tostring',
    'error', 'assert', 'pcall', 'xpcall', 'select', 'unpack', 'setmetatable',
    'getmetatable', 'rawget', 'rawset', 'rawequal', 'rawlen', 'require', 'include',
    'Msg', 'MsgC', 'MsgN', 'Error', 'ErrorNoHalt', 'MsgAll', 'ChatPrint',
    'SafeRemoveEntity', 'SafeRemoveEntityDelayed', 'IsEntity', 'IsValid', 'CurTime',
    'RealTime', 'FrameTime', 'SysTime', 'engine', 'game', 'util', 'math', 'string',
    'table', 'os', 'file', 'concommand', 'cookie', 'hook', 'net', 'timer', 'team',
    'player', 'ents', 'weapon', 'npc', 'undo', 'duplicator', 'constraint', 'phys',
    'sound', 'surface', 'draw', 'cam', 'render', 'Material', 'Texture', 'Color',
    'Vector', 'Angle', 'VMatrix', 'CreateConVar', 'GetConVar', 'cvars',
]);
// GMod engine table receivers whose methods are C++ built-ins (ply:GetPos etc.)
// — member calls on these never resolve to indexed code, skip the receiver but
// still let the method name match a user-defined Method def elsewhere.
const BUILTIN_RECEIVERS = new Set([
    'math', 'string', 'table', 'os', 'file', 'util', 'engine', 'game', 'team',
    'player', 'ents', 'weapon', 'npc', 'undo', 'duplicator', 'constraint', 'phys',
    'surface', 'draw', 'cam', 'render', 'sound', 'timer', 'net', 'hook', 'concommand',
    'cvars', 'cookie', 'bit', 'coroutine', 'debug', 'io', 'jit', 'package',
]);
// Pull the member name off a method_index_expression (obj:method, field='method')
// or dot_index_expression (obj.field, field='field'). Returns null if not a member.
const memberNameOf = (nameNode) => {
    if (nameNode?.type === 'method_index_expression') {
        return nameNode.childForFieldName('method')?.text ?? null;
    }
    if (nameNode?.type === 'dot_index_expression') {
        return nameNode.childForFieldName('field')?.text ?? null;
    }
    return null;
};
// Re-parse one .lua file. Extract free-function defs + member-method defs +
// free-call sites + member-call sites.
const extractFromFile = async (source, filePath) => {
    const parser = await createParserForLanguage(SupportedLanguages.Lua);
    const tree = parseSourceSafe(parser, source, undefined, undefined, filePath);
    const root = tree.rootNode;
    const funcDefs = [];
    const methodDefs = [];
    const freeCalls = [];
    const memberCalls = [];
    let currentFunction;
    const visit = (node) => {
        // ── Definitions ────────────────────────────────────────────────────
        if (node.type === 'function_declaration') {
            const nameNode = node.childForFieldName('name');
            const prev = currentFunction;
            if (nameNode?.type === 'identifier') {
                const nm = nameNode.text;
                currentFunction = nm;
                funcDefs.push({ name: nm, filePath, startLine: (node.startPosition?.row ?? 0) + 1 });
            }
            else {
                const mname = memberNameOf(nameNode);
                if (mname) {
                    currentFunction = mname;
                    methodDefs.push({ name: mname, filePath, startLine: (node.startPosition?.row ?? 0) + 1 });
                }
                else {
                    currentFunction = nameNode?.text;
                }
            }
            for (const c of node.namedChildren ?? [])
                visit(c);
            currentFunction = prev;
            return;
        }
        // assignment-form method def: `obj.method = function` / `obj:method = function`
        // (PANEL/SWEP/ENT tables define methods this way) — assignment_statement
        // whose variable_list[0] is a dot_index/method_index and RHS has a function.
        if (node.type === 'assignment_statement') {
            const varList = node.namedChild(0);
            const exprList = node.namedChild(1);
            const firstVar = varList?.namedChild(0);
            const mname = memberNameOf(firstVar);
            const hasFunc = exprList
                ? (function check(n) {
                    if (n?.type === 'function_definition')
                        return true;
                    for (const c of n?.namedChildren ?? [])
                        if (check(c))
                            return true;
                    return false;
                })(exprList)
                : false;
            if (mname && hasFunc) {
                methodDefs.push({ name: mname, filePath, startLine: (node.startPosition?.row ?? 0) + 1 });
            }
        }
        // ── Call sites ─────────────────────────────────────────────────────
        if (node.type === 'function_call') {
            const nameNode = node.childForFieldName('name');
            const startLine = (node.startPosition?.row ?? 0) + 1;
            if (nameNode?.type === 'identifier') {
                freeCalls.push({ calledName: nameNode.text, callerFunction: currentFunction, filePath, startLine });
            }
            else {
                const mname = memberNameOf(nameNode);
                if (mname) {
                    const tableNode = nameNode.childForFieldName('table');
                    const receiverText = tableNode?.type === 'identifier' ? tableNode.text : undefined;
                    memberCalls.push({ calledName: mname, receiverText, callerFunction: currentFunction, filePath, startLine });
                }
            }
        }
        for (const c of node.namedChildren ?? [])
            visit(c);
    };
    visit(root);
    return { funcDefs, methodDefs, freeCalls, memberCalls };
};
export const gmodCallsPhase = {
    name: 'gmodCalls',
    deps: ['parse'],
    async execute(ctx, deps) {
        const { allPaths } = getPhaseOutput(deps, 'parse');
        const luaPaths = allPaths.filter((p) => LUA_EXT.test(p));
        if (luaPaths.length === 0)
            return { funcRegistry: new Map(), methodRegistry: new Map() };
        const contents = await readFileContents(ctx.repoPath, luaPaths);
        // Global registries: name -> [defs] across all files (Lua has no import system).
        const funcRegistry = new Map();
        const methodRegistry = new Map();
        const perFile = [];
        let callEdgeCount = 0;
        for (const [filePath, source] of contents) {
            let extracted;
            try {
                extracted = await extractFromFile(source, filePath);
            }
            catch (e) {
                if (isDev) {
                    logger.warn(`🎮 GMod calls: skipping unparseable ${filePath}: ${e.message}`);
                }
                continue;
            }
            for (const d of extracted.funcDefs) {
                const list = funcRegistry.get(d.name) ?? [];
                list.push(d);
                funcRegistry.set(d.name, list);
            }
            for (const d of extracted.methodDefs) {
                const list = methodRegistry.get(d.name) ?? [];
                list.push(d);
                methodRegistry.set(d.name, list);
            }
            perFile.push({ freeCalls: extracted.freeCalls, memberCalls: extracted.memberCalls });
        }
        const emitCallEdge = (callerFilePath, callerStartLine, calledName, callerFunction, calleeId) => {
            const callerId = generateId('CodeElement', `lua-call:${callerFilePath}:${callerStartLine}`);
            // addNode is idempotent — a call site calling two same-named defs reuses it.
            ctx.graph.addNode({
                id: callerId,
                label: 'CodeElement',
                properties: {
                    name: calledName,
                    filePath: callerFilePath,
                    startLine: callerStartLine,
                    description: `Lua call ${calledName}() (caller: ${callerFunction ?? 'top-level'})`,
                },
            });
            ctx.graph.addRelationship({
                id: generateId('CALLS', `${callerId}->${calleeId}:${callerFilePath}:${callerStartLine}`),
                sourceId: callerId,
                targetId: calleeId,
                type: 'CALLS',
                confidence: 0.7,
                reason: 'lua-free-call',
            });
            callEdgeCount++;
        };
        for (const { freeCalls, memberCalls } of perFile) {
            // free call: func() -> Function node (multi-edge to all same-named defs)
            for (const call of freeCalls) {
                if (BUILTIN_GMOD.has(call.calledName))
                    continue;
                const targets = funcRegistry.get(call.calledName);
                if (!targets || targets.length === 0)
                    continue;
                for (const t of targets) {
                    emitCallEdge(call.filePath, call.startLine, call.calledName, call.callerFunction, generateId('Function', `${t.filePath}:${t.name}`));
                }
            }
            // member call: obj:method() / obj.field() -> Method node. Built-in
            // receiver tables (util.Format etc.) never resolve to indexed code; skip
            // them but still resolve the bare method name against user-defined Methods
            // elsewhere (e.g. PANEL:Init() where Init is defined in another file).
            for (const call of memberCalls) {
                if (call.receiverText && BUILTIN_RECEIVERS.has(call.receiverText))
                    continue;
                const targets = methodRegistry.get(call.calledName);
                if (!targets || targets.length === 0)
                    continue;
                for (const t of targets) {
                    emitCallEdge(call.filePath, call.startLine, call.calledName, call.callerFunction, generateId('Method', `${t.filePath}:${t.name}`));
                }
            }
        }
        if (isDev) {
            logger.info(`🎮 GMod calls: ${funcRegistry.size} free funcs, ${methodRegistry.size} methods, ${callEdgeCount} CALLS edges`);
        }
        return { funcRegistry, methodRegistry };
    },
};
