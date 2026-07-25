# 热更新工具(不重启 srcds)

借**换图窗口**让正式服(prod)的 **gamemode** 代码改动生效,**全程 srcds 进程不重启、玩家不掉线**。

通用化:gamemode 目录名/远程子路径/prefix 全部走 `policy.yaml`,适用于任意 GMod gamemode。

## 能热更什么 / 不能热更什么

| 类型 | 换图热更 | 说明 |
|---|---|---|
| 项目 gamemode 目录的 Lua(`init.lua`/`sv_*.lua`/`shared.lua`/`sh_*.lua`/`gui/*`/`cl_*`) | 即时生效 | 换图时 GMod 从磁盘重读 |
| addon `lua/autorun/*` | 需 restart | autorun 只在 srcds 启动时加载一次 |
| 二进制 module / `gameinfo` / 新 addon 挂载 | 需 restart | — |
| **删除**某 gamemode 文件 | 需 restart | 本地 rsync 不加 `--delete`,残留旧文件 |

文件**仍会全量同步到磁盘**(保证下次重启一致),但只有上表 ✅ 项"换图即生效"。需 restart 的改动请走 `server-sync.py remote --target prod --apply`。

## 组件

1. **`tools/hotreload/stage.py`**(在操作机运行)——复用 server-sync 的白名单 staging 构建 + tar-over-ssh,把 prod 白名单文件推到远程**影子暂存目录(HotreloadShadow)**(不碰 live),然后置 pending 标志。
2. **`tools/hotreload/apply_daemon.py`**(在 prod 本地常驻)——轮询 `data/hotreload/ready.txt`(srcds 挂起时写),出现即:备份 live → 本地 rsync shadow → live → 写 done 放行换图。

标志位目录(`<Root>/data/hotreload/`):`pending`(stage 置) / `ready`(srcds 挂起时写) / `done`(daemon 合并完成写)。

## 用法

### stage(操作机)

```bash
python tools/hotreload/stage.py --target test      # 先在 test 演练
python tools/hotreload/stage.py --target prod       # 推到 prod(交互式二次确认)
python tools/hotreload/stage.py --target prod --yes # 跳过确认(CI / 明确授权)
```

### apply daemon(prod 上常驻,systemd / screen 均可)

```bash
python3 tools/hotreload/apply_daemon.py \
    --root /data/<server>/garrysmod \
    --shadow /data/<server>/_hotreload_shadow \
    --backup-root /data/<server>/_hotreload_backup
```

## 配置

`tools/server-sync/policy.yaml`(从 `policy.yaml.example` 复制后填值):

- `RemoteTargets.<env>.{Root,Staging,HotreloadShadow}` —— stage/daemon 用的路径。
- `ProjectGamemode` / `RemoteGamemode` —— gamemode 目录名(本地 staging 树 / 远程 gamemodes/<tree>)。
- `IncludeAddons` / `DeployIncludeAddons` —— addon 白名单。
- `Gluapack.enabled` —— **默认 false**。关时 daemon 直接换图,跳过 pack/CDN 验证;仅当你的 gamemode 集成 gluapack FastDL CDN 时开启。

## gluapack feature-flag

`apply_daemon.py` 通过 manifest(`stage.py` 写入)的 `gluapack.enabled` 决定是否等待 pack/CDN 验证:

- `enabled: false`(默认)——含客户端 Lua 时也直接换图,不阻塞。适合无 gluapack 的通用项目。
- `enabled: true`——触发 repack + 等待 CDN body 下载校验成功后才写 done 放行换图。适合集成 gluapack 的项目。

## 紧急停用 / 排查

- **取消一次待更新**:`ssh <server> rm -f <Root>/data/hotreload/pending.txt`
- **回滚点**:`--backup-root/<时间戳>`(保留最近 N 份,N 由 `--keep` 控制,默认 2)。

## 换图触发器 MapChangeTrigger(policy.Hotreload.trigger)

`deploy_orchestrator.py` 的 `console_verify` / 换图触发由 `policy.Hotreload.trigger`
选择(实现在 `tools/hotreload/trigger.py`):

| trigger | 场景 | 实现要点 |
|---|---|---|
| `daemon`(默认) | 本 profile 装了 stage+daemon | 复用 ST4 `stage.py` + `apply_daemon.py`(推 shadow + 本地 rsync + 等 `done.txt`) |
| `shim` | 服务器 gamemode 自带 hotreload shim addon | 注入 `shim.changenow_cmd` + 等 `[shim.prefix] shim.ok_marker` console 信号 |
| `rcon` | 纯 srcds,无 shim 无 daemon | RCON `changelevel <map>` + 等 map 名变更 |
| `manual` | 人工换图 | 打印提示,操作员手动换图 |

`shim.*` 全部走 policy(通用名,非任何 gamemode 私有名)。探测服务器情况后,在
`policy.yaml` 设 `Hotreload.trigger` 选合适的(详见 `docs/gmod-profile.md`)。
