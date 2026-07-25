/**
 * Phase: gmod-metatype (glua-intel fork — GMod scope-resolution)
 *
 * GMod-specific scope resolution via metatype method tables + engine
 * signatures. The blind spot generic scope-resolution cannot cross: GMod's
 * `ply:GetArmor()` resolves through `FindMetaTable("Player")` + a metatable
 * method added elsewhere in the codebase, with the receiver's type inferred
 * from the *engine-defined* GM-method signature (GM:PlayerSpawn(ply) → ply is
 * Player), not from type annotations.
 *
 * Implemented as an INDEPENDENT phase (not GitNexus scope-resolution SCOPE_RESOLVERS):
 * GMod has no import system, no MRO, duck-typed metatables — 90% of the
 * ScopeResolver contract is irrelevant. A dedicated phase is cheaper and
 * native to GMod semantics. See spike/f1-3-approach-decision.md.
 *
 * @deps parse (allPaths + Function/Method nodes built)
 * @reads  all .lua sources (re-parsed with the Lua grammar)
 * @writes graph: META_CALL edges (caller Function → meta Method definition),
 *         META_EXTENDS edges (FindMetaTable call → type string)
 * @output metatypeRegistry { Player → [GetArmor, GetGMInt, ...], ... }
 *
 * F1.3 scope: engine-signature-typed receivers (GM method params ply/ent/wep)
 * resolve with high confidence. Inferred/local-aliased receivers (local X =
 * FindMetaTable) resolve when the alias is in scope. Dynamic dispatch
 * (obj[name]()) is unresolved (Phase 2 coverage).
 */
import type { PipelinePhase } from './types.js';
interface MetaMethod {
    metatype: string;
    methodName: string;
    filePath: string;
    startLine: number;
}
export interface GmodMetatypeOutput {
    metatypeRegistry: Map<string, MetaMethod[]>;
}
export declare const gmodMetatypePhase: PipelinePhase<GmodMetatypeOutput>;
export {};
