/**
 * glua-hook Command (glua-intel fork — Phase 1 F1.6).
 *
 * Installs a NON-BLOCKING pre-commit hook that keeps the gitnexus code index
 * fresh on every commit. The hook:
 *   1. skips the commit entirely unless a staged change touches a `.lua` file
 *      (the index is GMod-specific — non-Lua commits are a no-op);
 *   2. runs `gitnexus analyze .` (content-hash incremental — re-parses only
 *      changed files);
 *   3. on failure, appends a timestamped line to `.glua-index-failed.log` and
 *      warns on stderr, but NEVER exits non-zero — the commit always proceeds
 *      (design.md §6.3 D1: index failure must not block the dev flow).
 *
 * Escape hatches: GLUA_PRECOMMIT=0 disables the hook per-commit; full rebuild
 * fallback is `gitnexus analyze --force`.
 *
 * Usage:
 *   gitnexus glua-hook install   # write .git/hooks/pre-commit + .gitignore
 *   gitnexus glua-hook remove    # remove the hook (only if it is ours)
 *   gitnexus glua-hook status    # report hook presence + last failure log
 *
 * The installer is the single source of truth for the `.gitnexus/` +
 * `.glua-index-failed.log` gitignore entries — run it in each target GMod repo
 * (jailbreak / csgo-map-to-css / jb_analytics / ...).
 */
export interface GluaHookOptions {
    force?: boolean;
}
export declare const gluaHookCommand: (action: string, options?: GluaHookOptions) => Promise<void>;
