#!/usr/bin/env node
// init.mjs — interactive bootstrap for the gmod-vibe-coding skeleton.
//
// Flow:
//   1. prompt for project name + platforms (readline, defaults provided)
//   2. run `npx @mindfoldhq/trellis init --<platforms> -u <name>` (standard base)
//   3. overlay skeleton/ custom layer (repo customizations, GMod-stripped)
//   4. identity injection ({{repo.path}}, {{git.remote}}, {{project.name}})
//   5. print placeholder menu (GitNexus / GMod / MCP coming in ST2/ST3/ST5)
//
// Non-interactive: pass --name <n> [--platforms p1,p2] [--no-overlay] [--smoke].
// --smoke runs against a fresh temp dir and exits (no user prompts).

import { createInterface } from "node:readline/promises";
import { stdin as input, stdout as output } from "node:process";
import { execSync, spawnSync } from "node:child_process";
import {
  cpSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  rmSync,
  statSync,
  writeFileSync,
  mkdtempSync,
} from "node:fs";
import { join, resolve, dirname, relative } from "node:path";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const SKELETON = join(__dirname, "skeleton");
const TRELLIS_VERSION = "^0.6.9";

// ---------- arg parsing ----------
const args = process.argv.slice(2);
function flag(name) {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : null;
}
const SMOKE = args.includes("--smoke");
const NAME = flag("name");
const PLATFORMS_ARG = flag("platforms");
const NO_OVERLAY = args.includes("--no-overlay");
const FORCE = args.includes("--force");
const HELP = args.includes("--help") || args.includes("-h");

if (HELP) {
  console.log(`gmod-vibe-coding init — bootstrap the collaboration skeleton.

Usage:
  node init.mjs [options]

Options:
  --name <n>          project name (skips prompt)
  --platforms <a,b>   comma list of: claude,cursor,agents,codex (default: claude)
  --no-overlay        skip copying skeleton/ custom layer
  --force             overwrite existing files (default: skip existing — safe for overlaying existing projects)
  --smoke             run end-to-end in a temp dir and exit (no prompts)
  -h, --help          show this help

Interactive if --name is omitted. Platforms map to 'npx trellis init' flags.`);
  process.exit(0);
}

// ---------- helpers ----------
function ask(rl, q, def) {
  return rl.question(q).then((a) => (a.trim() === "" ? def : a.trim()));
}
const PLATFORM_CHOICES = ["claude", "cursor", "agents", "codex"];
function parsePlatforms(s) {
  return (s || "")
    .split(",")
    .map((x) => x.trim().toLowerCase())
    .filter((x) => x && PLATFORM_CHOICES.includes(x));
}
function gitRemote(cwd) {
  try {
    const out = execSync("git remote get-url origin", { cwd, stdio: ["ignore", "pipe", "ignore"] }).toString().trim();
    return out || "{{git.remote}}";
  } catch {
    return "{{git.remote}}";
  }
}
function walk(dir, acc = []) {
  for (const e of readdirSync(dir)) {
    const p = join(dir, e);
    const st = statSync(p);
    if (st.isDirectory()) {
      if (e === "node_modules" || e === ".git") continue;
      walk(p, acc);
    } else {
      acc.push(p);
    }
  }
  return acc;
}
function injectPlaceholders(root, vars) {
  if (!existsSync(root)) return 0;
  let touched = 0;
  for (const f of walk(root)) {
    let txt = readFileSync(f, "utf8");
    const orig = txt;
    for (const [k, v] of Object.entries(vars)) {
      txt = txt.split(k).join(v);
    }
    if (txt !== orig) {
      writeFileSync(f, txt);
      touched++;
    }
  }
  return touched;
}
function overlaySkeleton(destDir) {
  if (!existsSync(SKELETON)) {
    console.warn(`[init] skeleton/ not found at ${SKELETON} — skipping overlay.`);
    return 0;
  }
  console.log(`[init] overlay skeleton → ${destDir} (${FORCE ? "force overwrite" : "skip existing"})`);
  let count = 0;
  for (const entry of readdirSync(SKELETON)) {
    const src = join(SKELETON, entry);
    const dst = join(destDir, entry);
    if (statSync(src).isDirectory()) {
      // Copy the whole directory honoring the user's FORCE flag first.
      cpSync(src, dst, { recursive: true, force: FORCE });
      // Then force-override ONLY the fork gate subtree so the upstream
      // @mindfoldhq/trellis versions installed by runTrellisInit are always
      // replaced by the fork (task.py + common/{task_store,gates}.py:
      // G4 对账 / G8 查验 / 六节 PRD). Scoping the force to .trellis/scripts/
      // preserves any user customizations to .trellis/{config,spec,tasks}/.
      const forceSubdir = join(SKELETON, ".trellis", "scripts");
      if (entry === ".trellis" && existsSync(forceSubdir)) {
        cpSync(forceSubdir, join(dst, "scripts"), { recursive: true, force: true });
      }
    } else {
      mkdirSync(dirname(dst), { recursive: true });
      cpSync(src, dst, { force: FORCE });
    }
    count++;
  }
  return count;
}
function runTrellisInit(destDir, platforms, name) {
  const flags = platforms.map((p) => `--${p}`);
  const cmd = ["npx", "-y", `@mindfoldhq/trellis@${TRELLIS_VERSION}`, "init", ...flags, "-u", name, "-y"];
  console.log(`[init] running: ${cmd.join(" ")}`);
  const res = spawnSync(cmd[0], cmd.slice(1), { cwd: destDir, stdio: "inherit", shell: process.platform === "win32" });
  if (res.status !== 0) {
    throw new Error(`trellis init exited with status ${res.status}`);
  }
}
function placeholderMenu(name) {
  console.log(`
==============================================================
  gmod-vibe-coding skeleton installed: ${name}
==============================================================

Base skeleton (Trellis workflow + agents/skills/hooks) is ready.

Optional add-ons (separate sub-tasks, not yet implemented):

  [ST2] GitNexus   — code-intelligence vendoring        : coming in ST2
  [ST3] GMod profile — GMod agents/skills/spec/guardrails : coming in ST3
  [ST5] MCP servers — external MCP docs & wiring          : coming in ST5

Next:
  - cd into your project
  - run 'python .trellis/scripts/task.py create "first task"' to start
  - see docs/ for customization & maintenance
`);
}

// ---------- main ----------
async function main() {
  if (SMOKE) {
    return runSmoke();
  }

  let name = NAME;
  let platforms = parsePlatforms(PLATFORMS_ARG);

  if (!name || platforms.length === 0) {
    const rl = createInterface({ input, output });
    try {
      if (!name) name = await ask(rl, "Project name [my-project]: ", "my-project");
      if (platforms.length === 0) {
        const pStr = await ask(
          rl,
          `Platforms (comma list of ${PLATFORM_CHOICES.join("/")}) [claude]: `,
          "claude"
        );
        platforms = parsePlatforms(pStr);
        if (platforms.length === 0) platforms = ["claude"];
      }
    } finally {
      rl.close();
    }
  }

  const destDir = process.cwd();
  console.log(`[init] target: ${destDir}`);
  console.log(`[init] name=${name} platforms=${platforms.join(",")}`);

  runTrellisInit(destDir, platforms, name);

  if (!NO_OVERLAY) {
    const n = overlaySkeleton(destDir);
    console.log(`[init] overlaid ${n} skeleton entries (custom layer).`);
  }

  const remote = gitRemote(destDir);
  const vars = {
    "{{project.name}}": name,
    "{{repo.path}}": destDir.replace(/\\/g, "/"),
    "{{git.remote}}": remote,
  };
  const touched = injectPlaceholders(join(destDir, ".harness"), vars);
  if (touched > 0) console.log(`[init] injected placeholders into ${touched} .harness files.`);

  placeholderMenu(name);
}

// ---------- smoke ----------
function runSmoke() {
  const tmp = mkdtempSync(join(tmpdir(), "gvc-smoke-"));
  try {
    console.log(`[smoke] workspace: ${tmp}`);
    // init a git repo so trellis init + gitRemote work
    execSync("git init -b main", { cwd: tmp, stdio: "ignore" });
    execSync('git config user.email "smoke@local"', { cwd: tmp, stdio: "ignore" });
    execSync('git config user.name "smoke"', { cwd: tmp, stdio: "ignore" });
    const name = "smoke-project";
    const platforms = ["claude"];
    runTrellisInit(tmp, platforms, name);
    if (!NO_OVERLAY) {
      const n = overlaySkeleton(tmp);
      console.log(`[smoke] overlaid ${n} skeleton entries.`);
    }
    const vars = {
      "{{project.name}}": name,
      "{{repo.path}}": tmp.replace(/\\/g, "/"),
      "{{git.remote}}": "{{git.remote}}",
    };
    injectPlaceholders(join(tmp, ".harness"), vars);
    // structural spot-checks
    const checks = [
      [".trellis/scripts/task.py", "trellis task.py present"],
      [".trellis/scripts/common/task_store.py", "standard task_store present"],
      [".trellis/workflow.md", "workflow.md present"],
    ];
    let ok = true;
    for (const [rel, label] of checks) {
      const pass = existsSync(join(tmp, rel));
      console.log(`[smoke] ${pass ? "OK" : "FAIL"}  ${label} (${rel})`);
      if (!pass) ok = false;
    }
    console.log(`[smoke] ${ok ? "PASS" : "FAIL"}`);
    process.exit(ok ? 0 : 1);
  } finally {
    // leave tmp for inspection; caller can clean /tmp/gvc-smoke-*
    console.log(`[smoke] left workspace at ${tmp} for inspection.`);
  }
}

main().catch((err) => {
  console.error(`[init] error: ${err && err.stack ? err.stack : err}`);
  process.exit(1);
});
