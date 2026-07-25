/**
 * Pipeline orchestrator — dependency-ordered ingestion pipeline.
 *
 * The pipeline is composed of named phases with explicit dependencies.
 * Each phase is defined in its own file under `pipeline-phases/`.
 * The runner in `pipeline-phases/runner.ts` executes phases in
 * topological order, passing typed outputs from upstream phases as
 * inputs to downstream phases.
 *
 * To add a new phase:
 * 1. Create a new file in `pipeline-phases/` following the pattern
 * 2. Export it from `pipeline-phases/index.ts`
 * 3. Add it to the `ALL_PHASES` array below
 *
 * See ARCHITECTURE.md for the full phase dependency diagram.
 */
import { createKnowledgeGraph } from '../graph/graph.js';
import { runPipeline, getPhaseOutput, scanPhase, structurePhase, markdownPhase, cobolPhase, parsePhase, routesPhase, 
// glua-intel fork: GMod string routing (hook/net). No-op for non-Lua repos.
gmodRoutesPhase, 
// glua-intel fork: GMod scope-resolution (metatype + engine signatures).
gmodMetatypePhase, 
// glua-intel fork: GMod free-function CALLS edges (scope-resolution skips Lua).
gmodCallsPhase, toolsPhase, ormPhase, crossFilePhase, scopeResolutionPhase, springConfigPhase, pruneLocalSymbolsPhase, taintSummariesPhase, callSummariesPhase, mroPhase, diPhase, communitiesPhase, processesPhase, PhaseRegistry, } from './pipeline-phases/index.js';
// ── Phase registry ─────────────────────────────────────────────────────────
/**
 * All pipeline phases with their dependency relationships.
 *
 * Phase dependency graph:
 *
 *   scan → structure → [springConfig, markdown, cobol] → parse → [routes, tools, orm]
 *     → crossFile → scopeResolution → pruneLocalSymbols
 *     → mro → di → communities → processes
 *
 * To add a new phase: create a file in pipeline-phases/, export the phase
 * object, and `.register()` it at the appropriate position below. Opt-in
 * phases pass an `enabledWhen` predicate (issue #2080 phase-registry seam) —
 * the legacy `if (!skipGraphPhases)` guard is now expressed that way on the
 * three graph phases, with no change in behaviour.
 *
 * Exported for the parity test (`pipeline-phase-registry.test.ts`), which
 * asserts the produced list is byte-identical to the legacy array for every
 * options combination.
 */
export function buildPhaseList(options) {
    return (new PhaseRegistry()
        .register(scanPhase)
        .register(structurePhase)
        .register(springConfigPhase)
        .register(markdownPhase)
        .register(cobolPhase)
        .register(parsePhase)
        .register(routesPhase)
        // glua-intel: GMod hook/net string routing. No-op for non-Lua repos
        // (early-returns when no .lua files). Runs after parse (needs allPaths).
        .register(gmodRoutesPhase)
        // glua-intel: GMod metatype scope-resolution (engine signatures +
        // FindMetaTable method tables). No-op for non-Lua repos.
        .register(gmodMetatypePhase)
        // glua-intel: GMod free-function CALLS edges (Lua has no scope-resolution,
        // so generic CALLS emission skips it — this phase fills the gap, unblocking
        // impact/context/process/trace on Lua repos). No-op for non-Lua repos.
        .register(gmodCallsPhase)
        .register(toolsPhase)
        .register(ormPhase)
        .register(crossFilePhase)
        .register(scopeResolutionPhase)
        .register(pruneLocalSymbolsPhase)
        // M4 (#2084): interprocedural taint fixpoint — the first real opt-in
        // pdg-gated phase. Off ⇒ absent ⇒ byte-identical graph. No always-on
        // phase depends on it (a filtered-out dep would throw in getPhaseOutput).
        .register(taintSummariesPhase, { enabledWhen: (o) => o.pdg === true })
        .register(callSummariesPhase, { enabledWhen: (o) => o.pdg === true })
        .register(mroPhase, { enabledWhen: (o) => !o.skipGraphPhases })
        .register(diPhase, { enabledWhen: (o) => !o.skipGraphPhases })
        .register(communitiesPhase, { enabledWhen: (o) => !o.skipGraphPhases })
        .register(processesPhase, { enabledWhen: (o) => !o.skipGraphPhases })
        // Normalize a missing options object once here so phase predicates above
        // take a required PipelineOptions and need no `?.` guard (#2080 review S1).
        .build(options ?? {}));
}
// ── Pipeline orchestrator ─────────────────────────────────────────────────
export const runPipelineFromRepo = async (repoPath, onProgress, options) => {
    const graph = createKnowledgeGraph();
    const pipelineStart = Date.now();
    const phases = buildPhaseList(options);
    const results = await runPipeline(phases, {
        repoPath,
        graph,
        onProgress,
        options,
        pipelineStart,
    });
    // Extract final results for the PipelineResult contract
    const { totalFiles, usedWorkerPool } = getPhaseOutput(results, 'parse');
    let communityResult;
    let processResult;
    const scopeResolutionOutput = getPhaseOutput(results, 'scopeResolution');
    const resolutionOutcomes = scopeResolutionOutput.resolutionOutcomes;
    // Streamed PDG-emit manifest (#2202): present only when streaming was on.
    const pdgEmitManifest = scopeResolutionOutput.pdgEmitManifest;
    if (!options?.skipGraphPhases) {
        communityResult = getPhaseOutput(results, 'communities').communityResult;
        processResult = getPhaseOutput(results, 'processes').processResult;
    }
    onProgress({
        phase: 'complete',
        percent: 100,
        message: communityResult && processResult
            ? `Graph complete! ${communityResult.stats.totalCommunities} communities, ${processResult.stats.totalProcesses} processes detected.`
            : 'Graph complete! (graph phases skipped)',
        stats: {
            filesProcessed: totalFiles,
            totalFiles,
            nodesCreated: graph.nodeCount,
        },
    });
    return {
        graph,
        repoPath,
        totalFileCount: totalFiles,
        communityResult,
        processResult,
        resolutionOutcomes,
        usedWorkerPool,
        pdgEmitManifest,
    };
};
