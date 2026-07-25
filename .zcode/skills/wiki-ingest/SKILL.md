---
name: wiki-ingest
description: "读取指定源文件或目录，提取知识并写入 .trellis/wiki/ 知识库。创建或更新 wiki 页面，自动维护索引和交叉引用。"
argument-hint: <源文件路径或目录，如 docs/ 或 src/module/core.py>
---

# Wiki Ingest — 摄入源文件到知识库

将指定的源文件或目录中的知识提取、整理并写入 `.trellis/wiki/` 知识库。

---

## Step 1: 加载规范

读取 wiki 规范和现有索引：

```bash
cat .trellis/wiki/schema.md
cat .trellis/wiki/index.md
```

理解：
- 页面模板格式（YAML frontmatter + 固定章节）
- 分类规则（mechanics / architecture / debugging / subsystems）
- 命名约定（kebab-case）
- 交叉引用语法（`[[page-name]]`）

## Step 2: 读取源文件

读取用户指定的源文件或目录。

- 如果是**单个文件**：直接读取全部内容
- 如果是**目录**：读取目录中所有文件，作为**整体理解**（按概念组织产出页面，不是一个文件一个页面）

## Step 3: 了解现有 wiki 页面

浏览 `.trellis/wiki/` 的四个子目录，看看已有哪些页面：

```bash
ls .trellis/wiki/mechanics/ .trellis/wiki/architecture/ .trellis/wiki/debugging/ .trellis/wiki/subsystems/ 2>/dev/null
```

如果有与源内容相关的已有页面，读取它们的内容以便后续融合。

## Step 4: 分析并规划

**新建页前必须先查重**：对每个"准备新建"的页面主题，先用 wiki-query Skill 检索同主题已有页面；wiki-query 不可用时降级为 grep `.trellis/wiki/index.md` 与对应分类目录的文件名。查重命中同主题已有页 → 该项从"新建"改为"更新已有页"（撞车改更新）。

基于源内容与查重结果，决定：

1. **创建哪些新页面** — 每个独立概念一个页面（仅限查重未命中的主题）
2. **更新哪些已有页面** — 新信息需要融合进去
3. **矛盾标记** — 新信息与已有内容矛盾时，用 `> ⚠️ 矛盾：...` 标注

向用户报告你的计划（查重结果按 新建 / 更新 / 撞车改更新 三类列出）：
```
准备执行以下操作：
- 新建：mechanics/xxx.md（查重未命中）
- 更新：mechanics/zzz.md（新增 XX 章节）
- 撞车改更新：architecture/yyy.md（原计划新建，查重命中已有页，改为更新）
- 矛盾：mechanics/aaa.md 中的 XX 与源文件描述不一致

确认执行？
```

等待用户确认后再继续。

## Step 5: 写入页面

对每个新建/更新的页面：

1. 遵循 schema.md 中的页面模板
2. frontmatter 必须完整：title, category, tags, sources, created, updated
3. 正文使用中文，代码/变量名保持英文
4. sources 字段填写相对于项目根目录的路径
5. 确保与相关已有页面建立 `[[wikilink]]` 交叉引用（双向）
6. 更新已有页面时：融合新信息，保留仍正确的旧内容

## Step 6: 更新索引

更新 `.trellis/wiki/index.md`：
- 按分类添加新页面条目
- 格式：`- [[page-name]] — 一句话摘要`
- 更新顶部的"最后更新"日期

## Step 7: 追加日志

在 `.trellis/wiki/log.md` 末尾追加一条记录：

```markdown
## [YYYY-MM-DD] ingest | <源文件路径> → <影响的页面列表>
```

## Step 8: 汇报结果

向用户报告：
- 新建了哪些页面
- 更新了哪些页面
- 标记了哪些矛盾
- 建立了哪些新的交叉引用

---

## 注意事项

- **按概念组织**：一个源文件可能产出多个页面（如一个规则文档涵盖 warden、round、LR 三个概念）。一个概念也可能从多个源文件汇聚信息。
- **不要复制粘贴**：wiki 页面是对源内容的提炼和整理，不是原文搬运。
- **保持关联**：每个新页面至少应该有一个 `[[wikilink]]` 指向相关页面。
- **来源引用要具体**：尽可能标注到行号范围，如 `src/module/core.py:L45-L120`。
