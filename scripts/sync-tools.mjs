#!/usr/bin/env node
// sync-tools.mjs — sync profiles/gmod/ from the local jailbreak source.
//
// Multi-target sync (ST7 §8 / design §8). Each SYNC_TARGETS entry declares:
//   src       — source path relative to SOURCE_ROOT
//   dst       — destination path relative to dist root
//   ext       — file extension filter (".py" / ".md")
//   filter    — optional: array of exact filenames, OR a glob string ("gmod-*")
//   transforms— optional: override rule set (array of [RegExp, string]).
//               Defaults to TRANSFORMS (tools rules). Spec/guides/agents use
//               GUIDE_TRANSFORMS (stricter — structural generalization is a
//               one-off manual pass per design §8 note, not re-applied here).
//
// Source: <jailbreak>/tools/{server-sync,hotreload}/*.py + run_tests.py,
//         <jailbreak>/.trellis/spec/tools/*.md,
//         <jailbreak>/.trellis/spec/guides/{gmod-guardrails,testing-*}.md,
//         <jailbreak>/.claude/agents/gmod-*.md   (all jailbreak-hardcoded)
// Target: <dist>/profiles/gmod/{...}                              (generic)
// Transform: sed-style string replacement + grep residual report.
//
// CAPABILITY (design §2.3): ONLY mechanical string replacement. sync syncs
// incremental source changes (bug fixes, small features). Structural one-offs
// already on disk in the target are NOT re-applied. Residual jailbreak refs
// after transform → grep report; context-sensitive ones (JB_SUBPATH, f-string
// jailbreak-main) need manual fix.
//
// NOTE: probe_orchestrator.py / console_probe_summary.py are NOT synced
// (P1.3 decision — jailbreak-bound, not ported to dist).
//
// Usage:
//   npm run sync:tools                                # sync all targets
//   npm run sync:tools -- --dry-run                   # preview (no write)
//   npm run sync:tools -- --source-path /path/to/jb   # override source root

import { existsSync, readFileSync, writeFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

const argv = process.argv.slice(2);
const DRY = argv.includes("--dry-run");
const DIST = process.cwd();

const srcFlagIdx = argv.indexOf("--source-path");
const SOURCE_ROOT = (srcFlagIdx >= 0 ? argv[srcFlagIdx + 1] : null)
  || process.env.SYNC_TOOLS_SOURCE
  || resolve(DIST, "..", "jailbreak");

// --- transform rule sets -------------------------------------------------

// ST4 §2 tools transform rules (mechanical string replacement; context-
// sensitive ones are best-effort here, residuals caught by grep). Applied to
// the tools/{server-sync,hotreload,run_tests.py} targets.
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

// Stricter rule set for spec/guides/agents targets (design §8: "spec/guides 的
// 通用化 transform 比 tools 严"). Structural generalization (guardrails G2
// conditional phrasing, project-name placeholders) is a one-off manual pass
// (P0.2–P0.5), NOT re-applied by sync — re-running it would clobber manual
// edits. Here we only keep identifier-level substitutions that are safe on
// already-generalized prose: env/const identifiers that may appear in docs.
const GUIDE_TRANSFORMS = [
  [/JGD_SSH_CONFIG/g, "SERVERSYNC_SSH_CONFIG"],
  [/jgd_remote_stage/g, "serversync_stage"],
  [/JGD_OPERATOR/g, "HOTRELOAD_OPERATOR"],
];

// --- target declarations -------------------------------------------------

// filter matching: array = exact filename set; string with "*" = glob prefix.
function matchesFilter(fname, filter) {
  if (!filter) return true;
  if (Array.isArray(filter)) return filter.includes(fname);
  if (typeof filter === "string" && filter.includes("*")) {
    // simple glob: "gmod-*" → startsWith("gmod-")
    const prefix = filter.replace(/\*.*/, "");
    return fname.startsWith(prefix) && fname.endsWith(".md");
  }
  return fname === filter;
}

const SYNC_TARGETS = [
  {
    name: "tools/server-sync",
    src: join("tools", "server-sync"),
    dst: join("profiles", "gmod", "tools", "server-sync"),
    ext: ".py",
    // real jailbreak config / one-off test harness — only .py modules + .example sync
    excludeFiles: new Set([
      "restart_test_server.py", "deploy_restart_test.py",
      "policy.yaml", // actual jailbreak config; only .example template is synced
    ]),
    transforms: TRANSFORMS,
  },
  {
    name: "tools/hotreload",
    src: join("tools", "hotreload"),
    dst: join("profiles", "gmod", "tools", "hotreload"),
    ext: ".py",
    transforms: TRANSFORMS,
  },
  {
    name: "tools/run_tests.py",
    src: "tools",
    dst: join("profiles", "gmod", "tools"),
    ext: ".py",
    filter: ["run_tests.py"], // single-file target (design §8)
    transforms: TRANSFORMS,
  },
  {
    name: "spec/tools",
    src: join(".trellis", "spec", "tools"),
    dst: join("profiles", "gmod", "spec", "tools"),
    ext: ".md",
    filter: ["gmod-taint-model.md", "lua-cfg-edge-types.md", "server-sync.md"],
    transforms: GUIDE_TRANSFORMS,
  },
  {
    name: "spec/guides",
    src: join(".trellis", "spec", "guides"),
    dst: join("profiles", "gmod", "spec", "guides"),
    ext: ".md",
    // design §8 filter list; gmod-workflow.md absent in source → skipped gracefully
    filter: ["gmod-guardrails.md", "testing-layers.md", "testing-guide.md", "gmod-workflow.md"],
    transforms: GUIDE_TRANSFORMS,
  },
  {
    name: "agents/gmod-*",
    src: join(".claude", "agents"),
    dst: join("profiles", "gmod", "agents"),
    ext: ".md",
    filter: "gmod-*",
    transforms: GUIDE_TRANSFORMS,
  },
];

// --- helpers -------------------------------------------------------------

function log(msg) { console.log(`[sync:tools] ${msg}`); }
function dry(msg) { if (DRY) console.log(`[dry-run] would: ${msg}`); }

function applyTransforms(content, rules) {
  let out = content;
  for (const [re, repl] of rules) out = out.replace(re, repl);
  return out;
}

function listSourceFiles(target) {
  const srcDir = join(SOURCE_ROOT, target.src);
  if (!existsSync(srcDir)) return { srcDir, files: [], missing: true };
  const files = [];
  for (const entry of readdirSync(srcDir)) {
    const full = join(srcDir, entry);
    if (statSync(full).isDirectory()) continue; // flat: only top-level files
    if (!entry.endsWith(target.ext)) continue;
    if (target.excludeFiles && target.excludeFiles.has(entry)) continue;
    if (!matchesFilter(entry, target.filter)) continue;
    files.push(entry);
  }
  return { srcDir, files, missing: false };
}

// --- main ----------------------------------------------------------------

console.log(DRY ? "[dry-run] simulating sync:tools" : "[sync:tools] starting");
log(`dist repo:   ${DIST}`);
log(`source root: ${SOURCE_ROOT}`);
log(`targets:     ${SYNC_TARGETS.length}`);

if (!existsSync(join(SOURCE_ROOT, "tools"))) {
  console.error(`[sync:tools] FATAL: source tools/ not found: ${join(SOURCE_ROOT, "tools")}`);
  console.error("  pass --source-path <path> or set SYNC_TOOLS_SOURCE env");
  console.error("  (source = jailbreak repo with tools/{server-sync,hotreload})");
  process.exit(1);
}

let synced = 0;
const syncedDstDirs = new Set(); // for residual grep

for (const target of SYNC_TARGETS) {
  const { srcDir, files, missing } = listSourceFiles(target);
  log(`\n[${target.name}] ${missing ? "source missing — skipped" : `${files.length} ${target.ext} file(s)`}`);
  if (missing) continue;
  const dstDir = join(DIST, target.dst);
  if (!existsSync(dstDir)) {
    console.error(`[sync:tools] WARNING: target dir not found: ${dstDir} — run \`npm run add:gmod\` first`);
    continue;
  }
  syncedDstDirs.add(dstDir);
  const rules = target.transforms;
  for (const fname of files) {
    const src = join(srcDir, fname);
    const dst = join(dstDir, fname);
    const original = readFileSync(src, "utf-8");
    const transformed = applyTransforms(original, rules);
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

// policy.yaml.example: server-sync special-case — transform + clear whitelists (§2.3).
// Kept as a dedicated step (single special file, not a generic target).
const polSrc = join(SOURCE_ROOT, "tools", "server-sync", "policy.yaml.example");
const polDst = join(DIST, "profiles", "gmod", "tools", "server-sync", "policy.yaml.example");
if (existsSync(polSrc)) {
  let c = applyTransforms(readFileSync(polSrc, "utf-8"), TRANSFORMS);
  c = c.replace(/^(\s*(?:IncludeAddons|ExcludeAddons|DeployIncludeAddons|RemoteExcludeAddons)\s*:\s*)\[.*\]/gm, "$1[]");
  if (DRY) dry("transform+write policy.yaml.example (whitelist cleared)");
  else { writeFileSync(polDst, c); log(`  policy.yaml.example -> ${relative(DIST, polDst)} (whitelist cleared)`); }
  syncedDstDirs.add(join(DIST, "profiles", "gmod", "tools", "server-sync"));
  synced++;
} else {
  log("policy.yaml.example not in source — skipping (ST4 template already in target)");
}

// residual jailbreak refs across ALL synced target dirs (design §8).
// Implemented in-process (no external grep): the Windows grep binary in this
// env is unreliable under spawnSync (stackdump on -e; shell:true mangles the
// `a\|b\|c` alternation into three commands). A plain substring scan is
// deterministic and cross-platform.
log("\n--- residual check (jailbreak / jgd / jb_) across all targets ---");
const RESIDUAL_NEEDLES = ["jailbreak", "jgd", "jb_"];
const residualDirs = [...syncedDstDirs].filter(existsSync);
const residual = [];
for (const dir of residualDirs) {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) continue; // flat: synced targets are flat
    const content = readFileSync(full, "utf-8");
    if (RESIDUAL_NEEDLES.some((n) => content.includes(n))) {
      residual.push(relative(DIST, full));
    }
  }
}
if (residual.length === 0) {
  log("✓ no jailbreak/jgd/jb_ residual in synced targets");
} else {
  console.error(`[sync:tools] WARNING: ${residual.length} file(s) with jailbreak residual:`);
  for (const f of residual) console.error(`  ${f}`);
  console.error("  context-sensitive refs (JB_SUBPATH, jailbreak-main in f-strings, comments)");
  console.error("  need manual transform — see design §2.3 capability boundary.");
}

log(`\ndone — ${synced} file(s) ${DRY ? "previewed" : "synced"} across ${SYNC_TARGETS.length} target(s)`);
if (!DRY) {
  console.log(`
Next:
- review: git diff profiles/gmod/
- commit: git add profiles/gmod && git commit
- fix residual warnings above (context-sensitive transforms)
`);
}
