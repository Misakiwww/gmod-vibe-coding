/**
 * `WorkspaceResolutionIndex` — scope-tied lookup tables built ONCE
 * per resolution run, after `populateOwners` and before any
 * resolution pass.
 *
 * ## Scope (what lives here vs. what lives in `SemanticModel`)
 *
 * This index carries only the lookups that return a `Scope` — things
 * `SemanticModel` structurally cannot provide:
 *
 *   - `classScopeByDefId` — class def `nodeId` → `Scope`. Needed so
 *     passes can read `scope.bindings`, `scope.typeBindings`, and
 *     `scope.ownedDefs`. SemanticModel's `TypeRegistry` carries class
 *     metadata but not the `Scope`.
 *   - `classScopeIdToDefId` — inverse of `classScopeByDefId`. O(1)
 *     reverse lookup (Scope.id → class def nodeId) for the implicit-
 *     `this` overload picker.
 *   - `moduleScopeByFile` — file path → `Scope` of the root `Module`.
 *     Used by cross-file return-type propagation, `findExportedDef`,
 *     and `findExportedDefByName`'s workspace-wide fallback.
 *     SymbolTable indexes symbols, not scopes.
 *
 * Symbol lookups live on `SemanticModel`:
 *   - Owner-keyed method lookup → `model.methods.lookupAllByOwner`
 *     (populated by the legacy parse phase via `symbolTable.add` AND
 *     by scope-resolution's reconciliation pass in `runScopeResolution`,
 *     which adds `parsed.localDefs[i].ownerId` entries missed by the
 *     legacy extractor for registry-primary languages).
 *   - Name-keyed callable lookup → `model.methods.lookupMethodByName`
 *     and `model.symbols.lookupCallableByName`.
 *   - File-indexed symbol lookup → `model.symbols.lookupExactAll`.
 *
 * This split preserves the single-source-of-truth invariant
 * documented in `ScopeResolver`'s contract file: symbol-indexed
 * lookups live on `SemanticModel` for the whole codebase; only
 * scope-shaped lookups (which `SemanticModel` doesn't carry) live
 * here.
 *
 * Build cost is O(totalScopes). Read-only after construction.
 */
import type { ParsedFile, Scope, ScopeId, ScopeTree, SymbolDefinition } from '../../../_shared/index.js';
export interface WorkspaceResolutionIndex {
    /** Class def `nodeId` → that class's `Scope`. */
    readonly classScopeByDefId: ReadonlyMap<string, Scope>;
    /** Inverse of `classScopeByDefId`: class `Scope.id` → class def `nodeId`.
     *  Built in the same pass; used by the implicit-`this` overload picker
     *  in `free-call-fallback.ts` to skip an O(C) reverse scan. */
    readonly classScopeIdToDefId: ReadonlyMap<ScopeId, string>;
    /** Module scope by file path. */
    readonly moduleScopeByFile: ReadonlyMap<string, Scope>;
    /** Precomputed `simpleName → first module-local callable def` (the
     *  workspace-wide fallback of `findExportedDefByName`). Materialized here
     *  ONCE from the resident module scopes so that fallback is an O(1) lookup
     *  instead of an O(files) scan over every module scope's bindings on each
     *  unresolved free call — which, under the disk-backed scopeTree, would
     *  otherwise fault every module scope in from disk per call (the throughput
     *  killer). "First module-local callable in `moduleScopeByFile` order" is the
     *  exact semantics the old scan returned, so it is byte-identical. */
    readonly exportedCallableByName: ReadonlyMap<string, SymbolDefinition>;
}
/**
 * Build the workspace scope-lookup index. When `scopeTree` is supplied (the live
 * pipeline), the `Scope`-valued maps are id-backed views that delegate to it —
 * so this index never pins `Scope` objects and the disk seal can actually
 * reclaim them. Without it (unit tests), the legacy direct `Map<K, Scope>` form
 * is returned unchanged.
 */
export declare function buildWorkspaceResolutionIndex(parsedFiles: readonly ParsedFile[], scopeTree?: ScopeTree): WorkspaceResolutionIndex;
