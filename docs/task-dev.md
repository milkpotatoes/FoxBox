# FoxBox 任务开发指南

> 面向任务作者：如何用脚本编写一个 FoxBox 任务。HTTP API 完整参考见 [`task-api.md`](./task-api.md)。

## 任务结构

每个任务是 `tasks/` 下的一个目录，至少包含 `task.json`（声明）和入口脚本。`task.json` 字段：

```json
{
  "name": "提取安装包",
  "description": "从设备提取指定应用的 hap/hsp 并计算 SHA256",
  "version": "1.0.0",
  "runtime": "python",
  "entry": "main.py",
  "workdir": ".",
  "env": { "PYTHONIOENCODING": "utf-8" },
  "params": [
    { "key": "device_id", "label": "设备", "type": "device", "required": true },
    { "key": "pkg_name",  "label": "应用", "type": "app",    "required": true },
    { "key": "output_dir","label": "输出目录", "type": "path", "required": false }
  ]
}
```

| 字段 | 说明 |
|---|---|
| `name` | 任务显示名，支持 `{icon_name}` 图标语法 |
| `description` | 任务描述 |
| `version` | 任务脚本版本号（建议 semver），展示在工作台表单页脚；缺省显示“未标注版本” |
| `runtime` | 运行时：`python` / `nodejs` / `bunjs` / `native`（外部子进程），`lua` / `quickjs`（内嵌，进程内执行） |
| `entry` | 入口脚本相对任务目录的路径（`native` 时为可执行文件本身） |
| `workdir` | 工作目录，相对任务目录 |
| `env` | 启动时注入的环境变量 |
| `params` | 参数表单，FoxBox 据此渲染输入控件并把值传给脚本 |

### 参数类型

`params[].type` 决定前端控件与值传递方式：

| 类型 | 控件 | 传值 |
|---|---|---|
| `string` / `number` / `boolean` | 文本框 / 数字框 / 开关 | 原始值 |
| `select` | 下拉框（`options` 数组） | 选中的字符串 |
| `device` / `app` / `app_entry` | 多选列表 | 见下方 `pass` 三种模式 |

### 列表参数传递模式（`pass`）

`device` / `app` / `app_entry` 类型的值是一个列表，task.json 用 `"pass"` 声明展开到 argv 的方式：

| pass | argv 形式 | argparse 对应 | 适用 |
|---|---|---|---|
| `json`（默认，向后兼容） | `--device_id '["a","b"]'` | `type=str` + JSON 解析 | 需保留值内空格的单包大列表 |
| `nargs` | `--device_id a b c` | `nargs="+"` | **大多数场景**（类 `ls a b c`） |
| `append` | `--device_id a --device_id b` | `action="append"` | clap/argparse 重复 flag 风格 |

空选择时 `nargs`/`append` 退化为 json 形式（仍传 `--key '[]'`，脚本需容忍），与 `json` 一致。
本项目 `parse_json_array()` 三种形式都兼容；仅改 CLI 形式时脚本无需改动。

示例：

```json
{ "key": "device_id", "label": "设备", "type": "device", "required": true, "pass": "nargs" }
```

```json
{ "key": "apps", "label": "应用(含入口)", "type": "app_entry", "pass": "nargs" }
```
| `path` | 目录选择器 | 绝对路径 |
| `device` | 设备选择器 | 设备 id 的 JSON 数组，如 `["device001"]` |
| `app` | 应用选择器 | bundle name 的 JSON 数组，如 `["com.example.app"]` |
| `app_entry` | 应用选择器（含入口） | `"包名/入口Ability"` 的 JSON 数组，如 `["com.example.app/MainActivity"]`；入口取自 wukong appinfo 缓存（多设备取首个非空，创建任务时刻解析）；**无入口的应用被直接忽略不进参数**（表单会提示忽略数） |

> `device` / `app` 类型的值是 **JSON 数组字符串**（即使只选了一项），脚本里需先解析。

### 两种集成模型

`runtime` 决定脚本如何与 FoxBox 通信：

- **内嵌运行时**（`lua`、`quickjs`）：脚本在 FoxBox 进程内同步执行，通过全局 `foxbox.*` API 直接调用，**无外部依赖**。
- **外部运行时**（`python`、`nodejs`、`bunjs`、`native`）：脚本作为子进程启动，通过环境变量 + 内嵌 HTTP/WebSocket API 通信。

### 参数读取

- 内嵌：全局变量 `params`（Lua 为 table，JS 为对象）。
- 外部：命令行参数 `--key value`（推荐，标准 argparse 直接解析；device/app
  等列表参数按 `pass` 模式展开，见上文），环境变量仅提供 `FOXBOX_API_PORT`
  与 `FOXBOX_TASK_ID`。

---

## 1. 上报进度（进度条）

进度条由「当前步骤描述」+「百分比」组成，二者均可选。

**内嵌（Lua）：**

```lua
foxbox.report_process("连接设备中", 10)
foxbox.report_process("拉取安装包", 50)
-- 也可只报步骤，不传百分比
foxbox.report_process("计算 SHA256")
```

**内嵌（QuickJS）：**

```js
foxbox.reportProcess("连接设备中", 10);
foxbox.reportProcess("计算 SHA256");   // 不传百分比亦可
```

**外部（HTTP）：**

```sh
curl -s -X POST "http://127.0.0.1:$FOXBOX_API_PORT/api/task/$FOXBOX_TASK_ID/progress" \
  -H 'Content-Type: application/json' \
  -d '{"step":"拉取安装包","progress":50}'
```

`progress` 取值 0–100。前端会显示进度条与步骤文本。

---

## 2. 创建文件夹 / 输出目录

FoxBox 提供两种「带 UI 联动」的目录方式：设置后，前端任务面板会出现「打开输出目录」按钮，用户点击即在系统文件管理器中打开。

### 任务数据目录（推荐，自动创建）

每个任务在 `app_data_dir/task_output/<task_id>/` 下有专属数据目录，调用即**递归创建**并返回路径。

**内嵌（Lua）：**

```lua
local dir = foxbox.require_data_dir()
local out = dir .. "/report.txt"
-- 往里写文件即可
```

**内嵌（QuickJS）：**

```js
const dir = foxbox.requireDataDir();
// dir 已存在，可直接写
```

**外部（HTTP）：**

```sh
curl -s -X POST "http://127.0.0.1:$FOXBOX_API_PORT/api/task/$FOXBOX_TASK_ID/output"
# 无需请求体：端点按任务名自动创建 data/output/<任务名>.<随机后缀>/ 并与任务 ID 绑定
# （重复请求幂等，返回同一目录），随后该任务日志迁移至其中并在前端展示。
# 以响应 JSON 的 path 字段为准：{"ok":true,"path":"..."}
```

> 如果只是想在工作目录下建临时文件夹，用脚本语言自带能力即可（如 Python `os.makedirs`、Lua `os.execute("mkdir -p ...")`），无需调用 API——但那样建出来的目录不会在前端联动展示。用户自选的输出目录也请直接在脚本内创建，本 API 不接受自定义路径。

---

## 3. 自定义按钮

可注册任意操作按钮，显示在任务面板上。每个按钮有 `id`（唯一标识）、`label`（文本）、可选 `icon`（Material Symbols 图标名，如 `"refresh"`、`"download"`）。

**内嵌（Lua）：**

```lua
foxbox.define_action("retry", "重试", "refresh")
foxbox.define_action("export", "导出报告", "download")
```

**内嵌（QuickJS）：**

```js
foxbox.defineAction("retry", "重试", "refresh");
```

**外部（HTTP）：**

```sh
curl -s -X POST "http://127.0.0.1:$FOXBOX_API_PORT/api/task/$FOXBOX_TASK_ID/actions" \
  -H 'Content-Type: application/json' \
  -d '{"actions":[
    {"id":"retry","label":"重试","icon":"refresh"},
    {"id":"export","label":"导出报告","icon":"download"}
  ]}'
```

> 每次调用都是**整体覆盖**：后一次调用会替换前一次注册的全部按钮。

### 响应按钮点击 ⚠️ 重要限制

用户点击按钮时，FoxBox 通过 **WebSocket** 向脚本推送 `{ "type": "action_click", "action_id": "retry" }`。**只有外部运行时能接收**——因为需要建立 WebSocket 连接；内嵌脚本（`lua`/`quickjs`）是同步执行、跑完即退出的，无法监听点击回调。

如果你需要响应用户按钮点击，请用外部运行时并监听 WebSocket：

```python
import os, json, asyncio
import websockets

port   = os.environ["FOXBOX_API_PORT"]
task_id = os.environ["FOXBOX_TASK_ID"]

async def main():
    async with websockets.connect(f"ws://127.0.0.1:{port}/ws/task/{task_id}") as ws:
        async for msg in ws:
            event = json.loads(msg)
            if event["type"] == "action_click":
                print(f"用户点击了: {event['action_id']}")
                if event["action_id"] == "retry":
                    ...   # 执行重试逻辑

asyncio.run(main())
```

> 每个任务同时只支持一个 WebSocket 连接，新连接会顶掉旧连接。建议脚本启动后尽早建立并保持到结束。

内嵌脚本里 `define_action` / `defineAction` 仍可注册按钮用于展示，但无法在脚本内拿到点击事件。

---

## 完整最小示例

### Lua 内嵌任务 `tasks/hello-lua/task.json`

```json
{ "name": "Hello Lua", "runtime": "lua", "entry": "main.lua", "workdir": ".", "params": [] }
```

`tasks/hello-lua/main.lua`：

```lua
foxbox.report_process("开始", 10)
local dir = foxbox.require_data_dir()
local f = io.open(dir .. "/out.txt", "w")
f:write("hello from lua")
f:close()
foxbox.report_process("完成", 100)
```

### Python 外部任务 `tasks/hello-py/task.json`

```json
{ "name": "Hello Python", "runtime": "python", "entry": "main.py", "workdir": ".", "params": [] }
```

`tasks/hello-py/main.py`：

```python
import os, json, urllib.request

api  = f"http://127.0.0.1:{os.environ['FOXBOX_API_PORT']}"
task = f"{api}/api/task/{os.environ['FOXBOX_TASK_ID']}"

def post(path, body):
    req = urllib.request.Request(f"{task}{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req) as r: return json.loads(r.read())

post("/progress", {"step": "开始", "progress": 10})
post("/output",   {"path": os.path.expanduser("~/foxbox-hello")})
post("/progress", {"step": "完成", "progress": 100})
```

更多端点细节、各语言示例见 [`task-api.md`](./task-api.md)。
