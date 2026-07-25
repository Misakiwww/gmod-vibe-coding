interface ImportEdge {
    source: string;
    target: string;
}
/**
 * Return one deterministic concrete cycle for every cyclic strongly connected
 * component in the file import graph.
 */
export declare function findImportCycles(edges: ImportEdge[]): string[][];
export {};
