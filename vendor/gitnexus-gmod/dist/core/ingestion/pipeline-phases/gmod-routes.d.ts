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
import type { PipelinePhase } from './types.js';
export interface GmodRouteEdge {
    event: string;
    filePath: string;
    startLine: number;
    role: 'register' | 'call' | 'start' | 'receive';
}
export interface GmodRoutesOutput {
    hookRoutes: Map<string, GmodRouteEdge[]>;
    netRoutes: Map<string, GmodRouteEdge[]>;
}
export declare const gmodRoutesPhase: PipelinePhase<GmodRoutesOutput>;
