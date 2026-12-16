# 图标包机制(foxpack)

FoxBox 的图标获取链:

```
用户缓存(app_data_dir/icon_cache.db)
  → 应用市场抓取(三方应用,自动)
  → 图标包导入(菜单「更多操作 → 导入图标包/目录」)
  → monogram 占位(首字符 + 包名哈希配色,兜底)
```

出于素材版权考虑,FoxBox **发行产物中不包含任何图标素材**;导入功能为
通用本地导入能力,导入内容由用户自行提供,请仅导入你信任且已合法获取的包。

## 统一代理:foxpack

FoxBox 自身不解析任何包格式。所有载体经由随应用分发的 **foxpack** 辅助
二进制(src-tauri 的同目录 `[[bin]]`,便携布局中随 exe 同级分发)归一化为
JSONL 事件流,FoxBox 负责校验与入库(单一信任点):

```sh
foxpack <pack> [--allow-exec] [--sandbox auto|on|off]
```

事件流(`stdout`,每行一个 JSON):

```text
{"event":"manifest","entries":{"com.example":{"file":"icons/x.png","sha256":"…","mime":"image/png","app_name":"示例"}}}
{"event":"icon","bundle":"com.example","data":"<base64>"}
{"event":"blacklist","map":{"com.bad":"reason"}}
{"event":"done","total":N,"sent":N,"missing_files":N}
```

FoxBox 侧强制校验:`sha256` 一致性、**只填空不覆盖**、条目上限 20000、
mime 规范化、黑名单合并不覆盖。

## 载体类型

| 载体 | 识别方式 | 说明 |
|---|---|---|
| 目录 | `path.is_dir()` | 需含 `manifest.json` + `icons/` |
| zip | `PK\x03\x04` 魔数 | 同上布局,流式读取,零落盘 |
| tar / tar.gz | ustar 魔数 / `1f 8b` + gzip | 同上布局;内置最小 tar 解析器 |
| 可执行 pack | `#!` / ELF / MZ / Mach-O 魔数 | **需显式 `--allow-exec`**,见下 |

## manifest.json(v1)

```json
{
  "version": 1,
  "entries": {
    "com.example.app": {
      "file": "icons/com.example.app.webp",
      "sha256": "<hex>",
      "bytes": 4176,
      "mime": "image/webp",
      "app_name": "示例应用"
    }
  }
}
```

| 字段 | 必需 | 说明 |
|---|---|---|
| `file` | 是 | 相对包根路径;拒绝绝对路径与 `..` |
| `sha256` | 否 | 提供时 foxpack 与 FoxBox 双侧强制校验 |
| `mime` | 否 | 缺省/`application/octet-stream` 按 `image/png` |
| `app_name` | 否 | 空时保留缓存既有名称 |

可选 `blacklist.json`:`{"<bundle>": "<原因>"}`。

## 可执行图标包协议

为动态/程序化 pack 预留(静态需求请用压缩包)。pack 程序必须:

- **自包含**:不得依赖包目录之外的数据文件(沙箱下只见 `/pack`);
- 实现两个子命令:
  - `<pack> --foxpack-list` → 每行一个 JSON:`{"bundle":…,"sha256"?:…,"mime"?:…,"app_name"?:…}`
  - `<pack> --foxpack-get <bundle>` → 图标原始字节写 stdout
- 单次调用 30s 超时(foxpack 看门狗强杀),单图标 ≤ 4MB。

安全边界(逐层收敛):

1. FoxBox 首次调用不带 `--allow-exec` → foxpack 退出码 42;
2. UI 收到 `requires_confirmation` → 明确警示(以你的用户权限运行,
   bwrap 可用时自动沙箱),用户确认后才带 `--allow-exec` 重试;
3. `--sandbox auto`(默认):检测到 bwrap 即以
   `--unshare-all`(无网络)+ 只读 bind pack + 清环境 运行;
   `--sandbox on` 无 bwrap 时直接报错;`off` 仅建议调试使用。

## 生成种子包

开发者可用 `scripts/export-icon-assets.py` 把本机运行时缓存导出为目录布局
(魔数嗅探 mime、计算 sha256),再 `zip/tar` 即可分发:

```sh
python3 scripts/export-icon-assets.py ../icon-assets
cd ../icon-assets && zip -r ../foxbox-icons.zip manifest.json blacklist.json icons
```
