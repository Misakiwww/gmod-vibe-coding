export const INDEX_INCOMPLETE_REASONS = [
    'incremental-in-progress',
    'embedding-checkpoint-pending',
];
/** Stable machine-readable reasons an index cannot be certified complete. */
export function getIndexIncompleteReasons(meta) {
    const reasons = [];
    if (meta?.incrementalInProgress)
        reasons.push('incremental-in-progress');
    if (meta?.embeddingCheckpoint)
        reasons.push('embedding-checkpoint-pending');
    return reasons;
}
