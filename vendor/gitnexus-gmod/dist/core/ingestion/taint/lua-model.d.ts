/**
 * Built-in Lua (GMod GLua) taint model — glua-intel fork (#1 taint/PDG).
 *
 * GMod security surface: untrusted client input arrives via `net.Receive`
 * callbacks that call `net.Read*` to read attacker-controlled values; those
 * values can flow to dangerous server-side sinks (code/command execution,
 * filesystem writes, SQL). This model seeds `net.Read*` call results as
 * `remote-input` sources and flags the GMod dangerous-callable sinks.
 *
 * Source model: `net.Read*` are CALL-RESULT sources — the tainted value is the
 * call's return value, which the harvester captures when it is assigned to a
 * local (`local s = net.ReadString()` ⇒ `s` tainted). The common GMod idiom is
 * read-into-local then use, so call-result sources cover the prevalent shape.
 * Direct pass-through (`Sink(net.ReadString())`, no intermediate local) is a
 * known gap shared with the call-result source design across languages.
 *
 * Sink taxonomy (GMod dangerous callables):
 * - code-injection: `RunString` / `RunStringEx` / `CompileString` / `loadstring`
 *   (Lua string compilation), `util.JavaScript` (JS bridging).
 * - command-injection: `RunConsoleCommand` (engine console command — `say`,
 *   `kick`, rcon), `os.execute`, `ply:ConCommand` (per-player console command).
 * - path-traversal: `file.Write` / `file.Append` / `file.Open` / `file.Delete`
 *   / `file.CreateDir` (filesystem mutation by path).
 * - sql-injection: `sql.Query` / `sql.QueryRow` (raw SQL string).
 *
 * No XSS category: GMod does not render HTML, so there is no DOM-injection sink.
 *
 * Sanitizers: kept deliberately minimal (a false sanitizer kill hides a real
 * finding — see python-model header). Only `SQLStr` (GMod's SQL string escaper)
 * is registered; it neutralizes `sql-injection` only. `tostring` / string
 * formatting do NOT neutralize command/code injection (metacharacters survive)
 * and are intentionally absent.
 *
 * `:` (implicit-self) and `.` member calls both flatten to a dotted callee path
 * in the harvester (`ply.ConCommand`, `file.Write`), so sinks key on the final
 * method segment + receiver convention — same matcher substrate as other langs.
 */
import type { SourceSinkSanitizerSpec } from './source-sink-config.js';
export declare const LUA_TAINT_MODEL: SourceSinkSanitizerSpec;
