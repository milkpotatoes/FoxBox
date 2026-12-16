# FoxBox 狐狸工具箱

> 一个可扩展的 OpenHarmony（hdc）设备测试工作台，基于 Tauri v2 + Svelte 5 + Rust 构建。

FoxBox 提供图形化的设备 / 应用选择、任务管理与日志查看、内嵌终端，以及一套面向任务脚本的内嵌 HTTP + WebSocket API，让你可以用脚本编写测试任务，并通过 hdc 在 HarmonyOS 设备上执行。

```
+----------------------------------------+
| header                       (version) |
+-------+-----------------------+--------+
| left  |                       | right  |
| panel |                       | panel  |
| (设备  |                       | (任务   |
| 选择)  |                       | 管理)  |
|       +-----------------------+        |
|       | bottom panel tabs     |        |
|       +-----------------------+        |
|       | bottom panel / 终端    |        |
+-------+-----------------------+--------+
```

## 特性

- **设备选择器** — 自动调用 `hdc list targets` 列出设备，解析设备名、型号与状态。
- **应用选择器** — 通过 `bm dump` 拉取设备应用清单，支持启动、卸载，并展示应用图标。图标以 SQLite 缓存，缺失时回退到应用市场抓取；应用列表菜单与设置页提供「图标包」运行时覆盖层（archive/zip/tar/tar.gz 经 foxpack 代理导入，可执行 pack 需显式信任并经 bwrap 沙箱；覆盖层仅驻内存、不写入数据库，卸载零残留），无图应用显示首字 monogram 占位（格式与协议见 [`docs/icon-seed.md`](docs/icon-seed.md)）。出于素材版权考虑，发行产物不包含任何图标素材。
- **任务管理** — 每个任务由一个 `task.json` 声明（名称、参数表单、运行时、入口），FoxBox 据此渲染表单、调度执行、展示实时日志与进度。任务运行时由 `task.json` 的 `runtime` 字段指定，从用户本机环境解析，FoxBox 不限定具体语言。
- **任务脚本 API** — 应用内嵌 axum HTTP 服务器（仅监听 `127.0.0.1` 随机端口），脚本可上报进度、设置输出目录、注册自定义操作按钮；通过 WebSocket 实时接收前端用户交互事件（如按钮点击）。详见 [`docs/task-api.md`](docs/task-api.md)。
- **内嵌终端** — 基于 xterm.js + portable-pty，支持多会话、多 Shell（自动探测系统可用 shell），可调整窗口尺寸，集成在底部面板。
- **跨平台便携分发** — Windows 与 Linux 均提供解压即用的便携版（二进制 + 资源目录），无需安装；Linux 端运行时自动处理 `libusb_shared.so` 的 `LD_LIBRARY_PATH`，Windows 端隐藏子进程控制台窗口。

## 技术栈

| 层 | 技术 |
|---|---|
| 后端 | Rust + Tauri v2 |
| 前端 | Svelte 5 + TypeScript + Vite |
| 终端 | xterm.js + portable-pty |
| 设备通信 | hdc（OpenHarmony Device Connector） |
| 图标缓存 | rusqlite（bundled SQLite） |
| HTTP/WS API | axum（含 WebSocket） |

## 获取

FoxBox 以便携版形式分发（解压即用，无需安装），可从 Release 页面下载对应平台的压缩包：

- **Linux**：`foxbox-<version>-linux-amd64.tar.gz`
- **Windows**：`foxbox-<version>-windows-amd64.zip`

或自行从源码编译：

```sh
git clone <repo-url> FoxBox
cd FoxBox
```

> hdc 二进制**不随仓库分发**（第三方 SDK 再分发限制）。将官方 SDK 中的
> `hdc`（及 `libusb_shared.so|dll`）放入 `bin/<platform>/` 即可；运行期按
> 「已部署工具目录 → 可执行文件同级 `bin/` → PATH」的顺序解析 hdc。

### 前置依赖

- **Rust**（stable 工具链）
- **Node.js** 22+ 与 npm
- **Tauri v2 系统依赖**：
  - Linux：`webkit2gtk-4.1`、`gtk3`、`libayatana-appindicator`、`librsvg`、`pkg-config`、`cmake`、`ninja` 等
  - Windows：WebView2 运行时（Win10/11 通常已预装）

## 编译

### 开发模式

```sh
npm install
npm run tauri dev
```

### Linux —— 构建便携版

```sh
npm install
npm run tauri build -- --no-bundle
```

产物位于 `src-tauri/target/release/`。便携版分发时将 `foxbox` 二进制与
`bin/<platform>/`（hdc 及依赖库）、`tasks/` 置于同一目录，打包为 tar.gz 即可——
FoxBox 运行时会向上查找同级的 `bin/` 与 `tasks/` 目录。

### Windows —— 构建便携版

```sh
# Linux 上交叉编译（需 x86_64-w64-mingw32 交叉工具链，并在 PATH 中）
rustup target add x86_64-pc-windows-gnu
npm install
npx tauri build --target x86_64-pc-windows-gnu --no-bundle   # build.rs 会把运行时资源铺到输出目录
```

产物含 `foxbox.exe` + `bin/`、`tasks/`、`data/` 等运行时资源，置于同一目录打包分发。

## 任务开发

任务以目录形式放在 `tasks/` 下，每个任务包含一个 `task.json` 和入口脚本。`task.json` 声明参数表单（支持 `device` / `app` / `path` 等类型，由 FoxBox 渲染为对应选择器），FoxBox 启动脚本时将参数展开为 `--key value` 命令行参数，并注入 `FOXBOX_API_PORT`、`FOXBOX_TASK_ID` 环境变量。

完整的脚本编写说明见 [`docs/task-dev.md`](docs/task-dev.md)，HTTP/WebSocket API 参考见 [`docs/task-api.md`](docs/task-api.md)。

## 图标管理

应用图标的获取链与包格式见 [`docs/icon-seed.md`](docs/icon-seed.md)。
解析统一由随应用分发的 **foxpack** 代理完成（目录/zip/tar/tar.gz/可执行
 pack，可执行包需用户显式确认并在 bwrap 可用时自动沙箱化）；FoxBox 本体
不内嵌任何包解析逻辑。简言之：市场抓取（三方应用，自动）→ 导入图标包 →
 monogram 占位（兑底）。

## 项目结构

```
src/                 # Svelte 前端（组件、样式、状态）
src-tauri/           # Rust 后端（lib.rs / api_server.rs / embedded/）
tasks/               # 内置任务（task.json + 入口脚本）
xdb_agent/           # hdc 包装器源码与场景测试脚本
tools/foxpack        # 图标包统一代理（src-tauri 的第二 bin，随 exe 同级产出）
scripts/             # 辅助脚本（图标导出、仓库迁移等）
docs/                # 文档（task-dev、task-api、icon-seed、nix-proxy-setup）
flake.nix            # Nix 开发环境
```

## 许可证

MIT，见 [LICENSE](LICENSE)。随包字体遵循各自许可（Cascadia Code / Hack Nerd Font：SIL OFL；MiSans：Apache-2.0），二次分发前请随字体目录附上对应许可证文本。
