/**
 * Phase: gmod-routes (glua-intel fork — GMod string routing)
 *
 * Captures GMod's string-dispatched implicit routing — the blind spot of
 * generic static analysis. `hook.Add("E", "id", fn)` / `hook.Run("E", ...)`
 * and `net.Start("N")` / `net.Receive("N", fn)` decouple caller and handler
 * via a runtime string key; this phase re-links them as graph edges so an
 * agent can ask "who listens to RoundStart?" and get a precise answer
 * (replacing the grep-on-string-token token-blackhole).
 *
 * @deps parse (needs allPaths + the Lua Function/Method nodes already built)
 * @reads   all .lua file contents (re-parsed with the Lua grammar)
 * @writes  graph: HOOK_ROUTE / NET_CHANNEL edges (File → CodeElement string node),
 *          plus CodeElement nodes for the event/net-string literals
 * @output  gmodRouteRegistry { hook: Map<string, edge[]>, net: Map<string, edge[]> }
 *
 * F1.2 scope: string capture + edge emission at FILE granularity (File node →
 * string-literal CodeElement node). Precise Function→Function linking of the
 * handler lands in F1.3 (after scope-resolution can resolve the handler
 * identifier to a Function node id). This keeps F1.2 verifiable in isolation:
 * "which files reference event-string E" is already grep-superior (structured,
 * confidence-tagged, deduped) and the edge infrastructure is identical.
 *
 * Opt-in: registered via buildPhaseList with enabledWhen keyed on Lua presence
 * (gmod routing only makes sense for Lua repos). No-op for non-Lua repos.
 */
import { getPhaseOutput } from './types.js';
import { readFileContents } from '../filesystem-walker.js';
import { createParserForLanguage } from '../../tree-sitter/parser-loader.js';
import { parseSourceSafe } from '../../tree-sitter/safe-parse.js';
import { SupportedLanguages } from '../../../_shared/index.js';
import { generateId } from '../../../lib/utils.js';
import { isDev } from '../utils/env.js';
import { logger } from '../../logger.js';
// tree-sitter-lua query: capture hook.Add/Run/Call + net.Start/Receive string args.
// Node names verified against tree-sitter-lua@0.2.0 (S1 spike CST dump):
//   function_call → name: (dot_index_expression table:@_tbl field:@_fn) → arguments
// We capture the first string argument (event/net name) + the call site line.
const GMOD_ROUTE_QUERY = `
(call_expression
  function: (dot_index_expression
    table: (identifier) @_tbl
    field: (identifier) @_fn)
  arguments: (arguments (string content: (string_content) @route_name) .))
(call_expression
  function: (dot_index_expression
    table: (identifier) @_tbl
    field: (identifier) @_fn)
  arguments: (arguments . (_) . (string content: (string_content) @route_name) .))
`;
const LUA_EXT = /\.lua$/i;
const isHookCall = (tbl, fn) => tbl === 'hook' && (fn === 'Add' || fn === 'Run' || fn === 'Call');
const isNetCall = (tbl, fn) => tbl === 'net' && (fn === 'Start' || fn === 'Receive');
// Re-parse one .lua file, extract all hook/net string-dispatch call sites.
// Returns the captured sites; the caller links them to graph nodes/edges.
const extractRoutesFromSource = async (source) => {
    const parser = await createParserForLanguage(SupportedLanguages.Lua);
    // parseSourceSafe: tree-sitter 0.21 crashes on JS strings >32767 chars;
    // chunked callback overload dodges it. Matches the production parse path.
    const tree = parseSourceSafe(parser, source);
    const root = tree.rootNode;
    const captures = [];
    // Walk the CST looking for call_expression whose function is a
    // dot_index_expression on `hook` or `net`. We inspect the AST directly
    // rather than compiling a Query (Query requires node-type validity we'd
    // re-validate per grammar version; direct walk is robust + simpler here).
    const visit = (node) => {
        if (node.type === 'function_call') {
            // tree-sitter-lua@0.2.0: the callee field is `name`, not `function`.
            const fn = node.childForFieldName?.('name');
            if (fn?.type === 'dot_index_expression') {
                const tblNode = fn.childForFieldName?.('table');
                const fieldNode = fn.childForFieldName?.('field');
                const tbl = tblNode?.text ?? '';
                const fnName = fieldNode?.text ?? '';
                if (isHookCall(tbl, fnName) || isNetCall(tbl, fnName)) {
                    const args = node.childForFieldName?.('arguments');
                    // First string-content among arguments = the event/net name.
                    if (args) {
                        const firstString = findFirstStringContent(args);
                        if (firstString) {
                            captures.push({
                                event: firstString.text,
                                role: roleFor(tbl, fnName),
                                startLine: (node.startPosition?.row ?? 0) + 1,
                            });
                        }
                    }
                }
            }
        }
        for (const child of node.namedChildren ?? [])
            visit(child);
    };
    visit(root);
    return captures;
};
const roleFor = (tbl, fn) => {
    if (tbl === 'hook')
        return fn === 'Add' ? 'register' : 'call';
    return fn === 'Start' ? 'start' : 'receive';
};
// Find the first string_content node among an arguments node's descendants.
const findFirstStringContent = (argsNode) => {
    const scan = (n) => {
        if (n.type === 'string_content')
            return n;
        for (const c of n.namedChildren ?? []) {
            const hit = scan(c);
            if (hit)
                return hit;
        }
        return null;
    };
    const hit = scan(argsNode);
    return hit ? { text: hit.text } : null;
};
export const gmodRoutesPhase = {
    name: 'gmodRoutes',
    deps: ['parse'],
    async execute(ctx, deps) {
        const { allPaths } = getPhaseOutput(deps, 'parse');
        const luaPaths = allPaths.filter((p) => LUA_EXT.test(p));
        if (luaPaths.length === 0) {
            return { hookRoutes: new Map(), netRoutes: new Map() };
        }
        const contents = await readFileContents(ctx.repoPath, luaPaths);
        const hookRoutes = new Map();
        const netRoutes = new Map();
        let edgeCount = 0;
        for (const [filePath, source] of contents) {
            // tree-sitter parse can throw on large / deep-recursion files
            // (node-tree-sitter 0.21 + tree-sitter-lua@0.2.0 edge case — seen on
            // 60KB+ real files). Skip unparseable files so one bad file never
            // aborts the whole phase; robustness floor for real codebases.
            let sites;
            try {
                sites = await extractRoutesFromSource(source);
            }
            catch (e) {
                if (isDev) {
                    logger.warn(`🎮 GMod routes: skipping unparseable ${filePath}: ${e.message}`);
                }
                continue;
            }
            for (const site of sites) {
                const edge = {
                    event: site.event,
                    filePath,
                    startLine: site.startLine,
                    role: site.role,
                };
                const target = isNetRole(site.role) ? netRoutes : hookRoutes;
                const list = target.get(site.event) ?? [];
                list.push(edge);
                target.set(site.event, list);
                // Emit graph edge: File node → string-literal CodeElement node.
                // (Function-level precision deferred to F1.3; File granularity is
                // already grep-superior and uses identical edge infrastructure.)
                const fileNodeId = generateId('File', filePath);
                const stringNodeId = generateId('CodeElement', isNetRole(site.role) ? `net:${site.event}` : `hook:${site.event}`);
                // Ensure the string-literal node exists (idempotent — addNode dedupes).
                ctx.graph.addNode({
                    id: stringNodeId,
                    label: 'CodeElement',
                    properties: {
                        name: site.event,
                        filePath,
                        startLine: site.startLine,
                        description: isNetRole(site.role)
                            ? `GMod net string "${site.event}"`
                            : `GMod hook event "${site.event}"`,
                    },
                });
                ctx.graph.addRelationship({
                    id: generateId(isNetRole(site.role) ? 'NET_CHANNEL' : 'HOOK_ROUTE', `${fileNodeId}->${stringNodeId}:${site.role}:${filePath}:${site.startLine}`),
                    sourceId: fileNodeId,
                    targetId: stringNodeId,
                    type: isNetRole(site.role) ? 'NET_CHANNEL' : 'HOOK_ROUTE',
                    confidence: 1.0,
                    reason: site.role,
                });
                edgeCount++;
            }
        }
        if (isDev) {
            logger.info(`🎮 GMod routes: ${hookRoutes.size} hook events, ${netRoutes.size} net strings, ${edgeCount} edges`);
        }
        return { hookRoutes, netRoutes };
    },
};
const isNetRole = (role) => role === 'start' || role === 'receive';
