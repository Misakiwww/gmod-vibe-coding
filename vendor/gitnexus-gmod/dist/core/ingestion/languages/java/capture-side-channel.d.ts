import type { ParsedFile } from '../../../../_shared/index.js';
import { type ClassAnnotationFact } from '../../frameworks/spring/bean-candidates.js';
import { type JvmPackageFact } from '../jvm/package-facts.js';
import type { JavaSpringConfigConsumerFact } from './spring-config-bindings.js';
export type JavaClassAnnotationFact = ClassAnnotationFact;
export interface JavaCaptureSideChannel {
    readonly kind: 'java';
    readonly packageFact: JvmPackageFact;
    readonly classAnnotations: readonly JavaClassAnnotationFact[];
    readonly springConfigConsumers?: readonly JavaSpringConfigConsumerFact[];
}
/** Clear facts retained by a prior workspace pass in a long-lived process. */
export declare function clearJavaClassAnnotationFacts(): void;
/** Store the annotation syntax collected by Java's existing scope-query traversal. */
export declare function setJavaClassAnnotationFacts(filePath: string, facts: readonly JavaClassAnnotationFact[]): void;
export declare function setJavaSpringConfigConsumerFacts(filePath: string, facts: readonly JavaSpringConfigConsumerFact[]): void;
export declare function getJavaSpringConfigConsumerFacts(filePath: string): readonly JavaSpringConfigConsumerFact[];
/** Snapshot worker-local Java annotation facts for ParsedFile serialization. */
export declare function collectJavaCaptureSideChannel(filePath: string): JavaCaptureSideChannel | undefined;
export declare function getJavaClassAnnotationFacts(filePath: string): readonly JavaClassAnnotationFact[];
/** Restore worker-collected facts before Java's post-resolution hook runs. */
export declare function applyJavaCaptureSideChannel(parsed: ParsedFile): void;
