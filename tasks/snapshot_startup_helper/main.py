#!/usr/bin/env python3
"""快照启动辅助工具 - Python 入口脚本 (FoxBox API 集成)

批量管理 HarmonyOS 应用的快照启动缓存 (ark_startup_cache), 五个选项:

  enable   强制启用快照启动: 创建
           /data/app/el1/100/system_optimize/<pkg>/ark_startup_cache 目录,
           并配置属主与 SELinux 标签 (系统白名单外的应用同样生效)
  disable  强制关闭快照启动: 删除该应用的 ark_startup_cache 目录
           (白名单应用也删除)
  reset    重置快照启动: 同强制关闭, 但不影响
           /system/etc/ark/app_startup_cache.json 中定义的应用
           (白名单应用视为系统托管: 已正常启用则保持不动 (含不强杀),
           目录缺失或标签异常则为其补齐启用)
  clear    清空快照文件: 仅删除 ark_startup_cache 目录内的文件, 保留目录
           (启用状态不变, 下次启动重新生成)
  disable_outside
           关闭白名单外应用快照启动: 仅删除白名单
           (/system/etc/ark/app_startup_cache.json) 之外应用的
           ark_startup_cache 目录; 白名单内应用不检查、不处理
           (与 reset 的区别: 不检查其启用状态, 也不补齐启用)

所有选项在实际执行目录变更前先强杀目标应用, 避免运行中的进程
在退出时回写快照; 重置判定为保持不动时连强杀一并跳过。
强制启用/强制关闭按四个应用一组批处理, 减少 hdc shell 进程启动开销。

参数说明:
  device_id:  设备列表 (nargs), 如 "device001 device002"
  pkg_name:   应用列表 (nargs), 裸包名 (兼容 "包名/入口" 形式, 自动取包名)
  option:     enable / disable / reset / clear / disable_outside
"""

import sys
import json
import os
import re
import subprocess
import time
import logging

# ── 日志规范化 (logging 桥接) ────────────────────────────────
# 所有输出统一经 logging: `时间 级别 [来源] 正文`, 与 task.json 的
# logFormatter 静态声明一一对应 (面板逐行解析重绘; task.log 保留原始行)。
# 既有 print() 调用零改动桥接入 logger: 常见中文标记映射级别,
# file=sys.stderr → ERROR; 自定义输出目标与 end= 特例透传。
_LOG = logging.getLogger("snapstart")
if not _LOG.handlers:
    _log_handler = logging.StreamHandler(sys.stdout)
    _log_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s",
                          datefmt="%H:%M:%S"))
    _LOG.addHandler(_log_handler)
_LOG.setLevel(logging.DEBUG)
_LOG.propagate = False

_PRINT = print


def print(*args, sep=" ", end="\n", file=None, flush=False):  # noqa: A001
    """print → logging 桥接: 单行进 logger, 保留原语义 (见上注)。"""
    if (file not in (None, sys.stdout, sys.stderr)) or (end and end != "\n"):
        return _PRINT(*args, sep=sep, end=end, file=file, flush=flush)
    text = sep.join(str(a) for a in args)
    level = logging.ERROR if file is sys.stderr else logging.INFO
    for marker, mlevel in (
        ("[错误]", logging.ERROR), ("[失败]", logging.ERROR), ("[异常]", logging.ERROR),
        ("[警告]", logging.WARNING), ("[跳过]", logging.WARNING),
        ("[调试]", logging.DEBUG), ("[DEBUG]", logging.DEBUG),
    ):
        if marker in text:
            level = mlevel
            break
    # 多行文本逐行拆分: 一个物理行 = 一条 log record, 避免面板解析失配;
    # 纯空白行不再入库。
    for line in text.splitlines():
        if line.strip():
            _LOG.log(level, line)


# ── FoxBox API helpers ────────────────────────────────────────────
API_PORT = os.environ.get("FOXBOX_API_PORT", "")
TASK_ID = os.environ.get("FOXBOX_TASK_ID", "")
BASE_URL = f"http://127.0.0.1:{API_PORT}" if API_PORT else ""


def api_post(path: str, data: dict):
    """Send a POST to the FoxBox API (best-effort). Returns parsed JSON or None
    (API is optional; callers must handle None, never crash the task)."""
    if not BASE_URL:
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
        with ur.urlopen(req, timeout=2) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


# ── 进度消息脱敏: 进度条/任务卡片不得出现包名 ─────────────────
# 包名按本次运行参数顺序替换为「应用N」别名; 仅作用于 report_progress 的
# step 文案, 任务日志输出不受影响(保留全名便于排查)。
_PKG_ALIASES: dict[str, str] = {}


def register_pkg_aliases(pkgs: list) -> None:
    for i, p in enumerate(pkgs):
        p = str(p).strip()
        if p and p not in _PKG_ALIASES:
            _PKG_ALIASES[p] = f"应用{i + 1}"


def redact_pkgs(msg: str) -> str:
    # 长包名优先替换, 避免前缀重叠的包互串
    for pkg, alias in sorted(_PKG_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if pkg in msg:
            msg = msg.replace(pkg, alias)
    return msg


def report_progress(step: str = "", progress: int = 0):
    api_post(f"/api/task/{TASK_ID}/progress", {"step": redact_pkgs(step), "progress": progress})


# ── HDC helpers ──────────────────────────────────────────────────

def run_hdc(device_id: str, args: list, timeout: int = 120) -> tuple:
    """Run an hdc command and return (returncode, stdout, stderr)."""
    full_args = ["hdc", "-t", device_id] + args
    try:
        result = subprocess.run(
            full_args,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return result.returncode, result.stdout, result.stderr
    except FileNotFoundError:
        return -1, "", "hdc 命令未找到，请确认 hdc 已安装并在 PATH 中"
    except subprocess.TimeoutExpired:
        return -1, "", "hdc 命令超时"


def run_hdc_shell(device_id: str, cmd: str, timeout: int = 60) -> tuple:
    """执行单条设备端 shell 命令串 (多命令用 ; 拼接, 一次 hdc 往返)。"""
    return run_hdc(device_id, ["shell", cmd], timeout=timeout)


def force_stop_app(device_id: str, pkg_name: str):
    """Force-stop an application."""
    run_hdc(device_id, ["shell", "aa", "force-stop", pkg_name], timeout=10)
    time.sleep(1)  # 强杀后短暂等待, 让进程完成退出


# ── 快照启动目录常量与辅助 ──────────────────────────────────────

SYSTEM_OPTIMIZE_PATH = "/data/app/el1/100/system_optimize"
SNAPSHOT_CACHE_DIR_NAME = "ark_startup_cache"
SELINUX_LABEL = "u:object_r:data_app_el1_arkstartupcache:s0"
STARTUP_CACHE_CONFIG_PATH = "/system/etc/ark/app_startup_cache.json"
BATCH_SIZE = 4  # 强制启用/关闭按组批处理: 一次 hdc shell 完成 ≤4 应用, 降低进程启动开销


def cache_dir_path(pkg_name: str) -> str:
    return f"{SYSTEM_OPTIMIZE_PATH}/{pkg_name}/{SNAPSHOT_CACHE_DIR_NAME}"


def dir_exists(device_id: str, path: str) -> bool:
    code, _, _ = run_hdc(device_id, ["shell", "ls", "-d", path], timeout=10)
    return code == 0


def batch_get_cache_owners(device_id: str) -> dict[str, str]:
    """Batch-get Linux user for each app's shader_cache under system_optimize.
    Uses: find <path> -name shader_cache -printf "%p %u\\n"
    Returns {pkg_name: owner_user}.
    """
    result = {}
    code, stdout, stderr = run_hdc(
        device_id,
        ["shell", "find", SYSTEM_OPTIMIZE_PATH, "-name", "shader_cache", "-printf", "%p %u\\n"],
        timeout=15,
    )
    if code != 0 or not stdout.strip():
        # Fallback: try stat on the system_optimize directory itself
        code2, stdout2, _ = run_hdc(
            device_id,
            ["shell", "stat", "-c", "%U", SYSTEM_OPTIMIZE_PATH],
            timeout=10,
        )
        if code2 == 0 and stdout2.strip():
            return {"__fallback__": stdout2.strip()}
        return result

    for line in stdout.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.rsplit(" ", 1)  # split from right: path user
        if len(parts) != 2:
            continue
        path, user = parts[0].strip(), parts[1].strip()
        if not user:
            continue
        # 从路径解析包名: .../<pkg>/shader_cache → 取倒数第二段 (不依赖前缀)
        segs = [s for s in path.split("/") if s]
        if len(segs) >= 2 and segs[-1] == "shader_cache":
            result[segs[-2]] = user

    return result


def resolve_owner(pkg_name: str, owner_map: dict[str, str]) -> str:
    owner_user = owner_map.get(pkg_name) or owner_map.get("__fallback__")
    if not owner_user:
        print("[警告] 无法获取 system_optimize 目录所有者信息，使用默认权限")
        owner_user = "shell"
    return owner_user


def ensure_cache_dir(device_id: str, pkg_name: str, owner_map: dict[str, str]) -> bool:
    """创建 ark_startup_cache 目录并配置属主与 SELinux 标签。"""
    owner_user = resolve_owner(pkg_name, owner_map)
    owner_group = owner_user  # 同名用户组

    pkg_dir = f"{SYSTEM_OPTIMIZE_PATH}/{pkg_name}"
    cache_dir = cache_dir_path(pkg_name)

    run_hdc(device_id, ["shell", "mkdir", "-p", pkg_dir], timeout=10)
    run_hdc(device_id, ["shell", "mkdir", "-p", cache_dir], timeout=10)
    run_hdc(device_id, ["shell", "chown", f"{owner_user}:{owner_group}", cache_dir], timeout=10)
    run_hdc(device_id, ["shell", "chown", f"{owner_user}:{owner_group}", pkg_dir], timeout=10)
    code, _, stderr = run_hdc(device_id, ["shell", "chcon", SELINUX_LABEL, cache_dir], timeout=10)
    if code != 0:
        print(f"[警告] 设置 SELinux 标签失败: {stderr.strip()}")

    if dir_exists(device_id, cache_dir):
        print(f"[信息] 快照目录已就绪: {cache_dir}")
        return True
    print(f"[错误] 快照目录创建失败: {cache_dir}")
    return False


def remove_cache_dir(device_id: str, pkg_name: str) -> bool:
    """删除整个 ark_startup_cache 目录 (关闭/重置快照启动)。"""
    cache_dir = cache_dir_path(pkg_name)
    if not dir_exists(device_id, cache_dir):
        print("[信息] 快照目录不存在，应用本就处于默认 (关闭) 状态")
        return True
    code, _, stderr = run_hdc(device_id, ["shell", "rm", "-rf", cache_dir], timeout=10)
    if code != 0:
        print(f"[错误] 删除快照目录失败: {stderr.strip()}")
        return False
    if dir_exists(device_id, cache_dir):
        print(f"[错误] 快照目录删除后仍存在: {cache_dir}")
        return False
    print(f"[信息] 快照目录已删除: {cache_dir}")
    return True


def count_snapshot_files(device_id: str, pkg_name: str) -> int:
    """Count files in the ark_startup_cache directory."""
    code, stdout, _ = run_hdc(device_id, ["shell", "find", cache_dir_path(pkg_name), "-type", "f"], timeout=10)
    if code != 0:
        return 0
    lines = [l for l in stdout.strip().splitlines() if l.strip()]
    return len(lines)


def is_cache_dir_healthy(device_id: str, pkg_name: str) -> bool:
    """快照目录是否已正常启用: 存在且 SELinux 类型符合预期标签。

    stat %C 输出为 user:role:type:level, 仅比对 type 字段,
    避免系统生成的敏感度级差异被误判为未启用。"""
    code, stdout, _ = run_hdc(device_id, ["shell", "stat", "-c", "%C", cache_dir_path(pkg_name)], timeout=10)
    if code != 0:
        return False
    parts = stdout.strip().split(":")
    expected_type = SELINUX_LABEL.split(":")[2]
    return len(parts) == 4 and parts[2] == expected_type


def clear_cache_files(device_id: str, pkg_name: str, owner_map: dict[str, str]) -> bool:
    """清空 ark_startup_cache 目录内的文件, 保留目录本身 (启用状态不变)。"""
    cache_dir = cache_dir_path(pkg_name)
    if not dir_exists(device_id, cache_dir):
        print("[跳过] 快照目录不存在，无文件可清空")
        return True

    before = count_snapshot_files(device_id, pkg_name)
    code, _, stderr = run_hdc(device_id, ["shell", "rm", "-rf", f"{cache_dir}/*"], timeout=10)
    if code != 0:
        # 通配删除失败: 回退为删目录重建 (重新补齐属主与标签)
        run_hdc(device_id, ["shell", "rm", "-rf", cache_dir], timeout=10)
        if not ensure_cache_dir(device_id, pkg_name, owner_map):
            print(f"[错误] 清空快照文件失败: {stderr.strip()}")
            return False

    after = count_snapshot_files(device_id, pkg_name)
    if after != 0:
        print(f"[错误] 清空后仍有 {after} 个快照文件残留")
        return False
    print(f"[信息] 已清空 {before} 个快照文件 (目录保留，启用状态不变)")
    return True


# ── 系统白名单 (app_startup_cache.json) ──────────────────────────

def _collect_json_strings(obj, out: set) -> None:
    """递归收集 JSON 中所有字符串值与对象键, 作为包名候选。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str):
                out.add(k.strip())
            _collect_json_strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _collect_json_strings(v, out)
    elif isinstance(obj, str):
        out.add(obj.strip())


def fetch_startup_whitelist(device_id: str) -> set | None:
    """读取 /system/etc/ark/app_startup_cache.json 中定义的应用集合。

    文件格式不做逐字段约定: 优先 JSON 解析后收集全部字符串候选,
    与目标包名精确匹配; 解析失败退化为正则提取反域名式样的标识符。
    读取失败返回 None (调用方按"无法判定"处理, 重置选项将拒绝盲动)。
    """
    code, stdout, stderr = run_hdc(device_id, ["shell", "cat", STARTUP_CACHE_CONFIG_PATH], timeout=10)
    if code != 0 or not stdout.strip():
        print(f"[警告] 无法读取系统快照白名单 {STARTUP_CACHE_CONFIG_PATH}: {stderr.strip() or '文件不存在或为空'}")
        return None
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        data = None
    if data is not None:
        candidates: set = set()
        _collect_json_strings(data, candidates)
        return candidates
    # 非 JSON 兜底: 反域名式样标识符 (至少两段, 每段以字母开头)
    return set(re.findall(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]+)+", stdout))


# ── 选项实现 ──────────────────────────────────────────────────────

OPTION_LABELS = {
    "enable": "强制启用快照启动",
    "disable": "强制关闭快照启动",
    "reset": "重置快照启动",
    "clear": "清空快照文件",
    "disable_outside": "关闭白名单外应用快照启动",
}


def stop_app_before_change(device_id: str, pkg_name: str):
    """实际变更前强杀应用, 避免运行中进程退出时回写快照。"""
    print("[信息] 强杀应用以释放快照回写…")
    force_stop_app(device_id, pkg_name)


def _chunks(items: list, size: int = BATCH_SIZE) -> list:
    """列表按 size 分组。"""
    return [items[i:i + size] for i in range(0, len(items), size)]


def _group_verify_missing(device_id: str, pkgs: list, expect_absent: bool) -> dict[str, str]:
    """一次 shell 批量验证组内目录存在性: expect_absent=True 时期望已删除
    (STILL 标记), 否则期望已存在 (MISS 标记)。"""
    marker = "STILL" if expect_absent else "MISS"
    test = " > /dev/null 2>&1 &&" if expect_absent else " >/dev/null 2>&1 ||"
    verify = " ; ".join(
        f"ls -d {cache_dir_path(p)}{test} echo \"{marker} {p}\"" for p in pkgs
    )
    code, stdout, stderr = run_hdc_shell(device_id, verify, timeout=15)
    if code != 0:
        print(f"[错误] 批量验证命令执行失败: {stderr.strip()}")
        return {p: "failed" for p in pkgs}
    flagged = {ln.strip()[len(marker) + 1:].strip()
               for ln in stdout.splitlines() if ln.strip().startswith(marker + " ")}
    return {p: ("failed" if p in flagged else "success") for p in pkgs}


def stop_apps_group(device_id: str, pkgs: list):
    """一组应用强杀合并为单条 shell, 降低进程启动开销。"""
    print("[信息] 强杀应用以释放快照回写…")
    run_hdc_shell(device_id, " ; ".join(f"aa force-stop {p}" for p in pkgs), timeout=30)
    time.sleep(1)


def enable_apps_group(device_id: str, pkgs: list, owner_map: dict) -> dict:
    """一组 (≤BATCH_SIZE) 应用强制启用: mkdir/chown/chcon 合并为单条 shell,
    再一次 shell 批量验证。返回 {pkg: 'success'|'failed'}。"""
    parts = []
    for pkg in pkgs:
        owner = resolve_owner(pkg, owner_map)
        pkg_dir = f"{SYSTEM_OPTIMIZE_PATH}/{pkg}"
        cache_dir = cache_dir_path(pkg)
        parts.append(f"mkdir -p {pkg_dir} {cache_dir}")
        parts.append(f"chown {owner}:{owner} {pkg_dir} {cache_dir}")
        parts.append(f"chcon {SELINUX_LABEL} {cache_dir}")
    code, _, stderr = run_hdc_shell(device_id, " ; ".join(parts), timeout=30)
    if code != 0:
        print(f"[警告] 批量启用有命令失败: {stderr.strip()}")
    status = _group_verify_missing(device_id, pkgs, expect_absent=False)
    ok_n = sum(1 for s in status.values() if s == "success")
    print(f"[信息] 批量启用完成: {ok_n}/{len(pkgs)}")
    return status


def disable_apps_group(device_id: str, pkgs: list) -> dict:
    """一组应用删除快照目录: rm 合并为单条 shell, 再一次 shell 批量验证。"""
    targets = " ".join(cache_dir_path(p) for p in pkgs)
    code, _, stderr = run_hdc_shell(device_id, f"rm -rf {targets}", timeout=30)
    if code != 0:
        print(f"[错误] 批量删除失败: {stderr.strip()}")
        return {p: "failed" for p in pkgs}
    status = _group_verify_missing(device_id, pkgs, expect_absent=True)
    ok_n = sum(1 for s in status.values() if s == "success")
    print(f"[信息] 批量删除完成: {ok_n}/{len(pkgs)}")
    return status


def apply_option(device_id: str, pkg_name: str, option: str,
                 owner_map: dict[str, str], whitelist: set | None) -> str:
    """对单个 设备×应用 执行选项, 返回 'success' / 'skipped' / 'failed'。

    强杀仅在实际发生目录创建/删除前执行; 判定为保持不动
    (白名单且已正常启用 / 白名单外选项命中白名单应用 /
    白名单不可读) 时不处理也不强杀。"""
    if option == "reset":
        if whitelist is None:
            print("[跳过] 无法读取系统白名单，为安全起见不执行重置")
            return "skipped"
        if pkg_name in whitelist:
            # 白名单应用视为系统托管: 已正常启用则不动, 未启用则补齐启用
            if is_cache_dir_healthy(device_id, pkg_name):
                print("[跳过] 应用在系统白名单中且已正常启用，保持不动")
                return "skipped"
            print("[信息] 应用在系统白名单中但未启用，为其补齐启用")
            stop_app_before_change(device_id, pkg_name)
            return "success" if ensure_cache_dir(device_id, pkg_name, owner_map) else "failed"
        stop_app_before_change(device_id, pkg_name)
        return "success" if remove_cache_dir(device_id, pkg_name) else "failed"

    if option == "disable_outside":
        if whitelist is None:
            print("[跳过] 无法读取系统白名单，为安全起见不执行")
            return "skipped"
        if pkg_name in whitelist:
            print("[跳过] 应用在系统白名单中，本选项不检查不处理")
            return "skipped"
        stop_app_before_change(device_id, pkg_name)
        return "success" if remove_cache_dir(device_id, pkg_name) else "failed"

    stop_app_before_change(device_id, pkg_name)
    if option == "enable":
        return "success" if ensure_cache_dir(device_id, pkg_name, owner_map) else "failed"

    if option == "disable":
        return "success" if remove_cache_dir(device_id, pkg_name) else "failed"

    if option == "clear":
        return "success" if clear_cache_files(device_id, pkg_name, owner_map) else "failed"

    print(f"[错误] 未知选项: {option}")
    return "failed"


# ── 参数解析辅助 ─────────────────────────────────────────────────

def parse_json_array(value) -> list[str]:
    """Normalize a list param to [str].

    兼容 nargs 列表（task.json "pass": "nargs"）、JSON 数组字符串（默认
    json 模式）、逗号分隔与单值写法。"""
    if isinstance(value, (list, tuple)):
        return [str(x) for x in value if str(x).strip()]
    if isinstance(value, (int, float, bool)):
        return [str(value)]
    value = str(value or "")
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


def normalize_pkgs(items: list) -> list[str]:
    """裸包名清单; 兼容 app_entry 的 '包名/入口' 形式 (取包名部分)。"""
    pkgs = []
    for item in items:
        pkg = str(item).partition("/")[0].strip()
        if pkg and pkg not in pkgs:
            pkgs.append(pkg)
    return pkgs


# ── 主流程 ────────────────────────────────────────────────────────

def run_task(params: dict) -> int:
    device_ids = parse_json_array(params.get("device_id", ""))
    pkg_names = normalize_pkgs(parse_json_array(params.get("pkg_name", "")))
    option = str(params.get("option", "") or "").strip()
    register_pkg_aliases(pkg_names)

    if not device_ids:
        print("[错误] 未选择设备")
        return 1
    if not pkg_names:
        print("[错误] 未选择应用")
        return 1
    if option not in OPTION_LABELS:
        print(f"[错误] 无效选项: {option or '(空)'}")
        return 1

    print("=== 快照启动辅助工具 ===")
    print(f"设备: {', '.join(device_ids)}")
    print(f"应用: {', '.join(pkg_names)}")
    print(f"选项: {OPTION_LABELS[option]}")

    need_owner = option in ("clear", "reset")
    need_whitelist = option in ("reset", "disable_outside")

    total = len(device_ids) * len(pkg_names)
    done = 0
    results: list[tuple[str, str, str]] = []  # (device, pkg, status)

    # enable/disable: 四个应用一组批处理 (每组一次 hdc shell 完成强杀+变更+验证),
    # 降低逐应用进程启动开销; 其余选项保留逐应用管道 (含白名单判定与回退重建)
    if option in ("enable", "disable"):
        for dev in device_ids:
            report_progress(f"处理设备: {dev}", int(100 * done / total))
            owner_map = batch_get_cache_owners(dev) if option == "enable" else {}
            for grp in _chunks(pkg_names):
                print(f"\n── {dev} × 应用组 [{len(grp)}]: {', '.join(grp)} ──")
                try:
                    stop_apps_group(dev, grp)
                    if option == "enable":
                        grp_status = enable_apps_group(dev, grp, owner_map)
                    else:
                        grp_status = disable_apps_group(dev, grp)
                except Exception as e:  # 整组异常不中断后续组
                    print(f"[错误] 组执行异常: {e}")
                    grp_status = {p: "failed" for p in grp}
                for pkg in grp:
                    done += 1
                    status = grp_status.get(pkg, "failed")
                    results.append((dev, pkg, status))
                    print(f"[结果] {pkg}: {status}")
                report_progress(f"{OPTION_LABELS[option]}: {len(grp)} 个应用", int(100 * done / total))
    else:
        for dev in device_ids:
            report_progress(f"处理设备: {dev}", int(100 * done / total))
            owner_map = batch_get_cache_owners(dev) if need_owner else {}
            whitelist = fetch_startup_whitelist(dev) if need_whitelist else None
            if need_whitelist and whitelist is not None:
                print(f"[调试] 系统白名单条目数: {len(whitelist)}")

            for pkg in pkg_names:
                done += 1
                print(f"\n── [{done}/{total}] {dev} × {pkg} ──")
                report_progress(f"{OPTION_LABELS[option]}: {pkg}", int(100 * done / total))
                try:
                    status = apply_option(dev, pkg, option, owner_map, whitelist)
                except Exception as e:  # 单个应用失败不中断整体批次
                    print(f"[错误] 执行异常: {e}")
                    status = "failed"
                results.append((dev, pkg, status))
                print(f"[结果] {status}")

    ok = sum(1 for _, _, s in results if s == "success")
    skipped = sum(1 for _, _, s in results if s == "skipped")
    failed = sum(1 for _, _, s in results if s == "failed")

    print("\n=== 执行汇总 ===")
    print(f"操作: {OPTION_LABELS[option]}")
    for dev, pkg, status in results:
        mark = {"success": "✔", "skipped": "－", "failed": "✘"}[status]
        print(f"  {mark} {dev} × {pkg}: {status}")
    print(f"成功 {ok} / 跳过 {skipped} / 失败 {failed} (共 {total})")

    if failed:
        report_progress(f"完成: {failed} 项失败", 100)
        return 1
    report_progress("完成", 100)
    return 0


def main() -> int:
    params = vars(_parse_args())
    return run_task(params)


def _parse_args():
    import argparse
    parser = argparse.ArgumentParser(description="快照启动辅助工具")
    parser.add_argument("--device_id", nargs="+", default=[],
                        help='目标设备列表（nargs 多值，兼容 JSON 数组字符串）')
    parser.add_argument("--pkg_name", nargs="+", default=[],
                        help='目标应用列表（nargs 多值，兼容 JSON 数组字符串）')
    parser.add_argument("--option", type=str, default="enable",
                        help='操作选项: enable / disable / reset / clear / disable_outside')
    # Also accept remote_server (injected by FoxBox, not in task.json)
    parser.add_argument("--remote_server", type=str, default='',
                        help='hdc remote server address')
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(main())
