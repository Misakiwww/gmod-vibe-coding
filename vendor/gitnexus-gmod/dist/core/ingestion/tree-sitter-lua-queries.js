/**
 * Lua (GMod GLua / LuaJIT 2.x) tree-sitter queries — glua-intel fork.
 *
 * Grammar: @tree-sitter-grammars/tree-sitter-lua@0.2.0 (pinned — see S1 spike).
 *
 * Capture tags follow the unified vocabulary GitNexus's central extractor
 * expects: @definition.function / @definition.method / @name, etc. Downstream
 * extraction needs no language branching.
 *
 * GMod-specific constructs (function GM:X, ENT.X=, SWEP.X=, PANEL:X, metatable
 * methods) are all sub-forms of `function_declaration` (method_index_expression
 * name) or `assignment_statement` (field on a table). F1.1 captures the
 * function/method definitions; F1.2 adds string-routing captures
 * (hook.Add/net.Start) and F1.3 adds scope-resolution captures.
 *
 * tree-sitter-lua node names (verified S1 spike):
 *   - function_declaration: name (identifier | method_index_expression |
 *     dot_index_expression), parameters, body
 *   - method_index_expression: table (identifier), method (identifier)
 *     — matches `GM:Foo`, `ply:Foo`
 *   - dot_index_expression: table (identifier), field (identifier)
 *     — matches `GM.Foo`, `ENT.Foo`
 *   - local_declaration / variable_declaration / assignment_statement
 */
export const LUA_QUERIES = `
; ── Function definitions ───────────────────────────────────────────────
; function foo() ... end  (free function; also covers local function foo()
; since 0.2.0 parses the latter as local_declaration -> function_declaration)
(function_declaration
  name: (identifier) @name) @definition.function

; function GM:Foo() / function ply:Foo() / function PANEL:Init()  (method)
(function_declaration
  name: (method_index_expression
    table: (identifier) @receiver
    method: (identifier) @name)) @definition.method

; function obj.Foo()  (dot-index "method", e.g. ENT.Initialize = function)
(function_declaration
  name: (dot_index_expression
    table: (identifier) @receiver
    field: (identifier) @name)) @definition.method

; ── Function calls ─────────────────────────────────────────────────────
; All three Lua call forms — func() / obj:method() / obj.field() — captured
; as a single @call node. The Lua callExtractor's extractLanguageCallSite hook
; dispatches on the name child's node type (identifier | method_index_expression
; | dot_index_expression) because generic call-analysis utils only know
; JS/Python field names (object/value), not Lua's (table/field/method).
; Capturing the whole function_call lets the hook read any name shape itself.
(function_call) @call
`;
