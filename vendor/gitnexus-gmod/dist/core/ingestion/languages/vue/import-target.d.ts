/**
 * Import-target resolver for Vue SFCs (RFC #909 Ring 3, issue #940).
 *
 * Vue `<script>` / `<script setup>` blocks are TypeScript (or plain
 * JavaScript), so the resolver delegates to `resolveTsTarget` with
 * `language: SupportedLanguages.TypeScript` to get:
 *
 *   - tsconfig path-alias rewriting (Vue projects universally use TS)
 *   - `.ts` / `.tsx` / `.js` / `.jsx` extension-suffix fallback
 *
 * `.vue` imports are written with explicit extensions (`'./Button.vue'`),
 * so no Vue-specific suffix guessing is required: the standard
 * resolver finds them via the exact-path branch before any extension
 * logic fires.
 *
 * Memoization mirrors the TypeScript adapter: workspace file-list
 * arrays, the suffix index, and the per-pass resolve cache are rebuilt
 * lazily when `allFilePaths` reference changes (once per workspace pass).
 */
/**
 * Build a memoized `resolveImportTarget` adapter for Vue SFCs.
 *
 * Uses `SupportedLanguages.TypeScript` so tsconfig path-alias resolution
 * and `.ts`/`.tsx` extension guessing fire for relative and bare-specifier
 * imports inside `<script>` blocks.
 */
export declare function makeVueResolveImportTarget(): (targetRaw: string, fromFile: string, allFilePaths: ReadonlySet<string>, resolutionConfig?: unknown) => string | readonly string[] | null;
