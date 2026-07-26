#!/usr/bin/env node
// add-gitnexus.mjs — install gitnexus + configure MCP (user-home) + overlay skills + guide.
//
// GitNexus is NOT a package.json dependency (keeps `npm install` lean on clone).
// This script installs it explicitly (--no-save) then runs `gitnexus setup`
// (official one-shot MCP config for Claude/Cursor/Antigravity/OpenCode/...),
// then overlays the gitnexus-* skill docs so the AI knows how to use the MCP tools.
//
// Usage:
//   npm run add:gitnexus              # install + setup + skills + guide
//   npm run add:gitnexus -- --dry-run # show steps without changing anything
//   npm run add:gitnexus -- -c claude # limit setup to one editor

import { spawnSync } from "node:child_process";
import { cpSync, existsSync, readdirSync, statSync } from "node:fs";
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

// 1. install gitnexus (explicit, not persisted to package.json)
console.log("[add:gitnexus] step 1/4: install gitnexus@^1.6.9");
run("npm", ["install", "--no-save", "gitnexus@^1.6.9"]);

// 2. configure MCP (user-home, all detected editors unless -c given)
console.log("[add:gitnexus] step 2/4: gitnexus setup (MCP config)");
run("npx", ["gitnexus", "setup", ...AGENT_FLAG]);

// 3. overlay gitnexus-* skills → .claude/skills/gitnexus-*/
//    These are generic MCP-usage guides (exploring / impact / debugging /
//    refactoring / guide / cli). They teach the AI when and how to call each
//    GitNexus MCP tool, independent of the indexed repo.
console.log("[add:gitnexus] step 3/4: overlay gitnexus-* skills");
let skillCount = 0;
if (!existsSync(SKILLS_SRC)) {
  console.warn(`[add:gitnexus] skills source not found at ${SKILLS_SRC} — skipping skill overlay.`);
} else {
  const dest = join(TARGET, ".claude", "skills");
  for (const entry of readdirSync(SKILLS_SRC)) {
    if (!entry.startsWith("gitnexus-")) continue;
    const srcDir = join(SKILLS_SRC, entry);
    if (!statSync(srcDir).isDirectory()) continue;
    const dstDir = join(dest, entry);
    dry(`cp -r skills/${entry} → .claude/skills/${entry}`);
    if (!DRY) cpSync(srcDir, dstDir, { recursive: true, force: true });
    skillCount++;
  }
  if (skillCount > 0) {
    console.log(`[add:gitnexus] overlaid ${skillCount} gitnexus skill(s) into .claude/skills/`);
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
  gitnexus analyze .             # build the code index (first run may be slow)
  # then ask your AI: "use gitnexus to explain X" / "impact of changing Y"

Tips:
  gitnexus analyze --force       # full re-index
  gitnexus analyze --repair-fts  # fix search (FTS) without full re-analysis
  gitnexus mcp                   # start MCP server manually (stdio)
  gitnexus uninstall             # remove MCP entries from all editors

Skills overlaid into .claude/skills/gitnexus-*/:
  gitnexus-exploring        — "How does X work?" (query / context / processes)
  gitnexus-impact-analysis  — "What breaks if I change X?" (impact / detect_changes)
  gitnexus-debugging        — "Why is X failing?" (query / context / trace / cypher)
  gitnexus-refactoring      — rename / extract / split (rename / impact / detect_changes)
  gitnexus-guide            — tool & resource reference, graph schema
  gitnexus-cli              — analyze / status / clean / wiki CLI commands

Note: GMod-specific tools (gmod_scope/gmod_routes/gmod_metatype) ship with the
GMod profile — run \`npm run add:gmod\` to enable them.
`);
