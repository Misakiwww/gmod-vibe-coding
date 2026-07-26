# Maintenance

## Trellis updates

The skeleton tracks `@mindfoldhq/trellis@^0.6.9`. To consume a new upstream
release:

1. Bump `dependencies.@mindfoldhq/trellis` in `package.json`.
2. `npm install`.
3. Run `node init.mjs --smoke` to verify the standard base still generates
   cleanly.
4. Review `skeleton/` overlays for drift against the new standard templates
   (`trellis update` may report divergences via `.harness/shared/local-forks.json`).

## Fork-divergence governance

`.harness/shared/local-forks.json` records intentional divergences from
upstream templates. The `tools/trellis_workspace/` toolchain
(checkpoint / commit_coordinator / git_guard / harness_safety / ...) governs
three-way fork classification, protected materialization, and receipt-gated
convergence. See `.trellis/spec/tools/` for the contracts.

## Multi-platform sync

Canonical skill source = `.harness/shared/skills/`. After editing a skill
there:

```bash
python tools/harness_sync.py    # mirrors to .claude/.agents/.codex
```

`.codex` overlay specifics are handled within `harness_sync.py` (the legacy jailbreak-specific overlay + dedicated sync tool were removed; dist targets Claude Code + Codex).

## Health checks

```bash
python tools/harness_health.py          # full health report
python tools/branch-doctor.py           # branch hygiene (read-only)
python tools/claude_harness_audit.py    # harness audit
```

## Health policy

`.trellis/spec/guides/harness-governance.md` defines the CLI signature
contract (exit 0/1/2), Finding data structure (`fix_category` four tiers),
report schema, safe-fix allowlist, and 7 executable rules.

## Regenerating the skeleton

If you edit files under `skeleton/`, the custom layer is applied verbatim on
top of `trellis init` output — files in `skeleton/` overwrite their standard
counterparts. Keep `skeleton/` minimal (only customizations) so upstream
updates flow through for files you haven't customized.

## GMod residue lint

Verify the skeleton stays generic (no GMod/JGD literals leak in):

```bash
grep -rE "gmod-guardrails|G1 名单|G1 核心文件|gamemode|SetGM|GetGM|jailbreak-main|Phase 2.5|新实体 SWEP|HookGamemode|sv_hooks|lua-cfg-edge-types|treesitter-lua|gmod-taint|jb_feedback|lua-contract-lint|gmod-evidence-research|gmod-branch-extract" skeleton/ | grep -v "# filled by\|{{repo.path}}\|coming in ST"
```

Should return nothing (exit 1). Placeholder comments and `{{repo.path}}`
tokens are excluded.
