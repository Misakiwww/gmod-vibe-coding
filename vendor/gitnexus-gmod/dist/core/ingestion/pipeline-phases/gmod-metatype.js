/**
 * Phase: gmod-metatype (glua-intel fork — GMod scope-resolution)
 *
 * GMod-specific scope resolution via metatype method tables + engine
 * signatures. The blind spot generic scope-resolution cannot cross: GMod's
 * `ply:GetArmor()` resolves through `FindMetaTable("Player")` + a metatable
 * method added elsewhere in the codebase, with the receiver's type inferred
 * from the *engine-defined* GM-method signature (GM:PlayerSpawn(ply) → ply is
 * Player), not from type annotations.
 *
 * Implemented as an INDEPENDENT phase (not GitNexus scope-resolution SCOPE_RESOLVERS):
 * GMod has no import system, no MRO, duck-typed metatables — 90% of the
 * ScopeResolver contract is irrelevant. A dedicated phase is cheaper and
 * native to GMod semantics. See spike/f1-3-approach-decision.md.
 *
 * @deps parse (allPaths + Function/Method nodes built)
 * @reads  all .lua sources (re-parsed with the Lua grammar)
 * @writes graph: META_CALL edges (caller Function → meta Method definition),
 *         META_EXTENDS edges (FindMetaTable call → type string)
 * @output metatypeRegistry { Player → [GetArmor, GetGMInt, ...], ... }
 *
 * F1.3 scope: engine-signature-typed receivers (GM method params ply/ent/wep)
 * resolve with high confidence. Inferred/local-aliased receivers (local X =
 * FindMetaTable) resolve when the alias is in scope. Dynamic dispatch
 * (obj[name]()) is unresolved (Phase 2 coverage).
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
/**
 * GMod engine-defined GM-method signatures: GM:Method(paramName) → param type.
 * Source: GMod wiki + project naming convention (ply/ent/wep verified in
 * jailbreak grep). This is the "free shortcut" — receiver type is a static
 * table lookup, not type inference (S4 PoC).
 */
const GM_SIGNATURES = {
    // ply → Player
    PlayerSpawn: { ply: 'Player', transition: 'Player' },
    PlayerDeath: { ply: 'Player', inflictor: 'Entity', attacker: 'Player' },
    PlayerInitialSpawn: { ply: 'Player', transition: 'boolean' },
    PlayerDisconnected: { ply: 'Player' },
    PlayerSay: { ply: 'Player', text: 'string', teamChat: 'boolean' },
    PlayerHurt: { ply: 'Player', attacker: 'Entity', healthRemaining: 'number', damageTaken: 'number' },
    ScalePlayerDamage: { ply: 'Player', hitgroup: 'number', dmginfo: 'CTakeDamageInfo' },
    PlayerLoadout: { ply: 'Player' },
    PlayerSetModel: { ply: 'Player' },
    DoPlayerDeath: { ply: 'Player', attacker: 'Entity', dmginfo: 'CTakeDamageInfo' },
    PlayerCanHearPlayersVoice: { listener: 'Player', talker: 'Player' },
    CanPlayerEnterObserver: { ply: 'Player' },
    // ent → Entity
    EntityTakeDamage: { target: 'Entity', dmginfo: 'CTakeDamageInfo' },
    EntityRemoved: { ent: 'Entity' },
    OnEntityCreated: { ent: 'Entity' },
    PhysgunPickup: { ply: 'Player', ent: 'Entity' },
    PhysgunDrop: { ply: 'Player', ent: 'Entity' },
    // wep → Weapon
    WeaponEquip: { wep: 'Weapon' },
    // uc → UserCmd
    SetupMove: { ply: 'Player', mv: 'CMoveData', cmd: 'CUserCmd' },
    StartCommand: { ply: 'Player', cmd: 'CUserCmd' },
    // vm → ViewModel
    PostDrawViewModel: { vm: 'Entity', ply: 'Player', weapon: 'Weapon' },
};
/**
 * GMod naming-convention heuristics for GM-method parameters whose type
 * isn't in GM_SIGNATURES (custom GM methods like GM:SetRound(ply)). GMod's
 * naming convention is strong — `ply` is almost always Player. This lifts
 * META_CALL coverage past the engine-signature ceiling WITHOUT type
 * annotations (jailbreak has zero LuaLS annotations). Confidence-tagged
 * lower than engine signatures (0.85 vs 1.0) via typedParamSource.
 */
const GM_PARAM_NAME_HEURISTICS = {
    // Player
    ply: 'Player', player: 'Player', client: 'Player', victim: 'Player',
    // Entity
    ent: 'Entity', entity: 'Entity',
    // Weapon
    wep: 'Weapon', weapon: 'Weapon',
    // ViewModel (Entity subclass in GMod)
    vm: 'Entity',
    // UserCmd
    uc: 'CUserCmd', cmd: 'CUserCmd',
    // MoveData
    mv: 'CMoveData',
    // Vehicle
    veh: 'Vehicle', vehicle: 'Vehicle',
    // NPC
    npc: 'NPC',
    // DamageInfo
    dmginfo: 'CTakeDamageInfo',
};
// Re-parse one .lua file. Extract:
//  (a) metatype method defs: `function X:method` / `X.method = function` where
//      X is a FindMetaTable alias or a known metatype name
//  (b) FindMetaTable("Name") calls → alias bindings
//  (c) GM:Method(param) signatures → param type bindings
//  (d) receiver:method() call sites
const extractFromFile = async (source, filePath) => {
    const parser = await createParserForLanguage(SupportedLanguages.Lua);
    // parseSourceSafe: tree-sitter 0.21 crashes (Invalid argument / SIGSEGV) on
    // JS strings >32767 chars; chunked callback overload dodges it. GitNexus's
    // production parse path uses this for every language — gmod phases must too,
    // or large .lua files (sv_hooks.lua 81KB etc.) are silently skipped.
    const tree = parseSourceSafe(parser, source, undefined, undefined, filePath);
    const root = tree.rootNode;
    // Collect FindMetaTable alias bindings (file-scope): aliasName → metatype
    const metaAliases = new Map();
    // metatype method definitions
    const metaMethods = [];
    // GM method param type bindings (file-scope): paramName → metatype
    const typedParams = new Map();
    // tracks whether each typed param came from the engine signature (high
    // confidence) or the naming heuristic (medium) — drives META_CALL confidence.
    const typedParamSource = new Map();
    // current enclosing function name (for META_CALL caller)
    let currentFunction;
    // call sites to resolve
    const callSites = [];
    const findFirstString = (n) => {
        const scan = (nn) => {
            if (nn.type === 'string_content')
                return nn;
            for (const c of nn.namedChildren ?? []) {
                const h = scan(c);
                if (h)
                    return h;
            }
            return null;
        };
        const hit = scan(n);
        return hit ? hit.text : null;
    };
    const visit = (node) => {
        // (b) FindMetaTable alias: local X = FindMetaTable("Name") or X = FindMetaTable("Name")
        // AST: [local_]declaration → variable_declaration → assignment_statement
        // (variable_list → identifier)(expression_list → function_call FindMetaTable)
        if (node.type === 'local_declaration' || node.type === 'variable_declaration') {
            // Recursively find the assignment_statement (it nests under variable_declaration)
            const findAssign = (n) => {
                if (n?.type === 'assignment_statement')
                    return n;
                for (const c of n?.namedChildren ?? []) {
                    const h = findAssign(c);
                    if (h)
                        return h;
                }
                return null;
            };
            const assign = findAssign(node);
            if (assign) {
                // tree-sitter-lua@0.2.0: assignment_statement fields are NOT declared —
                // access by position (namedChild 0 = variable_list, 1 = expression_list).
                const varList = assign.namedChild(0);
                const exprList = assign.namedChild(1);
                const firstVar = varList?.namedChild(0);
                const firstName = firstVar?.type === 'identifier' ? firstVar.text : undefined;
                // Detect FindMetaTable("X") call in RHS
                const findMeta = (n) => {
                    if (n?.type === 'function_call') {
                        const nm = n.childForFieldName('name');
                        if (nm?.type === 'identifier' && nm.text === 'FindMetaTable')
                            return n;
                    }
                    for (const c of n?.namedChildren ?? []) {
                        const h = findMeta(c);
                        if (h)
                            return h;
                    }
                    return null;
                };
                const fmt = findMeta(exprList);
                if (fmt && firstName) {
                    const args = fmt.childForFieldName('arguments');
                    const mt = args ? findFirstString(args) : null;
                    if (mt)
                        metaAliases.set(firstName, mt);
                }
            }
        }
        // Function/method declarations: track enclosing function + collect metatype methods
        if (node.type === 'function_declaration') {
            const nameNode = node.childForFieldName('name');
            const prevFunction = currentFunction;
            // GM:X method → extract signature
            if (nameNode?.type === 'method_index_expression') {
                const tbl = nameNode.childForFieldName('table')?.text;
                const method = nameNode.childForFieldName('method')?.text;
                currentFunction = `${tbl}:${method}`;
                if (tbl === 'GM' || tbl === 'GAMEMODE') {
                    const params = node.childForFieldName('parameters');
                    const sig = GM_SIGNATURES[method];
                    if (params) {
                        // first param is implicit self; bind named params.
                        // tree-sitter-lua@0.2.0: parameter nodes are `identifier` (no 'name' field).
                        for (let i = 0; i < params.namedChildCount; i++) {
                            const p = params.namedChild(i);
                            const pname = p.type === 'identifier' ? p.text : p.childForFieldName('name')?.text;
                            if (!pname)
                                continue;
                            // 1. engine signature (high confidence)
                            if (sig?.[pname]) {
                                typedParams.set(pname, sig[pname]);
                                typedParamSource.set(pname, 'sig');
                                continue;
                            }
                            // 2. naming-convention heuristic (medium confidence) — covers
                            //    custom GM methods not in the engine table (jailbreak has
                            //    zero LuaLS annotations; the convention is the only signal).
                            const h = GM_PARAM_NAME_HEURISTICS[pname];
                            if (h) {
                                typedParams.set(pname, h);
                                typedParamSource.set(pname, 'heuristic');
                            }
                        }
                    }
                }
                else {
                    // X:method where X is a metatype alias → metatype method def
                    const mt = metaAliases.get(tbl) ?? (isKnownMeta(tbl) ? tbl : undefined);
                    if (mt && method) {
                        metaMethods.push({ metatype: mt, methodName: method, filePath, startLine: (node.startPosition?.row ?? 0) + 1 });
                    }
                }
            }
            // recurse into body, restoring enclosing function
            for (const c of node.namedChildren ?? [])
                visit(c);
            currentFunction = prevFunction;
            return;
        }
        // (d) receiver:method() call sites + hook/net callback param heuristic
        if (node.type === 'function_call') {
            const fn = node.childForFieldName('name');
            // hook.Add / net.Receive callback: bind param types via naming heuristic.
            // jailbreak has ~26 hook.Add callbacks with a `ply` param — the ply:method
            // calls inside were unreachable by the GM-signature heuristic alone.
            if (fn?.type === 'dot_index_expression') {
                const tbl = fn.childForFieldName('table')?.text;
                const fld = fn.childForFieldName('field')?.text;
                if ((tbl === 'hook' && fld === 'Add') || (tbl === 'net' && fld === 'Receive')) {
                    const args = node.childForFieldName('arguments');
                    const cb = args?.namedChildren.find((c) => c.type === 'function_definition');
                    const params = cb?.childForFieldName?.('parameters');
                    for (let i = 0; i < (params?.namedChildCount ?? 0); i++) {
                        const p = params.namedChild(i);
                        const pname = p.type === 'identifier' ? p.text : p.childForFieldName('name')?.text;
                        if (!pname || typedParams.has(pname))
                            continue; // don't override a GM sig binding
                        const h = GM_PARAM_NAME_HEURISTICS[pname];
                        if (h) {
                            typedParams.set(pname, h);
                            typedParamSource.set(pname, 'heuristic');
                        }
                    }
                }
            }
            if (fn?.type === 'method_index_expression') {
                const receiver = fn.childForFieldName('table')?.text;
                const method = fn.childForFieldName('method')?.text;
                if (receiver && method) {
                    callSites.push({
                        receiverName: receiver,
                        methodName: method,
                        callerFunction: currentFunction,
                        filePath,
                        startLine: (node.startPosition?.row ?? 0) + 1,
                    });
                }
            }
        }
        for (const c of node.namedChildren ?? [])
            visit(c);
    };
    visit(root);
    return { metaAliases, metaMethods, typedParams, typedParamSource, callSites };
};
const KNOWN_METATYPES = new Set([
    'Player', 'Entity', 'Weapon', 'Vehicle', 'NPC', 'NextBot',
    'Panel', 'CTakeDamageInfo', 'CUserCmd', 'CMoveData', 'ConVar',
]);
const isKnownMeta = (name) => KNOWN_METATYPES.has(name);
export const gmodMetatypePhase = {
    name: 'gmodMetatype',
    deps: ['parse'],
    async execute(ctx, deps) {
        const { allPaths } = getPhaseOutput(deps, 'parse');
        const luaPaths = allPaths.filter((p) => LUA_EXT.test(p));
        if (luaPaths.length === 0)
            return { metatypeRegistry: new Map() };
        const contents = await readFileContents(ctx.repoPath, luaPaths);
        // Global metatype registry (across files): metatype → [methods]
        const metatypeRegistry = new Map();
        const perFile = [];
        let metaCallCount = 0;
        for (const [filePath, source] of contents) {
            // tree-sitter parse can throw on large / deep-recursion files
            // (node-tree-sitter 0.21 + tree-sitter-lua@0.2.0 edge case — seen on
            // 60KB+ real files). Skip unparseable files so one bad file never
            // aborts the whole phase; robustness floor for real codebases.
            let extracted;
            try {
                extracted = await extractFromFile(source, filePath);
            }
            catch (e) {
                if (isDev) {
                    logger.warn(`🎮 GMod metatype: skipping unparseable ${filePath}: ${e.message}`);
                }
                continue;
            }
            // register metatype methods globally
            for (const mm of extracted.metaMethods) {
                const list = metatypeRegistry.get(mm.metatype) ?? [];
                list.push(mm);
                metatypeRegistry.set(mm.metatype, list);
            }
            perFile.push(extracted);
        }
        // Resolve call sites: emit META_CALL edges where receiver type is known.
        for (const extracted of perFile) {
            for (const site of extracted.callSites) {
                // Resolve receiver type: typed param (engine signature) > FindMetaTable alias
                const mt = extracted.typedParams.get(site.receiverName) ??
                    extracted.metaAliases.get(site.receiverName) ??
                    (isKnownMeta(site.receiverName) ? site.receiverName : undefined);
                if (!mt)
                    continue; // unresolved receiver — Phase 2 coverage
                const def = (metatypeRegistry.get(mt) ?? []).find((m) => m.methodName === site.methodName);
                if (!def)
                    continue; // method not defined as metatype method
                // META_CALL: caller file:line → meta method definition node.
                // Use CodeElement nodes for both endpoints (Function-level caller linking
                // would need scope-resolution integration; file-granular caller is the
                // F1.3 pragmatic floor, identical edge infrastructure to F1.2).
                const callerId = generateId('CodeElement', `gmod-call:${site.filePath}:${site.startLine}`);
                ctx.graph.addNode({
                    id: callerId,
                    label: 'CodeElement',
                    properties: {
                        name: `${site.receiverName}:${site.methodName}`,
                        filePath: site.filePath,
                        startLine: site.startLine,
                        description: `GMod call site ${site.receiverName}:${site.methodName}() (caller: ${site.callerFunction ?? '?'})`,
                    },
                });
                const defId = generateId('Method', `${def.filePath}:${def.methodName}`);
                ctx.graph.addRelationship({
                    id: generateId('META_CALL', `${callerId}->${defId}:${mt}:${site.filePath}:${site.startLine}`),
                    sourceId: callerId,
                    targetId: defId,
                    type: 'META_CALL',
                    confidence: extracted.typedParamSource.get(site.receiverName) === 'sig'
                        ? 1.0
                        : extracted.typedParams.has(site.receiverName)
                            ? 0.85
                            : 0.7,
                    reason: mt, // resolved metatype name rides the reason column
                });
                metaCallCount++;
            }
        }
        if (isDev) {
            logger.info(`🎮 GMod metatype: ${metatypeRegistry.size} metatypes, ${metaCallCount} META_CALL edges`);
        }
        return { metatypeRegistry };
    },
};
