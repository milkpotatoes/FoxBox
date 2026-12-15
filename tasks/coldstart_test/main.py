#!/usr/bin/env python3
"""冷启动性能测试 - Python 入口脚本 (FoxBox API 集成)

对 HarmonyOS 应用执行自动化冷启动性能测试。每轮流程:
  1. 清理 Recent 后台任务栏 (UI 自动化呼出多任务并点击清理，防后台应用干扰)
  2. 强杀目标应用进程 (aa force-stop + kill -9 + pidof 校验)
  3. 部署 hiprofiler 配置并后台异步启动 Trace 录制 (含防自启前置强杀)
  4. 启动前截图
  5. 冷启动前提复核 (与录制存活校验同一往返: 目标进程复活即补完整强杀),
     启动应用 (aa start 或模拟点击)
  6. 首屏检测: 轮询 dumpLayout 搜索首屏关键词 (主页面检查)
  7. 首屏后截图
  8. 优雅停止 Trace (killall -2 hiprofiler_cmd, 仅发信号不等待)
  9. 落盘等待 + 设备端 gzip + 回传解压 + 转换分析归档 + 设备端清理:
     整体挪入后台任务与下一轮清理/强杀重叠; 下一轮启动录制前排空
     「设备静默门」(上轮 flush+gzip 完成信号), 保证启动→首帧窗口独享设备
 10. 每轮打印 [计时] 阶段耗时行, 便于定位剩余等待点

并发模型: 单一 asyncio 事件循环, 主线程全程不阻塞空转。
- 设备间并行: 每设备一条协程调度链; 设备内轮次流水线化 + 设备静默门;
  预检阶段 (调试属性/重连确认/应用列表) 亦并行。
- Recent 面板呼出路径按设备缓存成功项, 键盘组合键验证无效即永久剔除;
  导航键定位三级通道: 布局首选坐标 → 底栏三键 (右,左,中) 点击探测
  (键序无关, 免截屏) → 截屏底栏轮廓团块聚类定位 (兑底)。
- 所有 hdc / trace_streamer 命令走 asyncio 子进程, 等待期间事件循环
  可调度其他设备协程。
- CPU 密集/阻塞调用 (gunzip、zip 归档、sqlite trace 分析、FoxBox HTTP
  API、openpyxl 写盘、pip 导入检测) 投递 asyncio 线程池 (to_thread)。

参数说明:
  device_id:               JSON 数组字符串
  pkg_name:                app_entry 列表 (包名或 包名/入口Ability)
  iterations:              正式测试轮次
  test_mode:               迭代方式 (sequential / round_robin)
  launch_method:           启动方式 (aa_start / click)
  enable_warmup:           预热 (布尔)
  warmup_duration:         预热时长下限(秒, 默认10): 预热至少静置此时长;
                          开启首屏检测且命中晚于下限时延长到命中时刻,
                          上限取 min(首屏命中时刻, trace_duration)
  enable_round_reboot:     每轮/每应用完成后重启设备 (预热勾选时重启后自动补预热)
  trace_duration:          Trace 录制时长(秒)
  enable_stop_trace_early: 首屏命中即停录 (true=命中立即 SIGINT 停录;
                          false=持续录制到 trace_duration 到点自停)
  trace_post_wait_seconds: 落盘缓冲时长(秒)
  max_retries:             最大重试次数
  round_delay:             轮次间等待(秒)
  enable_screenshot:       截图并保存
  enable_gzip:             设备端 gzip 压缩后传输
  enable_anti_self_start:  防自启前置强杀
  enable_thermal_control:  温控保护
  thermal_threshold:       温度阈值(°C)
  outlier_threshold:       异常值变异系数(%)
  enable_coldstart_verify: 冷启动标志验证
  coldstart_flags:         冷启动标志 (首帧相关 trace 函数)
  enable_first_screen_detect: 首屏检测 (主页面检查)
  first_screen_keywords:  首屏关键词 (主页面关键词)
  post_script:            轮后处理脚本 (多行): 每轮 (含预热轮, 记 R0 且 trace
                          置空) 成功后执行; 正式轮在回传/分析完成后执行;
                          退出码非0 → 中断任务; 首行可用 #! 声明执行器
                          (cmd 等非#注释启动器的首行#也按注释剥离);
                          模板参数 {{device}}/{{pkg_name}}/{{trace}}/{{round}} 等,
                          同名 FOXBOX_* 环境变量同步注入;
                          高级: {{#if key}}…{{/if}}/[{{else}}…] 条件段,
                          key 为空整段 (含独占行) 忽略, 支持嵌套
  first_frame_rules:      多行逐应用首帧判定规则 '<pkg>: <method> [args] #备注'
                          method: bigger <ms>=首个dur≥ms的vsync帧 | max <N>=前N周期最大帧
                          | index <i>=第i周期(1基,first=首帧); 未写规则自动走现口径
                          pkg 支持 com.example.* 前缀通配与裸 '*' 兑底;
                          优先级: 后定义覆盖先定义 (倒序首个匹配);
                          先定义的精确规则被后定义通配符吞掉时解析期告警;
                          冷启动耗时与关键字截窗右端跟随所选周期终点
  stack_keywords:         堆栈关键字 (子串匹配; 仅统计主线程、「应用启动→首次vsync
                          发送完成」窗口内命中节点的 dur 区间并集, 嵌套/重叠
                          只计一次避免虚高; raw_ms 保留未去重直和供对账;
                          前导 * = 全程关键字, 不受截窗不限窗累计,
                          报表列名后缀「(全程)」, 不影响冷启动耗时;
                          [[state]] = 主线程执行状态耗时 (thread_state 表,
                          窗口=启动→首帧终点, running+runnable+sleep+…
                          ≈冷启动耗时; 别名 running/runnable(R,R+)/
                          sleep(S)/interrupt(D,D-IO,D-NIO), 也可直接写
                          库内状态码; 报表列名后缀「(状态)」)
  target_ark_prop:         调试属性检测 (persist.ark.properties 期望值，空=关闭)
  enable_auto_save_xlsx:   生成 Excel 报表
  enable_auto_save_json:   保存 JSON 原始数据
  log_level:               日志等级 (DEBUG/INFO/WARNING/ERROR)
"""

import sys
import json
import os
import re
import time
import fnmatch
import gzip
import shutil
import tempfile
import subprocess
import argparse
import asyncio
import logging
from datetime import datetime

# ── 日志规范化 (logging 桥接) ────────────────────────────────
# 所有输出统一经 logging: `时间 级别 [来源] 正文`, 与 task.json 的
# logFormatter 静态声明一一对应 (面板逐行解析重绘; task.log 保留原始行)。
# 既有 print() 调用零改动桥接入 logger: 常见中文标记映射级别,
# file=sys.stderr → ERROR; 自定义输出目标与 end= 特例透传。

_LOG = logging.getLogger("coldstart")
if not _LOG.handlers:
    _log_handler = logging.StreamHandler(sys.stdout)
    _log_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s",
                          datefmt="%H:%M:%S"))
    _LOG.addHandler(_log_handler)
_LOG.setLevel(logging.DEBUG)
_LOG.propagate = False

_PRINT = print

# 中文标记 → 日志级别 (print 桥接与 _log_multi 共用同一口径)。
_LOG_MARKERS = (
    ("[错误]", logging.ERROR), ("[失败]", logging.ERROR), ("[异常]", logging.ERROR),
    ("[警告]", logging.WARNING), ("[跳过]", logging.WARNING),
    ("[调试]", logging.DEBUG), ("[DEBUG]", logging.DEBUG),
)


def _scan_level(text: str, default: int) -> int:
    for marker, mlevel in _LOG_MARKERS:
        if marker in text:
            return mlevel
    return default


def _log_multi(header: str, *blocks: str, level: "int | None" = None) -> None:
    """整段多行内容作为一条 log record 输出 (绕开 print 桥的逐行拆分):
    脚本输出等希望保持单条、行结构可见的场景。level 缺省按正文标记
    推断 (默认 INFO); 空块自动丢弃, 纯空正文也入库 (仅头部一条)。"""
    parts = [header] + [b for b in blocks if b]
    text = "\n".join(parts)
    if level is None:
        level = _scan_level(text, logging.INFO)
    _LOG.log(level, text)


def print(*args, sep=" ", end="\n", file=None, flush=False):  # noqa: A001
    """print → logging 桥接: 单行进 logger, 保留原语义 (见上注)。"""
    if (file not in (None, sys.stdout, sys.stderr)) or (end and end != "\n"):
        return _PRINT(*args, sep=sep, end=end, file=file, flush=flush)
    text = sep.join(str(a) for a in args)
    level = _scan_level(text, logging.ERROR if file is sys.stderr else logging.INFO)
    # 多行文本(消息内嵌 \n, 如 print("\n==== 横幅 ===="))逐行拆分:
    # 一个物理行 = 一条 log record, 避免半截前缀行丢失格式导致面板解析失配;
    # 纯空白行 (print()) 不再入库。
    for line in text.splitlines():
        if line.strip():
            _LOG.log(level, line)


# ── PATH 引导 (仅追加末尾, 绝不前缀) ──────────────────────
# trace_streamer 随 FoxBox 打包在仓库 bin/<平台>/ 下: runner 跑任务时会将其
# 注入 PATH, CLI 直跑则没有, 此处自行补全。
# 教训 (实测): 必须**追加**而非前缀 —— bin/<平台>/hdc 是依赖 runner 提供
# libs/ 相对布局的 wrapper, CLI 直调报 "tool not found"; 若前缀会劫持 PATH 上
# 本来可用的 hdc, 导致全部命令失败、param 查询被误判为空而险些误写属性+重启设备。
# 若 trace_streamer 已可解析则完全不动 PATH。
def _bootstrap_path() -> None:
    bin_name = "trace_streamer.exe" if sys.platform.startswith("win") else "trace_streamer"
    try:
        if shutil.which(bin_name):
            return
        plat = ("windows" if sys.platform.startswith("win")
                else "mac" if sys.platform == "darwin" else "linux")
        cand = os.path.normpath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin", plat))
        if not os.path.isfile(os.path.join(cand, bin_name)):
            return
        parts = os.environ.get("PATH", "").split(os.pathsep)
        if cand in parts:
            return
        os.environ["PATH"] = (os.environ.get("PATH", "") + os.pathsep + cand).strip(os.pathsep)
        print(f"[环境] trace_streamer 不在 PATH, 已追加至末尾: {cand} (不影响 hdc 解析顺序)")
    except Exception as e:
        print(f"[环境] PATH 引导失败 (不阻断, convert_trace_to_db 内自有仓库 bin/ 兑底): {e}")


_bootstrap_path()


def script_version_info() -> str:
    """脚本版本 + 内容指纹: task.json version + main.py sha1/修改时间。

    实测教训: 仓库已改码但执行端仍跑旧副本, 排查极易误判 (曾对着旧代码的
    计时日志分析半日); 日志头部 [版本] 行凭 sha1 一眼对账。指纹不依赖手动
    递增版本号, 代码一改动即变化; 各部分取不到时以 "?" 降级, 不阻断任务。"""
    import hashlib
    task_dir = os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(task_dir, "task.json"), "r", encoding="utf-8") as f:
            ver = str(json.load(f).get("version", "?"))
    except Exception:
        ver = "?"
    self_path = os.path.abspath(__file__)
    try:
        with open(self_path, "rb") as f:
            digest = hashlib.sha1(f.read()).hexdigest()[:10]
        mtime = datetime.fromtimestamp(os.path.getmtime(self_path)).strftime("%Y-%m-%d %H:%M:%S")
    except OSError:
        digest, mtime = "?", "?"
    return f"v{ver}  {os.path.basename(self_path)} sha1:{digest}  修改:{mtime}"


# ── FoxBox API helpers ────────────────────────────────────────────
API_PORT = os.environ.get("FOXBOX_API_PORT", "")
TASK_ID = os.environ.get("FOXBOX_TASK_ID", "")
BASE_URL = f"http://127.0.0.1:{API_PORT}" if API_PORT else ""
# 最近一次 api_post 失败原因 (供输出目录重试等场景打印); 成功时清空。
_API_LAST_ERR = ""


def api_post(path: str, data: dict):
    """Send a POST to the FoxBox API (best-effort). Returns parsed JSON or None.
    同步阻塞版: 仅供 to_thread 投递调用, 协程内请勿直接调用 (最长 3s 超时)。
    失败原因留在 _API_LAST_ERR —— 旧实现全部静默吞掉, 「输出目录申请失败」
    事故排查时毫无线索, 现留痕供上层打印。"""
    global _API_LAST_ERR
    if not BASE_URL:
        _API_LAST_ERR = "API 服务不可用 (FOXBOX_API_PORT 未注入)"
        return None
    try:
        import urllib.request as ur
        body = json.dumps(data).encode("utf-8")
        req = ur.Request(
            f"{BASE_URL}{path}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with ur.urlopen(req, timeout=3) as resp:
            out = json.loads(resp.read().decode("utf-8"))
        _API_LAST_ERR = ""
        return out
    except Exception as e:
        _API_LAST_ERR = f"{type(e).__name__}: {e}"
        return None  # API is optional; don't fail the task


def _http_get_json(url: str, timeout: int = 2) -> dict:
    """Blocking GET returning parsed JSON (供 to_thread 投递)。"""
    import urllib.request as ur
    with ur.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ── 进度消息脱敏: 进度条/任务卡片不得出现包名 ─────────────────
# 包名按本次运行参数顺序替换为「应用N」别名; 仅作用于 report_progress 的
# step 文案, 任务日志输出不受影响(保留全名便于排查)。
_PKG_ALIASES: dict[str, str] = {}


def register_pkg_aliases(pkgs: list) -> None:
    for i, p in enumerate(pkgs):
        p = str(p).strip()
        if p and p not in _PKG_ALIASES:
            _PKG_ALIASES[p] = f"应用{i + 1}"


# 显示名映射 (bm dump labels, preflight 统一拉取): 进度文案优先展示真实应用名,
# 无标签时回落「应用N」别名; 裸包名始终会被下方 redact_pkgs 接管脱敏。
_PKG_LABELS: dict[str, str] = {}


def app_display_name(pkg: str) -> str:
    label = (_PKG_LABELS.get(pkg) or "").strip()
    if label:
        return label
    return _PKG_ALIASES.get(pkg) or pkg


def redact_pkgs(msg: str) -> str:
    # 长包名优先替换, 避免前缀重叠的包互串
    for pkg, alias in sorted(_PKG_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if pkg in msg:
            msg = msg.replace(pkg, alias)
    return msg


async def report_progress(step: str = "", progress: int = 0):
    await asyncio.to_thread(
        api_post, f"/api/task/{TASK_ID}/progress",
        {"step": redact_pkgs(step), "progress": progress})


async def set_output(max_tries: int = 6, delay: float = 2.0) -> str:
    """申请本次运行的专属输出目录。后端按任务模板 id 自动创建
    <exe>/data/output/<模板id>.<随机后缀> 并与 TASK_ID 绑定, 重复请求返回同一
    目录 (幂等, 不重复创建); 成功返回路径, 失败返回 '' (调用方本地兑底)。

    失败带原因并重试 (「输出目录乱落任务目录」事故根因): 后端旧版在 spawn
    之后才注册任务 meta, 脚本首个 /output 可能撞上「任务不存在或已退出」
    竞态; 另有 urlopen 3s 超时的瞬时失败。旧实现单次失败即静默换固定名
    兑底目录, 既看不出原因也丢工作台绑定。现最多重试 max_tries 次,
    全部失败才兑底 (原因已逐次打印)。"""
    if not BASE_URL or not TASK_ID:
        return ""  # CLI 直跑/无 API: 直接由调用方兑底
    last_err = ""
    for attempt in range(1, max_tries + 1):
        resp = await asyncio.to_thread(
            api_post, f"/api/task/{TASK_ID}/output", {})
        if isinstance(resp, dict) and resp.get("ok"):
            path = str(resp.get("path") or "")
            if path:
                return path
            last_err = "响应缺 path 字段"
        elif isinstance(resp, dict):
            last_err = str(resp.get("error") or "ok=false")
        else:
            last_err = _API_LAST_ERR or "API 无响应/不可达"
        if attempt < max_tries:
            print(f"   [输出目录] 第 {attempt}/{max_tries} 次申请失败 ({last_err}), "
                  f"{delay:.0f}s 后重试...")
            await asyncio.sleep(delay)
    print(f"[警告] 输出目录 API 申请失败 ({max_tries} 次, {last_err}), 将使用本地兑底目录")
    return ""


async def register_actions(actions: list):
    await asyncio.to_thread(
        api_post, f"/api/task/{TASK_ID}/actions", {"actions": actions})


# ── 任务卡片控制按钮: 跳过当前应用 / 终止测试 ────────────────
# 执行期注册常驻按钮 (skip_current_app / abort_test), 后台轮询器消费点击。
# 与工作台「停止」(直接杀进程、无报告) 的关键区别: 终止测试 = 取消在途轮次、
# 打断调度/重连等待后, 仍走正常收尾 (限时回传 → 清理设备残留 → 生成测试报告),
# 已完成轮次数据不丢。
#   跳过: 对每台设备「当前正测应用」生效 —— 中止其中途轮次并跳过该应用全部
#         剩余轮次; 恰在轮次间隙按下则作用于下一应用。
_ABORT_EVT = asyncio.Event()
_SKIPPED_APPS: set[tuple[str, str]] = set()   # (device_id, pkg) 剩余轮次整体跳过
_SKIP_PENDING_NEXT: set[str] = set()          # 间隙收到跳过的设备, 作用于下一应用
_current_round: dict[str, tuple[str, "asyncio.Task[dict]"]] = {}  # did -> (pkg, 轮次 task)
_sched_devices: list[str] = []                # 参与调度的设备 (跳过间隙语义用)
_persistent_actions: list[dict[str, str]] = []


async def set_persistent_actions(actions: list):
    """更新任务卡片常驻按钮集并立即重新注册。"""
    global _persistent_actions
    _persistent_actions = list(actions)
    await register_actions(list(_persistent_actions))


def _with_persistent(temp_actions: list) -> list:
    """临时按钮 (如断连确认) 与常驻按钮合并注册, 互不顶掉。"""
    return list(_persistent_actions) + list(temp_actions)


def _ui_on_skip():
    hit = False
    for did, (app, task) in list(_current_round.items()):
        _SKIPPED_APPS.add((did, app))
        if task is not None and not task.done():
            task.cancel()
        print(f"   [按钮] 跳过当前应用: {app_display_name(app)} "
              f"(设备 …{did[-6:]}, 在途轮次中止, 剩余轮次跳过)")
        hit = True
    if not hit:
        # 轮次间隙: 下一应用进入即跳过
        _SKIP_PENDING_NEXT.update(_sched_devices)
        print("   [按钮] 当前无在途轮次, 跳过指令将于各设备下一应用生效")


def _ui_on_abort():
    if _ABORT_EVT.is_set():
        return
    _ABORT_EVT.set()
    for did, (app, task) in list(_current_round.items()):
        if task is not None and not task.done():
            task.cancel()
    print("   [按钮] 终止测试: 中止在途轮次, 随即限时收尾并生成测试报告...")


async def _ui_action_poller():
    """轮询消费 skip/abort 按钮点击 (仅 API 模式; 与确认按钮轮询互不干扰)。"""
    pairs = (("skip_current_app", _ui_on_skip), ("abort_test", _ui_on_abort))
    while True:
        await asyncio.sleep(1.5)
        for aid, fn in pairs:
            try:
                data = await asyncio.to_thread(
                    _http_get_json,
                    f"{BASE_URL}/api/task/{TASK_ID}/action_clicked?action_id={aid}")
            except Exception:
                continue
            if isinstance(data, dict) and data.get("clicked"):
                fn()
        if _ABORT_EVT.is_set():
            return


async def _sleep_or_abort(seconds: float):
    """可被终止按钮打断的等待 (轮间隙/重试间隔)。"""
    if seconds <= 0 or _ABORT_EVT.is_set():
        return
    try:
        await asyncio.wait_for(_ABORT_EVT.wait(), seconds)
    except asyncio.TimeoutError:
        pass


def _stdio_confirm(label: str, timeout: int, poll_interval: int) -> str:
    """无 FoxBox API 服务 (CLI 直跑) 时的 stdio 交互兑底:
    提示打印到 stdout, 在 stdin 上等用户回车确认 (q+回车放弃)。

    用 select 分片等待以便尊重超时; Windows 上 select 不支持控制台
    stdin 时退回阻塞 readline。返回四态字符串:
      confirmed   用户回车确认
      abort       用户明确输入 q 放弃
      timeout     等待超时 (调用方可选择重新通知继续等, 不直接终止)
      unreachable stdin 为 EOF (非交互重定向), 无人可问, 应立即止损。"""
    print(f"   [交互] {label}")
    print(f"   [交互] 按回车继续 / 输入 q 回车放弃 (最长等待 {timeout}s)")
    deadline = time.monotonic() + timeout
    try:
        import select
    except ImportError:
        select = None
    while True:
        remain = deadline - time.monotonic()
        if remain <= 0:
            print("   [交互] 本轮等待确认超时。")
            return "timeout"
        if select is not None:
            try:
                readable, _, _ = select.select([sys.stdin], [], [],
                                               min(poll_interval, remain))
            except (OSError, ValueError):
                select = None  # 不可选 (如 Windows 控制台), 转阻塞读
                continue
            if not readable:
                continue
        line = sys.stdin.readline()
        if not line:
            print("   [交互] 标准输入已关闭 (非交互环境), 无人可确认。")
            return "unreachable"
        if line.strip().lower() in ("q", "quit", "n", "no"):
            print("   [交互] 用户选择放弃。")
            return "abort"
        return "confirmed"


async def wait_for_confirmation(action_id: str, label: str, timeout: int = 1800,
                               poll_interval: int = 3) -> str:
    """Notify the user and wait until they click the confirmation button.

    Registers a `notify` action: the frontend surfaces it as a notification
    with an embedded button (not on the task card). Polls the
    `action_clicked` endpoint until the user clicks it (or timeout elapses).
    轮询在 asyncio 上用 sleep 让出事件循环, 等待期间其他设备协程照常推进。
    Always unregisters the action when the wait ends, so a stale
    button/notification can never linger on the card.

    返回 (取代旧 bool, 便于调用方区分「超时」与「放弃」):
      API 路径:  "confirmed" | "timeout"
      stdio 路径: "confirmed" | "abort" | "timeout" | "unreachable"

    无 API 服务 (未注入 FOXBOX_API_PORT, CLI 直跑) 时改走 stdio 交互:
    旧实现下 API 通道静默失效, 会空转轮询直到超时, 永远无人可点。
    """
    if not BASE_URL:
        # 阻塞式 stdin 等待投递线程池, 不卡事件循环 (重连提示已持锁串行)
        return await asyncio.to_thread(_stdio_confirm, label, timeout,
                                       poll_interval)
    await register_actions(_with_persistent([{"id": action_id, "label": label,
                                              "icon": "play_arrow", "notify": True}]))
    url = f"{BASE_URL}/api/task/{TASK_ID}/action_clicked?action_id={action_id}"
    elapsed = 0
    confirmed = False
    while elapsed < timeout:
        if _ABORT_EVT.is_set():
            break
        try:
            data = await asyncio.to_thread(_http_get_json, url)
            if data.get("clicked"):
                confirmed = True
                break
        except Exception:
            pass
        await asyncio.sleep(poll_interval)
        elapsed += poll_interval
    # 无论确认还是超时，都注销确认按钮/通知：避免用户点击后（或等待超时后）
    # 残留一个无效的继续按钮；常驻控制按钮 (跳过/终止) 保留。
    await register_actions(list(_persistent_actions))
    return "confirmed" if confirmed else "timeout"
    return confirmed


# ── HDC helpers ──────────────────────────────────────────────────
# hdc is on PATH (xdb_agent wrapper). XDB_HDC_PREFIX is auto-prepended by the
# wrapper for remote server mode, so Python scripts call `hdc` directly.

async def _run_cmd(argv: list, timeout: int) -> tuple:
    """asyncio 子进程执行并捕获输出: 等待期间事件循环可调度其他设备协程,
    主线程不再阻塞空转。返回 (returncode, stdout, stderr) (UTF-8 replace
    解码, 避免设备二进制输出在 Windows GBK 默认编码下炸裂); 超时杀进程
    并回收, 返回 (-1, "", "...超时")。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        return -1, "", f"{argv[0]} 命令未找到，请确认已安装并在 PATH 中"
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.communicate()  # 回收, 避免僵尸进程
        return -1, "", f"{argv[0]} 命令超时"
    out = (out_b or b"").decode("utf-8", "replace")
    err = (err_b or b"").decode("utf-8", "replace")
    return proc.returncode, out, err


async def run_hdc(device_id: str, args: list, timeout: int = 120) -> tuple:
    """Run an hdc command and return (returncode, stdout, stderr)."""
    return await _run_cmd(["hdc", "-t", device_id] + list(args), timeout)


# ── hdc 文件传输 ASCII 中转 ────────────────────────────────
# 实测致命教训: hdc file send/recv **不支持含中文(非 ASCII)的本地路径**,
# 而 FoxBox 输出目录按任务名创建 (常为中文), 配置文件下发因此静默失败 →
# 录制进程读不到配置启动失败 → 直到回传阶段才暴雲。本地路径非 ASCII 时,
# 收发一律经纯 ASCII 临时中转文件过渡再搬回原位, 对调用方透明。
_ASCII_RELAY_SEQ = [0]


def _ascii_tmp_dir() -> str:
    """选第一个真实存在且路径全 ASCII 的候选目录 (系统临时目录 → 仓库 tmp/ →
    当前目录); 均不可用时抛错并列出候选, 避免把含糊错误留给 hdc。"""
    candidates = [
        tempfile.gettempdir(),
        os.path.normpath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "..", "tmp")),
        os.getcwd(),
    ]
    for d in candidates:
        try:
            rd = os.path.realpath(d)
        except OSError:
            continue
        if not rd.isascii():
            continue
        try:
            os.makedirs(rd, exist_ok=True)
        except OSError:
            continue
        return rd
    tried = "; ".join(os.path.realpath(c) for c in candidates)
    raise RuntimeError(f"无纯 ASCII 路径的本地临时目录可用于 hdc 文件中转 (候选: {tried})")


def _ascii_relay_local_path(local_path: str) -> str:
    """生成与 local_path 同后缀风格的纯 ASCII 中转文件路径 (唯一命名防串)。"""
    _ASCII_RELAY_SEQ[0] += 1
    base = os.path.basename(local_path).encode("ascii", "ignore").decode("ascii") or "file"
    return os.path.join(
        _ascii_tmp_dir(),
        f"hdc_relay_{os.getpid()}_{int(time.time() * 1000)}_{_ASCII_RELAY_SEQ[0]}_{base}")


async def run_hdc_file_recv(device_id: str, remote_path: str, local_path: str) -> tuple:
    """Run `hdc -t <device_id> file recv <remote> <local>`.
    本地路径含非 ASCII 时先收到中转文件再搬回原位 (hdc 不支持中文本地路径)。"""
    if local_path.isascii():
        return await _run_cmd(
            ["hdc", "-t", device_id, "file", "recv", remote_path, local_path], 300)
    try:
        relay = _ascii_relay_local_path(local_path)
    except RuntimeError as e:
        return -1, "", str(e)
    try:
        rc, out, err = await _run_cmd(
            ["hdc", "-t", device_id, "file", "recv", remote_path, relay], 300)
        if rc == 0 and os.path.exists(relay):
            try:
                os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
                shutil.move(relay, local_path)  # 跨盘符时自动退化为复制+删除
            except OSError as e:
                return -1, out, f"回传中转落位失败 ({e}): {local_path}"
        return rc, out, err
    finally:
        _safe_remove(relay)


async def run_hdc_file_send(device_id: str, local_path: str, remote_path: str) -> tuple:
    """Run `hdc -t <device_id> file send <local> <remote>`.
    本地路径含非 ASCII 时先复制到纯 ASCII 中转文件再下发 (hdc 不支持中文本地路径)。"""
    if not os.path.isfile(local_path):
        return -1, "", f"本地文件不存在: {local_path}"
    if local_path.isascii():
        return await _run_cmd(
            ["hdc", "-t", device_id, "file", "send", local_path, remote_path], 300)
    try:
        relay = _ascii_relay_local_path(local_path)
        shutil.copyfile(local_path, relay)
    except (RuntimeError, OSError) as e:
        return -1, "", f"下发中转失败 (复制到 ASCII 临时文件): {e}"
    try:
        return await _run_cmd(
            ["hdc", "-t", device_id, "file", "send", relay, remote_path], 300)
    finally:
        _safe_remove(relay)


# ── Param parsing helpers ────────────────────────────────────


def _as_bool(value, default: bool = False) -> bool:
    """布尔参数稳健解析: nargs/json 模式下可能以字符串 "true"/"false" 抵达,
    直接 bool("false") 会得到 True (经典陷阱), 统一按字符串形态识别。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in ("true", "1", "yes", "y", "on"):
        return True
    if s in ("false", "0", "no", "n", "off", ""):
        return False
    return default


def parse_json_array(value) -> list:
    """Normalize a list param to a list of strings.

    兼容三种来源：nargs 模式的 argv 列表、json 模式的 JSON 数组字符串、
    以及逗号分隔/单值的兑底解析。"""
    if isinstance(value, (list, tuple)):
        # nargs 展开后元素仍可能是 JSON 数组字符串 (如 --device_id '["x"]'):
        # 需逐个再解一次, 否则字面带括号引号的串会被当作单个 ID。
        out = []
        for x in value:
            x = str(x).strip()
            if not x:
                continue
            if x.startswith("["):
                try:
                    inner = json.loads(x)
                except (json.JSONDecodeError, TypeError):
                    inner = None
                if isinstance(inner, list):
                    out += [str(v).strip() for v in inner if str(v).strip()]
                    continue
            out.append(x)
        return out
    if not value:
        return []
    try:
        arr = json.loads(value)
        if isinstance(arr, list):
            return [str(x) for x in arr if x]
        return [str(arr)]
    except (json.JSONDecodeError, TypeError):
        if "," in value:
            return [v.strip() for v in value.split(",") if v.strip()]
        return [value.strip()] if value.strip() else []


# ── Device paths ─────────────────────────────────────────────
# 测试期间屏幕超时覆写值 (ms): 10 分钟。不用更长值是因为系统会周期性
# 自发下发短覆写并在过期时踩掉本覆写, 实际靠看门狗续期维持, 10min 已
# 覆盖单轮时长且对设备更温和。
SCREEN_TIMEOUT_OVERRIDE_MS = "600000"

# 设备端临时文件目录。具体路径全部按轮构造 (见 run_one_round): trace/config/
# 截图均以微秒级时间戳唯一命名, 使「上一轮后台回传任务」与「下一轮串行流程」
# 可安全并行——后台只回传/删除自己本轮的文件。
REMOTE_TMP_DIR = "/data/local/tmp"

# 录制武装等待 (s): hiprofiler_cmd 启动后 ftrace 插件需 1~2s 才能把 hitrace
# 分类 (含 ark) 下发到设备端采集器。实测教训: 部署后仅 0.4s 即拉起应用,
# 应用进程在开关未生效时创建 → 全程不吐 Instantiate/LoadJSPandaFileSecure
# 启动打点 (关键字耗时恒为 0); 等待 ≥1.5s 后拉起则打点齐全 (137+ 条)。
# 故拉起前固定等待本时长, 让计时窗口从「录制真正就绪」后开始。
TRACE_ARM_DELAY = 2.0


# ── Cold start flow ──────────────────────────────────────────────

async def list_devices() -> str:
    """Return raw stdout of `hdc list targets`."""
    # 120s 预算: 与内核设备列表同口径, 拥塞远程服务器下避免误判断连
    rc, out, err = await _run_cmd(["hdc", "list", "targets"], 120)
    if rc != 0:
        print(f"[警告] 列举设备失败: {err}")
    return out


async def device_online(device_id: str) -> bool:
    """True if the given device id is present in `hdc list targets`."""
    return device_id in await list_devices()


# 断连重连提示锁 (asyncio 版, 首次使用时在运行中的循环上创建):
# 多设备并行预检/运行时, 同一时刻只弹一个「点击继续」通知
# (通知按钮是任务级单例, 并发注册会互相顶掉)。
_reconnect_lock = None


def _get_reconnect_lock() -> "asyncio.Lock":
    global _reconnect_lock
    if _reconnect_lock is None:
        _reconnect_lock = asyncio.Lock()
    return _reconnect_lock


# 断连静默恢复等待 (用户约定): 检出断开后先轮询 120s 等设备自行上线
# (瞬时断连多为 USB 抖动/hdc 重枚举/设备自恢复), 超时未检到设备
# 才请求人工确认。等待不持提示锁, 多设备并行各自轮询各自恢复。
_DISCONNECT_QUIET_WAIT = 120
_DISCONNECT_QUIET_POLL = 5


async def _wait_device_online_quiet(device_id: str, max_wait: int) -> bool:
    """断连后静默轮询 device_online, 命中即提前返回; 仅周期心跳打印防日志静默。"""
    waited = 0
    while waited < max_wait:
        await asyncio.sleep(_DISCONNECT_QUIET_POLL)
        waited += _DISCONNECT_QUIET_POLL
        if _ABORT_EVT.is_set():
            return False
        try:
            if await device_online(device_id):
                print(f"   [断连] 设备已自行恢复在线 (等待 {waited}s), 无需人工确认")
                return True
        except Exception:
            pass
        if waited % 30 == 0 and waited < max_wait:
            print(f"   [断连] 静默等待设备自行重连... ({waited}s/{max_wait}s)")
    return False


async def ensure_device_connected(device_id: str, context: str = "") -> bool:
    """Wait until the device is online again, prompting the user via a
    notification button (API) or stdio prompt (CLI) if it's disconnected.

    检出断开先静默轮询 _DISCONNECT_QUIET_WAIT 秒等设备自行重连,
    超时仍未上线才弹人工确认 (用户约定)。等待确认超时**不直接终止**:
    每轮超时后重新发送通知继续等待, 直到用户确认或明确放弃
    (旧实现超时即判负, 无人盯屏时整场测试被掉)。仅当用户放弃
    (abort)、无交互通道 (unreachable, 无人可问) 或静默等待期间点了
    终止才返回 False。`context` 会出现在提示里。等待仅挂起本协程,
    其他设备协程不受影响。"""
    if await device_online(device_id):
        return True
    if await _wait_device_online_quiet(device_id, _DISCONNECT_QUIET_WAIT):
        return True
    if _ABORT_EVT.is_set():
        print("[断连] 用户点击终止测试, 不再等待重连确认。")
        return False
    async with _get_reconnect_lock():
        # 排队等锁期间可能已被别的协程确认重连: 先复查再弹提示
        if await device_online(device_id):
            return True
        attempt = 0
        while True:
            if _ABORT_EVT.is_set():
                print("[断连] 用户点击终止测试, 不再等待重连确认。")
                return False
            attempt += 1
            tag = "" if attempt == 1 else f" (第 {attempt} 次等待)"
            msg = (f"设备 {device_id} 已断连"
                   f"{(' (' + context + ')') if context else ''}，"
                   f"确认连接后点击继续{tag}")
            print(f"[断连] {msg}")
            await report_progress(f"设备断连: {context or device_id}", 0)
            res = await wait_for_confirmation("device_reconnect", msg,
                                              timeout=3600)
            if res == "abort":
                print("[断连] 用户确认放弃, 结束该设备/本轮。")
                return False
            if res == "unreachable":
                print("[断连] 无交互通道 (非静默等待), 无法人工确认, 放弃。")
                return False
            if res == "confirmed":
                # 给用户插拔/重联留缓冲, 再复查真实在线状态
                await asyncio.sleep(2)
                if await device_online(device_id):
                    return True
                print("   [断连] 已确认但设备仍未在线, 继续等待下一轮确认..."
                      )
                continue
            # timeout: 按要求重新通知继续等; 顺便复查是否已自行恢复
            print("   [断连] 本轮等待超时, 不终止测试: 重新发送通知继续等待。")
            if await device_online(device_id):
                print("   [断连] 设备已自行恢复在线, 继续。")
                return True
            # 短暂退避后进入下一轮通知, 防极端情况下循环刷通知
            await asyncio.sleep(5)


async def force_stop_and_kill_app(device_id: str, pkg_name: str, light: bool = False):
    """多重强杀与 PID 校验，确保应用完全处于物理冷启动状态。

    light=True 用于防自启二度强杀: 完整校验环刚在本轮开头跑过,
    这里只需 force-stop + 残留 kill -9, 省掉重复的二次校验与 sleep。"""
    print(f"-> 开始强杀应用 {pkg_name}...")

    # 1. 第一轮 aa force-stop 软杀
    await run_hdc(device_id, ["shell", "aa", "force-stop", pkg_name])

    # 2. 检测存活的 PID 并进行 kill -9 强杀
    rc, stdout, _ = await run_hdc(device_id, ["shell", "pidof", pkg_name])
    pids = stdout.strip().split()
    if pids:
        print(f"   [清理] 发现存活 PID: {pids}，执行 kill -9 强杀...")
        for pid in pids:
            if pid.isdigit():
                await run_hdc(device_id, ["shell", "kill", "-9", pid])
        await asyncio.sleep(1.0)
    else:
        print("   [清理] 目标应用进程已完全干净退出。")
    if light:
        # 防自启二度强杀: 完整校验环刚在本轮开头跑过, 快速一遍即返回
        return
    if not pids:
        # 首轮 pidof 已验证进程干净: 二轮 aa force-stop + pidof 属重复检测,
        # 直接返回 (省 ~2 次往返/轮)。仅当首轮抓到残留并强杀过, 才需二轮
        # 复核防复活。
        return

    # 3. 第二轮 aa force-stop 保险
    await run_hdc(device_id, ["shell", "aa", "force-stop", pkg_name])

    # 4. 第二轮 pidof 残留检测与最终强杀
    rc, stdout2, _ = await run_hdc(device_id, ["shell", "pidof", pkg_name])
    remaining_pids = stdout2.strip().split()
    if remaining_pids:
        print(f"   [清理] 仍有残留 PID: {remaining_pids}，执行二次强制强杀...")
        for pid in remaining_pids:
            if pid.isdigit():
                await run_hdc(device_id, ["shell", "kill", "-9", pid])
        await asyncio.sleep(0.5)
    else:
        print("   [清理] 二轮复核: 无残留/复活进程。")


async def dump_layout(device_id: str) -> str:
    """获取当前屏幕的 UI 布局 JSON。部分固件 dumpLayout 返回 'saved to:' 文件
    路径，需二次 cat 取回并删除临时文件。"""
    rc, lay, _ = await run_hdc(device_id, ["shell", "uitest", "dumpLayout"])
    if "saved to:" in (lay or ""):
        rf = lay.split("saved to:")[1].strip().splitlines()[0]
        rc, lay, _ = await run_hdc(device_id, ["shell", "cat", rf])
        # 临时文件清理后台化: 实测慢设备每次 hdc 往返 ~1.5-2s, dumpLayout 高频调用
        # (面板链/首屏轮询) 不该为一次 rm 阻塞; 失败仅残留设备端临时文件, 无害。
        _spawn_bg(run_hdc(device_id, ["shell", "rm", rf], timeout=30),
                  name=f"dump-rm-{device_id[-6:]}")
    return lay or ""


async def _poll_first_screen(device_id: str, keywords: str, max_polls: int = 30,
                            interval: float = 0.5, deadline: float = 0) -> bool:
    """轮询 dumpLayout 搜索首屏关键词, 命中即返回 True (不再白等),
    预算耗尽返回 False。测试轮与预热轮共用。轮询间隙 await 让出循环;
    间隔收紧到 0.5s (dumpLayout 往返本身是大头, 固定长 sleep 纯白耗)。

    deadline>0 为 time.monotonic() 绝对截止点 (调用方传 trace 录制自停时刻 =
    录制启动+trace_duration): 关键词不匹配应用界面时, 30 轮次数预算会被整轮
    打满 (实测手机 ~53s / 平板 ~93s 每轮), 首屏不命中时的重试等待总时长
    不得越过 trace 任务总时长本身; 传 0 则仅受次数预算限制。"""
    kws = [k.strip() for k in (keywords or "").split(",") if k.strip()]
    if not kws:
        return False
    for _ in range(max(1, max_polls)):
        lay = await dump_layout(device_id)
        if lay and any(k in lay for k in kws):
            return True
        if deadline and time.monotonic() >= deadline:
            return False
        await asyncio.sleep(interval)
    return False


def find_recents_trash_point(layout_json: str, w: int, h: int):
    """在 Recent 面板的 dumpLayout JSON 树中用 L1 距离定位“一键清理”垃圾桶。

    候选: 屏幕底部区域 (中心 y > 0.8h) 的可点击节点，文本/描述含
    “清除/清空/clear” 的节点优先；取距底部中轴锤点 (w/2, 0.93h) L1 距离最小
    者。无候选时返回 None (由调用方回退到默认坐标)。
    """
    try:
        data = json.loads(layout_json)
    except Exception:
        return None
    ax, ay = w / 2.0, h * 0.93
    bounds_re = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")

    def walk(node):
        attrs = node.get("attributes") or {}
        m = bounds_re.search(attrs.get("bounds", "") or "")
        if m:
            x1, y1, x2, y2 = map(int, m.groups())
            cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            if h * 0.8 < cy < h and 0 < cx < w:
                text = ((attrs.get("text") or "") + (attrs.get("description") or "")).lower()
                clickable = str(attrs.get("clickable", "")).lower() == "true"
                has_keyword = any(k in text for k in ("清除", "清空", "clear"))
                if clickable or has_keyword:
                    score = abs(cx - ax) + abs(cy - ay)
                    yield (0 if has_keyword else 1, score, int(cx), int(cy))
        for child in node.get("children") or []:
            if isinstance(child, dict):
                yield from walk(child)

    try:
        candidates = sorted(walk(data if isinstance(data, dict) else {}))
    except Exception:
        return None
    if not candidates:
        return None
    _, _, cx, cy = candidates[0]
    return cx, cy


# 最近任务面板特征: 新版 sceneboard 有 Recent* 专用 key; 老版 com.ohos.launcher
# 的面板无任何特征命名, 需配合结构启发式 (见 recents_panel_open)。
_RECENT_PANEL_RE = re.compile(
    r'"key":"(?:RecentClearAllView|RecentTitleView|RecentEventView|RecentEmptyView)')
# 老版 launcher 的最近任务页特征 (真机采样 layout_170894091075.json:
# launcher 窗口 pagePath=pages/RecentView; 仅部分发行版有, 作辅助正向信号)
_RECENT_PAGE_RE = re.compile(r'"pagePath":\s*"pages/RecentView')
# 桌面布局特征 (新版 SCBDesktop_* / 老版 PageDesktopLayout): 用于结构启发
# 判面板时排除"仍在桌面"的误报 (桌面上 ListItem+底部可点击节点很常见)。
_DESKTOP_RE = re.compile(r'"key":"[^"]*[Dd]esktop')
_BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
# 经典导航栏"最近任务"键在 text/description/key 中的特征词 (小写匹配)
_RECENT_BTN_KEYS = ("最近", "多任务", "recent", "overview", "app_switch", "appswitch")
# 导航栏坐标缓存: device_id -> 最近任务键坐标。首次解析命中后复用;
# 使用前先用 nav_btn_current 验证当前可见, 点击后验证失败则丢弃重探。
_recent_btn_cache: dict[str, tuple] = {}

# 坐标来自图像匹配的设备集合: 该类设备布局中导航键无明显特征,
# 跳过 nav_btn_current 的布局校验, 仅以「尝试→面板出现」为判据。
_recent_btn_imgcoord = set()

# OpenCV 可用性三态进程级缓存: None=未探测 / True / False。
_cv2_ready = None

# Recent 呼出成功路径缓存: device_id -> 上次成功的尝试序号
# (0=A 组合键, 1=B 导航栏, 2=C 手势上滑, 3=D 上滑停顿)。真机实测
# 每台设备的可用路径稳定: 无缓存时每条呼出链都从 A 开始, 在 A 无效的
# 设备上每轮白耗一次 ensure_home+注入+sleep+dumpLayout (~5~10s)。
_recents_attempt_cache: dict[str, int] = {}

# 已验证无效路径剔除表: device_id -> 序号集合。键盘组合键属设备/版本
# 能力问题, 验证失败后本进程内永久剔除, 后续轮不再重复尝试;
# 其余路径失败可能为瞬态 (如导航栏被沉浸隐藏), 不剔除。
_recents_dead_methods = {}


def layout_nodes(layout_json: str):
    """遍历 dumpLayout JSON 树, 产出 (x1, y1, x2, y2, attrs, bundle)。

    bundle 为最近祖先的 bundleName (窗口归属, 子节点不一定重复携带)。
    真机实测: 老版 (OpenHarmony) 三键导航栏归 com.ohos.systemui,
    新版 (HarmonyOS NEXT) 导航栏/桌面/Recent 面板均属 com.ohos.sceneboard,
    因此窗口归属只能作为辅助信号, 不作硬性条件。解析失败则产出空。"""
    try:
        data = json.loads(layout_json)
    except Exception:
        return
    if not isinstance(data, dict):
        return

    def walk(n, ctx):
        attrs = n.get("attributes") or {}
        ctx = attrs.get("bundleName") or ctx
        m = _BOUNDS_RE.search(attrs.get("bounds", "") or "")
        if m:
            x1, y1, x2, y2 = map(int, m.groups())
            yield x1, y1, x2, y2, attrs, ctx
        for c in n.get("children") or []:
            if isinstance(c, dict):
                yield from walk(c, ctx)

    yield from walk(data, "")


_DOCK_HINT_RE = re.compile(r"dock|hotseat", re.I)
_NAV_HINT_RE = re.compile(r"nav", re.I)


def _bottom_nav_clusters(layout_json: str, w: int, h: int) -> list:
    """结构启发式检测三键导航栏 (返回/桌面/多任务), 返回按 x 排序的中心点
    列表, 不命中返回 []。

    依据桌面布局的实测不变式: 在桌面时, 贴住屏幕底边的窗口有且仅有
    任务栏, 且窗口归属 com.ohos.systemui。因此候选组必须同时满足:
      1) 几何: 贴底恰好 3 个等距同尺寸节点;
      2) 归属: 窗口 bundle 含 systemui, 或节点 key/id/desc 含 'nav' 提示
         (兼容厂商改名分支) —— 其他归属 (如 launcher 的 3 图标 dock 若
         贴底) 一律拒绝;
      3) 含 dock/hotseat 提示的节点直接排除。
    不满足则宁可漏报 (由调用方回落手势路径), 不误点。"""
    groups: dict[str, dict[int, tuple]] = {}
    for x1, y1, x2, y2, a, ctx in layout_nodes(layout_json):
        if y2 < h - 3:  # 必须贴住屏幕底边
            continue
        wd, ht = x2 - x1, y2 - y1
        if not (0.08 * w <= wd <= 0.35 * w and 0.03 * h <= ht <= 0.15 * h):
            continue
        meta = ((a.get("key") or "") + "|" + (a.get("id") or "") + "|" +
                (a.get("description") or ""))
        if _DOCK_HINT_RE.search(meta):
            continue
        clusters = groups.setdefault(ctx or "?", {})
        clusters.setdefault(round((x1 + x2) / 2),
                            (round((y1 + y2) / 2), bool(_NAV_HINT_RE.search(meta))))
    best = None
    for ctx, clusters in groups.items():
        xs = sorted(clusters)
        if len(xs) != 3 or abs((xs[1] - xs[0]) - (xs[2] - xs[1])) > 10:
            continue
        is_systemui = "systemui" in ctx.lower()
        has_nav_hint = any(clusters[x][1] for x in xs)
        if not (is_systemui or has_nav_hint):
            continue
        centers = [(x, clusters[x][0]) for x in xs]
        prio = 0 if is_systemui else 1
        if best is None or prio < best[0]:
            best = (prio, centers)
    return best[1] if best else []


def find_nav_recents_button(layout_json: str, w: int, h: int):
    """在桌面布局中定位导航栏"最近任务"键中心坐标。

    1) 特征词匹配: 底部区域节点的 text/description/key 含最近任务相关词;
    2) 结构启发: 贴底三键导航栏取最右 (真机实测老版 systemui 导航栏无任何标签)。
    均未命中返回 None (由调用方改走手势回落)。"""
    for x1, y1, x2, y2, a, ctx in layout_nodes(layout_json):
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        if cy > h * 0.9 and 0 < cx < w:
            # 按桌面不变式, 贴底任务栏归属 systemui; 标签命中同样要求归属
            # (systemui 或 nav 提示) 以排除页内同名控件, 厂商分支放宽
            if ("systemui" not in ctx.lower() and "nav" not in ctx.lower()
                    and "nav" not in (a.get("key") or "").lower()):
                continue
            meta = ((a.get("text") or "") + "|" +
                    (a.get("description") or "") + "|" +
                    (a.get("key") or "")).lower()
            if any(k in meta for k in _RECENT_BTN_KEYS):
                return int(cx), int(cy)
    clusters = _bottom_nav_clusters(layout_json, w, h)
    return clusters[-1] if clusters else None


def _nav_triple_candidates(layout_json: str, w: int, h: int) -> list:
    """桌面底栏 (systemui) 三键布局探测的候选坐标序列: 右、左、中。

    真机不变式: 最近键必为居中键 (桌面键) 的相邻元素, 但厂商键序相反
    (原生 [返回,桌面,多任务] vs 华为系 [多任务,桌面,返回]), 只赌最右簇
    必漏。三候选逐个「点击→面板验证」即可键序无关地定位, 无需截屏:
    错误候选在桌面态是无操作 (返回/桌面键), 开销仅每次一个 dumpLayout。
    底栏不可见/非三键结构时返回 []。"""
    clusters = _bottom_nav_clusters(layout_json, w, h)
    if not clusters:
        return []
    out = [clusters[-1], clusters[0]]
    if len(clusters) >= 3:
        out.append(clusters[len(clusters) // 2])  # 居中键最后, 仅作保险
    return out


def nav_btn_current(home_lay: str, btn, w: int, h: int, tol: int = 60) -> bool:
    """缓存的导航栏键坐标在当前布局是否仍可见。

    真机实测导航栏并非始终可见: Recent 面板/全屏沉浸等上层窗口会遮蔽它
    (面板打开时布局中导航栏节点消失), 普通应用页则仍可见。点击前验证,
    避免盲点到应用内容。除几何三键外也接受坐标附近的标签命中
    (新版带 desc 的导航栏不走几何判据)。"""
    clusters = _bottom_nav_clusters(home_lay, w, h)
    if any(abs(cx - btn[0]) <= tol and abs(cy - btn[1]) <= tol
           for cx, cy in clusters):
        return True
    for x1, y1, x2, y2, a, ctx in layout_nodes(home_lay):
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        if abs(cx - btn[0]) <= tol and abs(cy - btn[1]) <= tol:
            if ("systemui" not in ctx.lower() and "nav" not in ctx.lower()
                    and "nav" not in (a.get("key") or "").lower()):
                continue
            meta = ((a.get("text") or "") + "|" +
                    (a.get("description") or "") + "|" +
                    (a.get("key") or "")).lower()
            if any(k in meta for k in _RECENT_BTN_KEYS):
                return True
    return False


def recents_window_sig(layout_json: str) -> bool:
    """根窗口结构特征判定 (新旧两个发行版真机采样确认, 见仓库根
    layout_170894091075.json / layout_103853711296.json):

    UI 根节点直属窗口 ≤2, 且 bundle 仅限 launcher/sceneboard
    (可附带一个 com.ohos.systemui 状态栏窗口; 老版采样中导航栏窗口在
    Recent 态从树中消失)。桌面态根为 3+ 窗口 (launcher + systemui
    状态栏 + systemui 导航栏), 前台有应用时必现白名单外 bundle,
    故该不变式两种情态均不成立。无窗口或解析失败返回 False。"""
    try:
        data = json.loads(layout_json)
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    kids = [c for c in (data.get("children") or []) if isinstance(c, dict)]
    if not kids or len(kids) > 2:
        return False
    has_launcher = False
    for k in kids:
        b = (((k.get("attributes") or {}).get("bundleName")) or "").lower()
        if b in ("com.ohos.launcher", "com.ohos.sceneboard"):
            has_launcher = True
        elif b != "com.ohos.systemui":
            return False
    return has_launcher


def recents_panel_open(layout: str, w: int, h: int, structural_allowed: bool = False) -> bool:
    """判断布局是否属于最近任务面板。

    新版 (sceneboard): RecentClearAllView/RecentTitleView/RecentEventView 特征
    key, 始终可信。老版面板无特征 key, 但真机采样确认了更根本的不变式
    (recents_window_sig: UI 根下直属窗口 ≤2 且 bundle 仅限启动器家族);
    部分老发行版另有 pagePath=pages/RecentView。桌面态根窗口 3+, 应用
    前台态必有白名单外 bundle, 但为防其他悬浮态模仿, 结构路径仍仅在
    调用方刚确认过桌面 (structural_allowed) 时启用, 并排除 Desktop 特征。
    旧结构启发 (List/ListItem+底部垃圾桶) 保留作兑底。"""
    if _RECENT_PANEL_RE.search(layout or ""):
        return True
    if _RECENT_PAGE_RE.search(layout or ""):
        return True
    if not structural_allowed:
        return False
    lay = layout or ""
    if _DESKTOP_RE.search(lay):
        return False
    if recents_window_sig(lay):
        return True
    # 旧启发兑底: 非桌面 + List/ListItem 卡片 + 底部中轴可点击"清空"键
    if '"type":"ListItem"' not in lay or '"type":"List"' not in lay:
        return False
    return find_recents_trash_point(lay, w, h) is not None


def _analyze_nav_image(png_path: str, w: int, h: int) -> list:
    """从桌面截图中定位最近任务键候选 (布局无特征设备的第二通道)。

    底部条带 Canny 轮廓团块聚类: 候选为最右簇、最左簇及 (簇数≥3 时)
    居中元素 —— 键序无关, 由调用方逐个点击以「面板是否出现」仲裁。
    返回候选坐标 [(x, y), ...] (已换算到 hidumper 分辨率空间),
    无法识别返回 []。"""
    try:
        import cv2
    except Exception:
        return []
    try:
        img = cv2.imread(png_path)
        if img is None:
            return []
        Hh, Ww = img.shape[:2]
        y0 = int(Hh * 0.86)
        strip = img[y0:Hh, 0:Ww]
        gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
        sx, sy = w / Ww, h / Hh

        # 轮廓团块聚类 (右、左、中三候选, 键序无关探测) ——
        # 边缘法对深浅色主题/描边图标都鲁棒; 膨胀把同一图标的多条描边合并
        edges = cv2.Canny(gray, 40, 120)
        edges = cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        blobs = []
        for c in contours:
            x, y, bw, bh = cv2.boundingRect(c)
            # 图标尺寸带限制: 过小=噪点, 过大=壁纸/ Dock 整块;
            # 近方形长宽比过滤 (最近键为正方形)
            if not (Ww * 0.015 <= bw <= Ww * 0.25 and Hh * 0.01 <= bh <= Hh * 0.16):
                continue
            if not (0.6 <= bw / max(bh, 1) <= 1.6):
                continue
            cx = x + bw / 2.0
            cy = y + bh / 2.0  # 条带内坐标, 出口前补回 y0
            if cx < Ww * 0.03 or cx > Ww * 0.97:
                continue  # 贴屏边的不是按键
            blobs.append((cx, cy))
        if len(blobs) < 2:
            return []
        blobs.sort()
        clusters = []  # [sum_x, sum_y, n]
        for cx, cy in blobs:
            if clusters and abs(cx - clusters[-1][0] / clusters[-1][2]) < Ww * 0.05:
                clusters[-1][0] += cx
                clusters[-1][1] += cy
                clusters[-1][2] += 1
            else:
                clusters.append([cx, cy, 1])
        centers = [(c[0] / c[2], c[1] / c[2]) for c in clusters]
        if len(centers) < 2:
            return []
        # 键序无关: 右簇、左簇, (簇数>=3 时) 居中元素最后作保险
        probe = [centers[-1], centers[0]]
        if len(centers) >= 3:
            probe.append(centers[len(centers) // 2])
        out = [(int(cx * sx), int((y0 + cy) * sy)) for cx, cy in probe]
        kept = []
        for p in out:
            if all(abs(p[0] - k[0]) >= w * 0.05 for k in kept):
                kept.append(p)
        print("   [图像定位] 轮廓团块聚类得出候选 (右,左,中)")
        return kept
    except Exception as e:
        print(f"   [图像定位] 截图分析异常: {e}")
        return []


async def find_nav_recents_by_image(device_id: str, w: int, h: int) -> list:
    """截屏 + 底栏轮廓团块聚类定位候选 (布局无特征时的定位手段)。

    仅在布局定位失败/点击验证不通过时调用; OpenCV 不可用 (离线且 pip 引导
    失败) 直接返回 [], 回落链继续走手势路径, 不阻断测试。"""
    global _cv2_ready
    if _cv2_ready is None:
        # pip 引导/导入探测是阻塞重活, 投递线程池; 进程级只探一次
        _cv2_ready = await asyncio.to_thread(ensure_local_lib, "opencv-python", "cv2")
        if not _cv2_ready:
            print("   [图像定位] OpenCV 不可用 (缺依赖或离线), 跳过截屏定位")
    if not _cv2_ready:
        return []
    ts = datetime.now().strftime("%H%M%S_%f")
    remote_png = f"{REMOTE_TMP_DIR}/navscan_{ts}.png"
    fd, local_png = tempfile.mkstemp(prefix="navscan_", suffix=".png")
    os.close(fd)
    try:
        if not await capture_screenshot(device_id, remote_png, quiet=True):
            return []
        rc2, _, err = await run_hdc_file_recv(device_id, remote_png, local_png)
        await run_hdc(device_id, ["shell", "rm", "-f", remote_png])
        if rc2 != 0 or os.path.getsize(local_png) == 0:
            print(f"   [图像定位] 截图回传失败: {err}")
            return []
        cands = await asyncio.to_thread(_analyze_nav_image, local_png, w, h)
        if cands:
            print(f"   [图像定位] 候选导航键坐标: {cands}")
        return cands
    except Exception as e:
        print(f"   [图像定位] 异常: {e}")
        return []
    finally:
        try:
            os.remove(local_png)
        except OSError:
            pass


async def open_recents_panel(device_id: str, w: int, h: int,
                             hint_lay: str | None = None) -> "str | None":
    """逐级尝试呼出最近任务面板，每次尝试先用 ensure_home 回到已验证的桌面，
    再用 dumpLayout 验证面板是否真的出现。

    真机实测组合键在部分设备/版本上无效, 回落链:
      A. uinput 组合键
      B. 经典导航栏"最近任务"键点击 (坐标按设备缓存;
         首选坐标失效后先做底栏三键 (右,左,中) 逐个点击探测,
         再退截屏底栏团块聚类定位)
      C. 手势上滑 (uitest swipe)
      D. 手势上滑并停顿 (uinput -T -m -k)
    结构启发检测仅在"刚确认在桌面"时启用 (desktop_ok)，防止列表类应用
    页面被误判为面板。全部失败返回 None，由调用方跳过清理 (不阻断测
    试)；成功返回面板布局 JSON (含空面板特征 RecentEmptyView 时调用方
    可跳过垃圾桶点击)。

    设备级成功路径缓存: 上一轮命中哪条路径, 本轮优先重试该路径;
    避免在 A 无效的设备上每轮都从 A 重走失败链白耗 5~10s。
    键盘组合键 (A) 一旦在本设备验证失败, 即被永久剔除, 后续轮次
    直接走回落路径, 不再重复尝试。

    hint_lay: 解锁检测刚 dump 的布局 (<1s), 仅被首个 ensure_home 消费。"""

    # 解锁阶段的 fresh 布局只给首个 ensure_home 用, 后续尝试时间已过久,
    # 不再复用 (防止拿陈旧布局误判桌面态)
    _hint = [hint_lay]

    async def _home_checked():
        hint = _hint[0] if _hint else None
        _hint.clear()
        return await ensure_home(device_id, w, h, hint_lay=hint)

    async def attempt(trigger, desktop_ok):
        await trigger()
        await asyncio.sleep(1.4)
        lay = await dump_layout(device_id)
        return lay if recents_panel_open(lay, w, h, desktop_ok) else None

    async def _try_keycombo():
        # A. 组合键。盲发模式: 本设备组合键曾成功呼出面板 + 解锁态在 TTL 内
        #    (屏亮且可注入) + 上一轮清除后面板自动收桌回桌面 —— 跳过 ensure_home
        #    的桌面校验 dumpLayout (实测慢设备 ~5s/次, 面板链 14s 里占一半)。
        #    desktop_ok=False 仅关结构启发检测, 面板仍由特征 key 判定: 宁可漏报
        #    不误点; 漏报则自然回落下一条路径, 那里照常全量校验桌面。
        blind = (device_id in _combo_proven
                 and (time.monotonic() - _unlock_verified.get(device_id, 0.0)) < _UNLOCK_RECHECK)
        if blind:
            ok_home = False
        else:
            ok_home, _ = await _home_checked()
        return await attempt(lambda: run_hdc(device_id, ["shell", "uinput", "-K",
                                                        "-d", "2076", "-d", "2049",
                                                        "-u", "2076", "-u", "2049"]),
                             ok_home)

    async def _nav_click_at(pt):
        print(f"   [回落] 点击导航栏最近任务键: ({pt[0]}, {pt[1]})")
        await run_hdc(device_id, ["shell", "uitest", "uiInput", "click",
                                  str(pt[0]), str(pt[1])])

    async def _try_nav():
        # B. 经典导航栏: 点击"最近任务"键 (位置按设备缓存)。
        #    B1a 坐标来自缓存/布局特征; B1a 失败/缺失 → B1b 底栏三键
        #    (右,左,中) 逐个探测 (键序无关, 无需截屏); 仍无果 → B2 截图
        #    团块聚类定位 (部分设备连底栏三键簇都凑不齐)。
        ok_home, home_lay = await _home_checked()
        btn = _recent_btn_cache.get(device_id)
        img_coord = device_id in _recent_btn_imgcoord
        if btn is None and ok_home:
            btn = find_nav_recents_button(home_lay, w, h)
            if btn:
                _recent_btn_cache[device_id] = btn
                print(f"   [导航栏] 定位到最近任务键: ({btn[0]}, {btn[1]}) 已缓存")
        if btn and not img_coord and not nav_btn_current(home_lay, btn, w, h):
            # 缓存坐标在当前桌面布局中不可见 (导航栏被隐藏/布局变化):
            # 先尝试重探更新, 仍找不到则弃用本坐标, 落入后续三键探测/图像通道
            # (全屏沉浸暂时隐藏时两者同样会落空, 由面板验证兑底)。
            re_btn = find_nav_recents_button(home_lay, w, h) if ok_home else None
            if re_btn and re_btn != btn:
                print(f"   [导航栏] 坐标已更新: {btn} -> {re_btn}")
                _recent_btn_cache[device_id] = re_btn
                btn = re_btn
            else:
                print("   [导航栏] 当前布局未见导航栏 (可能被全屏/沉浸隐藏), 转探测/图像通道")
                btn = None
        tried = []

        def _dup(pt):
            return any(abs(pt[0] - t[0]) < w * 0.05 and abs(pt[1] - t[1]) < h * 0.03
                       for t in tried)

        # B1a: 布局/缓存坐标点击 (图像来源坐标不做布局校验)
        if btn and not _dup(btn):
            lay = await attempt(lambda pt=btn: _nav_click_at(pt), ok_home)
            if lay is not None:
                return lay
            # 位置失效 → 丢弃缓存 (含图像来源标记), 继续三键探测
            _recent_btn_cache.pop(device_id, None)
            _recent_btn_imgcoord.discard(device_id)
            tried.append(btn)
        # B1b: 底栏 (systemui) 三键簇探测 —— 右,左,中逐个点,
        # 「面板是否出现」仲裁键序归属; 坐标为布局来源, 后续轮照旧过
        # nav_btn_current 校验, 不标图像来源。
        for cand in (_nav_triple_candidates(home_lay, w, h) if ok_home else []):
            if _dup(cand):
                continue
            lay = await attempt(lambda pt=cand: _nav_click_at(pt), ok_home)
            if lay is not None:
                _recent_btn_cache[device_id] = cand
                print(f"   [三键探测] 命中最近任务键: ({cand[0]}, {cand[1]}) 已缓存")
                return lay
            tried.append(cand)
        # B2: 截屏团块聚类定位, 右,左,中三候选逐个验证
        if ok_home:
            for cand in await find_nav_recents_by_image(device_id, w, h):
                if _dup(cand):
                    continue
                lay = await attempt(lambda pt=cand: _nav_click_at(pt), ok_home)
                if lay is not None:
                    _recent_btn_cache[device_id] = cand
                    _recent_btn_imgcoord.add(device_id)
                    print(f"   [图像定位] 命中最近任务键: ({cand[0]}, {cand[1]}) 已缓存 (图像来源)")
                    return lay
                tried.append(cand)
        return None

    async def _try_swipe():
        # C. 手势导航: 底部上滑
        ok_home, _ = await _home_checked()
        print("   [回落] 尝试手势上滑呼出 Recent...")
        return await attempt(lambda: run_hdc(device_id, ["shell", "uitest", "uiInput", "swipe",
                                                        str(w // 2), str(h - 5),
                                                        str(w // 2), str(int(h * 0.5)), "300"]),
                             ok_home)

    async def _try_swipe_hold():
        # D. 手势变体: 上滑并停顿
        ok_home, _ = await _home_checked()
        return await attempt(lambda: run_hdc(device_id, ["shell", "uinput", "-T", "-m",
                                                        str(w // 2), str(h - 5),
                                                        str(w // 2), str(int(h * 0.5)),
                                                        "-k", "1000", "1200"]),
                             ok_home)

    steps = [_try_keycombo, _try_nav, _try_swipe, _try_swipe_hold]
    ci = _recents_attempt_cache.get(device_id, 0)
    # 候选顺序: 上次成功路径优先, 其余按原顺序回落;
    # 已验证无效的路径 (键盘组合键) 永久剔除, 不再逐轮重复尝试。
    candidates = steps[ci:] + steps[:ci] if ci else list(steps)
    dead = _recents_dead_methods.get(device_id)
    order = [fn for fn in candidates
             if not dead or steps.index(fn) not in dead]
    for fn in order:
        _t_try = time.monotonic()
        lay = await fn()
        _dt_try = time.monotonic() - _t_try
        if lay is not None:
            _recents_attempt_cache[device_id] = steps.index(fn)
            if fn is _try_keycombo:
                _combo_proven.add(device_id)
            print(f"   [Recent] 呼出成功 (路径 {fn.__name__.removeprefix('_try_')}, "
                  f"用时 {_dt_try:.1f}s)")
            return lay
        print(f"   [Recent] 路径 {fn.__name__.removeprefix('_try_')} 无效 "
              f"({_dt_try:.1f}s), 回落下一路径")
        if fn is _try_keycombo:
            # 键盘组合键属设备/版本能力问题: 面板未出现即永久剔除 (A=0)
            _recents_dead_methods.setdefault(device_id, set()).add(0)
    # 全路径失败: 组合键成功史存疑 (可能锁屏/环境变化), 下轮恢复全量桌面校验
    _combo_proven.discard(device_id)
    return None


async def ensure_home(device_id: str, w: int, h: int, hint_lay: str | None = None):
    """回桌面并用 Desktop 特征 key 验证。真机实测: 老版 com.ohos.launcher 对
    命名 Home 注入返回 No Error 但前台不变, keyid 2 直接生效,
    故首选 keyid 2, 命名 Home 降为末尾兑底。

    递进手段: keyid 2 (桌面键) → 点导航栏中间键(桌面键) → 命名 Home。
    若始终回不到可验证的桌面 (第三方桌面/无桌面特征)，仅靠 key 特征检测面板，
    宁可漏报不误点。返回 (是否在桌面, 最后一次布局)。

    hint_lay: 调用方秒级内刚 dump 的当前布局 (如解锁检测), 首检直接复用,
    省一次 dumpLayout 往返 (实测单次 1~3s, 清理耗时大头之一)。"""
    lay = hint_lay if hint_lay is not None else await dump_layout(device_id)
    for i in range(4):
        if _DESKTOP_RE.search(lay):
            return True, lay
        if i == 3:
            break
        if i == 0:
            await run_hdc(device_id, ["shell", "uitest", "uiInput", "keyEvent", "2"])
        elif i == 1:
            # 仅点击当前布局中实际可见的三键栏 (不跨布局用旧坐标/不留空缓存,
            # 导航栏可能被全屏沉浸隐藏)
            centers = _bottom_nav_clusters(lay, w, h)
            if centers:
                cx, cy = centers[len(centers) // 2]
                await run_hdc(device_id, ["shell", "uitest", "uiInput", "click",
                                          str(cx), str(cy)])
        else:
            # 命名 Home 末位兑底 (仅对只响应命名注入的固件变体有意义)
            await run_hdc(device_id, ["shell", "uitest", "uiInput",
                                      "keyEvent", "Home"])
        await asyncio.sleep(0.8)
        lay = await dump_layout(device_id)
    return False, lay


# 锁屏触发解锁用系统应用 (包名, 入口 Ability): 真机经验——锁屏态下
# aa start 系统应用会促使系统进入解锁流程, 无密码锁屏随之解除;
# 上滑手势在部分设备/固件上对锁屏无效, 作为次选兑底。
_UNLOCK_TRIGGER_APPS = (("com.ohos.mms", "com.ohos.mms.MainAbility"),)


def _lock_screen_shown(lay: str) -> bool:
    """布局是否处于锁屏页 (无密码上滑页或密码解锁挑战页均算)。"""
    return ("上滑解锁" in lay) or ("ScreenLock" in lay) or \
           ("slide up to unlock" in lay.lower())


async def unlock_screen(device_id: str, w: int, h: int):
    """唤醒后若处于锁屏: 先拉起系统应用 (如信息) 触发解锁, 再退上滑。

    部分设备息屏很快, 不解锁时所有按键/手势都作用在锁屏上, 会导致
    Recent 呼出尝试全部无效 (检索最近任务页面打不开)。锁屏态下
    aa start 系统应用可触发解锁流程, 故优先支付这笔开销; 上滑保留
    为次选 (部分固件仅认手势)。触发应用解锁成功后随即强杀,
    防其任务卡片/后台残留干扰本轮 Recent 清理与冷启动测量。
    返回 (可注入状态, 当前布局); 末次布局供调用方链内复用
    (ensure_home 首检), 省一次 dumpLayout 往返。
    仍需密码锁时返回 (False, lay)。"""
    lay = await dump_layout(device_id)
    if not _lock_screen_shown(lay):
        return True, lay
    # 1. 首选: 拉起系统应用触发解锁 (无密码锁屏即被解除;
    #    带密码锁则进入解锁挑战页, 布局仍含锁屏特征, 自然落入下步)。
    tried: list[str] = []
    for pkg, ability in _UNLOCK_TRIGGER_APPS:
        print(f"   [解锁] 检测到锁屏, 尝试拉起系统应用 {pkg} 触发解锁...")
        await run_hdc(device_id, ["shell", "aa", "start", "-a", ability,
                                  "-b", pkg])
        tried.append(pkg)
        await asyncio.sleep(1.5)
        lay = await dump_layout(device_id)
        if not _lock_screen_shown(lay):
            for p in tried:
                await run_hdc(device_id, ["shell", "aa", "force-stop", p])
            return True, lay
    # 2. 次选: 上滑解锁 (无密码锁屏的原始路径)
    print("   [解锁] 拉起系统应用未解除锁屏, 尝试上滑解锁...")
    await run_hdc(device_id, ["shell", "uitest", "uiInput", "swipe",
                              str(w // 2), str(int(h * 0.85)),
                              str(w // 2), str(int(h * 0.15)), "800"])
    await asyncio.sleep(1.0)
    lay = await dump_layout(device_id)
    if _lock_screen_shown(lay):
        print("   [解锁] 上滑后仍在锁屏 (可能有密码锁), 无法自动清理 Recent。")
        # 锁屏下 aa start 可能半启动 (进程存活但 UI 被拦): 清掉防污染后续测量
        for p in tried:
            await run_hdc(device_id, ["shell", "aa", "force-stop", p])
        return False, lay
    for p in tried:
        await run_hdc(device_id, ["shell", "aa", "force-stop", p])
    return True, lay


# ── 清理阶段设备级缓存 (削减逐轮固定开销) ────────────────
# 实测教训: 清理强杀曾占单轮串行耗时~50%, 大头是逐轮重复的 dumpLayout /
# hidumper 往返与固定 sleep。分辨率任务期不变, 只缓存解析成功的结果
# (瞬时失败不投毒默认值); 解锁态在有常亮+看门狗兑底的前提下按 TTL 信任,
# 面板呼出全路径失败即判「可能锁屏回归」, 失效缓存下轮强制重验 (自愈)。
# _combo_proven: 本设备组合键曾成功呼出面板 → 稳定轮次盲发组合键, 跳过
# ensure_home 桌面校验的那一次 dumpLayout (慢设备实测 ~5s/次, 见 _try_keycombo)。
_screen_size_cache: dict[str, tuple[int, int]] = {}
_unlock_verified: dict[str, float] = {}
_combo_proven: set[str] = set()
# 盲清快速路径坐标缓存: did -> 上次「面板经校验打开且实际点击成功」的垃圾桶
# 坐标; 全量路径失败时失效 (环境/布局可能已变), 由下一次全量链重导。
_trash_pos_cache: dict[str, tuple[int, int]] = {}
_UNLOCK_RECHECK = 60.0
# Recent 清理降频: recents_interval_rounds = 0 (默认) 每轮都清; N≥1 时每 N 个
# 测试轮强制一次完整呼出清理 (预热轮必清), 其余轮跳过 (目标应用仍被强杀,
# 卡片留存)。多台任务并行共用设备时保持 0。按设备各自计序。
recents_interval_rounds: int = 0
recents_round_seq: dict[str, int] = {}


async def get_screen_size(device_id: str) -> tuple[int, int]:
    """屏幕物理分辨率 (按设备缓存)。失败时用默认回退值且不缓存。"""
    cached = _screen_size_cache.get(device_id)
    if cached:
        return cached
    _, out, _ = await run_hdc(device_id, ["shell", "hidumper", "-s", "RenderService", "-a", "screen"])
    match = re.search(r"activeMode:\s*(\d+)[xX](\d+)", out or "")
    if not match:
        return 1260, 2720
    wh = (int(match.group(1)), int(match.group(2)))
    _screen_size_cache[device_id] = wh
    return wh


async def clear_recent_tasks(device_id: str, force: bool = False) -> bool:
    """清理 Recent 后台任务栏 (带多路径回落的 UI 自动化流程)。

    盲清快速路径 (用户拍板语义): 非 force 且「组合键有成功史 + 垃圾桶坐标
    已缓存」且本轮屏幕可注入已确认 (解锁 TTL 命中或刚验证) 时, 直接
    Home → Super+Tab → 1s → 点击缓存坐标, 过程完成即视为面板已开 (零校验
    零 dump)。任务面板测试全程不变 → 与解锁态不同, 一经授权即贯穿整个
    任务信任, 不设独立过期; 空面板上点该坐标也仅触发收桌 (与清除后行为
    一致, 实测无害)。任一注入异常则当轮回落下方全量校验链; 全量链
    全路径失败则撤销授权 (proven/坐标失效), 下次全量成功重建。
    force=True (recents_interval_rounds 强制全量轮) 必走全量链并刷新盲清缓存。

    全量链: 呼出面板走 open_recents_panel 的尝试→验证→回落链；面板出现后用
    L1 距离定位垃圾桶并点击 (未命中则回退底部中轴坐标)。全部呼出手段
    无效时仅告警并跳过，不阻断测试 (强杀流程仍会清理目标应用自身)；
    连续多次无效的设备后续轮直接跳过，避免逐轮重复无效轮询。"""
    if _recents_fail_streak.get(device_id, 0) >= _RECENTS_MAX_STREAK:
        print("-> 清理 Recent: 该设备已确认无法自动化呼出面板, 跳过后台清理"
              " (目标应用仍会强杀)。")
        return False
    print("-> 正在清理 Recent 后台任务栏...")
    _t_clear0 = time.monotonic()

    # 获取屏幕物理分辨率 (设备级缓存, 任务期内不变)
    w, h = await get_screen_size(device_id)

    # 1. 唤醒 + 解锁 (共用解锁 TTL): 解锁态在 TTL 内 = 屏亮且可注入,
    # wakeup + 0.5s 静置 + 锁屏 dump 整段一并跳过; 仅全量检测轮才付这三笔。
    # 若 TTL 内意外息屏/回锁屏, 注入全落锁屏→面板呼出全路径失败→失效缓存,
    # 下轮自动重验 (自愈)。全量轮锁屏检测刚 dump 的布局传给面板链首检复用。
    # unlock_ok: 本轮屏幕可注入已确认 (TTL 命中或刚完成唤醒+解锁验证);
    # 这是解锁态自己的周期, 与面板盲清授权解耦。
    ttl_hit = time.monotonic() - _unlock_verified.get(device_id, 0.0) < _UNLOCK_RECHECK
    fresh_lay = None
    unlock_ok = ttl_hit
    if ttl_hit:
        print("   [解锁] TTL 内已验证过解锁态, 跳过唤醒与锁屏检测")
    else:
        await run_hdc(device_id, ["shell", "power-shell", "wakeup"])
        await asyncio.sleep(0.5)
        ok_unlock, fresh_lay = await unlock_screen(device_id, w, h)
        if not ok_unlock:
            # 锁屏无法解锁时后续所有注入都落在锁屏上, 计为一次失败
            _unlock_verified.pop(device_id, None)
            _recents_fail_streak[device_id] = _recents_fail_streak.get(device_id, 0) + 1
            return False
        _unlock_verified[device_id] = time.monotonic()
        unlock_ok = True

    # 盲清快速路径 (条件见 docstring): 面板呼出/校验整段免掉,
    # 四次注入往返 + 1s 动画等待即完成清理; 授权后全程有效, 无独立过期。
    if (not force and unlock_ok and device_id in _combo_proven
            and device_id in _trash_pos_cache):
        tx, ty = _trash_pos_cache[device_id]
        rc_home, _, _ = await run_hdc(device_id, ["shell", "uitest", "uiInput",
                                                   "keyEvent", "2"])
        rc_combo, _, _ = await run_hdc(device_id, ["shell", "uinput", "-K",
                                                   "-d", "2076", "-d", "2049",
                                                   "-u", "2076", "-u", "2049"])
        if rc_home == 0 and rc_combo == 0:
            await asyncio.sleep(1.0)  # 面板出场动画
            await run_hdc(device_id, ["shell", "uitest", "uiInput", "click",
                                      str(tx), str(ty)])
            print(f"   [Recent] 盲清快速路径: Home+SuperTab → 1s → 点击缓存"
                  f"垃圾桶 ({tx}, {ty}), 全程 {time.monotonic() - _t_clear0:.1f}s")
            return True
        print("   [Recent] 盲清注入返回异常, 回落全量校验路径")

    # 2. 呼出最近任务面板 (回桌面验证 + 多路径回落 + 面板验证);
    # 解锁检测刚 dump 的布局传给首个 ensure_home 复用, 省一次往返
    _t_panel0 = time.monotonic()
    panel_lay = await open_recents_panel(device_id, w, h, hint_lay=fresh_lay)
    _t_panel = time.monotonic() - _t_panel0
    if panel_lay is None:
        # 全路径失败可能是锁屏回归, 失效解锁缓存强制下轮重验;
        # 环境/布局可能已变, 盲清坐标缓存一并失效由下次全量重导
        _unlock_verified.pop(device_id, None)
        _trash_pos_cache.pop(device_id, None)
        _recents_fail_streak[device_id] = _recents_fail_streak.get(device_id, 0) + 1
        streak = _recents_fail_streak[device_id]
        suffix = (f" 已连续失败 {streak} 次，达 {_RECENTS_MAX_STREAK} 次后后续轮将直接跳过。"
                  if streak >= _RECENTS_MAX_STREAK else "")
        print("   [跳过] 该设备无法通过自动化呼出 Recent 面板"
              " (组合键/导航栏布局+图像/手势均无效; 也可能最近任务本已为空)，不清理后台任务。" + suffix)
        await run_hdc(device_id, ["shell", "uitest", "uiInput", "keyEvent", "2"])
        return False

    # 面板能正常呼出: 清零失败计数 (设备能力恢复/首次成功),
    # 并刷新解锁态缓存时间戳 (此刻必然处于可注入的亮屏解锁态)
    _recents_fail_streak.pop(device_id, None)
    _unlock_verified[device_id] = time.monotonic()

    # 3. dumpLayout JSON 树并用 L1 距离算法定位垃圾桶, 点击清理
    if "RecentEmptyView" in panel_lay:
        # 空面板: 无清除动作可触发动画, 面板不会自收, 仍需 Home 手动关闭。
        # 盲清坐标一并预缓存: 实测空面板上点该位置同样只触发收桌 (与清除
        # 后行为一致, 无害), 故空面板轮也可为后续盲清授予资格。
        _trash_pos_cache[device_id] = (w // 2, int(h * 0.93))
        print(f"   [Recent] 呼出面板用时 {_t_panel:.1f}s; 最近任务面板已为空，无需清理。")
        await run_hdc(device_id, ["shell", "uitest", "uiInput", "keyEvent", "2"])
        return True
    point = find_recents_trash_point(panel_lay, w, h)
    if point:
        trash_x, trash_y = point
    else:
        trash_x, trash_y = w // 2, int(h * 0.93)
    print(f"   [点击] 垃圾桶位置坐标: ({trash_x}, {trash_y})"
          + ("" if point else " (布局未命中，使用兑底坐标)"))
    await run_hdc(device_id, ["shell", "uitest", "uiInput", "click", str(trash_x), str(trash_y)])
    # 面板经校验确已打开且点击已执行: 坐标记入盲清缓存, 下轮快速路径可用
    _trash_pos_cache[device_id] = (trash_x, trash_y)
    # 实测: 点垃圾桶后清除动画播完, 面板自动收起回到进入前所在的桌面 ——
    # 无需静置 + Home 手动回桌 (省 ~3-3.5s/轮); 组合键盲发的「已在桌面」
    # 前提由这一自动收桌延续。若个别固件清除后面板不收, 下一轮面板呼出/
    # 桌面校验链会自行兑底 (ensure_home 按 Home 可关面板)。
    print(f"   [Recent] 清理完成 (面板随清除动画自动收桌): 呼出面板 {_t_panel:.1f}s, "
          f"含点击全程 {time.monotonic() - _t_clear0:.1f}s")
    return True


# 温控温度读取失败告警去重 (device_id 集合): 每设备只告警一次, 避免逐轮刷屏
_temp_warned: set = set()

# 全部后台任务 (回传/分析/录制子进程回收) 登记处: 任务收尾统一 await,
# 含重试轮中被丢弃尝试的任务, 避免收尾时残留设备端临时文件/半途本地文件。
_bg_tasks = set()

# gzip 压缩传输收益: 仅逐轮打印 (用户明确不做累计/汇总), 无状态。


def _gzip_report_round(raw_b: int, gz_b: int,
                       t_recv: float, t_gzip: float, t_unzip: float) -> None:
    """每个压缩文件回传完成后打印一行收益估算 (后台协程内调用, 无状态)。

    净节省 = 按实测压缩流速率外推的直传时间 − 实传 − 设备端压缩 − 宿主机解压。
    设备压缩/解压实际与下一轮重叠吸收, 计入作保守估; 压缩前体积未采到时
    仅报基础量, 不输出估算 (避免直传预估=0 导致的大负数误导)。"""
    if gz_b <= 0 or t_recv <= 0:
        return
    spd = gz_b / t_recv
    size_txt = f"{raw_b / 1e6:.1f}→" if raw_b > 0 else ""
    est_txt = ""
    if raw_b > 0:
        est_raw = raw_b / spd
        net = est_raw - t_recv - t_gzip - t_unzip
        est_txt = (f" (直传预估≈{est_raw:.1f}s), 本轮净节省≈{net:.1f}s"
                   f" [设备压缩 {t_gzip:.1f}s/解压 {t_unzip:.1f}s]")
    print(f"   [gzip传输] {size_txt}{gz_b / 1e6:.1f}MB, "
          f"回传 {t_recv:.1f}s @ {spd / 1e6:.1f}MB/s{est_txt}")


def _spawn_bg(coro, name: str = ""):
    """创建后台 task 并强引用登记 (防无引用 task 被 GC 中途取消), 完成后自动摘除。"""
    t = asyncio.create_task(coro, name=name)
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)
    return t

# Recent 清理能力缓存: device_id -> 连续完全失败次数。呼出面板的回退链
# (组合键/导航栏/手势×2, 每步含回桌面验证+dumpLayout+sleep) 在无效设备上
# 每轮白耗 10~20s; 连续 2 次全部无效后, 该设备后续轮直接跳过 (目标应用
# 仍会被强杀, 不阻断测试)。
_recents_fail_streak: dict[str, int] = {}
_RECENTS_MAX_STREAK = 2


async def read_temperature(device_id: str):
    """读取设备电池温度 (°C)。

    真机实测: `hidumper -s BatteryService -a -i` 输出 `temperature: 290`,
    单位为 0.1°C (平板/老版手机镜像均验证可读)。旧实现用的 `-a -t` 参数
    不存在 (返回 "cmd param is invalid", 无任何数字), 导致温控被静默跳过。
    解析失败或读数不合理 (虚拟电池占位值) 返回 None。
    """
    _, out, _ = await run_hdc(device_id, ["shell", "hidumper", "-s",
                                          "BatteryService", "-a", "-i"])
    m = re.search(r"temperature:\s*(\d+)", out or "", re.I)
    if not m:
        return None
    temp = int(m.group(1)) / 10.0
    if temp <= 0 or temp > 100:
        return None
    return temp


async def check_ark_properties(device_id: str, target_prop: str = "0x105c") -> bool:
    """检查并使能设备调试标识符 persist.ark.properties。

    原工具「启动开机前调试属性检测」选项：读取 persist.ark.properties，
    若与目标值不符则写入并重启设备，等待设备重新上线。返回是否执行了重启。
    重启等待仅挂起本协程, 其他设备的预检并行推进。
    """
    target = (target_prop or "0x105c").strip() or "0x105c"
    print(f"-> 检查设备调试标识符状态 (目标值: {target})...")
    rc, out, _ = await run_hdc(device_id, ["shell", "param", "get", "persist.ark.properties"])
    if rc != 0:
        # 查询失败 (设备不可达/命令错误) 不能当作「属性未使能」——绝不在
        # 坏信道上写属性/重启设备 (CLI 下 hdc 解析被劫持时实测险些误重启)
        print(f"   [调试属性] 查询失败 (rc={rc}), 跳过检测 (不做写入/重启)")
        return False
    current = (out or "").strip()
    if current == target:
        print("   [调试属性] 状态已符合，无需调整。")
        return False

    print(f"   [调试属性] 当前状态 [{current}] 未使能，正在写入 {target} 并重启设备...")
    await run_hdc(device_id, ["shell", "param", "set", "persist.ark.properties", target])
    await run_hdc(device_id, ["shell", "reboot"])

    # 等待设备重新上线，每 5 秒检测一次，最长 120 秒
    print("   [调试属性] 等待设备重启上线...")
    for _ in range(24):
        await asyncio.sleep(5)
        rc, ready_out, _ = await run_hdc(device_id, ["shell", "echo", "ready"])
        if (ready_out or "").strip() == "ready":
            print("   [调试属性] 设备已重新上线。")
            return True
    print(f"   [警告] 设备重启后等待超时，请检查设备连接。")
    return True


# 轮间重启预算: 上线等待上限 (秒)。超时不判负, 转 ensure_device_connected
# (静默重连等待 + 人工确认)兑底。
_REBOOT_ONLINE_WAIT = 180


async def drain_device_bg_tasks(device_id: str) -> None:
    """等待该设备全部在途后台任务 (回传/分析/录制回收/温度读取等) 结束。

    重启设备前必调: 常规流程里这些任务与下一轮重叠推进, 但重启会掠断
    设备侧 flush+gzip 与 file recv, 不排空则当轮数据直接丢失。
    后台任务命名统一携带设备尾号 (fetch-<8>/thermal-<6>/…), 按尾 6 位
    过滤; 仅挂起本协程, 其他设备的后台任务不受影响。"""
    tag = device_id[-6:]
    first = True
    while True:
        mine = [t for t in _bg_tasks if tag in (t.get_name() or "")]
        if not mine:
            if not first:
                print("   [重启] 该设备后台回传/分析任务已全部完成")
            return
        if first:
            print(f"   [重启] 等待该设备 {len(mine)} 个后台回传/分析任务完成后重启...")
            first = False
        await asyncio.gather(*mine, return_exceptions=True)
        # 再扫一轮: 收取等待期间新挂入的任务


async def reboot_device_and_wait(device_id: str) -> bool:
    """重启设备并等待重新上线 (echo 探测, 与调试属性重启同口径)。

    等待仅挂起本协程, 其他设备照常推进。超时未上线不判负,
    转 ensure_device_connected (静默重连等待 + 人工确认) 兑底;
    返回设备是否恢复可用。"""
    print(f"-> 重启设备 {device_id}...")
    await run_hdc(device_id, ["shell", "reboot"], timeout=30)
    waited = 0
    while waited < _REBOOT_ONLINE_WAIT:
        if _ABORT_EVT.is_set():
            print("   [重启] 用户终止测试, 不再等待设备上线。")
            return False
        await asyncio.sleep(5)
        waited += 5
        _, out, _ = await run_hdc(device_id, ["shell", "echo", "ready"], timeout=10)
        if (out or "").strip() == "ready":
            print(f"   [重启] 设备已重新上线 (等待 {waited}s)")
            return True
    print(f"   [重启] 设备 {_REBOOT_ONLINE_WAIT}s 内未上线, 转断连处理流程")
    return await ensure_device_connected(device_id, context="轮间重启后等待上线")


def _opt_value_text(v) -> str:
    """运行时选项值的展示格式化 (md/xlsx 报表共用)。"""
    if v is None or v == "":
        return "(空)"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v)
    return str(v)


def write_summary_json(output_dir: str, results: list, device_id: str, pkg_name: str,
                       iterations: int, warmup_rounds: int, trace_duration: int,
                       launch_method: str, sys_version: str = "",
                       app_names: "dict | None" = None,
                       app_versions: "dict | None" = None,
                       options: "dict | None" = None) -> str:
    """生成 summary.json 原始数据，返回文件路径。"""
    summary = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "device": device_id,
        "system_version": sys_version,
        "pkg_name": pkg_name,
        "app_names": app_names or {},
        "app_versions": app_versions or {},
        "launch_method": launch_method,
        "iterations": iterations,
        "warmup_rounds": warmup_rounds,
        "trace_duration": trace_duration,
        "results": results,
    }
    if options:
        # 运行时选项快照: 报告单独流转时可回放归因 (JSON 保留原始类型)
        summary["options"] = options
    path = os.path.join(output_dir, "summary.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    return path


def write_summary_csv(output_dir: str, results: list, device_id: str, pkg_name: str,
                      iterations: int, warmup_rounds: int, trace_duration: int,
                      launch_method: str, app_names: "dict | None" = None,
                      app_versions: "dict | None" = None) -> str:
    """生成 summary.csv 性能数据表，含设备/应用/应用名称/应用版本列。"""
    import csv
    path = os.path.join(output_dir, "summary.csv")
    test_results = [r for r in results if r["phase"] == "test"]
    kw_keys = []
    seen = set()
    for r in test_results:
        for kw in ((r.get("metrics") or {}).get("keyword_durations") or {}):
            if kw not in seen:
                seen.add(kw); kw_keys.append(kw)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["设备", "应用", "应用名称", "应用版本", "轮次", "冷启动耗时(ms)"]
                   + [f"{k}(ms)" for k in kw_keys])
        for r in test_results:
            m = r.get("metrics") or {}
            cs = m.get("coldstart_ms")
            kwd = m.get("keyword_durations") or {}
            pkg = r.get("pkg_name", "")
            row = [r.get("device_id", ""), pkg,
                   (app_names or {}).get(pkg, ""), (app_versions or {}).get(pkg, ""),
                   f"R{r.get('round','')}",
                   f"{cs:.2f}" if cs is not None else ""]
            row += [f"{kwd[k]['total_ms']:.2f}" if k in kwd else "" for k in kw_keys]
            w.writerow(row)
    return path


def _python_pth_path() -> str:
    """Path to the python<ver>._pth file next to the interpreter (embeddable
    Python uses it to restrict sys.path)."""
    base = os.path.dirname(sys.executable)
    return os.path.join(base, f"python{sys.version_info.major}{sys.version_info.minor}._pth")


def _enable_site_in_pth():
    """Uncomment `import site` in the embeddable ._pth so site-packages / pip
    are reachable. Idempotent."""
    pth = _python_pth_path()
    if not os.path.isfile(pth):
        return
    try:
        with open(pth, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        changed = False
        out = []
        for ln in lines:
            s = ln.strip()
            if s == "#import site" or s == "# import site":
                out.append("import site\n")
                changed = True
            else:
                out.append(ln)
        if changed:
            with open(pth, "w", encoding="utf-8") as f:
                f.writelines(out)
    except Exception:
        pass


def ensure_pip() -> bool:
    """Ensure pip is available in the running interpreter. The bundled
    embeddable Python ships without pip; we bootstrap it via get-pip.py
    (downloaded on first use). Returns whether `python -m pip` works."""
    # 1. Already present?
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "--version"],
                           capture_output=True, text=True, timeout=20)
        if r.returncode == 0:
            return True
    except Exception:
        pass
    # 2. Unlock ._pth so site (and thus pip) is reachable, then bootstrap.
    _enable_site_in_pth()
    import urllib.request as ur
    import tempfile
    get_pip_url = "https://bootstrap.pypa.io/get-pip.py"
    try:
        print(f"   [依赖] 引导 pip: {get_pip_url}")
        with ur.urlopen(get_pip_url, timeout=30) as resp:
            data = resp.read()
        with tempfile.NamedTemporaryFile("wb", suffix=".py", delete=False) as tf:
            tf.write(data)
            gp = tf.name
        r = subprocess.run([sys.executable, gp, "--no-warn-script-location"],
                           capture_output=True, text=True, timeout=180)
        try:
            os.unlink(gp)
        except OSError:
            pass
        if r.returncode != 0:
            print(f"   [依赖] get-pip 失败: {r.stderr[:300]}")
            return False
    except Exception as e:
        print(f"   [依赖] 引导 pip 失败: {e}")
        return False
    # 3. Re-check
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "--version"],
                           capture_output=True, text=True, timeout=20)
        return r.returncode == 0
    except Exception:
        return False


def ensure_requirements():
    """按 requirements.txt 批量确保工具目录依赖可用（部署包不携带依赖，首跑重装）。

    构建时 scripts/strip-task-deps.py 会剥除随树带出的已装依赖（平台相关
    的二进制包在跨平台分发无意义），仅留 requirements.txt；Windows 端首次
    运行在此按钉住版本一次性装入工具目录（机制与 ensure_local_lib 相同）。
    dist-info 齐备则直接返回；缺失时若 pip 不可用/安装失败仅告警，
    由调用方按模块降级（如 CSV 兑底 xlsx）。"""
    tool_dir = os.path.dirname(os.path.abspath(__file__))
    req_path = os.path.join(tool_dir, "requirements.txt")
    if not os.path.isfile(req_path):
        return
    need = []
    try:
        with open(req_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"^\s*([A-Za-z0-9_.-]+)\s*==", line)
                if m:
                    need.append(m.group(1))
    except OSError:
        return
    if not need:
        return

    def _dist_present(name: str) -> bool:
        # dist-info 目录名形如 <pkg>-<version>.dist-info，包名可能含连字符；
        # 统一按「段名小写且 -/_ 等价」比较，但分隔符本身不可归一。
        want = name.lower().replace("-", "_")
        try:
            for e in os.scandir(tool_dir):
                if not e.name.endswith(".dist-info"):
                    continue
                stem = e.name[:-len(".dist-info")]
                # 名称与版本的分隔符只认「连字符+数字」，避免从包名内部截断
                seg = re.split(r"-(?=\d)", stem)[0]
                if seg.lower().replace("-", "_") == want:
                    return True
        except OSError:
            pass
        return False

    missing = [n for n in need if not _dist_present(n)]
    if not missing:
        return
    print(f"   [依赖] 工具目录缺 {missing}，按 requirements.txt 重装到 {tool_dir} ...")
    if tool_dir not in sys.path:
        sys.path.insert(0, tool_dir)
    if not ensure_pip():
        print("   [依赖] pip 不可用，跳过 requirements 安装（任务按模块自行降级）。")
        return
    try:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "-r", req_path,
             "-t", tool_dir, "--no-warn-script-location"], timeout=600)
    except Exception as e:
        print(f"   [依赖] requirements 安装失败 ({e})；任务按模块自行降级。")
        return
    import importlib
    importlib.invalidate_caches()
    print("   [依赖] requirements.txt 依赖安装完成。")


def ensure_local_lib(name: str, import_name: str = None) -> bool:
    """确保一个第三方库可从「工具目录」导入（非 venv / 全局环境）。

    机制：用 `pip install <name> -t .` 直接装到工具目录（即任务运行的工作
    目录，main.py 所在目录），装好的包就在当前目录、可直接 import。
    嵌入式 Python 不含 pip，首次会自动引导（ensure_pip）。返回是否可导入。
    """
    import importlib
    mod = import_name or name

    def _probe():
        """探测导入, 返回 (ok, err_desc)。

        只捕 ImportError 的旧实现在 Windows 部署包上被实测掠穿:
        从 Linux 树带过去的 openpyxl/cv2 目录可能因 ACL/下载拦截
        (mark-of-the-web) 报 PermissionError —— 非 ImportError 一律按
        「当前不可用」处理, 继续走 pip 重装尝试, 最终优雅降级。
        失败信息带 Windows 权限提示。"""
        try:
            importlib.import_module(mod)
            return True, ""
        except ImportError:
            return False, ""
        except Exception as e:
            desc = f"{type(e).__name__}: {e}"
            print(f"   [依赖] 导入 {name} 异常: {desc}")
            if isinstance(e, OSError):
                print("   [提示] 若为 Windows 部署包, 多因打包携带的只读/被拦截副本:\n"
                      "          可对工具目录下该包目录执行 PowerShell Unblock-File,\n"
                      "          或直接删除该副本目录后重试 (下方 pip 重装亦可自愈)。")
            return False, desc

    # 工具目录 = main.py 所在目录（与运行 cwd 一致，workdir="."）
    tool_dir = os.path.dirname(os.path.abspath(__file__))
    if tool_dir not in sys.path:
        sys.path.insert(0, tool_dir)
    # 1. 已可导入则直接返回
    ok, _err = _probe()
    if ok:
        return True
    # 2. 兑底：pip 安装到工具目录 (-t .)，即 `pip install <name> -t <tool_dir>`
    if not ensure_pip():
        print(f"   [依赖] pip 不可用，跳过 {name}。")
        return False
    print(f"   [依赖] 本地缺少 {name}，安装到工具目录 ({tool_dir})...")
    try:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "-t", tool_dir, name,
             "--no-warn-script-location"],
            timeout=300,
        )
    except Exception as e:
        print(f"   [依赖] {name} 安装失败 ({e})；跳过。")
        return False
    # 安装后可能需要刷新已加载模块的查找路径
    importlib.invalidate_caches()
    ok, err = _probe()
    if not ok:
        print(f"   [依赖] {name} 仍不可用"
              + (f" ({err})" if err else "") + "；调用方将降级 (如 CSV 报表)。")
        return False
    return True


def write_summary_xlsx(output_dir: str, results: list, device_id: str, pkg_name: str,
                       iterations: int, warmup_rounds: int, trace_duration: int,
                       launch_method: str, sys_version: str = "",
                       app_names: "dict | None" = None,
                       app_versions: "dict | None" = None,
                       options: "dict | None" = None) -> bool:
    """生成格式化 Excel 性能报表 (summary.xlsx)：元信息含系统版本号,
    数据表含应用名称/应用版本 + 冷启动耗时 + 关键字耗时。"""
    if not ensure_local_lib("openpyxl", "openpyxl"):
        return False
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "冷启动性能报告"

    test_results = [r for r in results if r["phase"] == "test"]
    # 收集关键字列表
    kw_keys = []
    seen = set()
    for r in test_results:
        for kw in ((r.get("metrics") or {}).get("keyword_durations") or {}):
            if kw not in seen:
                seen.add(kw); kw_keys.append(kw)

    cs_values = [((r.get("metrics") or {}).get("coldstart_ms")) for r in test_results]
    valid_cs = [v for v in cs_values if v is not None]

    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill("solid", fgColor="F2F2F2")

    # 标题行
    ws["A1"] = "冷启动性能测试报告"
    ws["A1"].font = Font(size=14, bold=True, color="FFFFFF")
    ws["A1"].fill = PatternFill("solid", fgColor="4472C4")
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26

    # 元信息
    meta = [
        ("生成时间", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("设备", device_id),
    ]
    if sys_version:
        meta.append(("系统版本号", sys_version))
    meta += [
        ("应用包名", pkg_name),
        ("启动方式", launch_method),
        ("正式轮次", iterations),
        ("预热", warmup_rounds),
        ("Trace 时长(s)", trace_duration),
    ]
    if valid_cs:
        meta.append(("冷启动均值(ms)", round(sum(valid_cs)/len(valid_cs), 2)))
        meta.append(("冷启动最小(ms)", round(min(valid_cs), 2)))
        meta.append(("冷启动最大(ms)", round(max(valid_cs), 2)))
    for i, (k, v) in enumerate(meta, start=2):
        ws.cell(row=i, column=1, value=k).font = Font(bold=True)
        ws.cell(row=i, column=2, value=v)

    # 表头: 设备 | 应用 | 应用名称 | 应用版本 | 轮次 | 冷启动耗时(ms) | <kw1>(ms) | ...
    headers = ["设备", "应用", "应用名称", "应用版本", "轮次",
               "冷启动耗时(ms)"] + [f"{k}(ms)" for k in kw_keys]
    header_row = len(meta) + 3
    for col, h in enumerate(headers, start=1):
        c = ws.cell(row=header_row, column=col, value=h)
        c.font = Font(bold=True)
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = border

    # 数据行
    for ridx, r in enumerate(test_results, start=header_row + 1):
        m = r.get("metrics") or {}
        cs = m.get("coldstart_ms")
        kwd = m.get("keyword_durations") or {}
        pkg = r.get("pkg_name", "")
        row = [r.get("device_id", ""), pkg,
               (app_names or {}).get(pkg, ""), (app_versions or {}).get(pkg, ""),
               f"R{r.get('round','')}",
               round(cs, 2) if cs is not None else ""]
        row += [round(kwd[k]["total_ms"], 2) if k in kwd else "" for k in kw_keys]
        for col, v in enumerate(row, start=1):
            c = ws.cell(row=ridx, column=col, value=v)
            c.border = border
            c.alignment = Alignment(vertical="center")
            if col == 6 and cs is not None:
                c.number_format = "0.00"

    # 列宽
    widths = [28, 30, 24, 14, 10, 18] + [18] * len(kw_keys)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)

    # 运行时选项快照单独成表: 避免主表元信息区被三四十行配置项挤长。
    if options:
        ws_opt = wb.create_sheet("运行时选项")
        ws_opt.cell(row=1, column=1, value="选项").font = Font(bold=True)
        ws_opt.cell(row=1, column=2, value="值").font = Font(bold=True)
        for i, (k, v) in enumerate(options.items(), start=2):
            ws_opt.cell(row=i, column=1, value=str(k))
            c = ws_opt.cell(row=i, column=2, value=_opt_value_text(v))
            if "\n" in c.value:
                c.alignment = Alignment(wrap_text=True, vertical="top")
        ws_opt.column_dimensions["A"].width = 26
        ws_opt.column_dimensions["B"].width = 80

    path = os.path.join(output_dir, "summary.xlsx")
    wb.save(path)
    return True


async def deploy_and_start_trace(device_id, pkg_name, config_path, duration,
                               enable_anti_self_start=True, remote_trace_path="",
                               remote_config_path=""):
    """部署 Trace 配置文件并后台异步启动录制；启动前一瞬间执行防自启强杀。

    remote_trace_path:  本轮 trace 的设备端输出路径（-o），按轮唯一命名。
    remote_config_path: 本轮配置的设备端路径，同样按轮唯一命名，使上一轮
    后台清理与本轮下发互不触碰。缺省回落到公共路径。
    """
    # 生成 hiprofiler 配置并推送至设备。配置结构对齐原工具：
    #   request_id + session_config(buffers) + plugin_configs(ftrace-plugin)。
    # 注意: 此 hiprofiler 版本的 CreateSessionRequest 不接受顶层 `plugins {}`
    # 字段（会报 "has no field named plugins" 并 CreateSession FAIL），
    # 必须用 session_config / plugin_configs 结构。
    local_config_content = (
        "request_id: 1\n"
        "session_config {\n"
        " buffers {\n"
        "  pages: 65536\n"
        " }\n"
        "}\n"
        "plugin_configs {\n"
        " plugin_name: \"ftrace-plugin\"\n"
        " sample_interval: 1000\n"
        " config_data {\n"
        # ftrace 事件
        "  ftrace_events: \"sched/sched_switch\"\n"
        "  ftrace_events: \"power/suspend_resume\"\n"
        "  ftrace_events: \"sched/sched_wakeup\"\n"
        "  ftrace_events: \"sched/sched_wakeup_new\"\n"
        "  ftrace_events: \"sched/sched_waking\"\n"
        "  ftrace_events: \"sched/sched_process_exit\"\n"
        "  ftrace_events: \"sched/sched_process_free\"\n"
        "  ftrace_events: \"task/task_newtask\"\n"
        "  ftrace_events: \"task/task_rename\"\n"
        "  ftrace_events: \"power/cpu_frequency\"\n"
        "  ftrace_events: \"power/cpu_idle\"\n"
        # hitrace 分类
        "  hitrace_categories: \"ability\"\n"
        "  hitrace_categories: \"ace\"\n"
        "  hitrace_categories: \"app\"\n"
        "  hitrace_categories: \"ark\"\n"
        "  hitrace_categories: \"binder\"\n"
        "  hitrace_categories: \"disk\"\n"
        "  hitrace_categories: \"freq\"\n"
        "  hitrace_categories: \"graphic\"\n"
        "  hitrace_categories: \"idle\"\n"
        "  hitrace_categories: \"irq\"\n"
        "  hitrace_categories: \"memreclaim\"\n"
        "  hitrace_categories: \"mmc\"\n"
        "  hitrace_categories: \"multimodalinput\"\n"
        "  hitrace_categories: \"notification\"\n"
        "  hitrace_categories: \"ohos\"\n"
        "  hitrace_categories: \"pagecache\"\n"
        "  hitrace_categories: \"rpc\"\n"
        "  hitrace_categories: \"sched\"\n"
        "  hitrace_categories: \"sync\"\n"
        "  hitrace_categories: \"window\"\n"
        "  hitrace_categories: \"workq\"\n"
        "  hitrace_categories: \"zaudio\"\n"
        "  hitrace_categories: \"zcamera\"\n"
        "  hitrace_categories: \"zimage\"\n"
        "  hitrace_categories: \"zmedia\"\n"
        "  buffer_size_kb: 204800\n"
        "  flush_interval_ms: 1000\n"
        "  flush_threshold_kb: 4096\n"
        "  parse_ksyms: true\n"
        "  clock: \"boot\"\n"
        "  trace_period_ms: 200\n"
        "  debug_on: false\n"
        " }\n"
        "}\n"
    )
    os.makedirs(os.path.dirname(config_path) or ".", exist_ok=True)
    with open(config_path, "w", encoding="utf-8") as f:
        f.write(local_config_content)

    if not remote_config_path:
        remote_config_path = f"{REMOTE_TMP_DIR}/{os.path.basename(config_path)}"

    # 部署校验 (致命教训): 旧实现既不查 file send 返回码、也不查设备端文件
    # 是否落地, 配置下发失败时录制进程秒退且输出被 DEVNULL 吞掉, 整轮白跑,
    # 直到回传阶段 file recv 报「文件不存在」才暴露真正原因。现每步显式校验,
    # 失败立即抛错 → 本轮标记 error → 调度层 max_retries 重试。
    # 本次事故根因 (已查明): 输出目录按中文任务名创建 → 本地配置路径含中文,
    # hdc file send 不支持非 ASCII 本地路径而静默失败; run_hdc_file_send/recv
    # 已改为 ASCII 中转 (见上), 此处校验作为兑底保留。
    rc, out, err = await run_hdc_file_send(device_id, config_path, remote_config_path)
    send_out = ((err or "") + (out or "")).strip()
    if rc != 0 or "[Fail]" in send_out:
        raise RuntimeError(f"Trace 配置文件下发失败 (rc={rc}): {send_out or '无输出'}")
    _, chk, _ = await run_hdc(
        device_id, ["shell", f"[ -s {remote_config_path} ] && echo 1 || echo 0"], timeout=15)
    if (chk or "").strip() != "1":
        raise RuntimeError(f"Trace 配置文件下发后设备端不存在或为空: {remote_config_path}")
    try:
        os.remove(config_path)
    except OSError:
        pass

    # 方案 B: 启动录制前一瞬间执行防自启二度强杀 (轻量模式: 完整校验环
    # 刚在本轮开头跑过, 这里只快速扫一遍瞬时复活进程)。与「上一轮
    # 录制进程静默检查」并行: 两者目标进程互不相干 (应用 pid vs
    # hiprofiler_cmd), 串行纯属白等; 但都必须先于 spawn 完成 —— 强杀保证
    # 新进程冷启, 静默检查避免新旧录制 session 重叠/IO 竞争 (失败兑底
    # 路径不经过静默门, 靠这里兑现); 超时未退出仍按原语义告警后强行开录。
    _light_kill = (force_stop_and_kill_app(device_id, pkg_name, light=True)
                   if enable_anti_self_start else asyncio.sleep(0))
    _, _recorder_gone = await asyncio.gather(
        _light_kill, _wait_hiprofiler_exit(device_id, timeout=15))
    if not _recorder_gone:
        print("   [警告] 仍有 hiprofiler_cmd 残留, 强行启动本轮录制")

    print("-> 启动 hiprofiler_cmd 性能数据录制...")
    # 后台异步启动录制，不阻塞本协程。hdc shell 会随设备端录制结束而退出;
    # 交 _reap_process 后台回收退出码, 防进程/句柄泄漏。
    # 录制输出重定向到宿主临时日志 (而非 DEVNULL): 配置被拒等启动失败时,
    # verify_recorder_ready 的存活校验能带出真实错误文本; 进程退出后由
    # _reap_process 删除。
    cmd_str = f"hdc -t {device_id} shell hiprofiler_cmd -c {remote_config_path} -o {remote_trace_path} -t {duration} -s"
    launch_log = os.path.join(
        tempfile.gettempdir(),
        f"hiprofiler_launch_{device_id[-8:]}_{int(time.time() * 1000)}.log")
    proc = None
    spawn_err = ""
    try:
        log_f = open(launch_log, "wb")
        try:
            proc = await asyncio.create_subprocess_shell(
                cmd_str,
                stdout=log_f,
                stderr=log_f,
            )
        finally:
            log_f.close()  # 子进程已持有独立句柄, 宿主侧即可关闭
        _spawn_bg(_reap_process(proc, launch_log), name=f"hiprofiler-reap-{device_id[-6:]}")
    except Exception as e:
        spawn_err = str(e)
    # 拉起录制后即返回: 存活校验与武装窗口补足交给 verify_recorder_ready()
    # (run_one_round 在 pre 截图后调用, 截图耗时与武装窗口重叠, 省逐轮串耗)。
    _recorder_pending[device_id] = (proc, spawn_err, launch_log, time.monotonic())


# deploy → 存活校验分手续: device_id -> (proc, spawn_err, launch_log, 拉起时刻)
_recorder_pending: "dict[str, tuple[asyncio.subprocess.Process | None, str, str, float]]" = {}


async def verify_recorder_ready(device_id: str, duration, pkg_name: str = "") -> None:
    """录制拉起后的确认点: 先补足「拉起距 spawn ≥ 1.5s + TRACE_ARM_DELAY」的
    武装窗口 (pre 截图耗时与之重叠, 不足才补差), 再做存活校验。

    配置错误/创建会话失败时 hiprofiler_cmd 会立刻退出 —— 在此带出真实输出
    并抛错 (仍在拉起应用前, 不白跑整轮录制窗口)。duration 极小时录制本就会
    在窗口内自然结束, 跳过存活校验防误报。

    附带「冷启动前提复核」(见下方 pidof 合并): pkg_name 给出时, 与存活校验
    合并为同一条 shell 检查目标进程是否在录制窗口内复活, 活着即完整强杀,
    保证紧随其后的 aa start 必为冷启动 (零额外往返)。"""
    state = _recorder_pending.pop(device_id, None)
    if state is None:
        return
    proc, spawn_err, launch_log, t_spawn = state
    remaining = (1.5 + TRACE_ARM_DELAY) - (time.monotonic() - t_spawn)
    if remaining > 0:
        await asyncio.sleep(remaining)
    alive = proc is not None and proc.returncode is None
    if not alive and spawn_err == "":
        try:
            with open(launch_log, "r", encoding="utf-8", errors="replace") as f:
                spawn_err = f.read().strip()
        except OSError:
            pass
    try:
        # 一条 shell 同时取「录制存活」与「目标进程是否又活了」两个 pidof:
        # 冷启动前提复核必须紧贴 aa start 之前才有意义, 合并零额外往返。
        _ps = "pidof hiprofiler_cmd"
        if pkg_name:
            _ps += f"; echo '##APP##'; pidof {pkg_name}"
        _, pid_out, _ = await run_hdc(device_id, ["shell", _ps], timeout=15)
    except Exception:
        pid_out = ""
    if pkg_name:
        _parts = (pid_out or "").split("##APP##", 1)
        rec_out = _parts[0]
        app_out = _parts[1] if len(_parts) > 1 else ""
    else:
        rec_out, app_out = (pid_out or ""), ""
    if rec_out.strip():
        alive = True  # 设备端确有录制进程在跑 (宿主侧 shell 偶发提前退出时兑底)
    if not alive and (duration is None or float(duration) > 5):
        _safe_remove(launch_log)
        raise RuntimeError(
            "hiprofiler_cmd 启动失败 (录制进程未存活): "
            f"{spawn_err or '无错误输出, 检查设备端 hiprofiler_cmd 是否可用'}")
    if pkg_name and app_out.strip():
        # 冷启动前提复核 (通用兜底, 与具体引入源无关): 录制窗口内目标进程
        # 若因任何原因复活 (盲清/全量链点击误触任务卡片、后台自启、保活
        # 拉起), 紧随其后的 aa start 会变成 attach → 热启动轮次无冷启动
        # 打点。拉起前最后一刻复核: 活着即补一次完整强杀 (带二轮复核)。
        print(f"   [冷启动前提] 目标进程在录制期间复活 (PID: {' '.join(app_out.split())}); "
              "疑似盲清误触任务卡片/后台自启 → 拉起前补完整强杀...")
        await force_stop_and_kill_app(device_id, pkg_name)


async def _reap_process(proc, log_path: str = "") -> None:
    """回收后台录制 hdc 子进程的退出码 (不关心结果, 只防泄漏);
    退出后顺带清理启动日志 (子进程已退出, Windows 下句柄亦已释放)。"""
    try:
        await proc.wait()
    except Exception:
        pass
    if log_path:
        _safe_remove(log_path)


def _safe_remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


# 设备级截图通道缓存: device_id -> 上次成功通道序号。缺 snapshot_display 的
# 新设备上, 每张图都先撞死通道再回落, 实测每轮两张图多耗 ~4-8s;
# 命中后把成功通道排首位, 失败则失效重走全链 (自愈)。
_shot_channel_cache: dict[str, int] = {}


async def capture_screenshot(device_id: str, remote_png: str, quiet: bool = False) -> bool:
    """设备端截图到 remote_png, 带落地校验与双通道兑底。

    与 trace 配置同根教训: 旧实现盲发 snapshot_display 不查返回码与文件落地,
    新设备已移除该工具 (需 uitest screenCap) 后截图全军覆没且静默无感, 回传
    报告才见「一张图没存」。现双通道逐一尝试, 每次尝试后验设备端 [ -s ] 非空,
    失败带出真实错误文本。"""
    attempts = (
        (["shell", "snapshot_display", "-f", remote_png], "snapshot_display"),
        (["shell", "uitest", "screenCap", "-p", remote_png], "uitest screenCap"),
    )
    idxs = list(range(len(attempts)))
    start = _shot_channel_cache.get(device_id, 0)
    if start:
        idxs = idxs[start:] + idxs[:start]
    last_err = ""
    for i in idxs:
        args, name = attempts[i]
        rc, out, err = await run_hdc(device_id, args, timeout=30)
        _, chk, _ = await run_hdc(
            device_id, ["shell", f"[ -s {remote_png} ] && echo 1 || echo 0"], timeout=15)
        if (chk or "").strip() == "1":
            _shot_channel_cache[device_id] = i
            return True
        last_err = ((err or "") + (out or "")).strip() or f"{name} rc={rc} 未生成文件"
        # 清掉半成品, 防干扰下一通道验证
        await run_hdc(device_id, ["shell", "rm", "-f", remote_png], timeout=15)
    _shot_channel_cache.pop(device_id, None)  # 全链失败: 可能环境变化, 下轮重走全链
    if not quiet:
        print(f"   [截图] 设备端截取失败: {last_err}")
    return False


async def launch_app(device_id: str, pkg_name: str, launch_method: str) -> bool:
    """启动目标应用。返回是否拉起成功（标准: 进程出现且 `aa dump -r` 状态为
    FOREGROUND）。"""
    print(f"-> 正在冷启动应用 {pkg_name} (方式: {launch_method})...")
    if launch_method == "click":
        # keyid 2 回桌面 (老版设备对命名 Home 可能无响应, 见 ensure_home 注释)
        await run_hdc(device_id, ["shell", "uitest", "uiInput", "keyEvent", "2"])
        await asyncio.sleep(0.8)
        # pip 引导/导入检测是阻塞重活, 投递线程池
        cv2_ready = await asyncio.to_thread(ensure_local_lib, "opencv-python", "cv2")
        if cv2_ready:
            print("   [启动] OpenCV 可用，桌面图标定位待实现，兑底 aa start。")
        ok = await _aa_start(device_id, pkg_name)
    else:
        ok = await _aa_start(device_id, pkg_name)
    if not ok:
        await _log_app_status(device_id, pkg_name)
    return ok


# 解析结果缓存: (device, pkg) -> 入口 ability 全名或 None
_ability_cache = {}
# 平台入口提示 (app_entry 型参数): pkg -> 入口 Ability。GUI 创建任务时取自
# wukong appinfo 同源缓存; 拉起时优先尝试, 失败再回退逐设备 wukong 解析。
_entry_hint = {}


def _apply_app_specs(items: list) -> list:
    """app_entry 参数元素 "包名/入口Ability" → 裸包名清单;
    入口部分写入 _entry_hint (裸包名元素无提示, 兼容旧式传参)。"""
    pkgs = []
    for item in items:
        pkg, slash, entry = str(item).partition("/")
        pkg = pkg.strip()
        if not pkg or pkg in pkgs:
            continue
        pkgs.append(pkg)
        e = entry.strip() if slash else ""
        if e:
            _entry_hint[pkg] = e
    return pkgs


async def resolve_main_ability(device_id: str, pkg_name: str):
    """用 `wukong appinfo` 解析包的入口 Ability（与 GUI 应用列表同源）。

    输出格式:
      BundleName:  com.ohos.camera
      AbilityName:  com.ohos.camera.MainAbility
    返回首个匹配包的 AbilityName（全名），无则 None。
    """
    key = (device_id, pkg_name)
    if key in _ability_cache:
        return _ability_cache[key]
    ability = None
    # wukong appinfo 在老设备上枚举全部应用耗时较久, 给 2 分钟预算
    rc, out, _ = await run_hdc(device_id, ["shell", "wukong", "appinfo"], timeout=120)
    parsed_ok = False
    if rc == 0 and out:
        current = ""
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("BundleName:"):
                current = line.split(":", 1)[1].strip()
                parsed_ok = True
            elif line.startswith("AbilityName:"):
                ab = line.split(":", 1)[1].strip()
                if current == pkg_name and ab:
                    ability = ab
                    break
    # 只在查询成功时写缓存；wukong 本身失败（瞬时 hiccup）不缓存 None，
    # 否则后续轮次会永久回退默认入口。
    if parsed_ok:
        _ability_cache[key] = ability
    print(f"   [解析] {pkg_name} 入口 Ability: {ability or '(未命中，用默认)'}")
    return ability


async def _app_running(device_id: str, pkg_name: str) -> bool:
    rc, out, _ = await run_hdc(device_id, ["shell", "pidof", pkg_name])
    return bool((out or "").strip())


async def _app_state(device_id: str, pkg_name: str):
    """用 `aa dump -r` 读取应用运行状态: 'FOREGROUND'/'BACKGROUND'/'READY'。

    真机实测 (双版本) 输出格式:
      AppRunningRecord ID #N
        process name [com.xxx]      (子进程带 :后缀, 主进程与包名精确相等)
        pid #1234  uid #...
        state #FOREGROUND
    主进程记录优先; 无匹配/解析失败返回 None。"""
    rc, out, _ = await run_hdc(device_id, ["shell", "aa", "dump", "-r"], timeout=10)
    if rc != 0 or not out:
        return None
    sub_state = None
    cur_pkg = None
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("process name"):
            lo, hi = s.find("["), s.find("]")
            cur_pkg = s[lo + 1:hi] if lo != -1 and hi > lo else ""
        elif s.startswith("state") and cur_pkg is not None:
            val = s.split("#", 1)[1].strip() if "#" in s else s.split(None, 1)[1].strip()
            if cur_pkg == pkg_name:
                return val
            if cur_pkg.startswith(pkg_name + ":") and sub_state is None:
                sub_state = val  # 主进程无记录时以子进程记录兑底
            cur_pkg = None
    return sub_state


async def _wait_foreground(device_id: str, pkg_name: str, timeout_s: float = 4.0) -> bool:
    """等待应用进入前台 (FOREGROUND), 超时返回 False。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if await _app_state(device_id, pkg_name) == "FOREGROUND":
            return True
        await asyncio.sleep(0.5)
    return await _app_state(device_id, pkg_name) == "FOREGROUND"


async def _try_launch(device_id: str, pkg_name: str, candidates: list):
    """按序尝试候选入口, 命中前台返回该 ability, 全部失败返回 None。"""
    for ab, mod in candidates:
        args = ["shell", "aa", "start", "-a", ab, "-b", pkg_name]
        if mod:
            args += ["-m", mod]
        rc, out, err = await run_hdc(device_id, args)
        out_s = ((out or "") + (err or "")).strip()
        print(f"   [aa start] -a {ab}" + (f" -m {mod}" if mod else "") + f" rc={rc} out={out_s[:160]}")
        if rc != 0 or "failed" in out_s.lower() or "error" in out_s.lower():
            continue
        # 命令无错不代表真拉起: 先确认进程出现, 再以 aa dump -r 的
        # FOREGROUND 为拉起成功标准 (仅进程存活不算拉起, 后台态/未获得前台)
        started = False
        for _ in range(6):
            if await _app_running(device_id, pkg_name):
                started = True
                break
            await asyncio.sleep(0.5)
        if not started:
            continue
        if await _wait_foreground(device_id, pkg_name):
            print(f"   [aa start] 拉起成功, 已进入前台 (ability={ab})")
            return ab
        print(f"   [aa start] 进程已出现但未进入前台 (ability={ab}, "
              f"state={await _app_state(device_id, pkg_name)}), 尝试下一候选入口")
    return None


async def _aa_start(device_id: str, pkg_name: str) -> bool:
    """按候选入口 Ability 依次尝试 aa start，每次用 pidof 验证是否真正拉起。

    候选顺序: 平台入口提示 (app_entry 参数, 与 wukong 同源) → 设备 wukong
    解析全名 → 去包名前缀的短名 → EntryAbility(±-m entry)。提示命中即
    回填逐设备缓存, 后续轮次跳过 wukong 枚举 (老设备 2 分钟预算仅在提示
    缺失/失配时支付)。硬编码单一 ability 会对非 EntryAbility 命名的应用
    失败 (10104001)。"""
    key = (device_id, pkg_name)
    hint = _entry_hint.get(pkg_name)
    ability = _ability_cache.get(key)
    if ability is None and not hint:
        ability = await resolve_main_ability(device_id, pkg_name)

    def _cands(ab):
        cs = [(ab, None)]
        short = ab[len(pkg_name) + 1:] if ab.startswith(pkg_name + ".") else None
        if short and short != ab:
            cs.append((short, None))
        return cs

    primaries = _cands(hint) if hint else (_cands(ability) if ability else [])
    if primaries:
        matched = await _try_launch(device_id, pkg_name, primaries)
        if matched:
            if hint:  # 提示命中: 回填该设备缓存, 后续轮次不再走 wukong
                _ability_cache[key] = hint
            return True

    # 提示/缓存入口未拉起 → 回退逐设备 wukong (多设备入口差异时设备实测为准)
    fallbacks = []
    if ability is None:
        ability = await resolve_main_ability(device_id, pkg_name)
    if ability and ability not in [ab for ab, _ in primaries]:
        fallbacks += _cands(ability)
    fallbacks += [("EntryAbility", None), ("EntryAbility", "entry")]
    if await _try_launch(device_id, pkg_name, fallbacks):
        return True
    print(f"   [警告] {pkg_name} 所有候选入口均未能拉起")
    return False


async def _log_app_status(device_id: str, pkg_name: str):
    """打印应用进程是否存在及 `aa dump -r` 运行状态, 用于辅助定位启动失败。"""
    # 1. 检查进程是否存在
    rc, out, _ = await run_hdc(device_id, ["shell", "pidof", pkg_name])
    pid = (out or "").strip()
    if pid:
        print(f"   [定位] 进程存在: {pkg_name} PID={pid}")
    else:
        print(f"   [定位] 进程不存在: {pkg_name}（启动可能失败）")
    # 2. 运行状态 (FOREGROUND 为拉起成功标准)
    state = await _app_state(device_id, pkg_name)
    print(f"   [定位] aa dump -r 状态: {state or '(无运行记录/解析失败)'}")


async def _wait_hiprofiler_exit(device_id: str, timeout: float = 25.0) -> bool:
    """轮询等待设备端 hiprofiler_cmd 真正退出 (trace 文件已写完关闭)。
    退出返回 True, 超时返回 False; 轮询间隙 await 让出事件循环。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _, out, _ = await run_hdc(device_id, ["shell", "pidof", "hiprofiler_cmd"])
        if not (out or "").strip():
            return True
        await asyncio.sleep(0.4)
    return False


async def stop_trace(device_id: str, wait_exit: bool = True, timeout: float = 20.0):
    """优雅终止 Trace 录制，使数据完全落盘。
    原工具用 `killall -s 2 hiprofiler_cmd`（SIGINT）让它刷新并写出 trace。

    wait_exit=True 时轮询到进程退出才返回; 正常轮次走 wait_exit=False,
    落盘等待挪入后台任务与下一轮清理重叠 (由设备静默门保证计时窗口
    独享); 失败兑底路径靠下一轮 deploy 前的启动前静默检查兑现。"""
    print("-> 结束 Trace 录制...")
    await run_hdc(device_id, ["shell", "killall", "-s", "2", "hiprofiler_cmd"])
    if not wait_exit:
        return
    if not await _wait_hiprofiler_exit(device_id, timeout):
        print("   [警告] hiprofiler_cmd 退出等待超时, 继续后续流程")


async def set_device_screen_always_on(device_id: str, always_on: bool) -> bool:
    """设置屏幕常亮 (True) 或还原 (False), 返回常亮是否已验证生效。

    参考 snapshot_stability 实测方案: 常亮 = wakeup + 触摸保活 +
    屏幕超时覆写 10min (+ setmode 602); 还原 = timeout -r 恢复原始超时
    (+ setmode 600)。双路径都尽力执行: 不同版本对 setmode/timeout 支持
    不一, 失败静默忽略。注意: 参考代码原文的 "weakup" 是笔误 (会落空到
    usage), 正确命令为 "wakeup"。"""
    if always_on:
        await run_hdc(device_id, ["shell", "power-shell", "wakeup"])
        # 微小拖拽保活: wakeup 仅恢复系统状态时屏幕可能仍未点亮
        await run_hdc(device_id, ["shell", "uinput", "-T", "-m", "300", "270", "280", "200"])
        await run_hdc(device_id, ["shell", "power-shell", "setmode", "602"])
        # 覆写 + 读回验证, 带重试: 真机实测 timeout -o 存在下发与策略生效间
        # 的短暂竞态 (刚设置完读回 OverrideTimeout=-1ms, 稍后再设即生效),
        # 静默失败会让测试中意外息屏难以定位。
        line = ""
        for _try in range(3):
            await run_hdc(device_id, ["shell", "power-shell", "timeout", "-o",
                                      SCREEN_TIMEOUT_OVERRIDE_MS])
            await asyncio.sleep(0.8)
            _, pout, _ = await run_hdc(device_id, ["shell", "hidumper", "-s",
                                                   "PowerManagerService", "-a", "-s"])
            line = next((l.strip() for l in (pout or "").splitlines()
                         if "ScreenOffTime" in l), "")
            if f"OverrideTimeout={SCREEN_TIMEOUT_OVERRIDE_MS}" in line:
                print("   [常亮] 屏幕超时覆写已生效 (10min)"
                      + (f" (第{_try + 1}次)" if _try else ""))
                return True
            await asyncio.sleep(1)
        print(f"   [常亮][警告] 3 次覆写后读回仍异常, 息屏策略可能未改变: "
              f"{line or '(无 ScreenOffTime 行, 设备可能不支持该查询)'}")
        return False
    else:
        await run_hdc(device_id, ["shell", "power-shell", "timeout", "-r"])
        await run_hdc(device_id, ["shell", "power-shell", "setmode", "600"])
        return True


async def screen_keepalive_watchdog(device_id: str, stop_ev: "asyncio.Event",
                                    interval: float = 10.0):
    """常亮看门狗 (asyncio task): 周期性读回息屏策略, 漂移则重下发。

    真机实测 PowerManagerService 的 override 是单槽位且有旧请求残留:
    设备上一条短覆写过期的瞬间会把刚下发的覆写一并回落,
    一次性设置撑不过测试开始。每 interval 秒读一次状态, 发现非 AWAKE
    或覆写缺失即重发 wakeup+拖拽+timeout -o; 连续多次无法修复则退出
    (设备可能不支持), 避免无谓刷屏。stop_ev 置位即退, 等待间隙让出循环。"""
    fix_count = 0
    fail_streak = 0
    while True:
        try:
            await asyncio.wait_for(stop_ev.wait(), interval)
            return  # 收到停止信号, 正常退出
        except asyncio.TimeoutError:
            pass  # 到了一个巡检周期
        try:
            _, pout, _ = await run_hdc(device_id, ["shell", "hidumper", "-s",
                                                   "PowerManagerService", "-a", "-s"],
                                       timeout=15)
        except Exception:
            continue
        txt = pout or ""
        st_line = next((l.strip() for l in txt.splitlines() if "Current State" in l), "")
        off_line = next((l.strip() for l in txt.splitlines() if "ScreenOffTime" in l), "")
        if f"OverrideTimeout={SCREEN_TIMEOUT_OVERRIDE_MS}" in off_line and "AWAKE" in st_line:
            fail_streak = 0
            continue
        # 策略漂移或已息屏: 重新保持
        fail_streak += 1
        if fail_streak > 6:
            print("   [常亮] 看门狗连续修复无效, 停止守护 (设备可能不支持超时覆写)")
            return
        await run_hdc(device_id, ["shell", "power-shell", "wakeup"])
        await run_hdc(device_id, ["shell", "uinput", "-T", "-m", "300", "270", "280", "200"])
        await run_hdc(device_id, ["shell", "power-shell", "timeout", "-o",
                                  SCREEN_TIMEOUT_OVERRIDE_MS])
        fix_count += 1
        print(f"   [常亮] 检测到息屏策略漂移 (state={st_line.split(':',1)[-1].strip() or '?'}, "
              f"{off_line or '无策略行'}), 已重新下发覆写 (第{fix_count}次)")


def zip_archive(src: str, zip_path: str, delete_src: bool = True) -> bool:
    """把单个文件 src 归档为 zip（与同名文件同目录），默认删原文件。"""
    import zipfile
    try:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(src, arcname=os.path.basename(src))
        if delete_src:
            try:
                os.remove(src)
            except OSError:
                pass
        return True
    except Exception as e:
        print(f"   [警告] 归档 {src} -> zip 失败: {e}")
        return False


async def convert_trace_to_db(trace_local: str, db_path: str) -> bool:
    """用官方 trace_streamer 把 .htrace/.systrace 转 SQLite db。返回是否成功。
    asyncio 子进程执行, 转换期间事件循环继续调度其他设备协程。"""
    # trace_streamer 由 run_task 把 bin/ 加入 PATH，直接按名调用。
    bin_name = "trace_streamer.exe" if sys.platform.startswith("win") else "trace_streamer"
    # CLI 手动运行时 bin/ 可能不在 PATH (FoxBox runner 会把 bin/<平台>/ 注入):
    # 回退到仓库 bin/<平台>/ 目录探测, 找不到则保留命令名, 由 _run_cmd 报清晰错误。
    if shutil.which(bin_name) is None:
        plat = ("windows" if sys.platform.startswith("win")
                else "mac" if sys.platform == "darwin" else "linux")
        cand = os.path.normpath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin", plat, bin_name))
        if os.path.isfile(cand):
            bin_name = cand
    rc, out, err = await _run_cmd([bin_name, trace_local, "-e", db_path], 120)
    if rc != 0 or not os.path.isfile(db_path):
        hint = " (请确认 bin/ 在 PATH 中)" if "未找到" in (err or "") else ""
        print(f"   [trace_streamer] 失败 (rc={rc}){hint}: {(err or '')[:300]}")
        return False
    return True


# ── 首帧判定规则 (v1.6.0, 通配符 + 后定义优先) ──────────────────
#
# 语法: '<模式>: <方法> [参数] #备注' —— 冒号支持全角、冒号后可无空格;
# '#' 起注释 (整行或行尾), 空行忽略。模式支持 fnmatch 通配符:
# 精确包名 / 'com.example.*' 前缀 / '*' 全局。优先级: 定义在后面的规则
# 覆盖先定义的 (倒序取首个匹配模式); 先定义的精确规则被后定义的通配符
# 吞掉时, 解析期进 problems 告警。
# 方法:
#   bigger|biger|over <ms>   首个 dur≥ms 的 vsync 帧 (缺省 16.7)
#   max <N>                  前 N 个 vsync 周期中 dur 最大帧的周期结束 (缺省 5)
#   index|id <i>             第 i 个 vsync 周期结束 (1 基; 'first' 等价 index 1)
# 未命中任何规则的应用自动走现口径 (首帧 marker 与首个UIVsyncCallback取早;
# 与 index 1 效果一致, 故不再单列方法名)。
# 选定周期终点同时作为: 冷启动耗时终点 + 关键字统计窗口右端。
_WILD_RE = re.compile(r"[*?\[]")


def parse_frame_rules(text: str):
    """解析多行首帧规则文本 → (rules list, problems list)。

    rules: [(模式, {"mode","ms","n","idx"}), ...] 保持定义顺序, 越靠后
    优先级越高 (resolve 倒序取首个匹配); 同模式重复定义 = 后者生效。
    解析失败行与「后定义通配符吞掉先定义精确规则」均进 problems,
    由调用方逐行告警 —— 宁可啰嗦不静默吞掉拼写/遮蔽错误。"""
    rules = []
    problems = []
    for ln, raw in enumerate((text or "").splitlines(), 1):
        s = raw.strip().replace("：", ":")
        if not s or s.startswith("#"):
            continue
        pkg, sep, body = s.partition(":")
        body = body.split("#", 1)[0].strip()
        pkg = pkg.strip()
        if not sep or not pkg or not body:
            problems.append(f"第{ln}行缺包名/方法或分隔符: {s[:60]}")
            continue
        if " " in pkg:
            problems.append(f"第{ln}行包名含空格: {pkg[:40]}")
            continue
        toks = body.split()
        meth, arg = toks[0].lower(), (toks[1] if len(toks) > 1 else "")
        try:
            if meth in ("bigger", "biger", "over", "gt"):
                rules.append((pkg, {"mode": "first_vsync_over_n",
                                    "ms": float(arg) if arg else 16.7,
                                    "n": 5, "idx": 1}))
            elif meth == "max":
                rules.append((pkg, {"mode": "max_first_n_vsync", "ms": 16.7,
                                    "n": max(1, int(arg) if arg else 5),
                                    "idx": 1}))
            elif meth in ("index", "id", "nth", "frame", "first"):
                _i = 1 if meth == "first" else max(1, int(arg) if arg else 1)
                rules.append((pkg, {"mode": "index", "ms": 16.7, "n": 5,
                                    "idx": _i}))
            else:
                problems.append(f"第{ln}行未知方法'{toks[0]}' "
                                f"(bigger/max/index): {s[:60]}")
                continue
        except ValueError:
            problems.append(f"第{ln}行参数非数值: {s[:60]}")
            continue
    # 遮蔽告警: 后定义的通配符规则压过了先定义的更具体规则 —— 常见误配是
    # 把 '*'/'前缀.*' 写在具体规则后面, 把具体规则整批吞掉而不自知。
    for i, (pat, _r) in enumerate(rules):
        if not _WILD_RE.search(pat):
            continue
        for j, (epat, _er) in enumerate(rules):
            if j >= i or _WILD_RE.search(epat):
                continue  # 只警告「精确规则被后定义的通配符压掉」
            if fnmatch.fnmatchcase(epat, pat):
                problems.append(
                    f"规则'{pat}' (后定义) 已覆盖先定义的'{epat}', "
                    f"'{epat}' 将不生效; 如需保留请把它移到'{pat}'之后")
    return rules, problems


def resolve_frame_rule(rules, pkg: str):
    """按包名查首帧规则: 倒序取首个匹配的 fnmatch 模式 (后定义优先);
    无匹配 → earliest 现判定。"""
    for pat, r in reversed(list(rules or [])):
        if fnmatch.fnmatchcase(pkg, pat):
            return r["mode"], r["ms"], r["n"], r["idx"]
    return "earliest", 16.7, 5, 1


# ── [[状态]] 关键字 (v1.8.8): 主线程执行状态耗时 ──────────────────
# trace_streamer 实测 thread_state.state 取值: Running / R / R+ (被
# 抢占后就绪) / S (可中断睡眠) / D / D-IO / D-NIO (不可中断/IO 睡眠) /
# X (退出, 零时长)。[[xxx]] 内 token 解析顺序: ①库内实际取值大小写不
# 敏感匹配 (如 [[D]]) → ②下表别名 → ③未知则原样匹配并落 state_note。
# 注: interrupt 映射 D 族 (不可中断睡眠), 是冷启动期 IO/锁等待的主要
# 损耗项; X (退出) 无时长不参与窗口统计。
_STATE_ALIASES = {
    "running": ("Running",), "run": ("Running",),
    "runnable": ("R", "R+"), "ready": ("R", "R+"),
    "sleep": ("S",), "sleeping": ("S",), "interruptible": ("S",),
    "interrupt": ("D", "D-IO", "D-NIO"), "uninterruptible": ("D", "D-IO", "D-NIO"),
    "disk": ("D", "D-IO", "D-NIO"), "disk_sleep": ("D", "D-IO", "D-NIO"),
    "exit": ("X",), "stopped": ("T",),
}


def _interval_union_ns(intervals: list) -> float:
    """区间并集总长 (ns)。按左端排序后线性合并重叠/嵌套区间。

    用于关键字累计耗时: 调用栈是树形结构, 父节点 dur 天然包含子节点,
    同名/嵌套命中节点 (如 Evaluate 内再嵌 Evaluate) 若按 dur 直和会重复
    计时长 → 数据虚高 (实测 com.huawei.hmos.notepad R1 主线程 Evaluate:
    直和 106.57ms vs 并集 81.76ms)。"""
    if not intervals:
        return 0.0
    total = 0.0
    cur_s = cur_e = None
    for s, e in sorted(intervals):
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        elif e > cur_e:
            cur_e = e
    if cur_e is not None:
        total += cur_e - cur_s
    return total


def analyze_trace(db_path: str, pkg_name: str, keywords: list,
                  first_frame_mode: str = "earliest",
                  vsync_min_ms: float = 16.7, vsync_top_n: int = 5,
                  vsync_index: int = 1) -> dict:
    """分析 trace_streamer 生成的 SQLite db，返回性能指标。

    返回:
      {
        "coldstart_ms": float or None,
        "keyword_durations": { <display>: {"total_ms": float, "raw_ms": float,
                                           "count": int, "by_name": {节点名: 次数}} },
      }
    total_ms = 命中节点区间并集 (嵌套去重后); raw_ms = 未去重 dur 直和。
    统计口径 (真实 trace 校准, v1.5.0):
      - 仅统计目标进程「主线程」的调用栈。worker 线程 (OS_TaskWorker 等)
        同样有模块 Instantiate/Evaluate, 并入求和会数倍虚高 (实测 0.126→15.85)。
      - 首帧终点可由 first_frame_mode 选择 (冷启动耗时与关键字截窗右端同步):
          earliest            = 现口径: 首帧marker与首个UIVsyncCallback取较早者
          first_vsync         = 首个 vsync 周期结束 (首帧渲染链走完)
          first_vsync_over_n  = 首个 dur≥vsync_min_ms 的 vsync 帧 (跳过极短空转帧)
          max_first_n_vsync   = 前 vsync_top_n 个周期中 dur 最大帧的周期结束 (卡帧口径)
          index               = 第 vsync_index 个周期结束 (1 基; 1 = 首个 vsync 帧)
        vsync 周期 = UIVsyncCallback/UIVsyncTask[/OnVsyncCallback/OnVsyncEvent
        及其 [inputHandling/[layoutMeasure 子段, 按 timestamp 键合并; 无周期节点
        或未知模式自动回落 earliest 并在 frame_note 说明。
      - 关键字累计耗时 = 窗口 (主线程最早 ts → 选定终点) 内全部命中节点
        (子串匹配) 的 dur 区间并集: 调用栈父节点 dur 天然包含子节点,
        嵌套/重叠命中只计一次墙钟时长, 避免直和把嵌套段重复累加而虚高;
        跨界节点按右端裁剪。raw_ms 保留未去重的 dur 直和口径供对账
        (旧版口径即直和)。前导 * 关键字例外: 不受截窗约束, 按主线程
        全周期区间并集 (显示名后缀「(全程)」), 不影响冷启动耗时与其他关键字。
      - 冷启动耗时 = 选定终点 - 主线程最早 ts。
      - [[state]] 关键字 (v1.8.8): 不走调用栈, 改查主线程 thread_state 表
        的状态段时间线, 窗口 = 主线程最早 ts → 冷启动终点 (到首帧);
        running/runnable/sleep/interrupt 等别名及库内状态码均可写,
        别名映射见 _STATE_ALIASES; 各状态段天然互斥, 合计≈冷启动耗时,
        可与 coldstart_ms 互相对账; 报表列名后缀「(状态)」。
    实测对照 (com.ss.hm.article.lite R1, 主线程; 首个vsync周期 dur=89.44ms,
      结束于 t+1147.14ms; earliest 终点即首帧 marker=t+1140.56ms):
      HiSmartPerf Instantiate 全量=0.12604ms/161 (不截窗); 截窗至首个vsync完成
      =0.0349ms/45; 旧全线程+方法A=15.85ms (严重虚高)。
      注: 该组对照为 dur 直和口径 (现 raw_ms 字段); total_ms 改区间并集后,
      无嵌套样本两口径相等, 有嵌套时 total ≤ raw。"""
    import sqlite3 as sql
    out = {"coldstart_ms": None, "keyword_durations": {}}
    if not os.path.isfile(db_path):
        return out
    try:
        conn = sql.connect(db_path)
    except Exception:
        return out

    # 1. 找进程: name LIKE %suffix%（取包名末尾 15 字，避免进程名被截断）
    suffix = pkg_name[-15:] if len(pkg_name) > 15 else pkg_name
    procs = conn.execute(
        "SELECT id, ipid, name FROM process WHERE name LIKE ?", (f"%{suffix}%",)
    ).fetchall()
    if not procs:
        conn.close()
        return out

    # 合并所有匹配进程的调用栈节点（按 ts 排序）
    markers = ["firstDraw", "DrawFrame", "RSMainThread::DoWindowRender",
              "H:RSModifier::Draw", "H:RenderFrame"]

    # 主线程筛选 (HiSmartPerf 口径): 优先 is_main_thread 列; 旧版
    # trace_streamer 无此列时兑底「线程名==进程名」; 再不行回退全线程,
    # 避免异常 schema 下直接零数据。
    _tcols = {r[1] for r in conn.execute("PRAGMA table_info(thread)")}
    cold_start = None
    # 取每个进程主线程的调用栈节点（callid IN 主线程 thread.id）;
    # 同步收集其 itid 供 [[状态]] 关键字查 thread_state 表
    nodes = []
    main_itids = []
    for _id, ipid, pname in procs:
        trows = []
        if "is_main_thread" in _tcols:
            trows = conn.execute(
                "SELECT id, itid FROM thread WHERE ipid = ? AND is_main_thread = 1",
                (ipid,)).fetchall()
        if not trows:
            trows = conn.execute(
                "SELECT id, itid FROM thread WHERE ipid = ? AND name = ?",
                (ipid, pname)).fetchall()
        if not trows:
            trows = conn.execute(
                "SELECT id, itid FROM thread WHERE ipid = ?", (ipid,)).fetchall()
        if not trows:
            continue
        tids = [r[0] for r in trows]
        main_itids += [r[1] for r in trows if r[1] is not None]
        rows = conn.execute(
            "SELECT id, parent_id, name, depth, ts, dur FROM callstack "
            "WHERE callid IN (" + ",".join("?" * len(tids)) + ") "
            "AND dur IS NOT NULL AND dur >= 0 ORDER BY ts", tids
        ).fetchall()
        for r in rows:
            nodes.append({
                "id": r[0], "parent_id": r[1] if r[1] is not None and r[1] != 4294967295 else None,
                "name": r[2] or "", "depth": r[3] or 0, "ts": r[4] or 0, "dur": r[5] if r[5] is not None else 0,
            })

    if not nodes:
        conn.close()
        return out

    min_ts = min(n["ts"] for n in nodes)

    # 2. 首帧终点与冷启动耗时 (first_frame_mode 可选, v1.5.0)
    sorted_nodes = sorted(nodes, key=lambda n: n["ts"])
    ui_frame_ts = None
    for n in sorted_nodes:
        if any(m in n["name"] for m in markers):
            ui_frame_ts = n["ts"] + n["dur"]
            break
    vsync_end_ts = None
    for n in sorted_nodes:
        if "UIVsyncCallback" in n["name"]:
            vsync_end_ts = n["ts"] + n["dur"]
            break

    # vsync 周期提取: 多家族节点按 timestamp 键合并 (真机实测三种发行形态:
    # "H:UIVsyncTask[timestamp:A][vsyncID:B].." 含 inputHandling/layoutMeasure 子段,
    # "H:OnVsyncCallback A:B|..", "H:OnVsyncEvent now:A|.." 共享同一 timestamp A)。
    _mk = ("UIVsyncCallback", "UIVsyncTask[", "OnVsyncCallback", "OnVsyncEvent")
    _ckey = re.compile(r"timestamp[:=](\d+)|now[:=](\d+)|vsyncID[:=](\d+)")
    cycles = {}
    for n in sorted_nodes:
        nm = n["name"]
        if not any(m in nm for m in _mk):
            continue
        if "OnVsyncCallback" in nm:
            _mt = re.search(r"OnVsyncCallback\s+(\d+)", nm)
        else:
            _mt = _ckey.search(nm)
        key = ((_mt.group(1) or _mt.group(2) or _mt.group(3)) if _mt else None) or f"t{n['ts']}"
        g = cycles.get(key)
        if g is None:
            cycles[key] = [n["ts"], n["ts"] + n["dur"]]
        else:
            g[0] = min(g[0], n["ts"])
            g[1] = max(g[1], n["ts"] + n["dur"])
    cyc_list = sorted(cycles.values(), key=lambda g: g[0])

    mode = str(first_frame_mode or "earliest").strip().lower()
    frame_note = ""
    end_ts = None
    if mode != "earliest":
        pick = None
        if not cyc_list:
            frame_note = "未见 vsync 周期节点, 回落 earliest"
        elif mode == "first_vsync":
            pick = cyc_list[0]
            frame_note = f"首个vsync周期 dur={(pick[1] - pick[0]) / 1e6:.2f}ms"
        elif mode == "first_vsync_over_n":
            _thr = max(0.0, float(vsync_min_ms)) * 1_000_000.0
            pick = next((g for g in cyc_list if g[1] - g[0] >= _thr), None)
            if pick is None:
                pick = cyc_list[0]
                frame_note = f"{len(cyc_list)}个周期无≥{vsync_min_ms}ms帧, 回落首个 "
            else:
                frame_note = f"首个≥{vsync_min_ms}ms的vsync帧 dur={(pick[1] - pick[0]) / 1e6:.2f}ms"
        elif mode == "max_first_n_vsync":
            _N = max(1, int(vsync_top_n))
            _head = cyc_list[:_N]
            pick = max(_head, key=lambda g: g[1] - g[0])
            frame_note = (f"前{len(_head)}周期最大帧(周期{cyc_list.index(pick) + 1}) "
                          f"dur={(pick[1] - pick[0]) / 1e6:.2f}ms")
        elif mode == "index":
            _i = max(1, int(vsync_index))
            if _i <= len(cyc_list):
                pick = cyc_list[_i - 1]
                frame_note = f"第{_i}/{len(cyc_list)}周期 dur={(pick[1] - pick[0]) / 1e6:.2f}ms"
            else:
                pick = cyc_list[-1]
                frame_note = f"请求第{_i}周期超出(共{len(cyc_list)}个), 用末周期"
        else:
            frame_note = f"未知模式'{mode}', 回落 earliest"
        if pick is not None:
            end_ts = pick[1]
        elif frame_note.startswith(("未见", "未知")):
            mode = "earliest"
    if mode == "earliest":
        cands = [x for x in (ui_frame_ts, vsync_end_ts) if x is not None]
        end_ts = min(cands) if cands else None
    if end_ts and end_ts > min_ts:
        cold_start = (end_ts - min_ts) / 1_000_000.0
    out["coldstart_ms"] = cold_start
    out["frame_mode"] = mode
    out["frame_note"] = frame_note
    # 各周期起始偏移 (ms, 相对主线程最早 ts), 最多前10个, 供日志/JSON 排查
    out["vsync_cycles_ms"] = [round((g[0] - min_ts) / 1e6, 2) for g in cyc_list[:10]]

    # 关键字统计窗口右端: 跟随所选首帧终点; earliest 维持现口径回落链
    # (UIVsyncCallback → UIVsyncTask[ → OnVsyncCallback → 首帧 marker 结束 → 不截窗)。
    if mode != "earliest" and end_ts is not None:
        kw_win_end = end_ts
    else:
        kw_win_end = None
        for _m in ("UIVsyncCallback", "UIVsyncTask[", "OnVsyncCallback"):
            for n in sorted_nodes:
                if _m in n["name"]:
                    kw_win_end = n["ts"] + n["dur"]
                    break
            if kw_win_end:
                break
        if kw_win_end is None:
            kw_win_end = ui_frame_ts

    # 3. 关键字累计耗时: 启动→首次vsync完成窗口内命中节点 dur 区间并集 (嵌套去重)
    id_map = {n["id"]: n for n in nodes}
    # parent_id -> 子节点列表索引: "up" 模式找后代时避免 O(N) 全表扫描
    # (本函数在 to_thread 工作线程内运行, 长时间持 GIL 会拖慢事件循环侧的 Python 工作)
    children_map = {}
    for n in nodes:
        children_map.setdefault(n["parent_id"], []).append(n)
    # 解析关键字: [a->{b}] -> down, [a<-{b}] -> up, 其它 -> plain
    # 解析关键字: 前导 * = 全程关键字 (不受截窗, 按主线程全周期累计,
    # 不影响冷启动终点); [[state]] = 主线程执行状态耗时 (thread_state 表,
    # 窗口=启动→首帧终点); [a->{b}] -> down, [a<-{b}] -> up, 其它 -> plain。
    parsed = []
    for kw in keywords:
        s = kw.strip()
        clip = True
        if s.startswith("*"):
            clip = False
            s = s[1:].strip()
        if not s:
            continue
        if s.startswith("[[") and s.endswith("]]"):
            # 多码分隔用 '|' (外层 kw_list 按逗号切分, 逗号会被撕碎)
            _toks = [t.strip() for t in re.split(r"[|,]", s[2:-2]) if t.strip()]
            if not _toks:
                continue
            _sd = ",".join(_toks) + "(状态)" + ("" if clip else "(全程)")
            parsed.append(("state", _sd, [t.lower() for t in _toks], clip))
            continue
        disp = s if clip else f"{s}(全程)"
        if s.startswith("[") and s.endswith("]"):
            inner = s[1:-1]
            if "->" in inner:
                chain = [p.strip().strip("{}").lower() for p in inner.split("->") if p.strip().strip("{}")]
                parsed.append(("down", disp, chain, clip))
                continue
            if "<-" in inner:
                chain = [p.strip().strip("{}").lower() for p in inner.split("<-") if p.strip().strip("{}")]
                parsed.append(("up", disp, chain, clip))
                continue
        parsed.append(("plain", disp, [s.lower()], clip))

    kw_out = {_t[1]: {"total_ms": 0.0, "raw_ms": 0.0, "count": 0, "by_name": {},
                      "_ivs": []}
              for _t in parsed}

    def _hit(item: str, name_l: str) -> bool:
        # 子串匹配 (旧口径): 真机实测打点节点名带装饰 (如
        # "H:SourceTextModule::Instantiate|M47"), 精确全名匹配会零命中。
        return item in name_l

    def node_matches(node, mode, chain):
        nm = node["name"].lower()
        if mode == "plain":
            return _hit(chain[0], nm)
        if mode == "down":
            # 子节点匹配 chain 末项，向上找父节点链匹配前面各项
            if not chain or not _hit(chain[-1], nm):
                return False
            if len(chain) == 1:
                return True
            remaining = list(reversed(chain[:-1]))
            cur = node
            for _ in range(200):
                pid = cur.get("parent_id")
                if pid is None or pid not in id_map:
                    return False
                parent = id_map[pid]
                if remaining and _hit(remaining[0], parent["name"].lower()):
                    remaining.pop(0)
                    if not remaining:
                        return True
                cur = parent
            return not remaining
        if mode == "up":
            # 当前节点匹配 chain[0]，且存在后代匹配 chain[1]
            if len(chain) < 2 or not _hit(chain[0], nm):
                return False
            # BFS 后代找 chain[1] (经 children_map 索引, 不再全表扫描)
            stack = [node["id"]]
            visited = set()
            while stack:
                nid = stack.pop()
                if nid in visited:
                    continue
                visited.add(nid)
                for n2 in children_map.get(nid, ()):
                    if _hit(chain[1], n2["name"].lower()):
                        return True
                    stack.append(n2["id"])
            return False
        return False

    # 嵌套去重口径: 命中节点先按 (裁剪后) 区间收集, total_ms 取区间并集
    # —— 调用栈是树形, 父节点 dur 已包含子节点, 嵌套命中直和会重复计时
    # (实测 notepad R1 Evaluate 14 命中里 7 个嵌在同名祖先内, 直和虚高
    # ~30%); raw_ms 保留旧直和口径供与 HiSmartPerf/历史报表对账。
    # 截窗关键字 (默认): 节点跨窗口右端裁剪到右端, 完全在窗口外的节点
    # 不计 (首帧后懒加载段); 前导 * 全程关键字: 不受截窗约束, 按主线程
    # 全周期累计 (不影响冷启动终点与其他关键字口径)。
    _any_full = any(not _clip for _m, _d, _c, _clip in parsed
                    if _m != "state")
    for n in nodes:  # SQL 已按 ts 排序
        if n["dur"] <= 0:
            continue
        # 无全程关键字时保留旧快速跳过 (窗口右端之后的节点不再参与)
        if (kw_win_end is not None and n["ts"] >= kw_win_end
                and not _any_full):
            continue
        dur_ns_clip = n["dur"]
        if kw_win_end is not None and n["ts"] + dur_ns_clip > kw_win_end:
            dur_ns_clip = kw_win_end - n["ts"]
        for mode, disp, chain, clip in parsed:
            if mode == "state":
                continue  # 状态关键字走 thread_state 表, 不参与调用栈匹配
            dur_ns = dur_ns_clip if clip else n["dur"]
            if dur_ns <= 0:
                continue
            if not node_matches(n, mode, chain):
                continue
            info = kw_out[disp]
            info["raw_ms"] += dur_ns / 1_000_000.0  # 未去重直和 (对账口径)
            info["_ivs"].append((n["ts"], n["ts"] + dur_ns))
            info["count"] += 1
            # 记录计入节点的名称分布: total_ms 究竟由哪些节点累计而来,
            # 与 HiSmartPerf 对账或多/漏计排查时第一眼可核。
            bn = info["by_name"]
            nm_key = (n["name"] or "")[:80]
            bn[nm_key] = bn.get(nm_key, 0) + 1

    # 4. [[状态]] 关键字: 主线程执行状态耗时 (thread_state 表)。
    #    窗口 = 主线程最早 ts → 冷启动终点 (到首帧, 与 coldstart_ms 同右端;
    #    无首帧终点时回落 kw_win_end)。状态段是墙钟时间线, 理论上
    #    running+runnable+sleep+interrupt ≈ coldstart_ms, 可互相对账;
    #    段间重叠 (异常 schema) 仍按区间并集去重。X (退出) 段无时长自然跳过。
    state_parsed = [p for p in parsed if p[0] == "state"]
    if state_parsed:
        try:
            _st_all = [r[0] for r in conn.execute(
                "SELECT DISTINCT state FROM thread_state") if r[0]]
        except Exception:
            _st_all = []
        if not _st_all:
            out["state_note"] = "thread_state 表缺失/为空, [[状态]] 关键字无数据"
        elif not main_itids:
            out["state_note"] = "未定位到主线程 itid, [[状态]] 关键字无数据"
        else:
            _st_lower = {x.lower(): x for x in _st_all}
            _swin_end = end_ts if end_ts is not None else kw_win_end
            _iph = ",".join("?" * len(main_itids))
            _unknown = []
            for _m, disp, toks, clip in state_parsed:
                codes = []
                for t in toks:
                    # kmap 命中是单字符串, 别名是元组 —— 统一成可迭代的码列
                    v = _st_lower.get(t)
                    hit = (v,) if v is not None else _STATE_ALIASES.get(t)
                    if hit is None:
                        _unknown.append(t)
                        hit = (t,)
                    for c in hit:
                        if c not in codes:
                            codes.append(c)
                if not codes:
                    continue
                cq = ",".join("?" * len(codes))
                info = kw_out[disp]
                for st0, ts0, dur0 in conn.execute(
                        "SELECT state, ts, dur FROM thread_state "
                        f"WHERE itid IN ({_iph}) AND state IN ({cq})",
                        main_itids + codes):
                    if not dur0 or dur0 <= 0:
                        continue
                    s0, e0 = ts0, ts0 + dur0
                    if clip:
                        if s0 < min_ts:
                            s0 = min_ts
                        if _swin_end is not None and e0 > _swin_end:
                            e0 = _swin_end
                        if e0 <= s0:
                            continue
                    info["raw_ms"] += (e0 - s0) / 1_000_000.0
                    info["_ivs"].append((s0, e0))
                    info["count"] += 1
                    info["by_name"][st0] = info["by_name"].get(st0, 0) + 1
            if _unknown:
                out["state_note"] = ("未知状态名 '"
                                     + ",".join(sorted(set(_unknown)))
                                     + "' (对应关键字将为 0)")

    for info in kw_out.values():
        # total_ms = 区间并集 (嵌套只计一次)
        info["total_ms"] = _interval_union_ns(info.pop("_ivs")) / 1_000_000.0
        # by_name 仅保留按次数 Top 8, 防 summary.json 膨胀
        _bn = info.pop("by_name")
        info["by_name"] = dict(sorted(_bn.items(), key=lambda kv: -kv[1])[:8])
    out["keyword_durations"] = kw_out
    conn.close()
    return out


async def _analyze_trace_async(result: dict, trace_local: str, trace_db: str,
                               trace_zip: str, pkg_name: str, kw_list: list,
                               first_frame_mode: str = "earliest",
                               vsync_min_ms: float = 16.7, vsync_top_n: int = 5,
                               vsync_index: int = 1):
    """后台任务: trace_streamer 转换 → 性能分析 → zip 归档，不阻塞测试轮次。
    结果写回 result 字典（metrics / trace_archive）；db 为内部中间产物，
    分析完即删, 不进报表。

    转换是 asyncio 子进程; sqlite 全量加载+纯 Python 匹配 (CPU 密集) 与
    zip 压缩归档投递线程池 (to_thread), 期间事件循环仍可调度全部设备协程。"""
    dev_short = (result.get("device_id") or "dev")[-8:]
    tag = f"[{pkg_name}-{dev_short}-R{result.get('round','')}"
    try:
        if await convert_trace_to_db(trace_local, trace_db):
            print(f"   [{tag}] 转换为 db: {os.path.basename(trace_db)}")
            metrics = await asyncio.to_thread(analyze_trace, trace_db, pkg_name,
                                              kw_list, first_frame_mode,
                                              vsync_min_ms, vsync_top_n, vsync_index)
            result["metrics"] = metrics
            cs = metrics.get("coldstart_ms")
            if cs is not None:
                print(f"   [{tag}] 冷启动耗时: {cs:.2f} ms")
            # 首帧判定口径透传: 非默认口径或发生回落时落一行, 方便对账
            _fm = metrics.get("frame_mode") or "earliest"
            _fn = metrics.get("frame_note") or ""
            if _fm != "earliest" or _fn:
                _cyc = metrics.get("vsync_cycles_ms") or []
                print(f"   [{tag}] 首帧判定={_fm}" + (f" ({_fn})" if _fn else "")
                      + (f" 周期起点ms={[round(x) for x in _cyc]}" if _fm != "earliest" and _cyc else ""))
            for kw, info in (metrics.get("keyword_durations") or {}).items():
                if info["total_ms"] > 0 or info["count"] > 0:
                    # 附计入节点名 Top3: 与 HiSmartPerf 数值对账时直接看出
                    # total_ms 由哪些栈节点累计, 无需重跑即可判多计/漏计。
                    _bn = sorted((info.get("by_name") or {}).items(),
                                 key=lambda kv: -kv[1])
                    _detail = (" [计入节点: " + ", ".join(f"{nm} x{c}" for nm, c in _bn[:3]) + "]"
                               if _bn else "")
                    # 嵌套去重量化: 与直和 (raw_ms) 差异明显时落一行, 方便对账
                    _dup = info.get("raw_ms", 0.0) - info["total_ms"]
                    _dedup_note = (f" (直和 {info['raw_ms']:.2f}, 嵌套去重 -{_dup:.2f}ms)"
                                   if _dup > 0.005 else "")
                    print(f"   [{tag}] {kw}: {info['total_ms']:.2f} ms "
                          f"({info['count']} 次){_dedup_note}{_detail}")
            _sn = metrics.get("state_note")
            if _sn:
                print(f"   [{tag}] ⚠ 状态统计: {_sn}")
            # 无数据显式化 (实测教训: 报表空行曾完全静默, 只能人工比对发现):
            # 冷启动耗时缺失且所有关键字 0 命中 = trace 内无任一个启动打点,
            # 几乎必然是热启动/录制窗口与启动错开, 直接落警告供对账。
            # [[状态]] 条目不参与判定: 调度状态段几乎必有, 会吞掉告警。
            _kwd = metrics.get("keyword_durations") or {}
            if cs is None and not any(i.get("count") for _kk, i in _kwd.items()
                                      if "(状态)" not in _kk):
                print(f"   [{tag}] ⚠ 本轮无有效数据: trace 内未找到任何冷启动打点 "
                      "(疑似热启动或录制窗口与启动错开, 报表该轮将为空行)")
                result["error"] = ((result.get("error") or "") + " trace无冷启动打点").strip()
        else:
            print(f"   [{tag}] trace_streamer 转换失败，仅保留原始 trace。")
            result["error"] = ((result.get("error") or "") + " trace转换失败").strip()
    except Exception as e:
        print(f"   [{tag}] 分析异常: {e}")
    # 中间产物清理: 分析流程结束后删除转换出的 db (原始 trace 已/将归档为
    # zip, 需要时可重新转换); 不进报表, 结果字典仅保留 metrics/trace_archive。
    # trace_streamer 还会在 db 旁生成同名 <db>.ohos.ts 运行状态伴生文件 (~90B
    # ASCII, 无用), 一并清理。
    for _tmp in (trace_db, trace_db + ".ohos.ts"):
        try:
            if os.path.exists(_tmp):
                os.remove(_tmp)
        except OSError:
            pass
    # 归档原始 trace 为 zip (ZIP_DEFLATED 压缩属 CPU 密集, 投递线程池)
    try:
        if await asyncio.to_thread(zip_archive, trace_local, trace_zip, True):
            result["trace_archive"] = trace_zip
            print(f"   [{tag}] 归档为 zip: {os.path.basename(trace_zip)}")
    except Exception as e:
        print(f"   [{tag}] 归档异常: {e}")


def gunzip_file(src_gz: str, dst: str) -> bool:
    """就地解压 gzip 文件到 dst (阻塞式文件 IO, 协程内经 to_thread 调用)。
    返回是否成功。"""
    try:
        with gzip.open(src_gz, "rb") as f_in:
            with open(dst, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
        return True
    except Exception as e:
        print(f"   [警告] 解压 {src_gz} 失败: {e}")
        return False


# ── 轮后处理脚本 (post_script) ─────────────────────────────
# 每轮正式测试完成 (且本轮回传/分析任务结束, trace 已落盘) 后执行一次;
# 退出码非0 → 置终止事件停止全部设备剩余调度, 任务返回失败码。

def _hdc_server_from_env() -> str:
    """从 runner 注入的 XDB_HDC_PREFIX ("-s <addr>") 解析远程 hdc 服务地址。"""
    m = re.match(r"^-s\s+(.+)$", (os.environ.get("XDB_HDC_PREFIX") or "").strip())
    return m.group(1).strip() if m else ""


def _parse_post_script(script: str):
    """拆分脚本文本, 返回 (执行器 argv, 正文)。

    首行处理在任务侧统一完成, 与执行器自身注释语法无关 —— 即便 cmd
    这类不以 # 为注释的启动器, 首行 # 开头内容也一律按注释消费,
    其余正文原样交给执行器:
      #!/bin/bash / #!cmd /c / #!python3 等 → 首行为执行器声明, 剥离;
      其它 # 开头 (纯注释) → 剥离, 执行器回落平台默认;
      非 # 开头 → 不剥离, 全文即正文。
    执行器 argv 末尾自动追加脚本临时文件路径 (bash/sh/python 直接传
    文件; cmd 需写 '#!cmd /c'; powershell 需写 '#!powershell -File')。"""
    lines = script.splitlines()
    body_lines = lines
    exec_tokens = []
    if lines:
        head = lines[0].lstrip()
        if head.startswith("#!"):
            exec_tokens = head[2:].strip().split()
            body_lines = lines[1:]
        elif head.startswith("#"):
            body_lines = lines[1:]
    if not exec_tokens:
        exec_tokens = ["cmd", "/c"] if os.name == "nt" else ["/bin/sh"]
    body = "\n".join(body_lines)
    if body and not body.endswith("\n"):
        body += "\n"
    return exec_tokens, body


def _post_script_empty(v) -> bool:
    """模板值「空」判定 ({{#if}} 用): None/False/纯空白串/空容器视为空;
    0/0.0 不算空, 避免轮次、耗时等真实零值被误删。"""
    if v is None or v is False:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, (list, tuple, dict, set)):
        return len(v) == 0
    return False


def _post_script_str(v) -> str:
    """模板值 → 文本 (占位符与环境变量共用): bool 取小写 true/false,
    列表逗号连接, None 取空串。"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple, set)):
        return ", ".join(_post_script_str(x) for x in v)
    if isinstance(v, dict):
        return ", ".join(f"{k}={_post_script_str(x)}" for k, x in v.items())
    return str(v)


_POST_IF_RE = re.compile(
    r"\{\{#if\s+(\w+)\s*\}\}"                    # 条件段开头
    r"((?:(?!\{\{#if\s).)*?)"                     # 真分支 (不含嵌套开)
    r"(?:\{\{else\}\}((?:(?!\{\{#if\s).)*?))?"   # 可选 else 分支
    r"\{\{/if\}\}",                              # 条件段结尾
    re.DOTALL)


def _render_post_script(body: str, ctx: dict, tag: str = "") -> str:
    """模板渲染: 先处理 {{#if key}}内容[{{else}}内容]{{/if}} 条件段 ——
    key 值为空时整段忽略 (若该段独占一行则连行删除, 不留空行), 否则取
    真分支/else 分支; 支持任意嵌套与行内段 (逐最内层处理, 哨兵\x00 标记
    删除位置, 渲染后统一清哨兵/删空行)。未知 key 按空处理并告警。
    条件段完成后, 再做普通 {{key}} 替换。"""
    _unknown = set()
    while True:
        m = _POST_IF_RE.search(body)
        if not m:
            break
        key = m.group(1)
        if key not in ctx:
            _unknown.add(key)
        if not _post_script_empty(ctx.get(key)):
            chosen = m.group(2)
        elif m.group(3) is not None:
            chosen = m.group(3)
        else:
            chosen = "\x00"
        body = body[:m.start()] + chosen + body[m.end():]
    for k in sorted(_unknown):
        print(f"   [后处理] {tag}模板未知键 {{{{{k}}}}}: 不在参数列表, "
              "条件段按空处理")
    if "\x00" in body:
        out = []
        for ln in body.split("\n"):
            if "\x00" in ln:
                rest = ln.replace("\x00", "")
                if rest.strip():
                    out.append(rest)          # 行内段: 仅删段, 保留行
                # 整行就是被删段: 连行删除
            else:
                out.append(ln)
        body = "\n".join(out)
    for key, val in ctx.items():
        body = body.replace("{{" + key + "}}", _post_script_str(val))
    return body


def _post_script_suffix(exec_tokens: list) -> str:
    """按执行器挑选脚本临时文件后缀 (cmd/powershell 等按后缀校验文件类型)。"""
    known = {
        "cmd.exe": ".bat", "cmd": ".bat",
        "powershell.exe": ".ps1", "powershell": ".ps1",
        "pwsh.exe": ".ps1", "pwsh": ".ps1",
        "python": ".py", "python3": ".py", "py.exe": ".py",
        "sh": ".sh", "bash": ".sh", "zsh": ".sh", "ksh": ".sh", "fish": ".sh",
    }
    for tok in exec_tokens:
        ext = known.get(os.path.basename(tok).lower())
        if ext:
            return ext
    return ".bat" if os.name == "nt" else ".sh"


def _tail_lines(text: str, limit: int = 30) -> str:
    lines = (text or "").splitlines()
    if len(lines) > limit:
        return ("\n".join(lines[-limit:])
                + f"\n   ...(共 {len(lines)} 行, 仅展示末尾 {limit} 行)")
    return "\n".join(lines)


async def _run_post_round_script(script: str, ctx: dict, tag: str = "") -> int:
    """正文写入临时文件并交给声明的执行器执行, 返回退出码
    (执行器缺失/启动异常/超时300s 均按 -1 失败处理)。

    模板参数双通道注入: {{key}} 占位符替换正文 + FOXBOX_<KEY> 大写环境
    变量 (cmd 用 %FOXBOX_TRACE%, bash 用 $FOXBOX_TRACE, 皆可直接取);
    条件段 {{#if key}}内容{{/if}} / [{{else}}内容] 由任务侧渲染:
    key 值为空时整段 (含独占行) 忽略, 无需用户写 shell 条件语法。"""
    exec_tokens, body = _parse_post_script(script)
    body = _render_post_script(body, ctx, tag=tag)
    if not body.strip():
        return 0
    path = ""
    proc = None
    try:
        fd, path = tempfile.mkstemp(prefix="foxbox_post_",
                                    suffix=_post_script_suffix(exec_tokens))
        with os.fdopen(fd, "w", encoding="utf-8",
                       newline="\r\n" if os.name == "nt" else "\n") as f:
            f.write(body)
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        for key, val in ctx.items():
            env[f"FOXBOX_{key.upper()}"] = _post_script_str(val)
        print(f"   [后处理] {tag}执行: {' '.join(exec_tokens)}")
        proc = await asyncio.create_subprocess_exec(
            *exec_tokens, path,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            out_b, err_b = await asyncio.wait_for(proc.communicate(), 300)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.communicate()
            print(f"   [后处理] {tag}脚本执行超时 (300s), 按失败处理")
            return -1
        except asyncio.CancelledError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.communicate()
            raise
        rc = proc.returncode
        out = _tail_lines((out_b or b"").decode("utf-8", "replace"))
        err = _tail_lines((err_b or b"").decode("utf-8", "replace"))
        # 脚本输出合并为一条多行日志: 绕开 print 桥的逐行拆分, 避免脚本
        # 刷屏时日志面板被无上下文的碎行灌满 (原 stdout/stderr/退出码
        # 三次 print → 现在单条: 头部带退出码, 正文保留原始行结构)。
        blocks = []
        if out:
            blocks.append(f"-- stdout --\n{out}")
        if err:
            blocks.append(f"-- stderr --\n{err}")
        _log_multi(f"   [后处理] {tag}脚本输出 (退出码 {rc})", *blocks)
        # communicate() 已收尾, returncode 正常必为 int; 防 None 仅作保类型兑底
        return rc if rc is not None else -1
    except FileNotFoundError:
        print(f"   [后处理] {tag}执行器未找到: {exec_tokens[0]} "
              "(首行 #! 声明的路径需在任务机 PATH 中)")
        return -1
    except Exception as e:
        print(f"   [后处理] {tag}脚本启动异常: {e!r}")
        return -1
    finally:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass


async def run_one_round(device_id, pkg_name, round_num, total,
                        output_dir, trace_duration, launch_method,
                        phase="test",
                        enable_screenshot=False, enable_gzip=True,
                        enable_anti_self_start=True,
                        enable_thermal_control=False, thermal_threshold=40,
                        trace_post_wait_seconds=2.0,
                        enable_coldstart_verify=True, coldstart_flags="",
                        enable_first_screen_detect=True, first_screen_keywords="",
                        enable_stop_trace_early=True, warmup_duration=10.0,
                        stack_keywords="",
                        first_frame_rules=None,
                        progress_base=0, progress_span=1,
                        gates=None):
    """执行一轮完整的冷启动测试流程 (协程: 等待/子进程均让出事件循环)。

    phase: "warmup" 预热轮 / "test" 正式轮。预热轮不拉取 trace，仅启动+强杀。
    progress_base/progress_span: 本轮在整个任务进度条上占据的区间
      [progress_base, progress_base+progress_span]。轮内步骤的 0-100 进度会映射
      到这个区间，使进度条反映整体任务进度而非单轮，轮间不回退。
    gates: 设备级「静默门」事件列表 (调度层持有): 本轮后台任务完成设备侧
      flush+gzip 后置位对应事件; 本轮在启动录制/预热拉起前排空更早的门,
      保证计时窗口设备独享。
    返回该轮结果字典。
    """
    round_tag = f"[{phase} R{round_num}/{total}]"
    # 进度条文案: 「测试: 应用名 (2/5)」「预热: 应用名 (1/1)」; 显示名取预拉
    # bm labels, 缺则回落「应用N」别名。控制台日志仍用 round_tag + 全包名便于排查。
    phase_cn = "预热" if phase == "warmup" else "测试"
    round_label = f"{phase_cn}: {app_display_name(pkg_name)} ({round_num}/{total})"
    print(f"\n==== {round_tag} 开始 ====")

    # 阶段耗时记录: 打印 [计时] 行, 便于定位剩余等待点
    _t0 = time.monotonic()
    _marks = []

    def _mark(name):
        _marks.append((name, time.monotonic() - _t0))

    def _print_marks():
        parts = []
        prev = 0.0
        for name, t in _marks:
            parts.append(f"{name}+{t - prev:.1f}s")
            prev = t
        if parts:
            print("   [计时] " + "  ".join(parts) + f"  串行合计={_marks[-1][1]:.1f}s")

    async def _drain_gates():
        """排空更早轮次遗留的设备静默门: 确保其 flush+gzip 已结束。
        排空动作安排在本轮 Recent 清理/强杀之后, 等待已被重叠吸收,
        通常瞬时通过; 60s 兑底超时防后台异常导致死锁。"""
        for ev in list(gates or []):
            try:
                await asyncio.wait_for(ev.wait(), 60)
            except asyncio.TimeoutError:
                print("   [警告] 上轮落盘/压缩门等待超时, 强行继续本轮")
            finally:
                if gates is not None and ev in gates:
                    gates.remove(ev)

    # Map an in-round 0-100 percent to the overall task progress, so the bar
    # advances monotonically across rounds (never resets to 0 between rounds).
    async def step_progress(step: str, pct: int):
        await report_progress(step, int(progress_base + pct * progress_span / 100))

    await step_progress(round_label, 0)

    round_dir = os.path.join(output_dir, f"{phase}_round_{round_num}")
    os.makedirs(round_dir, exist_ok=True)

    result = {
        "phase": phase,
        "round": round_num,
        "device_id": device_id,
        "pkg_name": pkg_name,
        "launch_method": launch_method,
        "trace_duration": trace_duration,
        "output_dir": round_dir,
        "trace_file": None,
        "trace_archive": None,
        "metrics": None,
        "pre_screenshot": None,
        "post_screenshot": None,
        "status": "ok",
        "error": "",
    }

    local_config = os.path.join(round_dir, "hiprofiler.config")
    # 本轮全部设备端临时文件唯一命名: <pkg>-<device>-R<round>-<µs 时间戳>。
    # 微秒级时间戳保证重试/相邻轮次不碰撞——这是「上轮回传在后台与下一轮
    # 并行」能安全成立的前提 (后台只回传/删除本轮文件)。
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    dev_short = device_id[-8:] if device_id else "dev"
    trace_name = f"{pkg_name}-{dev_short}-R{round_num}-{ts}"
    remote_trace = f"{REMOTE_TMP_DIR}/{trace_name}.htrace"
    remote_config = f"{REMOTE_TMP_DIR}/{trace_name}.hiprofiler.config"
    remote_pre_png = f"{REMOTE_TMP_DIR}/{trace_name}_pre.png"
    remote_post_png = f"{REMOTE_TMP_DIR}/{trace_name}_post.png"

    try:
        # 0. 设备连接检查: 断连时通知用户并等待，确认重连后继续
        # (仅挂起本协程, 其他设备不受影响)
        if not await ensure_device_connected(device_id, context=f"{phase} R{round_num}/{total}"):
            result["status"] = "error"
            result["error"] = "设备断连未恢复"
            return result

        # 0b. 温控检测 (并行化): 首读温度与清理强杀并发挂起 (省一次串行
        # RTT); 结果统一由 _thermal_gate() 在清理完成后、录制/拉起开始前收——
        # 超阈降温等待不消耗录制窗口 (若在 spawn 后才拦会白烧 trace 时长);
        # 预热/正式两条分支都只调一次, 路径统一。
        temp_task = (_spawn_bg(read_temperature(device_id),
                               name=f"thermal-{device_id[-6:]}")
                     if enable_thermal_control else None)

        async def _thermal_gate():
            """等并行温度首读结果; 超阈则循环等待降温到阈值以下再放行。"""
            if temp_task is None:
                return
            temp = await temp_task
            if temp is None:
                if device_id not in _temp_warned:
                    _temp_warned.add(device_id)
                    print("   [温控] 该设备无法读取电池温度, 本机后续轮次跳过温控"
                          " (非静默: 温控保护实际未生效)")
                return
            if temp <= thermal_threshold:
                return
            print(f"  [温控] 设备温度 {temp}°C > 阈值 {thermal_threshold}°C, 等待降温...")
            await step_progress(f"{round_label} · 温控等待({temp}°C)", 25)
            while True:
                # 降温等待只挂起本设备协程, 其他设备照常测试
                await asyncio.sleep(10)
                t2 = await read_temperature(device_id)
                if t2 is None:
                    print("   [温控] 降温期间温度读取失败, 按当前值继续测试")
                    break
                temp = t2
                if temp <= thermal_threshold:
                    break
            print(f"  [温控] 温度降至 {temp}°C, 继续测试")

        # 2. 清理 Recent 后台任务栏 + 强杀应用: 两条子流程互不相干
        # (UI 自动化 vs aa/kill 进程操作), 并行执行把强杀的秒级耗时完全
        # 藏进清理窗口; 防自启前置强杀仍在 Trace 部署前单独执行。
        # 降频: 预热轮必清; 测试轮按 recents_interval_rounds (0=每轮, N=每
        # N 轮一次, 首轮即清) 决定是否呼出面板, 跳过时仅强杀目标应用。
        need_clear = True
        # 预热不再强制全量: 任务首条未获授权自然走全量建立链, 此后全程信任盲清
        _force_clear = False
        if phase == "test" and recents_interval_rounds > 0:
            _seq = recents_round_seq.get(device_id, 0) + 1
            recents_round_seq[device_id] = _seq
            need_clear = _force_clear = ((_seq - 1) % recents_interval_rounds == 0)
        if need_clear:
            _clear_coro = clear_recent_tasks(device_id, force=_force_clear)
        else:
            print(f"   [Recent] 降频: 本轮跳过后台清理 "
                  f"(每 {recents_interval_rounds} 测试轮强制一次; 目标应用仍会强杀)")
            _clear_coro = asyncio.sleep(0)
        await asyncio.gather(_clear_coro,
                             force_stop_and_kill_app(device_id, pkg_name))
        _mark("清理强杀")

        # 温控门点: 回收并行首读的温度结果 (超阈在此循环降温), 然后才进预热
        # 拉起或部署录制 —— 等待发生在任何计时/录制开始之前。
        await _thermal_gate()

        if phase == "warmup":
            # 预热轮: 仅启动应用并等待，然后强杀，不录制 trace。
            # 旧实现固定 sleep(trace_duration) (默认 20s) 纯属无效等待;
            # 现按独立预热时长 warmup_duration (默认 10s) 控制, 与录制时长解耦。
            # 不再「命中即退」: warmup_duration 是硬下限, 首屏命中早于下限也
            # 静置满; 应用起得慢命中晚于下限时延长到命中 (+2s 静置让首屏后
            # 数据加载完), 延长封顶 trace_duration。未开启检测则静置满下限。
            await step_progress(f"{round_label} · 启动预热", 40)
            await _drain_gates()
            # 截图通道预热: 通道缓存是任务级, 且预热轮不截图 —— 设备上第一个
            # 测试轮的 pre 截图必先撞死已移除的 snapshot_display 再回落,
            # 实测双通道+落地校验全程 ~8-12s, 全部落在录制窗口内把冷启动推向
            # 自停线 (R1 又慢又易丢打点的结构性根源)。在预热轮后台空跑一次
            # 建立缓存 (不占串行时间), 首个测试轮即与后续轮同速。
            if enable_screenshot:
                async def _warm_shot_channel():
                    probe = f"{REMOTE_TMP_DIR}/fox_shot_probe.png"
                    try:
                        if await capture_screenshot(device_id, probe, quiet=True):
                            await run_hdc(device_id, ["shell", "rm", "-f", probe])
                    except Exception:
                        pass
                _spawn_bg(_warm_shot_channel(), name=f"shotprobe-{device_id[-6:]}")
            if not await launch_app(device_id, pkg_name, launch_method):
                raise RuntimeError(f"{pkg_name} 预热阶段拉起失败")
            _mark("拉起")
            if enable_first_screen_detect and first_screen_keywords:
                # 下限 = warmup_duration; 上限 = min(首屏命中+静置, trace_duration)
                _wu_t0 = time.monotonic()
                _wu_floor = float(warmup_duration) if warmup_duration and warmup_duration > 0 else 0.0
                _wu_cap = max(_wu_floor,
                              float(trace_duration) if trace_duration and trace_duration > 0 else _wu_floor)
                _wu_hit = await _poll_first_screen(device_id, first_screen_keywords,
                                                   max_polls=30, deadline=_wu_t0 + _wu_cap)
                _wu_end = _wu_floor
                if _wu_hit:
                    _wu_end = max(_wu_end, time.monotonic() - _wu_t0 + 2.0)
                _wu_end = min(_wu_end, _wu_cap)
                _wu_rem = _wu_end - (time.monotonic() - _wu_t0)
                if _wu_rem > 0:
                    print(f"   [预热] 静置至 {_wu_end:.1f}s "
                          f"(下限 {warmup_duration:g}s, 上限 {trace_duration}s)...")
                    await asyncio.sleep(_wu_rem)
                if not _wu_hit:
                    print(f"   [预热] 首屏未在上限 {_wu_cap:.1f}s 内命中, 到点结束预热")
            else:
                await asyncio.sleep(float(warmup_duration) if warmup_duration > 0 else 5.0)
            await force_stop_and_kill_app(device_id, pkg_name)
            _mark("预热等待")
            await step_progress(f"{round_label} 完成", 100)
            _print_marks()
            print(f"==== {round_tag} 预热完成 ====")
            return result

        # 3. 部署并启动 Trace 报取 (含防自启前置强杀)
        # 设备静默门: 上轮 flush+gzip 结束前不开新录制, 但排空发生在本轮
        # 清理/强杀之后 —— 等待窗口已被重叠吸收, 通常瞬时通过。
        await step_progress(f"{round_label} · 启动 Trace", 30)
        await _drain_gates()
        await deploy_and_start_trace(device_id, pkg_name, local_config, trace_duration,
                                     enable_anti_self_start=enable_anti_self_start,
                                     remote_trace_path=remote_trace,
                                     remote_config_path=remote_config)
        _mark("部署录制")
        # 录制自停时刻基准: 必须取「spawn 附近」(deploy 刚返回) 而非 deploy 前。
        # hiprofiler 的 -t 计时自 spawn 起算; 旧基准含 deploy 全程 (配置下发/
        # 轻强杀实测 7~11s), 使首屏截止点比真实自停线早 10~15s: 关键词不
        # 命中的应用在冷启动打点落地前就被 SIGINT 截窗 → 该轮无数据 (首轮
        # deploy/截图最慢, 必现)。
        _t_trace0 = time.monotonic()

        # 3b/4. pre 截图与录制武装窗口重叠: 抓取本身即耗数秒 hdc, 天然覆盖
        # ftrace 分类下发窗口; 拉起前由 verify_recorder_ready 补足「距 spawn ≥
        # 1.5s + TRACE_ARM_DELAY」并做存活校验 (武装语义不变)。设备端截取
        # 失败则记录, 回传阶段据此跳过盲拉。
        shot_pre_ok = shot_post_ok = False
        if enable_screenshot:
            shot_pre_ok = await capture_screenshot(device_id, remote_pre_png)
        await verify_recorder_ready(device_id, trace_duration, pkg_name)

        # 5. 正式启动目标应用（拉起失败则快速终止本轮，不浪费 trace 录制）
        await step_progress(f"{round_label} · 冷启动应用", 45)
        if not await launch_app(device_id, pkg_name, launch_method):
            # 本轮无有效数据, 不必等待 hiprofiler 落盘退出
            await stop_trace(device_id, wait_exit=False)
            raise RuntimeError(f"{pkg_name} 拉起失败，本轮无效")
        _mark("拉起")

        # 6. 首屏检测: 轮询 dumpLayout 搜索首屏关键词（主页面检查），命中即认为主页面加载完成。
        # 不命中时的重试截止点 = trace 任务总时长结束处 (录制自停时刻): 无论
        # dumpLayout 多慢, 等待绝不越过录制本身 (此前按剩余秒数封顶仍会叠加
        # 部署/拉起耗时; 再早的版本无封顶, 实测整轮白等 53~93s)。
        if enable_first_screen_detect and first_screen_keywords:
            await step_progress(f"{round_label} · 首屏检测", 50)
            _fs_deadline = (_t_trace0 + float(trace_duration)) if trace_duration and trace_duration > 0 else 0
            if not await _poll_first_screen(device_id, first_screen_keywords,
                                            max_polls=30, deadline=_fs_deadline):
                print("   [首屏] 录制时长内未命中关键词 (默认关键词可能不符该应用, "
                      "建议将首屏关键词设为其主界面可见文本); 录制已到点自停, 不影响数据")
        _mark("首屏")

        # 7. 截图 (首屏后)
        if enable_screenshot:
            shot_post_ok = await capture_screenshot(device_id, remote_post_png)

        # 8. 停止 Trace 录制 (仅发 SIGINT 不等待): 落盘等待/设备端 gzip/回传/
        # 分析全部挪入后台任务, 与下一轮的清理强杀阶段重叠; 下一轮启动
        # 录制前排空本轮登记的「设备静默门」, 保证计时窗口设备独享。
        # enable_stop_trace_early=false: 首屏命中 (或未开启检测/未命中) 后
        # 不提前 SIGINT, 等到 -t 到点自停线再继续, 保留完整录制窗口数据。
        await step_progress(f"{round_label} · 停止 Trace", 65)
        if not enable_stop_trace_early and trace_duration and float(trace_duration) > 0:
            _rem = (_t_trace0 + float(trace_duration)) - time.monotonic()
            if _rem > 0:
                print(f"   [停录] 未开启提前停录: 等待录制到点自停 (剩余 {_rem:.1f}s)...")
                await _sleep_or_abort(_rem)
        _mark("停录")
        await stop_trace(device_id, wait_exit=False)

        # 9. 后台数据流水线
        await step_progress(f"{round_label} · 回传数据", 75)
        pre_png = os.path.join(round_dir, "pre.png")
        post_png = os.path.join(round_dir, "post.png")
        trace_local = os.path.join(round_dir, f"{trace_name}.htrace")
        trace_gz = os.path.join(round_dir, f"{trace_name}.htrace.gz")
        trace_db = os.path.join(round_dir, f"{trace_name}.db")
        trace_zip = os.path.join(round_dir, f"{trace_name}.zip")
        kw_list = [k.strip() for k in (stack_keywords or "").split(",") if k.strip()]
        # 本轮首帧判定: 多行规则表按包名查表, 未列包自动现口径 (v1.6.1)
        _frm_mode, _frm_ms, _frm_n, _frm_idx = resolve_frame_rule(first_frame_rules, pkg_name)

        # 设备静默门: 设备侧 flush+gzip 结束 (设备重新空闲) 即置位;
        # 无论后台成败都必须在 finally 置位, 否则会卡死后续轮次。
        gate = asyncio.Event()

        async def _bg_fetch_and_analyze():
            gz_ready = False
            # gzip 收益估算采样量 (仅 enable_gzip 且成功回传时参与计算)
            gz_raw_b = 0
            gz_gz_b = 0
            t_gzip = 0.0
            t_recv = 0.0
            t_unzip = 0.0
            try:
                # 9a. 设备侧: 轮询等 hiprofiler_cmd 退出 (文件写完关闭)
                # + 落盘安全余量 + 就地 gzip。这一段与下一轮的 Recent
                # 清理/强杀 (非计时阶段) 重叠执行, 门控保证录制前已完成。
                if not await _wait_hiprofiler_exit(device_id):
                    print("   [警告] hiprofiler_cmd 退出等待超时, 继续后续流程")
                if trace_post_wait_seconds > 0:
                    # 落盘缓冲: 低 IO 性能设备的可配安全余量
                    await asyncio.sleep(float(trace_post_wait_seconds))
                if enable_gzip:
                    print("   [设备端] 就地 Gzip 压缩 trace...")
                    # 单条 shell 完成 wc→gzip→wc: 一次往返同时拿到压缩前后体积
                    # (供传输收益估算), 并替代原「gzip + 存在性检查」两次往返。
                    _t_gz0 = time.monotonic()
                    _, _sz_out, _sz_err = await run_hdc(
                        device_id, ["shell", f"wc -c {remote_trace}; "
                                             f"gzip -f {remote_trace}; "
                                             f"wc -c {remote_trace}.gz"], timeout=120)
                    t_gzip = time.monotonic() - _t_gz0
                    # 只认「行首数字 + 路径」的 wc 输出行, 避开错误文本里的数字
                    _nums = re.findall(r"(?m)^\s*(\d+)\s+/", (_sz_out or "") + (_sz_err or ""))
                    gz_raw_b = int(_nums[0]) if len(_nums) >= 1 else 0
                    gz_gz_b = int(_nums[1]) if len(_nums) >= 2 else 0
                    gz_ready = gz_gz_b > 0
                    if not gz_ready:
                        print("   [警告] 压缩包不存在，将回退直传...")
            finally:
                gate.set()

            # 9b. 宿主侧: 截图与 trace 回传 → 设备端临时文件清理 → 转换/分析/归档
            if enable_screenshot:
                if shot_pre_ok:
                    rc1, _, err1 = await run_hdc_file_recv(device_id, remote_pre_png, pre_png)
                    if rc1 == 0 and os.path.isfile(pre_png) and os.path.getsize(pre_png) > 0:
                        result["pre_screenshot"] = pre_png
                    else:
                        print(f"   [警告] 拉取 pre.png 失败: {err1 or '空文件'}")
                else:
                    print("   [截图] pre 设备端截取失败, 跳过拉取")
                if shot_post_ok:
                    rc2, _, err2 = await run_hdc_file_recv(device_id, remote_post_png, post_png)
                    if rc2 == 0 and os.path.isfile(post_png) and os.path.getsize(post_png) > 0:
                        result["post_screenshot"] = post_png
                    else:
                        print(f"   [警告] 拉取 post.png 失败: {err2 or '空文件'}")
                else:
                    print("   [截图] post 设备端截取失败, 跳过拉取")

            fetched = False
            if gz_ready:
                _t_r0 = time.monotonic()
                rc, _, err = await run_hdc_file_recv(device_id, f"{remote_trace}.gz", trace_gz)
                t_recv = time.monotonic() - _t_r0
                if rc == 0 and os.path.exists(trace_gz):
                    _t_u0 = time.monotonic()
                    # 解压是阻塞文件 IO, 投递线程池
                    fetched = await asyncio.to_thread(gunzip_file, trace_gz, trace_local)
                    t_unzip = time.monotonic() - _t_u0
                    if fetched:
                        try:
                            os.remove(trace_gz)
                        except OSError:
                            pass
                else:
                    print(f"   [警告] 下载 .gz 失败: {err}")
                if fetched:
                    _gzip_report_round(gz_raw_b, gz_gz_b,
                                       t_recv, t_gzip, t_unzip)
            if not fetched:
                # 直传（gzip 关闭或 gzip 回退）
                rc, _, err = await run_hdc_file_recv(device_id, remote_trace, trace_local)
                fetched = rc == 0 and os.path.exists(trace_local)
                if not fetched:
                    print(f"   [警告] 直传 Trace 失败: {err}")

            # 回传完成: 清理设备端本轮临时文件 (均为本轮唯一命名, 不触碰下一轮)
            await run_hdc(device_id, ["shell", "rm", "-f",
                                      remote_trace, f"{remote_trace}.gz",
                                      remote_pre_png, remote_post_png, remote_config])

            if fetched:
                result["trace_file"] = trace_local
                await _analyze_trace_async(result, trace_local, trace_db, trace_zip,
                                           pkg_name, kw_list, _frm_mode,
                                           _frm_ms, _frm_n, _frm_idx)
            else:
                print(f"   [{trace_name}] ⚠ 本轮无数据: Trace 文件未回传成功 "
                      "(设备端文件缺失/录制未产出?)")
                result["error"] = ((result.get("error") or "") + " trace回传失败").strip()

        # 登记为后台 task (强引用防 GC): 本协程立即进入下一轮, 设备侧
        # flush/gzip、USB 传输与宿主机分析在事件循环/线程池内并行推进。
        result["_io_task"] = _spawn_bg(_bg_fetch_and_analyze(),
                                       name=f"fetch-{dev_short}-R{round_num}")
        if gates is not None:
            gates.append(gate)

        _mark("移交回传")
        await step_progress(f"{round_label} 完成", 100)
        _print_marks()
        print(f"==== {round_tag} 测试完成 ====")

    except asyncio.CancelledError:
        # 用户点击「跳过/终止」主动取消: 清理本轮设备端临时文件后吞掉取消
        # 并返回带标记的结果 (不再重试, 后续去留由调度层按 skip/abort 旗标
        # 决定); 若清理期间再次被取消则 CancelledError 上抛, 由调度层兑底。
        result["status"] = "error"
        result["error"] = "用户按钮中止本轮"
        print(f"==== {round_tag} 已中止 (用户按钮) ====")
        _print_marks()
        try:
            await run_hdc(device_id, ["shell", "rm", "-f",
                                      remote_trace, f"{remote_trace}.gz",
                                      remote_pre_png, remote_post_png, remote_config])
        except Exception:
            pass
    except Exception as e:
        _print_marks()
        # 兑底清理 (仅异常早于后台回传任务启动时走到这里; 均为本轮唯一命名)
        try:
            await run_hdc(device_id, ["shell", "rm", "-f",
                                      remote_trace, f"{remote_trace}.gz",
                                      remote_pre_png, remote_post_png, remote_config])
        except Exception:
            pass

    return result


def write_summary_md(output_dir: str, results: list, device_id: str, pkg_name: str,
                     iterations: int, warmup_rounds: int, trace_duration: int,
                     launch_method: str, app_names: "dict | None" = None,
                     sys_version: str = "",
                     app_versions: "dict | None" = None,
                     options: "dict | None" = None) -> str:
    """生成 summary.md 性能报告，按设备/应用分组输出指标。

    app_names: 包名→显示名映射 (来自 bm dump -a -l); 应用子标题呈现为
    「显示名 / 包名」, 无映射时降级为仅包名。
    sys_version/app_versions: 概述补系统版本号; 应用子标题补版本号。"""
    summary_path = os.path.join(output_dir, "summary.md")
    test_results = [r for r in results if r["phase"] == "test"]
    # 按 (device, app) 分组
    from collections import OrderedDict
    groups = OrderedDict()
    for r in test_results:
        key = (r.get("device_id", ""), r.get("pkg_name", ""))
        groups.setdefault(key, []).append(r)

    lines = []
    lines.append("# 冷启动性能测试报告\n")
    lines.append(f"- 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
    lines.append(f"- 设备: `{device_id}`\n")
    if sys_version:
        lines.append(f"- 系统版本: `{sys_version}`\n")
    lines.append(f"- 应用包名: `{pkg_name}`\n")
    lines.append(f"- 启动方式: `{launch_method}`\n")
    lines.append(f"- 正式轮次: {iterations}  | 预热: {warmup_rounds}  | Trace 时长: {trace_duration}s\n\n")

    # 运行时选项快照: 报告单独流转时可回放/归因本次配置。
    if options:
        lines.append("## 运行时选项\n\n")
        lines.append("| 选项 | 值 |\n| --- | --- |\n")
        for k, v in options.items():
            txt = _opt_value_text(v).replace("|", "\\|").replace("\n", "<br>")
            lines.append(f"| `{k}` | {txt} |\n")
        lines.append("\n")

    for (dev, app), grp in groups.items():
        # 设备序列号已在头部测试环境信息中呈现, 子标题不重复;
        # 应用有 label 时拼为「应用名称 / 应用包名」
        name = (app_names or {}).get(app, "")
        title = f"{name} / {app}" if name and name != app else app
        ver = (app_versions or {}).get(app, "")
        if ver:
            title += f" (版本 {ver})"
        lines.append(f"## {title}\n\n")
        # 关键字列集合: 按首轮出现顺序稳定展开 (analyze_trace 的 kw_out
        # 保持堆栈关键字入参顺序), 后续轮新出现的列追加在尾部。
        kw_cols = []
        for r in grp:
            for kw in ((r.get("metrics") or {}).get("keyword_durations") or {}):
                if kw not in kw_cols:
                    kw_cols.append(kw)

        header = ["轮次", "冷启动(ms)", "合计(ms)"] + [f"{kw}(ms)" for kw in kw_cols]
        lines.append("| " + " | ".join(header) + " |\n")
        lines.append("|" + "|".join(["------"] * len(header)) + "|\n")

        e2e_vals, keys_vals = [], []
        kw_vals = {kw: [] for kw in kw_cols}
        for r in grp:
            m = r.get("metrics") or {}
            cs = m.get("coldstart_ms")
            kwd = m.get("keyword_durations") or {}
            cells = [f"R{r['round']}"]
            if cs is None and not kwd:
                # 本轮无有效数据 (错误/跳过): 全列占位
                cells += ["-"] * (len(header) - 1)
            else:
                cells.append(f"{cs:.2f}" if cs is not None else "-")
                if cs is not None:
                    e2e_vals.append(cs)
                ksum = sum((kwd.get(k) or {}).get("total_ms", 0.0) for k in kw_cols)
                cells.append(f"{ksum:.2f}")
                keys_vals.append(ksum)
                for k in kw_cols:
                    v = (kwd.get(k) or {}).get("total_ms", 0.0)
                    cells.append(f"{v:.2f}")
                    kw_vals[k].append(v)
            lines.append("| " + " | ".join(cells) + " |\n")

        def _mean(vals):
            return f"{sum(vals) / len(vals):.2f}" if vals else "-"
        avg_cells = ["均值", _mean(e2e_vals), _mean(keys_vals)] \
            + [_mean(kw_vals[k]) for k in kw_cols]
        lines.append("| " + " | ".join(avg_cells) + " |\n")
        lines.append("\n> 合计=各关键字列之和; 关键字间存在嵌套/并行,"
                     "合计仅供量级参考, 非串行总时长。\n\n")

    lines.append("## 输出文件\n\n")
    lines.append("每轮结果保存在 `output_dir/<device>/<app>/test_round_<n>/` 子目录，包含:\n")
    lines.append("- `<pkg>-<dev>-R<n>-<ts>.db` — trace_streamer 转换的 SQLite 数据库\n")
    lines.append("- `<pkg>-<dev>-R<n>-<ts>.zip` — 原始 Trace 归档\n")
    lines.append("- `pre.png` / `post.png` — 启动前/首屏后截图\n")
    lines.append("\n> 提示: 使用 SmartPerf / hiprofiler 工具打开归档 trace 查看火焰图与详细耗时。\n")

    with open(summary_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    return summary_path


# ── Main ─────────────────────────────────────────────────────────

def main(params: dict) -> int:
    """同步入口 (FoxBox runner 约定): 在独立事件循环中驱动全部并发流程。

    对外接口不变: 传入参数字典, 返回进程退出码; 内部全部为协程。"""
    ensure_requirements()
    return asyncio.run(_amain(params))


async def _amain(params: dict) -> int:
    global recents_interval_rounds
    device_ids = parse_json_array(params.get("device_id", ""))
    # app_entry: 元素可为 "包名/入口Ability", 拆分后包名走既有全部管道,
    # 入口存入 _entry_hint 供拉起优先尝试 (裸包名元素仍兼容)
    pkg_names = _apply_app_specs(parse_json_array(params.get("pkg_name", "")))
    register_pkg_aliases(pkg_names)  # 进度上报中的包名 -> 「应用N」别名
    iterations = int(params.get("iterations", "5") or "5")
    test_mode = str(params.get("test_mode", "sequential") or "sequential")
    launch_method = str(params.get("launch_method", "aa_start") or "aa_start")
    enable_warmup = _as_bool(params.get("enable_warmup"), True)
    enable_round_reboot = _as_bool(params.get("enable_round_reboot"), False)
    trace_duration = int(params.get("trace_duration", 20) or 20)
    trace_post_wait_seconds = float(params.get("trace_post_wait_seconds", 2) or 2)
    max_retries = int(params.get("max_retries", 3) or 3)
    round_delay = float(params.get("round_delay", 3) or 3)
    enable_screenshot = _as_bool(params.get("enable_screenshot"), False)
    enable_gzip = _as_bool(params.get("enable_gzip"), True)
    enable_anti_self_start = _as_bool(params.get("enable_anti_self_start"), True)
    enable_thermal_control = _as_bool(params.get("enable_thermal_control"), True)
    thermal_threshold = int(params.get("thermal_threshold", 40) or 40)
    # Recent 清理强制周期 (测试轮): 0=每轮都清 (现状); N≥1=每 N 测试轮清一次
    try:
        recents_interval_rounds = max(0, int(params.get("recents_interval_rounds", 0) or 0))
    except (TypeError, ValueError):
        recents_interval_rounds = 0
    outlier_threshold = int(params.get("outlier_threshold", 15) or 15)
    coldstart_flags = str(params.get("coldstart_flags", "SetAppSandboxProperty,OHOS::AppExecFwk::MainThread::Init,OHOS::AbilityRuntime::JsRuntime::Create"))
    first_screen_keywords = str(params.get("first_screen_keywords", "首页,我,登录,注册"))
    frame_rules, frame_rule_problems = parse_frame_rules(
        str(params.get("first_frame_rules", "") or ""))
    stack_keywords = str(params.get("stack_keywords", "Instantiate,LoadJSPandaFileSecure,Evaluate"))
    enable_coldstart_verify = _as_bool(params.get("enable_coldstart_verify"), True)
    enable_first_screen_detect = _as_bool(params.get("enable_first_screen_detect"), True)
    enable_stop_trace_early = _as_bool(params.get("enable_stop_trace_early"), True)
    warmup_duration = float(params.get("warmup_duration", 10) or 10)
    post_script = str(params.get("post_script", "") or "")
    # 远程 hdc 服务地址: 任务参数优先; 无则由 runner 注入的 XDB_HDC_PREFIX 解析
    remote_server = str(params.get("remote_server", "") or "").strip() or _hdc_server_from_env()
    target_ark_prop = str(params.get("target_ark_prop", "0x105c") or "")
    enable_auto_save_xlsx = _as_bool(params.get("enable_auto_save_xlsx"), True)
    enable_auto_save_json = _as_bool(params.get("enable_auto_save_json"), False)
    log_level = str(params.get("log_level", "INFO") or "INFO").upper()

    # 运行时选项快照 (取全部生效值, 含回落链解析后的实际值):
    # 随 summary.md/json/xlsx 落盘, 报告脱离任务日志单独流转时可回放配置。
    runtime_options = {
        "device_id": device_ids,
        "pkg_name": pkg_names,
        "iterations": iterations,
        "test_mode": test_mode,
        "launch_method": launch_method,
        "enable_warmup": enable_warmup,
        "warmup_duration": warmup_duration,
        "enable_round_reboot": enable_round_reboot,
        "trace_duration": trace_duration,
        "enable_stop_trace_early": enable_stop_trace_early,
        "trace_post_wait_seconds": trace_post_wait_seconds,
        "max_retries": max_retries,
        "round_delay": round_delay,
        "enable_screenshot": enable_screenshot,
        "enable_gzip": enable_gzip,
        "enable_anti_self_start": enable_anti_self_start,
        "enable_thermal_control": enable_thermal_control,
        "thermal_threshold": thermal_threshold,
        "recents_interval_rounds": recents_interval_rounds,
        "outlier_threshold": outlier_threshold,
        "enable_coldstart_verify": enable_coldstart_verify,
        "coldstart_flags": coldstart_flags,
        "enable_first_screen_detect": enable_first_screen_detect,
        "first_screen_keywords": first_screen_keywords,
        "stack_keywords": stack_keywords,
        "first_frame_rules": str(params.get("first_frame_rules", "") or "") or "(无)",
        "target_ark_prop": target_ark_prop or "(关闭)",
        "remote_server": remote_server or "(直连)",
        "post_script": post_script or "(关闭)",
        "enable_auto_save_xlsx": enable_auto_save_xlsx,
        "enable_auto_save_json": enable_auto_save_json,
        "log_level": log_level,
    }

    if not device_ids:
        print("[错误] 未指定设备。")
        await report_progress("参数错误: 未指定设备", 100)
        return 1
    if not pkg_names:
        print("[错误] 未指定应用包名。")
        await report_progress("参数错误: 未指定应用", 100)
        return 1

    print("=" * 60)
    print("  冷启动性能测试")
    print(f"  版本: {script_version_info()}")
    print(f"  设备: {', '.join(device_ids)}")
    print(f"  应用: {', '.join(pkg_names)}")
    print(f"  正式轮次: {iterations}  预热: {enable_warmup}"
          + (f" (下限{warmup_duration:g}s/轮)" if enable_warmup else "")
          + f"  迭代方式: {test_mode}"
          f"  轮后重启: {enable_round_reboot}"
          + (" (重启后自动补预热)" if enable_round_reboot and enable_warmup else ""))
    print(f"  Trace 时长: {trace_duration}s  首屏命中即停录: {enable_stop_trace_early}"
          f"  落盘缓冲: {trace_post_wait_seconds}s  启动方式: {launch_method}")
    print(f"  最大重试: {max_retries}  轮次间等待: {round_delay}s  异常值: {outlier_threshold}%")
    print(f"  截图: {enable_screenshot}  Gzip: {enable_gzip}  防自启: {enable_anti_self_start}")
    print(f"  Recent 清理: " + ("每轮 (满足条件走盲清快速路径)" if recents_interval_rounds <= 0
                               else f"每 {recents_interval_rounds} 测试轮强制全量, 其余轮跳过"))
    print(f"  温控: {enable_thermal_control}({thermal_threshold}°C)  调试属性: {target_ark_prop or '(关闭)'}")
    print(f"  冷启动验证: {enable_coldstart_verify}  首屏检测: {enable_first_screen_detect}  日志: {log_level}")
    for _pb in frame_rule_problems:
        print(f"  [首帧规则][忽略] {_pb}")
    print(f"  首帧规则: {len(frame_rules)} 条生效"
          + ("" if frame_rules else " (无, 全部应用走现口径)"))
    print(f"  报表: Excel={enable_auto_save_xlsx}  JSON={enable_auto_save_json}")
    if enable_coldstart_verify:
        print(f"  冷启动标志: {coldstart_flags}")
    if enable_first_screen_detect:
        print(f"  首屏关键词: {first_screen_keywords}")
    print(f"  堆栈关键字: {stack_keywords}")
    if post_script.strip():
        print(f"  后处理脚本: 已启用 ({len(post_script.splitlines())} 行, 每轮成功后执行, 预热轮 R0;"
              " 非0退出码→中断任务)"
              + (f"  远程hdc: {remote_server}" if remote_server else " (直连USB)"))
    print("=" * 60)

    await report_progress("初始化", 1)

    devices_out = await list_devices()
    print(f"当前在线设备:\n{devices_out.strip()}")
    # 逐设备的 调试属性检查(含可能的重启等待)/断连确认/已安装应用列表 合并为
    # 设备间并行的预检 (见下方 _preflight_device), 避免旧实现逐设备串行时,
    # 某台设备重启/等重连把其余空闲设备一并拖住。

    # 屏幕常亮改由设备协程在各自调度开始时设置 (见 _run_device_worker),
    # 避免此处与协程重复设置及读回噪音。

    # 设置输出目录: FoxBox API 按任务名自动创建 <exe>/data/output/<任务名>.<随机后缀>/
    # 并与本任务绑定, 返回的 path 为准。输出始终落在应用数据目录下，不污染工具目录。
    # API 不可用时才用本地兜底。
    output_dir = await set_output()
    if not output_dir:
        # 本地兑底目录 (无 FoxBox API 时)：同样置于 data/output/ 下
        output_dir = os.path.join(
            os.getcwd(), "data", "output",
            time.strftime("coldstart_test.%Y%m%d_%H%M%S"))
        # 事故教训: 固定名落在任务目录内, 跨次运行互相覆盖且任务更新即被
        # 清除, 被用户当成「胡乱指定输出目录」。现带时间戳唯一化 + 显著告警。
        print(f"[警告] 本次输出落本地兑底目录 (非 FoxBox 管理: 工作台无「打开"
              f"目录」入口, 任务更新可能清除): {output_dir}")
    os.makedirs(output_dir, exist_ok=True)
    print(f"输出目录: {output_dir}")

    all_results = []
    progress_counter = {"done": 0}  # 全局已完成步骤数 (事件循环单线程, 无需加锁)
    _post_script_failures = []  # 后处理脚本非0退出记录: [(dev, app, round, rc), ...]
    # 公共参数（不含 device/pkg/round/进度，这些按调度逐轮传）
    base_kwargs = dict(
        trace_duration=trace_duration, launch_method=launch_method,
        enable_screenshot=enable_screenshot, enable_gzip=enable_gzip,
        enable_anti_self_start=enable_anti_self_start,
        enable_thermal_control=enable_thermal_control, thermal_threshold=thermal_threshold,
        trace_post_wait_seconds=trace_post_wait_seconds,
        enable_coldstart_verify=enable_coldstart_verify, coldstart_flags=coldstart_flags,
        enable_first_screen_detect=enable_first_screen_detect, first_screen_keywords=first_screen_keywords,
        enable_stop_trace_early=enable_stop_trace_early, warmup_duration=warmup_duration,
        stack_keywords=stack_keywords,
        first_frame_rules=frame_rules,
    )

    # 检查每台设备上已安装的应用，跳过未安装的（含预热轮）
    async def get_installed_apps(device_id: str) -> set:
        """返回该设备上所有已安装包名的集合。"""
        try:
            rc, out, _ = await run_hdc(device_id, ["shell", "bm", "dump", "-a"], timeout=30)
            if rc == 0 and out:
                # 输出格式: "ID: 100:\n\tcom.xxx\n\tcom.yyy"
                return {line.strip() for line in out.splitlines() if line.strip() and not line.startswith("ID:")}
        except Exception:
            pass
        return set()

    async def get_app_labels(device_id: str) -> dict:
        """包名 → 应用显示名 (label) 映射, 来源 `bm dump -a -l`。

        实测输出为 JSON 数组 [{"bundleName":..,"label":..}]; 解析失败退回
        正则匹配 (发行版差异)。任何异常都返回空表 → 报表标题降级为仅包名。"""
        try:
            rc, out, _ = await run_hdc(
                device_id, ["shell", "bm", "dump", "-a", "-l"], timeout=30)
            if rc != 0 or not out:
                return {}
            i, j = out.find("["), out.rfind("]")
            if i != -1 and j > i:
                try:
                    arr = json.loads(out[i:j + 1])
                    return {str(e.get("bundleName", "")).strip():
                            str(e.get("label", "")).strip()
                            for e in arr if isinstance(e, dict)}
                except (json.JSONDecodeError, TypeError):
                    pass
            pairs = re.findall(
                r'"bundleName"\s*:\s*"([^"]+)"\s*,\s*"label"\s*:\s*"([^"]*)"', out)
            return {b: lab for b, lab in pairs if b.strip()}
        except Exception:
            return {}

    async def get_app_versions(device_id: str, pkgs: "list[str]") -> dict:
        """包名 → versionName (逐应用 `bm dump -n` 并行取回; 失败降级空串)。"""
        async def _one(pkg):
            try:
                rc, out, _ = await run_hdc(
                    device_id, ["shell", "bm", "dump", "-n", pkg], timeout=30)
                if rc == 0 and out:
                    m = re.search(r'"versionName"\s*:\s*"([^"]+)"', out)
                    return pkg, (m.group(1).strip() if m else "")
            except Exception:
                pass
            return pkg, ""
        pairs = await asyncio.gather(*(_one(p) for p in pkgs))
        return {p: v for p, v in pairs}

    async def get_sys_version(device_id: str) -> str:
        """系统版本号: const.product.software.version (含型号与 OS 版本串)。"""
        try:
            rc, out, _ = await run_hdc(
                device_id,
                ["shell", "param", "get", "const.product.software.version"], timeout=15)
            v = (out or "").strip()
            if rc == 0 and v and "errNum" not in v:
                return v
        except Exception:
            pass
        return ""

    # 预检 (设备间并行): 调试属性检查 (可能含重启等待) → 断连确认 → 已安装应用列表。
    # 旧实现三段全部逐设备串行, 重启一台 (最长 120s) 时其余设备只能排队。
    # 现用 gather 并发: 各设备的等待只挂起自身协程, 不占用主线程。
    async def _preflight_device(did):
        # 先确保在线再查属性: 离线/信道异常时属性查询不可信
        # (check_ark_properties 虽有 rc≠0 跳过的护栏, 顺序上也应避免白试)
        if not await ensure_device_connected(did, context="初始化"):
            return did, None, {}, {}, ""
        if target_ark_prop:
            await check_ark_properties(did, target_ark_prop)
        # 已安装列表/显示名/应用版本/系统版本四次 hdc 查询互不依赖, 并行取回
        inst, labels, vers, sysv = await asyncio.gather(
            get_installed_apps(did), get_app_labels(did),
            get_app_versions(did, pkg_names), get_sys_version(did))
        return did, inst, labels, vers, sysv

    installed = {}
    app_names = {}
    app_versions = {}
    sys_versions = {}
    disconnected = []
    for did, inst, labels, vers, sysv in await asyncio.gather(
            *(_preflight_device(d) for d in device_ids)):
        if inst is None:
            disconnected.append(did)
        else:
            installed[did] = inst
            app_names[did] = {k: v for k, v in labels.items() if v.strip()}
            app_versions[did] = vers
            sys_versions[did] = sysv
            # 预拉取的应用显示名同步登记入全局表, 供进度文案使用
            for k, v in app_names[did].items():
                _PKG_LABELS.setdefault(k, v)
    if disconnected:
        print(f"[错误] 设备未恢复连接: {', '.join(disconnected)}，终止测试。")
        await report_progress("设备未连接，测试终止", 100)
        return 1
    await report_progress("设备已就绪", 1)
    for did in device_ids:
        avail = [a for a in pkg_names if a in installed.get(did, set())]
        skip = [a for a in pkg_names if a not in installed.get(did, set())]
        if sys_versions.get(did):
            print(f"  [设备 {did}] 系统版本: {sys_versions[did]}")
        if skip:
            print(f"  [设备 {did}] 跳过未安装应用: {', '.join(skip)}")
        if not avail:
            print(f"  [设备 {did}] 所选应用均未安装，跳过该设备")

    # 构建每台设备的调度序列（设备间并行，设备内串行），仅含已安装应用
    def build_device_schedule(did):
        # 仅测试该设备上已安装的应用
        avail_apps = [a for a in pkg_names if a in installed.get(did, set())]
        if not avail_apps:
            return []
        # 轮后重启 (enable_round_reboot) 以伪步骤 (did, "", "reboot", 0) 插入
        # 调度序列, 由执行器特判: 逐应用 → 单个应用全部轮次测完后重启;
        # 轮转 → 每轮 (全应用各过一次) 测完后重启。重启后的下一步即下一
        # 应用/下一轮, 勾选预热时轮间预热直接排在重启之后自然生效;
        # 末个应用/末轮之后不重启 (后续无事可做, 不白等重启+上线)。
        sched = []
        if test_mode == "round_robin":
            if enable_warmup:
                for app in avail_apps:
                    sched.append((did, app, "warmup", 1))
            # 迭代次数按应用独立计算: 每轮内所有应用各过一次, 共 iterations
            # 轮 → 每个应用各跑满 iterations 次。旧实现是总轮数在应用间
            # 轮转分摊 (N/(应用数)), 应用越多每个应用实际轮次越少, 与
            # sequential 语义不一致。
            for i in range(1, iterations + 1):
                for app in avail_apps:
                    sched.append((did, app, "test", i))
                if enable_round_reboot and i < iterations:
                    sched.append((did, "", "reboot", 0))
                    if enable_warmup:
                        # 重启后补预热 (轮号用即将进入的 i+1, 兼做目录唯一化,
                        # 防多次预热覆写同一 warmup_round_1)
                        for app in avail_apps:
                            sched.append((did, app, "warmup", i + 1))
        else:  # sequential
            for ai, app in enumerate(avail_apps):
                if enable_warmup:
                    sched.append((did, app, "warmup", 1))
                for i in range(1, iterations + 1):
                    sched.append((did, app, "test", i))
                # 逐应用: 单应用测完即重启; 下个应用自身的预热本就紧随其后
                if enable_round_reboot and ai < len(avail_apps) - 1:
                    sched.append((did, "", "reboot", 0))
        return sched

    device_schedules = {did: build_device_schedule(did) for did in device_ids}
    # 仅调度有可测应用（已安装）的设备
    active_devices = [did for did in device_ids if device_schedules[did]]
    # 重启伪步骤不计入进度步数 (不产生轮次结果、不增 done, 计入会永远缺步)
    total_steps = sum(1 for did in active_devices
                      for s in device_schedules[did] if s[2] != "reboot")
    total_steps = max(total_steps, 1)
    task_span = 95.0
    span_per_step = task_span / total_steps
    print(f"调度: {len(active_devices)} 台设备并行 × {len(pkg_names)} 个应用, "
          f"迭代方式 {test_mode}, 共 {total_steps} 步")
    if not active_devices:
        print("[错误] 所有设备上所选应用均未安装，无法测试。")
        await report_progress("无可测应用", 100)
        return 1

    async def _run_device_worker(did, schedule):
        """设备协程入口: 常亮按设备级一次性设置 + 看门狗维持。

        旧实现每轮设置+每轮还原, 轮次间隙(尤其 round_delay>30s 或重试
        间隔)会回到默认 30s 超时导致息屏。现在整段调度期间保持覆写,
        并由看门狗应对系统对 override 槽位的意外回落。
        轮间重启时看门狗必须先停后重启: override 策略不存活于重启,
        且重启离线期间看门狗会连续修复无效而自行退出。"""
        wd_box = {"task": None, "stop": None}

        def _wd_start():
            stop_ev = asyncio.Event()
            wd_box["task"] = asyncio.create_task(
                screen_keepalive_watchdog(did, stop_ev),
                name=f"keepalive-{did[-6:]}")
            wd_box["stop"] = stop_ev

        async def _wd_stop():
            if wd_box["stop"] is None:
                return
            wd_box["stop"].set()
            wd = wd_box["task"]
            wd_box["task"] = wd_box["stop"] = None
            if wd is None:
                return
            try:
                # 给看门狗最多 20s 收尾 (与旧线程 join(timeout=20) 对齐)
                await asyncio.wait_for(asyncio.shield(wd), 20)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                wd.cancel()
                try:
                    await wd
                except (asyncio.CancelledError, Exception):
                    pass
            except Exception:
                pass

        async def _reboot_step() -> bool:
            """轮间重启 (本设备专属链): 排空后台回传 → 停看门狗 → 重启等
            上线 → 重下常亮 + 重启看门狗。返回 False 表示设备未恢复
            (或用户放弃), 调度层据此停排该设备剩余步骤。"""
            await drain_device_bg_tasks(did)
            await _wd_stop()
            if not await reboot_device_and_wait(did):
                return False
            # 重启后必回锁屏/息屏: 解锁态缓存失效, 下轮清理全量重验;
            # Recent 已随重启清空, 面板盲清坐标/组合键成功史仍有效。
            _unlock_verified.pop(did, None)
            if await set_device_screen_always_on(did, True):
                _wd_start()
            print(f"   [重启] 设备 {did} 重启完成, 继续调度")
            return True

        if await set_device_screen_always_on(did, True):
            _wd_start()
        try:
            await _run_device_schedule(did, schedule, reboot_fn=_reboot_step)
        finally:
            await _wd_stop()
            await set_device_screen_always_on(did, False)

    async def _run_device_schedule(did, schedule, reboot_fn=None):
        """单台设备的完整测试序列（设备内串行，轮间数据流水线与静默门并行）。

        按钮联动: 跳过 → 当前应用轮次 task 被取消, 本应用剩余步骤全部跳过
        (进度照常计入); 终止 → 在途轮次被取消, 各等待点被唤醒, 不再开启
        新轮次, 已完成的轮次结果照常保留进入报告。

        phase=="reboot" 为轮后重启策略伪步骤: 交由 reboot_fn 处理, 不计
        进度不产生轮次结果; 设备未恢复则停排本设备剩余调度。"""
        gates = []  # 设备静默门事件列表: 后台任务完成设备侧 flush+gzip 后置位
        for local_idx, (dev, app, phase, round_num) in enumerate(schedule):
            if _ABORT_EVT.is_set():
                print(f"   [终止] 设备 …{dev[-6:]} 停止调度剩余 {len(schedule) - local_idx} 步")
                break
            if phase == "reboot":
                if reboot_fn is None:
                    continue
                print(f"\n==== [重启] {dev} 轮后重启 (先等本设备后台回传完成) ====")
                if not await reboot_fn():
                    print(f"   [重启] 设备 {dev} 未恢复/用户放弃, 停止该设备剩余调度")
                    return
                continue
            if did in _SKIP_PENDING_NEXT:
                # 轮次间隙收到的跳过指令: 作用于正要进入的应用
                _SKIP_PENDING_NEXT.discard(did)
                _SKIPPED_APPS.add((did, app))
            if (did, app) in _SKIPPED_APPS:
                progress_counter["done"] += 1
                print(f"##### [{progress_counter['done']}/{total_steps}] {dev} {app} "
                      f"{phase} R{round_num} 已跳过 (用户按钮) #####")
                continue
            # 全局进度 = 已完成步骤 + 本设备局部进度
            base = progress_counter["done"] * span_per_step
            group_dir = os.path.join(output_dir, did, app)
            os.makedirs(group_dir, exist_ok=True)
            last = None
            for attempt in range(1, max_retries + 1):
                if _ABORT_EVT.is_set() or (did, app) in _SKIPPED_APPS:
                    break
                # 轮次编号按应用独立计且不含预热: warmup 显示 R{n}/{n} (首轮
                # 预热 n=1 即 R1/1; 轮间重启后补的预热携即将进入的轮号,
                # 兼做目录唯一化), test 显示 R{i}/N (i=1..N)。旧实现传全局
                # 步序号, 预热占了 1 号位导致正式轮从 R2 起计且分母含预热
                # 步数 (R2/60)。
                # 包成 task 登记入 _current_round: 跳过/终止按钮可即时取消在途轮次。
                rt = asyncio.create_task(run_one_round(
                    dev, app, round_num,
                    max(1, round_num) if phase == "warmup" else iterations,
                    phase=phase,
                    output_dir=group_dir, progress_base=base,
                    progress_span=span_per_step,
                    gates=gates, **base_kwargs))
                _current_round[did] = (app, rt)
                try:
                    r = await rt
                except asyncio.CancelledError:
                    # run_one_round 正常情况下会自行吸收取消并返回带标记结果;
                    # 此处仅兑底清理中被二次取消等极端路径。
                    r = {"phase": phase, "round": round_num, "device_id": dev,
                         "pkg_name": app, "status": "error",
                         "error": "用户按钮中止本轮", "metrics": None,
                         "trace_file": None, "trace_archive": None,
                         "pre_screenshot": None, "post_screenshot": None}
                finally:
                    _current_round.pop(did, None)
                last = r
                if r.get("status") == "ok":
                    break
                if _ABORT_EVT.is_set() or (did, app) in _SKIPPED_APPS:
                    break
                print(f"   [重试] {dev} {app} {phase} R{round_num} 第 {attempt} 次失败"
                      + (f": {r.get('error','')}" if r.get('error') else ""))
                if attempt < max_retries:
                    await _sleep_or_abort(round_delay)
                    if _ABORT_EVT.is_set():
                        break
            if last is not None:
                all_results.append(last)
                progress_counter["done"] += 1
                print(f"##### [{progress_counter['done']}/{total_steps}] "
                      f"{dev} {app} {phase} R{round_num} 完成 #####")
            # 轮后处理脚本: 预热轮与正式轮成功后均执行 —— 预热轮视为
            # R0: round=0、trace/耗时等数据类模板置空。正式轮先等本轮
            # 回传/分析结束 (保证 trace 已落盘、coldstart_ms 已出), 脚本
            # 启用时与下一轮的流水线重叠让位于串行 —— 依赖 trace 文件的
            # 脚本需要确定性时点。退出码非0 → 本轮计失败 + 置终止事件中断任务。
            if (post_script.strip() and last is not None
                    and last.get("status") == "ok" and not _ABORT_EVT.is_set()):
                _io = last.get("_io_task")
                if _io is not None:
                    try:
                        await _io
                    except Exception as e:
                        print(f"   [后处理] 等待回传/分析异常: {e!r} (仍继续执行脚本)")
                _hook_round = 0 if phase == "warmup" else round_num
                _warm = phase == "warmup"
                _trace = "" if _warm else (last.get("trace_file") or "")
                _m = last.get("metrics") or {}
                _ctx = {
                    "device": dev,
                    "pkg_name": app,
                    "app_name": app_display_name(app),
                    "ability": (_entry_hint.get(app)
                                or await resolve_main_ability(dev, app) or ""),
                    "trace": _trace,
                    "trace_db": (os.path.splitext(_trace)[0] + ".db") if _trace else "",
                    "trace_archive": "" if _warm else (last.get("trace_archive") or ""),
                    "round": _hook_round,
                    "total": iterations,
                    "round_dir": last.get("output_dir") or "",
                    "output_dir": output_dir,
                    "hdc_server": remote_server,
                    "coldstart_ms": "" if _m.get("coldstart_ms") is None else _m.get("coldstart_ms"),
                    "pre_screenshot": "" if _warm else (last.get("pre_screenshot") or ""),
                    "post_screenshot": "" if _warm else (last.get("post_screenshot") or ""),
                }
                _rc = await _run_post_round_script(
                    post_script, _ctx, tag=f"{app} R{_hook_round}: ")
                if _rc != 0:
                    print(f"   [后处理] 退出码 {_rc}≠0 → 中断任务 "
                          "(停止所有设备剩余轮次, 任务返回失败码)")
                    last["status"] = "error"
                    last["error"] = ((last.get("error") or "") +
                                     f" 后处理脚本退出码 {_rc}").strip()
                    _post_script_failures.append((dev, app, _hook_round, _rc))
                    _ABORT_EVT.set()
            if local_idx + 1 < len(schedule):
                await _sleep_or_abort(round_delay)

    # 启动每台设备的测试协程（并行）
    # ── 任务卡片控制按钮 (执行期常驻) + 点击轮询器 ──
    # 注: 「打开目录」无需手动注册 —— 申请输出目录 API 后工作台会自动挂出。
    _sched_devices[:] = list(active_devices)
    ui_task = None
    if BASE_URL:
        await set_persistent_actions([
            {"id": "skip_current_app", "label": "跳过此应用", "icon": "skip_next"},
            {"id": "abort_test", "label": "结束测试", "icon": "stop_circle"},
        ])
        ui_task = asyncio.create_task(_ui_action_poller(), name="ui-action-poller")

    dev_tasks = [asyncio.create_task(_run_device_worker(did, device_schedules[did]),
                                     name=f"device-{did}")
                 for did in active_devices]

    # 等待所有设备协程完成 (异常不中断其他设备, 统一收集)
    dev_outcomes = await asyncio.gather(*dev_tasks, return_exceptions=True)
    for did, res in zip(active_devices, dev_outcomes):
        if isinstance(res, Exception):
            print(f"   [警告] 设备协程 {did} 异常终止: {res!r}")

    # 收尾: 停轮询器, 清除控制按钮 (跳过/终止已无意义; 「打开目录」由工作台自动提供)
    if ui_task is not None:
        ui_task.cancel()
        try:
            await ui_task
        except (asyncio.CancelledError, Exception):
            pass
    if BASE_URL:
        await set_persistent_actions([])

    # 等待所有后台回传/分析任务完成，确保报告含完整指标。
    # 统一从全局登记处取 (而非仅 all_results): 重试轮中被丢弃的尝试也可能
    # 已启动回传任务, 不等待则会残留设备端临时文件。
    pending = list(_bg_tasks)
    if pending:
        if _ABORT_EVT.is_set():
            # 终止模式: 限时 15s 收尾, 未完成者直接取消 —— 优先保证
            # 「立即生成报告」; 被牺牲的回传轮次在报告中标记为失败。
            print(f"\n[终止] 后台回传/分析限时收尾 (15s, 共 {len(pending)} 个任务)...")
            _d, _still = await asyncio.wait(pending, timeout=15)
            for t in _still:
                t.cancel()
            if _still:
                await asyncio.gather(*_still, return_exceptions=True)
        else:
            print(f"\n等待 {len(pending)} 个数据回传/分析任务完成...")
            for res in await asyncio.gather(*pending, return_exceptions=True):
                if isinstance(res, Exception):
                    print(f"   [警告] 后台回传/分析任务异常: {res!r}")

    # 终止模式设备侧残留清理: 录制进程 + 本任务临时文件 (按 dev8 令牌限定
    # 命名模式, 不触碰其他任务/设备的文件)
    if _ABORT_EVT.is_set():
        print("[终止] 清理设备端录制进程与临时文件...")
        for did in active_devices:
            dev8 = did[-8:]
            try:
                await run_hdc(did, ["shell", "killall", "hiprofiler_cmd"])
                await run_hdc(did, ["shell", "rm", "-f",
                                    f"{REMOTE_TMP_DIR}/*-{dev8}-R*.htrace",
                                    f"{REMOTE_TMP_DIR}/*-{dev8}-R*.htrace.gz",
                                    f"{REMOTE_TMP_DIR}/*-{dev8}-R*.hiprofiler.config",
                                    f"{REMOTE_TMP_DIR}/*-{dev8}-R*_pre.png",
                                    f"{REMOTE_TMP_DIR}/*-{dev8}-R*_post.png"])
            except Exception:
                pass
    # 摘除任务对象引用: 非数据字段且不可 JSON 序列化 (summary.json 直接
    # 转储结果字典)
    for r in all_results:
        r.pop("_io_task", None)

    # ── 汇总报告：按设备拆分为独立文件，写入各设备自己的目录 ──
    # 每台设备一份 summary.md / .json / .xlsx(或 .csv 兑底)，与轮次数据同目录，
    # 便于单设备归档和分发。
    await report_progress("生成汇总报告", 97)
    by_device = {}  # dict 保持插入顺序（即调度顺序）
    for r in all_results:
        by_device.setdefault(r.get("device_id", ""), []).append(r)

    summary_paths = []
    for did, dev_results in by_device.items():
        dev_dir = os.path.join(output_dir, did) if did else output_dir
        os.makedirs(dev_dir, exist_ok=True)
        # 该设备实际测过的应用（去重、保持调度序）
        dev_apps = []
        for r in dev_results:
            a = r.get("pkg_name", "")
            if a and a not in dev_apps:
                dev_apps.append(a)
        app_label = ", ".join(dev_apps) if dev_apps else ", ".join(pkg_names)
        sp = write_summary_md(
            dev_dir, dev_results, did or "(unknown)", app_label,
            iterations, 1 if enable_warmup else 0, trace_duration, launch_method,
            app_names=app_names.get(did),
            sys_version=sys_versions.get(did, ""),
            app_versions=app_versions.get(did),
            options=runtime_options,
        )
        summary_paths.append(sp)
        if enable_auto_save_json:
            write_summary_json(
                dev_dir, dev_results, did or "(unknown)", app_label,
                iterations, 1 if enable_warmup else 0, trace_duration, launch_method,
                sys_version=sys_versions.get(did, ""),
                app_names=app_names.get(did),
                app_versions=app_versions.get(did),
                options=runtime_options,
            )
        if enable_auto_save_xlsx:
            # openpyxl 写盘含 pip 引导/大表压缩，阻塞重活投递线程池。
            # 报表是全流程终点: 任何异常不得掠掉已完成的测试 (曾发生
            # Windows 侧 openpyxl PermissionError 直接掀穿进程),
            # xlsx 失败降级 CSV, CSV 再失败仅告警。
            try:
                xlsx_ok = await asyncio.to_thread(
                    write_summary_xlsx,
                    dev_dir, dev_results, did or "(unknown)", app_label,
                    iterations, 1 if enable_warmup else 0, trace_duration, launch_method,
                    sys_versions.get(did, ""), app_names.get(did), app_versions.get(did),
                    options=runtime_options,
                )
            except Exception as e:
                print(f"   [报表] xlsx 生成异常: {e!r}")
                xlsx_ok = False
            if not xlsx_ok:
                try:
                    write_summary_csv(
                        dev_dir, dev_results, did or "(unknown)", app_label,
                        iterations, 1 if enable_warmup else 0, trace_duration, launch_method,
                        app_names=app_names.get(did),
                        app_versions=app_versions.get(did),
                    )
                except Exception as e:
                    print(f"   [报表] CSV 兑底也失败: {e!r} (测试数据仍存于轮次目录/summary.md)")

    # ── 最终状态 ──
    test_results = [r for r in all_results if r["phase"] == "test"]
    err_results = [r for r in test_results if r["status"] == "error"]

    print("\n" + "=" * 60)
    print("  测试汇总" + ("  (用户终止, 报告基于已完成轮次)" if _ABORT_EVT.is_set() else ""))
    print("=" * 60)
    print(f"  预热: {1 if enable_warmup else 0}")
    print(f"  正式轮次: {iterations}")
    print(f"  成功: {len(test_results) - len(err_results)} / {len(test_results)}")
    if err_results:
        print(f"  失败: {len(err_results)}")
    for sp in summary_paths:
        print(f"  汇总报告: {sp}")
    print(f"  输出目录: {output_dir}")
    print("=" * 60)

    # 测试结束: 还原所有设备屏幕设置
    for did in device_ids:
        await set_device_screen_always_on(did, False)
    print("已还原所有设备屏幕设置")

    if _post_script_failures:
        _ps_last = _post_script_failures[-1]
        await report_progress(
            f"后处理脚本失败 (退出码 {_ps_last[3]}), 任务已中断", 100)
        print(f"[后处理] 共 {len(_post_script_failures)} 个脚本非0退出, "
              f"首个触发中断: {_ps_last[0]} {_ps_last[1]} R{_ps_last[2]}")
        return 1
    if err_results and len(err_results) == len(test_results):
        await report_progress("测试失败", 100)
        return 1
    elif err_results:
        await report_progress("完成（部分失败）", 100)
        return 0
    elif _ABORT_EVT.is_set():
        await report_progress("已按用户请求终止", 100)
        return 0
    else:
        await report_progress("测试完成", 100)
        return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="冷启动性能测试")
    parser.add_argument("--device_id", nargs="+", default=[],
                        help='目标设备（nargs 多值；亦兼容 JSON 数组字符串）')
    parser.add_argument("--pkg_name", nargs="+", default=[],
                        help='目标应用包名（nargs 多值；亦兼容 JSON 数组字符串）')
    parser.add_argument("--iterations", type=str, default="5")
    parser.add_argument("--test_mode", type=str, default="sequential", choices=["sequential", "round_robin"])
    parser.add_argument("--launch_method", type=str, default="aa_start", choices=["aa_start", "click"])
    parser.add_argument("--enable_warmup", type=str, default="true")
    parser.add_argument("--warmup_duration", type=float, default=10,
                        help="预热轮等待时长(秒), 与 Trace 录制时长解耦")
    parser.add_argument("--enable_round_reboot", type=str, default="false")
    parser.add_argument("--trace_duration", type=int, default=20)
    parser.add_argument("--trace_post_wait_seconds", type=float, default=2.0)
    parser.add_argument("--max_retries", type=int, default=3)
    parser.add_argument("--round_delay", type=float, default=3.0)
    parser.add_argument("--enable_screenshot", type=str, default="false")
    parser.add_argument("--enable_gzip", type=str, default="true")
    parser.add_argument("--enable_anti_self_start", type=str, default="true")
    parser.add_argument("--enable_thermal_control", type=str, default="true")
    parser.add_argument("--recents_interval_rounds", type=int, default=0)
    parser.add_argument("--thermal_threshold", type=int, default=40)
    parser.add_argument("--outlier_threshold", type=int, default=15)
    parser.add_argument("--coldstart_flags", type=str,
                        default="SetAppSandboxProperty,OHOS::AppExecFwk::MainThread::Init,OHOS::AbilityRuntime::JsRuntime::Create")
    parser.add_argument("--first_screen_keywords", type=str, default="首页,我,登录,注册")
    parser.add_argument("--stack_keywords", type=str, default="Instantiate,LoadJSPandaFileSecure,Evaluate")
    parser.add_argument("--first_frame_rules", type=str, default="",
                        help="多行 '<模式>: bigger <ms>|max <N>|index <i> [#备注]', 模式支持通配, 后定义优先")
    parser.add_argument("--enable_coldstart_verify", type=str, default="true")
    parser.add_argument("--enable_first_screen_detect", type=str, default="true")
    parser.add_argument("--enable_stop_trace_early", type=str, default="true",
                        help="首屏命中即停录; false=持续录制到 trace_duration 到点自停")
    parser.add_argument("--target_ark_prop", type=str, default="0x105c")
    parser.add_argument("--enable_auto_save_xlsx", type=str, default="true")
    parser.add_argument("--enable_auto_save_json", type=str, default="false")
    parser.add_argument("--log_level", type=str, default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    parser.add_argument("--post_script", type=str, default="",
                        help="轮后处理脚本(每轮成功后执行, 预热轮 round=0/trace 空; 非0退出码中断任务; 首行#!声明执行器)")
    parser.add_argument("--remote_server", type=str, default='')
    args = parser.parse_args()

    _true = lambda s: s.lower() in ("true", "1", "yes")
    params = {
        "device_id": args.device_id,
        "pkg_name": args.pkg_name,
        "iterations": args.iterations,
        "test_mode": args.test_mode,
        "launch_method": args.launch_method,
        "enable_warmup": _true(args.enable_warmup),
        "warmup_duration": args.warmup_duration,
        "trace_duration": args.trace_duration,
        "trace_post_wait_seconds": args.trace_post_wait_seconds,
        "max_retries": args.max_retries,
        "round_delay": args.round_delay,
        "enable_screenshot": _true(args.enable_screenshot),
        "enable_gzip": _true(args.enable_gzip),
        "enable_anti_self_start": _true(args.enable_anti_self_start),
        "enable_thermal_control": _true(args.enable_thermal_control),
        "recents_interval_rounds": args.recents_interval_rounds,
        "thermal_threshold": args.thermal_threshold,
        "outlier_threshold": args.outlier_threshold,
        "coldstart_flags": args.coldstart_flags,
        "first_screen_keywords": args.first_screen_keywords,
        "stack_keywords": args.stack_keywords,
        "first_frame_rules": args.first_frame_rules,
        "enable_coldstart_verify": _true(args.enable_coldstart_verify),
        "enable_first_screen_detect": _true(args.enable_first_screen_detect),
        "enable_stop_trace_early": _true(args.enable_stop_trace_early),
        "target_ark_prop": args.target_ark_prop,
        "enable_auto_save_xlsx": _true(args.enable_auto_save_xlsx),
        "enable_auto_save_json": _true(args.enable_auto_save_json),
        "log_level": args.log_level,
        "post_script": args.post_script,
        "remote_server": args.remote_server,
    }

    sys.exit(main(params))
