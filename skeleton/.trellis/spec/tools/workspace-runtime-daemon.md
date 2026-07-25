# Workspace Runtime Daemon Contract

本页只记录已实现并通过测试的 runtime daemon 基础契约；session、path lease、checkpoint、commit coordinator、Trellis update 和 Harness 编排仍属于后续 Task。

## 已验证行为

- project identity 由 Git common-dir 的规范绝对路径派生；同一仓库的 worktree 共享 identity，不同 clone 隔离。
- `.git/trellis-workspace/daemon.lock` 提供项目级单实例锁；第二实例拒绝，释放后可重新启动。
- runtime DB 使用 SQLite WAL、versioned schema、integrity check 和 migration；schema/DB/WAL 恢复失败进入 read-only degraded，不删除原始文件。
- migration 必须在任何 DDL、WAL 或 SHM 副作用前只读探测 `schema_meta`；future schema 立即拒绝，数据库 SHA-256、表结构和目录文件清单必须保持不变。
- IPC request 必须包含 protocol version、request/session/operation/fencing epoch；响应带 request id、成功结果或结构化错误。
- request accepted 先持久化；handler 成功写入 completed event，失败写入 failed event；相同 request id 重放原结果/原错误，不重复执行，内容不一致则冲突。
- degraded daemon 仍提供 health/status 读取，但所有事务写 fail-closed。
- 模块既支持仓库根 package import，也支持测试使用的直接模块目录导入。

## 必须保持的测试

```text
python -m pytest tools/trellis_workspace/tests/test_daemon.py tools/trellis_workspace/tests/test_db.py
python -m py_compile tools/trellis_workspace/daemon.py tools/trellis_workspace/db.py tools/trellis_workspace/ipc.py tools/trellis_workspace/runtime_recovery.py
```

后续 Task 扩展 schema 时必须增加 migration、恢复、幂等和 degraded 回归测试，不得把失败 request 或损坏 DB 静默清除。
