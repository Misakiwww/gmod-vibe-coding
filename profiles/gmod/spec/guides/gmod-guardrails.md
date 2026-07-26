# GMod Guardrails

Hard constraints for GMod Lua development. Violating these breaks gamemode
load, networking, cross-realm state, or code-review discipline. The single
source of truth for the G1 core-file list consumed by `gates.py` and
`lua_contract_lint.py`.

> This page is the **only full-text definition** of: the core-file protection
> list, cross-file architecture traps, evidence-before-conclusion, change
> budget and diff reconciliation, UI single-source, Lua 5.1 constraints,
> implement-agent change discipline, adversarial review checklist, deletion
> audit, and debug execution-flow evidence. Other files (`workflow.md`,
> agents, skills) **reference section numbers (G1-G11) only** — change here,
> it propagates globally.

---

## Applicability tags

Every rule and checklist item below carries a tag so `grep` can decide whether
it applies to a given task.

| Tag | Meaning | Cost of misreading |
|---|---|---|
| `[G]` | **GMod-wide** — applies to every gamemode and addon | Misread as gamemode-only → addon skips it, runtime crash |
| `[P]` | **Project-specific** — applies only when the project uses the named framework/mechanism; skip if the project has no such system | Misread as universal → friction on projects without it |
| `[R]` | **Recommended** — not mandatory, follow existing convention | Misread as mandatory → blocked review |

**Routing:**

- Addon-only task (changes confined to `addons/<name>/`) → skip `[P]` items
  whose mechanism the addon does not use; pass all `[G]`/`[R]` items.
- Gamemode task (changes under `gamemodes/<name>/`) → pass everything whose
  mechanisms apply.
- Cross-domain task (addon touches gamemode files) → **escalate to a gamemode
  task, run the full set** (strictest wins).

---

## G1 — Core-file protection `[G]`

The gamemode bootstrap files are load-critical. Editing them without a declared
touch breaks the entire gamemode load chain. The protected list lives in
`gates-g1.txt` (filled by this profile) and is enforced by:

- `gates.py` — reconcile/complete blocks undeclared core-file edits.
- `lua_contract_lint.py` E4 — staged core-file touch is an error unless
  `GMOD_ALLOW_CORE=1` (downgrades to W6 warning + declares the touch in
  `implement.md`).

**Default protected files** (standard GMod gamemode layout — edit `gates-g1.txt`
to match your project):

```
gamemodes/<name>/gamemode/shared.lua    — global constants, teams, round state
gamemodes/<name>/gamemode/init.lua      — server load entry
gamemodes/<name>/gamemode/cl_init.lua   — client load entry
gamemodes/<name>/gamemode/sv_hooks.lua  — main event hub
gamemodes/<name>/gamemode/sv_logic.lua  — timer system, round state machine
gamemodes/<name>/gamemode/sv_util.lua   — net channels, global sync
gamemodes/<name>/gamemode/sh_net.lua    — net channel declarations
gamemodes/<name>/gamemode/weapons.lua   — weapon swap map (if applicable)
```

**Exception:** adding a new file to the load chain allows appending exactly one
`include` / `AddCSLuaFile` line in `init.lua` / `cl_init.lua` — the only
routine operation on protected files, still must be declared in the touch
declaration.

---

## G2 — Cross-file architecture traps (10 items) `[G]`/`[P]`

Ten recurring traps. Tag per row: `[G]` GMod-wide (engine/Lua language),
`[P]` project-specific (only when the project uses the named mechanism).

| # | Tag | Trap | Correct practice |
|---|---|---|---|
| 1 | `[P]` | Raw `hook.Add` inside a sub-gametype/mode | If your gamemode routes sub-type hooks through a wrapper (e.g. a `GM.HookGamemode`-style dispatcher), route every sub-type hook through it — raw `hook.Add` leaks across sub-types |
| 2 | `[P]` | Raw `timer.*` mixed with a gamemode timer wrapper | If the gamemode wraps timers (e.g. `GM:Timer` / `GM:TimerSimple` that pause on round end), never call engine `timer.Create`/`timer.Simple` in gamemode code — it will not respect the wrapper and survives across rounds |
| 3 | `[P]` | New global-sync key not reserved | If the project uses a `ClearGlobals`-on-round-start mechanism (engine `SetGlobal*`/`GetGlobal*` or a custom GMGlobals table), any new key must be reserved (e.g. `ReserveGlobal`) or it is wiped on round start; also note one-tick server→client sync lag — the client reads the stale value on the same tick a set happens |
| 4 | `[P]` | Cross-respawn data stored on a spawn-cleared slot | `GMVars` / `SetGM*`/`GetGM*` are cleared in `PlayerSpawn` — cross-respawn data must use a different store (`SetNW*`, a side table, file/sql) |
| 5 | `[P]` | Setting `OBS_MODE_*` without accounting for the death timer | The engine sets `Spectate`/`OBS_MODE_*` 3-5 seconds after `PlayerDeath`; if you touch observer mode you must hook `PlayerDeath`/`PlayerSpawn` or a later one-shot timer will override your result |
| 6 | `[G]` | Lua 5.2+ syntax | GMod runs LuaJIT (Lua 5.1 + JIT): no `goto`/`::label::` (sandbox-dependent), no `<const>`/`<close>`, no bitwise `~`/`>>`/`<<` (use `bit.*`), no `//` integer division. See G6 |
| 7 | `[G]` | New file not wired into the load chain | Server file → `include` in `init.lua`; client/shared file → `AddCSLuaFile` (server) **and** `include` on the receiving realm. `AddCSLuaFile`'d but never `include`'d = silent no-op (`lua_contract_lint.py` W7 catches the common `shared.lua AddCSLuaFile(cl_init)` without a client include path) |
| 8 | `[G]` | Net message triplet incomplete | `util.AddNetworkString(name)` (server, at load) + `net.Start(name)` + `net.Receive(name)` must all exist. Unpaired nets are a common silent bug — GitNexus `gmod_routes(event)` / `gmod_orphans("net")` find them |
| 9 | `[G]` | Raw global `GM` at runtime | `GM` is valid only during file load; at runtime it is `nil`. Runtime code must use `GAMEMODE`. (Historical example: a gangwar `GM.SpecDays` access crashed mid-`InitGamemode` because it read `GM` at runtime.) |
| 10 | `[P]` | Sub-type entrypoint signature mismatch | If the gamemode defines a sub-type entrypoint (e.g. an `InitGamemode(self, params)`-style hook), match its exact signature and call convention; a wrong arity aborts gamemode init |

**Tag tally:** 5× `[G]` (rows 6/7/8/9 and the engine half of 5) + 5× `[P]`
(rows 1/2/3/4/10, conditional on the project using the named mechanism).

---

## G3 — Evidence before conclusion `[G]`

Every claim in a review, root-cause, or removal justification must be backed by
mechanical evidence (`grep` output, GitNexus query result, `srcds` log,
probe output), not "I confirmed it." A self-attestation without a greppable
artifact is treated as no evidence.

**Required shelf-check (before adding anything new):**

- Project UI component library (if any) — reuse before creating a new widget.
- Project localization system (if any) — route user-visible strings through it.
- Existing net channels (if the project centralizes them, e.g. a `sh_net.lua`)
  — reuse before declaring a new one.
- Gamemode timer wrapper (if any, G2-2) — use it, not raw `timer.*`.
- Existing hooks and util functions — grep before reinventing.

**If no such system exists in the project**, the "if any" clauses are skipped —
note the absence in the task record so a later-added system can be wired in.

---

## G4 — Change budget and diff reconciliation `[G]`

- **Bug fix:** fixed budget ≤3 files / ≤40 lines diff. Exceeding is not
  forbidden — it requires stopping and explaining why a small fix is
  impossible.
- **Feature:** self-reported — `implement.md` declares N files / ~M lines;
  actual exceeding the self-report by 50% → stop and explain, never silently
  continue.
- **Reconciliation protocol** (main session runs mechanically, zero judgment):

  1. Record baseline **to disk** before implementing: write the outputs of
     `git rev-parse HEAD` and `git status --porcelain` into
     `{TASK_DIR}/baseline.txt` (recoverable across sessions; conversations get
     compacted, files do not). Pre-existing dirty files are excluded against
     this baseline.
  2. After implementing, `git diff --name-only <baseline from baseline.txt>`
     must match the `implement.md` change-list **file-by-file**.
  3. Extra files → unconditionally `git checkout` to revert (no matter how
     beneficial they look) and record; missing files → the implementer explains
     which item was not done and why.
  4. Reconciliation not passed → no next phase.

- **Multi-task attribution** (single workspace, multiple tasks in parallel):
  the reconcile/sentinel's "off-list" (extra) result is a three-way split, not
  a binary all-current-task drift:

  - **extra_self** (unowned = real drift): not in current task's declared list
    and not in any in_progress/review/completed active task's declared list →
    hard block, exit 1.
  - **extra_other** (parallel task work): belongs to another active task's
    declared list → soft notice, no block.
  - **tasks_no_impl** (missing change-list): an in_progress/review/completed
    active task has no `implement.md` or no "change-list" section → soft
    notice; its changes count as extra_self.

  Single-task serial behavior is unchanged (extra_other is always empty,
  actual equals declared).

- **Bugfix default parent:** when creating a bugfix task, if the source
  feature task is identifiable, default `--parent <source>`; only create a
  top-level task if the source is unknown. Value: archive integrity + progress
  aggregation + audit closure.

---

## G5 — UI single source `[R]`

> `[R]` recommended (not mandatory) — new/rewritten UI should go through the
> project's shared UI library; an addon's standalone panel reuses it for
> consistency, but existing bespoke panels are exempt (see below).

If the project has a shared UI component library + a single scaling source
(e.g. a global `Scale` factor that reacts to screen size), all new/rewritten UI must
use it. Bespoke panels, hardcoded sizes, and custom theme colors = review not
passed. Dark default GitHub theme, light Material — unless the project's
theme files say otherwise.

**Applicability:** new/rewritten UI must use the shared library; existing theme
files and existing bespoke panels are exempt (when only fixing a bug, migration
is not forced); a bulk migration of existing panels must be its own task.

**If the project has no shared UI library**, this rule is N/A — note it in the
task record.

---

## G6 — Lua 5.1 compliance and file conventions `[G]`

- **Lua 5.1 / LuaJIT:** forbidden — `goto`/`::label::`, `<const>`/`<close>`,
  bitwise `~`/`>>`/`<<` (use `bit.*`), integer division `//`. LuaLS
  (`runtime.version: LuaJIT`) flags most; `lua_contract_lint.py` W3 warns on
  `goto`.
- **Realm prefixes:** `sv_` (server) / `cl_` (client) / `sh_` (shared). A new
  server file goes into `init.lua`'s include chain; a client/shared file needs
  `AddCSLuaFile` (and an `include` on the receiving realm, G2-7).
- **User-visible text:** route through the project's localization system (if
  any), keeping `en`/`zh` (or the project's locales) in sync. If the project
  has no localization system, note it and keep strings in one place rather
  than scattering literals.

---

## G7 — Implement-agent change discipline `[G]`

```
Strictly execute implement.md's "change-list" item-by-item. Forbidden:
- Editing any file outside the list (including "drive-by" fixes for other
  issues you notice — report them, do not fix).
- Refactoring, renaming, moving code, adjusting formatting, or adding/removing
  comments unrelated to a list item.
- Substituting a placeholder/simplified implementation for a listed approach
  ("TODO", "ship it, fix later" = violation).
- Skipping a hard part and doing an easier one — if blocked, stop and report
  the gap, do not improvise.
No git commit — the main session commits.
```

---

## G8 — Adversarial review checklist `[G]`

Complex tasks require a `review.md` with a `VERDICT: APPROVE` line (after
convergence). `gates.py` `check_artifacts` enforces this for tasks whose
change-list touches G1 core files or exceeds the complexity threshold. The
checklist below is the adversarial review content.

**Complexity triage (mechanical):** >3 files / new net message / cross
sub-gametype / new entity or SWEP / touches G1 list → complex; run the full
checklist. Bug-fix tasks skip B2/C6 (single goal); feature tasks run
everything.

**A Template completeness (mechanical check; section names are canonical,
every in-repo reference must match verbatim — `grep` verifiable):**

- A1 implement.md has the canonical sections (change-list, touch declaration,
  validation commands, rollback points). Missing a section = REVISE.
- A1-debug debug tasks additionally have an implement.md "root-cause evidence"
  section: suspected root-cause `file:line` + execution-flow evidence
  (instrumentation/`srcds` log) + candidate exclusion + impact surface.
- A2 design.md present and references prd acceptance criteria?
- A3 complexity triage correct? Mechanical standard above; a hit = complex.

**B Requirement fit:**

- B1 Every prd acceptance criterion has a corresponding change in the
  change-list? Not found = design incomplete.
- B2 The change-list contains something prd did not ask for? Cross-check the
  "non-goals" section; a hit = scope creep.
- B3 All user-visible text routed through the localization system? (G6)
- B4 Net messages / hooks / timers wired completely (G2-2/7/8)?

**C Cutting corners / over-engineering (key veto targets):**

- C1 Touched a G1 file? Read the code to verify the touch-declaration reason —
  do not accept self-attestation.
- C2 UI routed through the shared UI library + scale source? (G5)
- C3 Reimplemented an existing capability? Verify the "new build" conclusion in
  the inventory with your own `grep`; reuse possible but new-written = REVISE.
- C4 Unrelated refactor / rename / formatting / comment deletion?
- C5 Budget and change-list self-consistent? (List 5 files but budget says 2 =
  under-report.)
- C6 Over-engineered? (Introducing a new abstraction layer / global system /
  config mechanism for a single feature when the existing one suffices.)
- C7 High-frequency path (Think/HUDPaint/per-tick net) has a throttle reason
  for its mechanism choice? No reason = REVISE.

**D GMod cross-file traps** — walk G2's ten items one by one.

**E Deletion and debug discipline:**

- E1 Every deleted/bypassed guard (`if` check) or state write (`xxx[k] = v`)
  in the diff carries the reader list required by G9?
- E2 A debug/fix task's declared root cause carries the execution-flow evidence
  required by G10?
- E3 Changed `.lua` files pass `python tools/lua_contract_lint.py <files>`?
  (E-level zero tolerance.)

**Verdict scope:** bug-fix tasks skip B2/C6; feature tasks run the full set.

---

## G9 — Deletion audit (state writes and guards) `[G]`

**No silent deletion:** any plan that deletes or bypasses an existing guard
(an `if` check) or a state write (`tbl[key] = v`, `SetGM*`, `SetNW*`,
`SetGlobal*`) must satisfy:

1. Attach the **complete hit list** of `grep -rn "<identifier>"` (command +
   result, G3 evidence rule).
2. For each read site, explain item-by-item "why it is unaffected after
   deletion."
3. Write the justification into `implement.md`'s "non-destructive argument"
   section; review (G8-E1) verifies each item.

When the implement agent (a weaker model) hits a guard in its way, its **only
legal action is to stop and report** (G7) — it must not decide on the spot to
delete.

**Background example (labeled):** a historical commit deleted every write to a
`RevivedPlayers`-style marker table (17 references / 4 consumer branches
unchecked) → beacon-anchor pollution + ammo-restore failure. Treat this as an
illustrative example; in a generic project, substitute the project's own
state-write identifier and run the same audit.

---

## G10 — Debug execution-flow evidence `[G]`

Before declaring a root cause you must show **execution-flow evidence** — proof
that the code actually ran to the suspected location:

1. Instrumentation (`print`/`MsgN`/`ErrorNoHaltWithStack` at the suspected
   `file:line`) or a `srcds` server-console stack trace that shows the code
   path was reached.
2. "Reverting X fixed it" **is not root-cause evidence** (correlation ≠
   causation; X may never have executed — a historical `SetTeam` misjudgment:
   the line convicted in commit `1e1b7a4` sat after a nil-call abort point and
   never ran).
3. One hypothesis per round, one change per round; before changing, write down
   "if the hypothesis holds, I should observe ___."
4. **Stop-loss line:** 2 failed rounds of fixes on the same issue → stop
   iterating, produce an "excluded hypotheses + collected evidence" list for
   the user, or hand off to a break-loop agent.
5. For "no reaction" symptoms, check the `srcds` server console before
   concluding (a runtime error in a command handler is completely silent to
   the client).

Historical examples (SetTeam misjudgment, gangwar `GM.SpecDays`) are labeled as
illustrative; apply the same evidence standard to the project's own symbols.

---

## G11 — Workflow anti-bloat (meta rule) `[G]`

Any batch that wants to add a new item to the G8 checklist, breadcrumbs, or an
agent template must first answer "can this be pushed down to a script gate or
a spec reference?" — if it can be pushed down, it does not enter the checklist.

G8 item count, breadcrumb char count (≤700), and single-dispatch instruction
count (≤7) are monitored budgets; a new addition must declare its budget
impact in the task's design.

This section's reader is "the person changing the workflow," not the per-task
reviewer, so it stands alone and does not enter the G8 checklist.

---

## Validation commands

If any `.lua` changed:

```bash
python tools/lua_contract_lint.py <changed .lua files>
luajit -e "assert(loadfile('<file>'))"   # per file; NEVER luajit -b/-bl (overwrites source)
```

If no Lua changed: state "no Lua changes, lint skipped".

The implement agent must paste raw output in its report.
