/**
 * Warning attached to search responses when BM25/FTS is degraded. Prefers the
 * live extension-load failure (with LadybugDB's real reason, #2374) over the
 * generic indexes-missing message, so "indexes exist but the extension broke"
 * is not misreported as missing indexes.
 */
export declare const ftsDegradedWarning: () => string;
export declare const SUPPORTED_FTS_STEMMERS: ReadonlySet<string>;
export interface CreateSearchFTSIndexesOptions {
    onIndexStart?: (table: string, indexName: string) => void;
    onIndexReady?: (table: string, indexName: string) => void;
}
/**
 * Resolve + validate `GITNEXUS_FTS_STEMMER` once, up front at analyze startup,
 * and cache it. An invalid value throws here — in milliseconds — instead of
 * ~85% into a run (after the expensive parse/scope-resolution work). The cached
 * value is what {@link getSearchFTSStemmer} returns for the rest of the run, so
 * config is read and validated in exactly one place.
 */
export declare function initialiseSearchFTSStemmer(): string;
/**
 * Return the stemmer resolved by {@link initialiseSearchFTSStemmer}. Falls back
 * to resolving on demand when init was never called (read-only hosts, unit
 * tests) so validation always applies.
 */
export declare function getSearchFTSStemmer(): string;
/**
 * Drop every configured FTS index (no-op per index when absent or unloadable
 * — `dropFTSIndex` tolerates both). Callable ahead of any DML that mutates an
 * FTS-indexed table's rows: LadybugDB's FTS extension is not proven to
 * survive a DETACH DELETE against a table that still carries a live index
 * from a prior run (#2589) — dropping first removes that hazard entirely,
 * regardless of whether it also fixed a specific native inconsistency.
 */
export declare function dropSearchFTSIndexes(): Promise<void>;
export declare function createSearchFTSIndexes(options?: CreateSearchFTSIndexesOptions): Promise<void>;
export declare function verifySearchFTSIndexes(executeQuery: (cypher: string) => Promise<unknown[]>): Promise<string[]>;
export interface BuildSearchIndexesResult {
    ok: boolean;
    error?: string;
}
/**
 * Build + verify FTS indexes, catching any failure instead of letting it
 * propagate. `createSearchFTSIndexes` re-tokenizes every stored row on every
 * analyze run (see the `ponytail:` comment above) — a native LadybugDB
 * tokenizer error on a single pre-existing row (e.g. a "Failed calling
 * LOWER: Invalid UTF-8", #2544/#2546) must not discard an otherwise-
 * successful analyze's graph/embeddings work. The caller degrades keyword
 * search for this run instead, mirroring the existing FTS-extension-
 * unavailable degrade path in `run-analyze.ts`.
 */
export declare function buildSearchIndexesOrDegrade(executeQuery: (cypher: string) => Promise<unknown[]>, options?: CreateSearchFTSIndexesOptions): Promise<BuildSearchIndexesResult>;
