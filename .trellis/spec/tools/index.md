# Tools Specs

> 适用域 `[G]` 项目通用——本目录是仓库级工具链契约(同步、本地自动化、工作区治理),与任务模块无关。

Project tooling contracts that affect synchronization, automation, or workspace governance. Project-specific deployment/probe-loop contracts are registered here per project.

## Available Specs

| Spec | Purpose | Status |
|------|---------|--------|
| [Session / Task Runtime](./session-task-runtime.md) | Session identity, heartbeat/suspect, fencing and Task binding runtime | Active |
| [Workspace Runtime Daemon](./workspace-runtime-daemon.md) | Project-scoped daemon, SQLite WAL, IPC and fail-closed recovery contract | Active |
| [Path Lease / Dirty Ownership](./path-lease-dirty-ownership.md) | Path normalization, per-file leases, dirty reconciliation and explicit handoff | Active |
| [Checkpoint / Rescue](./checkpoint-rescue.md) | Git object/ref snapshots, restore journals and protected retention/GC | Active |
| [Private Index / Commit Coordinator](./private-index-commit-coordinator.md) | Isolated staging, CAS publication, canonical receipts and crash recovery | Active |
| [Trellis Update Transaction](./trellis-update-transaction.md) | Three-way fork classification, protected materialization, receipt-gated convergence and rollback recovery | Active |
| [Git Guard / Platform Adapters](./git-guard-platform-adapters.md) | Fail-closed Git routing, process-bound launch tickets, atomic freeze/recovery and platform capability projection | Active |
| [Harness Workspace Safety](./harness-workspace-safety.md) | Adapter-neutral safety reports, self-verifying history, promotion windows and fail-closed degradation recommendations | Active |
| [Workspace Transaction E2E](./workspace-transaction-e2e.md) | Disposable multi-process concurrency, crash recovery matrices and real six-kind Harness evidence | Active |
| [Workspace Transaction Integration](./workspace-transaction-integration.md) | Authoritative token wiring, explicit platform launchers, canonical manifests and final report/update composition | Active |
| [Orchestration Pattern](./orchestration-pattern.md) | Pipeline/Stage skeleton + report schema for orchestrators | Active |

## 项目工具契约索引

项目应在本地填充部署/同步/热更新/探针闭环等工具契约。新增工具契约时在此登记并链接到对应 spec 文件。
