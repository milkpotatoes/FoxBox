#!/usr/bin/env python3
"""快照启动稳定性验证 - Python 入口脚本 (FoxBox API 集成)

验证 HarmonyOS 应用的快照启动缓存 (ark_startup_cache) 生成和读取稳定性。
自动检测异常退出并拉取故障日志。

参数说明:
  device_id:        JSON 数组字符串，如 '["device001"]'
  pkg_name:         JSON 数组字符串，如 '["com.example.app"]'
  iterations:       迭代次数或测试时间（如 10, 2h, 30m）
  serialize_count:  单次测试中序列化测试次数，0表示仅在必要时生成
  deserialize_count: 单次测试中反序列化测试次数
  force_persist:    强制启用持久化特性
"""

import sys
import json
import os
import subprocess
import re
import time
import shutil
import asyncio
from datetime import datetime, timedelta
from pathlib import Path


# ── FoxBox API helpers ────────────────────────────────────────────
API_PORT = os.environ.get("FOXBOX_API_PORT", "")
TASK_ID = os.environ.get("FOXBOX_TASK_ID", "")
BASE_URL = f"http://127.0.0.1:{API_PORT}" if API_PORT else ""


def api_post(path: str, data: dict):
    """Send a POST to the FoxBox API (best-effort)."""
    if not BASE_URL:
        return
    try:
        body = json.dumps(data).encode("utf-8")
        req = __import__("urllib.request", fromlist=["Request"]).Request(
            f"{BASE_URL}{path}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        __import__("urllib.request").request.urlopen(req, timeout=2)
    except Exception:
        pass  # API is optional; don't fail the task


def report_progress(step: str = "", progress: int = 0):
    api_post(f"/api/task/{TASK_ID}/progress", {"step": step, "progress": progress})


def set_output(path: str):
    api_post(f"/api/task/{TASK_ID}/output", {"path": path})



# ── HDC helpers ──────────────────────────────────────────────────

# Resolve hdc binary: prefer FOXBOX_HDC_PATH env var, then PATH lookup
_HDC_BIN = os.environ.get("FOXBOX_HDC_PATH", "hdc")

def run_hdc(device_id: str, args: list, timeout: int = 120) -> tuple:
    """Run an hdc command and return (returncode, stdout, stderr)."""
    full_args = [_HDC_BIN, "-t", device_id] + args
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


async def run_hdc_async(device_id: str, args: list, timeout: int = 120) -> tuple:
    """Run an hdc command asynchronously."""
    full_args = [_HDC_BIN, "-t", device_id] + args
    try:
        proc = await asyncio.create_subprocess_exec(
            *full_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode, stdout.decode("utf-8", errors="replace"), stderr.decode("utf-8", errors="replace")
    except FileNotFoundError:
        return -1, "", "hdc 命令未找到"
    except asyncio.TimeoutError:
        return -1, "", "hdc 命令超时"


def run_hdc_file_recv(device_id: str, remote_path: str, local_path: str) -> tuple:
    """Run `hdc -t <device_id> file recv <remote> <local>`."""
    full_args = [_HDC_BIN, "-t", device_id, "file", "recv", remote_path, local_path]
    try:
        result = subprocess.run(
            full_args,
            capture_output=True,
            text=True,
            timeout=300,
        )
        return result.returncode, result.stdout, result.stderr
    except FileNotFoundError:
        return -1, "", "hdc 命令未找到"
    except subprocess.TimeoutExpired:
        return -1, "", "hdc file recv 命令超时"


def parse_wukong_appinfo_all(raw: str) -> dict[str, str]:
    """Parse wukong appinfo output into {pkg_name: ability_name}.

    wukong appinfo 输出格式为键值对文本:
        BundleName:  com.ohos.callui
        AbilityName:  com.ohos.callui.MainAbility
    每个应用占两行，同一 BundleName 可能有多对（多入口），
    取第一对作为主入口。尾部可能有 exit main 等无关行。
    """
    result: dict[str, str] = {}
    pending_bundle: str | None = None

    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        # Match "Key:  Value"  (colon + one or more spaces)
        if line.startswith("BundleName:"):
            bundle = line.split(":", 1)[1].strip()
            if bundle:
                pending_bundle = bundle
        elif line.startswith("AbilityName:") and pending_bundle:
            ability = line.split(":", 1)[1].strip()
            if ability and pending_bundle not in result:
                # Only record the first ability for each bundle
                result[pending_bundle] = ability
            pending_bundle = None
        else:
            # Unrecognized line — reset pending state
            pending_bundle = None

    return result


async def fetch_all_app_info_async(device_id: str) -> dict[str, str]:
    """Call wukong appinfo once (no args) to get all apps' info.
    Returns {pkg_name: ability_name}.
    """
    code, stdout, stderr = await run_hdc_async(device_id, ["shell", "wukong", "appinfo"], timeout=60)
    if code != 0:
        print(f"[警告] wukong appinfo 执行失败: {stderr.strip()}")
        return {}
    result = parse_wukong_appinfo_all(stdout)
    if not result:
        print(f"[警告] wukong appinfo 未返回有效数据")
    return result


def parse_bm_dump_labels(raw: str) -> dict[str, str]:
    """Parse bm dump -a -l output into {bundle_name: label}.

    bm dump -a -l produces a JSON array:
        [{"bundleName": "com.ohos.camera", "label": "相机"}, ...]
    """
    text = raw.strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {}
    result = {}
    items = data if isinstance(data, list) else [data]
    for item in items:
        if isinstance(item, dict):
            bundle = item.get("bundleName", "")
            label = item.get("label", "")
            if bundle:
                result[bundle] = label
    return result


async def fetch_app_labels_async(device_id: str) -> dict[str, str]:
    """Call bm dump -a -l to get app labels (names).
    Returns {bundle_name: label}.
    """
    code, stdout, stderr = await run_hdc_async(device_id, ["shell", "bm", "dump", "-a", "-l"], timeout=60)
    if code != 0:
        print(f"[警告] bm dump -a -l 执行失败: {stderr.strip()}")
        return {}
    result = parse_bm_dump_labels(stdout)
    if not result:
        print(f"[警告] bm dump -a -l 未返回有效数据")
    return result


# ── Persistence check helpers ─────────────────────────────────────

SYSTEM_OPTIMIZE_PATH = "/data/app/el1/100/system_optimize"
SNAPSHOT_CACHE_DIR_NAME = "ark_startup_cache"
FAULTLOG_PATH = "/data/log/faultlog"


def check_persistence_enabled(device_id: str, pkg_name: str) -> bool:
    """Check if an app has created the ark_startup_cache directory."""
    cache_path = f"{SYSTEM_OPTIMIZE_PATH}/{pkg_name}/{SNAPSHOT_CACHE_DIR_NAME}"
    code, stdout, stderr = run_hdc(device_id, ["shell", "ls", "-d", cache_path], timeout=10)
    return code == 0


def batch_get_cache_owners(device_id: str) -> dict[str, str]:
    """Batch-get Linux user for each app's shader_cache under system_optimize.
    Uses: find <path> -name shader_cache -printf "%p %u\n"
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
        # Extract pkg_name from path like: .../system_optimize/com.example.app/shader_cache
        try:
            rel = path.removeprefix(SYSTEM_OPTIMIZE_PATH + "/")
            pkg_name = rel.split("/")[0]
        except (ValueError, IndexError):
            continue
        result[pkg_name] = user

    return result


def force_enable_persistence(device_id: str, pkg_name: str, owner_map: dict[str, str] | None = None) -> bool:
    """Create the ark_startup_cache directory with correct permissions and
    SELinux label to force-enable persistence."""
    owner_user = None
    if owner_map:
        owner_user = owner_map.get(pkg_name) or owner_map.get("__fallback__")
    if not owner_user:
        # Fallback: batch query if no map provided
        if not owner_map:
            batch = batch_get_cache_owners(device_id)
            owner_user = batch.get(pkg_name) or batch.get("__fallback__")
        if not owner_user:
            print("[警告] 无法获取 system_optimize 目录所有者信息，使用默认权限")
            owner_user = "shell"
    # Per PLAN: group should be the same as the username (同名用户组)
    owner_group = owner_user

    pkg_dir = f"{SYSTEM_OPTIMIZE_PATH}/{pkg_name}"
    cache_dir = f"{pkg_dir}/{SNAPSHOT_CACHE_DIR_NAME}"
    selinux_label = "u:object_r:data_app_el1_arkstartupcache:s0"

    # Create parent directory if needed
    run_hdc(device_id, ["shell", "mkdir", "-p", pkg_dir], timeout=10)
    # Create cache directory
    run_hdc(device_id, ["shell", "mkdir", "-p", cache_dir], timeout=10)
    # Set ownership
    run_hdc(device_id, ["shell", "chown", f"{owner_user}:{owner_group}", cache_dir], timeout=10)
    run_hdc(device_id, ["shell", "chown", f"{owner_user}:{owner_group}", pkg_dir], timeout=10)
    # Set SELinux label
    code, _, stderr = run_hdc(device_id, ["shell", "chcon", selinux_label, cache_dir], timeout=10)
    if code != 0:
        print(f"[警告] 设置 SELinux 标签失败: {stderr.strip()}")
    else:
        print(f"[信息] SELinux 标签已设置: {selinux_label}")

    # Verify
    code, stdout, stderr = run_hdc(device_id, ["shell", "ls", "-d", cache_dir], timeout=10)
    if code == 0:
        print(f"[信息] 已创建持久化目录: {cache_dir}")
        return True
    else:
        print(f"[错误] 创建持久化目录失败: {stderr.strip()}")
        return False


# ── Fault log helpers ─────────────────────────────────────────────

def clear_faultlog_files(device_id: str):
    """Delete all faultlog files on the device to establish a clean state."""
    subdirs = ["faultlogger", "freeze", "temp"]
    for sub in subdirs:
        run_hdc(device_id, ["shell", "rm", "-rf", f"{FAULTLOG_PATH}/{sub}/*"], timeout=10)


def list_faultlog_files(device_id: str) -> list[str]:
    """List current faultlog files on the device. Returns list of file paths."""
    code, stdout, stderr = run_hdc(
        device_id,
        ["shell", "find", FAULTLOG_PATH, "-type", "f"],
        timeout=15,
    )
    if code != 0:
        return []
    return [line.strip() for line in stdout.strip().splitlines() if line.strip()]


def pull_faultlogs(device_id: str, output_dir: str, problem_index: int) -> int:
    """Check for faultlog files and pull them. Returns count of files found."""
    files = list_faultlog_files(device_id)
    if not files:
        return 0

    problem_dir = os.path.join(output_dir, f"problem_{problem_index}")
    os.makedirs(problem_dir, exist_ok=True)

    for remote_path in sorted(files):
        filename = os.path.basename(remote_path)
        local_path = os.path.join(problem_dir, filename)
        code, _, stderr = run_hdc_file_recv(device_id, remote_path, local_path)
        if code == 0:
            print(f"  [异常日志] 已拉取: {filename}")
        else:
            print(f"  [异常日志] 拉取失败 {filename}: {stderr.strip()}")

    return len(files)


def pull_snapshot_cache(device_id: str, pkg_name: str, problem_dir: str):
    """Pull all snapshot cache files from the device to the problem directory."""
    cache_path = f"{SYSTEM_OPTIMIZE_PATH}/{pkg_name}/{SNAPSHOT_CACHE_DIR_NAME}"
    # List files in the cache directory
    code, stdout, _ = run_hdc(device_id, ["shell", "find", cache_path, "-type", "f"], timeout=10)
    if code != 0 or not stdout.strip():
        print(f"  [快照缓存] 无文件可拉取")
        return

    snapshot_dir = os.path.join(problem_dir, "snapshot_cache")
    os.makedirs(snapshot_dir, exist_ok=True)

    files = [line.strip() for line in stdout.strip().splitlines() if line.strip()]
    for remote_path in sorted(files):
        filename = os.path.basename(remote_path)
        local_path = os.path.join(snapshot_dir, filename)
        code, _, stderr = run_hdc_file_recv(device_id, remote_path, local_path)
        if code == 0:
            print(f"  [快照缓存] 已拉取: {filename}")
        else:
            print(f"  [快照缓存] 拉取失败 {filename}: {stderr.strip()}")


# ── Snapshot cache helpers ────────────────────────────────────────

def clear_snapshot_cache(device_id: str, pkg_name: str) -> bool:
    """Clear all files in the ark_startup_cache directory."""
    cache_path = f"{SYSTEM_OPTIMIZE_PATH}/{pkg_name}/{SNAPSHOT_CACHE_DIR_NAME}"
    code, stdout, stderr = run_hdc(device_id, ["shell", "rm", "-rf", f"{cache_path}/*"], timeout=10)
    if code == 0:
        return True
    # Try alternative: remove and recreate
    run_hdc(device_id, ["shell", "rm", "-rf", cache_path], timeout=10)
    run_hdc(device_id, ["shell", "mkdir", "-p", cache_path], timeout=10)
    return True


def count_snapshot_files(device_id: str, pkg_name: str) -> int:
    """Count files in the ark_startup_cache directory."""
    cache_path = f"{SYSTEM_OPTIMIZE_PATH}/{pkg_name}/{SNAPSHOT_CACHE_DIR_NAME}"
    code, stdout, stderr = run_hdc(device_id, ["shell", "find", cache_path, "-type", "f"], timeout=10)
    if code != 0:
        return 0
    lines = [l for l in stdout.strip().splitlines() if l.strip()]
    return len(lines)


def wait_for_snapshot_stable(device_id: str, pkg_name: str, max_wait: int = 120, first_check: int = 5, poll_interval: int = 5) -> bool:
    """Wait until snapshot file generation is complete (two consecutive checks with no new files).
    first_check: seconds before the first check.
    poll_interval: seconds between subsequent checks.
    """
    prev_count = count_snapshot_files(device_id, pkg_name)
    stable_checks = 0
    elapsed = 0

    while elapsed < max_wait:
        wait = first_check if elapsed == 0 else poll_interval
        time.sleep(wait)
        elapsed += wait

        current_count = count_snapshot_files(device_id, pkg_name)
        if current_count == prev_count and current_count > 0:
            stable_checks += 1
            if stable_checks >= 2:
                print(f"  [快照] 文件生成稳定: {current_count} 个文件 (耗时 ~{elapsed}s)")
                return True
        else:
            stable_checks = 0
        prev_count = current_count

    print(f"  [快照] 等待超时 ({max_wait}s)，当前 {prev_count} 个文件")
    return False


# ── Iteration / time parsing ──────────────────────────────────────

def parse_iterations(value: str) -> tuple[int, timedelta | None]:
    """Parse iterations string. Returns (count, duration_or_None).
    - Pure number: iteration count
    - Number+h: hours
    - Number+m: minutes
    """
    value = value.strip()
    m = re.match(r'^(\d+)([hm])?$', value, re.IGNORECASE)
    if not m:
        print(f"[警告] 无法解析迭代参数 '{value}'，默认 10 次")
        return 10, None

    num = int(m.group(1))
    suffix = (m.group(2) or "").lower()

    if suffix == "h":
        return 0, timedelta(hours=num)
    elif suffix == "m":
        return 0, timedelta(minutes=num)
    else:
        return num, None


# ── Test phases ──────────────────────────────────────────────────

def set_device_screen_always_on(device_id: str):
    """Set the device screen to always-on for the duration of the test."""
    # Wake up the screen
    run_hdc(device_id, ["shell", "power-shell", "weakup"], timeout=10)
    # Simulate a touch to ensure screen is active
    run_hdc(device_id, ["shell", "uinput", "-T", "-m", "300", "270", "280", "200"], timeout=10)
    # Set screen timeout to 24h
    run_hdc(device_id, ["shell", "power-shell", "timeout", "-o", "86400000"], timeout=10)


def _calc_progress(completed: int, total: int, iter_duration, test_start_time, test_end_time) -> int:
    """Calculate progress percentage (15-95 range for test phase)."""
    if iter_duration and test_start_time and test_end_time:
        elapsed = (datetime.now() - test_start_time).total_seconds()
        duration = (test_end_time - test_start_time).total_seconds()
        return min(15 + int(elapsed / duration * 80), 95)
    if total > 0:
        return min(15 + int(completed / total * 80), 95)
    return 15


def force_stop_app(device_id: str, pkg_name: str):
    """Force-stop an application."""
    run_hdc(device_id, ["shell", "aa", "force-stop", pkg_name], timeout=10)
    time.sleep(1)  # Brief pause after force-stop


def launch_app(device_id: str, pkg_name: str, ability: str):
    """Launch an application using aa start."""
    code, stdout, stderr = run_hdc(
        device_id,
        ["shell", "aa", "start", "-b", pkg_name, "-a", ability],
        timeout=15,
    )
    if code != 0:
        print(f"  [启动] 失败: {stderr.strip()}")


def run_generate_test(device_id: str, pkg_name: str, ability: str, serialize_count: int, output_dir: str, problem_counter: list, progress_step: str = "", progress_pct: int = 0) -> dict:
    """Run a single generate (serialization) test iteration.
    Returns dict with results."""
    result = {"type": "generate", "crashed": False, "snapshot_generated": False}

    # Setup: clear cache, clear faultlogs, force-stop
    report_progress(f"{progress_step}: 清理缓存与日志", progress_pct) if progress_step else None
    clear_snapshot_cache(device_id, pkg_name)
    clear_faultlog_files(device_id)
    force_stop_app(device_id, pkg_name)

    # Test body: launch app
    report_progress(f"{progress_step}: 启动应用", progress_pct) if progress_step else None
    launch_app(device_id, pkg_name, ability)

    if serialize_count > 0:
        # Wait for snapshot generation
        report_progress(f"{progress_step}: 等待快照生成", progress_pct) if progress_step else None
        result["snapshot_generated"] = wait_for_snapshot_stable(device_id, pkg_name, max_wait=120)
        snapshot_count = count_snapshot_files(device_id, pkg_name)
        result["snapshot_file_count"] = snapshot_count
        if result["snapshot_generated"]:
            print(f"  [生成] 快照文件数: {snapshot_count}")
        else:
            print(f"  [生成] 快照生成未完成或无文件")
    else:
        # serialize_count == 0: only generate if cache doesn't exist
        time.sleep(10)  # Brief wait for app to start
        current_count = count_snapshot_files(device_id, pkg_name)
        result["snapshot_file_count"] = current_count
        if current_count > 0:
            result["snapshot_generated"] = True
            print(f"  [生成] 已有快照文件: {current_count} (跳过序列化)")
        else:
            print(f"  [生成] 无快照文件，等待生成...")
            report_progress(f"{progress_step}: 等待快照生成", progress_pct) if progress_step else None
            result["snapshot_generated"] = wait_for_snapshot_stable(device_id, pkg_name, max_wait=120)

    # Teardown: check for crashes
    report_progress(f"{progress_step}: 检查异常", progress_pct) if progress_step else None
    crash_count = pull_faultlogs(device_id, output_dir, problem_counter[0])
    if crash_count > 0:
        result["crashed"] = True
        problem_dir = os.path.join(output_dir, f"problem_{problem_counter[0]}")
        problem_counter[0] += 1
        print(f"  [异常] 发现 {crash_count} 个异常退出报告")
        pull_snapshot_cache(device_id, pkg_name, problem_dir)

    # Force-stop after test
    force_stop_app(device_id, pkg_name)

    return result


def run_read_test(device_id: str, pkg_name: str, ability: str, deserialize_count: int, output_dir: str, problem_counter: list, progress_step: str = "", progress_pct: int = 0) -> dict:
    """Run a single read (deserialization) test iteration.
    Returns dict with results."""
    result = {"type": "read", "crashed": False}

    # Setup: clear faultlogs, force-stop
    report_progress(f"{progress_step}: 停止应用", progress_pct) if progress_step else None
    clear_faultlog_files(device_id)
    force_stop_app(device_id, pkg_name)

    # Test body: launch app (should use cached snapshot)
    report_progress(f"{progress_step}: 启动应用(读取快照)", progress_pct) if progress_step else None
    launch_app(device_id, pkg_name, ability)
    time.sleep(5)  # Wait for app startup with snapshot

    # Teardown: check for crashes
    report_progress(f"{progress_step}: 检查异常", progress_pct) if progress_step else None
    crash_count = pull_faultlogs(device_id, output_dir, problem_counter[0])
    if crash_count > 0:
        result["crashed"] = True
        problem_dir = os.path.join(output_dir, f"problem_{problem_counter[0]}")
        problem_counter[0] += 1
        print(f"  [异常] 发现 {crash_count} 个异常退出报告")
        pull_snapshot_cache(device_id, pkg_name, problem_dir)

    # Force-stop after test
    force_stop_app(device_id, pkg_name)

    return result


def write_summary_md(output_dir: str, params_summary: dict, test_apps: dict, all_results: list, app_summaries: list):
    """Write a markdown summary file with test results."""
    md_path = os.path.join(output_dir, "summary.md")

    total_gen = sum(1 for r in all_results if r["type"] == "generate")
    total_read = sum(1 for r in all_results if r["type"] == "read")
    total_crashes = sum(1 for r in all_results if r.get("crashed"))
    total_snapshot_ok = sum(1 for r in all_results if r.get("snapshot_generated"))

    lines = []
    lines.append("# 快照启动稳定性验证 — 测试报告\n")

    # Test configuration
    lines.append("## 测试配置\n")
    lines.append(f"| 参数 | 值 |")
    lines.append(f"| --- | --- |")
    for key, val in params_summary.items():
        lines.append(f"| {key} | {val} |")
    lines.append("")

    # Overall results
    status = "✅ 全部通过" if total_crashes == 0 else f"❌ 发现 {total_crashes} 次异常退出"
    lines.append("## 测试概要\n")
    lines.append(f"**结果**: {status}\n")
    lines.append("| 指标 | 数值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 生成测试 | {total_gen} |")
    lines.append(f"| 快照生成成功 | {total_snapshot_ok} |")
    lines.append(f"| 读取测试 | {total_read} |")
    lines.append(f"| 异常退出 | {total_crashes} |")
    lines.append("")

    # Per-app results
    lines.append("## 各应用结果\n")
    lines.append("| 设备 | 应用 | 生成测试 | 快照成功 | 生成异常 | 读取测试 | 读取异常 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for s in app_summaries:
        lines.append(
            f"| {s['device_id']} | {s['package_name']} "
            f"| {s['generate_tests']} | {s['generate_snapshot_ok']} "
            f"| {s['generate_crashes']} | {s['read_tests']} | {s['read_crashes']} |"
        )
    lines.append("")

    # Crash details
    crashed = [r for r in all_results if r.get("crashed")]
    if crashed:
        lines.append("## 异常详情\n")
        for i, r in enumerate(crashed, 1):
            t = r["type"]
            test_label = "生成" if t == "generate" else "读取"
            lines.append(f"### 异常 #{i}\n")
            lines.append(f"- 类型: {test_label}测试")
            lines.append(f"- 迭代: {r.get('iteration', '?')}")
            lines.append(f"- 子测试: {r.get('sub_test', '?')}")
            if t == "generate":
                lines.append(f"- 快照生成: {'成功' if r.get('snapshot_generated') else '未完成'}")
                lines.append(f"- 快照文件数: {r.get('snapshot_file_count', 0)}")
            lines.append("")

    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return md_path


# ── Sleep inhibition ────────────────────────────────────────────────

class _InhibitSleep:
    """Prevent the host from sleeping while a test is running.
    Linux:   systemd-inhibit --what=idle --mode=block sleep infinity
    macOS:   caffeinate -i (inhibit idle sleep)
    Windows: SetThreadExecutionState(ES_SYSTEM_REQUIRED | ES_CONTINUOUS) via ctypes
    """

    def __init__(self):
        self._proc = None
        self._win_active = False

    def __enter__(self):
        import platform
        system = platform.system()
        try:
            if system == "Linux":
                self._proc = subprocess.Popen(
                    ["systemd-inhibit", "--what=idle", "--who=FoxBox",
                     "--why=快照稳定性测试运行中", "--mode=block",
                     "sleep", "infinity"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            elif system == "Darwin":
                self._proc = subprocess.Popen(
                    ["caffeinate", "-i"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            elif system == "Windows":
                import ctypes
                # ES_CONTINUOUS = 0x80000000, ES_SYSTEM_REQUIRED = 0x00000001
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
                self._win_active = True
        except (FileNotFoundError, OSError, AttributeError):
            pass  # command not available — best effort
        if self._proc or self._win_active:
            print("[信息] 已抑制系统休眠")
        return self

    def __exit__(self, *exc):
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        if self._win_active:
            try:
                import ctypes
                # ES_CONTINUOUS = 0x80000000 (clear previous flags)
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            except (OSError, AttributeError):
                pass
        if self._proc or self._win_active:
            print("[信息] 已恢复系统休眠")
        return False


# ── Main ─────────────────────────────────────────────────────────

async def main_async(params: dict):
    """Async main entry point."""
    with _InhibitSleep():
        return await _main_async_impl(params)


async def _main_async_impl(params: dict):
    """Actual async implementation, runs with sleep inhibited."""
    # Parse device and app parameters (JSON arrays from selectors)
    device_ids = []
    if params.get("device_id"):
        try:
            device_ids = json.loads(params["device_id"]) if isinstance(params["device_id"], str) else params["device_id"]
        except json.JSONDecodeError:
            device_ids = [params["device_id"]]

    pkg_names = []
    if params.get("pkg_name"):
        try:
            pkg_names = json.loads(params["pkg_name"]) if isinstance(params["pkg_name"], str) else params["pkg_name"]
        except json.JSONDecodeError:
            pkg_names = [params["pkg_name"]]

    iterations_str = str(params.get("iterations", "10"))
    serialize_count = int(params.get("serialize_count", 1))
    deserialize_count = int(params.get("deserialize_count", 1))
    force_persist = bool(params.get("force_persist", False))

    iter_count, iter_duration = parse_iterations(iterations_str)

    print("=== 快照启动稳定性验证 ===")
    print(f"设备: {', '.join(device_ids)}")
    print(f"应用: {', '.join(pkg_names)}")
    if iter_duration:
        print(f"测试时长: {iter_duration}")
    else:
        print(f"迭代次数: {iter_count}")
    print(f"序列化次数: {serialize_count}")
    print(f"反序列化次数: {deserialize_count}")
    print(f"强制启用持久化: {force_persist}")

    if not device_ids:
        print("[错误] 未选择设备")
        report_progress("错误: 未选择设备", 0)
        return 1

    if not pkg_names:
        print("[错误] 未选择应用")
        report_progress("错误: 未选择应用", 0)
        return 1

    # Create output directory
    output_base = os.environ.get("FOXBOX_TASK_PARAMS", "")
    try:
        extra = json.loads(output_base) if output_base else {}
    except Exception:
        extra = {}

    output_dir = extra.get("output_dir") or os.path.join(os.getcwd(), "snapshot_stability_output")
    os.makedirs(output_dir, exist_ok=True)
    set_output(output_dir)

    # ── Phase 0: Prepare devices ───────────────────────────────────
    print("\n── 阶段 0: 准备设备 ──")
    for i, device_id in enumerate(device_ids):
        report_progress(f"准备设备 ({i+1}/{len(device_ids)}): {device_id}", 2 + i * 2)
        print(f"  {device_id}: 设置屏幕常亮...")
        set_device_screen_always_on(device_id)
        print(f"  {device_id}: 屏幕已设置为常亮")

    # ── Phase 1: Fetch all app info asynchronously (one call per device) ─
    report_progress("获取应用信息...", 5)
    print("\n── 阶段 1: 获取应用信息 ──")

    # Launch wukong appinfo + bm dump -a -l in parallel per device
    device_app_info = {}  # device_id -> {pkg_name: ability_name}
    device_app_labels = {}  # device_id -> {pkg_name: label}
    info_tasks = {d: fetch_all_app_info_async(d) for d in device_ids}
    label_tasks = {d: fetch_app_labels_async(d) for d in device_ids}
    info_results, label_results = await asyncio.gather(
        asyncio.gather(*info_tasks.values()),
        asyncio.gather(*label_tasks.values()),
    )
    for device_id, info_map in zip(info_tasks.keys(), info_results):
        device_app_info[device_id] = info_map
        print(f"  设备 {device_id}: 获取到 {len(info_map)} 个应用启动入口")
    for device_id, label_map in zip(label_tasks.keys(), label_results):
        device_app_labels[device_id] = label_map
        print(f"  设备 {device_id}: 获取到 {len(label_map)} 个应用名称")

    # Build app_labels: pkg_name -> display label (prefer label, fallback to pkg_name)
    app_labels: dict[str, str] = {}
    for device_id in device_ids:
        for bundle, label in device_app_labels.get(device_id, {}).items():
            if bundle not in app_labels:  # first device wins
                app_labels[bundle] = label if label else bundle
    # Ensure all target apps have an entry
    for pkg_name in pkg_names:
        if pkg_name not in app_labels:
            app_labels[pkg_name] = pkg_name

    # Look up each target app's activity from the cached results
    app_info = {}  # (device_id, pkg_name) -> activity
    for device_id in device_ids:
        info_map = device_app_info.get(device_id, {})
        for pkg_name in pkg_names:
            key = (device_id, pkg_name)
            ability = info_map.get(pkg_name)
            display = app_labels.get(pkg_name, pkg_name)
            if ability:
                app_info[key] = ability
                print(f"  {display}: {ability}")
            else:
                print(f"  {display}: [未在 wukong appinfo 结果中找到]")

    # Filter out apps without activity
    valid_apps = {k: v for k, v in app_info.items()}
    if not valid_apps:
        print("[错误] 没有可测试的应用（均未找到启动入口）")
        report_progress("错误: 没有可测试的应用", 0)
        return 1

    # ── Phase 2: Check persistence ────────────────────────────────
    print("\n── 阶段 2: 检查持久化特性 ──")

    # Batch-fetch cache owners once per device
    device_owner_maps: dict[str, dict[str, str]] = {}
    for device_id in device_ids:
        report_progress(f"获取缓存用户信息: {device_id}", 8)
        owners = batch_get_cache_owners(device_id)
        device_owner_maps[device_id] = owners
        if owners:
            print(f"  设备 {device_id}: 获取到 {len(owners)} 个应用的用户信息")

    test_apps = {}  # (device_id, pkg_name) -> activity  (after filtering)
    checked_count = 0
    for (device_id, pkg_name), activity in valid_apps.items():
        checked_count += 1
        display = app_labels.get(pkg_name, pkg_name)
        has_persist = check_persistence_enabled(device_id, pkg_name)
        if has_persist:
            report_progress(f"检查持久化 ({checked_count}/{len(valid_apps)}): {display} 已启用", 10)
            print(f"  {display}: 已启用持久化 ✓")
            test_apps[(device_id, pkg_name)] = activity
        elif force_persist:
            report_progress(f"检查持久化 ({checked_count}/{len(valid_apps)}): {display} 强制启用中", 10)
            print(f"  {display}: 未启用持久化，尝试强制启用...")
            if force_enable_persistence(device_id, pkg_name, owner_map=device_owner_maps.get(device_id)):
                test_apps[(device_id, pkg_name)] = activity
                print(f"  {display}: 已强制启用持久化 ✓")
            else:
                print(f"  {display}: 强制启用持久化失败 ✗")
        else:
            print(f"  {display}: 未启用持久化，跳过 ✗")

    if not test_apps:
        print("[错误] 没有启用持久化特性的应用可供测试")
        report_progress("错误: 没有启用持久化特性的应用", 0)
        return 1

    # ── Phase 3: Run tests ────────────────────────────────────────
    all_results = []
    app_summaries = []
    total_tests = len(test_apps)

    # Count total sub-tests for accurate progress
    total_sub_tests = 0
    if serialize_count == 0:
        total_sub_tests = 1 + deserialize_count  # per app per iteration
    else:
        total_sub_tests = serialize_count * (1 + deserialize_count)  # per app per iteration
    total_app_iters = total_tests * (iter_count if not iter_duration else 1)  # approximate for duration-based
    completed_sub_tests = 0

    # Per-app state: keyed by (device_id, pkg_name)
    app_state = {}
    for key, activity in test_apps.items():
        device_id, pkg_name = key
        device_output = os.path.join(output_dir, device_id)
        os.makedirs(device_output, exist_ok=True)
        app_state[key] = {
            "device_output": device_output,
            "problem_counter": [1],
            "results": [],
            "iter_idx": 0,
        }

    # Duration-based or count-based outer loop
    test_start_time = datetime.now()
    test_end_time = test_start_time + iter_duration if iter_duration else None
    running = True
    round_idx = 0

    while running:
        round_idx += 1

        # Check if duration-based test is complete
        if iter_duration:
            if datetime.now() >= test_end_time:
                running = False
                break
        else:
            if round_idx > iter_count:
                running = False
                break

        print(f"\n══ 迭代 {round_idx} ══")

        # Iterate over each app in this round
        for key, activity in test_apps.items():
            device_id, pkg_name = key
            st = app_state[key]
            st["iter_idx"] += 1
            iter_idx = st["iter_idx"]
            device_output = st["device_output"]
            problem_counter = st["problem_counter"]

            display = app_labels.get(pkg_name, pkg_name)
            print(f"\n  ─ {display} (设备 {device_id}) 迭代 {iter_idx} ─")

            # If serialize_count is 0, do a necessary generate once then read tests
            if serialize_count == 0:
                current_count = count_snapshot_files(device_id, pkg_name)
                if current_count == 0:
                    _pct = _calc_progress(completed_sub_tests, total_app_iters * total_sub_tests, iter_duration, test_start_time, test_end_time)
                    _step = f"{display}: 生成快照缓存"
                    report_progress(_step, _pct)
                    print(f"    [必要序列化] 快照缓存不存在，生成中...")
                    r = run_generate_test(
                        device_id, pkg_name, activity,
                        serialize_count=0,
                        output_dir=device_output,
                        problem_counter=problem_counter,
                        progress_step=_step, progress_pct=_pct,
                    )
                    r["iteration"] = iter_idx
                    r["sub_test"] = "serialize_necessary"
                    st["results"].append(r)
                    completed_sub_tests += 1

                # Run deserialize (read) tests after generate
                for d in range(deserialize_count):
                    _pct = _calc_progress(completed_sub_tests, total_app_iters * total_sub_tests, iter_duration, test_start_time, test_end_time)
                    _step = f"{display}: 反序列化 {d+1}/{deserialize_count}"
                    report_progress(_step, _pct)
                    print(f"    [反序列化 {d+1}/{deserialize_count}]")
                    r = run_read_test(
                        device_id, pkg_name, activity,
                        deserialize_count=1,
                        output_dir=device_output,
                        problem_counter=problem_counter,
                        progress_step=_step, progress_pct=_pct,
                    )
                    r["iteration"] = iter_idx
                    r["sub_test"] = f"deserialize_{d+1}"
                    st["results"].append(r)
                    completed_sub_tests += 1
            else:
                # Interleave: each generate followed by its read tests
                for s in range(serialize_count):
                    _pct = _calc_progress(completed_sub_tests, total_app_iters * total_sub_tests, iter_duration, test_start_time, test_end_time)
                    _step = f"{display}: 序列化 {s+1}/{serialize_count}"
                    report_progress(_step, _pct)
                    print(f"    [序列化 {s+1}/{serialize_count}]")
                    r = run_generate_test(
                        device_id, pkg_name, activity,
                        serialize_count=1,
                        output_dir=device_output,
                        problem_counter=problem_counter,
                        progress_step=_step, progress_pct=_pct,
                    )
                    r["iteration"] = iter_idx
                    r["sub_test"] = f"serialize_{s+1}"
                    st["results"].append(r)
                    completed_sub_tests += 1

                    # Read tests after each generate
                    for d in range(deserialize_count):
                        _pct = _calc_progress(completed_sub_tests, total_app_iters * total_sub_tests, iter_duration, test_start_time, test_end_time)
                        _step = f"{display}: 反序列化 {d+1}/{deserialize_count}"
                        report_progress(_step, _pct)
                        print(f"      [反序列化 {d+1}/{deserialize_count}]")
                        r = run_read_test(
                            device_id, pkg_name, activity,
                            deserialize_count=1,
                            output_dir=device_output,
                            problem_counter=problem_counter,
                            progress_step=_step, progress_pct=_pct,
                        )
                        r["iteration"] = iter_idx
                        r["sub_test"] = f"serialize_{s+1}.deserialize_{d+1}"
                        st["results"].append(r)
                        completed_sub_tests += 1

    # ── Per-app summaries ──────────────────────────────────────────
    report_progress("汇总测试结果...", 96)
    for key, activity in test_apps.items():
        device_id, pkg_name = key
        st = app_state[key]
        app_results = st["results"]
        device_output = st["device_output"]
        iter_idx = st["iter_idx"]

        all_results.extend(app_results)

        gen_results = [r for r in app_results if r["type"] == "generate"]
        read_results = [r for r in app_results if r["type"] == "read"]
        gen_crashes = sum(1 for r in gen_results if r.get("crashed"))
        read_crashes = sum(1 for r in read_results if r.get("crashed"))
        gen_snapshot_ok = sum(1 for r in gen_results if r.get("snapshot_generated"))

        display = app_labels.get(pkg_name, pkg_name)
        print(f"\n── {display} 测试结果 ──")
        print(f"  生成测试: {len(gen_results)} 次, 快照生成成功 {gen_snapshot_ok} 次, 异常 {gen_crashes} 次")
        print(f"  读取测试: {len(read_results)} 次, 异常 {read_crashes} 次")

        # Write per-app summary
        summary_path = os.path.join(device_output, f"{pkg_name}_summary.json")
        summary = {
            "package_name": pkg_name,
            "device_id": device_id,
            "activity": activity,
            "iterations": iter_idx,
            "serialize_count": serialize_count,
            "deserialize_count": deserialize_count,
            "generate_tests": len(gen_results),
            "generate_snapshot_ok": gen_snapshot_ok,
            "generate_crashes": gen_crashes,
            "read_tests": len(read_results),
            "read_crashes": read_crashes,
            "results": app_results,
        }
        with open(summary_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        app_summaries.append(summary)

    # ── Final summary ────────────────────────────────────────────
    total_gen = sum(1 for r in all_results if r["type"] == "generate")
    total_read = sum(1 for r in all_results if r["type"] == "read")
    total_crashes = sum(1 for r in all_results if r.get("crashed"))
    total_snapshot_ok = sum(1 for r in all_results if r.get("snapshot_generated"))

    # Build params summary for markdown report
    params_summary = {
        "设备": ", ".join(device_ids),
        "应用": ", ".join(pkg_names),
        "迭代次数": iterations_str,
        "序列化次数": serialize_count,
        "反序列化次数": deserialize_count,
        "强制启用持久化": "是" if force_persist else "否",
    }
    if iter_duration:
        params_summary["测试时长"] = str(iter_duration)

    report_progress("生成测试报告...", 98)
    md_path = write_summary_md(output_dir, params_summary, test_apps, all_results, app_summaries)

    print("\n=== 测试完成 ===")
    print(f"生成测试: {total_gen} 次, 快照生成成功 {total_snapshot_ok} 次")
    print(f"读取测试: {total_read} 次")
    print(f"异常退出: {total_crashes} 次")
    print(f"结果已保存至: {output_dir}")
    print(f"测试报告: {md_path}")

    if total_crashes > 0:
        report_progress(f"测试完成: 发现 {total_crashes} 次异常退出", 100)
        return 1
    else:
        report_progress("测试完成: 全部通过", 100)
        return 0


def main(params: dict):
    """Synchronous entry point wrapper."""
    return asyncio.run(main_async(params))


if __name__ == "__main__":
    # FoxBox entry: parse FOXBOX_TASK_PARAMS or command-line argument
    if len(sys.argv) > 1:
        try:
            params = json.loads(sys.argv[1])
        except json.JSONDecodeError:
            print(f"无法解析参数 JSON: {sys.argv[1]}")
            sys.exit(1)
    elif os.environ.get("FOXBOX_TASK_PARAMS"):
        try:
            params = json.loads(os.environ["FOXBOX_TASK_PARAMS"])
        except json.JSONDecodeError:
            params = {}
    else:
        # Demo / standalone mode
        params = {
            "device_id": '["default-device"]',
            "pkg_name": '["com.example.app"]',
            "iterations": "10",
            "serialize_count": 1,
            "deserialize_count": 1,
            "force_persist": False,
        }

    exit_code = main(params)
    sys.exit(exit_code)
