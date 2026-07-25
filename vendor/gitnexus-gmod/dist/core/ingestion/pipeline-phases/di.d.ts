/**
 * Phase: di
 *
 * Framework-neutral dependency-injection resolution. Routes `Property` nodes
 * by `properties.language` to the per-language field matchers registered in
 * `di-extractors/` (`DI_MATCHERS` — same registry seam shape as
 * `SCOPE_RESOLVERS`), then fans each match out to `INJECTS` edges from the
 * consumer Class node to every Class implementing the matched element
 * interface.
 *
 * This file names NO language or framework: which fields count as
 * container-injected — and why — is entirely the registered matcher's
 * business (see `di-extractors/` for the matchers and their semantics,
 * including deliberate annotation exclusions). The matcher also supplies the
 * human-readable edge `reason`, so framework specifics stay in the payload,
 * never in this phase.
 *
 * The resolution uses ONLY graph data — Property nodes, `HAS_PROPERTY` edges,
 * `IMPLEMENTS` edges, and Interface nodes. No filesystem access is performed:
 * the structural information was already extracted by earlier parse /
 * structure phases.
 *
 * Interface resolution is scoped to the CANDIDATE'S OWN language and prefers
 * qualified names: a dotted element type resolves via the language's
 * `qualifiedName` index; a bare simple name resolves only while unique within
 * that language. Ambiguous names — simple OR qualified (a qualifiedName has
 * no file-path component, so the same package+name duplicated across monorepo
 * modules collides too) — fail CLOSED — no edge, never
 * last-writer-wins — but observably: skips are counted in the phase output's
 * `ambiguousSkipped` and named in an isDev debug log, so "no DI fields" is
 * distinguishable from "all candidates ambiguous". Same-package/import-aware
 * disambiguation is a documented follow-up (see the plan's Deferred work).
 *
 * @deps    mro
 * @reads   graph (Property nodes, HAS_PROPERTY edges, IMPLEMENTS edges, Interface nodes)
 * @writes  graph (INJECTS edges)
 */
import type { PipelinePhase } from './types.js';
export interface DIOutput {
    injectsEdges: number;
    fieldsScanned: number;
    /** Candidates skipped because their element type name — bare simple name
     *  or dotted qualified name — matched more than one Interface within the
     *  candidate's language (fail-closed). */
    ambiguousSkipped: number;
}
export declare const diPhase: PipelinePhase<DIOutput>;
