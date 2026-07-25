/**
 * Lua (GMod GLua / LuaJIT 2.x) CfgVisitor — glua-intel fork (#1 taint/PDG).
 *
 * Walks a Lua `function_declaration` / `function_definition` tree-sitter AST
 * and drives the language-agnostic {@link CfgBuilder} to produce a
 * serializable {@link FunctionCfg}, plus def/use harvest ({@link LuaHarvester})
 * for the reaching-defs / CDG solvers. Structured like the Python visitor —
 * `visit_<node_type>` dispatch over the statement taxonomy, driving a
 * per-function {@link ControlFlowContext} for `break` target resolution.
 *
 * Lua (5.1 / LuaJIT) is structurally SIMPLER than Python for CFG purposes:
 * NO try/except, NO `with`, NO `finally`, NO `match`, NO `continue` (5.1 has
 * none; LuaJIT's `goto`/`continue` sugar is rare and modeled as straight-line
 * here — documented limitation), NO augmented assignment. Control flow is just:
 * if/elseif/else, while, for (numeric + generic), repeat-until (do-while),
 * break, return. So no finalizer/exception-handler chain is needed —
 * {@link ControlFlowContext} is used only for `break` target resolution.
 *
 * tree-sitter-lua node shapes (verified via grammar probe):
 * - functions: `function_declaration` (fields name/parameters/body),
 *   `function_definition` (anonymous; fields parameters/body, no name).
 * - `if_statement` (condition/consequence + optional `alternative`), where
 *   `alternative` is an `elseif_statement` (SAME shape: condition/consequence/
 *   alternative — a NESTED CHAIN, not a flat list like Python) or an
 *   `else_statement` (field `body`).
 * - `while_statement` (condition/body).
 * - `for_statement` (clause + body); `clause` is `for_numeric_clause`
 *   (name/start/end[/step]) or `for_generic_clause` (variable_list/expression_list).
 * - `repeat_statement` (body + condition) — do-while: body runs, then condition
 *   tested; loop EXITS when condition is TRUE.
 * - `return_statement` (optional expression_list), `break_statement`.
 *
 * Edge-kind contract (matches existing visitors — RD/CDG consume these):
 * - if/elseif/else → `cond-true` / `cond-false` (elseif threaded via recursion)
 * - while/for → `cond-true` (enter body) / `loop-back` (body→header) / `cond-false` (exit)
 * - repeat → `cond-true` (exit, until-condition met) / `loop-back` (cond-false→body)
 * - break → `break` (to enclosing loop's exit)
 * - return → `return` (to function EXIT)
 * - straight-line → `seq`
 *
 * Modeling decisions (documented approximations):
 * - Every loop STILL emits a structural header→loopExit `cond-false` edge even
 *   for `while true` / `for` with no static exit — keeps EXIT reverse-reachable
 *   so post-dominator / CDG passes don't silently skip the function (same
 *   invariant as C-family visitors).
 * - `repeat ... until cond` exits on TRUE cond (opposite of while); the
 *   `cond-true` edge is the exit, `loop-back` is the repeat.
 * - `goto`/`label_statement` (LuaJIT): modeled as straight-line (no jump edge).
 *   Rare in GMod code; documented limitation — a precise goto model needs a
 *   label-index pass.
 *
 * Returns `undefined` (never throws) when an AST shape cannot be modeled, so a
 * malformed function never drops the whole file's CFG group (R4).
 */
import { CfgBuilder } from '../cfg-builder.js';
import { ControlFlowContext } from '../control-flow-context.js';
import { LuaHarvester } from './lua-harvest.js';
/** Node types that own a CFG-bearing function body. */
const LUA_FUNCTION_TYPES = new Set(['function_declaration', 'function_definition']);
/** Statement node types that break a straight-line block (everything else coalesces). */
const CONTROL_FLOW_TYPES = new Set([
    'if_statement',
    'while_statement',
    'for_statement',
    'repeat_statement',
    'return_statement',
    'break_statement',
    'block',
]);
const startLineOf = (n) => n.startPosition.row + 1;
const endLineOf = (n) => n.endPosition.row + 1;
/**
 * Per-function Lua walk state. One instance per function so the
 * {@link ControlFlowContext} (break targets) is scoped to a function and never
 * leaks across functions. Lua has no finally/exception-handler chain.
 */
class LuaCfgWalk {
    builder;
    harvest;
    cfc = new ControlFlowContext();
    constructor(builder, harvest) {
        this.builder = builder;
        this.harvest = harvest;
    }
    /** Statements of a `block` node, ignoring comments. */
    statementsOf(block) {
        return block.namedChildren.filter((c) => c.type !== 'comment');
    }
    /** Visit a body that may be a `block` or a single statement. */
    visitBody(node) {
        return this.builder.withNesting(() => {
            if (!node)
                return null;
            if (node.type === 'block')
                return this.visitSeq(this.statementsOf(node));
            return this.visitStmt(node);
        });
    }
    /** Visit a straight-line statement sequence: coalesce simple statements into
     * one block, dispatch control-flow statements (each returns {entry, exits}).
     * Public because {@link buildFunctionCfg} (a module-level function, not a
     * class method) drives the walk — same shape as the Python visitor. */
    visitSeq(stmts) {
        return this.builder.withNesting(() => {
            let entry;
            let dangling = [];
            let openSimple;
            for (const stmt of stmts) {
                if (CONTROL_FLOW_TYPES.has(stmt.type)) {
                    openSimple = undefined; // close any open straight-line block
                    const res = this.visitStmt(stmt);
                    if (res === null)
                        continue; // transparent (empty nested block)
                    if (entry === undefined)
                        entry = res.entry;
                    else
                        this.builder.connect(dangling, res.entry, 'seq');
                    dangling = [...res.exits];
                }
                else {
                    if (openSimple === undefined) {
                        const idx = this.builder.newBlock(startLineOf(stmt), endLineOf(stmt), stmt.text, 'normal', this.harvest.facts(stmt));
                        if (entry === undefined)
                            entry = idx;
                        else
                            this.builder.connect(dangling, idx, 'seq');
                        openSimple = idx;
                        dangling = [idx];
                    }
                    else {
                        this.builder.extendBlock(openSimple, endLineOf(stmt), stmt.text, this.harvest.facts(stmt));
                    }
                }
            }
            if (entry === undefined)
                return null;
            return { entry, exits: dangling };
        });
    }
    /** Dispatch one statement handler. Non-null except for empty blocks. */
    visitStmt(stmt) {
        switch (stmt.type) {
            case 'if_statement':
                return this.visitIf(stmt);
            case 'while_statement':
                return this.visitWhile(stmt);
            case 'for_statement':
                return this.visitFor(stmt);
            case 'repeat_statement':
                return this.visitRepeat(stmt);
            case 'return_statement':
                return this.visitReturn(stmt);
            case 'break_statement':
                return this.visitBreak(stmt);
            case 'block':
                return this.visitSeq(this.statementsOf(stmt));
            default:
                return this.visitSimple(stmt);
        }
    }
    /** A simple (straight-line) statement: one block, falls through. */
    visitSimple(stmt) {
        const idx = this.builder.newBlock(startLineOf(stmt), endLineOf(stmt), stmt.text, 'normal', this.harvest.facts(stmt));
        return { entry: idx, exits: [idx] };
    }
    /** `return exprs`. Threads to function EXIT. */
    visitReturn(stmt) {
        const idx = this.builder.newBlock(startLineOf(stmt), endLineOf(stmt), stmt.text, 'normal', this.harvest.facts(stmt));
        this.builder.edge(idx, this.builder.exitIndex, 'return');
        return { entry: idx, exits: [] };
    }
    /** `break` → enclosing loop's exit. */
    visitBreak(stmt) {
        const idx = this.builder.newBlock(startLineOf(stmt), endLineOf(stmt), stmt.text);
        const res = this.cfc.resolveBreak();
        const target = res?.target ?? this.builder.exitIndex;
        this.builder.edge(idx, target, 'break');
        return { entry: idx, exits: [] };
    }
    /**
     * `if cond then … elseif cond2 then … else … end`. Lua's elseif is a NESTED
     * CHAIN: each if/elseif carries condition + consequence + optional alternative
     * (another elseif, or a trailing else). Threaded via recursion on `alternative`.
     */
    visitIf(stmt) {
        const cond = stmt.childForFieldName('condition') ?? stmt;
        const header = this.builder.newBlock(startLineOf(stmt), endLineOf(cond), cond.text, 'normal', this.harvest.facts(cond));
        const exits = [];
        const thenRes = this.visitBody(stmt.childForFieldName('consequence'));
        if (thenRes) {
            this.builder.edge(header, thenRes.entry, 'cond-true');
            exits.push(...thenRes.exits);
        }
        else {
            exits.push(header); // empty then — true path falls through
        }
        const alt = stmt.childForFieldName('alternative');
        if (!alt) {
            exits.push(header); // no alternative — false path falls through
        }
        else if (alt.type === 'elseif_statement') {
            // elseif has the SAME shape as if (condition/consequence/alternative) — recurse.
            const altRes = this.visitIf(alt);
            this.builder.edge(header, altRes.entry, 'cond-false');
            exits.push(...altRes.exits);
        }
        else if (alt.type === 'else_statement') {
            const elseRes = this.visitBody(alt.childForFieldName('body'));
            if (elseRes) {
                this.builder.edge(header, elseRes.entry, 'cond-false');
                exits.push(...elseRes.exits);
            }
            else {
                this.builder.edge(header, header, 'cond-false'); // empty else — falls through header
                exits.push(header);
            }
        }
        return { entry: header, exits: [...new Set(exits)] };
    }
    /** `while cond do … end`. Header re-tests each iteration. */
    visitWhile(stmt) {
        const cond = stmt.childForFieldName('condition') ?? stmt;
        const header = this.builder.newBlock(startLineOf(stmt), endLineOf(cond), cond.text, 'normal', this.harvest.facts(cond));
        const loopExit = this.builder.newBlock(endLineOf(stmt), endLineOf(stmt), '');
        this.cfc.pushLoop(header, loopExit);
        const body = this.visitBody(stmt.childForFieldName('body'));
        this.cfc.pop();
        if (body) {
            this.builder.edge(header, body.entry, 'cond-true');
            this.builder.connect(body.exits, header, 'loop-back');
        }
        else {
            this.builder.edge(header, header, 'loop-back'); // empty body re-tests
        }
        // Structural exit even for `while true` — keeps EXIT reverse-reachable.
        this.builder.edge(header, loopExit, 'cond-false');
        return { entry: header, exits: [loopExit] };
    }
    /** `for i = start, stop[, step] do … end` / `for k, v in expr do … end`.
     * Header carries the for-clause facts (range/iterator uses + target defs). */
    visitFor(stmt) {
        const clause = stmt.childForFieldName('clause');
        const header = this.builder.newBlock(startLineOf(stmt), clause ? endLineOf(clause) : startLineOf(stmt), clause?.text ?? stmt.text.split('\n')[0], 'normal', this.harvest.forHeadFacts(stmt));
        const loopExit = this.builder.newBlock(endLineOf(stmt), endLineOf(stmt), '');
        this.cfc.pushLoop(header, loopExit);
        const body = this.visitBody(stmt.childForFieldName('body'));
        this.cfc.pop();
        if (body) {
            this.builder.edge(header, body.entry, 'cond-true');
            this.builder.connect(body.exits, header, 'loop-back');
        }
        else {
            this.builder.edge(header, header, 'loop-back'); // empty body re-tests
        }
        // Structural exit (for-in iterators may be empty → zero iterations).
        this.builder.edge(header, loopExit, 'cond-false');
        return { entry: header, exits: [loopExit] };
    }
    /** `repeat … until cond` (do-while): body runs, then condition tested; the
     * loop EXITS when the condition is TRUE (opposite of `while`). */
    visitRepeat(stmt) {
        const loopExit = this.builder.newBlock(endLineOf(stmt), endLineOf(stmt), '');
        // break targets the loop exit; Lua 5.1 has no continue (continueTo unused).
        this.cfc.pushLoop(loopExit, loopExit);
        const body = this.visitBody(stmt.childForFieldName('body'));
        this.cfc.pop();
        const cond = stmt.childForFieldName('condition') ?? stmt;
        const condBlock = this.builder.newBlock(startLineOf(cond), endLineOf(cond), cond.text, 'normal', this.harvest.facts(cond));
        let entry;
        if (body) {
            this.builder.connect(body.exits, condBlock, 'seq');
            entry = body.entry;
        }
        else {
            entry = condBlock; // empty body — condition block is the entry
        }
        // until cond TRUE → exit; FALSE → loop back to body.
        this.builder.edge(condBlock, loopExit, 'cond-true');
        this.builder.edge(condBlock, entry, 'loop-back');
        return { entry, exits: [loopExit] };
    }
}
/** Build one function's CFG (function_declaration or function_definition). */
function buildFunctionCfg(fnNode, filePath) {
    if (!LUA_FUNCTION_TYPES.has(fnNode.type))
        return undefined;
    const startLine = fnNode.startPosition.row + 1;
    const endLine = fnNode.endPosition.row + 1;
    const column = fnNode.startPosition.column;
    const body = fnNode.childForFieldName('body');
    if (!body)
        return undefined; // malformed
    try {
        const builder = new CfgBuilder(filePath, startLine, endLine, column);
        const harvest = new LuaHarvester(fnNode);
        // ENTRY-block parameter defs.
        const paramFacts = harvest.paramFacts();
        if (paramFacts)
            builder.attachFacts(builder.entryIndex, paramFacts);
        const walk = new LuaCfgWalk(builder, harvest);
        const res = walk.visitSeq(body.namedChildren.filter((c) => c.type !== 'comment'));
        if (!res) {
            builder.edge(builder.entryIndex, builder.exitIndex, 'seq'); // empty body
            return builder.finish(harvest.bindingTable());
        }
        builder.edge(builder.entryIndex, res.entry, 'seq');
        builder.connect(res.exits, builder.exitIndex, 'seq'); // normal fall-off → EXIT
        return builder.finish(harvest.bindingTable());
    }
    catch (err) {
        // Never throw out of buildFunctionCfg — a malformed AST shape skips only
        // one function's CFG, never the whole file's language group (R4).
        // eslint-disable-next-line no-console
        console.warn(`[cfg] Lua buildFunctionCfg skipped a function in ${filePath}: ${String(err)}`);
        return undefined;
    }
}
/** Whether a node is a Lua function the visitor builds a CFG for. */
function isFunction(node) {
    return LUA_FUNCTION_TYPES.has(node.type);
}
/** Lua CFG visitor. */
export function createLuaCfgVisitor() {
    return { buildFunctionCfg, isFunction };
}
export { LUA_FUNCTION_TYPES };
