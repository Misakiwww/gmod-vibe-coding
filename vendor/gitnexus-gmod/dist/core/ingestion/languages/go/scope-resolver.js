import { SupportedLanguages } from '../../../../_shared/index.js';
import { buildMro, defaultLinearize } from '../../scope-resolution/passes/mro.js';
import { populateGoOwners, populateGoWorkspaceOwners } from './method-owners.js';
import { loadGoModulePath } from '../../language-config.js';
import { goProvider } from '../go.js';
import { goArityCompatibility, goMergeBindings, populateGoPackageSiblings, resolveGoImportTarget, mirrorGoNamespaceTypeBindings, } from './index.js';
import { detectGoInterfaceImplementations } from './interface-impls.js';
import { populateGoRangeBindings } from './range-binding.js';
import { expandGoWildcardNames } from './expand-wildcards.js';
export const goScopeResolver = {
    language: SupportedLanguages.Go,
    languageProvider: goProvider,
    importEdgeReason: 'go-scope: import',
    loadResolutionConfig: (repoPath) => loadGoModulePath(repoPath),
    resolveImportTarget: (targetRaw, fromFile, allFilePaths, resolutionConfig) => resolveGoImportTarget(targetRaw, fromFile, allFilePaths, resolutionConfig),
    expandsWildcardTo: (targetModuleScope, parsedFiles) => expandGoWildcardNames(targetModuleScope, parsedFiles),
    mergeBindings: (existing, incoming, scopeId) => goMergeBindings(existing, incoming, scopeId),
    arityCompatibility: (callsite, def) => goArityCompatibility(def, callsite),
    buildMro: (graph, parsedFiles, nodeLookup) => buildMro(graph, parsedFiles, nodeLookup, defaultLinearize),
    populateOwners: (parsed) => populateGoOwners(parsed),
    populateWorkspaceOwners: (parsedFiles, ctx) => populateGoWorkspaceOwners(parsedFiles, ctx),
    isSuperReceiver: () => false,
    fieldFallbackOnMethodLookup: false,
    hoistTypeBindingsToModule: true,
    propagatesReturnTypesAcrossImports: true,
    allowGlobalFreeCallFallback: true,
    populateNamespaceSiblings: populateGoPackageSiblings,
    mirrorNamespaceTypeBindings: mirrorGoNamespaceTypeBindings,
    // Go has structural interfaces: implementations are inferred by signature,
    // then fed into generic MRO/interface-dispatch.
    detectInterfaceImplementations: detectGoInterfaceImplementations,
    populateRangeBindings: populateGoRangeBindings,
};
