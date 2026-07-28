#!/usr/bin/env node
// add-gitnexus.mjs — install vendored gitnexus-gmod runtime deps + configure MCP + overlay skills + guide.
//
// GitNexus is NOT a package.json dependency (keeps `npm install` lean on clone).
// A complete GMod fork is vendored at vendor/gitnexus-gmod/ (dist/cli/* ships the
// full setup/mcp/analyze/uninstall surface). This script installs that vendor
// tree's runtime deps, then runs the vendored setup (official one-shot MCP config
// for Claude/Cursor/Antigravity/OpenCode/...), then overlays the gitnexus-* skill
// docs so the AI knows how to use the MCP tools.
//
// Usage:
//   npm run add:gitnexus              # install + setup + skills + guide
//   npm run add:gitnexus -- --dry-run # show steps without changing anything
//   npm run add:gitnexus -- -c claude # limit setup to one editor

import { spawnSync } from "node:child_process";
import { cpSync, existsSync, mkdirSync, readdirSync, statSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const REPO_ROOT = resolve(__dirname, "..");
const SKILLS_SRC = join(REPO_ROOT, "skills");

const argv = process.argv.slice(2);
const DRY = argv.includes("--dry-run");
const ci = argv.indexOf("-c");
const AGENT_FLAG = ci >= 0 && argv[ci + 1] ? ["-c", argv[ci + 1]] : [];
const TARGET = process.cwd();

function dry(msg) {
  if (DRY) console.log(`[dry-run] would: ${msg}`);
}

function run(cmd, args) {
  console.log(`[add:gitnexus] $ ${cmd} ${args.join(" ")}`);
  if (DRY) return 0;
  const res = spawnSync(cmd, args, {
    stdio: "inherit",
    shell: process.platform === "win32",
  });
  if (res.status !== 0 && !DRY) {
    console.error(`[add:gitnexus] ${cmd} exited with status ${res.status}`);
    process.exit(res.status ?? 1);
  }
  return res.status;
}

console.log(DRY ? "[dry-run] simulating add:gitnexus" : "[add:gitnexus] starting");
console.log(`[add:gitnexus] target project: ${TARGET}`);

// 1. install the vendored gitnexus-gmod runtime deps.
//    NOT npm upstream `gitnexus@^1.6.9` — upstream ships incomplete (missing
//    files break setup/MCP). dist bundles a complete GMod fork at
//    vendor/gitnexus-gmod/ (dist/cli/{index,setup,mcp,analyze,uninstall}.js).
const VENDOR_DIR = join(REPO_ROOT, "vendor", "gitnexus-gmod");
const VENDOR_BIN = join(VENDOR_DIR, "dist", "cli", "index.js");
if (!existsSync(VENDOR_BIN)) {
  console.error(`[add:gitnexus] FATAL: vendored gitnexus-gmod dist missing: ${VENDOR_BIN}`);
  console.error("        Re-clone this repo or restore vendor/gitnexus-gmod/dist/.");
  process.exit(1);
}
console.log("[add:gitnexus] step 1/4: install vendored gitnexus-gmod runtime deps");
run("npm", ["install", "--no-audit", "--no-fund"], VENDOR_DIR);

// 2. configure MCP via the vendored binary (user-home, all detected editors unless -c given)
console.log("[add:gitnexus] step 2/4: gitnexus-gmod setup (MCP config, vendored)");
run("node", [VENDOR_BIN, "setup", ...AGENT_FLAG]);

// 3. overlay gitnexus-* skills → .claude/skills/ + .agents/skills/
//    These are generic MCP-usage guides (exploring / impact / debugging /
//    refactoring / guide / cli). They teach the AI when and how to call each
//    GitNexus MCP tool, independent of the indexed repo.
//    Destinations: .claude/skills/ (Claude Code baseline) + .agents/skills/
//    (shared layer — Codex / Gemini CLI / Pi / Kimi Code; see platform-map.md
//    "Shared .agents/skills/"). Idempotent: cpSync force-overwrites per file.
console.log("[add:gitnexus] step 3/4: overlay gitnexus-* skills");
let skillCount = 0;
if (!existsSync(SKILLS_SRC)) {
  console.warn(`[add:gitnexus] skills source not found at ${SKILLS_SRC} — skipping skill overlay.`);
} else {
  const skillDsts = [
    join(TARGET, ".claude", "skills"),
    join(TARGET, ".agents", "skills"), // platform-map shared layer (Codex/Gemini/Pi/Kimi)
  ];
  for (const dest of skillDsts) {
    if (!DRY) mkdirSync(dest, { recursive: true });
    for (const entry of readdirSync(SKILLS_SRC)) {
      if (!entry.startsWith("gitnexus-")) continue;
      const srcDir = join(SKILLS_SRC, entry);
      if (!statSync(srcDir).isDirectory()) continue;
      const dstDir = join(dest, entry);
      dry(`cp -r skills/${entry} → ${relative(TARGET, dstDir) || dstDir}`);
      if (!DRY) cpSync(srcDir, dstDir, { recursive: true, force: true });
      if (dest === join(TARGET, ".claude", "skills")) skillCount++;
    }
  }
  if (skillCount > 0) {
    console.log(`[add:gitnexus] overlaid ${skillCount} gitnexus skill(s) into .claude/skills/ + .agents/skills/`);
  } else {
    console.warn(`[add:gitnexus] no gitnexus-* skill dirs found under ${SKILLS_SRC}`);
  }
}

// 4. guide
console.log(`
==============================================================
  GitNexus installed + MCP configured${skillCount > 0 ? ` + ${skillCount} skills overlaid` : ""}
==============================================================

Code-intelligence MCP tools now available: context / impact / query / ...

Next:
  cd into your project
  node vendor/gitnexus-gmod/dist/cli/index.js analyze .   # build the code index
  # then ask your AI: "use gitnexus to explain X" / "impact of changing Y"

Tips:
  node vendor/gitnexus-gmod/dist/cli/index.js analyze --force       # full re-index
  node vendor/gitnexus-gmod/dist/cli/index.js analyze --repair-fts  # fix search (FTS)
  node vendor/gitnexus-gmod/dist/cli/index.js mcp                   # start MCP server (stdio)
  node vendor/gitnexus-gmod/dist/cli/index.js uninstall             # remove MCP entries

Skills overlaid into .claude/skills/gitnexus-*/ and .agents/skills/gitnexus-*/
(shared layer for Codex / Gemini CLI / Pi / Kimi Code — see platform-map.md):
  gitnexus-exploring        — "How does X work?" (query / context / processes)
  gitnexus-impact-analysis  — "What breaks if I change X?" (impact / detect_changes)
  gitnexus-debugging        — "Why is X failing?" (query / context / trace / cypher)
  gitnexus-refactoring      — rename / extract / split (rename / impact / detect_changes)
  gitnexus-guide            — tool & resource reference, graph schema
  gitnexus-cli              — analyze / status / clean / wiki CLI commands

Note: GMod-specific tools (gmod_scope/gmod_routes/gmod_metatype) ship with the
GMod profile — run \`npm run add:gmod\` to enable them.
`);
