---
name: wiki-lint
description: "扫描 .trellis/wiki/ 知识库的健康状况，报告断裂引用、孤立页面、frontmatter 不完整、索引不同步等结构性问题。只报告不修复。"
---

# Wiki Lint — 知识库健康检查

扫描 `.trellis/wiki/` 的所有页面，检测结构性问题并生成报告。

---

## Step 1: 收集所有页面

列出 wiki 中所有的 markdown 页面：

```bash
find .trellis/wiki/mechanics/ .trellis/wiki/architecture/ .trellis/wiki/debugging/ .trellis/wiki/subsystems/ -name "*.md" 2>/dev/null
```

读取每个页面的内容。

## Step 2: 检查项

对收集到的所有页面执行以下检查：

### 2.1 断裂引用

扫描所有页面中的 `[[wikilink]]`，检查目标页面是否存在。

```
❌ 断裂引用：mechanics/round-states.md 中的 [[warden-election]] 指向不存在的页面
```

### 2.2 孤立页面

检查是否有页面没被任何其他页面的 `[[wikilink]]` 引用。

```
⚠️ 孤立页面：debugging/timer-leak.md 没有被任何页面引用
```

### 2.3 Frontmatter 完整性

每个页面必须有以下 frontmatter 字段：`title`, `category`, `tags`, `sources`, `created`, `updated`。

```
❌ Frontmatter 不完整：architecture/hook-system.md 缺少 tags 字段
```

### 2.4 Category 与目录不匹配

检查页面的 frontmatter `category` 字段是否与其所在目录一致。

```
❌ 分类不匹配：mechanics/some-page.md 的 category 是 "architecture"，但文件在 mechanics/ 目录
```

### 2.5 Index.md 同步

对比 `index.md` 中的条目与实际文件：
- index 中有条目但文件不存在
- 文件存在但 index 中没有条目

```
❌ 索引不同步：index.md 列出 [[old-page]] 但文件不存在
⚠️ 索引缺失：architecture/network-layer.md 存在但未收录到 index.md
```

### 2.6 缺失交叉引用（建议性）

检查是否有两个页面 tags 高度重叠或 sources 引用相同文件，但没有互相 `[[wikilink]]`。

```
💡 建议交叉引用：mechanics/warden-system.md 和 mechanics/round-states.md 共享 3 个 tags 但没有互相引用
```

### 2.7 时间单调性

检查每个页面 frontmatter 的日期字段是否满足 `created ≤ updated ≤ 扫描日`。违例按 ⚠️ 警告级报告（日期错误不影响知识可用性，不算错误）。

```
⚠️ 时间单调性：mechanics/warden-system.md 的 created (2026-06-12) 晚于 updated (2026-06-08)
⚠️ 时间单调性：debugging/timer-leak.md 的 updated (2027-01-01) 晚于扫描日 (2026-06-11)
```

## Step 3: 生成报告

汇总所有发现，按严重程度分类：

```markdown
# Wiki Lint 报告

> 扫描时间：YYYY-MM-DD
> 页面总数：N

## ❌ 错误（必须修复）

1. ...
2. ...

## ⚠️ 警告（建议修复）

1. ...
2. ...

## 💡 建议（可选优化）

1. ...
2. ...

## ✅ 统计

- 页面总数：N
- 交叉引用总数：N
- 平均每页引用数：N
- 覆盖分类：mechanics (N) / architecture (N) / debugging (N) / subsystems (N)
```

## Step 4: 追加日志

在 `.trellis/wiki/log.md` 末尾追加：

```markdown
## [YYYY-MM-DD] lint | 发现 N 个问题（M 个错误，K 个警告，J 个建议）
```

---

## 注意事项

- **只报告，不修复**：lint 只生成报告。用户确认后，手动或通过后续指令修复。
- **不比对内容过时**：时间单调性（2.7）已检查，但当前版本仍不比对源文件修改时间判断内容过时，其余检查均为结构性问题。
- **建议性检查用 💡**：缺失交叉引用等非强制性问题用建议标记，不算错误。
