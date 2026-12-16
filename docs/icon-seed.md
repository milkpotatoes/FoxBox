# 图标种子包格式

FoxBox 的应用图标获取链:

```
用户缓存(app_data_dir/icon_cache.db)
  → 应用市场抓取(三方应用,自动)
  → 种子包导入(本文件描述的格式,手动)
  → monogram 占位(首字符 + 包名哈希配色,兜底)
```

出于素材版权考虑,FoxBox **发行产物中不包含任何图标素材**;本功能为
通用的本地导入能力,导入内容由用户自行提供。

## 目录布局

种子包以 **目录** 或 **同名布局的 .zip 压缩包** 提供(应用菜单「更多操作 →
导入图标包/目录」)。zip 为纯数据容器:后端流式读取、不落盘解压,
只按 manifest 白名单取条目(天然免疫 zip 路径穿越),单条目上限 4MB、
manifest 上限 8MB、条目数上限 20000。

```
<seed-dir>/
├── manifest.json      # 必需
├── blacklist.json     # 可选:bundle → 拉黑原因
└── icons/
    ├── com.example.app.webp
    └── ...
```

## manifest.json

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

字段语义:

| 字段 | 必需 | 说明 |
|---|---|---|
| `file` | 是 | 相对种子目录的路径;拒绝绝对路径与 `..` 穿越 |
| `sha256` | 否 | 提供时强制校验,不匹配则跳过该条 |
| `mime` | 否 | 缺省或 `application/octet-stream` 时按 `image/png` 处理 |
| `app_name` | 否 | 空时保留缓存中已有的名称(负缓存行不被抹名) |

## 导入语义

- **只填空、不覆盖**:缓存中已有真实图标(含市场抓取的)不会被种子替换;
- 负缓存(空 blob)会被种子填充;
- `blacklist.json` 逐条 `INSERT OR IGNORE`;
- 返回统计:`imported / skipped_existing / missing_files / bad_checksum / blacklisted`。

## 生成种子包

开发者可用 `scripts/export-icon-assets.py` 把本机运行时缓存导出为上述布局
(自动按魔数识别真实 mime、计算 sha256):

```sh
python3 scripts/export-icon-assets.py ../icon-assets
```
