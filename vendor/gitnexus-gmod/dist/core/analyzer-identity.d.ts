/**
 * Reproducible analyzer identity stamped into RepoMeta after a successful run.
 *
 * Schema v4 uses length-prefixed canonical frames. Build files and runtime
 * artifacts contribute SHA-256 payload digests, so a validated stat inventory
 * can safely reuse those expensive per-file digests across short-lived CLI and
 * server-worker processes. The cache is only an optimization: malformed,
 * mismatched, or missing entries are rehashed, and every identity calculation
 * performs a final return-boundary inventory before returning.
 *
 * `invokedArtifact` remains in the receipt for diagnostics, but is deliberately
 * excluded from semantic freshness. The CLI and the server analyze worker are
 * different entry files inside the same build tree; alternating between them
 * must not make an otherwise identical index stale.
 */
import type { AnalyzerRunnerIdentity } from '../storage/repo-manager.js';
export declare const ANALYZER_RUNNER_IDENTITY_SCHEMA_VERSION: 4;
export interface AnalyzerIdentityTraversalLimits {
    buildEntries: number;
    buildDepth: number;
    buildBytes: number;
    runtimePackages: number;
    runtimeEdges: number;
    runtimeEntries: number;
    runtimeDepth: number;
    runtimePayloads: number;
    runtimeBytes: number;
    resolutionAncestors: number;
}
export interface AnalyzerIdentityResolveOptions {
    /** Override the persistent digest-cache directory (primarily for tests). */
    cacheDirectory?: string;
    /** Tighten traversal limits for constrained hosts/tests; never raises production bounds. */
    traversalLimits?: Partial<AnalyzerIdentityTraversalLimits>;
    /** Observe actual file payload reads; cache hits do not invoke this callback. */
    onHashedInput?: (input: {
        kind: 'build' | 'runtime-artifact';
        path: string;
        bytes: number;
    }) => void;
    /** Observe cold-path topology work; a complete cache hit emits nothing. */
    onCacheMissWork?: (input: {
        kind: 'directory-walk' | 'manifest-read';
        path: string;
    }) => void;
    /** Observe complete return-boundary cache validations (primarily for tests). */
    onCacheValidationPass?: (input: {
        guardCount: number;
    }) => void;
}
export type AnalyzerRunnerSemanticIdentity = Omit<AnalyzerRunnerIdentity, 'invokedArtifact'>;
/**
 * Normalize a raw diagnostic receipt for freshness comparison. The entrypoint
 * is the only excluded field; malformed/legacy receipts never compare equal.
 */
export declare function normalizeAnalyzerRunnerIdentityForComparison(identity: unknown): AnalyzerRunnerSemanticIdentity | null;
/** Resolve the identity of the analyzer build and runtime executing now. */
export declare function resolveAnalyzerRunnerIdentity(analyzerModuleUrl: string, options?: AnalyzerIdentityResolveOptions): AnalyzerRunnerIdentity;
/**
 * Semantic freshness comparison. Both receipts must be well-formed schema-v4
 * values; only the diagnostic entrypoint field is normalized away.
 */
export declare function analyzerRunnerIdentitiesEqual(indexedIdentity: unknown, currentIdentity: unknown): boolean;
/**
 * Capture analyzer identity before invoking a loader that may evaluate the
 * analyzer module graph. The explicit receipt is then threaded into analysis
 * and checked again immediately before metadata commit.
 */
export declare function captureAnalyzerIdentityBeforeLoad<T>(analyzerModuleUrl: string, loader: () => Promise<T>, options?: AnalyzerIdentityResolveOptions): Promise<{
    runnerIdentity: AnalyzerRunnerIdentity;
    loaded: T;
}>;
/** Re-resolve immediately before commit and reject analyzer mutation mid-run. */
export declare function finalizeAnalyzerRunnerIdentity(analyzerModuleUrl: string, startedWith: AnalyzerRunnerIdentity, options?: AnalyzerIdentityResolveOptions): AnalyzerRunnerIdentity;
