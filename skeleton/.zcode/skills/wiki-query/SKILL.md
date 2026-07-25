---
name: wiki-query
description: "对 .trellis/wiki/ 知识库提问，搜索相关页面并综合回答。引用具体页面和来源，可选择将有价值的回答存为新页面。"
argument-hint: <你的问题，如 "Warden 选举的完整流程是什么？">
---

# Wiki Query — 查询知识库

在 `.trellis/wiki/` 知识库中搜索相关信息，综合回答用户的问题。

---

## Step 1: 理解问题

分析用户的问题，识别关键概念和可能涉及的分类（mechanics / architecture / debugging）。

## Step 2: 搜索相关页面

读取索引定位相关页面：

```bash
cat .trellis/wiki/index.md
```

根据问题关键词，在 wiki 目录中搜索可能相关的页面：

```bash
# 搜索文件名
ls .trellis/wiki/mechanics/ .trellis/wiki/architecture/ .trellis/wiki/debugging/ 2>/dev/null

# 搜索页面内容中的关键词
grep -rl "关键词" .trellis/wiki/mechanics/ .trellis/wiki/architecture/ .trellis/wiki/debugging/ 2>/dev/null
```

## Step 3: 读取相关页面

读取所有可能相关的 wiki 页面全文。注意页面中的 `[[wikilink]]` 指向的关联页面 — 也读取它们以获得更完整的上下文。

## Step 4: 综合回答

基于 wiki 页面内容，综合回答用户的问题：

- 引用具体的 wiki 页面：使用 `[[page-name]]` 格式
- 引用原始来源：使用页面中的"来源引用"信息
- 如果 wiki 中的信息不足以完全回答，明确指出哪些部分是 wiki 中有的，哪些是缺失的
- 如果发现相关页面之间存在矛盾，指出矛盾

## Step 5: 提议新页面（可选）

如果回答过程中产生了有价值的新知识（例如综合了多个页面的信息形成了新的洞察），询问用户：

```
回答中综合了 [[page-A]] 和 [[page-B]] 的信息，形成了关于"XX"的完整说明。
是否要将此存为新的 wiki 页面 mechanics/xx.md？
```

仅在用户确认后才创建新页面。如果创建，遵循 ingest 的页面写入流程（模板、索引、日志、交叉引用）。

---

## 回答格式

```markdown
## 回答

<综合回答内容>

## 引用的 Wiki 页面

- [[page-a]] — 提供了 XX 信息
- [[page-b]] — 提供了 YY 信息

## 知识库覆盖情况

- ✅ 已覆盖：<问题中哪些方面 wiki 有信息>
- ❌ 未覆盖：<问题中哪些方面 wiki 缺少信息>
```

---

## 注意事项

- **优先使用 wiki**：先从 wiki 页面回答，不要直接去读源代码（除非 wiki 明确标注信息不完整）。
- **诚实标注缺失**：如果 wiki 中没有相关信息，不要编造，而是标注"未覆盖"并建议用 `/wiki-ingest` 补充。
- **不要修改 wiki**：query 操作只读不写（除非用户明确同意创建新页面）。
