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
import type { SyntaxNode } from '../../utils/ast-helpers.js';
import type { CfgVisitor } from '../types.js';
/** Node types that own a CFG-bearing function body. */
declare const LUA_FUNCTION_TYPES: Set<string>;
/** Lua CFG visitor. */
export declare function createLuaCfgVisitor(): CfgVisitor<SyntaxNode>;
export { LUA_FUNCTION_TYPES };
