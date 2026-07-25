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
import path from 'path';
import fs from 'fs';
import { isGitRepo, getGitRoot } from '../storage/git.js';
/** Marker line present in the first body line of the hook we install. */
const HOOK_MARKER = '# glua-intel-fork-pre-commit';
/** Repo-relative path of the failure log the hook appends to. */
const FAILURE_LOG = '.glua-index-failed.log';
/** Entries the installer guarantees are in the target repo's .gitignore. */
const GITIGNORE_ENTRIES = ['.gitnexus/', FAILURE_LOG];
/**
 * The pre-commit hook body. Embedded as a template literal — note `$(` and
 * `$VAR` are intentionally literal (only `${` would interpolate in TS). The
 * `-- '*.lua'` pathspec avoids any regex backslash, keeping the literal clean.
 */
const PRECOMMIT_SCRIPT = `#!/bin/sh
${HOOK_MARKER}
# Auto-installed by \`gitnexus glua-hook install\` (glua-intel fork — F1.6).
# Keeps the gitnexus code index fresh on every commit. NON-BLOCKING by design:
# an index failure only warns + appends to .glua-index-failed.log; the commit
# always proceeds. Disable for one commit: GLUA_PRECOMMIT=0.
# Full rebuild fallback: gitnexus analyze --force

# Skip unless the user opted out for this commit.
if [ "\$GLUA_PRECOMMIT" = "0" ]; then
  exit 0
fi

# Skip non-Lua commits — the index is GMod-specific, nothing to refresh.
if [ -z "$(git diff --cached --name-only --diff-filter=ACMR -- '*.lua' '*.LUA')" ]; then
  exit 0
fi

# gitnexus must be reachable; if not, warn once and let the commit through.
if ! command -v gitnexus >/dev/null 2>&1; then
  echo "[glua-hook] gitnexus not on PATH — index not refreshed (GLUA_PRECOMMIT=0 silences this)." >&2
  exit 0
fi

LOG="${FAILURE_LOG}"
if gitnexus analyze . >/dev/null 2>&1; then
  rm -f "\$LOG"
else
  echo "[$(date '+%Y-%m-%dT%H:%M:%S')] gitnexus analyze failed (commit was NOT blocked)" >> "\$LOG"
  echo "[glua-hook] index refresh failed — see \$LOG (commit proceeds)." >&2
fi
exit 0
`;
const GIT_HOOKS_DIR = path.join('.git', 'hooks');
const HOOK_REL = path.join(GIT_HOOKS_DIR, 'pre-commit');
const isOurHook = (content) => content.includes(HOOK_MARKER);
const readHook = (hookPath) => {
    try {
        return fs.readFileSync(hookPath, 'utf8');
    }
    catch {
        return null;
    }
};
/** Append any of GITIGNORE_ENTRIES missing from <root>/.gitignore. */
const ensureGitignoreEntries = (repoRoot) => {
    const giPath = path.join(repoRoot, '.gitignore');
    let existing = '';
    try {
        existing = fs.readFileSync(giPath, 'utf8');
    }
    catch {
        // no .gitignore — create one
    }
    const added = [];
    const lines = [];
    if (existing.trim().length > 0)
        lines.push('');
    lines.push('# glua-intel-platform: gitnexus index dir + pre-commit failure log');
    for (const entry of GITIGNORE_ENTRIES) {
        // match the entry as its own line (ignoring trailing-slash differences)
        const present = existing
            .split(/\r?\n/)
            .some((l) => l.trim() === entry || l.trim() === entry.replace(/\/$/, ''));
        if (!present) {
            lines.push(entry);
            added.push(entry);
        }
    }
    if (added.length > 0) {
        fs.writeFileSync(giPath, existing + (existing.endsWith('\n') || existing.length === 0 ? '' : '\n') + lines.join('\n') + '\n', 'utf8');
    }
    return added;
};
const install = (repoRoot, options) => {
    const hooksDir = path.join(repoRoot, GIT_HOOKS_DIR);
    fs.mkdirSync(hooksDir, { recursive: true });
    const hookPath = path.join(repoRoot, HOOK_REL);
    const prior = readHook(hookPath);
    if (prior !== null && !isOurHook(prior)) {
        if (!options.force) {
            console.error(`[glua-hook] ${HOOK_REL} already exists and is not ours — refusing to overwrite. Re-run with --force to replace it.`);
            process.exitCode = 1;
            return;
        }
        const backup = `${hookPath}.bak`;
        fs.writeFileSync(backup, prior, 'utf8');
        console.log(`[glua-hook] backed up existing hook → ${path.relative(repoRoot, backup)}`);
    }
    fs.writeFileSync(hookPath, PRECOMMIT_SCRIPT, { encoding: 'utf8', mode: 0o755 });
    // chmod is a no-op on Windows (hooks run via bundled sh); harmless elsewhere.
    try {
        fs.chmodSync(hookPath, 0o755);
    }
    catch {
        /* ignore — best-effort */
    }
    const added = ensureGitignoreEntries(repoRoot);
    console.log(`[glua-hook] installed non-blocking pre-commit hook → ${HOOK_REL}`);
    if (added.length > 0) {
        console.log(`[glua-hook] appended to .gitignore: ${added.join(', ')}`);
    }
    else {
        console.log('[glua-hook] .gitignore already covers .gitnexus/ + .glua-index-failed.log');
    }
    console.log('[glua-hook] disable per-commit with GLUA_PRECOMMIT=0; full rebuild with `gitnexus analyze --force`');
};
const remove = (repoRoot, options) => {
    const hookPath = path.join(repoRoot, HOOK_REL);
    const prior = readHook(hookPath);
    if (prior === null) {
        console.log(`[glua-hook] no pre-commit hook at ${HOOK_REL} — nothing to remove`);
        return;
    }
    if (!isOurHook(prior)) {
        if (!options.force) {
            console.error(`[glua-hook] ${HOOK_REL} is not ours (no marker) — refusing to remove. Re-run with --force.`);
            process.exitCode = 1;
            return;
        }
    }
    fs.unlinkSync(hookPath);
    console.log(`[glua-hook] removed pre-commit hook (${HOOK_REL}). .gitignore entries left in place.`);
};
const status = (repoRoot) => {
    const hookPath = path.join(repoRoot, HOOK_REL);
    const prior = readHook(hookPath);
    if (prior === null) {
        console.log(`[glua-hook] hook: MISSING (${HOOK_REL})`);
    }
    else if (isOurHook(prior)) {
        console.log(`[glua-hook] hook: INSTALLED (ours) at ${HOOK_REL}`);
    }
    else {
        console.log(`[glua-hook] hook: FOREIGN (not ours) at ${HOOK_REL} — use install --force to replace`);
    }
    const logPath = path.join(repoRoot, FAILURE_LOG);
    try {
        const log = fs.readFileSync(logPath, 'utf8').trim();
        if (log.length === 0) {
            console.log(`[glua-hook] ${FAILURE_LOG}: empty (last analyze succeeded)`);
        }
        else {
            const last = log.split(/\r?\n/).slice(-3).join('\n  ');
            console.log(`[glua-hook] ${FAILURE_LOG}: last failures (tail 3):\n  ${last}`);
        }
    }
    catch {
        console.log(`[glua-hook] ${FAILURE_LOG}: none (no recorded failure)`);
    }
};
export const gluaHookCommand = async (action, options = {}) => {
    const cwd = process.cwd();
    if (!isGitRepo(cwd)) {
        console.error('[glua-hook] not inside a git repository (no .git found walking up from cwd)');
        process.exitCode = 1;
        return;
    }
    const repoRoot = getGitRoot(cwd);
    if (!repoRoot) {
        console.error('[glua-hook] could not resolve git repository root');
        process.exitCode = 1;
        return;
    }
    switch (action) {
        case 'install':
            install(repoRoot, options);
            return;
        case 'remove':
        case 'uninstall':
            remove(repoRoot, options);
            return;
        case 'status':
            status(repoRoot);
            return;
        default:
            console.error(`[glua-hook] unknown action "${action}". Expected: install | remove | status`);
            process.exitCode = 1;
    }
};
