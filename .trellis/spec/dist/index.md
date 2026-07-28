# dist 层 spec — 维护者契约（NOT PUBLISHED）

> **发布边界**：本目录（repo 根 `.trellis/spec/dist/`）**不在 `package.json` 的 `files` 里 → 不会进 npm 包**。
> 它是 **dist 维护者**（扩展 `scripts/add-*.mjs`、加新 profile/hook、维护发布管线的人）的 institutional memory。
> 终端用户需要的契约写在 **已 publish** 的位置：`docs/`（如 `evidence-stack.md`）、`profiles/gmod/spec/guides/`（如 `gmod-workflow.md`）、`skeleton/.trellis/spec/`。本目录**不重复**用户面内容，只补"如何维护 dist 本身"。

## 文件

- [install-overlay.md](install-overlay.md) — `add-gmod.mjs` 非 fork 扩展范式：runtime marker-guarded 文本注入（`patchFile` / `patchTomlInstructions`），如何给目标项目的 base 文件（trellis-check / workflow.md）注入 GMod 行为而不 fork 上游模板。

## 适用场景

- 新增 GMod hook 需要注入到上游 base 文件（trellis-check / workflow / 其他 agent prompt）
- 新增 `add-*` 安装脚本或扩展已有脚本的 overlay 目标
- 判断"该 fork 改源文件，还是 runtime patch"时
