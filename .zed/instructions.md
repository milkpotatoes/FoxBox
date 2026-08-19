# FoxBox — 仓库指令

## 项目概述

FoxBox（狐狸工具箱）是一个可扩展的 OpenHarmony 设备测试工作台，用于通过 hdc (OpenHarmony Device Connector) 在设备上执行测试任务。

核心功能：设备选择器、应用选择器、任务创建与管理、任务日志查看、内嵌终端。

## 技术栈

- **后端**: Rust + Tauri v2
- **前端**: Svelte 5 (Runes) + TypeScript + Vite 6
- **终端**: xterm.js (@xterm/xterm + @xterm/addon-fit)
- **设备通信**: hdc（通过 tauri-plugin-shell 执行）
- **数据库**: rusqlite（图标缓存）
- **PTY**: portable-pty
- **HTTP**: ureq（图标下载）
- **构建环境**: Nix flake（flake.nix + shell.nix）

## 目录结构

```
FoxBox/
├── src/                          # 前端 Svelte 应用
│   ├── App.svelte                # 根布局组件
│   ├── main.ts                   # 入口（挂载 Svelte、导入样式）
│   └── lib/
│       ├── components/           # Svelte 组件
│       │   ├── AppHeader.svelte
│       │   ├── DevicePanel.svelte
│       │   ├── CenterPanel.svelte
│       │   ├── TaskPanel.svelte
│       │   ├── BottomPanel.svelte
│       │   └── TerminalTab.svelte
│       ├── stores/index.ts       # Svelte stores（writable / derived）
│       ├── types/index.ts        # TypeScript 类型定义
│       └── styles/               # 全局 CSS
│           ├── global.css        # CSS 变量、重置、字体
│           ├── layout.css        # 网格布局（三栏 + 底部面板）
│           └── components.css    # 组件级样式
├── src-tauri/                    # Rust 后端
│   ├── src/
│   │   ├── main.rs               # 入口（调用 foxbox_lib::run）
│   │   └── lib.rs                # Tauri 命令、PTY 管理、图标缓存
│   ├── capabilities/default.json # Tauri 权限配置
│   └── tauri.conf.json           # Tauri 应用配置
├── bin/                          # 捆绑的 hdc 二进制（已 gitignore）
├── public/                       # 静态资源（字体等）
├── docs/                         # 文档
├── flake.nix                     # Nix 开发环境
└── package.json                  # 前端依赖
```

## 编码规范

### Rust (src-tauri/)

- 使用 `#[tauri::command]` 宏暴露 async 函数给前端
- 所有 Tauri command 参数和返回值必须实现 `Serialize` / `Deserialize`
- 使用 `State<Mutex<...>>` 管理共享状态（PtyMap、IconCache）
- hdc 命令统一通过 `resolve_hdc()` 查找路径 + `hdc_command()` 构建执行
- 错误处理使用 `Result<T, String>`（Tauri command 要求错误类型为 String）
- 外部命令通过 `tauri_plugin_shell` 的 `Shell::command()` 执行

### Svelte 5 (src/)

- 使用 **Svelte 5 Runes** 语法：`$state()`, `$derived()`, `$effect()` 等
- 组件使用 `<script lang="ts">`
- Store 在 `src/lib/stores/index.ts` 中集中导出；组件中通过 `$store` 语法读取
- 类型定义集中在 `src/lib/types/index.ts`，与 Rust 端结构体对应
- 通过 `invoke<T>()` 调用 Tauri 命令，T 为对应 TypeScript 接口
- 样式使用全局 CSS 变量（定义在 `global.css` `:root` 中），不使用 CSS-in-JS

### CSS

- 设计主题：深色 + 暖色 accent（`--accent: #e94560`）
- 颜色、间距、圆角、阴影均通过 CSS 变量，不要硬编码
- 布局使用 CSS Grid（三栏布局 + 底部面板），定义在 `layout.css`
- 组件样式在 `components.css`，按组件分区注释
- 字体：UI 使用 `var(--font-sans)`（Inter + Noto Sans SC），终端使用 `var(--font-mono)`（CaskaydiaCove NFM）

### TypeScript

- 严格类型，不使用 `any`
- 接口名称与 Rust 端 struct 对应（DeviceInfo, AppInfo, TaskInfo 等）
- 路径别名：`$lib` → `src/lib`

## 布局架构

```
+----------------------------------------+
| header (AppHeader)           (version)  |
+-------+-----------------------+--------+
| left  |                       | right  |
| panel |     CenterPanel       | panel  |
| (dev  |   (应用列表/详情)      | (task  |
| sele- |                       |  mgr)  |
| ctor) |                       |        |
|       +-----------------------+        |
|       | bottom panel tabs     |        |
|       +-----------------------+        |
|       | bottom panel          |        |
|       | (日志/终端/输出)       |        |
+-------+-----------------------+--------+
```

Grid: `grid-template-columns: 260px 1fr 280px`
Grid areas: header / left center right / left bottom right

## Tauri 命令列表

| 命令 | 用途 | 返回类型 |
|------|------|----------|
| `list_devices` | 列出已连接的 OpenHarmony 设备 | `Vec<DeviceInfo>` |
| `get_device_info` | 获取设备详细信息 | `DeviceInfo` |
| `list_apps` | 列出设备上的应用 | `Vec<AppInfo>` |
| `run_hdc_shell` | 执行 hdc shell 命令 | `String` |
| `spawn_pty` | 启动 PTY 终端实例 | `PtyInstance` |
| `pty_write` | 向 PTY 写入数据 | `()` |
| `pty_resize` | 调整 PTY 大小 | `()` |
| `kill_pty` | 终止 PTY 实例 | `()` |
| `get_pty_process_name` | 获取 PTY 进程名 | `String` |
| `fetch_icons` | 批量获取应用图标 | `Vec<IconResult>` |

## 开发命令

- `npm run dev` — 启动 Vite 前端开发服务器（端口 1420）
- `npm run tauri dev` — 启动 Tauri 完整开发环境
- `npm run build` — 构建前端
- `npm run tauri build` — 构建生产包
- `npm run check` — Svelte 类型检查

## Nix 开发环境

使用 `nix develop` 进入开发 shell，包含：
- Rust stable toolchain
- Node.js 22
- webkitgtk_4_1, GTK3（Linux 上 Tauri 依赖）
- 其他构建工具（cmake, ninja, pkg-config 等）

首次使用需创建 OpenGL 驱动符号链接（参见 flake.nix shellHook 提示）。

## 注意事项

- `bin/` 目录包含 hdc 二进制，已被 `.gitignore` 忽略
- Tauri CSP 当前设为 `null`（开发阶段），生产环境需要收紧
- `rustup` 和 `cargo` 缓存位于 `.cache/` 目录，已被 `.gitignore` 忽略
- `src-tauri/target/` 是 Rust 编译输出，已被 `.gitignore` 忽略
- 前端使用 Svelte 5 的 `$state` rune 而非旧版 `$:` 响应式语法
- 组件中直接使用 `$store` 语法（Svelte store auto-subscription），而非 `store.subscribe()`
