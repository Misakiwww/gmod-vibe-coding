# GMod Guardrails (generic)

Hard constraints for GMod Lua development. Violating these breaks gamemode
load, networking, or cross-realm state. The single source of truth for the
G1 core-file list consumed by `gates.py` and `lua_contract_lint.py`.

---

## G1 — Core-file protection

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
gamemodes/<name>/gamemode/shared.lua
gamemodes/<name>/gamemode/init.lua
gamemodes/<name>/gamemode/cl_init.lua
gamemodes/<name>/gamemode/sv_hooks.lua
```

## G2 — Cross-file architecture traps

1. **Realm prefixes** — `sv_` (server), `cl_` (client), `sh_` (shared). Mixing
   server-only API (`player:SteamID()`, `sql.Query()`) into a `cl_` file fails
   silently or errors at runtime. LuaLS (L1a) catches most.
2. **Hook routing** — `hook.Add(event, id, fn)` is string-based and global. A
   typo in the event name silently never fires. Use GitNexus `gmod_routes(event)`
   to verify the event is both registered and received.
3. **Net channels** — every `net.Start(name)` needs a matching
   `util.AddNetworkString(name)` (server-side, at load). Unpaired nets are a
   common silent bug. GitNexus `gmod_routes` / `gmod_orphans("net")` find them.
4. **Timer system** — `timer.Simple` / `timer.Create` are engine timers. If your
   gamemode wraps them (e.g. a `GM:Timer` that pauses on round end), do not mix
   raw `timer.*` in gamemode code — it will not respect the wrapper.
5. **GMGlobals / networked globals** — engine `SetGlobal*` / `GetGlobal*` have a
   one-tick server→client sync lag. Custom NW systems vary — read the source.
6. **Meta-tables** — `Player`, `Entity`, `Weapon`, `Panel`. Adding a method via
   `FindMetaTable("Player").Foo = ...` is global; scope it to avoid collisions.
7. **`AddCSLuaFile` + `include`** — `AddCSLuaFile` makes the server send a file
   to clients; `include` runs it. A file `AddCSLuaFile`'d but never `include`'d
   on the client never executes (silent). `lua_contract_lint.py` W7 catches the
   common `shared.lua AddCSLuaFile(cl_init)` without a client include path.
8. **Observer modes / PlayerDeath** — setting `OBS_MODE_*` or calling
   `player:Spectate(...)` is overridden by the engine 3-5 seconds after death
   unless you hook `PlayerDeath` / `PlayerSpawn` correctly.

## G6 — Lua 5.1 compliance

GMod runs LuaJIT (Lua 5.1 + JIT). Forbidden:

- `goto` / `::label::` (LuaJIT supports, GMod sandbox forbids in some contexts).
- `<const>` / `<close>` attributes (Lua 5.4).
- Bitwise `~`, `>>`, `<<` operators (use `bit.*` library).
- Integer division `//` (Lua 5.4).

LuaLS (`runtime.version: LuaJIT`) flags most. `lua_contract_lint.py` W3 warns
on `goto`.

## G7 — Implement-agent change discipline

The implement agent executes the `implement.md` change-list item-by-item. It
must not:

- Edit files outside the change-list (including "drive-by" fixes — report them,
  do not fix).
- Refactor, rename, move code, adjust formatting, or add/remove comments
  unrelated to a list item.
- Substitute a placeholder/simplified implementation for a listed approach
  ("TODO", "ship it, fix later" = violation).
- Skip a hard part and do an easier one — if blocked, stop and report.
- Run `git commit` — the main session commits.

## G8 — Review evidence

Complex tasks require `review.md` with a `VERDICT: APPROVE` line (after
convergence). `gates.py` `check_artifacts` enforces this for tasks whose
change-list touches G1 core files or exceeds the complexity threshold.

## G9 — Validation commands

If any `.lua` changed:

```bash
python tools/lua_contract_lint.py <changed .lua files>
luajit -e "assert(loadfile('<file>'))"   # per file; NEVER luajit -b/-bl (overwrites source)
```

If no Lua changed: state "no Lua changes, lint skipped".

Implement agent must paste raw output in its report.
