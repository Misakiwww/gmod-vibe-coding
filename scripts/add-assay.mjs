#!/usr/bin/env node
// add-assay.mjs — install assay CLI + overlay skill + init guide.
//
// assay is a CLI workbench (evidence -> decision -> knowledge), open-source
// (github.com/X-T-E-R/assay, MIT). It is an OPTIONAL enhancement for
// gmod-evidence-research; the dist gmod-evidence SKILL stays generic and
// works without it.
//
// This script:
//   1. preflight: Node >=18 + pnpm present
//   2. git clone --depth 1 X-T-E-R/assay -> vendor/assay/ (idempotent)
//   3. install: prefer scripts/install.mjs, fallback pnpm install + build + npm link
//   4. verify assay --version
//   5. copy skills/assay-builder -> .claude/skills/
//   6. guide assay init (archetype + mode)
//
// Usage:
//   npm run add:assay               # install
//   npm run add:assay -- --dry-run  # simulate without changing anything
//
// vendor/assay/ is a clone (gitignored — see .gitignore). Multi-platform:
// this script overlays .claude/skills/ (baseline). Copy to .cursor/.agents/
// .codex skills/ manually for other editors (docs/evidence-stack.md).

import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, copyFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";

const argv = process.argv.slice(2);
const DRY = argv.includes("--dry-run");

const TARGET = process.cwd();
const VENDOR_ASSAY = join(TARGET, "vendor", "assay");
// Skill overlay destinations: .claude/skills/ (Claude Code baseline) +
// .agents/skills/ (shared layer — Codex / Gemini CLI / Pi / Kimi Code; see
// platform-map.md "Shared .agents/skills/"). copyTree is idempotent
// (force-overwrites per file), so re-runs are safe.
const SKILL_DSTS = [
  join(TARGET, ".claude", "skills", "assay-builder"),
  join(TARGET, ".agents", "skills", "assay-builder"),
];
const ASSAY_REPO = "https://github.com/X-T-E-R/assay.git";

function log(msg) { console.log(`[add:assay] ${msg}`); }
function dry(msg) { if (DRY) console.log(`[dry-run] would: ${msg}`); }

function run(cmd, args, cwd) {
  console.log(`[add:assay] $ ${cmd} ${args.join(" ")}${cwd ? ` (in ${cwd})` : ""}`);
  if (DRY) return 0;
  const res = spawnSync(cmd, args, {
    stdio: "inherit",
    shell: process.platform === "win32",
    cwd,
  });
  if (res.status !== 0) {
    console.error(`[add:assay] ${cmd} exited with status ${res.status}`);
    process.exit(res.status ?? 1);
  }
  return res.status;
}

function capture(cmd, args) {
  const res = spawnSync(cmd, args, {
    stdio: "pipe",
    shell: process.platform === "win32",
    encoding: "utf-8",
  });
  return (res.stdout || "").trim();
}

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

console.log(DRY ? "[dry-run] simulating add:assay" : "[add:assay] starting");
log(`target project: ${TARGET}`);

// ---- step 1/6: preflight ----
log("step 1/6: preflight (Node >=18 + pnpm)");
const nodeVer = DRY ? "v20.0.0 (dry)" : capture("node", ["--version"]);
const nodeMajor = parseInt((nodeVer.match(/^v(\d+)/) || [])[1] || "0", 10);
if (nodeMajor < 18) {
  console.error(`[add:assay] Node ${nodeVer || "unknown"} — assay requires Node >=18.`);
  if (!DRY) process.exit(1);
}
const pnpmVer = DRY ? "9.0.0 (dry)" : capture("pnpm", ["--version"]);
if (!pnpmVer) {
  console.error("[add:assay] pnpm not found. Install it first: npm install -g pnpm");
  if (!DRY) process.exit(1);
}
log(`Node ${nodeVer}, pnpm ${pnpmVer} OK`);

// ---- step 2/6: git clone (idempotent) ----
log("step 2/6: git clone X-T-E-R/assay -> vendor/assay/");
if (existsSync(join(VENDOR_ASSAY, "package.json"))) {
  log("vendor/assay/ already exists — skipping clone (delete it to re-clone)");
} else {
  if (!existsSync(join(TARGET, "vendor"))) {
    if (DRY) dry("mkdir -p vendor");
    else mkdirSync(join(TARGET, "vendor"), { recursive: true });
  }
  run("git", ["clone", "--depth", "1", ASSAY_REPO, VENDOR_ASSAY]);
}

// ---- step 3/6: install (prefer scripts/install.mjs, fallback manual) ----
log("step 3/6: install assay (scripts/install.mjs preferred, fallback pnpm)");
const installScript = join(VENDOR_ASSAY, "scripts", "install.mjs");
let installed = false;
if (existsSync(installScript)) {
  log("found scripts/install.mjs — running it");
  const res = spawnSync("node", [installScript], {
    stdio: "inherit",
    shell: process.platform === "win32",
    cwd: VENDOR_ASSAY,
  });
  if (!DRY && res.status === 0) installed = true;
  else if (!DRY) log("install.mjs failed — falling back to manual pnpm build");
} else {
  log("no scripts/install.mjs — using manual pnpm build");
}
if (!installed && !DRY) {
  run("pnpm", ["install"], VENDOR_ASSAY);
  run("pnpm", ["build"], VENDOR_ASSAY);
  const cliPkg = join(VENDOR_ASSAY, "packages", "assay-cli");
  if (existsSync(cliPkg)) {
    run("npm", ["link"], cliPkg);
  } else {
    log("packages/assay-cli not found — skipping npm link");
    log("  invoke assay via: node vendor/assay/packages/assay-cli/dist/index.js");
  }
}

// ---- step 4/6: verify CLI ----
log("step 4/6: verify assay CLI");
const ver = DRY ? "0.0.0 (dry)" : capture("assay", ["--version"]);
if (!ver) {
  console.error("[add:assay] assay not on PATH after install.");
  console.error("  if npm link did not land, run via:");
  console.error("    node vendor/assay/packages/assay-cli/dist/index.js <command>");
  if (!DRY) {
    console.error("  (continuing — skill overlay is independent of CLI PATH)");
  }
} else {
  log(`assay OK — ${ver}`);
}

// ---- step 5/6: copy skill ----
log("step 5/6: copy skills/assay-builder -> .claude/skills/ + .agents/skills/");
const skillSrc = join(VENDOR_ASSAY, "skills", "assay-builder");
if (!existsSync(skillSrc)) {
  console.error(`[add:assay] skill source not found: ${skillSrc}`);
  console.error("  the assay repo may have reorganised skills/. Inspect vendor/assay/skills/.");
  if (!DRY) process.exit(1);
} else {
  for (const dst of SKILL_DSTS) {
    const n = copyTree(skillSrc, dst);
    log(`copied ${n} file(s) -> ${relative(TARGET, dst) || dst}`);
  }
}

// ---- step 6/6: guide ----
log("step 6/6: done");
console.log(`
==============================================================
assay installed
==============================================================

What you got:
- assay CLI (X-T-E-R/assay) cloned -> vendor/assay/ (gitignored).
- CLI linked globally via npm link (or invoke dist/index.js directly).
- skill .claude/skills/assay-builder/ (Claude Code baseline).
  Multi-platform: copy to .cursor/skills/ .agents/skills/ .codex/skills/
  manually for other editors (see docs/evidence-stack.md).

Next steps:

1. Initialise a workspace (pick an archetype + mode):
     assay init
   archetypes: study | solve | science | evaluation | explore | library
   modes:      standalone | overlay (overlay attaches to your repo, .assay/)

2. Attach to an existing repo (overlay mode):
     assay attach        # creates .assay/ in cwd

3. Verify:
     assay check         # validate workspace state

4. Pair with gmod-evidence-research:
   step 4 "Assay decision" — use assay to structure confidence (HIGH/MED/LOW),
   record ADRs (assay adr), and persist reusable knowledge (assay knowledge).
   The gmod-evidence SKILL stays generic; assay is an enhancement layer.

Update assay later: delete vendor/assay/ and re-run \`npm run add:assay\`.
`);
