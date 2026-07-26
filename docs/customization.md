# Customization

The skeleton ships generic. To make it project-specific, fill in these
project-local contracts. None of these require editing the skeleton itself —
they are additive.

## 1. Project guardrails guide

The agents, commands, and specs reference a **project guardrails guide**
(G1-G11 sections: core-files protection, cross-file traps, evidence rules,
diff reconciliation, review checklists, deletion audit, debug flow evidence,
anti-bloat). The skeleton leaves this as a placeholder — create your own at
`.trellis/spec/guides/<your-guardrails>.md` and update cross-references, or
wait for a profile add-on (ST3) that fills a domain-specific one.

## 2. G1 core-files list

`.trellis/scripts/common/gates.py` ships with an empty `G1_CORE_FILES`:

```python
# G1 core-files list — filled by gmod profile (ST3). Empty = no project-critical
# file gating until a profile populates it.
G1_CORE_FILES = ()
```

Populate with your project's critical files (the ones that should be
default-deny for edits unless declared in `implement.md`):

```python
G1_CORE_FILES = (
    "src/core/engine.py",
    "src/core/config.py",
    ...
)
```

## 3. Project contract lint

The check/implement agents reference a "project contract lint" (E/W severity
gate). Provide one under `tools/` (e.g. `tools/<your>_contract_lint.py`) and
register it in pre-commit + the check agent's "项目契约 lint 门禁" section.

## 4. Behavior verification layer

`.codex/agents/trellis-check.toml` has a placeholder "行为层门禁" section.
If your project has a behavior simulator / contract runner, wire it there.

## 5. Canonical skill source

`.harness/shared/skills/` is the canonical source for multi-platform skill
mirrors. Add new skills here, then run `tools/harness_sync.py` to mirror to
`.claude/`, `.agents/`, `.codex/`.

## 6. Agents

Add custom agents under `.claude/agents/` (and mirror to `.codex/agents/`).
The 4 GMod-specific agents (feature-author, debug-investigator, gmod-explore,
server-sync-operator) are intentionally absent — add domain equivalents as
needed.

## 7. Identity contracts

`.harness/shared/*.json` are populated with `{{project.name}}` /
`{{repo.path}}` / `{{git.remote}}` placeholders, injected by `init.mjs`.
Re-run `node init.mjs` after changing project name or remote.

## 8. Specs

`.trellis/spec/guides/` and `.trellis/spec/tools/` contain generic contracts.
Add project-specific spec layers (e.g. `backend/`, `frontend/`) — these are
read by `get_context.py` and injected into task context.
