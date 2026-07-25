import { parseTruthyEnv } from './utils/env.js';
const LOCAL_VALUE_LABELS = new Set(['Const', 'Variable', 'Static']);
const KEEP_LOCAL_VALUE_SYMBOLS_ENV = 'GITNEXUS_KEEP_LOCAL_VALUE_SYMBOLS';
export const shouldKeepLocalValueSymbols = () => parseTruthyEnv(process.env[KEEP_LOCAL_VALUE_SYMBOLS_ENV]);
const emptyStats = (skippedByEnv) => ({
    candidateNodes: 0,
    prunedNodes: 0,
    keptWithSemanticEdges: 0,
    skippedByEnv,
});
const isLocalValueCandidate = (node) => {
    if (!LOCAL_VALUE_LABELS.has(node.label))
        return false;
    return node.properties.scope === 'block';
};
// True when `rel` is the structural `File -> DEFINES -> candidate` edge. Callers
// guard on the candidate already being the edge target, so only the source label
// needs checking here.
const isFileDefinesEdge = (graph, rel) => {
    if (rel.type !== 'DEFINES')
        return false;
    return graph.getNode(rel.sourceId)?.label === 'File';
};
export const pruneLocalValueSymbols = (graph, options = {}) => {
    if (options.keepLocalValueSymbols ?? shouldKeepLocalValueSymbols()) {
        return emptyStats(true);
    }
    const candidateIds = new Set();
    for (const node of graph.iterNodes()) {
        if (isLocalValueCandidate(node))
            candidateIds.add(node.id);
    }
    if (candidateIds.size === 0)
        return emptyStats(false);
    const candidatesWithSemanticEdges = new Set();
    for (const rel of graph.iterRelationships()) {
        // Any outgoing edge from a candidate is a semantic edge: the only structural
        // edge a block-local value symbol carries is the incoming File -> DEFINES, on
        // which the candidate is the target, never the source.
        if (candidateIds.has(rel.sourceId)) {
            candidatesWithSemanticEdges.add(rel.sourceId);
        }
        // An incoming edge is semantic unless it is the structural File -> DEFINES.
        if (candidateIds.has(rel.targetId)) {
            if (!isFileDefinesEdge(graph, rel)) {
                candidatesWithSemanticEdges.add(rel.targetId);
            }
        }
    }
    let prunedNodes = 0;
    for (const candidateId of candidateIds) {
        if (candidatesWithSemanticEdges.has(candidateId))
            continue;
        if (graph.removeNode(candidateId))
            prunedNodes++;
    }
    return {
        candidateNodes: candidateIds.size,
        prunedNodes,
        keptWithSemanticEdges: candidatesWithSemanticEdges.size,
        skippedByEnv: false,
    };
};
