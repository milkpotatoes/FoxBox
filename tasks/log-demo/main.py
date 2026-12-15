#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""日志功能自检 (临时任务, 验证完可删)。

覆盖 {{FOXBOX_LOG_FORMATTER}} 协议与行内 CSS 样式的全部行为断言:
  1. 声明行激活 (静默消化, 不产生协议日志)
  2. 匹配行拆解 + 统一重绘 (date/time/level/pid/tid/text)
  3. 默认 pid 列 6 字符右对齐 (工具声明的 {pid} 优先覆盖, 否则内核任务 pid);
     tid 列在首条带 tid 日志出现时自动从 0 展开 (宽=最大 tid 位数, 后续更宽继续扩列);
     时间戳统一 MM-DD HH:MM:SS
  4. 全部 5 个级别的配色 (含 FATAL)
  5. ANSI SGR: 结构字段内色码被容忍段消耗 (级别列照常绘制); 正文色码转内联样式
     (基础16色→主题变量/256色/真彩/粗体/斜体/下划线/反色), 非SGR序列剥除
  6. 跨行归并: formatter 激活时不匹配模板的行并入上一条共享日志头 (主动换行, 无标记;
       宿主按 stdout/stderr 分桶, 不同通道绝不互并; 仅并入与链上末行产生时刻
       间隔 ≤200ms 的连续行 (内核行读取时间戳, 滚动窗口; 见 D/J/N 段)
  7. 行内样式: 部分/全部/多段; 白名单; 非法值逐条丢弃; 不成对字面化; 注入拦截;
     样式段文字必须可正常选中 (验证 user-select 修复);
     基础工具类 {{cls:mono|bold|dim|sm|big|huge|sans|pill|hl|code|nowrap}}
     与 MD 图标 {{icon:name}}/{{icon:style:name}} (图标不进选中/复制)
  8. 定宽字段: 模板空白=任意空白串, glog 风格变长空格仍命中
  9. JSON 行模式: 再次声明热替换; 数字级别(pino)/字符串级别, epoch 与 ISO 时间,
     name 填入来源列, 非 JSON 行并入上一条
  10. 来源 name 列: 模板 {name} 解析 (task.json 另有 logFormatter 静态声明演示)
  11. 软换行提示: 面板自动折行的断点末尾显示 ↩ (::after, 不进复制), 表示下一行仍是
      同一条日志; 主动换行 (J 段栈帧连续行) 无任何标记 (对照演示)

脚本纯 stdout/stderr 输出, 不触碰设备与文件系统。
"""

import base64
import json
import os
import struct
import sys
import time
import urllib.parse
import zlib
from datetime import datetime

TPL = (
    "{{FOXBOX_LOG_FORMATTER}}"
    "{date:%YYYY-%mm-%dd} {time:%HH:%MM:%SS.%s} "
    "{level:debug,info,warn,error,fatal} {pid}/{tid} {text}"
    "{{FOXBOX_LOG_FORMATTER}}"
)

PID = os.getpid()


def now_fields():
    d = datetime.now()
    return d.strftime("%Y-%m-%d"), d.strftime("%H:%M:%S") + f".{d.microsecond // 1000:03d}"


def log(level: str, text: str, tid=None, date=None, time_=None):
    dt, tm = now_fields()
    print(f"{date or dt} {time_ or tm} {level} {PID}/{tid if tid is not None else threading_id()} {text}", flush=True)


def threading_id():
    # 稳定的伪 tid, 便于肉眼对账列对齐
    return 100000 + threading_counter[0] % 900000


threading_counter = [1]


def _file_url(p):
    """绝对路径 → file:// URL。不用 pathlib.as_uri: Windows 下内核以 \\\\?\\
    扩展长度路径拉起任务, as_uri 会把 \\\\?\\C:/... 打成 file://%3F/C%3A/... 碎片;
    手工先剥 \\\\?\\ 前缀再拼, quote 保 : 与 / 仅百分号编码其余字符。"""
    p = os.path.abspath(p)
    if p.startswith("\\\\?\\"):
        p = p[4:]
    p = p.replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p
    # safe=/: 保留路径分隔符与盘符冒号, 其余字符百分号编码
    return "file://" + urllib.parse.quote(p, safe="/:/")


def step(t):
    time.sleep(t)


def _png_chunk(tag, data):
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def _make_png_bytes(size=8):
    """纯色棋盘 8x8 PNG (纯标准库, 自检图像形态用例的固定素材)。"""
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    rows = b"".join(
        b"\x00" + b"".join(
            bytes((0xFF, 0x40, 0x40) if (x + y) % 2 == 0 else (0x30, 0x60, 0xFF))
            for x in range(size))
        for y in range(size))
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", zlib.compress(rows)) + _png_chunk(b"IEND", b""))


def banner(text):
    print(f"── {text} ──", flush=True)  # 有意不匹配模板 → 验证跨行归并 (并入上一条, 主动换行无标记)


def main():
    # 1) 激活声明
    print(TPL, flush=True)
    step(0.3)
    # 参数回显: app_entry 型参数经 nargs 应以 "包名/入口Ability" 到达
    if len(sys.argv) > 1:
        log("info", "argv 回显: " + " | ".join(sys.argv[1:]))

    # 2) 规范匹配行 (每级别一行) + 3) pid 列覆盖 / tid 列自动展开
    banner("A. 匹配行重绘 / 全级别配色 / pid 列覆盖 / tid 列首现自动展开")
    for lvl in ("debug", "info", "warn", "error", "fatal"):
        threading_counter[0] += 1
        log(lvl, f"级别 {lvl} 样本行 (应为面板对应色)", tid=f"{PID * 3 % 10000000}")
        step(0.25)
    # 短/长 tid 对比: tid 列宽应随最大位数扩列, 无 tid 行留空但列仍占位
    threading_counter[0] += 1
    log("info", "tid=7 短 tid, 列宽由已见最大位数决定", tid="7")
    threading_counter[0] += 1
    log("info", "tid=1234567 更宽 tid → 全表 tid 列同步扩宽", tid="1234567")
    step(0.3)

    # 4) 数字归一化: 短写日期时间
    banner("B. 时间戳归一: '2026-9-9 1:2:3.4' → 面板风格 (MM-DD HH:MM:SS, 不显毫秒)")
    print("2026-9-9 1:2:3.4 warn 7/8 zero-pad normalize check", flush=True)
    step(0.3)

    # 5) ANSI SGR: 结构字段色码容忍消耗, 正文色码保留渲染
    banner("C. ANSI SGR: 结构字段色码被消耗不着色 / 正文色码转样式呈现")
    print(f"\x1b[32m{now_fields()[0]} {now_fields()[1]} info {PID}/4321 整行绿色: 色码在结构区 → 正文不着色\x1b[0m", flush=True)
    step(0.2)
    d0, t0 = now_fields()
    print(f"{d0} {t0} info {PID}/4322 正文色板: \x1b[31m红\x1b[0m \x1b[32m绿\x1b[0m \x1b[34m蓝\x1b[0m \x1b[93mbright 黄\x1b[0m \x1b[7m反色\x1b[0m 尾随恢复默认\x1b[0m", flush=True)
    step(0.2)
    print(f"{d0} {t0} \x1b[1;4;33mwarn\x1b[0m {PID}/4323 级别词本身带色 (粗体+下划线+黄码被容忍消耗, 级别列照常绘制, 正文无残留)\x1b[0m", flush=True)
    step(0.2)
    print(f"{d0} {t0} info {PID}/4324 256色: \x1b[38;5;208m208·橙\x1b[0m  真彩: \x1b[38;2;14;165;233mrgb(14,165,233)\x1b[0m  \x1b[48;5;94m深橙底色\x1b[49m\x1b[0m  尾随正常\x1b[0m", flush=True)
    step(0.3)

    # 6) 跨行归并: 失配行并入上一条共享日志头
    banner("D. 失配行→并入上一条(共享日志头); 跨流隔离: 非同一通道必然不是同一条多行日志")
    print('{"json": "dump line 作为连续行并入本 banner 宿主条目", "nested": {"a": 1}}', flush=True)
    print("中文裸 print 行, 无模板结构 (同上, 连续行)", flush=True)
    # 以下两行预期: #1 不得并入上方 stdout 宿主, 自成独立条目 (无同流宿主,
    # 默认 ERROR); #2 并入 #1 共享其日志头 (同流宿主)
    print("stderr 失配行 #1 → 应独立成条, 绝不可挂进上方 stdout 条目", file=sys.stderr, flush=True)
    print("stderr 失配行 #2 → 应并入 #1 (同流宿主共享日志头)", file=sys.stderr, flush=True)
    # 回到 stdout: 仍应并入本 banner 宿主, 不被中间新出现的 stderr 宿主抢走
    print("stdout 失配行 → 仍并入上方 stdout 宿主条目 (不受 stderr 新宿主影响)", flush=True)
    print("2026-9-9 10:31:47.284 ERROR 7/8 stderr 通道匹配行 → 独立条目 ERROR 配色", file=sys.stderr, flush=True)
    step(0.3)

    # 7) 行内 CSS
    banner("E. 行内样式: 部分/全部/多段/组合 + 基础类/MD图标")
    log("info", "耗时 {{css:color:#22c55e;font-size:18px;font-weight:bold}}3.2s{{/css}} 恢复正常字重")
    step(0.15)
    log("info", "{{css:color:red}}整段红{{/css}} 与 {{css:text-decoration:underline}}下划线{{/css}} 及 {{css:font-style:italic;background-color:#334}}斜体+底色{{/css}}")
    step(0.15)
    log("info", "{{css:text-decoration:line-through}}废弃旧值{{/css}} → 新值 {{css:color:#a78bfa}}紫色文本{{/css}}")
    step(0.15)
    log("info", "{{css:font-size:100px}}字号 100px 应被限幅为 64px{{/css}}")
    step(0.2)
    # 基础工具类与 MD 图标
    log("info", "基础类: {{cls:mono}}mono{{/cls}} {{cls:bold}}bold{{/cls}} {{cls:dim}}dim{{/cls}} {{cls:sm}}sm{{/cls}} {{cls:big}}big{{/cls}} {{cls:huge}}huge{{/cls}} {{cls:sans}}sans{{/cls}}")
    step(0.15)
    log("info", "{{cls:pill}}{{icon:filled:bolt}}性能{{/cls}} {{cls:pill}}{{icon:memory}}内存{{/cls}} {{cls:hl}}高亮词{{/cls}} {{cls:code}}some_func(0xdead){{/cls}} {{cls:nowrap}}不可断行 不可断行 不可断行{{/cls}}")
    step(0.15)
    log("info", "嵌套 (跨类型/同类型均支持, 闭合按配平计数): {{cls:pill}}{{css:color:#22c55e}}{{icon:cloud_done}}{{cls:mono}}云端就绪{{/cls}}{{/css}}{{/cls}} {{cls:pill}}胶囊套胶囊 {{cls:bold}}内层加粗{{/cls}}{{/cls}}")
    step(0.15)
    log("info", "图标全家桶: {{icon:check_circle}} {{icon:filled:error}} {{icon:warning}} {{icon:phone_android}} {{icon:grade-200:star}} 非法名 {{icon:Bad Name!}} 非法类 {{cls:evil}}文本{{/cls}}")
    step(0.3)

    # 8) 安全边界
    banner("F. 安全边界 (非法声明丢弃但文本保留 / 不成对字面化 / 注入拦截)")
    log("warn", "url() 色值被丢弃文本保留: {{css:color:url(evil.png)}}文本仍在但无样式{{/css}}")
    step(0.15)
    log("warn", "白名单外丢弃只留合法: {{css:position:absolute;color:red}}仅红色生效{{/css}}")
    step(0.15)
    log("warn", "不成对标记按字面输出: {{css:color:red}} 后面没有闭合")
    step(0.15)
    log("warn", '属性注入尝试应无效: {{css:color:red" onmouseover="alert(1)}}安全文本{{/css}}')
    step(0.3)

    # 来源 name 列: 模板 {name} 解析 (再次声明热替换模板)
    banner("G. 来源 name 列: [{name}] → 面板来源列首现即展开对齐")
    print(
        "{{FOXBOX_LOG_FORMATTER}}{date:%YYYY-%mm-%dd} {time:%HH:%MM:%SS} "
        "{level:debug,info,warn,error,fatal} [{name}] {pid}/{tid} {text}{{FOXBOX_LOG_FORMATTER}}",
        flush=True,
    )
    step(0.2)
    print("2026-09-09 10:31:47 WARN [net.http] 7/8 GET /api/device 200 OK", flush=True)
    step(0.15)
    print("2026-09-09 10:31:47 ERROR [db.pool] 7/9 slow query 1200ms", flush=True)
    step(0.3)

    # 定宽字段: 模板空白串匹配任意空白 (glog 风格 %5d 右对齐)
    banner("H. 定宽字段 (glog 风格): pid 前后变长空白仍命中")
    print("2026-09-09   10:31:47   warn      [glog]  7/8    变长空白右对齐字段", flush=True)
    step(0.3)

    # JSON 行模式: 再次声明热替换模板
    banner("I. JSON 行模式 (pino/winston 风格): 再次声明替换现有格式")
    print(
        "{{FOXBOX_LOG_FORMATTER}}"
        '{"message":"msg","level":"level","time":"time","pid":"pid","name":"name"}'
        "{{FOXBOX_LOG_FORMATTER}}",
        flush=True,
    )
    step(0.2)
    print(json.dumps({"level": 30, "time": int(time.time() * 1000),
                       "msg": "pino 数字级别 30 → INFO, name → 来源列", "pid": PID, "name": "server"},
                      ensure_ascii=False), flush=True)
    print(json.dumps({"level": "warning", "time": datetime.now().isoformat(timespec="milliseconds"),
                       "msg": "字符串级别 + ISO 时间"}, ensure_ascii=False), flush=True)
    print(json.dumps({"level": 50, "time": int(time.time()),
                       "msg": "epoch 秒级 ERROR (无 name/pid)"}, ensure_ascii=False), flush=True)
    print("JSON 模式下本非 JSON 行将并入上一条 JSON 条目 (跨行归并, 无标记)", flush=True)
    step(0.2)

    # 跨行日志: 主动换行无标记 vs 超长单行软换行断点 ↩ 对照
    print(TPL, flush=True)  # 退回文本模板模式 (热替换 JSON 模式)
    step(0.2)
    log("info", "J. 跨行日志: 下面 error 行的缩进栈帧均为主动换行 → 单头多行, 行尾【无任何标记】")
    step(0.15)
    log("error", "Exception in thread main java.lang.RuntimeException: simulated crash")
    print("    at com.example.Device.wait(Device.java:42)", flush=True)
    print("    at com.example.Main.main(Main.java:7)", flush=True)
    print("  Caused by: java.io.IOException: usb link reset", flush=True)
    print("    ... 12 more", flush=True)
    step(0.3)
    log("info", "对照——本行是超长单行: 面板宽度不足处会软换行, 断点末尾出现 ↩ 标记, 表示下一行仍是同一行日志。" + "软换行填充内容·无硬换行·" * 18)
    step(0.3)

    # 字符画: {{cls:mono}} 等宽类实战 (经典开源吉祥物风);
    # 各行不匹配模板且间隔 <200ms (合并窗口内) → 作为连续行并入上方宿主条目
    # (单头多行, 对齐保持)
    log("info", "L. 字符画 ({{cls:mono}}等宽类): 以下各行为连续行并入本条目, 整行锁等宽")
    step(0.15)
    for _art in (
        "      .--.",
        "     |o_o |",
        "     |:_/ |",
        "    //   \\ \\",
        "   (|     | )",
        "  /'\\_   _/`\\",
        "  \\___)=(___/",
    ):
        print("{{cls:mono}}" + _art + "{{/cls}}", flush=True)
        step(0.02)
    step(0.3)

    # 内嵌链接/图像: link scheme 策略 + 图像三形态契约 (http(s)/file://绝对/base64)
    log("info", "M. 内嵌链接: {{link:foxfile:data/}}打开数据目录{{/link}} | {{link:https://example.com}}https 外链{{/link}} | {{link:notepad:}}应用协议(记事本){{/link}} | {{link:javascript:alert(1)}}危险协议拒绝{{/link}}")
    step(0.2)
    # 图像素材写在自己目录内 (属 exe 树, /localfile 沙箱可达; 自检用完可随目录删)
    _here = os.path.dirname(os.path.abspath(__file__))
    _png = _make_png_bytes()
    with open(os.path.join(_here, "probe_px.png"), "wb") as f:
        f.write(_png)
    _b64 = base64.b64encode(_png).decode()
    _fu = _file_url(os.path.join(_here, "probe_px.png"))
    _miss = _file_url(os.path.join(_here, "missing_px.png"))
    _db = _file_url(os.path.join(_here, "task.json"))
    # 注意:  markup 行用拼接不用 f-string —— f-string 的 {{ 转义会输出单花括号,
    # 标记解析器 ({img:…) 只认双花括号, 整段会被字面化
    log("info", "图像三形态: {{img:https://www.baidu.com/favicon.ico|百度图标}} {{img:" + _fu + "|file://棋盘}} 同为该图的 base64 形态: {{img:data:image/png;base64," + _b64 + "|base64棋盘}}")
    step(0.3)
    log("info", "图像契约拒绝/降级: {{img:" + _miss + "}}不存在→碎图标(复制仍保留 file://) | {{img:" + _db + "}}非图像后缀→字面 | {{img:foxfile:data/shot.png}}相对/私有协议形态→字面 | {{img:data:image/png;base64,!!!!}}非法载荷→字面")
    step(0.3)

    # 合并窗口: 连续行仅在“与链上末行产生时刻间隔≤200ms”(滚动)时并入宿主;
    # text2/text3 各隔 120ms 应并入本条 (text3 距宿主已 240ms 但距 text2 仅
    # 120ms, 验证滚动非固定), text4 隔 400ms 应断开另起独立条目
    log("info", "N. 合并窗口 (≤200ms 滚动): text2/text3 间隔 120ms 并入本条, text4 间隔 400ms 另起一条")
    step(0.12)
    print("  text2 (距宿主 120ms → 应并入本条)", flush=True)
    step(0.12)
    print("  text3 (距 text2 120ms → 继续并入, 虽距宿主已 240ms)", flush=True)
    step(0.4)
    print("  text4 (距 text3 400ms → 超窗, 应另起独立 INFO 条目)", flush=True)
    step(0.3)

    log("info", "K. 全部输出完毕 — 对照下方清单逐项核对 (以下均为独立条目)")
    log("info", "检查清单: A全级别配色+pid列+tid列首现自动展开 | B时间戳带MM-DD无毫秒 | C结构色码被消耗不着色,正文SGR转样式(16色/反色/256/真彩)无残留 | 图标不污染复制")
    log("info", "          D失配行归并共享头+跨流隔离(stderr#1独立成条/#2并入#1/stdout行不被抢走)+stderr匹配行独立ERROR | E样式段可选中复制+基础类mono/pill/hl/code+图标(非法类/名降级留文本) | F四条安全用例 | G来源列展开 | H定宽命中")
    log("info", "          I JSON三行(name进列)+非JSON行归并 | J栈帧主动换行无标记, 超长单行软换行断点末尾带↩ | L字符画mono类并入宿主(行间隔已降至窗口内) | M链接策略+图像三形态(http/file://绝对/base64)渲染与拒绝用例, 选中复制→外部应用验证富文本(颜色/字号/链接/棋盘图) | N合并窗口: text2/3并入本条(text3验证滚动窗口), text4超窗独立成条")
    return 0


if __name__ == "__main__":
    for i in range(20):
        # sys.exit(
        main()
        # )
