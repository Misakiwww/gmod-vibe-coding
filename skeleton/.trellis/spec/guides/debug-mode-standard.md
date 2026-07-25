# Debug Mode Standard — 全局 debug 模式开发规范

> 读者: 所有写代码的开发者/AI agent。
> 本页是**强开发规范**——所有新增/重构代码必须遵守。
> 平台特定的 debug API(cvar / 控制台输出 / LuaJIT 性能数等)由项目 profile 填充。

## 核心原则

1. **所有新增/重构代码必须内置 debug 模式**。开发时开启,上线时关闭,但不删除 debug 代码。
2. **debug 代码是永久资产**。下次出 bug 时一个开关即可重新开启,不需要重写诊断代码。
3. **关闭时零性能影响**。开关关闭时 debug 路径不执行。
4. **统一输出格式**: `[DEBUG:<module>] message`,可 grep 过滤。

## 开关层级

项目应提供两级开关(具体机制由项目 profile 定义):

```
<project>_debug = 1              全局开启所有模块 debug
<project>_debug = 0              全局关闭(默认)

<project>_<module>_debug = 1     单独开启某模块(覆盖全局)
<project>_<module>_debug = 0     单独关闭某模块(覆盖全局=1)
```

逻辑: `模块开启 = 子开关==开 or (子开关==关 and 全局==开)`

## 使用方式(项目平台 API)

```text
-- 模块顶部获取 debug 输出器(一次性)
local D = <ProjectDebug>("MODULE")

-- 低频路径(初始化/事件入口): 直接调 D.print
function module.activate(ctx)
    D.print("activate: ctx=" .. tostring(ctx))
    if not isReady(ctx) then
        D.print("rejected: not ready")
        return false
    end
    D.print("success")
    return true
end

-- 高频路径(逐帧/轮询): 加 guard 避免函数调用开销
onTick(function()
    if D.enabled then
        D.print("tick: count=" .. #items)
    end
end)
```

> `<ProjectDebug>` 的具体构造由项目 profile 提供(返回带 `.print / .printif / .table / .enabled` 的对象)。

## DebugLogger API 约定

| 方法 | 关闭时 | 开启时 |
|---|---|---|
| `D.print(msg)` | no-op | 输出 `[DEBUG:mod] msg` 到可自动化读取的日志 + 开发者实时通道(双通道) |
| `D.printif(cond, msg)` | no-op | cond 为 true 时输出 |
| `D.table(t)` | no-op | 表格输出带前缀 |
| `D.enabled` | false | true(定期更新,不是每次查开关) |

**双通道输出**: 一路走机器可读日志(自动化/CI/MCP 可读);一路走开发者实时控制台。原因: 单通道在无人值守环境可能不可靠。

## debug 输出放在哪里

| 放 | 不放 |
|---|---|
| 函数入口参数 + 返回值 | 每一行代码 |
| 条件分支的每个路径(为什么走了这个分支) | 循环的每次迭代(除非 count) |
| 状态变更(共享状态修改) | 纯局部变量赋值 |
| 错误/异常路径(nil 检查失败) | 正常执行的中间步骤 |
| 消息发送/接收 | — |

## 纯函数模块的特殊处理

纯函数模块不调用任何平台 API,包括开关查询。**纯函数模块不加 debug**——debug 只加在 adapter 层。这保持可测性。

## 性能保证

- 开关查询 + 条件判断的开销应可忽略;低频路径直接调 D.print()。
- 高频路径(逐帧/轮询): 加 `if D.enabled then` guard。D.enabled 在开关变更回调里更新,不是每次查询。

## trellis-check 检查

trellis-check agent 审查新代码时:
- 新增/重构的文件是否有 debug 输出器声明?
- 关键路径(初始化/事件/消息)是否有 D.print 输出?
- 没有 → 标 MEDIUM Issue(不 BLOCK,提醒补充)。

## 引用索引

- [code-quality-eval.md](./code-quality-eval.md) — 纯函数层保持纯
