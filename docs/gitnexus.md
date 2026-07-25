# GitNexus — 代码理解层（可选）

GitNexus 提供代码理解 MCP 工具：`context`（符号 360° 视图）/ `impact`（改动 blast radius）/ `query`（执行流搜索）/ `rename`（安全重命名）等。让 AI 理解你的代码库结构而非盲目 grep。

## 安装

```bash
npm run add:gitnexus
```

脚本执行：
1. `npm install --no-save gitnexus@^1.6.9`（不写入 package.json，保持 clone 轻）
2. `gitnexus setup`（自动配 MCP 到所有检测到的 editor：Claude Code/Cursor/Antigravity/OpenCode/CodeBuddy/Qoder/Codex）
3. 打印 `gitnexus analyze` 指引

限定单个 editor：

```bash
npm run add:gitnexus -- -c claude
```

## 建索引

```bash
cd <your-project>
gitnexus analyze .
```

首次分析会遍历代码库构建图谱（大仓可能几分钟）。生成 `.gitnexus/`（加入 `.gitignore`，不入版本控制）。

## 常用

| 任务 | 命令 |
|---|---|
| 全量重索引 | `gitnexus analyze --force` |
| 修复搜索（FTS） | `gitnexus analyze --repair-fts` |
| 启用语义搜索 | `gitnexus analyze --embeddings` |
| 手动启 MCP server | `gitnexus mcp`（stdio）|
| 移除 MCP 配置 | `gitnexus uninstall` |

## AI 使用示例

装好 + analyze 后，问 AI：
- "用 gitnexus 的 context 看 `validateUser` 的所有调用者"
- "改这个函数的 blast radius（impact）"
- "query：用户登录的执行流"

## 故障排查

- **MCP 不生效**：重启 editor；或 `gitnexus setup -c <editor>` 重配
- **搜索失效（query 空）**：`gitnexus analyze --repair-fts`（FTS 扩展加载问题）
- **analyze 卡住/失败**：`gitnexus analyze --force` 全量；检查磁盘空间（索引 = 代码库 ~1-2 倍）
- **GMod 工具缺失**（gmod_scope 等）：GMod 特化随 GMod profile（`npm run add:gmod`，ST3）

## 不包含

- **GMod 特化**（gmod_scope/gmod_routes/gmod_metatype）：ST3 GMod profile 装回（上游 npm gitnexus 不含）
- **索引数据**：用户 `analyze` 生成（不入发行版，889MB+ 级别）
