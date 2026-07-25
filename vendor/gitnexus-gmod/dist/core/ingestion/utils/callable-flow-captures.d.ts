/**
 * Configurable AST-to-`@callable-flow.*` capture synthesis.
 *
 * The traversal is language-neutral: providers supply their grammar's node
 * vocabulary and the small semantic callbacks (true-reference bindings,
 * callable signatures, protocol invocation names). The central extractor
 * never sees a parser node and shared ingestion code never branches on a
 * language name.
 */
import type { CaptureMatch, ParameterTypeClass } from '../../../_shared/index.js';
import { type SyntaxNode } from './ast-helpers.js';
export interface CallableCaptureSignature {
    readonly parameterCount?: number;
    readonly parameterTypes?: readonly string[];
    readonly parameterTypeClasses?: readonly ParameterTypeClass[];
    readonly isConst?: boolean;
}
export interface CallableFlowCaptureOptions {
    readonly functionNodeTypes: ReadonlySet<string>;
    readonly callNodeTypes: ReadonlySet<string>;
    readonly parameterListNodeTypes: ReadonlySet<string>;
    readonly parameterNodeTypes: ReadonlySet<string>;
    readonly bindingNodeTypes: ReadonlySet<string>;
    readonly assignmentNodeTypes: ReadonlySet<string>;
    readonly identifierNodeTypes: ReadonlySet<string>;
    /** Control-flow blocks do not introduce a new local-variable scope. */
    readonly functionScopedValueBindings?: boolean;
    /**
     * Declaration nodes whose callable type can contextually select an overload
     * at a later assignment (for example `void (*fp)(int); fp = target;`).
     */
    readonly callableSignatureDeclarationNodeTypes?: ReadonlySet<string>;
    /** Nodes that denote a named callable reference rather than a value read. */
    readonly callableReferenceNodeTypes?: ReadonlySet<string>;
    /** Member methods whose receiver itself is the callable object. */
    readonly callableProtocolMethods?: ReadonlySet<string>;
    /** Operators used for receiver-bound member-pointer invocation. */
    readonly memberPointerOperators?: ReadonlySet<string>;
    /** Provider fallback for member-pointer syntax a grammar recovers as ERROR nodes. */
    readonly memberPointerParts?: (node: SyntaxNode) => {
        readonly receiver: SyntaxNode;
        readonly member: SyntaxNode;
        readonly operator: string;
    } | undefined;
    readonly functionName?: (node: SyntaxNode) => string | undefined;
    /** Map grammar-specific split signature/body shapes to one lexical owner. */
    readonly lexicalFunctionOwner?: (node: SyntaxNode) => SyntaxNode | undefined;
    readonly parameterPassingMode?: (parameter: SyntaxNode) => 'value' | 'reference' | 'pointer' | 'callable-object';
    readonly isTrueReferenceBinding?: (container: SyntaxNode, destination: SyntaxNode) => boolean;
    readonly expectedSignature?: (container: SyntaxNode, destination: SyntaxNode) => CallableCaptureSignature | undefined;
    readonly normalizeQualifiedName?: (raw: string) => string;
    /**
     * Provider-owned assignment decomposition. May return MULTIPLE pairs for
     * one node — Go's multi-value `a, b := f, g` pairs positionally; the
     * shared field fallback would cross-wire first-LHS with last-RHS (#2522
     * review). Returning an empty array means "recognized, but emit nothing"
     * (e.g. a multi-return call RHS with mismatched arity).
     */
    readonly extractAssignment?: (node: SyntaxNode) => {
        readonly destination: SyntaxNode;
        readonly source: SyntaxNode;
    } | readonly {
        readonly destination: SyntaxNode;
        readonly source: SyntaxNode;
    }[] | undefined;
    readonly extractFunctionParameters?: (node: SyntaxNode) => readonly SyntaxNode[] | undefined;
    readonly extractCallCallee?: (node: SyntaxNode) => SyntaxNode | undefined;
    readonly isCallNode?: (node: SyntaxNode) => boolean;
    /**
     * Languages where a bare, receiver-less, paren-less name in value position
     * is a CALL, not a reference (Ruby: `action = process` invokes `process`
     * and stores its return). When true, a bare name that is not a provably
     * local value binding and not an explicit reference form (`method(:x)`,
     * lambda/proc) emits NO flow fact — treating it as a callable minted CALLS
     * edges to methods that were merely invoked (#2522 review).
     */
    readonly bareNamesAreCalls?: boolean;
    readonly callSiteNode?: (node: SyntaxNode) => SyntaxNode | undefined;
    /** Emit a canonical call ReferenceSite when the provider query omits variable calls. */
    readonly emitCanonicalInvokeReference?: boolean;
    readonly extractCallableReference?: (node: SyntaxNode) => {
        readonly name: string;
        readonly anchor: SyntaxNode;
        readonly qualifiedName?: string;
    } | undefined;
}
/**
 * Emit normalized flow captures in deterministic source order.
 *
 * One explicit DFS supplies all phases below. Query-backed emitters may still
 * perform their existing query walk; this helper never reparses and remains
 * linear in AST size (the scope-capture benchmark guards the scaling ratio).
 */
export declare function synthesizeCallableFlowCaptures(root: SyntaxNode, options: CallableFlowCaptureOptions): readonly CaptureMatch[];
