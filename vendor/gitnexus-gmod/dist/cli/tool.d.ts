/**
 * Direct CLI Tool Commands
 *
 * Exposes GitNexus tools (query, context, impact, cypher, check) as direct CLI commands.
 * Bypasses MCP entirely — invokes LocalBackend directly for minimal overhead.
 *
 * Usage:
 *   gitnexus query "authentication flow"
 *   gitnexus context --name "validateUser"
 *   gitnexus impact --target "AuthService" --direction upstream
 *   gitnexus cypher "MATCH (n:Function) RETURN n.name LIMIT 10"
 *
 * Note: Output goes to stdout via fs.writeSync(fd 1), bypassing LadybugDB's
 * native module which captures the Node.js process.stdout stream during init.
 * See the output() function for details (#324).
 */
export declare function queryCommand(queryText: string | undefined, options?: {
    query?: string;
    repo?: string;
    branch?: string;
    context?: string;
    goal?: string;
    limit?: string;
    content?: boolean;
}): Promise<void>;
export declare function contextCommand(name: string, options?: {
    repo?: string;
    branch?: string;
    file?: string;
    uid?: string;
    limit?: string;
    content?: boolean;
}): Promise<void>;
export declare function impactCommand(target?: string, options?: {
    direction?: string;
    mode?: string;
    line?: string;
    repo?: string;
    branch?: string;
    uid?: string;
    file?: string;
    kind?: string;
    depth?: string;
    includeTests?: boolean;
    limit?: string;
    offset?: string;
    summaryOnly?: boolean;
}): Promise<void>;
export declare function cypherCommand(query: string, options?: {
    repo?: string;
    branch?: string;
    limit?: string;
}): Promise<void>;
/**
 * GMod string-routing query (glua-intel fork — F1.4.2).
 *
 * Answers "who registers / listens to hook event X, and who starts / receives
 * net string X?" — the grep-on-string-token question this platform exists to
 * replace. Wraps a parameterized cypher over the HOOK_ROUTE / NET_CHANNEL
 * edges emitted by gmodRoutesPhase (F1.2). Delegates to cypherCommand so it
 * inherits callTool / output / --limit handling unchanged.
 *
 * Usage: gitnexus gmod_routes "RoundStart" --repo <repo>
 */
export declare function gmodRoutesCommand(event: string, options?: {
    repo?: string;
    branch?: string;
    limit?: string;
}): Promise<void>;
/**
 * GMod metatype scope-resolution query (glua-intel fork — F1.4.2).
 *
 * Answers "where is meta method X called, and what metatype does its receiver
 * resolve to?" — crossing the blind spot generic scope-resolution cannot.
 * Wraps a parameterized cypher over the META_CALL edges emitted by
 * gmodMetatypePhase (F1.3). Delegates to cypherCommand.
 *
 * Usage: gitnexus gmod_metatype "GetArmor" --repo <repo>
 */
export declare function gmodMetatypeCommand(method: string, options?: {
    repo?: string;
    branch?: string;
    limit?: string;
}): Promise<void>;
/**
 * GMod orphan-routing report (glua-intel fork — F2.1).
 *
 * Answers "which net strings are started but never received (or vice versa),
 * and which hook events are registered but never run?" — the dead-route
 * question grep can never answer. Wraps an aggregation cypher over the
 * HOOK_ROUTE / NET_CHANNEL edges emitted by gmodRoutesPhase (F1.2): a string
 * node with edges of only one role (size(collect(DISTINCT reason)) = 1) is an
 * orphan. net orphans (type=net, default) are highest signal — a net message
 * fired with no listener, or a listener for a message nothing sends, is almost
 * always a real bug (e.g. a format string accidentally used as the net name).
 * hook register-only is often a legit engine-fired event (PlayerSpawn etc.),
 * so hook orphans are reported only on explicit --type hook|all.
 *
 * Usage: gitnexus gmod_orphans --repo <repo> [--type net|hook|all] [--limit N]
 */
export declare function gmodOrphansCommand(options?: {
    type?: string;
    repo?: string;
    branch?: string;
    limit?: string;
}): Promise<void>;
/**
 * GMod method scope 2D lookup (glua-intel fork — F1.4 gmod_scope).
 *
 * Full method footprint: definition node + every META_CALL call site, ordered
 * together. Replaces grep-on-name which conflates same-named methods across
 * PANEL/SWEP/ENT/meta tables. Pairs with gmod_metatype (which lists only the
 * callers); gmod_scope adds the definition and presents both in one view.
 *
 * Usage: gitnexus gmod_scope "SetGM" --repo <repo>
 */
export declare function gmodScopeCommand(method: string, options?: {
    repo?: string;
    branch?: string;
    limit?: string;
}): Promise<void>;
export declare function detectChangesCommand(options?: {
    scope?: string;
    baseRef?: string;
    repo?: string;
    branch?: string;
    limit?: string;
}): Promise<void>;
export declare function checkCommand(options?: {
    cycles?: boolean;
    json?: boolean;
    repo?: string;
    branch?: string;
}): Promise<void>;
export declare function traceCommand(from?: string, to?: string, options?: {
    fromUid?: string;
    fromFile?: string;
    toUid?: string;
    toFile?: string;
    depth?: string;
    repo?: string;
    branch?: string;
    includeTests?: boolean;
}): Promise<void>;
