#!/usr/bin/env node
// add-gmod.mjs — install the GMod profile on top of the base skeleton.
//
// Layers the GMod-specific profile onto a project that already ran `npm run init`:
//   1. overlay profiles/gmod/ → project root (agents, skills, tools, spec, glua-lsp, gates)
//   2. npm install the vendored GMod GitNexus dist (fetches runtime deps)
//   3. fill gates G1 core-file list (gamemode bootstrap files)
//   4. guide the user to `gitnexus analyze .`
//
// Usage:
//   npm run add:gmod               # install profile
//   npm run add:gmod -- --dry-run  # show steps without changing anything
//
// This script is idempotent: re-running overlays again and re-runs npm install.

import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, copyFileSync, statSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const REPO_ROOT = resolve(__dirname, "..");

const argv = process.argv.slice(2);
const DRY = argv.includes("--dry-run");

const PROFILE_DIR = join(REPO_ROOT, "profiles", "gmod");
const VENDOR_DIR = join(REPO_ROOT, "vendor", "gitnexus-gmod");
const TARGET = process.cwd();

function log(msg) {
  console.log(`[add:gmod] ${msg}`);
}
function dry(msg) {
  if (DRY) console.log(`[dry-run] would: ${msg}`);
}

// Recursively copy a directory, preserving structure. Overwrites existing files.
function copyTree(src, dst) {
  if (!existsSync(src)) return 0;
  let count = 0;
  if (!existsSync(dst)) {
    if (DRY) dry(`mkdir -p ${relative(TARGET, dst) || dst}`);
    else mkdirSync(dst, { recursive: true });
  }
  for (const entry of readdirSync(src)) {
    const s = join(src, entry);
    const d = join(dst, entry);
    const st = statSync(s);
    if (st.isDirectory()) {
      count += copyTree(s, d);
    } else {
      if (DRY) dry(`copy ${relative(REPO_ROOT, s)} → ${relative(TARGET, d) || d}`);
      else copyFileSync(s, d);
      count++;
    }
  }
  return count;
}

function run(cmd, args, cwd) {
  console.log(`[add:gmod] $ ${cmd} ${args.join(" ")}${cwd ? ` (in ${relative(TARGET, cwd) || cwd})` : ""}`);
  if (DRY) return 0;
  const res = spawnSync(cmd, args, {
    stdio: "inherit",
    shell: process.platform === "win32",
    cwd,
  });
  if (res.status !== 0) {
    console.error(`[add:gmod] ${cmd} exited with status ${res.status}`);
    process.exit(res.status ?? 1);
  }
  return res.status;
}

// ---- patch helper (B-arch1 + B-arch2): idempotent text injection ----
//   patchFile(file, marker, block) — if `file` lacks `marker`, append `block`
//   (mark + content + mark) at EOF. Idempotent: re-runs are no-ops once the
//   marker is present. In --dry-run mode it logs the would-be change instead.
//   Used to inject the GMod L1 orchestration into trellis-check.md (B-arch1)
//   and the GMod Phase 2.5 anchor into .trellis/workflow.md (B-arch2).
//   Why patch at runtime instead of shipping a patched base: the base
//   skeleton (incl. trellis-check.md + workflow.md) ships from the
//   upstream @mindfoldhq/trellis template; dist does NOT fork it. Patching at
//   overlay time keeps the base generic for non-GMod projects (the injected
//   block is conditional — non-GMod never has tools/l1_check.py so the AI
//   skips it).
function patchFile(file, marker, block) {
  const rel = relative(TARGET, file) || file;
  if (!existsSync(file)) {
    dry(`patch ${rel} (file absent — skip)`);
    return false;
  }
  const original = readFileSync(file, "utf-8");
  if (original.includes(marker)) {
    log(`${rel} already patched (marker present) — skip`);
    return false;
  }
  dry(`patch ${rel} — inject marker block`);
  if (DRY) return true;
  // Ensure exactly one trailing newline before appending.
  const sep = original.endsWith("\n") ? "\n" : "\n\n";
  writeFileSync(file, original + sep + block + "\n");
  return true;
}

//   patchTomlInstructions(file, marker, block) — like patchFile, but inserts
//   the block INSIDE the `developer_instructions = """..."""` triple-quoted
//   string, just before its closing `"""`. Required because appending raw
//   markdown at EOF would break TOML parsing (`## heading` is not valid TOML).
//   Codex's trellis-check.toml carries its prompt body in that string; the
//   injected block lands inside the prompt text where Codex actually reads it.
//   Idempotent via the same marker check; no-op in dry-run (logs only).
function patchTomlInstructions(file, marker, block) {
  const rel = relative(TARGET, file) || file;
  if (!existsSync(file)) {
    dry(`patch ${rel} (file absent — skip)`);
    return false;
  }
  const original = readFileSync(file, "utf-8");
  if (original.includes(marker)) {
    log(`${rel} already patched (marker present) — skip`);
    return false;
  }
  // Find the closing triple-quote of developer_instructions. The upstream
  // template writes `developer_instructions = """` ... `"""` as the last
  // top-level value. We insert before the FIRST standalone `"""` that follows
  // the developer_instructions opener.
  const openIdx = original.indexOf('developer_instructions');
  if (openIdx < 0) {
    log(`${rel} has no developer_instructions field — skip toml patch`);
    return false;
  }
  const openQuoteIdx = original.indexOf('"""', openIdx);
  if (openQuoteIdx < 0) {
    log(`${rel} developer_instructions not triple-quoted — skip toml patch`);
    return false;
  }
  const closeQuoteIdx = original.indexOf('"""', openQuoteIdx + 3);
  if (closeQuoteIdx < 0) {
    log(`${rel} unterminated developer_instructions string — skip toml patch`);
    return false;
  }
  dry(`patch ${rel} — inject marker block before closing """`);
  if (DRY) return true;
  const before = original.slice(0, closeQuoteIdx);
  const after = original.slice(closeQuoteIdx);
  // Two newlines separate the new block from the preceding prompt body.
  const sep = before.endsWith("\n") ? "\n" : "\n\n";
  writeFileSync(file, before + sep + block + "\n" + after);
  return true;
}

console.log(DRY ? "[dry-run] simulating add:gmod" : "[add:gmod] starting");
log(`target project: ${TARGET}`);

// ---- step 1: preflight checks ----
log("step 1/7: preflight");
if (!existsSync(PROFILE_DIR)) {
  console.error(`[add:gmod] FATAL: profile source not found: ${PROFILE_DIR}`);
  console.error("        This repo is missing profiles/gmod/. Clone / checkout ST3.");
  process.exit(1);
}
if (!existsSync(VENDOR_DIR) || !existsSync(join(VENDOR_DIR, "dist", "cli", "index.js"))) {
  console.error(`[add:gmod] FATAL: vendored GMod GitNexus dist not found: ${VENDOR_DIR}`);
  console.error("        Expected vendor/gitnexus-gmod/dist/cli/index.js.");
  console.error("        Re-clone this repo or restore the vendor directory.");
  process.exit(1);
}
log(`profile source OK (${PROFILE_DIR})`);
log(`vendor dist OK (${VENDOR_DIR})`);

// ---- step 2: overlay profiles/gmod/ onto target ----
log("step 2/7: overlay GMod profile onto project");

// The profile tree maps 1:1 onto project-relative paths.
//   profiles/gmod/agents/        → .claude/agents/  (and platform overlays)
//   profiles/gmod/skills/        → .claude/skills/
//   profiles/gmod/tools/         → tools/
//   profiles/gmod/spec/          → .trellis/spec/
//   profiles/gmod/glua-lsp/      → (project root — .luarc.json)
//   profiles/gmod/gates-g1.txt   → consumed below (fill gates.py G1 list)

const overlays = [
  { src: join(PROFILE_DIR, "agents"), dst: join(TARGET, ".claude", "agents") },
  { src: join(PROFILE_DIR, "skills"), dst: join(TARGET, ".claude", "skills") },
  // .agents/skills/ mirror — Codex / Gemini CLI / Pi / Kimi Code read the
  // shared .agents/skills/ layer (see platform-map.md "Shared .agents/skills/").
  // Idempotent: copyTree merges + force-overwrites, so re-runs are safe.
  { src: join(PROFILE_DIR, "skills"), dst: join(TARGET, ".agents", "skills") },
  { src: join(PROFILE_DIR, "tools"),  dst: join(TARGET, "tools") },
  { src: join(PROFILE_DIR, "spec"),    dst: join(TARGET, ".trellis", "spec") },
  // scripts: GMod profile-provided gates plugin (lint_profile.py — lua_contract_lint).
  // copyTree merges, so base .trellis/scripts/ (task.py etc.) is preserved;
  // only common/lint_profile.py is added for cmd_complete's optional lint hook.
  { src: join(PROFILE_DIR, "scripts"), dst: join(TARGET, ".trellis", "scripts") },
];
let copied = 0;
for (const { src, dst } of overlays) {
  if (!existsSync(src)) continue;
  copied += copyTree(src, dst);
}
log(`overlay copied ${copied} file(s) into .claude/, tools/, .trellis/spec/`);

// glua-lsp: copy .luarc.json to project root (only if absent or --force)
const luarcSrc = join(PROFILE_DIR, "glua-lsp", ".luarc.json");
const luarcDst = join(TARGET, ".luarc.json");
if (existsSync(luarcSrc)) {
  if (existsSync(luarcDst)) {
    log(`.luarc.json already exists at project root — leaving it (manual merge if needed)`);
    log(`  template available at: ${relative(REPO_ROOT, luarcSrc)}`);
  } else {
    if (DRY) dry(`copy ${relative(REPO_ROOT, luarcSrc)} → .luarc.json`);
    else copyFileSync(luarcSrc, luarcDst);
    log(`installed .luarc.json (GMod LuaLS config)`);
  }
}

// ---- step 3: npm install vendor dist runtime deps ----
log("step 3/7: install vendored GMod GitNexus runtime deps");
log("(this fetches pino, commander, tree-sitter, etc. into vendor/gitnexus-gmod/node_modules)");
run("npm", ["install", "--no-audit", "--no-fund"], VENDOR_DIR);

// verify the vendored dist runs
log("step 3b: verify vendored dist");
const verify = spawnSync("node", [join(VENDOR_DIR, "dist", "cli", "index.js"), "--version"], {
  stdio: "pipe",
  shell: process.platform === "win32",
  cwd: VENDOR_DIR,
});
const ver = (verify.stdout?.toString() || "").trim();
if (verify.status !== 0 || !ver) {
  console.error(`[add:gmod] vendor dist verification failed (exit ${verify.status})`);
  if (!DRY) process.exit(1);
} else {
  log(`vendor dist OK — gitnexus-gmod v${ver}`);
}

// ---- step 4: fill gates G1 core-file list ----
log("step 4/7: fill gates G1 core-file list");
const gatesSrc = join(PROFILE_DIR, "gates-g1.txt");
const gatesList = readFileSync(gatesSrc, "utf-8")
  .split("\n")
  .map((l) => l.trim())
  .filter((l) => l && !l.startsWith("#"));

// Try to materialize the list into the project's gates.py G1_CORE_FILES.
// The base skeleton ships gates.py with G1_CORE_FILES = () (empty).
// We rewrite that tuple literal if we can find it.
const gatesPy = join(TARGET, ".trellis", "scripts", "common", "gates.py");
if (existsSync(gatesPy)) {
  const src = readFileSync(gatesPy, "utf-8");
  // match: G1_CORE_FILES = ( ... )   (possibly with inline comment)
  const re = /G1_CORE_FILES\s*=\s*\(([^)]*)\)/;
  if (re.test(src)) {
    const lines = gatesList.map((p) => `    "${p.replace(/"/g, '\\"')}",`).join("\n");
    const replacement = `G1_CORE_FILES = (\n${lines}\n)`;
    const next = src.replace(re, replacement);
    if (DRY) {
      dry(`patch ${relative(TARGET, gatesPy)} G1_CORE_FILES with ${gatesList.length} entries`);
    } else {
      writeFileSync(gatesPy, next, "utf-8");
      log(`patched ${relative(TARGET, gatesPy)} — G1_CORE_FILES = ${gatesList.length} entries`);
    }
  } else {
    log(`could not locate G1_CORE_FILES tuple in ${relative(TARGET, gatesPy)} — leaving as-is`);
    log(`  manual list (add to gates.py G1_CORE_FILES):`);
    for (const p of gatesList) log(`    "${p}",`);
  }
} else {
  log(`${relative(TARGET, gatesPy) || gatesPy} not found — skipping gates patch (base skeleton not initialized?)`);
  log(`  G1 core-file list for manual addition:`);
  for (const p of gatesList) log(`    "${p}",`);
}

// ---- step 5: patch trellis-check agents with conditional L1 orchestration (B-arch1) ----
// Injects a GMod-L1 section into .claude/agents/trellis-check.md AND
// .codex/agents/trellis-check.toml so the dispatched reviewer runs the L1a-d
// matrix. The section is CONDITIONAL: it tells the AI to only run when
// tools/l1_check.py exists — non-GMod projects (no overlay) never see the file
// and the guard skips harmlessly. Closes audit-report §7 B-arch1.
log("step 5/7: patch trellis-check agents (B-arch1 — L1 orchestration)");
const TRELLIS_CHECK_MARKER = "<!-- trellis-check:gmod-l1-orchestration (B-arch1) -->";
const TRELLIS_CHECK_MD_BLOCK = `${TRELLIS_CHECK_MARKER}
## GMod L1 verification matrix (conditional)

If this is a GMod project (project root has \`.luarc.json\` and \`tools/l1_check.py\`
exists — overlaid by \`npm run add:gmod\`), run the unified L1 dispatch entry as
part of step 4 (Run Verification), BEFORE declaring COMPLETE:

\`\`\`bash
python tools/l1_check.py --staged          # pre-commit: scan staged .lua only
# or, for full-scope review:
python tools/l1_check.py                   # scan git-diff .lua
python tools/l1_check.py --json            # machine-readable for structured reports
\`\`\`

\`l1_check.py\` dispatches L1a (LuaLS / luals_check.py), L1b (Rust glua_sim /
glua_sim_runner.py), and L1d (project lint / lua_contract_lint.py). Missing
binaries degrade to WARN (exit 0); real Error-level findings FAIL (BLOCKER).

Layer reference: \`.trellis/spec/guides/testing-layers.md\` (L1a-d) +
\`.trellis/spec/guides/gmod-workflow.md\` (Phase 2.5 test matrix).

Non-GMod projects: tools/l1_check.py is absent → skip this section entirely;
fall back to the project's own lint command (or "no lint configured, skipped").
<!-- /trellis-check:gmod-l1-orchestration -->`;
patchFile(join(TARGET, ".claude", "agents", "trellis-check.md"),
  TRELLIS_CHECK_MARKER, TRELLIS_CHECK_MD_BLOCK);

// .codex/agents/trellis-check.toml — keep behaviour equivalent across platforms
// (.md is Claude/Cursor/etc, .toml is Codex). The block is injected INSIDE the
// developer_instructions triple-quoted string (via patchTomlInstructions) so
// the TOML stays parseable — appending markdown at EOF would break the parser.
// Built with string concatenation (+) rather than a template literal because
// the body contains literal backticks (`npm run add:gmod`) that would
// terminate a template literal — concatenation sidesteps that escaping hazard.
const TRELLIS_CHECK_TOML_BLOCK = [
  TRELLIS_CHECK_MARKER,
  "GMod L1 verification matrix (conditional)",
  "",
  "If this is a GMod project (project root has .luarc.json and tools/l1_check.py",
  "exists — overlaid by `npm run add:gmod`), run the unified L1 dispatch entry as",
  "part of \"Run verification\" BEFORE declaring COMPLETE:",
  "",
  "    python tools/l1_check.py --staged          # pre-commit: staged .lua only",
  "    python tools/l1_check.py                   # full review: git-diff .lua",
  "    python tools/l1_check.py --json            # machine-readable",
  "",
  "l1_check.py dispatches L1a (LuaLS), L1b (Rust glua_sim), L1d (project lint).",
  "Missing binaries degrade to WARN (exit 0); real Error-level findings FAIL.",
  "",
  "Layer reference: .trellis/spec/guides/testing-layers.md (L1a-d) +",
  ".trellis/spec/guides/gmod-workflow.md (Phase 2.5 test matrix).",
  "",
  "Non-GMod projects: tools/l1_check.py is absent -> skip; fall back to the",
  "project's own lint command (or \"no lint configured, skipped\").",
  "<!-- /trellis-check:gmod-l1-orchestration -->",
].join("\n");
patchTomlInstructions(join(TARGET, ".codex", "agents", "trellis-check.toml"),
  TRELLIS_CHECK_MARKER, TRELLIS_CHECK_TOML_BLOCK);

// ---- step 6: patch .trellis/workflow.md with GMod Phase 2.5 anchor (B-arch2) ----
// Injects a GMod-only Phase 2.5 subsection between Phase 2 and Phase 3 so the
// AI knows (after dispatching trellis-implement/check in Phase 2) to run the
// GMod five-layer test matrix before finishing. CONDITIONAL by content (the
// subsection itself says "GMod only — skip if not a GMod project"); the
// workflow-state breadcrumb machinery is untouched (no new [workflow-state:*]
// tags), so inject-workflow-state.py keeps parsing the existing tag blocks.
// Closes audit-report §7 B-arch2. Idempotent via the marker check.
log("step 6/7: patch .trellis/workflow.md (B-arch2 — GMod Phase 2.5 anchor)");
const WORKFLOW_MARKER = "<!-- workflow:gmod-phase-2.5 (B-arch2) -->";
const WORKFLOW_BLOCK = `${WORKFLOW_MARKER}
### Phase 2.5: GMod test matrix (conditional — skip if not a GMod project)

> Applies ONLY to GMod projects (project root has \`.luarc.json\` — overlaid by
> \`npm run add:gmod\`). Non-GMod projects: skip Phase 2.5 entirely, go straight
> from Phase 2 to Phase 3. This is an informational anchor — it does NOT add a
> workflow-state breadcrumb and does NOT change Phase 2/3 step numbering.

Between Phase 2 (Execute: implement + check) and Phase 3 (Finish: spec + commit),
GMod projects run the five-layer verification matrix defined in:

- \`profiles/gmod/spec/guides/gmod-workflow.md\` — Phase 2.5 positioning + matrix overview
- \`profiles/gmod/spec/guides/testing-layers.md\` — L1a-d / L2 / L3 / U detailed layers

Quick reference (see guides above for full detail):

| Layer | Sub | Tool | Gate |
|---|---|---|---|
| L1 static + sim | L1a LuaLS / L1b Rust / L1c LuaJIT / L1d lint | \`tools/l1_check.py\` (unified) | L1d E-level = BLOCKER |
| L2 isolated runtime | — | GLuaTest on local srcds | hard-block on FAIL |
| L3 full server | — | \`probe_orchestrator.py\` | soft-guide |

Action for the main session during Phase 2.5:
1. \`trellis-check\` runs \`tools/l1_check.py\` as part of its verification step
   (B-arch1 patch — only if the file exists).
2. If L2/L3 layers are in scope for this task, follow gmod-workflow.md's
   runbook (local srcds for L2, probe_orchestrator for L3).
3. Only proceed to Phase 3 (Finish) once every in-scope layer is PASS or
   explicitly waived with a recorded reason.
<!-- /workflow:gmod-phase-2.5 -->`;
patchFile(join(TARGET, ".trellis", "workflow.md"),
  WORKFLOW_MARKER, WORKFLOW_BLOCK);

// ---- step 7: guide ----
log("step 7/7: done");
console.log(`
==============================================================
  GMod profile installed
==============================================================

What you got:
  - GMod GitNexus phases (gmod_scope / gmod_routes / gmod_metatype)
    vendored at vendor/gitnexus-gmod/ (runtime deps installed).
  - GMod agents/skills: gmod-explore, gmod-evidence-research.
  - GMod tools (overlaid into tools/): glua_test (L1b Rust engine; prebuilt
    bin/glua_test.exe for Windows, Linux/mac need "cargo build --release"),
    probe_orchestrator + console_probe_summary + mcp_ssh (headless-server
    probing, parameterized — no hardcoded paths),
    lua_contract_lint, luals_check, bsp_*/mapport/full_repack, glua_sim_runner.
  - server-sync + hotreload (parameterized, gamemode-agnostic):
    tools/server-sync/ (remote deploy/pull/backup/stage) and
    tools/hotreload/ (mapchange hot-reload, gluapack feature-flagged).
    A policy template is at tools/server-sync/policy.yaml.example.
  - GMod spec guides: gmod-guardrails, testing-layers.
  - gates.py G1 core-file list filled with standard gamemode files.
  - .luarc.json (LuaLS / GMod) at project root.
  - tools/l1_check.py — unified L1 dispatch (L1a LuaLS / L1b Rust / L1d lint).
    trellis-check calls this automatically when present (B-arch1 patch).
  - .claude/agents/trellis-check.md + .codex/agents/trellis-check.toml patched
    with a conditional GMod L1 orchestration section (idempotent; marker-guarded).
  - .trellis/workflow.md patched with a GMod Phase 2.5 anchor subsection
    (idempotent; marker-guarded; workflow-state tags untouched — B-arch2).
  - .agents/skills/ mirror — Codex / Gemini CLI / Pi / Kimi Code read the
    shared .agents/skills/ layer (platform-map "Shared .agents/skills/").

Next steps:

  1. Fetch the GMod API definitions for LuaLS (one-time):
     git clone --depth 1 https://github.com/luttje/glua-api-snippets \\
       library/glua-api-snippets
     rm -rf library/glua-api-snippets/.git

  2. Build the GitNexus code index (GMod phases included):
     node vendor/gitnexus-gmod/dist/cli/index.js analyze .

  3. Wire MCP so your editor sees the GMod tools:
     node vendor/gitnexus-gmod/dist/cli/index.js setup

  4. (optional) Install LuaLS for static checks:
     npm install -g lua-language-server
     python tools/luals_check.py

  5. Customize gates-g1.txt / lua_contract_lint.py GMOD_* env to match
     your gamemode layout (see profiles/gmod/spec/guides/gmod-guardrails.md).

  6. Configure remote deploy / hot-reload (only if you use them):
     cp tools/server-sync/policy.yaml.example tools/server-sync/policy.yaml
     Then fill in your gamemode name, SSH alias, remote roots, and addon
     whitelist. See tools/hotreload/README.md and docs/gmod-profile.md.

Notes:
  - The vendored dist is from the glua-intel-platform fork. To update it,
    re-sync from the fork build (see vendor/gitnexus-gmod/README.md).
`);
