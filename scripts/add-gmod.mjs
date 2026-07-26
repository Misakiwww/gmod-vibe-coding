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

console.log(DRY ? "[dry-run] simulating add:gmod" : "[add:gmod] starting");
log(`target project: ${TARGET}`);

// ---- step 1: preflight checks ----
log("step 1/5: preflight");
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
log("step 2/5: overlay GMod profile onto project");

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
log("step 3/5: install vendored GMod GitNexus runtime deps");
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
log("step 4/5: fill gates G1 core-file list");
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

// ---- step 5: guide ----
log("step 5/5: done");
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
