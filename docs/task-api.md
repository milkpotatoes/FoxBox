# FoxBox 任务脚本 API 文档

> 面向任务脚本开发者的 HTTP API 参考手册

## 目录

- [概述](#概述)
- [环境变量](#环境变量)
- [API 端点](#api-端点)
  - [POST /api/task/{id}/progress — 上报进度](#post-apitaskidprogress--上报进度)
  - [POST /api/task/{id}/output — 设置输出目录](#post-apitaskidoutput--设置输出目录)
  - [POST /api/task/{id}/actions — 注册操作按钮](#post-apitaskidactions--注册操作按钮)
  - [GET /ws/task/{id} — WebSocket 通道](#get-wstaskid--websocket-通道)
- [通用约定](#通用约定)
- [代码示例](#代码示例)
  - [Shell / curl](#shell--curl)
  - [Python](#python)
  - [Node.js](#nodejs)
  - [QuickJS](#quickjs)
  - [Lua](#lua)

---

## 概述

FoxBox 应用内嵌一个 HTTP API 服务器，监听在 `127.0.0.1` 的随机端口上。任务脚本通过该 API 与 FoxBox 通信，实现进度上报、输出目录设置、操作按钮注册以及接收用户交互事件。

所有 HTTP 端点均返回 JSON 响应，请求体和响应体使用 `Content-Type: application/json`。

基础地址格式：

```
http://127.0.0.1:{FOXBOX_API_PORT}
```

---

## 环境变量

FoxBox 在启动任务脚本时自动注入以下环境变量：

| 环境变量 | 类型 | 说明 |
|---|---|---|
| `FOXBOX_API_PORT` | 数字 | API 服务器监听端口号 |
| `FOXBOX_TASK_ID` | 数字 | 当前任务的唯一 ID |
| `FOXBOX_TASK_PARAMS` | JSON 字符串 | 用户填写的表单参数（JSON 序列化） |
| `FOXBOX_PARAM_<KEY>` | 字符串 | 每个表单参数单独导出，KEY 大写并替换 `-` 为 `_` |

脚本应从环境变量中读取这些值来构建 API 请求地址和获取参数。例如：

```sh
API_BASE=http://127.0.0.1:$FOXBOX_API_PORT
TASK_URL=$API_BASE/api/task/$FOXBOX_TASK_ID

# 读取参数（Python 示例）
import json, os
params = json.loads(os.environ.get("FOXBOX_TASK_PARAMS", "{}"))
device_id = os.environ.get("FOXBOX_PARAM_DEVICE_ID", "")
```

---

## API 端点

### POST /api/task/{id}/progress — 上报进度

向 FoxBox 上报当前任务的步骤描述和/或进度百分比。

**路径参数**

| 参数 | 类型 | 说明 |
|---|---|---|
| `id` | `u64` | 任务 ID（对应 `FOXBOX_TASK_ID`）|

**请求体**

```json
{
  "step": "正在采集设备信息",
  "progress": 45
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `step` | `string` | 否 | 当前步骤的描述文本 |
| `progress` | `u32` | 否 | 进度百分比，取值 0–100 |

`step` 和 `progress` 均为可选字段，可只传其中一个，也可同时传递。

**响应**

```json
{ "ok": true }
```

**示例：仅上报步骤**

```json
{ "step": "连接设备中" }
```

**示例：仅上报进度**

```json
{ "progress": 80 }
```

---

### POST /api/task/{id}/output — 设置输出目录

设置任务的输出目录。FoxBox 会自动创建该目录（等价于 `mkdir -p`），并在前端界面中展示，供用户点击打开。

**路径参数**

| 参数 | 类型 | 说明 |
|---|---|---|
| `id` | `u64` | 任务 ID |

**请求体**

```json
{
  "path": "/home/user/foxbox-output/task-001"
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `path` | `string` | 是 | 输出目录的绝对路径 |

**响应**

```json
{ "ok": true }
```

> **注意**：如果目录不存在，FoxBox 会自动递归创建。若路径无效或无写入权限，创建可能静默失败，但 API 仍返回 `{"ok": true}`。

---

### POST /api/task/{id}/actions — 注册操作按钮

为当前任务注册一组自定义操作按钮，这些按钮将显示在 FoxBox 前端界面上。用户点击按钮时，脚本通过 WebSocket 通道接收到点击事件。

**路径参数**

| 参数 | 类型 | 说明 |
|---|---|---|
| `id` | `u64` | 任务 ID |

**请求体**

```json
{
  "actions": [
    { "id": "retry", "label": "重试", "icon": "refresh" },
    { "id": "cancel", "label": "取消", "icon": "close" },
    { "id": "export", "label": "导出报告" }
  ]
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `actions` | `ActionDef[]` | 是 | 操作按钮列表 |

**ActionDef 结构**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | `string` | 是 | 操作的唯一标识符，用于在 WebSocket 事件中区分 |
| `label` | `string` | 是 | 按钮显示文本 |
| `icon` | `string` | 否 | 按钮图标名称（如 `"refresh"`、`"close"`、`"download"` 等）|

**响应**

```json
{ "ok": true }
```

> 可多次调用此接口以更新按钮列表，后一次调用会覆盖前一次的注册结果。

---

### GET /ws/task/{id} — WebSocket 通道

建立 WebSocket 连接后，脚本可以实时接收来自 FoxBox 前端的用户交互事件。

**路径参数**

| 参数 | 类型 | 说明 |
|---|---|---|
| `id` | `u64` | 任务 ID |

**协议**

连接建立后，FoxBox 通过 WebSocket 向脚本推送消息。目前支持以下消息类型：

**用户点击操作按钮**

```json
{
  "type": "action_click",
  "action_id": "retry"
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `type` | `string` | 事件类型，当前仅有 `"action_click"` |
| `action_id` | `string` | 被点击按钮的 `id`，对应注册时的 `ActionDef.id` |

> **注意**：每个任务同时只支持一个 WebSocket 连接。新连接建立后，旧连接会被断开。建议在脚本启动后尽早建立 WebSocket 连接，并保持到任务结束。

---

## 通用约定

- 所有 HTTP 端点仅监听在 `127.0.0.1`（本地回环），不可从外部网络访问。
- 所有响应的 HTTP 状态码为 `200`，失败信息暂未通过状态码区分。
- WebSocket 连接断开后，FoxBox 会自动清理对应的注册信息。

---

## 代码示例

### Shell / curl

HTTP 请求使用 `curl`，WebSocket 使用 `websocat`（需单独安装）。

```sh
#!/bin/sh
set -e

API="http://127.0.0.1:$FOXBOX_API_PORT"
TASK="$API/api/task/$FOXBOX_TASK_ID"

# 上报进度
curl -s -X POST "$TASK/progress" \
  -H 'Content-Type: application/json' \
  -d '{"step":"连接设备","progress":10}'

# 设置输出目录
curl -s -X POST "$TASK/output" \
  -H 'Content-Type: application/json' \
  -d "{\"path\":\"$HOME/output/task-$FOXBOX_TASK_ID\"}"

# 注册操作按钮
curl -s -X POST "$TASK/actions" \
  -H 'Content-Type: application/json' \
  -d '{"actions":[{"id":"retry","label":"重试","icon":"refresh"}]}'

# 监听 WebSocket 事件（阻塞，按 Ctrl+C 退出）
websocat "ws://127.0.0.1:$FOXBOX_API_PORT/ws/task/$FOXBOX_TASK_ID"
```

如果需要同时监听 WebSocket 和继续执行逻辑，可将 `websocat` 放入后台：

```sh
# 后台监听 WebSocket，将事件写入文件
websocat "ws://127.0.0.1:$FOXBOX_API_PORT/ws/task/$FOXBOX_TASK_ID" \
  > /tmp/ws_events.log 2>&1 &
WS_PID=$!

# ... 执行任务逻辑 ...

# 读取事件
kill $WS_PID 2>/dev/null
```

---

### Python

使用标准库 `urllib.request` 发送 HTTP 请求（零依赖），`websockets` 库处理 WebSocket。

```python
import os
import json
import urllib.request

API_PORT = os.environ["FOXBOX_API_PORT"]
TASK_ID  = os.environ["FOXBOX_TASK_ID"]
BASE     = f"http://127.0.0.1:{API_PORT}"
TASK     = f"{BASE}/api/task/{TASK_ID}"


def post(path: str, body: dict):
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        f"{TASK}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


# 上报进度
post("/progress", {"step": "采集设备信息", "progress": 30})

# 设置输出目录
post("/output", {"path": f"/tmp/foxbox-task-{TASK_ID}"})

# 注册操作按钮
post("/actions", {"actions": [
    {"id": "retry", "label": "重试", "icon": "refresh"},
    {"id": "cancel", "label": "取消"},
]})


# --- WebSocket（需 pip install websockets）---
import asyncio
import websockets

async def listen():
    uri = f"ws://127.0.0.1:{API_PORT}/ws/task/{TASK_ID}"
    async with websockets.connect(uri) as ws:
        async for msg in ws:
            event = json.loads(msg)
            if event["type"] == "action_click":
                print(f"用户点击了: {event['action_id']}")

asyncio.run(listen())
```

> 如果不想引入 `websockets` 依赖，可以用 `subprocess` 调用 `websocat`，或使用 Python 3.12+ 的 `websocket` 标准库扩展。

---

### Node.js

使用内置 `http` 模块发送请求（零依赖），`ws` 库处理 WebSocket。

```js
const http = require("http");
const WS   = require("ws");

const API_PORT = process.env.FOXBOX_API_PORT;
const TASK_ID  = process.env.FOXBOX_TASK_ID;
const BASE     = `http://127.0.0.1:${API_PORT}`;
const TASK     = `${BASE}/api/task/${TASK_ID}`;

function post(path, body) {
  const data = JSON.stringify(body);
  const url  = new URL(`${TASK}${path}`);
  return new Promise((resolve, reject) => {
    const req = http.request(
      { hostname: url.hostname, port: url.port, path: url.pathname,
        method: "POST", headers: { "Content-Type": "application/json",
        "Content-Length": Buffer.byteLength(data) } },
      (res) => {
        let buf = "";
        res.on("data", (c) => (buf += c));
        res.on("end", () => resolve(JSON.parse(buf)));
      }
    );
    req.on("error", reject);
    req.write(data);
    req.end();
  });
}

async function main() {
  // 上报进度
  await post("/progress", { step: "下载固件", progress: 50 });

  // 设置输出目录
  await post("/output", { path: `/tmp/foxbox-task-${TASK_ID}` });

  // 注册操作按钮
  await post("/actions", { actions: [
    { id: "retry", label: "重试", icon: "refresh" },
  ]});

  // 监听 WebSocket
  const ws = new WS(`ws://127.0.0.1:${API_PORT}/ws/task/${TASK_ID}`);
  ws.on("message", (raw) => {
    const event = JSON.parse(raw);
    if (event.type === "action_click") {
      console.log(`用户点击了: ${event.action_id}`);
    }
  });
}

main().catch(console.error);
```

> 使用 Node 18+ 可用全局 `fetch()` 替代 `http.request`，更简洁。

---

### QuickJS

QuickJS 标准库不内置 HTTP 客户端，建议通过子进程调用 `curl`。

```js
import * as std from "std";

const API_PORT = std.getenv("FOXBOX_API_PORT");
const TASK_ID  = std.getenv("FOXBOX_TASK_ID");
const BASE     = `http://127.0.0.1:${API_PORT}`;
const TASK     = `${BASE}/api/task/${TASK_ID}`;

function post(path, body) {
  const data = JSON.stringify(body);
  const cmd  = `curl -s -X POST '${TASK}${path}' -H 'Content-Type: application/json' -d '${data}'`;
  const f    = std.popen(cmd, "r");
  let result = "";
  let buf;
  while ((buf = f.getline()) !== null) result += buf;
  f.close();
  return JSON.parse(result);
}

// 上报进度
post("/progress", { step: "分析日志", progress: 75 });

// 设置输出目录
post("/output", { path: `/tmp/foxbox-task-${TASK_ID}` });

// 注册操作按钮
post("/actions", { actions: [
  { id: "retry", label: "重试", icon: "refresh" },
]});

// WebSocket: 使用子进程 websocat 监听
const ws = std.popen(
  `websocat 'ws://127.0.0.1:${API_PORT}/ws/task/${TASK_ID}'`, "r"
);
let line;
while ((line = ws.getline()) !== null) {
  const event = JSON.parse(line);
  if (event.type === "action_click") {
    std.out.printf(`用户点击了: ${event.action_id}\n`);
  }
}
ws.close();
```

---

### Lua

Lua 标准库不内置 HTTP 客户端，可通过 `io.popen` 调用 `curl`。

```lua
local os = os
local io = io

local api_port = os.getenv("FOXBOX_API_PORT")
local task_id  = os.getenv("FOXBOX_TASK_ID")
local base     = string.format("http://127.0.0.1:%s", api_port)
local task_url = string.format("%s/api/task/%s", base, task_id)

--- 发送 POST 请求
--- @param path string 端点路径（如 "/progress"）
--- @param body table 请求体（会被序列化为 JSON）
--- @return table|nil
local function post(path, body)
    -- 简易 JSON 序列化（仅支持字符串/数字/布尔值/表）
    local function to_json(val)
        local t = type(val)
        if t == "string" then return string.format('"%s"', val) end
        if t == "number" or t == "boolean" then return tostring(val) end
        if t == "table" then
            local parts = {}
            for k, v in pairs(val) do
                parts[#parts + 1] = string.format('"%s":%s', k, to_json(v))
            end
            return "{" .. table.concat(parts, ",") .. "}"
        end
        return "null"
    end

    local json_body = to_json(body)
    local cmd = string.format(
        "curl -s -X POST '%s%s' -H 'Content-Type: application/json' -d '%s'",
        task_url, path, json_body
    )
    local handle = io.popen(cmd, "r")
    if not handle then return nil end
    local result = handle:read("*a")
    handle:close()
    return result
end

-- 上报进度
post("/progress", { step = "解析数据", progress = 60 })

-- 设置输出目录
post("/output", { path = string.format("/tmp/foxbox-task-%s", task_id) })

-- 注册操作按钮
post("/actions", {
    actions = {
        { id = "retry", label = "重试", icon = "refresh" },
    }
})

-- WebSocket: 使用 io.popen 调用 websocat 监听
local ws_cmd = string.format(
    "websocat 'ws://127.0.0.1:%s/ws/task/%s'", api_port, task_id
)
local ws = io.popen(ws_cmd, "r")
if ws then
    for line in ws:lines() do
        -- 简易解析 action_click 事件
        local action_id = line:match('"action_id"%s*:%s*"([^"]+)"')
        if action_id then
            print(string.format("用户点击了: %s", action_id))
        end
    end
    ws:close()
end
```

---

## 快速参考

| 端点 | 方法 | 路径 | 请求体 | 响应 |
|---|---|---|---|---|
| 上报进度 | POST | `/api/task/{id}/progress` | `{step?, progress?}` | `{"ok":true}` |
| 设置输出 | POST | `/api/task/{id}/output` | `{path}` | `{"ok":true}` |
| 注册按钮 | POST | `/api/task/{id}/actions` | `{actions: [{id, label, icon?}]}` | `{"ok":true}` |
| 事件通道 | GET | `/ws/task/{id}` | — | WebSocket 推送 |
