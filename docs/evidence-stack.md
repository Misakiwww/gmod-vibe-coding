# Evidence Research Stack

Optional enhancement layer for `gmod-evidence-research`. Three open-source
tools compose a professional **evidence → decision → knowledge** pipeline.
None are required — the dist `gmod-evidence-research` SKILL is generic and
works standalone.

## The three tools

| Tool | Role | Install | Source |
|------|------|---------|--------|
| **gmod-explore** | Local grounding (code / wiki / specs) | `npm run add:gmod` (ST3) | vendored profile |
| **smart-search** | External multi-provider web research | `npm run add:smart-search` (ST5) | npm `@konbakuyomu/smart-search` |
| **assay** | Evidence → decision → knowledge workbench | `npm run add:assay` (ST5) | git clone `X-T-E-R/assay` |

## Relationship

```
gmod-explore (local)  --unknowns-->  gmod-evidence-research
                                     ├── step 2 fetch      ← smart-search (enhancement)
                                     ├── step 3 experiment (local, in-game)
                                     ├── step 4 decision   ← assay (enhancement)
                                     └── step 5 constraint mapping
```

The dist `gmod-evidence-research` SKILL is **generic** (web / wiki /
luttje-glua-api-snippets / forums). It works standalone. smart-search + assay
are **optional enhancements** that strengthen steps 2 + 4; they are NOT hard
dependencies — the SKILL never imports or requires them.

## Install (optional)

```bash
npm run add:smart-search    # CLI + skill overlay + setup guide
npm run add:assay           # git clone + build + skill overlay + init guide
```

Both scripts support `--dry-run` to preview without side effects.

## How they enhance gmod-evidence

### step 2 — Fetch external evidence  →  smart-search

- `smart-search search "GLua timer.Create realm"` — multi-provider depth
  (xAI / OpenAI / Exa / Context7 / Zhipu / Tavily / Firecrawl)
- `smart-search deep "<question>"` — Deep Research planner (multi-step)
- `smart-search fetch <url>` — clean markdown extraction
- Prefer over manual `WebFetch` for breadth + provider routing + dedup.

### step 4 — Assay decision  →  assay

- `assay source add <evidence>` — ingest cited sources
- `assay analysis create` — structure confidence (HIGH / MED / LOW) per claim
- `assay adr` — record architecture decisions persistently
- `assay knowledge` — persist reusable findings across tasks / sessions

## Multi-platform skill sync

`add:smart-search` + `add:assay` overlay `.claude/skills/` (baseline, matching
`add:gitnexus` / `add:gmod`) **and** `.agents/skills/` (the shared layer that
Codex / Gemini CLI / Pi / Kimi Code read — see platform-map.md "Shared
`.agents/skills/`"). Both destinations are written automatically; for any other
editor that reads `.agents/skills/`, no manual copy is needed.

```bash
# what the add:* scripts already do (no manual action required):
#   .claude/skills/smart-search-cli/   (Claude Code baseline)
#   .agents/skills/smart-search-cli/   (shared — Codex/Gemini CLI/Pi/Kimi Code)
#   .claude/skills/assay-builder/      (likewise)
#   .agents/skills/assay-builder/      (likewise)
#
# example: sync to an editor with its OWN skill dir (e.g. Cursor, Kiro)
cp -r .claude/skills/smart-search-cli   .cursor/skills/
cp -r .claude/skills/assay-builder      .kiro/skills/
```

See `.claude/skills/trellis-meta/references/platform-files/platform-map.md`
for the full platform → skill-directory matrix (decision rule 2: synchronise
platform by platform; do not assume every editor reads `.agents/skills/`).

## Platform hook parity

The dist also ships Trellis lifecycle hooks for both Claude Code and Codex
(SessionStart / UserPromptSubmit / SubagentStart / Stop / PreToolUse), plus a
`gitnexus_guard` PreToolUse hook on both platforms. See
[installation.md § Platform parity](installation.md#platform-parity-claude-code--codex-hooks)
for the event mapping and the `ALLOW_GREP` escape hatch.

## Without smart-search / assay

The dist `gmod-evidence-research` SKILL works fine with generic web fetch
(`WebFetch` / wiki.facepunch.com / luttje/glua-api-snippets). smart-search +
assay are a quality-of-life upgrade for teams that want deeper search and
persistent decision/knowledge tracking — not a requirement.

## License notes

- smart-search: MIT — `konbakuyomu/smartsearch`
- assay: MIT — `X-T-E-R/assay`
- Both are independent upstream projects; this dist only wires the install +
  skill overlay. Upgrade by re-running the add script (smart-search) or
  deleting `vendor/assay/` and re-running (assay).
