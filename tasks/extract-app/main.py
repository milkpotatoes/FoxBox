#!/usr/bin/env python3
"""提取安装包 - Python 入口脚本 (FoxBox API 集成)

从 HarmonyOS 设备中提取指定应用的安装包文件 (hap/hsp)。
执行流程:
  1. bm dump -n <pkg_name>  → 获取应用信息 JSON
  2. 提取 JSON 中所有 hapPath 并去重
  3. hdc file recv 拉取到本地
  4. 保存到 <pkg_name>_v<versionName>_<versionCode>/ 文件夹
  5. 写入基础应用信息 JSON
  6. 计算 SHA256 校验并保存

参数说明:
  device_id: JSON 数组字符串，如 '["device001"]'（由 FoxBox 设备选择器自动填充）
  pkg_name:  JSON 数组字符串，如 '["com.example.app"]'（由 FoxBox 应用选择器自动填充）
"""

import sys
import json
import os
import subprocess
import hashlib

from datetime import datetime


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


def register_actions(actions: list):
    api_post(f"/api/task/{TASK_ID}/actions", {"actions": actions})


# ── HDC helpers ──────────────────────────────────────────────────

# Resolve hdc binary: prefer FOXBOX_HDC_PATH env var, then PATH lookup
_HDC_BIN = os.environ.get("FOXBOX_HDC_PATH", "hdc")

def run_hdc(device_id: str, args: list[str]) -> tuple[int, str, str]:
    """Run an hdc command and return (returncode, stdout, stderr)."""
    full_args = [_HDC_BIN, "-t", device_id] + args
    try:
        result = subprocess.run(
            full_args,
            capture_output=True,
            text=True,
            timeout=120,
        )
        return result.returncode, result.stdout, result.stderr
    except FileNotFoundError:
        return -1, "", "hdc 命令未找到，请确认 hdc 已安装并在 PATH 中"
    except subprocess.TimeoutExpired:
        return -1, "", "hdc 命令超时"


def run_hdc_file_recv(device_id: str, remote_path: str, local_path: str) -> tuple[int, str, str]:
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


# ── bm dump output parsing ────────────────────────────────────────

def parse_bm_dump_output(raw: str) -> dict | None:
    """Parse bm dump -n output.

    bm dump -n <pkg> produces:
        <bundleName>:\n{ JSON object }

    The output is clean JSON after a header line. We find the first line
    starting with '{' and parse the remainder as JSON.
    """
    text = raw.strip()
    if not text:
        return None

    # 1) Try direct JSON parse (in case there's no header line)
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
        elif isinstance(data, list):
            # A list of objects — merge into one dict if possible
            if data and isinstance(data[0], dict):
                merged = {}
                for item in data:
                    if isinstance(item, dict):
                        merged.update(item)
                return merged if merged else None
            return None
    except json.JSONDecodeError:
        pass

    # 2) Find the first line starting with '{' and parse from there
    lines = text.splitlines()
    for i, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith('{'):
            json_text = '\n'.join(lines[i:])
            try:
                data = json.loads(json_text)
                if isinstance(data, dict):
                    return data
                elif isinstance(data, list) and data and isinstance(data[0], dict):
                    merged = {}
                    for item in data:
                        if isinstance(item, dict):
                            merged.update(item)
                    return merged if merged else None
            except json.JSONDecodeError:
                pass
            break

    # 3) Fallback: find first '{' character anywhere and extract JSON block
    start_idx = text.find('{')
    if start_idx != -1:
        depth = 0
        in_string = False
        escape = False
        for i in range(start_idx, len(text)):
            ch = text[i]
            if escape:
                escape = False
                continue
            if ch == '\\' and in_string:
                escape = True
                continue
            if ch == '"' and not escape:
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    candidate = text[start_idx:i + 1]
                    try:
                        data = json.loads(candidate)
                        if isinstance(data, dict):
                            return data
                    except json.JSONDecodeError:
                        pass
                    break

    return None


# ── JSON extraction ──────────────────────────────────────────────

def extract_hap_paths(bm_dump_json: dict) -> list[str]:
    """Extract all hapPath values from bm dump output, deduplicated.
    
    Only hapPath points to actual installable files (.hap/.hsp).
    codePath is a directory and should not be included.
    """
    PATH_KEYS = {"hapPath"}
    paths: list[str] = []

    def _walk(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if key in PATH_KEYS and isinstance(value, str) and value.strip():
                    paths.append(value.strip())
                else:
                    _walk(value)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    _walk(bm_dump_json)

    # Deduplicate while preserving order
    seen = set()
    unique = []
    for p in paths:
        if p not in seen:
            seen.add(p)
            unique.append(p)
    return unique


def extract_app_info(bm_dump_json: dict) -> dict:
    """Extract basic app info from bm dump output: bundleName, versionName, versionCode."""
    info = {
        "bundleName": "",
        "versionName": "",
        "versionCode": 0,
    }

    def _walk(obj):
        if isinstance(obj, dict):
            # Only fill empty fields
            if not info["bundleName"] and "bundleName" in obj:
                v = obj["bundleName"]
                if isinstance(v, str):
                    info["bundleName"] = v
            if not info["versionName"] and "versionName" in obj:
                v = obj["versionName"]
                if isinstance(v, str):
                    info["versionName"] = v
            if info["versionCode"] == 0 and "versionCode" in obj:
                v = obj["versionCode"]
                if isinstance(v, (int, float)):
                    info["versionCode"] = int(v)
                elif isinstance(v, str) and v.isdigit():
                    info["versionCode"] = int(v)
            # Recurse
            for value in obj.values():
                _walk(value)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    _walk(bm_dump_json)
    return info


# ── SHA256 ───────────────────────────────────────────────────────

def sha256_file(filepath: str) -> str:
    """Compute SHA-256 hash of a file."""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# ── Param parsing helpers ────────────────────────────────────────

def parse_json_array(value: str) -> list[str]:
    """Parse a JSON array string. Falls back to treating the raw string as a single item."""
    if not value:
        return []
    try:
        arr = json.loads(value)
        if isinstance(arr, list):
            return [str(x) for x in arr if x]
        return [str(arr)]
    except (json.JSONDecodeError, TypeError):
        # Not JSON — treat as comma-separated or single value
        if "," in value:
            return [v.strip() for v in value.split(",") if v.strip()]
        return [value.strip()] if value.strip() else []


# ── Main ─────────────────────────────────────────────────────────

def main(params: dict) -> int:
    # device_id and pkg_name come as JSON arrays from FoxBox selectors
    device_ids = parse_json_array(str(params.get("device_id", "")))
    pkg_names = parse_json_array(str(params.get("pkg_name", "")))
    output_dir = params.get("output_dir", "")

    print("=== 提取安装包 ===")
    print(f"设备:       {', '.join(device_ids) or '(未选择)'}")
    print(f"应用:       {', '.join(pkg_names) or '(未选择)'}")
    print(f"输出目录:   {output_dir or '(当前目录)'}")

    if not device_ids:
        print("[错误] 未选择设备，请在设备列表中选择", file=sys.stderr)
        report_progress("错误: 未选择设备", 0)
        return 1

    if not pkg_names:
        print("[错误] 未选择应用，请在应用列表中选择", file=sys.stderr)
        report_progress("错误: 未选择应用", 0)
        return 1

    # Use the first selected device
    device_id = device_ids[0]

    overall_success = 0
    overall_failed = 0

    total_pkgs = len(pkg_names)
    # Track highest reported progress to prevent regressions
    max_reported_pct = 0

    for pkg_idx, pkg_name in enumerate(pkg_names):
        # Each package gets an equal slice of the overall 0-100 range
        pkg_start_pct = int(pkg_idx / total_pkgs * 100)
        pkg_end_pct = int((pkg_idx + 1) / total_pkgs * 100)

        if total_pkgs > 1:
            print(f"\n{'='*50}")
            print(f"  应用 [{pkg_idx + 1}/{total_pkgs}]: {pkg_name}")
            print(f"{'='*50}")

        # ── Step 1: 获取应用信息 ──
        pct = max(pkg_start_pct + 5, max_reported_pct)
        max_reported_pct = pct
        report_progress(f"正在获取 {pkg_name} 信息…", pct)
        print(f"\n--- 获取应用信息: {pkg_name} ---")

        rc, stdout, stderr = run_hdc(device_id, ["shell", "bm", "dump", "-n", pkg_name])
        if rc != 0 and not stdout.strip():
            print(f"[错误] bm dump 失败: {stderr.strip()}", file=sys.stderr)
            overall_failed += 1
            continue

        raw = stdout.strip()
        if not raw:
            print(f"[错误] bm dump 无输出: {pkg_name}", file=sys.stderr)
            overall_failed += 1
            continue

        # Parse bm dump output (may be JSON, JSON with headers, or key-value text)
        # bm dump -n output is more stable than bm dump -a -n
        bm_data = parse_bm_dump_output(raw)
        if bm_data is None:
            print(f"[错误] 无法解析 bm dump 输出: {pkg_name}", file=sys.stderr)
            # Print more context for debugging (up to 500 chars)
            print(f"  原始输出前 500 字符: {raw[:500]}", file=sys.stderr)
            # Count non-empty lines for diagnostic
            non_empty = [l for l in raw.splitlines() if l.strip()]
            print(f"  非空行数: {len(non_empty)}", file=sys.stderr)
            overall_failed += 1
            continue

        # ── Step 2: 提取应用信息和 hapPath ──
        pct = max(pkg_start_pct + 15, max_reported_pct)
        max_reported_pct = pct
        report_progress(f"解析 {pkg_name}…", pct)
        app_info = extract_app_info(bm_data)
        hap_paths = extract_hap_paths(bm_data)

        bundle_name = app_info["bundleName"] or pkg_name
        version_name = app_info["versionName"] or "unknown"
        version_code = app_info["versionCode"] or 0

        print(f"  包名:       {bundle_name}")
        print(f"  版本名:     {version_name}")
        print(f"  版本号:     {version_code}")
        print(f"  安装包路径: {len(hap_paths)} 个")
        for i, p in enumerate(hap_paths):
            print(f"    [{i+1}] {p}")

        if not hap_paths:
            print(f"[错误] 未找到安装包路径: {pkg_name}", file=sys.stderr)
            overall_failed += 1
            continue

        # ── Step 3: 创建输出目录 ──
        safe_pkg = bundle_name.replace("/", "_").replace("\\", "_")
        safe_ver = version_name.replace("/", "_").replace("\\", "_")
        folder_name = f"{safe_pkg}_v{safe_ver}_{version_code}"

        if output_dir:
            base_dir = output_dir
        else:
            base_dir = os.getcwd()
        out_dir = os.path.join(base_dir, folder_name)

        os.makedirs(out_dir, exist_ok=True)
        print(f"\n输出目录: {out_dir}")

        # ── Step 4: 拉取安装包文件 ──
        # Download occupies 20%-90% of the package's slice
        download_start_pct = pkg_start_pct + int((pkg_end_pct - pkg_start_pct) * 0.20)
        download_end_pct = pkg_start_pct + int((pkg_end_pct - pkg_start_pct) * 0.90)
        total = len(hap_paths)
        downloaded = []
        failed = []

        for i, remote_path in enumerate(hap_paths):
            pct = max(download_start_pct + int((i / total) * (download_end_pct - download_start_pct)), max_reported_pct)
            max_reported_pct = pct
            filename = os.path.basename(remote_path)
            local_path = os.path.join(out_dir, filename)

            report_progress(f"拉取 {filename} ({i+1}/{total})…", pct)
            print(f"\n--- 拉取 [{i+1}/{total}]: {remote_path} ---")

            rc, recv_stdout, recv_stderr = run_hdc_file_recv(device_id, remote_path, local_path)
            if rc == 0 and os.path.isfile(local_path) and os.path.getsize(local_path) > 0:
                file_size = os.path.getsize(local_path)
                print(f"  ✓ 已拉取: {filename} ({file_size} bytes)")
                downloaded.append(local_path)
            else:
                err_msg = recv_stderr.strip() if recv_stderr.strip() else "未知错误"
                print(f"  ✗ 拉取失败: {err_msg}", file=sys.stderr)
                failed.append((remote_path, err_msg))

        # ── Step 5: 计算校验和 ──
        pct = max(pkg_start_pct + int((pkg_end_pct - pkg_start_pct) * 0.92), max_reported_pct)
        max_reported_pct = pct
        report_progress(f"计算 {pkg_name} 校验和…", pct)
        checksums = {}
        if downloaded:
            print(f"\n--- 计算校验和 ---")
            for local_path in downloaded:
                filename = os.path.basename(local_path)
                sha256 = sha256_file(local_path)
                checksums[filename] = sha256
                print(f"  {filename}: {sha256}")

        # ── Step 6: 保存应用信息 ──
        pct = max(pkg_start_pct + int((pkg_end_pct - pkg_start_pct) * 0.96), max_reported_pct)
        max_reported_pct = pct
        report_progress(f"保存 {pkg_name} 信息…", pct)

        app_info_file = {
            "bundleName": bundle_name,
            "versionName": version_name,
            "versionCode": version_code,
            "extractedAt": datetime.now().isoformat(),
            "deviceId": device_id,
            "hapPaths": hap_paths,
            "checksums": checksums,
        }

        info_path = os.path.join(out_dir, "app_info.json")
        with open(info_path, "w", encoding="utf-8") as f:
            json.dump(app_info_file, f, ensure_ascii=False, indent=2)
        print(f"\n应用信息已保存: {info_path}")

        # ── Step 7: 保存校验和文件 ──
        if checksums:
            checksum_path = os.path.join(out_dir, "SHA256SUMS")
            with open(checksum_path, "w", encoding="utf-8") as f:
                for filename, sha in checksums.items():
                    f.write(f"{sha}  {filename}\n")
            print(f"校验和已保存: {checksum_path}")

        # Set output dir for this app
        set_output(out_dir)

        if failed:
            overall_failed += len(failed)
            print(f"\n⚠ {bundle_name}: {len(downloaded)}/{total} 个文件拉取成功")
        else:
            overall_success += total
            print(f"\n✓ {bundle_name}: {total} 个安装包已提取到 {out_dir}")

    # ── Register actions ──
    register_actions([
        {"id": "open_dir", "label": "打开目录", "icon": "folder_open"},
    ])

    # ── Final status ──
    if overall_failed > 0 and overall_success == 0:
        report_progress("提取失败", 100)
        return 1
    elif overall_failed > 0:
        report_progress(f"完成（部分失败）", 100)
        return 0
    else:
        report_progress("提取完成", 100)
        return 0


if __name__ == "__main__":
    # 参数优先级: FOXBOX_TASK_PARAMS 环境变量 > 命令行 JSON > 默认值
    if os.environ.get("FOXBOX_TASK_PARAMS"):
        try:
            p = json.loads(os.environ["FOXBOX_TASK_PARAMS"])
        except json.JSONDecodeError:
            p = {}
    elif len(sys.argv) > 1:
        try:
            p = json.loads(sys.argv[1])
        except json.JSONDecodeError:
            p = {}
    else:
        p = {"device_id": "", "pkg_name": "", "output_dir": ""}

    sys.exit(main(p))
