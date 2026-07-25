/**
 * Lua (GMod GLua / LuaJIT 2.x) def/use harvester — glua-intel fork (#1 taint/PDG).
 *
 * Lua analogue of the Python / C-family harvesters, feeding the shared
 * reaching-defs / CDG / taint substrate. Runs in the parse worker beside the
 * Lua CFG visitor, extracting per-statement variable def/use facts plus the
 * call-site taint substrate ({@link SiteRecord}) via shared
 * {@link CallSiteFactAccumulator}.
 *
 * Lua scope model (documented approximation): Lua locals are BLOCK-scoped, but
 * the harvester uses a SINGLE function-scope table (same documented
 * approximation as the Python harvester) — block-scoped shadowing is not
 * modeled; distinct same-name locals in sibling blocks collapse to one
 * binding entry. Sufficient for reaching-defs / taint on straight-line +
 * branched GMod code. Nested-function bodies (function_declaration /
 * function_definition) are opaque in BOTH directions — reads/writes of
 * captured upvalues are invisible to the enclosing walk (closure flow is a
 * later pass).
 *
 * Lua def semantics (v1):
 * - `local x = v` / `local x, y = a, b` (local_declaration → variable_declaration
 *   → assignment_statement): targets are defs (function-local bindings).
 * - `local function f` (local_declaration → function_declaration): `f` def.
 * - plain `x = v` (assignment_statement, NOT local): target resolves to a
 *   synthetic module binding (global assignment) — tracked for reaching-defs
 *   completeness but never a function-local.
 * - `for i = 1, n` (for_numeric_clause `name`): `i` def.
 * - `for k, v in pairs(t)` (for_generic_clause `variable_list`): `k`, `v` defs.
 * - parameters: `param`-kind defs (carry `formalIndex` for PDG FU-C arg-position join).
 * - EXCLUDED (deliberate, mirrors Python/TS precedent): table-field writes
 *   `t.x = v` (dot_index_expression target) are NOT scalar defs of the root
 *   identifier — they are uses only (the table is read, the field mutated).
 *
 * NO may-defs: Lua has no walrus / conditional-def construct (unlike Python's
 * `:=`), so every def is a must-def. `finish()` omits `mayDefs` entirely.
 *
 * Call-site taint substrate: Lua call forms harvested as `kind: 'call'` sites
 * (Lua has no `new`): free call `f()`, method call `obj:m()`, dot call
 * `obj.f()`, and chains `a.b.c()`. The `:` (implicit-self) and `.` member
 * calls both flatten to a dotted callee path (`obj.m` / `obj.f`) — the
 * distinction is irrelevant to static taint matching. `at` anchor = the
 * function_call node's start position (CALLS-edge alignment for future Lua
 * scope-resolution; taint matching itself keys on the callee string).
 *
 * tree-sitter-lua node names (verified via grammar probe):
 * - function_declaration: name (identifier | method_index_expression |
 *   dot_index_expression), parameters, body
 * - function_definition (anonymous): parameters, body — no name
 * - local_declaration wraps variable_declaration (local x = v) OR
 *   function_declaration (local function f)
 * - variable_declaration wraps assignment_statement
 * - assignment_statement: variable_list (name: identifier*), expression_list
 *   (value: expression*)
 * - for_statement: clause (for_numeric_clause | for_generic_clause), body
 * - for_numeric_clause: name (identifier), start, end [, step]
 * - for_generic_clause: variable_list (name*), expression_list
 * - method_index_expression: table (identifier), method (identifier)
 * - dot_index_expression: table (identifier | dot_index_expression), field
 * - function_call: name (identifier | method_index_expression |
 *   dot_index_expression), arguments
 */
import { CallSiteFactAccumulator, finalizeChain, } from './call-site-harvest.js';
/** CFG subtrees opaque to harvesting (nested functions — own binding table). */
const NESTED_FUNCTION_TYPES = new Set(['function_declaration', 'function_definition']);
export class LuaHarvester {
    fnNode;
    bindings = [];
    /** Single function-scope name → binding index (Lua block-scope approximation). */
    table = new Map();
    synthetic = new Map();
    fnId;
    /**
     * `function_call` node id → binding indices its result is assigned to
     * (`local x = f()` ⇒ `[x]`; `local x, y = f()` ⇒ `[x, y]` multi-return).
     * Populated before the value walk reaches the call and consumed by
     * {@link visitCall}.
     */
    resultDefTargets = new Map();
    constructor(fnNode) {
        this.fnNode = fnNode;
        this.fnId = fnNode.id;
        this.declareParams(fnNode);
        const body = this.bodyOf(fnNode);
        if (body)
            this.prescan(body);
    }
    /** Completed table for `CfgBuilder.finish`. */
    bindingTable() {
        return this.bindings;
    }
    /** Function body node (`body` field — a `block`). */
    bodyOf(fnNode) {
        return fnNode.childForFieldName('body') ?? undefined;
    }
    // ── phase 1: declaration pre-scan ────────────────────────────────────
    declare(nameNode, kind) {
        const name = nameNode.text;
        if (this.table.has(name))
            return; // first declaration wins
        this.table.set(name, this.bindings.length);
        this.bindings.push({
            name,
            declLine: nameNode.startPosition.row + 1,
            declColumn: nameNode.startPosition.column,
            kind,
        });
    }
    /** Declare a parameter carrying its 0-based formal position (PDG FU-C). */
    declareWithFormal(nameNode, kind, formalIdx) {
        const name = nameNode.text;
        if (this.table.has(name))
            return;
        this.table.set(name, this.bindings.length);
        this.bindings.push({
            name,
            declLine: nameNode.startPosition.row + 1,
            declColumn: nameNode.startPosition.column,
            kind,
            formalIndex: formalIdx,
        });
    }
    /** Declare function parameters in source order. */
    declareParams(fnNode) {
        const params = fnNode.childForFieldName('parameters');
        if (!params)
            return;
        let formalIdx = 0;
        for (let i = 0; i < params.namedChildCount; i++) {
            const p = params.namedChild(i);
            if (!p)
                continue;
            if (p.type === 'identifier') {
                this.declareWithFormal(p, 'param', formalIdx);
            }
            else {
                // Lua 5.1 has no typed/default params; `...` (vararg) has no name — skip.
                for (let j = 0; j < p.namedChildCount; j++) {
                    const c = p.namedChild(j);
                    if (c?.type === 'identifier')
                        this.declareWithFormal(c, 'param', formalIdx);
                }
            }
            formalIdx++;
        }
    }
    /**
     * Pre-scan the function body declaring every function-local name (local x,
     * local function f, for-loop targets). Plain global assignments (`x = v`)
     * are NOT declared — they resolve to synthetic module bindings at use/def
     * time. Nested functions are opaque (their locals belong to their own table).
     */
    prescan(node) {
        const t = node.type;
        if (NESTED_FUNCTION_TYPES.has(t) && node.id !== this.fnId) {
            // local function f — name is a function-local binding.
            if (t === 'function_declaration' && node.parent?.type === 'local_declaration') {
                const name = node.childForFieldName('name');
                if (name?.type === 'identifier')
                    this.declare(name, 'function');
            }
            return; // opaque body
        }
        if (t === 'local_declaration') {
            // local x = v  →  local_declaration(variable_declaration(assignment_statement))
            // local function f  →  local_declaration(function_declaration) [handled by guard on recurse]
            const inner = node.namedChild(0);
            if (inner?.type === 'variable_declaration') {
                const assign = inner.namedChild(0);
                if (assign?.type === 'assignment_statement') {
                    const varList = assign.namedChild(0); // assignment_statement: variable_list (positional)
                    if (varList)
                        this.declareLocalTargets(varList);
                }
            }
        }
        else if (t === 'for_statement') {
            const clause = node.childForFieldName('clause');
            if (clause)
                this.declareForTargets(clause);
        }
        for (let i = 0; i < node.namedChildCount; i++) {
            const c = node.namedChild(i);
            if (c)
                this.prescan(c);
        }
    }
    /** Declare identifier leaves of a `variable_list` (local targets). */
    declareLocalTargets(varList) {
        for (let i = 0; i < varList.namedChildCount; i++) {
            const c = varList.namedChild(i);
            if (c?.type === 'identifier')
                this.declare(c, 'var');
        }
    }
    /** Declare loop targets from a for-clause (numeric name / generic var_list). */
    declareForTargets(clause) {
        if (clause.type === 'for_numeric_clause') {
            const name = clause.childForFieldName('name');
            if (name?.type === 'identifier')
                this.declare(name, 'var');
            return;
        }
        if (clause.type === 'for_generic_clause') {
            const varList = clause.namedChild(0); // for_generic_clause: variable_list (positional, no field)
            if (varList)
                this.declareLocalTargets(varList);
        }
    }
    // ── phase 2: per-statement fact extraction ───────────────────────────
    /** Def/use facts for one statement / construct-header expression node. */
    facts(node) {
        const acc = new CallSiteFactAccumulator(node.startPosition.row + 1);
        this.walkValue(node, acc);
        return acc.finish();
    }
    /** Facts for a `for` header: iterator/range expression uses + target defs. */
    forHeadFacts(forNode) {
        const clause = forNode.childForFieldName('clause');
        const acc = new CallSiteFactAccumulator(forNode.startPosition.row + 1);
        if (!clause)
            return acc.finish();
        if (clause.type === 'for_numeric_clause') {
            // for i = start, end[, step]: range exprs are uses; i is def.
            for (const f of ['start', 'end', 'step']) {
                const v = clause.childForFieldName(f);
                if (v)
                    this.walkValue(v, acc);
            }
            const name = clause.childForFieldName('name');
            if (name?.type === 'identifier')
                this.def(name, acc);
        }
        else if (clause.type === 'for_generic_clause') {
            // for k, v in expr: the iterator expr (often a call) is a use; targets defs.
            const exprList = clause.namedChild(1); // for_generic_clause: expression_list (positional, no field)
            if (exprList) {
                for (let i = 0; i < exprList.namedChildCount; i++) {
                    const c = exprList.namedChild(i);
                    if (c)
                        this.walkValue(c, acc);
                }
            }
            const varList = clause.namedChild(0); // for_generic_clause: variable_list (positional, no field)
            if (varList)
                this.defLocalTargets(varList, acc);
        }
        return acc.finish();
    }
    /** ENTRY-block facts: parameters (defs only). */
    paramFacts() {
        const params = this.fnNode.childForFieldName('parameters');
        if (!params || params.namedChildCount === 0)
            return undefined;
        const acc = new CallSiteFactAccumulator(this.fnNode.startPosition.row + 1);
        for (let i = 0; i < params.namedChildCount; i++) {
            const p = params.namedChild(i);
            if (p?.type === 'identifier')
                this.def(p, acc);
        }
        if (acc.defCount() === 0)
            return undefined;
        return acc.finish();
    }
    resolve(nameNode) {
        const name = nameNode.text;
        const idx = this.table.get(name);
        if (idx !== undefined)
            return idx;
        let syn = this.synthetic.get(name);
        if (syn === undefined) {
            syn = this.bindings.length;
            this.synthetic.set(name, syn);
            this.bindings.push({ name, declLine: 0, declColumn: 0, kind: 'module', synthetic: true });
        }
        return syn;
    }
    def(nameNode, acc) {
        acc.addDef(this.resolve(nameNode));
    }
    use(nameNode, acc) {
        acc.addUse(this.resolve(nameNode));
    }
    /** Def identifier leaves of a local `variable_list` (loop targets). */
    defLocalTargets(varList, acc) {
        for (let i = 0; i < varList.namedChildCount; i++) {
            const c = varList.namedChild(i);
            if (c?.type === 'identifier')
                this.def(c, acc);
        }
    }
    /** Def targets of an assignment LHS (variable_list). Non-identifier targets
     * (table.field / table[idx]) are uses only (root identifier read). */
    defTargets(varList, acc) {
        for (let i = 0; i < varList.namedChildCount; i++) {
            const target = varList.namedChild(i);
            if (!target)
                continue;
            if (target.type === 'identifier') {
                this.def(target, acc);
            }
            else {
                // table.field = v / table[k] = v — root identifier is a use, not a def.
                this.walkValue(target, acc);
            }
        }
    }
    /** Binding indices a `variable_list` assigns (identifier targets only). */
    targetDefIndices(varList) {
        const out = [];
        for (let i = 0; i < varList.namedChildCount; i++) {
            const target = varList.namedChild(i);
            if (target?.type === 'identifier')
                out.push(this.resolve(target));
        }
        return out;
    }
    /** If value is a call (or wrapped), register its result-def targets. */
    registerResultDefs(valueNode, defs) {
        if (defs.length === 0)
            return;
        const root = this.unwrapValue(valueNode);
        if (root.type === 'function_call') {
            this.resultDefTargets.set(root.id, [...defs]);
        }
    }
    /** Unwrap parenthesized expressions to reach the inner value node. */
    unwrapValue(node) {
        let n = node;
        let hops = 8;
        while (n.type === 'parenthesized_expression' && hops-- > 0) {
            const inner = n.namedChild(0);
            if (!inner)
                break;
            n = inner;
        }
        return n;
    }
    /** Value-position walk: collect uses; route def positions to target handlers. */
    walkValue(node, acc) {
        if (!node)
            return;
        const t = node.type;
        if (NESTED_FUNCTION_TYPES.has(t) && node.id !== this.fnId) {
            // local function f: def f (prescan declared it); opaque body.
            if (node.parent?.type === 'local_declaration') {
                const name = node.childForFieldName('name');
                if (name?.type === 'identifier')
                    this.def(name, acc);
            }
            return;
        }
        switch (t) {
            case 'identifier':
                this.use(node, acc);
                return;
            case 'local_declaration':
            case 'variable_declaration': {
                // Unwrap to the inner assignment / function_declaration.
                const inner = node.namedChild(0);
                if (inner)
                    this.walkValue(inner, acc);
                return;
            }
            case 'assignment_statement': {
                // tree-sitter-lua: assignment_statement children are POSITIONAL (no field
                // names) — variable_list then expression_list. childForFieldName returns
                // undefined; use namedChild indices.
                const varList = node.namedChild(0);
                const exprList = node.namedChild(1);
                // Register result-defs BEFORE walking RHS so a nested call carries them.
                if (varList && exprList) {
                    const targets = this.targetDefIndices(varList);
                    if (exprList.namedChildCount === 1) {
                        // `x = f()` / `x, y = f()` (multi-return) → all targets receive the call.
                        const rhs = exprList.namedChild(0);
                        if (rhs)
                            this.registerResultDefs(rhs, targets);
                    }
                    else {
                        // `x = a, y = b`-style positional: each RHS to its matching target.
                        for (let i = 0; i < exprList.namedChildCount && i < targets.length; i++) {
                            const rhs = exprList.namedChild(i);
                            if (rhs)
                                this.registerResultDefs(rhs, [targets[i]]);
                        }
                    }
                }
                if (exprList) {
                    for (let i = 0; i < exprList.namedChildCount; i++) {
                        const c = exprList.namedChild(i);
                        if (c)
                            this.walkValue(c, acc);
                    }
                }
                if (varList)
                    this.defTargets(varList, acc);
                return;
            }
            case 'dot_index_expression':
            case 'method_index_expression':
                // Value-position member read (`a.b` / `a:m` not in call position).
                this.walkChain(node, acc, false);
                return;
            case 'function_call':
                this.visitCall(node, acc);
                return;
            case 'function_declaration':
                // top-level fnNode never reaches walkValue; nested handled by the guard.
                return;
            default:
                // Generic recursion: binary_operator, parenthesized_expression,
                // table_constructor, index_expression, prefix args, etc.
                for (let i = 0; i < node.namedChildCount; i++) {
                    const c = node.namedChild(i);
                    if (c)
                        this.walkValue(c, acc);
                }
        }
    }
    /** Explicit `function_call` handler. Records the call site (callee path,
     * receiver, per-arg occurrences, result defs) reproducing uses. */
    visitCall(node, acc) {
        const nameNode = node.childForFieldName('name');
        const argsNode = node.childForFieldName('arguments');
        const siteIdx = acc.openCallSite('call', [
            node.startPosition.row + 1,
            node.startPosition.column,
        ]);
        acc.pushFrame(siteIdx);
        if (nameNode) {
            const callee = this.unwrapValue(nameNode);
            if (callee.type === 'identifier') {
                acc.addUseWithoutOccurrence(this.resolve(callee));
                acc.setSiteCallee(siteIdx, callee.text);
            }
            else if (callee.type === 'method_index_expression' || callee.type === 'dot_index_expression') {
                // skipFinalRead: the final segment IS the callee, carried by the path.
                const chain = this.walkChain(callee, acc, true);
                if (chain.path !== undefined)
                    acc.setSiteCallee(siteIdx, chain.path);
                if (chain.rootIdx !== undefined)
                    acc.setSiteReceiver(siteIdx, chain.rootIdx);
            }
            else {
                // Dynamic / call-rooted callee — walk uses, no static path.
                this.walkValue(callee, acc);
            }
        }
        acc.setSiteResultDefs(siteIdx, this.resultDefTargets.get(node.id) ?? []);
        this.walkArgs(argsNode, acc);
        acc.popFrame();
    }
    walkArgs(argsNode, acc) {
        if (!argsNode)
            return;
        for (let i = 0; i < argsNode.namedChildCount; i++) {
            const arg = argsNode.namedChild(i);
            if (!arg)
                continue;
            acc.setFrameArg(i);
            this.walkValue(arg, acc);
        }
    }
    /** `a.b.c` / `a:m` chain walk. Records chain-root identifier use plus at
     * most ONE member-read site (innermost access) when root is an identifier;
     * `skipFinalRead` suppresses when the access IS the callee. Mirrors Python. */
    walkChain(node, acc, skipFinalRead) {
        const accesses = [];
        let cur = this.unwrapValue(node);
        for (;;) {
            if (cur.type === 'dot_index_expression') {
                const field = cur.childForFieldName('field');
                accesses.unshift(field?.text ?? '');
                const table = cur.childForFieldName('table');
                if (!table)
                    break;
                cur = this.unwrapValue(table);
            }
            else if (cur.type === 'method_index_expression') {
                const method = cur.childForFieldName('method');
                accesses.unshift(method?.text ?? '');
                const table = cur.childForFieldName('table');
                if (!table)
                    break;
                cur = this.unwrapValue(table);
            }
            else {
                break;
            }
        }
        const hooks = {
            resolve: (n) => this.resolve(n),
            walkRoot: (n) => this.walkValue(n, acc),
        };
        return finalizeChain(acc, cur, accesses, skipFinalRead, (ty) => ty === 'identifier', hooks);
    }
}
