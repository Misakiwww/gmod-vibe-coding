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
export declare const luaProvider: import("../language-provider.js").LanguageProvider;
