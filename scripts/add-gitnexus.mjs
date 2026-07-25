#!/usr/bin/env node
// add-gitnexus.mjs — install gitnexus + configure MCP (user-home) + analyze guide.
//
// GitNexus is NOT a package.json dependency (keeps `npm install` lean on clone).
// This script installs it explicitly (--no-save) then runs `gitnexus setup`
// (official one-shot MCP config for Claude/Cursor/Antigravity/OpenCode/...).
//
// Usage:
//   npm run add:gitnexus              # install + setup + guide
//   npm run add:gitnexus -- --dry-run # show steps without changing anything
//   npm run add:gitnexus -- -c claude # limit setup to one editor

import { spawnSync } from "node:child_process";

const argv = process.argv.slice(2);
const DRY = argv.includes("--dry-run");
const ci = argv.indexOf("-c");
const AGENT_FLAG = ci >= 0 && argv[ci + 1] ? ["-c", argv[ci + 1]] : [];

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

// 1. install gitnexus (explicit, not persisted to package.json)
console.log("[add:gitnexus] step 1/3: install gitnexus@^1.6.9");
run("npm", ["install", "--no-save", "gitnexus@^1.6.9"]);

// 2. configure MCP (user-home, all detected editors unless -c given)
console.log("[add:gitnexus] step 2/3: gitnexus setup (MCP config)");
run("npx", ["gitnexus", "setup", ...AGENT_FLAG]);

// 3. guide
console.log(`
==============================================================
  GitNexus installed + MCP configured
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

Note: GMod-specific tools (gmod_scope/gmod_routes/gmod_metatype) ship with the
GMod profile — run \`npm run add:gmod\` once that lands (ST3).
`);
