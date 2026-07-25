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
export const LUA_TAINT_MODEL = {
    sources: [
        {
            type: 'call-result',
            kind: 'remote-input',
            receivers: ['net'],
            methods: [
                'ReadString',
                'ReadType',
                'ReadFloat',
                'ReadDouble',
                'ReadInt',
                'ReadUInt',
                'ReadShort',
                'ReadLong',
                'ReadChar',
                'ReadBool',
                'ReadNormal',
                'ReadBit',
                'ReadEntity',
                'ReadPlayer',
                'ReadVector',
                'ReadAngle',
                'ReadColor',
                'ReadData',
                'ReadTable',
                'ReadMatrix',
            ],
        },
    ],
    sinks: [
        // code-injection: arbitrary Lua / JS code from a string
        { name: 'RunString', kind: 'code-injection', args: [0], global: true },
        { name: 'RunStringEx', kind: 'code-injection', args: [0], global: true },
        { name: 'CompileString', kind: 'code-injection', args: [0], global: true },
        { name: 'loadstring', kind: 'code-injection', args: [0], global: true },
        { name: 'JavaScript', kind: 'code-injection', args: [0], receivers: ['util'] },
        // command-injection: engine console command / OS command / per-player command
        { name: 'RunConsoleCommand', kind: 'command-injection', global: true },
        { name: 'execute', kind: 'command-injection', args: [0], receivers: ['os'] },
        { name: 'ConCommand', kind: 'command-injection', args: [0], anyReceiver: true },
        // path-traversal: filesystem mutation by path argument
        { name: 'Write', kind: 'path-traversal', receivers: ['file'] },
        { name: 'Append', kind: 'path-traversal', receivers: ['file'] },
        { name: 'Open', kind: 'path-traversal', args: [0], receivers: ['file'] },
        { name: 'Delete', kind: 'path-traversal', args: [0], receivers: ['file'] },
        { name: 'CreateDir', kind: 'path-traversal', args: [0], receivers: ['file'] },
        // sql-injection: raw SQL string execution
        { name: 'Query', kind: 'sql-injection', anyReceiver: true },
        { name: 'QueryRow', kind: 'sql-injection', anyReceiver: true },
    ],
    sanitizers: [
        { name: 'SQLStr', global: true, neutralizes: ['sql-injection'] },
    ],
};
