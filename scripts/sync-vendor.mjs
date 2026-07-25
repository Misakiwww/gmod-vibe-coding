#!/usr/bin/env node
// sync-vendor.mjs — sync vendor/gitnexus-gmod/dist/ from the glua-intel-platform fork.
//
// The fork is the source of truth (vendor README §Updating). Steps:
//   1. resolve fork path (--fork-path / FORK_PATH / default ../glua-intel-platform)
//   2. git pull fork
//   3. npm run build (fork/gitnexus → produce dist/)
//   4. rsync dist → vendor/gitnexus-gmod/dist/ (exclude node_modules, src)
//   5. npm install in vendor (refresh runtime deps)
//
// Usage:
//   npm run sync:vendor                                # sync
//   npm run sync:vendor -- --dry-run                   # preview (no git/build/rsync)
//   npm run sync:vendor -- --fork-path /path/to/fork   # override fork location
//
// fork = github.com/Misakiwww/glua-intel-platform (private; needs SSH key / token).
// Windows: requires rsync (bundled with Git for Windows / git bash).

import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { join, resolve } from "node:path";

const argv = process.argv.slice(2);
const DRY = argv.includes("--dry-run");
const DIST = process.cwd();
const VENDOR = join(DIST, "vendor", "gitnexus-gmod");
const VENDOR_DIST = join(VENDOR, "dist");

const forkFlagIdx = argv.indexOf("--fork-path");
const forkPath = (forkFlagIdx >= 0 ? argv[forkFlagIdx + 1] : null)
  || process.env.FORK_PATH
  || resolve(DIST, "..", "glua-intel-platform");
const forkGitnexus = join(forkPath, "gitnexus");
const forkDist = join(forkGitnexus, "dist");

function log(msg) { console.log(`[sync:vendor] ${msg}`); }
function run(cmd, args, cwd) {
  console.log(`[sync:vendor] $ ${cmd} ${args.join(" ")}${cwd ? ` (in ${cwd})` : ""}`);
  if (DRY) return 0;
  const res = spawnSync(cmd, args, { stdio: "inherit", shell: process.platform === "win32", cwd });
  if (res.status !== 0) {
    console.error(`[sync:vendor] ${cmd} exited with status ${res.status}`);
    process.exit(res.status ?? 1);
  }
  return res.status;
}

console.log(DRY ? "[dry-run] simulating sync:vendor" : "[sync:vendor] starting");
log(`dist repo: ${DIST}`);
log(`fork path: ${forkPath}`);

// step 1/5: preflight
log("step 1/5: preflight (fork + vendor exist)");
if (!existsSync(join(forkPath, ".git"))) {
  console.error(`[sync:vendor] FATAL: fork not a git repo: ${forkPath}`);
  console.error("  pass --fork-path <path> or set FORK_PATH env");
  console.error("  (fork = github.com/Misakiwww/glua-intel-platform, private)");
  process.exit(1);
}
if (!existsSync(join(forkGitnexus, "package.json"))) {
  console.error(`[sync:vendor] FATAL: fork/gitnexus/package.json missing: ${forkGitnexus}`);
  console.error("  expected fork layout: <fork>/gitnexus/{package.json,src/}");
  process.exit(1);
}
if (!existsSync(join(VENDOR_DIST, "cli", "index.js"))) {
  console.error(`[sync:vendor] FATAL: vendor dist missing: ${VENDOR_DIST}`);
  console.error("  run `npm run add:gmod` first to bootstrap vendor/gitnexus-gmod/");
  process.exit(1);
}
log("fork + vendor OK");

// step 2/5: git pull fork
log("step 2/5: git pull fork");
run("git", ["pull", "--ff-only"], forkPath);

// step 3/5: build fork
log("step 3/5: npm run build (fork/gitnexus)");
run("npm", ["run", "build"], forkGitnexus);
if (!existsSync(join(forkDist, "cli", "index.js"))) {
  console.error(`[sync:vendor] FATAL: build did not produce dist/cli/index.js: ${forkDist}`);
  process.exit(1);
}

// step 4/5: rsync dist → vendor
log("step 4/5: rsync fork/dist -> vendor/gitnexus-gmod/dist");
const rsyncArgs = ["-a", "--delete", "--exclude", "node_modules", "--exclude", "src",
  forkDist + "/", VENDOR_DIST + "/"];
if (DRY) rsyncArgs.push("--dry-run");
run("rsync", rsyncArgs);

// step 5/5: refresh vendor runtime deps
log("step 5/5: npm install (vendor runtime deps)");
run("npm", ["install", "--no-audit", "--no-fund"], VENDOR);

// verify
if (!DRY) {
  const verify = spawnSync("node", [join(VENDOR_DIST, "cli", "index.js"), "--version"],
    { stdio: "pipe", shell: process.platform === "win32", cwd: VENDOR, encoding: "utf-8" });
  const ver = (verify.stdout || "").trim();
  if (ver) log(`vendor dist OK — ${ver}`);
  else console.error("[sync:vendor] vendor dist verification failed (check build)");
}

log("done");
console.log(`
==============================================================
vendor sync complete
==============================================================
fork:    ${forkPath}
updated: vendor/gitnexus-gmod/dist/

Next:
- commit the updated vendor: git add vendor/gitnexus-gmod && git commit
- re-run add:gmod in target projects to pick up new GMod phases
`);
