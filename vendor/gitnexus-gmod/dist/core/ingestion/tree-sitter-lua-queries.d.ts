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
export declare const LUA_QUERIES = "\n; \u2500\u2500 Function definitions \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\n; function foo() ... end  (free function; also covers local function foo()\n; since 0.2.0 parses the latter as local_declaration -> function_declaration)\n(function_declaration\n  name: (identifier) @name) @definition.function\n\n; function GM:Foo() / function ply:Foo() / function PANEL:Init()  (method)\n(function_declaration\n  name: (method_index_expression\n    table: (identifier) @receiver\n    method: (identifier) @name)) @definition.method\n\n; function obj.Foo()  (dot-index \"method\", e.g. ENT.Initialize = function)\n(function_declaration\n  name: (dot_index_expression\n    table: (identifier) @receiver\n    field: (identifier) @name)) @definition.method\n\n; \u2500\u2500 Function calls \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\n; All three Lua call forms \u2014 func() / obj:method() / obj.field() \u2014 captured\n; as a single @call node. The Lua callExtractor's extractLanguageCallSite hook\n; dispatches on the name child's node type (identifier | method_index_expression\n; | dot_index_expression) because generic call-analysis utils only know\n; JS/Python field names (object/value), not Lua's (table/field/method).\n; Capturing the whole function_call lets the hook read any name shape itself.\n(function_call) @call\n";
