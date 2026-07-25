import type { RepoMeta } from '../storage/repo-manager.js';
export declare const INDEX_INCOMPLETE_REASONS: readonly ["incremental-in-progress", "embedding-checkpoint-pending"];
export type IndexIncompleteReason = (typeof INDEX_INCOMPLETE_REASONS)[number];
/** Stable machine-readable reasons an index cannot be certified complete. */
export declare function getIndexIncompleteReasons(meta: Pick<RepoMeta, 'incrementalInProgress' | 'embeddingCheckpoint'> | null | undefined): IndexIncompleteReason[];
