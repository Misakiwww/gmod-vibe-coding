#!/usr/bin/env node
// add-smart-search.mjs — install smart-search CLI + overlay skill + setup guide.
//
// smart-search is a CLI-first web research tool (NOT an MCP server),
// multi-provider (xAI / OpenAI / Exa / Context7 / Zhipu / Tavily / Firecrawl).
// It is an optional enhancement for gmod-evidence-research — the dist
// gmod-evidence SKILL stays generic (web/wiki) and works without it.
//
// This script:
//   1. npm install -g @konbakuyomu/smart-search
//   2. verify smart-search --version
//   3. copy the npm package's bundled skills/smart-search-cli → .claude/skills/
//   4. guide the user to `smart-search setup` (provider + key + proxy)
//
// Usage:
//   npm run add:smart-search               # install
//   npm run add:smart-search -- --dry-run  # simulate without changing anything
//
// Multi-platform: this script overlays .claude/skills/ (baseline, matches
// add:gitnexus / add:gmod behaviour). For .cursor / .agents / .codex
// etc., copy .claude/skills/smart-search-cli/ manually (see docs/evidence-stack.md
// + platform-map.md decision rule 2).

import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, copyFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";

const argv = process.argv.slice(2);
const DRY = argv.includes("--dry-run");

const TARGET = process.cwd();
// Skill overlay destinations: .claude/skills/ (Claude Code baseline) +
// .agents/skills/ (shared layer — Codex / Gemini CLI / Pi / Kimi Code; see
// platform-map.md "Shared .agents/skills/"). copyTree is idempotent
// (force-overwrites per file), so re-runs are safe.
const SKILL_DSTS = [
  join(TARGET, ".claude", "skills", "smart-search-cli"),
  join(TARGET, ".agents", "skills", "smart-search-cli"),
];

function log(msg) { console.log(`[add:smart-search] ${msg}`); }
function dry(msg) { if (DRY) console.log(`[dry-run] would: ${msg}`); }

function run(cmd, args) {
  console.log(`[add:smart-search] $ ${cmd} ${args.join(" ")}`);
  if (DRY) return 0;
  const res = spawnSync(cmd, args, {
    stdio: "inherit",
    shell: process.platform === "win32",
  });
  if (res.status !== 0) {
    console.error(`[add:smart-search] ${cmd} exited with status ${res.status}`);
    process.exit(res.status ?? 1);
  }
  return res.status;
}

// capture stdout as a trimmed string (for npm root -g / version probes)
function capture(cmd, args) {
  const res = spawnSync(cmd, args, {
    stdio: "pipe",
    shell: process.platform === "win32",
    encoding: "utf-8",
  });
  return (res.stdout || "").trim();
}

// recursively copy a directory tree, overwriting existing files. returns file count.
function copyTree(src, dst) {
  if (!existsSync(src)) return 0;
  let count = 0;
  if (!existsSync(dst)) {
    if (DRY) dry(`mkdir -p ${dst}`);
    else mkdirSync(dst, { recursive: true });
  }
  for (const entry of readdirSync(src)) {
    const s = join(src, entry);
    const d = join(dst, entry);
    if (statSync(s).isDirectory()) {
      count += copyTree(s, d);
    } else {
      if (DRY) dry(`copy ${s} -> ${d}`);
      else copyFileSync(s, d);
      count++;
    }
  }
  return count;
}

console.log(DRY ? "[dry-run] simulating add:smart-search" : "[add:smart-search] starting");
log(`target project: ${TARGET}`);

// ---- step 1/4: npm install -g ----
log("step 1/4: npm install -g @konbakuyomu/smart-search");
log("(global install; on Linux you may need sudo / a node version manager)");
run("npm", ["install", "-g", "@konbakuyomu/smart-search"]);

// ---- step 2/4: verify CLI on PATH ----
log("step 2/4: verify smart-search CLI");
const ver = DRY ? "0.0.0 (dry)" : capture("smart-search", ["--version"]);
if (!ver) {
  console.error("[add:smart-search] smart-search not on PATH after install.");
  console.error("  ensure the npm global bin dir is on your PATH, then re-run.");
  if (!DRY) process.exit(1);
} else {
  log(`smart-search OK — ${ver}`);
}

// ---- step 3/4: copy bundled skill → .claude/skills/ + .agents/skills/ ----
log("step 3/4: copy skills/smart-search-cli -> .claude/skills/ + .agents/skills/");
const globalRoot = DRY ? "<npm root -g>" : capture("npm", ["root", "-g"]);
const candidates = [
  join(globalRoot, "@konbakuyomu", "smart-search", "skills", "smart-search-cli"),
  join(TARGET, "node_modules", "@konbakuyomu", "smart-search", "skills", "smart-search-cli"),
];
let src = candidates.find((p) => existsSync(p));
if (!src) {
  console.error("[add:smart-search] skill source not found in the npm package:");
  for (const c of candidates) console.error(`  tried: ${c}`);
  console.error("  the npm package may not ship skills/. Fetch the skill manually:");
  console.error("    https://github.com/konbakuyomu/smartsearch -> .claude/skills/smart-search-cli/");
  if (!DRY) process.exit(1);
} else {
  for (const dst of SKILL_DSTS) {
    const n = copyTree(src, dst);
    log(`copied ${n} file(s) -> ${relative(TARGET, dst) || dst}`);
  }
}

// ---- step 4/4: guide ----
log("step 4/4: done");
console.log(`
==============================================================
smart-search installed
==============================================================

What you got:
- @konbakuyomu/smart-search CLI (npm global).
- skill .claude/skills/smart-search-cli/ (Claude Code baseline).
  Multi-platform: copy to .cursor/skills/ .agents/skills/ .codex/skills/
  manually for other editors (see docs/evidence-stack.md).

Next steps:

1. Configure provider + API key:
     smart-search setup
   (provider: xAI / OpenAI / Exa / Context7 / Zhipu / Tavily / Firecrawl)

2. Behind a proxy? set before \`smart-search setup\`:
     HTTPS_PROXY=http://127.0.0.1:7897   (example)

3. Verify:
     smart-search doctor        # provider + proxy diagnostics
     smart-search search "..."  # smoke test

4. Pair with gmod-evidence-research:
   step 2 "Fetch external evidence" — prefer smart-search over manual web
   fetch for multi-provider depth + Deep Research planner. The gmod-evidence
   SKILL stays generic; smart-search is an enhancement layer.
`);
