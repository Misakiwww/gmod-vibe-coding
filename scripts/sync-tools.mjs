#!/usr/bin/env node
// sync-tools.mjs — sync profiles/gmod/tools/ from the local jailbreak tools source.
//
// Source: <jailbreak>/tools/{server-sync,hotreload}/*.py (jailbreak-hardcoded)
// Target: <dist>/profiles/gmod/tools/{server-sync,hotreload}/ (generic param'd)
// Transform: sed-style string replacement (ST4 §2 rules) + grep residual report.
//
// CAPABILITY (design §2.3): ONLY mechanical string replacement. ST4 structural
// changes (gluapack feature-flag wrapping, MapChangeTrigger factory/trigger.py)
// are NOT re-applied — they're one-off, already on disk in the target. sync:tools
// syncs incremental source changes (bug fixes, small features), mostly string-
// level. Residual jailbreak refs after transform → grep report; context-sensitive
// ones (JB_SUBPATH, jailbreak-main in f-strings) need manual fix.
//
// Usage:
//   npm run sync:tools                                # sync
//   npm run sync:tools -- --dry-run                   # preview (no write)
//   npm run sync:tools -- --source-path /path/to/jb   # override source root

import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

const argv = process.argv.slice(2);
const DRY = argv.includes("--dry-run");
const DIST = process.cwd();

const srcFlagIdx = argv.indexOf("--source-path");
const SOURCE_ROOT = (srcFlagIdx >= 0 ? argv[srcFlagIdx + 1] : null)
  || process.env.SYNC_TOOLS_SOURCE
  || resolve(DIST, "..", "jailbreak");
const TARGET_ROOT = join(DIST, "profiles", "gmod", "tools");

// ST4 §2 transform rules (mechanical string replacement; context-sensitive ones
// are best-effort here, residuals caught by grep)
const TRANSFORMS = [
  // §2.2 env / const / path (safe global)
  [/JGD_SSH_CONFIG/g, "SERVERSYNC_SSH_CONFIG"],
  [/jgd_remote_stage/g, "serversync_stage"],
  [/JGD_OPERATOR/g, "HOTRELOAD_OPERATOR"],
  [/jb_hotreload/g, "hotreload"],
  // §2.1 policy.yaml.example key names
  [/JailbreakSubpath/g, "GamemodeSubpath"],
  [/ProjectJailbreak/g, "ProjectGamemode"],
  [/RemoteJailbreak/g, "RemoteGamemode"],
  // §2.1 double-tree literal (best-effort; JB_SUBPATH / f-string variants → residual)
  [/"jailbreak-main"/g, "policy['ProjectGamemode']"],
  [/'jailbreak-main'/g, "policy['ProjectGamemode']"],
];

const SUBDIRS = ["server-sync", "hotreload"];
const EXCLUDE_FILES = new Set([
  "restart_test_server.py", "deploy_restart_test.py",
  "policy.yaml", // actual jailbreak config; only .example template is synced
]);
const EXCLUDE_DIRS = new Set(["logs", "__pycache__", "policy"]); // policy/targets = jailbreak biz config

function log(msg) { console.log(`[sync:tools] ${msg}`); }
function dry(msg) { if (DRY) console.log(`[dry-run] would: ${msg}`); }

function applyTransforms(content) {
  let out = content;
  for (const [re, repl] of TRANSFORMS) out = out.replace(re, repl);
  return out;
}

function listSourcePy(subdir) {
  const srcDir = join(SOURCE_ROOT, "tools", subdir);
  if (!existsSync(srcDir)) return [];
  const files = [];
  for (const entry of readdirSync(srcDir)) {
    const full = join(srcDir, entry);
    if (statSync(full).isDirectory()) continue; // flat: only top-level .py
    if (!entry.endsWith(".py")) continue;
    if (EXCLUDE_FILES.has(entry)) continue;
    files.push(entry);
  }
  return files;
}

console.log(DRY ? "[dry-run] simulating sync:tools" : "[sync:tools] starting");
log(`dist repo:   ${DIST}`);
log(`source root: ${SOURCE_ROOT}`);
log(`target root: ${TARGET_ROOT}`);

if (!existsSync(join(SOURCE_ROOT, "tools"))) {
  console.error(`[sync:tools] FATAL: source tools/ not found: ${join(SOURCE_ROOT, "tools")}`);
  console.error("  pass --source-path <path> or set SYNC_TOOLS_SOURCE env");
  console.error("  (source = jailbreak repo with tools/{server-sync,hotreload})");
  process.exit(1);
}
if (!existsSync(TARGET_ROOT)) {
  console.error(`[sync:tools] FATAL: target not found: ${TARGET_ROOT}`);
  console.error("  run `npm run add:gmod` first to bootstrap profiles/gmod/tools/");
  process.exit(1);
}

let synced = 0;
for (const sub of SUBDIRS) {
  const files = listSourcePy(sub);
  log(`\n[${sub}] ${files.length} .py file(s)`);
  for (const fname of files) {
    const src = join(SOURCE_ROOT, "tools", sub, fname);
    const dst = join(TARGET_ROOT, sub, fname);
    const original = readFileSync(src, "utf-8");
    const transformed = applyTransforms(original);
    if (DRY) {
      const changed = original !== transformed;
      dry(`${changed ? "transform+write" : "copy"} ${fname} -> ${relative(DIST, dst)}`);
    } else {
      writeFileSync(dst, transformed);
      log(`  ${fname} -> ${relative(DIST, dst)}`);
    }
    synced++;
  }
}

// policy.yaml.example: transform + clear whitelists (§2.3)
const polSrc = join(SOURCE_ROOT, "tools", "server-sync", "policy.yaml.example");
const polDst = join(TARGET_ROOT, "server-sync", "policy.yaml.example");
if (existsSync(polSrc)) {
  let c = applyTransforms(readFileSync(polSrc, "utf-8"));
  c = c.replace(/^(\s*(?:IncludeAddons|ExcludeAddons|DeployIncludeAddons|RemoteExcludeAddons)\s*:\s*)\[.*\]/gm, "$1[]");
  if (DRY) dry("transform+write policy.yaml.example (whitelist cleared)");
  else { writeFileSync(polDst, c); log(`  policy.yaml.example -> ${relative(DIST, polDst)} (whitelist cleared)`); }
  synced++;
} else {
  log("policy.yaml.example not in source — skipping (ST4 template already in target)");
}

// grep residual jailbreak refs in target (dry-run: reflects current target state)
log("\n--- residual check (jailbreak / jgd / jb_) ---");
const grep = spawnSync("grep", ["-rli", "jailbreak\\|jgd\\|jb_",
  join(TARGET_ROOT, "server-sync"), join(TARGET_ROOT, "hotreload")],
  { stdio: "pipe", shell: process.platform === "win32", encoding: "utf-8" });
const residual = (grep.stdout || "").trim().split("\n").filter(Boolean);
if (residual.length === 0) {
  log("✓ no jailbreak/jgd/jb_ residual in target");
} else {
  console.error(`[sync:tools] WARNING: ${residual.length} file(s) with jailbreak residual:`);
  for (const f of residual) console.error(`  ${f}`);
  console.error("  context-sensitive refs (JB_SUBPATH, jailbreak-main in f-strings, comments)");
  console.error("  need manual transform — see design §2.3 capability boundary.");
}

log(`\ndone — ${synced} file(s) ${DRY ? "previewed" : "synced"}`);
if (!DRY) {
  console.log(`
Next:
- review: git diff profiles/gmod/tools/
- commit: git add profiles/gmod/tools && git commit
- fix residual warnings above (context-sensitive transforms)
`);
}
