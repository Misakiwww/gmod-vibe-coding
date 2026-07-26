# Changelog

All notable changes to `@misakiwww/gmod-vibe-coding` are documented here.
This project adheres to [Semantic Versioning](https://semver.org/).

## [0.2.2] — dist full-coverage audit + L1b vendor

### Added
- **L1b Rust engine vendored** — `profiles/gmod/tools/glua_test/` now ships the
  full Rust crate (source + `Cargo.toml`/`Cargo.lock` + `tests/`) plus a prebuilt
  Windows binary (`bin/glua_test.exe`). Linux/mac users build via
  `cd tools/glua_test && cargo build --release`. The runner degrades gracefully
  (returns 0, no L1b signal) when the binary is absent.
- **Probe trio extracted + parameterized** — `probe_orchestrator.py`,
  `console_probe_summary.py`, and `mcp_ssh/` now live under
  `profiles/gmod/tools/` and are fully gamemode-agnostic (all hardcoded
  deployment paths replaced with generic placeholders / `--log-path` CLI /
  policy-driven defaults). `grep -rin jailbreak` is clean.
- **`.agents/skills/gmod-evidence-research/`** — Codex parity (was Claude-only).

### Changed
- **GitNexus now vendored** — `scripts/add-gitnexus.mjs` installs the vendored
  `vendor/gitnexus-gmod/` runtime deps and runs its bundled `setup`/`mcp`/
  `analyze`/`uninstall` CLIs, removing the upstream `npm i gitnexus` dependency
  (clone stays lean; no network fetch at setup time).
- **External plugin link fix** — `scripts/add-smart-search.mjs` repo URL
  corrected to `konbakuyomu/smart-search` (matches the npm package name).
- **Doc drift repaired** — `docs/gmod-profile.md` tool list reflects the new
  `profiles/gmod/tools/` layout; `testing-layers.md` L1b section documents the
  install/build path and drops the dangling `l1_check.py` reference.
- **README (中英)** — governance-tools section updated; added Dedicated-Server
  notice (server-sync/hotreload/probe need explicit approval) and Codex-hooks
  manual-wire notice.

### Removed
- **Root `tools/` GMod tools deleted** — `deploy_orchestrator.py`,
  `bsp_asset_packer.py`, `bsp_converter.py`, `full_repack.py`,
  `glua_sim_runner.py`, `lua_contract_lint.py`, `luals_check.py`, `mapport.py`,
  `mapport_config.py`, `test_glua_sim_runner.py`, `run_tests.py`,
  `mcp_ssh/`, `hotreload/`, `server-sync/`, `console_probe_summary.py`,
  `probe_orchestrator.py`. These now ship exclusively via the `add:gmod` overlay
  from `profiles/gmod/tools/` (the authoritative source). Base `tools/` keeps
  only harness/governance scripts.

## [0.2.1] — gates + structure-debt fix

- Gate plugin (PR #1) + structural debt cleanup (PR #2).
