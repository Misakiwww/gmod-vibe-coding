import { createClassAnnotationFactStore, } from '../../frameworks/spring/bean-candidates.js';
import { isJvmPackageFact, UNKNOWN_JVM_PACKAGE_FACT, } from '../jvm/package-facts.js';
import { getJavaPackageFact, setJavaPackageFact } from './package-facts.js';
const classAnnotations = createClassAnnotationFactStore();
const springConfigConsumers = new Map();
/** Clear facts retained by a prior workspace pass in a long-lived process. */
export function clearJavaClassAnnotationFacts() {
    classAnnotations.clear();
    springConfigConsumers.clear();
}
/** Store the annotation syntax collected by Java's existing scope-query traversal. */
export function setJavaClassAnnotationFacts(filePath, facts) {
    classAnnotations.set(filePath, facts);
}
export function setJavaSpringConfigConsumerFacts(filePath, facts) {
    if (facts.length === 0)
        springConfigConsumers.delete(filePath);
    else
        springConfigConsumers.set(filePath, facts);
}
export function getJavaSpringConfigConsumerFacts(filePath) {
    return springConfigConsumers.get(filePath) ?? [];
}
/** Snapshot worker-local Java annotation facts for ParsedFile serialization. */
export function collectJavaCaptureSideChannel(filePath) {
    const facts = classAnnotations.get(filePath);
    const configConsumers = springConfigConsumers.get(filePath) ?? [];
    const packageFact = getJavaPackageFact(filePath);
    if (facts.length === 0 && configConsumers.length === 0 && packageFact === undefined) {
        return undefined;
    }
    return {
        kind: 'java',
        packageFact: packageFact ?? UNKNOWN_JVM_PACKAGE_FACT,
        classAnnotations: facts,
        ...(configConsumers.length > 0 ? { springConfigConsumers: configConsumers } : {}),
    };
}
export function getJavaClassAnnotationFacts(filePath) {
    return classAnnotations.get(filePath);
}
/** Restore worker-collected facts before Java's post-resolution hook runs. */
export function applyJavaCaptureSideChannel(parsed) {
    const data = parsed.captureSideChannel;
    if (data === undefined ||
        data === null ||
        typeof data !== 'object' ||
        data.kind !== 'java' ||
        !Array.isArray(data.classAnnotations)) {
        setJavaClassAnnotationFacts(parsed.filePath, []);
        setJavaSpringConfigConsumerFacts(parsed.filePath, []);
        setJavaPackageFact(parsed.filePath, UNKNOWN_JVM_PACKAGE_FACT);
        return;
    }
    setJavaClassAnnotationFacts(parsed.filePath, data.classAnnotations);
    setJavaSpringConfigConsumerFacts(parsed.filePath, Array.isArray(data.springConfigConsumers) ? data.springConfigConsumers : []);
    setJavaPackageFact(parsed.filePath, isJvmPackageFact(data.packageFact) ? data.packageFact : UNKNOWN_JVM_PACKAGE_FACT);
}
