/**
 * Phase: gmod-calls (glua-intel fork — F2.3/F2.4 Lua CALLS edges)
 *
 * GitNexus's generic scope-resolution (which emits CALLS edges) does not run
 * for Lua — the provider ships mroStrategy:'none' + no-op importResolver, so
 * scope-resolution skips Lua entirely. Result: parse already builds 11k+
 * Function / 6k+ Method nodes, but ZERO CALLS edges connect them, which
 * cripples the platform's core value (impact / context / process / trace) on
 * Lua repos.
 *
 * This dedicated phase fills the gap by resolving Lua calls to their defining
 * nodes, covering BOTH free functions and member methods:
 *   - free call: `func(args)` -> Function node defining `func` (F2.3)
 *   - member call: `obj:method()` / `obj.field()` -> Method node defining that
 *     method (F2.4). Engine built-ins (ply:GetArmor etc.) are auto-filtered:
 *     only methods DEFINED in the indexed code resolve, so no noise from the
 *     thousands of C++ engine methods.
 *
 * It mirrors gmodMetatype (self-contained re-parse + global registry +
 * resolution), and complements META_CALL (which covers typed-receiver
 * `ply:method()` where ply's type is known). Member calls where the receiver
 * type is unknown still link to the same-named Method def — a honest signal.
 *
 * Caller granularity: a synthetic CodeElement per call site (file:line), like
 * META_CALL — Function-precise caller linkage needs scope-resolution wiring.
 *
 * @deps parse (allPaths + Function/Method nodes built)
 * @reads all .lua sources (re-parsed with the Lua grammar)
 * @writes graph: CALLS edges (caller CodeElement -> callee Function/Method)
 */
import type { PipelinePhase } from './types.js';
interface FuncDef {
    name: string;
    filePath: string;
    startLine: number;
}
interface MethodDef {
    name: string;
    filePath: string;
    startLine: number;
}
export interface GmodCallsOutput {
    funcRegistry: Map<string, FuncDef[]>;
    methodRegistry: Map<string, MethodDef[]>;
}
export declare const gmodCallsPhase: PipelinePhase<GmodCallsOutput>;
export {};
