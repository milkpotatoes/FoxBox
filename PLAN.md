# 狐狸工具箱

## 设计目标

提供一个可扩展的工作台, 用于执行在OpenHarmony(hdc)设备上执行测试任务.

工具箱本身提供以下能力:

- 设备选择器
- 应用选择器
- 任务创建
- 任务日志查看
- 任务管理
- 内嵌终端

工具箱暂定使用 native + webview2/webview 实现

工具箱预期布局如下:

```plaintext
+----------------------------------------+
| header                       (version) |
+-------+-----------------------+--------+
| left  |                       | right  |
| panel |                       | panel  |
| (dev  |                       | (task  |
| sele- |                       |  mgr)  |
| ctor) |                       |        |
|       +-----------------------+        |
|       | bottom panel tabs     |        |
|       +-----------------------+        |
|       | bottom panel          |        |
|       |                       |        |
+-------+-----------------------+--------+
```

## 技术栈

- **后端**: Rust + Tauri v2
- **前端**: Svelte 5 + TypeScript + Vite
- **终端**: xterm.js
- **设备通信**: hdc (OpenHarmony Device Connector)
