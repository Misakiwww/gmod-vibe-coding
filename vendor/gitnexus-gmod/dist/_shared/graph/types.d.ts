/**
 * Graph type definitions — single source of truth.
 *
 * Both gitnexus (CLI) and gitnexus-web import from this package.
 * Do NOT add Node.js-specific or browser-specific imports here.
 */
import { SupportedLanguages } from '../languages.js';
export type NodeLabel = 'Project' | 'Package' | 'Module' | 'Folder' | 'File' | 'Class' | 'Function' | 'Method' | 'Variable' | 'Interface' | 'Enum' | 'Decorator' | 'Import' | 'Type' | 'CodeElement' | 'Community' | 'Process' | 'Struct' | 'Macro' | 'Typedef' | 'Union' | 'Namespace' | 'Trait' | 'Impl' | 'TypeAlias' | 'Const' | 'Static' | 'Property' | 'Record' | 'Delegate' | 'Annotation' | 'Constructor' | 'Template' | 'Section' | 'Route' | 'Tool' | 'BasicBlock';
export type NodeProperties = {
    name: string;
    filePath: string;
    startLine?: number;
    endLine?: number;
    language?: SupportedLanguages | string;
    isExported?: boolean;
    astFrameworkMultiplier?: number;
    astFrameworkReason?: string;
    heuristicLabel?: string;
    cohesion?: number;
    symbolCount?: number;
    keywords?: string[];
    description?: string;
    enrichedBy?: 'heuristic' | 'llm';
    processType?: 'intra_community' | 'cross_community';
    stepCount?: number;
    communities?: string[];
    entryPointId?: string;
    terminalId?: string;
    entryPointScore?: number;
    entryPointReason?: string;
    parameterCount?: number;
    level?: number;
    returnType?: string;
    declaredType?: string;
    /** Verbatim declared-type source text with generics preserved
     *  (e.g. `List<Shape>` where `declaredType` is the stripped `List`). */
    rawDeclaredType?: string;
    visibility?: string;
    isStatic?: boolean;
    isReadonly?: boolean;
    isAbstract?: boolean;
    isFinal?: boolean;
    isVirtual?: boolean;
    isOverride?: boolean;
    isAsync?: boolean;
    isPartial?: boolean;
    annotations?: string[];
    responseKeys?: string[];
    errorKeys?: string[];
    middleware?: string[];
    text?: string;
    /** BasicBlock: space-joined leaf callee names invoked in the block — the
     *  statement-precise inter-procedural reach substrate for impact mode. */
    callees?: string;
    [key: string]: unknown;
};
export type RelationshipType = 'CONTAINS' | 'CALLS' | 'INHERITS' | 'METHOD_OVERRIDES' | 'METHOD_IMPLEMENTS' | 'IMPORTS' | 'USES' | 'DEFINES' | 'DECORATES' | 'IMPLEMENTS' | 'EXTENDS' | 'HAS_METHOD' | 'HAS_PROPERTY' | 'ACCESSES' | 'MEMBER_OF' | 'STEP_IN_PROCESS' | 'HANDLES_ROUTE' | 'FETCHES' | 'HANDLES_TOOL' | 'ENTRY_POINT_OF' | 'WRAPS' | 'QUERIES'
/** Dependency-injection edge: a consumer class receives every implementer
 *  of interface `T` via a container-injected collection-typed field
 *  (`List<T>`, `Set<T>`, `Collection<T>`, or `Map<K,T>`). Precondition: the
 *  field carries an injection annotation recognized by a per-language
 *  matcher registered in `di-extractors/` (Java/Spring today: `@Autowired`
 *  or `@Inject`; `@Resource` is excluded — by-name-first semantics).
 *  Source = the consumer Class node (the one owning the field).
 *  Target = an implementing Class node.
 *  Framework specifics live in the `reason` payload (e.g.
 *  `Spring DI: @Autowired List<T>`), not in this type contract.
 *  Lets Cypher queries trace which beans the container injects into a given
 *  consumer, complementing the structural `IMPLEMENTS` heritage edges. */
 | 'INJECTS'
/** Vue component event system: a handler function in a parent component is
 *  bound to an event emitted by a child component (`@event="handlerFn"`).
 *  Source = handler Function/Method node in the parent.
 *  Target = the child component's File node.
 *  `reason` encodes the event name: `vue-event: @<eventName>`.
 *  Complements `EMITS_EVENT`; together they enable Cypher queries that
 *  trace which handlers receive which component's emitted events. */
 | 'BINDS_EVENT_HANDLER'
/** Vue component event system: a component calls `emit('eventName', ...)`
 *  or `this.$emit('eventName', ...)`, advertising that it can emit that event.
 *  Source = the component's own File node (self-referential annotation).
 *  Target = the same File node.
 *  `reason` encodes the event name: `vue-emit: <eventName>`.
 *  Complements `BINDS_EVENT_HANDLER`; a Cypher query joining on the
 *  component File node reveals all (emitter, handler) pairs. */
 | 'EMITS_EVENT'
/** Control-flow edge between two BasicBlock nodes (intra-procedural CFG). */
 | 'CFG'
/** Data-dependence edge: a definition of `variable` reaches a use of it.
 *  The `variable` name is stored in the relation's existing `reason` column
 *  (M0/S1 verdict: LadybugDB has no secondary index on relationship
 *  properties, so a dedicated indexed column would not speed the
 *  variable-filtered path query). */
 | 'REACHING_DEF'
/** A tainted value flows from source toward sink. */
 | 'TAINTED'
/** A sanitizer clears taint along a flow. */
 | 'SANITIZES'
/** Materialized source→sink taint path. Working name — final name/representation
 *  is confirmed when M3/M4 emits it; no persisted edge exists before then. */
 | 'TAINT_PATH'
/** Control-dependence edge (PDG, issue #2085 M5): block `dependent` (target)
 *  executes only because the branch at block `controller` (source) took a
 *  given side. The branch sense (`'T'` | `'F'`) rides the relation's existing
 *  `reason` column — mirroring how `CFG` stores its edge kind there — since
 *  the single `CodeRelation` table has no dedicated label column. */
 | 'CDG'
/** Debug-only post-dominator-tree edge (#2085 M5): a block → its immediate
 *  post-dominator, emitted behind the `GITNEXUS_PDG_EMIT_POST_DOMINATE` env
 *  flag for inspection. Never emitted in a normal `--pdg` run. Note: as a
 *  member of this exported union it is a forward-compatibility commitment —
 *  removing it later is a breaking schema change — and it is deliberately
 *  excluded from `VALID_RELATION_TYPES` so it never enters impact-style
 *  symbol-space traversal (same posture as the taint substrate edges). */
 | 'POST_DOMINATE'
/** Per-callee dependence SUMMARY edge (PDG FU-C): a self-loop on a
 *  Function/Method/Constructor node carrying that callee's RETURN-VALUE
 *  ASCENT — which formal-parameter indices flow to the function's return
 *  value, encoded as a versioned bitset in the relation's existing `reason`
 *  column (the same single-channel pattern `CFG`/`REACHING_DEF`/`CDG` use,
 *  since the lone `CodeRelation` table has no dedicated label column). A
 *  later consumer phase lets an interprocedural slice ascend a callee's
 *  return effect into the caller continuation. Like the taint substrate
 *  edges it is an internal PDG-engine edge: deliberately EXCLUDED from
 *  `VALID_RELATION_TYPES` and the web schema so it never leaks into
 *  callgraph-style impact/relationship surfaces. Emitted only under `--pdg`;
 *  a default analyze emits zero. */
 | 'CALL_SUMMARY'
/** GMod hook routing: links a hook.Add() registration site to the
 *  hook.Run()/hook.Call() trigger site (or vice-versa) via the event-string
 *  key. `reason` = 'register' | 'call'. Source/target = Function nodes. */
 | 'HOOK_ROUTE'
/** GMod net channel: links net.Start() to net.Receive() via the net-string
 *  key, potentially crossing realms (sv↔cl). `reason` = 'start' | 'receive'. */
 | 'NET_CHANNEL'
/** GMod metatype extension: links a FindMetaTable("X") call to the string
 *  literal, binding a local alias to a MetaType name. Supports the
 *  gmodMetatypePhase's MetaType → [methods] index. */
 | 'META_EXTENDS'
/** GMod metatype method call: links a `receiver:method()` call site (where
 *  the receiver's type is known via engine signature injection, e.g. GM
 *  method params ply/ent/wep) to the MetaType's method definition. `reason`
 *  carries the resolved MetaType name (e.g. 'Player'). Confidence-tagged:
 *  high for engine-signature-typed receivers, low for inferred. */
 | 'META_CALL';
export interface GraphNode {
    id: string;
    label: NodeLabel;
    properties: NodeProperties;
}
export interface GraphRelationship {
    id: string;
    sourceId: string;
    targetId: string;
    type: RelationshipType;
    confidence: number;
    reason: string;
    step?: number;
    /**
     * Per-signal evidence trace for edges emitted by the scope-based
     * resolution pipeline (RFC #909 Ring 2 PKG #925). Populated by
     * `emit-references.ts` when draining `ReferenceIndex` into the graph
     * so downstream query / audit tools can inspect *why* a given edge
     * was emitted with its confidence value.
     *
     * Optional and additive — every existing edge emitter ignores this
     * field, and every existing query continues to work whether or not
     * an edge carries it.
     */
    evidence?: readonly {
        readonly kind: string;
        readonly weight: number;
        readonly note?: string;
    }[];
}
//# sourceMappingURL=types.d.ts.map