---
name: smart-search-cli
description: "联网搜索与研究工具。需要实时网页信息、事实核验、URL正文抓取、官方文档查询、深度研究时使用。当用户问当前新闻/事件、请求核实信息、需要带来源的回答、提供链接要求提取内容、或需要多来源交叉验证时触发。"
---

# Smart Search CLI

通过本地 `smart-search` 命令执行网页研究。提供统一的搜索、抓取、深度研究能力，输出结构化的 JSON 结果供引用。

## 前置确认

```powershell
smart-search doctor --format json
```

检查 `ok` 字段。如果配置缺失，引导用户运行 `smart-search setup`。

## 环境要求

- **代理**：当前环境的 API 端点（如 `opencode.ai`）必须走代理才能连通。前端 shell 在运行 `smart-search` 前会自动设置：
  ```bash
  export HTTP_PROXY="http://127.0.0.1:7899"
  export HTTPS_PROXY="http://127.0.0.1:7899"
  export NO_PROXY="127.0.0.1,localhost"
  ```
- 当 OpenAI-compatible 端点位于本机（例如 `127.0.0.1:8095`）时，必须设置 `NO_PROXY`，否则本机请求会被错误送入 HTTP(S) 代理。
- 如果 OpenAI-compatible `search` 非流式请求超时（实际是代理未生效导致），可加 `--validation fast` 降低超时风险。

## 命令参考

> **前置命令**：每次调用 `smart-search` 前先设代理（当前环境必须）：
> ```bash
> export HTTP_PROXY="http://127.0.0.1:7899" && export HTTPS_PROXY="http://127.0.0.1:7899" &&
> ```

### 综合搜索（首选）
```bash
export HTTP_PROXY="http://127.0.0.1:7899" && export HTTPS_PROXY="http://127.0.0.1:7899" && smart-search search "<query>" --format json
```
- 最常用的入口：宽泛探索、实时信息、多来源综合
- 输出含 `primary_sources`（主搜索来源）和 `extra_sources`（额外候选来源）

### URL 正文抓取
```bash
export HTTP_PROXY="http://127.0.0.1:7899" && export HTTPS_PROXY="http://127.0.0.1:7899" && smart-search fetch "<url>" --format json
```
- 用户提供链接时使用，或高风险事实需要正文证据时
- 基于抓取到的正文作答，不依赖搜索摘要

### 深度研究（规划与编排入口）
```bash
export HTTP_PROXY="http://127.0.0.1:7899" && export HTTPS_PROXY="http://127.0.0.1:7899" && smart-search deep "<query>" --budget deep --format json
```
- `deep` 是唯一的 Deep Research 入口；当前 CLI 不存在 `research` 子命令
- `deep` 输出离线研究计划（`decomposition`、`capability_plan`、`steps[]`、`gap_check`），本身不调用 provider、不抓取网页
- AI 必须继续执行计划内的 `search` / `fetch` 等命令，完成证据抓取与 gap check 后再综合结论

### 中文/国内搜索
```bash
export HTTP_PROXY="http://127.0.0.1:7899" && export HTTPS_PROXY="http://127.0.0.1:7899" && smart-search search "<中文查询>" --extra-sources 2 --format json
```
- 国内新闻、政策、公告优先走 Tavily 补充来源

### 文档/API 查询
```bash
export HTTP_PROXY="http://127.0.0.1:7899" && export HTTPS_PROXY="http://127.0.0.1:7899" && smart-search search "<library/docs question>" --format json
```
- Context7 自动处理库/API/框架文档意图

### 只看意图路由
```bash
export HTTP_PROXY="http://127.0.0.1:7899" && export HTTPS_PROXY="http://127.0.0.1:7899" && smart-search route "<query>" --format json
```
- 只解释路由决策，不执行 provider

### 站点结构
```bash
export HTTP_PROXY="http://127.0.0.1:7899" && export HTTPS_PROXY="http://127.0.0.1:7899" && smart-search map "<domain>" --format json
```

## 输出使用规则

1. **优先引用** `primary_sources` 中的来源 URL 和 `content` 字段
2. **只有 fetch 到的正文**才能作为证据引用；搜索摘要（`content`）是综合参考，不直接当引文
3. **高风险问题**（新闻、政策、财经、医疗）必须先 `fetch` 关键 URL 再作答
4. `extra_sources` 是候选来源，需要进一步 `fetch` 后才能作为证据
5. 保留输出中的 `routing_decision`、`providers_used`、`fallback_used` 用于调试

## 边界

- 始终使用 `smart-search` 命令，不降级到其他搜索方式
- 通过 `smart-search setup` 或 `smart-search config set` 管理配置
- Fallback 仅在同类能力内发生（搜索→搜索，抓取→抓取）
- `doctor` 是预检命令，不是研究步骤
- **不**使用 `--format markdown`（AI 层需要解析 JSON 输出）
