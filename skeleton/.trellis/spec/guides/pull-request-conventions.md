# Pull Request 规范

> 适用域 `[G]` 项目通用——仓库级 PR 约定,所有任务均适用。
> 与 `commit-conventions.md`(提交格式)、`branch-naming.md`(分支命名与生命周期)同属开发治理规范层。

---

## 为什么需要

`.github/` 此前为空,无 PR template、无 PR 清单、无合并策略说明。开 PR 全靠经验,无机械检查项。本页 + `.github/PULL_REQUEST_TEMPLATE.md` 补齐这层(同 `branch-naming.md` 范式)。

---

## PR 标题格式

同 commit 格式(见 `commit-conventions.md`):

```
<type>(<scope>): <subject>
```

squash merge 时,GitHub 会把 PR 标题作为合入 commit 的 message,因此 PR 标题必须符合 commit 规范。

---

## PR 描述结构

GitHub 开 PR 时自动加载 `.github/PULL_REQUEST_TEMPLATE.md`,按模板填:

1. **关联任务**:`.trellis/tasks/<task>/` 路径
2. **改动摘要**:对应 prd.md 哪条目标
3. **自测清单**:验收标准核对 + lint + spec 更新 + G4 对账
4. **适用域**:项目模块/跨域(影响 G8 审阅范围)
5. **合并**:squash + 删分支确认

---

## 合并策略:Squash merge

合入 `main` 时用 **Squash merge**——把分支内所有 commit 压成单个 commit 进 main。

**为什么 squash**:
- main 历史干净:每 PR = 一个 commit,便于 revert 与回溯
- 分支内 commit 可自由:中间提交(chore(task) 归档、WIP、修正)被丢弃,不影响 main
- 避免 `Merge branch` 噪音 commit(实证:历史里零星混入此类,违背 commit-conventions)

**分支内提交约定**:因 squash 会丢弃分支内 commit 历史,分支内可自由提交(包括 Trellis 自动产生的 `chore(task)`)。但建议分支内 commit 也尽量符合 commit-conventions 格式,方便中途 review。

**不用 Merge commit / Rebase+FF 的理由**:Merge commit 会把分支内 `chore(task)` 噪音带进 main(实证 19 条/100);Rebase+FF 与 squash 互斥且要求分支严格干净。

---

## Review 自查项

合并前 review 应核对:

- [ ] PR 标题符合 commit 格式
- [ ] prd.md 验收标准逐条达成
- [ ] 适用域标签正确(项目模块/跨域)
- [ ] 项目特定护栏的适用域豁免项确实跳过合理
- [ ] 跨域任务已升级为全量过审
- [ ] G4 diff 对账:git diff 与 implement.md 改动清单一致
- [ ] spec 更新已完成(改动涉及规范时)

---

## 生命周期(与 branch-naming.md 联动)

1. 开分支(按 `branch-naming.md` 前置条件)
2. 开发 + 多次 commit(分支内自由)
3. 开 PR(模板自动加载)
4. Review + 自测清单核对
5. **Squash merge** 进 main(PR 标题作为合入 commit message)
6. **合并后删分支**(branch-naming.md 生命周期表:feat/fix/addon 分支合入即删)
