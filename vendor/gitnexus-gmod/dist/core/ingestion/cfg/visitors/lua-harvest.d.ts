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
import type { SyntaxNode } from '../../utils/ast-helpers.js';
import type { BindingEntry, StatementFacts } from '../types.js';
export declare class LuaHarvester {
    private readonly fnNode;
    private readonly bindings;
    /** Single function-scope name → binding index (Lua block-scope approximation). */
    private readonly table;
    private readonly synthetic;
    private readonly fnId;
    /**
     * `function_call` node id → binding indices its result is assigned to
     * (`local x = f()` ⇒ `[x]`; `local x, y = f()` ⇒ `[x, y]` multi-return).
     * Populated before the value walk reaches the call and consumed by
     * {@link visitCall}.
     */
    private readonly resultDefTargets;
    constructor(fnNode: SyntaxNode);
    /** Completed table for `CfgBuilder.finish`. */
    bindingTable(): readonly BindingEntry[];
    /** Function body node (`body` field — a `block`). */
    private bodyOf;
    private declare;
    /** Declare a parameter carrying its 0-based formal position (PDG FU-C). */
    private declareWithFormal;
    /** Declare function parameters in source order. */
    private declareParams;
    /**
     * Pre-scan the function body declaring every function-local name (local x,
     * local function f, for-loop targets). Plain global assignments (`x = v`)
     * are NOT declared — they resolve to synthetic module bindings at use/def
     * time. Nested functions are opaque (their locals belong to their own table).
     */
    private prescan;
    /** Declare identifier leaves of a `variable_list` (local targets). */
    private declareLocalTargets;
    /** Declare loop targets from a for-clause (numeric name / generic var_list). */
    private declareForTargets;
    /** Def/use facts for one statement / construct-header expression node. */
    facts(node: SyntaxNode): StatementFacts;
    /** Facts for a `for` header: iterator/range expression uses + target defs. */
    forHeadFacts(forNode: SyntaxNode): StatementFacts;
    /** ENTRY-block facts: parameters (defs only). */
    paramFacts(): StatementFacts | undefined;
    private resolve;
    private def;
    private use;
    /** Def identifier leaves of a local `variable_list` (loop targets). */
    private defLocalTargets;
    /** Def targets of an assignment LHS (variable_list). Non-identifier targets
     * (table.field / table[idx]) are uses only (root identifier read). */
    private defTargets;
    /** Binding indices a `variable_list` assigns (identifier targets only). */
    private targetDefIndices;
    /** If value is a call (or wrapped), register its result-def targets. */
    private registerResultDefs;
    /** Unwrap parenthesized expressions to reach the inner value node. */
    private unwrapValue;
    /** Value-position walk: collect uses; route def positions to target handlers. */
    private walkValue;
    /** Explicit `function_call` handler. Records the call site (callee path,
     * receiver, per-arg occurrences, result defs) reproducing uses. */
    private visitCall;
    private walkArgs;
    /** `a.b.c` / `a:m` chain walk. Records chain-root identifier use plus at
     * most ONE member-read site (innermost access) when root is an identifier;
     * `skipFinalRead` suppresses when the access IS the callee. Mirrors Python. */
    private walkChain;
}
