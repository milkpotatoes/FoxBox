use std::collections::HashMap;
use std::io::{Read, Write};
use std::sync::{Arc, Mutex};

mod api_server;
mod embedded;
mod settings;

use portable_pty::{native_pty_system, CommandBuilder, PtySize};
use tauri::{Emitter, Manager};

use base64::Engine;
use rusqlite::Connection;

#[derive(Debug, serde::Serialize, serde::Deserialize, Clone)]
pub struct DeviceInfo {
    pub id: String,
    pub name: String,
    pub model: Option<String>,
    pub state: String,
}

#[derive(Debug, serde::Serialize, serde::Deserialize, Clone)]
pub struct AppInfo {
    pub bundle_name: String,
    pub app_name: String,
    pub version: String,
    pub is_system: bool,
    pub is_launchable: bool,
    pub module_name: String,
    #[serde(default)]
    pub icon_url: String,
}

/// App version embedded at compile time, used to decide whether to redeploy tools.
const APP_VERSION: &str = env!("CARGO_PKG_VERSION");

/// Platform-specific subdirectory name under `bin/`.
/// "linux" on Linux, "windows" on Windows.
#[cfg(target_os = "linux")]
const BIN_PLATFORM: &str = "linux";
#[cfg(target_os = "windows")]
const BIN_PLATFORM: &str = "windows";
#[cfg(not(any(target_os = "linux", target_os = "windows")))]
const BIN_PLATFORM: &str = "unknown";

/// The hdc binary name (with platform-appropriate suffix).
#[cfg(target_os = "windows")]
const HDC_BINARY: &str = "hdc.exe";
#[cfg(not(target_os = "windows"))]
const HDC_BINARY: &str = "hdc";

/// Resolve the hdc binary path: prefer the deployed copy, then bundled, then PATH.
fn resolve_hdc() -> Option<String> {
    // 1. Deployed tools directory (app_data_dir/tools/bin/<platform>/hdc)
    if let Some(data_dir) = dirs::data_dir() {
        let deployed = data_dir.join("com.milkp.foxbox").join("tools").join("bin").join(BIN_PLATFORM).join(HDC_BINARY);
        if deployed.is_file() {
            return Some(deployed.to_string_lossy().to_string());
        }
    }
    // 2. Walk up from the executable to find bin/<platform>/hdc
    if let Ok(exe) = std::env::current_exe() {
        if let Some(mut dir) = exe.parent() {
            loop {
                let candidate = dir.join("bin").join(BIN_PLATFORM).join(HDC_BINARY);
                if candidate.is_file() {
                    return Some(candidate.to_string_lossy().to_string());
                }
                match dir.parent() {
                    Some(parent) => dir = parent,
                    None => break,
                }
            }
        }
    }
    // 3. Fall back to PATH lookup
    which::which("hdc").ok().map(|p| p.to_string_lossy().to_string())
}

/// Build a `Command` for hdc with platform-appropriate library path setup.
/// On Linux, sets `LD_LIBRARY_PATH` so that `libusb_shared.so` (bundled
/// alongside hdc) can be found at runtime.
fn hdc_command(args: &[&str]) -> std::process::Command {
    let hdc_path = resolve_hdc().unwrap_or_else(|| "hdc".to_string());
    let mut cmd = std::process::Command::new(&hdc_path);
    cmd.args(args);
    #[cfg(windows)]
    {
        // Prevent a console window from flashing on screen
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    #[cfg(unix)]
    {
        // If hdc lives in a directory that also contains libusb_shared.so,
        // add that directory to LD_LIBRARY_PATH so the dynamic linker finds it.
        if let Some(dir) = std::path::Path::new(&hdc_path).parent() {
            if dir.join("libusb_shared.so").is_file() {
                let existing = std::env::var("LD_LIBRARY_PATH").unwrap_or_default();
                let new_ld = if existing.is_empty() {
                    dir.to_string_lossy().to_string()
                } else {
                    format!("{}:{}", dir.to_string_lossy(), existing)
                };
                cmd.env("LD_LIBRARY_PATH", new_ld);
            }
        }
    }
    cmd
}

/// Run an hdc command in a background thread and return its stdout.
/// This avoids blocking the main thread.
/// If the command fails but still produced stdout, return the stdout
/// (hdc often returns non-zero exit codes with valid output).
/// If no stdout at all, return the stderr as an error.
async fn run_hdc(args: Vec<String>) -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let arg_refs: Vec<&str> = args.iter().map(|s| s.as_str()).collect();
        let output = hdc_command(&arg_refs)
            .output()
            .map_err(|e| format!("Failed to run hdc: {e}"))?;
        let stdout = String::from_utf8_lossy(&output.stdout).to_string();
        let stderr = String::from_utf8_lossy(&output.stderr).to_string();
        if !stdout.trim().is_empty() {
            // hdc often returns non-zero with valid output
            Ok(stdout)
        } else if !output.status.success() {
            Err(format!("hdc command failed: {stderr}"))
        } else {
            Ok(stdout)
        }
    })
    .await
    .map_err(|e| format!("Task join error: {e}"))?
}

/// Query a single `param get` value from a device via hdc shell.
async fn hdc_param_get(device_id: &str, param: &str) -> Option<String> {
    let result = run_hdc(vec![
        "-t".into(), device_id.into(),
        "shell".into(),
        "param".into(), "get".into(), param.into(),
    ]).await.ok();
    result.and_then(|s| {
        let v = s.trim().to_string();
        if v.is_empty() || v.starts_with("Error") || v.starts_with("Get parameter") || v == "null" || v == "default" { None } else { Some(v) }
    })
}

#[tauri::command]
async fn list_devices() -> Result<Vec<DeviceInfo>, String> {
    let stdout = run_hdc(vec!["list".into(), "targets".into()]).await?;

    if stdout.trim().is_empty() {
        return Ok(vec![]);
    }

    // Collect device IDs first
    let mut device_entries: Vec<(String, String)> = Vec::new();
    for line in stdout.lines() {
        let line = line.trim();
        if line.is_empty() || line.contains("[Empty]") {
            continue;
        }
        let parts: Vec<&str> = line.splitn(2, '\t').collect();
        let id = parts[0].to_string();
        let state = parts.get(1).map(|s| s.trim().to_string()).unwrap_or_else(|| "online".to_string());
        device_entries.push((id, state));
    }

    // Query device info in parallel for all online devices
    let mut devices = Vec::new();
    let mut join_set = tokio::task::JoinSet::new();

    for (id, state) in device_entries {
        join_set.spawn(async move {
            let (product_name, factory_name, build_product, hardware, market_name, device_type) = if state == "online" {
                // Query params concurrently for model fallback chain
                let name_fut = hdc_param_get(&id, "const.product.name");
                let factory_fut = hdc_param_get(&id, "persist.ril.factory_ca_product_name");
                let build_fut = hdc_param_get(&id, "const.build.product");
                let hw_fut = hdc_param_get(&id, "ohos.boot.hardware");
                let market_fut = hdc_param_get(&id, "const.product.marketname");
                let type_fut = hdc_param_get(&id, "const.product.devicetype");
                let (name, factory, build, hw, market, dtype) = tokio::join!(name_fut, factory_fut, build_fut, hw_fut, market_fut, type_fut);
                (name, factory, build, hw, market, dtype)
            } else {
                (None, None, None, None, None, None)
            };

            // Prefer product_name as the display name, fall back to hardware, then generic
            let name = product_name
                .or(hardware.clone())
                .unwrap_or_else(|| format!("Device {id}"));

            // Model fallback: factory_ca_product_name > marketname > build.product (skip "default") > hardware > devicetype
            let model = factory_name
                .or(market_name)
                .or(build_product.filter(|s| s != "default"))
                .or(hardware)
                .or(device_type);

            DeviceInfo {
                id,
                name,
                model,
                state,
            }
        });
    }

    while let Some(result) = join_set.join_next().await {
        if let Ok(device) = result {
            devices.push(device);
        }
    }

    Ok(devices)
}

#[tauri::command]
async fn get_device_info(device_id: String) -> Result<DeviceInfo, String> {
    let devices = list_devices().await?;
    devices
        .into_iter()
        .find(|d| d.id == device_id)
        .ok_or_else(|| format!("Device not found: {device_id}"))
}

/// Parse `bm dump -a -l` JSON output into a list of (bundle_name, label) tuples.
/// Output format:
///   [
///     { "bundleName": "com.ohos.camera", "label": "相机" },
///     { "bundleName": "com.ohos.settings", "label": "设置" },
///     ...
///   ]
fn parse_bm_dump_output(stdout: &str) -> Vec<(String, String)> {
    // Try JSON array format
    if let Ok(arr) = serde_json::from_str::<Vec<serde_json::Value>>(stdout) {
        let mut result = Vec::new();
        for item in &arr {
            if let Some(obj) = item.as_object() {
                let bundle = obj.get("bundleName")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                let label = obj.get("label")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                if !bundle.is_empty() {
                    result.push((bundle, label));
                }
            }
        }
        return result;
    }

    // Fallback: parse plain bundle name list (bm dump -a without -l)
    let mut result = Vec::new();
    for line in stdout.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with("ID:") || line.contains("exit main") {
            continue;
        }
        result.push((line.to_string(), String::new()));
    }
    result
}

/// Parse `wukong appinfo` output into a map of bundle_name -> ability_names.
/// Output format:
///   BundleName:  com.ohos.camera
///   AbilityName:  com.ohos.camera.MainAbility
///   BundleName:  com.ohos.settings
///   AbilityName:  com.ohos.settings.MainAbility
fn parse_wukong_appinfo(stdout: &str) -> HashMap<String, Vec<String>> {
    let mut map: HashMap<String, Vec<String>> = HashMap::new();
    let mut current_bundle = String::new();

    for line in stdout.lines() {
        let line = line.trim();
        if line.is_empty() || line.contains("exit main") {
            continue;
        }
        if let Some(value) = line.strip_prefix("BundleName:") {
            current_bundle = value.trim().to_string();
        } else if let Some(value) = line.strip_prefix("AbilityName:") {
            let ability = value.trim().to_string();
            if !current_bundle.is_empty() && !ability.is_empty() {
                map.entry(current_bundle.clone()).or_default().push(ability);
            }
        }
    }
    map
}

/// Run a raw hdc shell command and return its stdout. Used for debugging.
#[tauri::command]
async fn run_hdc_shell(device_id: String, command: String) -> Result<String, String> {
    // Split the command into args
    let args: Vec<String> = command.split_whitespace().map(|s| s.to_string()).collect();
    let mut full_args = vec!["-t".into(), device_id, "shell".into()];
    full_args.extend(args);
    run_hdc(full_args).await
}

/// List all apps on a device. Runs `bm dump -a -l` and `wukong appinfo`
/// concurrently to return the app list quickly. `is_system` defaults to `false`
/// and is populated in the background via `bm dump -n` for each bundle.
#[tauri::command]
async fn list_apps(app: tauri::AppHandle, device_id: String) -> Result<Vec<AppInfo>, String> {
    // Run both commands concurrently
    let bm_all_fut = run_hdc(vec![
        "-t".into(), device_id.clone(),
        "shell".into(),
        "bm".into(), "dump".into(), "-a".into(), "-l".into(),
    ]);
    let wukong_fut = run_hdc(vec![
        "-t".into(), device_id.clone(),
        "shell".into(),
        "wukong".into(), "appinfo".into(),
    ]);

    let (bm_all_result, wukong_result) = tokio::join!(bm_all_fut, wukong_fut);

    let bm_stdout = bm_all_result.map_err(|e| format!("bm dump -a -l: {e}"))?;
    let bundle_labels = parse_bm_dump_output(&bm_stdout);

    if bundle_labels.is_empty() {
        return Ok(vec![]);
    }

    // Parse launchable apps from wukong appinfo
    let launchable_map = match wukong_result {
        Ok(wukong_out) if !wukong_out.trim().is_empty() => {
            parse_wukong_appinfo(&wukong_out)
        }
        _ => HashMap::new(),
    };

    // Build AppInfo list with is_system = false (will be populated in background)
    let mut apps = Vec::new();
    let mut bundle_names = Vec::new();
    for (bundle, label) in bundle_labels {
        let abilities = launchable_map.get(&bundle);
        let is_launchable = abilities.is_some();
        let main_ability = abilities
            .and_then(|v| v.first())
            .cloned()
            .unwrap_or_default();

        let app_name = if label.is_empty() {
            bundle
                .split('.')
                .last()
                .unwrap_or(&bundle)
                .to_string()
        } else {
            label
        };

        bundle_names.push(bundle.clone());

        apps.push(AppInfo {
            bundle_name: bundle,
            app_name,
            version: String::new(),
            is_system: false,
            is_launchable,
            module_name: main_ability,
            icon_url: String::new(),
        });
    }

    // Spawn background task to load is_system for each bundle concurrently
    let did = device_id.clone();
    tauri::async_runtime::spawn(async move {
        load_system_info(app, &did, &bundle_names).await;
    });

    Ok(apps)
}

/// Launch an app on the device using `aa start -a <ability> -b <bundle_name>`.
#[tauri::command]
async fn launch_app(device_id: String, bundle_name: String, ability_name: String) -> Result<String, String> {
    let stdout = run_hdc(vec![
        "-t".into(), device_id,
        "shell".into(),
        "aa".into(), "start".into(),
        "-a".into(), ability_name,
        "-b".into(), bundle_name,
    ]).await?;
    Ok(stdout.trim().to_string())
}

/// Uninstall an app from the device using `hdc uninstall <bundle_name>`.
#[tauri::command]
async fn uninstall_app(device_id: String, bundle_name: String) -> Result<String, String> {
    let stdout = run_hdc(vec![
        "-t".into(), device_id,
        "uninstall".into(), bundle_name,
    ]).await?;
    Ok(stdout.trim().to_string())
}

/// Background task: concurrently query `bm dump -n <bundle>` for up to 8 bundles
/// at a time, extract `isSystemApp` from the JSON output, and emit
/// `app-system-info` events so the frontend can update each app's `is_system`.
async fn load_system_info(
    app: tauri::AppHandle,
    device_id: &str,
    bundle_names: &[String],
) {
    use tokio::sync::Semaphore;
    use std::sync::Arc;

    let semaphore = Arc::new(Semaphore::new(8));
    let mut join_set = tokio::task::JoinSet::new();

    for bundle in bundle_names {
        let permit = semaphore.clone().acquire_owned().await.unwrap();
        let device_id = device_id.to_string();
        let bundle = bundle.clone();
        let app = app.clone();

        join_set.spawn(async move {
            let _permit = permit; // held until task completes, limits concurrency

            let result = run_hdc(vec![
                "-t".into(), device_id,
                "shell".into(),
                "bm".into(), "dump".into(), "-n".into(), bundle.clone(),
            ]).await;

            let is_system = match result {
                Ok(stdout) => {
                    // Look for "isSystemApp": true/false in the JSON output
                    stdout.contains("\"isSystemApp\": true")
                }
                Err(_) => false,
            };

            let _ = app.emit("app-system-info", serde_json::json!({
                "bundle_name": bundle,
                "is_system": is_system,
            }));
        });
    }

    // Wait for all tasks to complete
    while join_set.join_next().await.is_some() {}
}

/// Read /proc/<pid>/comm — returns the process image name (executable basename).
#[cfg(unix)]
fn read_proc_comm(pid: i32) -> Option<String> {
    let path = format!("/proc/{pid}/comm");
    let content = std::fs::read_to_string(&path).ok()?;
    Some(content.trim().to_string())
}

/// A single PTY instance
struct PtyInstance {
    writer: Option<Box<dyn Write + Send>>,
    pty: Option<Box<dyn portable_pty::MasterPty + Send>>,
}

/// Map of PTY instances keyed by unique ID
struct PtyMap(HashMap<u32, PtyInstance>);

/// SQLite-backed icon cache. Stores icon image blobs fetched from Huawei AppGallery API.
struct IconCache {
    conn: Connection,
}

/// Result of fetching icon info from the AppGallery API.
struct ApiIconInfo {
    icon_url: String,
    app_name: String,
}

impl IconCache {
    fn new(db_path: &std::path::Path) -> Result<Self, String> {
        let conn = Connection::open(db_path)
            .map_err(|e| format!("Failed to open icon cache DB: {e}"))?;
        conn.execute_batch(
            "CREATE TABLE IF NOT EXISTS icons (
                bundle_name TEXT PRIMARY KEY,
                icon_blob BLOB,
                icon_mime TEXT NOT NULL DEFAULT '',
                app_name TEXT NOT NULL DEFAULT '',
                updated_at INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS blacklist (
                bundle_name TEXT PRIMARY KEY,
                reason TEXT NOT NULL DEFAULT ''
            );"
        ).map_err(|e| format!("Failed to create tables: {e}"))?;
        Ok(Self { conn })
    }

    /// Merge rows from a bundled seed database into this cache.
    /// Only inserts rows that don't already exist (INSERT OR IGNORE),
    /// preserving user-fetched data and negative cache entries.
    fn merge_from(&self, seed_path: &std::path::Path) -> Result<(), String> {
        if !seed_path.is_file() {
            return Ok(());
        }
        let seed_conn = Connection::open(seed_path)
            .map_err(|e| format!("Failed to open seed DB: {e}"))?;
        let mut stmt = seed_conn
            .prepare("SELECT bundle_name, icon_blob, icon_mime, app_name, updated_at FROM icons")
            .map_err(|e| format!("Failed to query seed DB: {e}"))?;
        let rows: Vec<(String, Option<Vec<u8>>, String, String, i64)> = stmt
            .query_map([], |row| {
                Ok((
                    row.get(0)?,
                    row.get(1)?,
                    row.get(2)?,
                    row.get(3)?,
                    row.get(4)?,
                ))
            })
            .map_err(|e| format!("Failed to read seed DB: {e}"))?
            .filter_map(|r| r.ok())
            .collect();

        let tx = self.conn.unchecked_transaction()
            .map_err(|e| format!("Failed to begin transaction: {e}"))?;
        for (bundle_name, icon_blob, icon_mime, app_name, updated_at) in &rows {
            // If the seed has actual icon data (blob is not null/empty),
            // use INSERT OR REPLACE so it overwrites negative cache entries.
            // If the seed entry has no blob, use INSERT OR IGNORE to avoid
            // overwriting real data with a negative cache entry.
            if icon_blob.as_ref().is_some_and(|b| !b.is_empty()) {
                tx.execute(
                    "INSERT OR REPLACE INTO icons (bundle_name, icon_blob, icon_mime, app_name, updated_at) VALUES (?, ?, ?, ?, ?)",
                    rusqlite::params![bundle_name, icon_blob, icon_mime, app_name, updated_at],
                ).ok();
            } else {
                tx.execute(
                    "INSERT OR IGNORE INTO icons (bundle_name, icon_blob, icon_mime, app_name, updated_at) VALUES (?, ?, ?, ?, ?)",
                    rusqlite::params![bundle_name, icon_blob, icon_mime, app_name, updated_at],
                ).ok();
            }
        }

        // Merge blacklist entries
        if let Ok(mut bl_stmt) = seed_conn.prepare("SELECT bundle_name, reason FROM blacklist") {
            let bl_rows: Vec<(String, String)> = bl_stmt
                .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
                .ok()
                .map(|rows| rows.filter_map(|r| r.ok()).collect())
                .unwrap_or_default();
            for (bundle_name, reason) in &bl_rows {
                tx.execute(
                    "INSERT OR IGNORE INTO blacklist (bundle_name, reason) VALUES (?, ?)",
                    rusqlite::params![bundle_name, reason],
                ).ok();
            }
            if !bl_rows.is_empty() {
                eprintln!("[FoxBox] Merged {} blacklist entries from seed database", bl_rows.len());
            }
        }

        tx.commit().map_err(|e| format!("Failed to commit seed merge: {e}"))?;

        let icon_count = rows.iter().filter(|r| r.1.as_ref().is_some_and(|b| !b.is_empty())).count();
        eprintln!("[FoxBox] Merged {} icon entries ({} with data) from seed database", rows.len(), icon_count);
        Ok(())
    }

    /// Patch invalid (null/empty blob) cache entries with data from the seed database.
    /// Unlike `merge_from`, this only overwrites entries where the runtime DB
    /// has a negative cache (no icon) but the seed DB has actual icon data.
    fn patch_from_seed(&self, seed_path: &std::path::Path) -> Result<(), String> {
        if !seed_path.is_file() {
            return Ok(());
        }
        let seed_conn = Connection::open(seed_path)
            .map_err(|e| format!("Failed to open seed DB: {e}"))?;
        let mut stmt = seed_conn
            .prepare("SELECT bundle_name, icon_blob, icon_mime, app_name, updated_at FROM icons WHERE icon_blob IS NOT NULL AND length(icon_blob) > 0")
            .map_err(|e| format!("Failed to query seed DB: {e}"))?;
        let rows: Vec<(String, Vec<u8>, String, String, i64)> = stmt
            .query_map([], |row| {
                Ok((
                    row.get(0)?,
                    row.get(1)?,
                    row.get(2)?,
                    row.get(3)?,
                    row.get(4)?,
                ))
            })
            .map_err(|e| format!("Failed to read seed DB: {e}"))?
            .filter_map(|r| r.ok())
            .collect();

        if rows.is_empty() {
            return Ok(());
        }

        // Find bundle names in the runtime DB that have invalid (null/empty) icons
        let invalid_bundles: Vec<String> = self.conn
            .prepare("SELECT bundle_name FROM icons WHERE icon_blob IS NULL OR length(icon_blob) = 0")
            .map_err(|e| format!("Failed to query invalid icons: {e}"))?
            .query_map([], |row| row.get(0))
            .map_err(|e| format!("Failed to read invalid icons: {e}"))?
            .filter_map(|r| r.ok())
            .collect();

        if invalid_bundles.is_empty() {
            return Ok(());
        }

        let invalid_set: std::collections::HashSet<String> = invalid_bundles.into_iter().collect();

        let tx = self.conn.unchecked_transaction()
            .map_err(|e| format!("Failed to begin transaction: {e}"))?;
        let mut patched = 0u32;
        for (bundle_name, icon_blob, icon_mime, app_name, updated_at) in &rows {
            if invalid_set.contains(bundle_name) {
                tx.execute(
                    "UPDATE icons SET icon_blob = ?, icon_mime = ?, app_name = ?, updated_at = ? WHERE bundle_name = ?",
                    rusqlite::params![icon_blob, icon_mime, app_name, updated_at, bundle_name],
                ).ok();
                patched += 1;
            }
        }
        tx.commit().map_err(|e| format!("Failed to commit seed patch: {e}"))?;

        if patched > 0 {
            eprintln!("[FoxBox] Patched {} invalid icon entries from seed database", patched);
        }
        Ok(())
    }

    /// Check if a bundle is in the blacklist.
    fn is_blacklisted(&self, bundle_name: &str) -> bool {
        if let Ok(mut stmt) = self.conn.prepare("SELECT 1 FROM blacklist WHERE bundle_name = ?") {
            if let Ok(mut rows) = stmt.query(rusqlite::params![bundle_name]) {
                return rows.next().ok().flatten().is_some();
            }
        }
        false
    }

    /// Get cached icon data URL for a bundle. Returns (data_url, app_name).
    /// Returns empty string for data_url if not cached.
    fn get(&self, bundle_name: &str) -> (String, String) {
        let mut stmt = self.conn
            .prepare("SELECT icon_blob, icon_mime, app_name FROM icons WHERE bundle_name = ?")
            .unwrap();
        let mut rows = stmt.query(rusqlite::params![bundle_name]).unwrap();
        if let Some(row) = rows.next().unwrap() {
            let blob: Option<Vec<u8>> = row.get(0).unwrap_or(None);
            let mime: String = row.get(1).unwrap_or_default();
            let app_name: String = row.get(2).unwrap_or_default();
            if let Some(data) = blob {
                if !data.is_empty() && !mime.is_empty() {
                    let b64 = base64::engine::general_purpose::STANDARD.encode(&data);
                    return (format!("data:{};base64,{}", mime, b64), app_name);
                }
            }
            // blob exists but is empty — negative cache entry
            return (String::new(), String::new());
        }
        (String::new(), String::new())
    }

    /// Get raw cached icon blob for a bundle. Returns (blob, mime).
    /// Returns None if not cached or empty (negative cache).
    fn get_blob(&self, bundle_name: &str) -> Option<(Vec<u8>, String)> {
        let mut stmt = self.conn
            .prepare("SELECT icon_blob, icon_mime FROM icons WHERE bundle_name = ?")
            .unwrap();
        let mut rows = stmt.query(rusqlite::params![bundle_name]).unwrap();
        if let Some(row) = rows.next().unwrap() {
            let blob: Option<Vec<u8>> = row.get(0).unwrap_or(None);
            let mime: String = row.get(1).unwrap_or_default();
            if let Some(data) = blob {
                if !data.is_empty() && !mime.is_empty() {
                    return Some((data, mime));
                }
            }
        }
        None
    }

    /// Store an icon blob in the cache.
    fn put(&self, bundle_name: &str, blob: Option<&[u8]>, mime: &str, app_name: &str) {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs() as i64;
        self.conn.execute(
            "INSERT OR REPLACE INTO icons (bundle_name, icon_blob, icon_mime, app_name, updated_at) VALUES (?, ?, ?, ?, ?)",
            rusqlite::params![bundle_name, blob, mime, app_name, now],
        ).ok();
    }

    /// Fetch icon info from Huawei AppGallery API for a single bundle.
    /// Returns the icon URL and app name.
    fn fetch_icon_info(bundle_name: &str, agent: &ureq::Agent) -> Option<ApiIconInfo> {
        let resp = agent
            .post("https://web-drcn.hispace.dbankcloud.com/edge/webedge/appinfo")
            .content_type("application/x-www-form-urlencoded")
            .send_form([
                ("appId", bundle_name),
                ("countryCode", "CN"),
                ("locale", "zh_CN"),
                ("orderApp", "1"),
                ("pkgName", bundle_name),
            ]);
        match resp {
            Ok(mut response) => {
                let body = response.body_mut().read_to_string().unwrap_or_default();
                if let Ok(json) = serde_json::from_str::<serde_json::Value>(&body) {
                    let icon = json.get("icon").and_then(|v| v.as_str()).unwrap_or("").to_string();
                    let name = json.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
                    if icon.is_empty() {
                        return None;
                    }
                    return Some(ApiIconInfo { icon_url: icon, app_name: name });
                }
                None
            }
            Err(_) => None,
        }
    }

    /// Download an image from a URL and return (bytes, mime_type).
    fn download_image(url: &str) -> Option<(Vec<u8>, String)> {
        let agent = ureq::Agent::config_builder()
            .timeout_global(Some(std::time::Duration::from_secs(15)))
            .build()
            .new_agent();
        let resp = agent.get(url).call();
        match resp {
            Ok(mut response) => {
                let mime = response.headers()
                    .get("content-type")
                    .and_then(|v| v.to_str().ok())
                    .unwrap_or("image/webp")
                    .to_string();
                let bytes = response.body_mut().read_to_vec().unwrap_or_default();
                if bytes.is_empty() {
                    return None;
                }
                Some((bytes, mime))
            }
            Err(_) => None,
        }
    }
}

/// Shell profile discovered on the host system.
#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct ShellProfile {
    pub path: String,
    pub name: String,
    #[serde(default)]
    pub is_default: bool,
}

/// Persisted default shell configuration.
#[derive(Debug, Clone, serde::Serialize, serde::Deserialize, Default)]
pub struct DefaultShellConfig {
    /// User-chosen default shell path. None = use platform default.
    pub default_shell_path: Option<String>,
}

impl DefaultShellConfig {
    fn dir(app: &tauri::AppHandle) -> Result<std::path::PathBuf, String> {
        let dir = app.path().app_data_dir()
            .map_err(|e| format!("Failed to get app data dir: {e}"))?;
        Ok(dir)
    }

    fn path(app: &tauri::AppHandle) -> Result<std::path::PathBuf, String> {
        Ok(Self::dir(app)?.join("shell_config.json"))
    }

    fn load(app: &tauri::AppHandle) -> Self {
        let path = match Self::path(app) {
            Ok(p) => p,
            Err(_) => return Self::default(),
        };
        let content = match std::fs::read_to_string(&path) {
            Ok(c) => c,
            Err(_) => return Self::default(),
        };
        serde_json::from_str(&content).unwrap_or_default()
    }

    fn save(&self, app: &tauri::AppHandle) -> Result<(), String> {
        let dir = Self::dir(app)?;
        std::fs::create_dir_all(&dir)
            .map_err(|e| format!("Failed to create config dir: {e}"))?;
        let path = dir.join("shell_config.json");
        let content = serde_json::to_string_pretty(self)
            .map_err(|e| format!("Failed to serialize config: {e}"))?;
        std::fs::write(&path, content)
            .map_err(|e| format!("Failed to write config: {e}"))
    }
}

/// Set the default shell path. Pass None to reset to platform default.
#[tauri::command]
async fn set_default_shell(app: tauri::AppHandle, path: Option<String>) -> Result<(), String> {
    let mut config = DefaultShellConfig::load(&app);
    config.default_shell_path = path;
    config.save(&app)
}

/// Get the current default shell path (from saved config, or platform default).
#[tauri::command]
async fn get_default_shell(app: tauri::AppHandle) -> String {
    let config = DefaultShellConfig::load(&app);
    if let Some(path) = config.default_shell_path {
        return path;
    }
    // Platform default fallback
    #[cfg(unix)]
    { "bash".to_string() }
    #[cfg(windows)]
    { "pwsh".to_string() }
}

/// List available shell profiles (VS Code style).
///
/// Linux/macOS: /etc/shells + $PATH scan for known shell names.
/// Windows: $PATH scan + well-known paths for PowerShell/pwsh/cmd/Git Bash.
#[tauri::command]
async fn list_shells(app: tauri::AppHandle) -> Vec<ShellProfile> {
    let mut shells: Vec<ShellProfile> = Vec::new();
    // Deduplicate by realpath — symlinks to the same target are merged,
    // but different binaries (e.g. /bin/bash vs /nix/store/.../bash) are kept.
    let mut seen_real = std::collections::HashSet::new();

    // Determine default: saved config > platform fallback
    let config = DefaultShellConfig::load(&app);
    let default_path = config.default_shell_path.unwrap_or_else(|| {
        #[cfg(unix)]
        { "bash".to_string() }
        #[cfg(windows)]
        { "pwsh".to_string() }
    });

    #[cfg(unix)]
    {
        // 1. Parse /etc/shells
        if let Ok(content) = std::fs::read_to_string("/etc/shells") {
            for line in content.lines() {
                let line = line.trim();
                if line.is_empty() || line.starts_with('#') {
                    continue;
                }
                if !std::path::Path::new(line).exists() {
                    continue;
                }
                let real = std::fs::canonicalize(line)
                    .ok()
                    .and_then(|p| p.to_str().map(|s| s.to_string()))
                    .unwrap_or_else(|| line.to_string());
                if !seen_real.insert(real) {
                    continue;
                }
                let name = std::path::Path::new(line)
                    .file_name()
                    .and_then(|n| n.to_str())
                    .unwrap_or(line)
                    .to_string();
                shells.push(ShellProfile {
                    path: line.to_string(),
                    name,
                    is_default: false,
                });
            }
        }

        // 2. Scan $PATH for known shell names
        const KNOWN_SHELLS: &[&str] = &[
            "bash", "sh", "zsh", "fish", "dash", "csh", "tcsh", "ksh", "mksh",
        ];
        let path_var = std::env::var("PATH").unwrap_or_default();
        let path_dirs: Vec<&str> = path_var.split(':').filter(|d| !d.is_empty()).collect();
        for dir in &path_dirs {
            for shell_name in KNOWN_SHELLS {
                let full = format!("{}/{}", dir, shell_name);
                if !std::path::Path::new(&full).exists() {
                    continue;
                }
                let real = std::fs::canonicalize(&full)
                    .ok()
                    .and_then(|p| p.to_str().map(|s| s.to_string()))
                    .unwrap_or_else(|| full.clone());
                if !seen_real.insert(real) {
                    continue;
                }
                shells.push(ShellProfile {
                    path: full.clone(),
                    name: shell_name.to_string(),
                    is_default: false,
                });
            }
        }

        // Mark default: match by path first, then by name as fallback
        if let Some(entry) = shells.iter_mut().find(|p| p.path == default_path) {
            entry.is_default = true;
        } else if let Some(entry) = shells.iter_mut().find(|p| p.name == default_path) {
            entry.is_default = true;
        }

        // Sort: default first, then alphabetical by name
        shells.sort_by(|a, b| {
            b.is_default.cmp(&a.is_default).then_with(|| a.name.cmp(&b.name))
        });
    }

    #[cfg(windows)]
    {
        // Well-known Windows shell paths
        let well_known: Vec<(&str, &str)> = vec![
            ("pwsh", "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\pwsh.exe"),
            ("powershell", "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"),
            ("cmd", "C:\\Windows\\System32\\cmd.exe"),
        ];
        for (name, path) in &well_known {
            if !std::path::Path::new(path).exists() {
                continue;
            }
            let real = std::fs::canonicalize(path)
                .ok()
                .and_then(|p| p.to_str().map(|s| s.to_string()))
                .unwrap_or_else(|| path.to_string());
            if !seen_real.insert(real) {
                continue;
            }
            shells.push(ShellProfile {
                path: path.to_string(),
                name: name.to_string(),
                is_default: false,
            });
        }

        // Scan $PATH for powershell, pwsh, cmd
        const KNOWN_SHELLS: &[&str] = &["pwsh.exe", "powershell.exe", "cmd.exe"];
        let path_var = std::env::var("PATH").unwrap_or_default();
        let path_dirs: Vec<&str> = path_var.split(';').filter(|d| !d.is_empty()).collect();
        for dir in &path_dirs {
            for shell_name in KNOWN_SHELLS {
                let full = format!("{}\\{}", dir, shell_name);
                if !std::path::Path::new(&full).exists() {
                    continue;
                }
                let real = std::fs::canonicalize(&full)
                    .ok()
                    .and_then(|p| p.to_str().map(|s| s.to_string()))
                    .unwrap_or_else(|| full.clone());
                if !seen_real.insert(real) {
                    continue;
                }
                let display_name = shell_name.strip_suffix(".exe").unwrap_or(shell_name);
                shells.push(ShellProfile {
                    path: full.clone(),
                    name: display_name.to_string(),
                    is_default: false,
                });
            }
        }

        // Also check for Git Bash
        let git_bash_paths = [
            "C:\\Program Files\\Git\\bin\\bash.exe",
            "C:\\Program Files (x86)\\Git\\bin\\bash.exe",
            "C:\\Users\\All Users\\Git\\bin\\bash.exe",
        ];
        for path in &git_bash_paths {
            if !std::path::Path::new(path).exists() {
                continue;
            }
            let real = std::fs::canonicalize(path)
                .ok()
                .and_then(|p| p.to_str().map(|s| s.to_string()))
                .unwrap_or_else(|| path.to_string());
            if !seen_real.insert(real) {
                continue;
            }
            shells.push(ShellProfile {
                path: path.to_string(),
                name: "Git Bash".to_string(),
                is_default: false,
            });
        }

        // Mark default: match by path first, then by name as fallback
        if let Some(entry) = shells.iter_mut().find(|p| p.path == default_path) {
            entry.is_default = true;
        } else if let Some(entry) = shells.iter_mut().find(|p| p.name == default_path) {
            entry.is_default = true;
        }

        // Sort: default first, then alphabetical
        shells.sort_by(|a, b| {
            b.is_default.cmp(&a.is_default).then_with(|| a.name.cmp(&b.name))
        });
    }

    shells
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
struct PtyOutputEvent {
    id: u32,
    data: String, // base64-encoded
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
struct PtyExitEvent {
    id: u32,
}

/// Spawn a PTY shell and bridge its I/O to the frontend via Tauri events.
#[tauri::command]
async fn spawn_pty(app: tauri::AppHandle, rows: u16, cols: u16, command: Option<String>) -> Result<u32, String> {
    let pty_system = native_pty_system();

    let pair = pty_system
        .openpty(PtySize {
            rows,
            cols,
            pixel_width: 0,
            pixel_height: 0,
        })
        .map_err(|e| format!("Failed to create PTY: {e}"))?;

    let mut cmd = if let Some(ref cmd_str) = command {
        #[cfg(unix)]
        {
            // Parse command into program + args (Unix-style)
            let parts: Vec<String> = shlex::split(cmd_str).unwrap_or_else(|| vec![cmd_str.to_string()]);
            if parts.is_empty() {
                return Err("Empty command".to_string());
            }
            let mut cb = CommandBuilder::new(&parts[0]);
            if parts.len() > 1 {
                cb.args(&parts[1..]);
            }
            cb
        }
        #[cfg(windows)]
        {
            // shlex treats backslashes as escapes, breaking Windows paths.
            // Split on whitespace; paths with spaces should use forward slashes
            // or be quoted in a way that simple whitespace splitting handles.
            let parts: Vec<&str> = cmd_str.split_whitespace().collect();
            if parts.is_empty() {
                return Err("Empty command".to_string());
            }
            let mut cb = CommandBuilder::new(parts[0]);
            if parts.len() > 1 {
                cb.args(&parts[1..]);
            }
            cb
        }
    } else {
        // Use saved default shell, or fall back to platform default
        let config = DefaultShellConfig::load(&app);
        let shell = if let Some(ref path) = config.default_shell_path {
            path.clone()
        } else {
            // Platform default: bash on Linux, pwsh on Windows
            #[cfg(unix)]
            { "bash".to_string() }
            #[cfg(windows)]
            { "pwsh".to_string() }
        };
        CommandBuilder::new(&shell)
    };
    cmd.env("TERM", "xterm-256color");
    settings::current().write_proxy(&mut cmd);

    #[cfg(unix)]
    {
        // Ensure system directories are in PATH so that user shell init scripts
        // (e.g. .bashrc) can find commands like lesspipe that live in /usr/bin.
        // In nix-shell --pure, /usr/bin is stripped from PATH.
        let existing_path = std::env::var("PATH").unwrap_or_default();
        let system_paths = "/usr/local/bin:/usr/bin:/bin";
        let needs_system = !existing_path.split(':').any(|p| p == "/usr/bin");
        if needs_system {
            let new_path = if existing_path.is_empty() {
                system_paths.to_string()
            } else {
                format!("{}:{}", existing_path, system_paths)
            };
            cmd.env("PATH", new_path);
        }
    }

    let _child = pair
        .slave
        .spawn_command(cmd)
        .map_err(|e| format!("Failed to spawn shell: {e}"))?;

    let reader = pair
        .master
        .try_clone_reader()
        .map_err(|e| format!("Failed to clone PTY reader: {e}"))?;

    let writer = pair
        .master
        .take_writer()
        .map_err(|e| format!("Failed to take PTY writer: {e}"))?;

    // Allocate a unique ID for this PTY instance
    let state = app.state::<Mutex<PtyMap>>();
    let mut guard = state.lock().map_err(|e| e.to_string())?;
    let id = guard.0.keys().max().map_or(0, |k| k + 1);

    // Forward PTY output to frontend via events using base64 encoding
    let app_handle = app.clone();
    let pty_id = id;
    std::thread::spawn(move || {
        let mut reader = reader;
        let mut buf = [0u8; 4096];
        loop {
            match reader.read(&mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => {
                    let b64 = base64::engine::general_purpose::STANDARD.encode(&buf[..n]);
                    let _ = app_handle.emit(
                        "pty-output",
                        PtyOutputEvent { id: pty_id, data: b64 },
                    );
                }
            }
        }
        let _ = app_handle.emit("pty-exit", PtyExitEvent { id: pty_id });
    });

    // Store PTY instance in the map
    guard.0.insert(
        id,
        PtyInstance {
            writer: Some(writer),
            pty: Some(pair.master),
        },
    );

    Ok(id)
}

/// Write data to the PTY stdin.
#[tauri::command]
fn pty_write(app: tauri::AppHandle, id: u32, data: String) -> Result<(), String> {
    let state = app.state::<Mutex<PtyMap>>();
    let mut guard = state.lock().map_err(|e| e.to_string())?;
    let instance = guard.0.get_mut(&id).ok_or_else(|| format!("PTY instance not found: {id}"))?;
    if let Some(w) = instance.writer.as_mut() {
        w.write_all(data.as_bytes())
            .map_err(|e| format!("PTY write error: {e}"))?;
        w.flush().map_err(|e| format!("PTY flush error: {e}"))?;
    }
    Ok(())
}

/// Resize the PTY.
#[tauri::command]
fn pty_resize(app: tauri::AppHandle, id: u32, rows: u16, cols: u16) -> Result<(), String> {
    let state = app.state::<Mutex<PtyMap>>();
    let guard = state.lock().map_err(|e| e.to_string())?;
    let instance = guard.0.get(&id).ok_or_else(|| format!("PTY instance not found: {id}"))?;
    if let Some(pty) = instance.pty.as_ref() {
        pty.resize(PtySize {
            rows,
            cols,
            pixel_width: 0,
            pixel_height: 0,
        })
        .map_err(|e| format!("PTY resize error: {e}"))?;
    }
    Ok(())
}

/// Get the foreground process image name for a PTY instance.
#[cfg(unix)]
#[tauri::command]
fn get_pty_process_name(app: tauri::AppHandle, id: u32) -> Result<String, String> {
    let state = app.state::<Mutex<PtyMap>>();
    let guard = state.lock().map_err(|e| e.to_string())?;
    let instance = guard.0.get(&id).ok_or_else(|| format!("PTY instance not found: {id}"))?;

    let pty = instance.pty.as_ref().ok_or_else(|| "PTY master not available".to_string())?;

    let fg_pid = pty
        .process_group_leader()
        .ok_or_else(|| "Failed to get foreground process group".to_string())?;

    read_proc_comm(fg_pid).ok_or_else(|| format!("Failed to read process name for PID {fg_pid}"))
}

/// Get the foreground process image name for a PTY instance.
/// On Windows, process group leader detection is not supported by portable-pty.
#[cfg(windows)]
#[tauri::command]
fn get_pty_process_name(_app: tauri::AppHandle, _id: u32) -> Result<String, String> {
    Err("Process name detection is not supported on Windows".to_string())
}

/// Kill a PTY instance by ID.
#[tauri::command]
fn kill_pty(app: tauri::AppHandle, id: u32) -> Result<(), String> {
    let state = app.state::<Mutex<PtyMap>>();
    let mut guard = state.lock().map_err(|e| e.to_string())?;
    if let Some(mut instance) = guard.0.remove(&id) {
        instance.writer.take();
        instance.pty.take();
    } else {
        return Err(format!("PTY instance not found: {id}"));
    }
    Ok(())
}

/// Result of fetching icons for a batch of bundle names.
#[derive(Debug, serde::Serialize, serde::Deserialize, Clone)]
struct IconResult {
    bundle_name: String,
    /// Whether the icon was found in the SQLite cache.
    cached: bool,
    app_name: String,
    /// Whether this app is blacklisted (cannot launch normally).
    blacklisted: bool,
}

/// Check which bundle icons are cached and trigger background fetching for uncached ones.
/// Cached icons are served via the /icon/<bundle> HTTP endpoint — no base64 needed.
/// Uncached icons are fetched from Huawei AppGallery API in the background and
/// emitted as `icon-loaded` events when ready.
#[tauri::command]
async fn fetch_icons(app: tauri::AppHandle, bundle_names: Vec<String>) -> Result<Vec<IconResult>, String> {
    // First pass: check cache for all bundles (quick, only reads DB)
    let cache = app.state::<Arc<Mutex<IconCache>>>();
    let packs = app.state::<Arc<Mutex<PackStore>>>();
    let (results, uncached) = {
        let guard = cache.lock().map_err(|e| e.to_string())?;
        let pg = packs.lock().map_err(|e| e.to_string())?;
        let mut results: Vec<IconResult> = Vec::new();
        let mut uncached: Vec<String> = Vec::new();
        for bundle in &bundle_names {
            let (_, db_name) = guard.get(bundle);
            // pack overlay wins for presence & display name
            let in_pack = pg.get(bundle).is_some();
            let cached = in_pack || guard.get_blob(bundle).is_some();
            let app_name = pg.app_name(bundle).map(str::to_string).unwrap_or(db_name);
            let blacklisted = pg.is_blacklisted(bundle) || guard.is_blacklisted(bundle);
            results.push(IconResult {
                bundle_name: bundle.clone(),
                cached,
                app_name,
                blacklisted,
            });
            if !cached {
                uncached.push(bundle.clone());
            }
        }
        (results, uncached)
    }; // guards dropped here

    // Spawn background task for uncached icons
    if !uncached.is_empty() {
        let app_bg = app.clone();
        tauri::async_runtime::spawn_blocking(move || {
            let agent = settings::current().http_agent();
            let agent = &agent;
            let batch_size = 5;
            for chunk in uncached.chunks(batch_size) {
                for bundle in chunk {
                    let info = IconCache::fetch_icon_info(bundle, agent);
                    let (blob, mime, app_name) = match info {
                        Some(info) => {
                            let (bytes, mime) = match IconCache::download_image(&info.icon_url) {
                                Some(r) => r,
                                None => (Vec::new(), String::new()),
                            };
                            (bytes, mime, info.app_name)
                        }
                        None => (Vec::new(), String::new(), String::new()),
                    };

                    // Store in cache
                    let cache = app_bg.state::<Arc<Mutex<IconCache>>>();
                    if let Ok(guard) = cache.lock() {
                        if !blob.is_empty() {
                            guard.put(bundle, Some(blob.as_slice()), &mime, &app_name);
                        } else {
                            guard.put(bundle, None, "", &app_name);
                        }
                    }

                    // Emit event so frontend can update the icon URL with cache-busting param
                    if !blob.is_empty() {
                        let _ = app_bg.emit("icon-loaded", serde_json::json!({
                            "bundle_name": bundle,
                            "app_name": app_name,
                        }));
                    }
                }
                std::thread::sleep(std::time::Duration::from_millis(100));
            }
        });
    }

    Ok(results)
}

/// Locate the foxpack companion binary: explicit env override, next to the
/// executable (dev build and portable layout), then PATH.
fn resolve_foxpack() -> Result<std::path::PathBuf, String> {
    const NAME: &str = if cfg!(windows) { "foxpack.exe" } else { "foxpack" };
    if let Ok(p) = std::env::var("FOXBOX_FOXPACK") {
        let pb = std::path::PathBuf::from(p);
        if pb.is_file() {
            return Ok(pb);
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let pb = dir.join(NAME);
            if pb.is_file() {
                return Ok(pb);
            }
        }
    }
    if let Ok(pb) = which::which(NAME) {
        return Ok(pb);
    }
    Err("foxpack not found ($FOXBOX_FOXPACK, exe dir, PATH). Build it with: cargo build --release -p foxpack --manifest-path src-tauri/Cargo.toml".to_string())
}

/// Declarative icon-pack registration (launcher-style config):
/// `type` selects the provider kind, per-kind source fields locate the pack
/// (res_path / exe_path / command), env + args are forwarded to the provider.
/// Only paths & decisions are persisted; pack icons are served from memory
/// and NEVER written to the SQLite cache.
#[derive(Clone, serde::Serialize, serde::Deserialize)]
pub struct PackDef {
    pub name: String,
    /// "archive": foxpack reads a zip/tar/tar.gz/dir.
    /// "executable": pack binary implementing the foxpack list/get protocol.
    /// "command": argv speaking the JSONL event stream on stdout directly.
    #[serde(rename = "type", default = "default_pack_type")]
    pub kind: String,
    /// archive: pack file or directory path.
    #[serde(default)]
    pub res_path: String,
    /// executable: pack binary path.
    #[serde(default)]
    pub exe_path: String,
    /// command: full argv (argv[0] is the program, rest are fixed args).
    #[serde(default)]
    pub command: Vec<String>,
    /// extra args appended to the provider invocation.
    #[serde(default)]
    pub args: Vec<String>,
    /// environment for the provider process (overlays the inherited env).
    #[serde(default)]
    pub env: HashMap<String, String>,
    /// user's exec consent for executable/command kinds.
    #[serde(default)]
    pub allow_exec: bool,
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default)]
    pub added_at: i64,
    /// icon count from the last successful load (informational).
    #[serde(default)]
    pub bundles: usize,
}

fn default_pack_type() -> String {
    "archive".into()
}
fn default_true() -> bool {
    true
}

/// Live overlay of icon packs. Registry order = priority (later wins).
#[derive(Default)]
struct PackStore {
    /// bundle -> (bytes, mime, app_name)
    icons: HashMap<String, (Vec<u8>, String, String)>,
    /// Pack-scope blacklist (bundle -> reason); suppresses market re-fetch.
    blacklist: HashMap<String, String>,
    /// Registered packs (enabled or not) in priority order.
    packs: Vec<PackDef>,
    bytes_total: u64,
}

const PACK_MAX_ENTRIES: usize = 20_000;
const PACK_MAX_BYTES: u64 = 64 * 1024 * 1024;
const PACK_TIMEOUT_MS: u64 = 60_000;

impl PackStore {
    fn get(&self, bundle: &str) -> Option<(&[u8], &str, &str)> {
        self.icons
            .get(bundle)
            .map(|(b, m, n)| (b.as_slice(), m.as_str(), n.as_str()))
    }

    fn app_name(&self, bundle: &str) -> Option<&str> {
        self.icons
            .get(bundle)
            .map(|(_, _, n)| n.as_str())
            .filter(|n| !n.is_empty())
    }

    fn is_blacklisted(&self, bundle: &str) -> bool {
        self.blacklist.contains_key(bundle)
    }

    fn clear(&mut self) {
        self.icons.clear();
        self.blacklist.clear();
        self.packs.clear();
        self.bytes_total = 0;
    }
}

/// Spawn the foxpack companion binary for a pack source path.
fn foxpack_for(path: &str) -> Result<std::process::Command, String> {
    let fx = resolve_foxpack()?;
    let mut c = std::process::Command::new(fx);
    c.arg(path);
    Ok(c)
}

/// Run a "command"-kind provider directly, capturing stdout with a wall
/// clock timeout (thread + recv_timeout; no external crate).
fn run_cmd_capped(argv: &[String], env: &HashMap<String, String>) -> Result<Vec<u8>, String> {
    use std::io::Read;
    let mut cmd = std::process::Command::new(&argv[0]);
    cmd.args(&argv[1..]);
    for (k, v) in env {
        cmd.env(k, v);
    }
    cmd.stdout(std::process::Stdio::piped()).stderr(std::process::Stdio::null());
    let mut child = cmd.spawn().map_err(|e| format!("spawn {}: {e}", argv[0]))?;
    let mut pipe = child.stdout.take().ok_or("no stdout")?;
    let (tx, rx) = std::sync::mpsc::channel::<Vec<u8>>();
    std::thread::spawn(move || {
        let mut buf = Vec::new();
        let mut chunk = [0u8; 64 * 1024];
        loop {
            match pipe.read(&mut chunk) {
                Ok(0) | Err(_) => break,
                Ok(n) => {
                    buf.extend_from_slice(&chunk[..n]);
                    if buf.len() as u64 > PACK_MAX_BYTES {
                        break;
                    }
                }
            }
        }
        let _ = tx.send(buf);
    });
    let deadline = std::time::Instant::now() + std::time::Duration::from_millis(PACK_TIMEOUT_MS);
    let buf = loop {
        let now = std::time::Instant::now();
        if now >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            return Err("provider timed out".into());
        }
        match rx.recv_timeout(deadline - now) {
            Ok(b) => break b,
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => continue,
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => {
                let _ = child.kill();
                return Err("provider reader died".into());
            }
        }
    };
    let status = child.wait().map_err(|e| e.to_string())?;
    if !status.success() {
        return Err(format!("provider exited with {status}"));
    }
    Ok(buf)
}

enum PackRun {
    /// stdout bytes carrying the JSONL event stream
    Stream(Vec<u8>),
    /// provider is an executable pack without consent (foxpack exit 42, or
    /// executable/command kind with allow_exec=false)
    NeedsConfirm,
    /// source path does not exist
    Missing,
}

/// Execute one pack definition and return its raw event stream.
fn run_pack_def(def: &PackDef) -> Result<PackRun, String> {
    match def.kind.as_str() {
        "archive" => {
            if def.res_path.is_empty() || !std::path::Path::new(&def.res_path).exists() {
                return Ok(PackRun::Missing);
            }
            let out = foxpack_for(&def.res_path)?.output().map_err(|e| e.to_string())?;
            if out.status.code() == Some(42) {
                return Ok(PackRun::NeedsConfirm); // file is actually executable
            }
            if !out.status.success() {
                return Err(format!("foxpack exited with {}", out.status));
            }
            Ok(PackRun::Stream(out.stdout))
        }
        "executable" => {
            if !def.allow_exec {
                return Ok(PackRun::NeedsConfirm);
            }
            if def.exe_path.is_empty() || !std::path::Path::new(&def.exe_path).exists() {
                return Ok(PackRun::Missing);
            }
            let mut c = foxpack_for(&def.exe_path)?;
            c.arg("--allow-exec");
            for a in &def.args {
                c.args(["--arg", a]);
            }
            for (k, v) in &def.env {
                c.args(["--env", &format!("{k}={v}")]);
            }
            let out = c.output().map_err(|e| e.to_string())?;
            if out.status.code() == Some(42) {
                return Ok(PackRun::NeedsConfirm);
            }
            if !out.status.success() {
                return Err(format!("foxpack exited with {}", out.status));
            }
            Ok(PackRun::Stream(out.stdout))
        }
        "command" => {
            if !def.allow_exec {
                return Ok(PackRun::NeedsConfirm);
            }
            let mut argv = def.command.clone();
            if argv.is_empty() || argv[0].trim().is_empty() {
                return Err("command kind requires argv".into());
            }
            argv.extend(def.args.iter().cloned());
            Ok(PackRun::Stream(run_cmd_capped(&argv, &def.env)?))
        }
        other => Err(format!("unknown pack type: {other}")),
    }
}

/// Ingest foxpack's JSONL event stream into the overlay store. Pure
/// (reader-injected) so it can be unit-tested without spawning a process.
/// Enforced here: sha256 against the manifest, entry/byte caps, mime
/// normalization. Returns the number of icon events received.
fn ingest_pack_events(src: impl std::io::Read, store: &mut PackStore) -> Result<usize, String> {
    use base64::Engine;
    use std::io::BufRead;
    use sha2::{Digest, Sha256};

    let mut entries: serde_json::Map<String, serde_json::Value> = serde_json::Map::new();
    let mut received = 0usize;
    let mut overflowed = false;

    let mut reader = std::io::BufReader::new(src);
    loop {
        let mut line = String::new();
        match reader.read_line(&mut line) {
            Ok(0) => break,
            Ok(_) => {}
            Err(e) => return Err(format!("provider stream: {e}")),
        }
        let line = line.trim();
        if line.is_empty() || !line.starts_with('{') {
            continue;
        }
        let Ok(ev) = serde_json::from_str::<serde_json::Value>(line) else { continue };
        match ev.get("event").and_then(|v| v.as_str()).unwrap_or("") {
            "manifest" => {
                if let Some(map) = ev.get("entries").and_then(|v| v.as_object()) {
                    if map.len() > PACK_MAX_ENTRIES {
                        return Err("pack manifest too large".into());
                    }
                    entries = map.clone();
                }
            }
            "icon" => {
                let Some(bundle) = ev.get("bundle").and_then(|v| v.as_str()) else { continue };
                let Some(data) = ev.get("data").and_then(|v| v.as_str()) else { continue };
                received += 1;
                if overflowed {
                    continue;
                }
                let Ok(bytes) = base64::engine::general_purpose::STANDARD.decode(data) else {
                    continue;
                };
                let meta = entries.get(bundle);
                if let Some(expect) = meta.and_then(|m| m.get("sha256")).and_then(|v| v.as_str()) {
                    let got = format!("{:x}", Sha256::digest(&bytes));
                    if !got.eq_ignore_ascii_case(expect) {
                        continue; // silently drop tampered/corrupt entries
                    }
                }
                let len = bytes.len() as u64;
                if store.bytes_total + len > PACK_MAX_BYTES || store.icons.len() >= PACK_MAX_ENTRIES {
                    overflowed = true;
                    eprintln!("[FoxBox] icon pack overlay caps reached; dropping remaining icons");
                    continue;
                }
                let mime = meta
                    .and_then(|m| m.get("mime"))
                    .and_then(|v| v.as_str())
                    .filter(|m| !m.is_empty() && *m != "application/octet-stream")
                    .unwrap_or("image/png")
                    .to_string();
                let name = meta
                    .and_then(|m| m.get("app_name"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                if let Some(old) = store.icons.insert(bundle.to_string(), (bytes, mime, name)) {
                    store.bytes_total -= old.0.len() as u64;
                }
                store.bytes_total += len;
            }
            "blacklist" => {
                if let Some(map) = ev.get("map").and_then(|v| v.as_object()) {
                    for (bundle, reason) in map {
                        store
                            .blacklist
                            .insert(bundle.clone(), reason.as_str().unwrap_or("").to_string());
                    }
                }
            }
            "done" => {}
            _ => {}
        }
    }
    Ok(received)
}

/// Persist registered packs (paths + decisions only) to the registry.
fn save_pack_registry(app: &tauri::AppHandle, store: &PackStore) {
    let Ok(dir) = app.path().app_data_dir() else { return };
    let entries: Vec<&PackDef> = store.packs.iter().collect();
    if let Ok(j) = serde_json::to_string_pretty(&entries) {
        let _ = std::fs::write(dir.join("icon_packs.json"), j);
    }
}

/// Validate + dedup names, then (re)build the overlay from defs in order.
/// Returns per-def results: {name, status: ok|disabled|missing|
/// needs_confirmation|error, bundles?, error?}. Disabled defs stay registered.
fn apply_pack_defs(app: &tauri::AppHandle, store: &mut PackStore, defs: Vec<PackDef>) -> Vec<serde_json::Value> {
    let mut results = Vec::new();
    store.clear();

    let mut seen: HashMap<String, usize> = HashMap::new();
    let mut defs = defs;
    for d in &mut defs {
        d.name = d.name.trim().to_string();
        if d.name.is_empty() {
            d.name = std::path::Path::new(if d.kind == "command" { "" } else { &d.res_path })
                .file_name()
                .map(|s| s.to_string_lossy().to_string())
                .filter(|s| !s.is_empty())
                .or_else(|| {
                    std::path::Path::new(&d.exe_path)
                        .file_name()
                        .map(|s| s.to_string_lossy().to_string())
                })
                .unwrap_or_else(|| format!("pack-{}", store.packs.len() + 1));
        }
        if let Some(n) = seen.get(&d.name).copied() {
            d.name = format!("{} ({})", d.name, n + 1);
        }
        *seen.entry(d.name.clone()).or_insert(0) += 1;

        if !d.enabled {
            d.bundles = 0;
            store.packs.push(d.clone());
            results.push(serde_json::json!({"name": d.name, "status": "disabled"}));
            continue;
        }
        match run_pack_def(d) {
            Ok(PackRun::Stream(bytes)) => match ingest_pack_events(std::io::Cursor::new(bytes), store) {
                Ok(n) => {
                    d.bundles = n;
                    store.packs.push(d.clone());
                    results.push(serde_json::json!({"name": d.name, "status": "ok", "bundles": n}));
                }
                Err(e) => results.push(serde_json::json!({"name": d.name, "status": "error", "error": e})),
            },
            Ok(PackRun::NeedsConfirm) => {
                store.packs.push(d.clone());
                results.push(serde_json::json!({"name": d.name, "status": "needs_confirmation"}));
            }
            Ok(PackRun::Missing) => {
                store.packs.push(d.clone());
                results.push(serde_json::json!({"name": d.name, "status": "missing"}));
            }
            Err(e) => results.push(serde_json::json!({"name": d.name, "status": "error", "error": e})),
        }
    }
    save_pack_registry(app, store);
    results
}

/// List registered packs and overlay stats (settings page).
#[tauri::command]
async fn get_icon_packs(
    state: tauri::State<'_, Arc<Mutex<PackStore>>>,
) -> Result<serde_json::Value, String> {
    let store = state.lock().map_err(|e| e.to_string())?;
    Ok(serde_json::json!({
        "packs": store.packs,
        "overlay_total": store.icons.len(),
        "blacklisted": store.blacklist.len(),
        "bytes_total": store.bytes_total,
    }))
}

/// Replace the registry and rebuild the overlay. The settings UI round-trips
/// the whole list here (edit/remove/reorder/add all = one apply).
#[tauri::command]
async fn set_icon_packs(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<Mutex<PackStore>>>,
    packs: Vec<PackDef>,
) -> Result<serde_json::Value, String> {
    let packs_arc = state.inner().clone();
    let results = tauri::async_runtime::spawn_blocking(move || {
        let mut store = packs_arc.lock().map_err(|e| e.to_string())?;
        Ok::<Vec<serde_json::Value>, String>(apply_pack_defs(&app, &mut store, packs))
    })
    .await
    .map_err(|e| format!("pack task failed: {e}"))??;
    let store = state.lock().map_err(|e| e.to_string())?;
    Ok(serde_json::json!({
        "results": results,
        "overlay_total": store.icons.len(),
    }))
}

/// Startup warm-up: read registry, reload enabled packs via providers.
fn reload_packs(app: &tauri::AppHandle, store_arc: &Arc<Mutex<PackStore>>) -> serde_json::Value {
    let Ok(dir) = app.path().app_data_dir() else {
        return serde_json::json!({ "loaded": 0, "missing": 0, "confirm": 0 });
    };
    let raw = match std::fs::read_to_string(dir.join("icon_packs.json")) {
        Ok(r) => r,
        Err(_) => return serde_json::json!({ "loaded": 0, "missing": 0, "confirm": 0 }),
    };
    let defs: Vec<PackDef> = serde_json::from_str(&raw).unwrap_or_default();
    if defs.is_empty() {
        return serde_json::json!({ "loaded": 0, "missing": 0, "confirm": 0 });
    }
    let mut store = match store_arc.lock() {
        Ok(s) => s,
        Err(_) => return serde_json::json!({ "loaded": 0, "missing": 0, "confirm": 0 }),
    };
    let results = apply_pack_defs(app, &mut store, defs);
    let loaded = results.iter().filter(|r| r["status"] == "ok").count();
    let missing = results.iter().filter(|r| r["status"] == "missing").count();
    let confirm = results.iter().filter(|r| r["status"] == "needs_confirmation").count();
    eprintln!("[FoxBox] icon packs warm-up: loaded {loaded}, missing {missing}, need-confirm {confirm}");
    serde_json::json!({ "loaded": loaded, "missing": missing, "confirm": confirm })
}
#[cfg(test)]
mod pack_overlay_tests {
    use super::*;
    use sha2::Digest as _;

    fn icon_entry(bytes: &[u8]) -> (String, String) {
        (
            format!("{:x}", sha2::Sha256::digest(bytes)),
            base64::engine::general_purpose::STANDARD.encode(bytes),
        )
    }

    #[test]
    fn overlay_serves_in_memory_and_validates() {
        let mut store = PackStore::default();
        let (sha1, b64_1) = icon_entry(b"icon-a");
        let (sha2v, b64_2) = icon_entry(b"icon-b");
        let stream = format!(
            concat!(
                "{{\"event\":\"manifest\",\"entries\":{{\"com.a\":{{\"file\":\"x\",\"sha256\":\"{sha1}\",\"mime\":\"image/png\",\"app_name\":\"A\"}},",
                "\"com.b\":{{\"file\":\"y\",\"sha256\":\"{sha2v}\"}},\"com.tamper\":{{\"file\":\"z\",\"sha256\":\"0000\"}}}}}}\n",
                "{{\"event\":\"icon\",\"bundle\":\"com.a\",\"data\":\"{b64_1}\"}}\n",
                "{{\"event\":\"icon\",\"bundle\":\"com.b\",\"data\":\"{b64_2}\"}}\n",
                "{{\"event\":\"icon\",\"bundle\":\"com.tamper\",\"data\":\"AAAA\"}}\n",
                "{{\"event\":\"blacklist\",\"map\":{{\"com.zzz\":\"nope\"}}}}\n",
                "{{\"event\":\"done\"}}\n",
            ),
            sha1 = sha1, sha2v = sha2v, b64_1 = b64_1, b64_2 = b64_2
        );
        let n = ingest_pack_events(stream.as_bytes(), &mut store).unwrap();
        assert_eq!(n, 3);
        assert_eq!(store.get("com.a").unwrap().1, "image/png");
        assert_eq!(store.get("com.a").unwrap().2, "A");
        assert_eq!(store.app_name("com.b"), None); // empty names hidden
        assert!(store.get("com.tamper").is_none(), "bad sha256 must be rejected");
        assert!(store.is_blacklisted("com.zzz"));

        // second pack overrides a bundle (last-wins overlay semantics)
        let (sha3, b64_3) = icon_entry(b"icon-a2");
        let stream2 = format!(
            "{{\"event\":\"manifest\",\"entries\":{{\"com.a\":{{\"file\":\"x\",\"sha256\":\"{sha3}\"}}}}}}\n{{\"event\":\"icon\",\"bundle\":\"com.a\",\"data\":\"{b64_3}\"}}\n"
        );
        ingest_pack_events(stream2.as_bytes(), &mut store).unwrap();
        assert_eq!(store.get("com.a").unwrap().0, b"icon-a2");
        assert!(store.bytes_total > 0);
    }
}
/// Report the app data directory (settings "关于" row).
#[tauri::command]
fn get_app_data_dir(app: tauri::AppHandle) -> String {
    app.path().app_data_dir().map(|p| p.display().to_string()).unwrap_or_default()
}

/// Resolve the tasks directory.
///
/// Search order:
/// 1. Deployed tools directory (`app_data_dir/foxbox/tools/tasks`) — production
/// 2. `<resource_dir>/tasks`   — production builds where tasks/ is bundled as a resource
/// 3. Walk up from the exe directory looking for `tasks/` — handles `tauri dev`
/// 4. `<cwd>/tasks` and `<cwd>/../tasks` — fallback
fn resolve_tasks_dir(app: &tauri::AppHandle) -> Result<std::path::PathBuf, String> {
    // 0. Deployed tools directory
    if let Some(data_dir) = dirs::data_dir() {
        let deployed = data_dir.join("com.milkp.foxbox").join("tools").join("tasks");
        if deployed.is_dir() {
            return Ok(deployed);
        }
    }

    // 1. Resource dir (bundled app)
    if let Ok(resource_dir) = app.path().resource_dir() {
        let tasks_path = resource_dir.join("tasks");
        if tasks_path.is_dir() {
            return Ok(tasks_path);
        }
        // Tauri encodes ../resources as _up_/ in the bundle
        let up_tasks_path = resource_dir.join("_up_").join("tasks");
        if up_tasks_path.is_dir() {
            return Ok(up_tasks_path);
        }
    }

    // 2. Walk up from the exe directory (handles `tauri dev` where exe is in
    //    <project>/src-tauri/target/debug/).  Walk up to 12 ancestors.
    if let Ok(exe) = std::env::current_exe() {
        if let Some(mut dir) = exe.parent() {
            for _ in 0..12 {
                let tasks_path = dir.join("tasks");
                if tasks_path.is_dir() {
                    return Ok(tasks_path);
                }
                dir = match dir.parent() {
                    Some(p) => p,
                    None => break,
                };
            }
        }
    }

    // 3. Current working directory & its ancestors (up to 8 levels)
    if let Ok(cwd) = std::env::current_dir() {
        let mut dir = cwd.as_path();
        for _ in 0..8 {
            let tasks_path = dir.join("tasks");
            if tasks_path.is_dir() {
                return Ok(tasks_path);
            }
            dir = match dir.parent() {
                Some(p) => p,
                None => break,
            };
        }
    }

    // 4. Try CARGO_MANIFEST_DIR (available during `tauri dev`)
    if let Ok(manifest_dir) = std::env::var("CARGO_MANIFEST_DIR") {
        let manifest_parent = std::path::Path::new(&manifest_dir).parent();
        if let Some(parent) = manifest_parent {
            let tasks_path = parent.join("tasks");
            if tasks_path.is_dir() {
                return Ok(tasks_path);
            }
        }
    }

    // 5. Try the app's resolved resource directory and its parent
    //    (handles nix-shell scenarios where resource_dir may be a sandbox path)
    if let Ok(resource_dir) = app.path().resource_dir() {
        if let Some(parent) = resource_dir.parent() {
            let tasks_path = parent.join("tasks");
            if tasks_path.is_dir() {
                return Ok(tasks_path);
            }
            // Also check _up_ encoding
            let up_tasks_path = parent.join("_up_").join("tasks");
            if up_tasks_path.is_dir() {
                return Ok(up_tasks_path);
            }
        }
    }

    Err("Tasks directory not found (checked deployed dir, resource dir, exe ancestors, current dir, and CARGO_MANIFEST_DIR)".to_string())
}

/// Find the source `tasks/` and `bin/<platform>/` directories from bundled resources or dev tree.
/// Find the bundled seed icon database.
fn find_seed_db(app: &tauri::AppHandle) -> Option<std::path::PathBuf> {
    // 1. Resource dir (bundled in production builds)
    if let Ok(resource_dir) = app.path().resource_dir() {
        let p = resource_dir.join("icon_cache.db");
        if p.is_file() { return Some(p); }
        // Tauri encodes ../resources as _up_/ in the bundle
        let p_up = resource_dir.join("_up_").join("icon_cache.db");
        if p_up.is_file() { return Some(p_up); }
    }
    // 2. Walk up from exe
    if let Ok(exe) = std::env::current_exe() {
        if let Some(mut dir) = exe.parent() {
            for _ in 0..12 {
                let p = dir.join("icon_cache.db");
                if p.is_file() { return Some(p); }
                dir = match dir.parent() {
                    Some(p) => p,
                    None => break,
                };
            }
        }
    }
    None
}

fn find_source_dirs(app: &tauri::AppHandle) -> (Option<std::path::PathBuf>, Option<std::path::PathBuf>) {
    let mut tasks_dir = None;
    let mut bin_dir = None;

    // Helper: check if bin/<platform> exists under a parent directory
    let try_bin = |parent: &std::path::Path| -> Option<std::path::PathBuf> {
        let b = parent.join("bin").join(BIN_PLATFORM);
        if b.is_dir() { Some(b) } else { None }
    };

    // Try resource dir first
    if let Ok(resource_dir) = app.path().resource_dir() {
        let t = resource_dir.join("tasks");
        if t.is_dir() { tasks_dir = Some(t); }
        bin_dir = try_bin(&resource_dir);
        // Tauri encodes ../resources as _up_/ in the bundle
        if tasks_dir.is_none() {
            let t_up = resource_dir.join("_up_").join("tasks");
            if t_up.is_dir() { tasks_dir = Some(t_up); }
        }
        if bin_dir.is_none() {
            bin_dir = try_bin(&resource_dir.join("_up_"));
        }
    }

    // Walk up from exe to find source dirs
    if tasks_dir.is_none() || bin_dir.is_none() {
        if let Ok(exe) = std::env::current_exe() {
            if let Some(mut dir) = exe.parent() {
                for _ in 0..12 {
                    if tasks_dir.is_none() {
                        let t = dir.join("tasks");
                        if t.is_dir() { tasks_dir = Some(t); }
                    }
                    if bin_dir.is_none() {
                        bin_dir = try_bin(dir);
                    }
                    if tasks_dir.is_some() && bin_dir.is_some() { break; }
                    dir = match dir.parent() {
                        Some(p) => p,
                        None => break,
                    };
                }
            }
        }
    }

    // Try CARGO_MANIFEST_DIR
    if tasks_dir.is_none() {
        if let Ok(manifest_dir) = std::env::var("CARGO_MANIFEST_DIR") {
            if let Some(parent) = std::path::Path::new(&manifest_dir).parent() {
                let t = parent.join("tasks");
                if t.is_dir() { tasks_dir = Some(t); }
            }
        }
    }

    // Try resource_dir parent
    if tasks_dir.is_none() || bin_dir.is_none() {
        if let Ok(resource_dir) = app.path().resource_dir() {
            if let Some(parent) = resource_dir.parent() {
                if tasks_dir.is_none() {
                    let t = parent.join("tasks");
                    if t.is_dir() { tasks_dir = Some(t); }
                }
                if bin_dir.is_none() {
                    bin_dir = try_bin(parent);
                }
            }
        }
    }

    (tasks_dir, bin_dir)
}

/// Deploy tasks/ and bin/<platform>/ from bundled resources to the user data directory.
/// Only re-deploys when the app version is newer than the deployed version.
/// Returns the deployed tools directory path.
fn deploy_tools(app: &tauri::AppHandle) -> Result<std::path::PathBuf, String> {
    let data_dir = dirs::data_dir()
        .ok_or_else(|| "Cannot determine user data directory".to_string())?;
    let tools_dir = data_dir.join("com.milkp.foxbox").join("tools");
    let version_file = tools_dir.join(".version");

    // Check if we need to redeploy
    // In debug builds, always redeploy so dev edits take effect
    let needs_deploy = if cfg!(debug_assertions) {
        true
    } else if tools_dir.is_dir() {
        let deployed_ver = std::fs::read_to_string(&version_file)
            .unwrap_or_default()
            .trim()
            .to_string();
        deployed_ver != APP_VERSION
    } else {
        true
    };

    if !needs_deploy {
        return Ok(tools_dir);
    }

    // Find source directories
    let (src_tasks, src_bin) = find_source_dirs(app);

    if src_tasks.is_none() && src_bin.is_none() {
        // No sources found — if tools_dir already exists, keep it; otherwise error
        if tools_dir.is_dir() {
            return Ok(tools_dir);
        }
        return Err("No source tasks/ or bin/ directories found to deploy".to_string());
    }

    eprintln!("[FoxBox] Deploying tools for platform: {}", BIN_PLATFORM);

    // Deploy: copy source to target
    if let Some(ref src) = src_tasks {
        let dst = tools_dir.join("tasks");
        copy_dir_recursive(src, &dst)?;
    }
    if let Some(ref src) = src_bin {
        // src already points to bin/<platform>, deploy to tools/bin/<platform>
        let dst = tools_dir.join("bin").join(BIN_PLATFORM);
        copy_dir_recursive(src, &dst)?;
        // Ensure binaries are executable on Unix
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            if let Ok(entries) = std::fs::read_dir(&dst) {
                for entry in entries.flatten() {
                    if let Ok(meta) = entry.metadata() {
                        if meta.is_file() {
                            let mut perms = meta.permissions();
                            perms.set_mode(perms.mode() | 0o755);
                            let _ = std::fs::set_permissions(entry.path(), perms);
                        }
                    }
                }
            }
        }
    }

    // Write version file
    std::fs::create_dir_all(&tools_dir)
        .map_err(|e| format!("Failed to create tools dir: {e}"))?;
    std::fs::write(&version_file, APP_VERSION)
        .map_err(|e| format!("Failed to write version file: {e}"))?;

    Ok(tools_dir)
}

/// Recursively copy a directory, overwriting existing files.
fn copy_dir_recursive(src: &std::path::Path, dst: &std::path::Path) -> Result<(), String> {
    if !dst.is_dir() {
        std::fs::create_dir_all(dst)
            .map_err(|e| format!("Failed to create dir {}: {e}", dst.display()))?;
    }
    // Directories to skip during deployment
    const SKIP_DIRS: &[&str] = &["__pycache__", ".git", "node_modules"];
    for entry in std::fs::read_dir(src).map_err(|e| format!("Failed to read dir {}: {e}", src.display()))? {
        let entry = entry.map_err(|e| format!("Failed to read entry: {e}"))?;
        let src_path = entry.path();
        let file_name = entry.file_name();
        let name = file_name.to_string_lossy();
        // Skip build artifacts, cache, and output directories
        if src_path.is_dir() && (SKIP_DIRS.contains(&name.as_ref()) || name.ends_with("_output")) {
            continue;
        }
        // Skip non-UTF-8 filenames (can happen with corrupted test output)
        if name.contains('\u{fffd}') {
            continue;
        }
        let dst_path = dst.join(entry.file_name());
        if src_path.is_dir() {
            copy_dir_recursive(&src_path, &dst_path)?;
        } else {
            std::fs::copy(&src_path, &dst_path)
                .map_err(|e| format!("Failed to copy {} -> {}: {e}", src_path.display(), dst_path.display()))?;
        }
    }
    Ok(())
}

/// List all discovered task templates from the tasks/ directory.
/// Each subdirectory that contains a task.json is returned as a template.
#[tauri::command]
async fn list_task_templates(app: tauri::AppHandle) -> Result<Vec<serde_json::Value>, String> {
    let tasks_dir = resolve_tasks_dir(&app)?;
    let mut templates: Vec<serde_json::Value> = Vec::new();

    let entries = std::fs::read_dir(&tasks_dir)
        .map_err(|e| format!("Failed to read tasks dir: {e}"))?;

    for entry in entries {
        let entry = entry.map_err(|e| format!("Failed to read dir entry: {e}"))?;
        let path = entry.path();
        if !path.is_dir() {
            continue;
        }
        let task_json_path = path.join("task.json");
        if !task_json_path.exists() {
            continue;
        }
        let id = path
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .to_string();
        let content = std::fs::read_to_string(&task_json_path)
            .map_err(|e| format!("Failed to read {}: {e}", task_json_path.display()))?;
        let schema: serde_json::Value = serde_json::from_str(&content)
            .map_err(|e| format!("Failed to parse {}: {e}", task_json_path.display()))?;

        templates.push(serde_json::json!({
            "id": id,
            "path": path.to_string_lossy(),
            "schema": schema,
        }));
    }

    Ok(templates)
}

/// Read a file from within a task template directory.
#[tauri::command]
async fn read_task_entry(
    app: tauri::AppHandle,
    template_id: String,
    file_path: String,
) -> Result<String, String> {
    let tasks_dir = resolve_tasks_dir(&app)?;
    let full_path = tasks_dir.join(&template_id).join(&file_path);

    // Basic path traversal check
    let canonical_tasks = tasks_dir
        .canonicalize()
        .map_err(|e| format!("Failed to canonicalize tasks dir: {e}"))?;
    let canonical_file = full_path
        .canonicalize()
        .map_err(|e| format!("Failed to canonicalize file path: {e}"))?;
    if !canonical_file.starts_with(&canonical_tasks) {
        return Err("Path traversal not allowed".to_string());
    }

    std::fs::read_to_string(&canonical_file)
        .map_err(|e| format!("Failed to read file: {e}"))
}

/// A running task: either an external child process or an embedded runtime.
enum RunningTask {
    External(std::process::Child),
    Embedded(std::sync::Arc<std::sync::atomic::AtomicBool>),
}

/// Running tasks map.
struct TaskProcMap(HashMap<u64, RunningTask>);

/// Per-task log file writers. Each entry holds an open file handle for appending task output.
pub struct TaskLogWriters(pub Mutex<HashMap<u64, Arc<Mutex<std::fs::File>>>>);

/// Write a line to the task's log file (if a writer is registered).
pub fn write_task_log(app: &tauri::AppHandle, task_id: u64, stream: &str, line: &str) {
    if let Some(log_writers) = app.try_state::<TaskLogWriters>() {
        if let Ok(writers) = log_writers.0.lock() {
            if let Some(writer_arc) = writers.get(&task_id) {
                if let Ok(mut file) = writer_arc.lock() {
                    let prefix = if stream == "stderr" { "[ERR] " } else { "[OUT] " };
                    let _ = writeln!(file, "{prefix}{line}");
                }
            }
        }
    }
}

/// Tauri managed state: the API server port.
struct ApiPort(u16);

/// Tauri command: get the API server port.
#[tauri::command]
fn get_api_port(port: tauri::State<'_, ApiPort>) -> Result<u16, String> {
    Ok(port.0)
}

/// Tauri command: send an action-click event to the task's WebSocket connection.
#[tauri::command]
fn click_task_action(
    ws: tauri::State<'_, api_server::WsMap>,
    task_id: u64,
    action_id: String,
) -> Result<(), String> {
    let map = ws.0.lock().map_err(|e| e.to_string())?;
    if let Some(tx) = map.get(&task_id) {
        let msg = serde_json::json!({
            "type": "action_click",
            "action_id": action_id,
        })
        .to_string();
        tx.send(msg).map_err(|e| format!("WebSocket send failed: {e}"))?;
        Ok(())
    } else {
        Err(format!("No WebSocket connection for task {task_id}"))
    }
}

/// Tauri command: open a directory in the system file manager.
#[tauri::command]
fn open_task_output_dir(path: String) -> Result<(), String> {
    let p = std::path::Path::new(&path);
    if !p.exists() {
        std::fs::create_dir_all(p)
            .map_err(|e| format!("Failed to create directory: {e}"))?;
    }
    #[cfg(target_os = "linux")]
    {
        let _ = std::process::Command::new("xdg-open").arg(&path).spawn();
    }
    #[cfg(target_os = "macos")]
    {
        let _ = std::process::Command::new("open").arg(&path).spawn();
    }
    #[cfg(target_os = "windows")]
    {
        let _ = std::process::Command::new("explorer").arg(&path).spawn();
    }
    Ok(())
}

/// Resolve the command for a given runtime identifier.
fn runtime_command(runtime: &str) -> Vec<&'static str> {
    match runtime {
        "quickjs" => vec!["qjs"],
        "nodejs" => vec!["node"],
        "bunjs" => vec!["bun"],
        "python" => vec!["python3", "python"],
        "lua" => vec!["lua5.3", "lua"],
        "native" => vec![], // handled separately
        _ => vec![],
    }
}

/// Find the first available command from a list of candidates.
fn find_command(candidates: &[&'static str]) -> Option<String> {
    for cmd in candidates {
        if which::which(cmd).is_ok() {
            return Some(cmd.to_string());
        }
    }
    None
}

/// Tauri command: run a task script from a template.
/// Spawns the script as a child process with FOXBOX_API_PORT and FOXBOX_TASK_ID
/// environment variables set. Monitors the process and emits task-status events
/// when it exits.
#[tauri::command]
async fn run_task(
    app: tauri::AppHandle,
    task_id: u64,
    template_id: String,
    params: serde_json::Value,
) -> Result<(), String> {
    let tasks_dir = resolve_tasks_dir(&app)?;
    let task_dir = tasks_dir.join(&template_id);
    let task_json_path = task_dir.join("task.json");

    let content = std::fs::read_to_string(&task_json_path)
        .map_err(|e| format!("Failed to read task.json: {e}"))?;
    let schema: serde_json::Value = serde_json::from_str(&content)
        .map_err(|e| format!("Failed to parse task.json: {e}"))?;

    let runtime = schema["runtime"].as_str().unwrap_or("native").to_string();
    let entry = schema["entry"].as_str().unwrap_or("").to_string();
    let workdir = schema["workdir"].as_str().unwrap_or(".").to_string();
    let env_obj = schema.get("env").and_then(|v| v.as_object()).cloned();

    // ── Embedded runtimes (quickjs, lua) ──────────────────────────
    if runtime == "quickjs" || runtime == "lua" {
        let entry_path = task_dir.join(&entry);
        let _workdir_path = if std::path::Path::new(&workdir).is_absolute() {
            std::path::PathBuf::from(&workdir)
        } else {
            task_dir.join(&workdir)
        };

        // Resolve output dir for require_data_dir
        let output_dir = app.path().app_data_dir()
            .unwrap_or_else(|_| std::path::PathBuf::from("/tmp"))
            .join("task_output")
            .join(format!("{}", task_id));

        let ctx = embedded::HostContext::new(app.clone(), task_id, output_dir);

        // Store the cancellation token so stop_task can signal it
        {
            let proc_map = app.state::<Mutex<TaskProcMap>>();
            let mut guard = proc_map.lock().map_err(|e| e.to_string())?;
            guard.0.insert(task_id, RunningTask::Embedded(ctx.cancelled.clone()));
        }

        // Emit task-status: running
        let _ = app.emit("task-status", serde_json::json!({
            "task_id": task_id,
            "status": "running",
        }));

        // Create a default log file for this task
        {
            let log_dir = app.path().app_data_dir()
                .unwrap_or_else(|_| std::path::PathBuf::from("/tmp"))
                .join("task_logs");
            let _ = std::fs::create_dir_all(&log_dir);
            let log_path = log_dir.join(format!("{task_id}.log"));
            if let Ok(file) = std::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(&log_path)
            {
                let lw = app.state::<TaskLogWriters>();
                let mut writers = lw.0.lock().map_err(|e| e.to_string())?;
                writers.insert(task_id, Arc::new(Mutex::new(file)));
            }
        }

        let app_h = app.clone();
        let tid = task_id;
        let params_clone = params.clone();
        std::thread::spawn(move || {
            let result = if runtime == "lua" {
                embedded::lua::run_lua_script(&ctx, &entry_path, &params_clone)
            } else {
                embedded::js::run_js_script(&ctx, &entry_path, &params_clone)
            };

            // Remove from task map
            if let Ok(mut guard) = app_h.state::<Mutex<TaskProcMap>>().lock() {
                guard.0.remove(&tid);
            }

            let status_str = match result {
                Ok(()) => "completed",
                Err(e) => {
                    // Emit error as a log entry
                    let _ = app_h.emit("task-log", serde_json::json!({
                        "task_id": tid,
                        "stream": "stderr",
                        "data": &e,
                    }));
                    crate::write_task_log(&app_h, tid, "stderr", &e);
                    "failed"
                }
            };
            // Close log file handle
            if let Some(lw) = app_h.try_state::<TaskLogWriters>() {
                if let Ok(mut writers) = lw.0.lock() {
                    writers.remove(&tid);
                }
            }
            let _ = app_h.emit("task-status", serde_json::json!({
                "task_id": tid,
                "status": status_str,
            }));
        });

        return Ok(());
    }

    // ── External runtimes (python, nodejs, bunjs, native) ─────────

    // Build the command
    let mut cmd = if runtime == "native" {
        // For native runtime, the entry is the executable itself
        let entry_path = task_dir.join(&entry);
        let c = std::process::Command::new(&entry_path);
        // Make native executables executable
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            if let Ok(metadata) = std::fs::metadata(&entry_path) {
                let mut perms = metadata.permissions();
                perms.set_mode(perms.mode() | 0o755);
                let _ = std::fs::set_permissions(&entry_path, perms);
            }
        }
        c
    } else {
        let candidates = runtime_command(&runtime);
        let cmd_name = find_command(&candidates)
            .ok_or_else(|| format!("Runtime '{}' not found in PATH", runtime))?;
        let mut c = std::process::Command::new(&cmd_name);
        c.arg(task_dir.join(&entry));
        c
    };

    // Set working directory
    let workdir_path = if std::path::Path::new(&workdir).is_absolute() {
        std::path::PathBuf::from(&workdir)
    } else {
        task_dir.join(&workdir)
    };
    cmd.current_dir(&workdir_path);

    // Set environment variables from schema
    if let Some(env_map) = env_obj {
        for (key, val) in env_map {
            if let Some(val_str) = val.as_str() {
                // Replace {{param_key}} placeholders with form values
                let mut resolved = val_str.to_string();
                if let Some(params_obj) = params.as_object() {
                    for (pk, pv) in params_obj {
                        let placeholder = format!("{{{{{}}}}}", pk);
                        let replacement = match pv {
                            serde_json::Value::String(s) => s.clone(),
                            serde_json::Value::Number(n) => n.to_string(),
                            serde_json::Value::Bool(b) => b.to_string(),
                            _ => String::new(),
                        };
                        resolved = resolved.replace(&placeholder, &replacement);
                    }
                }
                cmd.env(key, resolved);
            }
        }
    }

    // Inject bundled hdc directories into PATH so tasks can find hdc
    // even when it's not in the system PATH.
    let mut hdc_dirs: Vec<std::path::PathBuf> = Vec::new();

    // 1. Deployed tools directory (app_data_dir/tools/bin/<platform>)
    if let Some(data_dir) = dirs::data_dir() {
        let deployed = data_dir.join("com.milkp.foxbox").join("tools").join("bin").join(BIN_PLATFORM);
        if deployed.is_dir() {
            hdc_dirs.push(deployed);
        }
    }
    // 2. Bundled bin directory (walk up from exe)
    if let Ok(exe) = std::env::current_exe() {
        if let Some(mut dir) = exe.parent() {
            for _ in 0..12 {
                let candidate = dir.join("bin").join(BIN_PLATFORM);
                if candidate.is_dir() {
                    hdc_dirs.push(candidate);
                    break;
                }
                dir = match dir.parent() {
                    Some(p) => p,
                    None => break,
                };
            }
        }
    }

    if !hdc_dirs.is_empty() {
        let existing_path = std::env::var("PATH").unwrap_or_default();
        let sep = if cfg!(windows) { ';' } else { ':' };
        let extra: String = hdc_dirs.iter()
            .map(|d| d.to_string_lossy().to_string())
            .collect::<Vec<_>>()
            .join(&sep.to_string());
        let new_path = if existing_path.is_empty() {
            extra
        } else {
            format!("{}{}{}", extra, sep, existing_path)
        };
        cmd.env("PATH", new_path);
    }

    // Set FoxBox-specific environment variables
    let api_port = app.state::<ApiPort>();
    cmd.env("FOXBOX_API_PORT", api_port.0.to_string());
    cmd.env("FOXBOX_TASK_ID", task_id.to_string());

    // Force unbuffered output for Python scripts (stdout is piped, not a TTY)
    cmd.env("PYTHONUNBUFFERED", "1");
    settings::current().write_proxy(&mut cmd);

    // Output template: pre-create a named folder and export it for scripts
    // (settings.json output.folder_template; empty = script-provided path).
    {
        let tmpl = settings::current().output.folder_template.clone();
        if !tmpl.is_empty() {
            let disp = schema.get("name").and_then(|v| v.as_str()).unwrap_or(&template_id);
            let dir = api_server::render_output_dir(&tmpl, disp, task_id);
            let base = std::env::current_exe()
                .ok()
                .and_then(|e| e.parent().map(|p| p.join("data").join("output")))
                .unwrap_or_else(|| std::path::PathBuf::from("data/output"));
            let full = base.join(&dir);
            if std::fs::create_dir_all(&full).is_ok() {
                cmd.env("FOXBOX_OUTPUT_DIR", &full);
            }
        }
    }

    // Pass params as JSON via env var for scripts that want structured access
    cmd.env("FOXBOX_TASK_PARAMS", params.to_string());

    // Also pass each param as FOXBOX_PARAM_<KEY> for convenience
    if let Some(params_obj) = params.as_object() {
        for (key, val) in params_obj {
            let env_key = format!("FOXBOX_PARAM_{}", key.to_uppercase().replace('-', "_"));
            let val_str = match val {
                serde_json::Value::String(s) => s.clone(),
                serde_json::Value::Number(n) => n.to_string(),
                serde_json::Value::Bool(b) => b.to_string(),
                _ => String::new(),
            };
            cmd.env(env_key, val_str);
        }
    }

    // Capture stdout/stderr and pipe to task log events
    cmd.stdout(std::process::Stdio::piped());
    cmd.stderr(std::process::Stdio::piped());

    // On Windows, prevent a console window from appearing
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = cmd.spawn()
        .map_err(|e| format!("Failed to spawn task: {e}"))?;

    // Take stdout/stderr before moving child into the map
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();

    // Store child process handle in the shared map
    {
        let proc_map = app.state::<Mutex<TaskProcMap>>();
        let mut guard = proc_map.lock().map_err(|e| e.to_string())?;
        guard.0.insert(task_id, RunningTask::External(child));
    }

    // Emit task-status: running
    let _ = app.emit("task-status", serde_json::json!({
        "task_id": task_id,
        "status": "running",
    }));

    // Create a default log file for this task (before set_output is called)
    {
        let log_dir = app.path().app_data_dir()
            .unwrap_or_else(|_| std::path::PathBuf::from("/tmp"))
            .join("task_logs");
        let _ = std::fs::create_dir_all(&log_dir);
        let log_path = log_dir.join(format!("{task_id}.log"));
        if let Ok(file) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&log_path)
        {
            let lw = app.state::<TaskLogWriters>();
            let mut writers = lw.0.lock().map_err(|e| e.to_string())?;
            writers.insert(task_id, Arc::new(Mutex::new(file)));
        }
    }

    // Forward stdout lines to task-log events and log file
    if let Some(stdout) = stdout {
        let app_h = app.clone();
        let tid = task_id;
        std::thread::spawn(move || {
            use std::io::BufRead;
            let reader = std::io::BufReader::new(stdout);
            for line in reader.lines() {
                match line {
                    Ok(text) => {
                        let _ = app_h.emit("task-log", serde_json::json!({
                            "task_id": tid,
                            "stream": "stdout",
                            "data": &text,
                        }));
                        write_task_log(&app_h, tid, "stdout", &text);
                    }
                    Err(_) => break,
                }
            }
        });
    }

    // Forward stderr lines to task-log events and log file
    if let Some(stderr) = stderr {
        let app_h = app.clone();
        let tid = task_id;
        std::thread::spawn(move || {
            use std::io::BufRead;
            let reader = std::io::BufReader::new(stderr);
            for line in reader.lines() {
                match line {
                    Ok(text) => {
                        let _ = app_h.emit("task-log", serde_json::json!({
                            "task_id": tid,
                            "stream": "stderr",
                            "data": &text,
                        }));
                        write_task_log(&app_h, tid, "stderr", &text);
                    }
                    Err(_) => break,
                }
            }
        });
    }

    // Monitor process exit: periodically check if the child has exited.
    // We use try_wait through the shared TaskProcMap.
    let app_h = app.clone();
    let tid = task_id;
    std::thread::spawn(move || {
        loop {
            std::thread::sleep(std::time::Duration::from_millis(500));
            let exit_status = {
                // Try to check the child status without blocking
                let state_ref = app_h.state::<Mutex<TaskProcMap>>();
                let mut proc_map = match state_ref.lock() {
                    Ok(g) => g,
                    Err(_) => break,
                };
                match proc_map.0.get_mut(&tid) {
                    Some(RunningTask::External(child)) => match child.try_wait() {
                        Ok(Some(status)) => Some(status.success()),
                        Ok(None) => None, // still running
                        Err(_) => Some(false),
                    },
                    Some(RunningTask::Embedded(_)) => None, // embedded tasks handle their own exit
                    None => break, // task was removed (killed)
                }
            };

            match exit_status {
                Some(success) => {
                    // Remove from map and emit status
                    {
                        let state_ref = app_h.state::<Mutex<TaskProcMap>>();
                        let mut proc_map = match state_ref.lock() {
                            Ok(g) => g,
                            Err(_) => return,
                        };
                        proc_map.0.remove(&tid);
                    }
                    // Close log file handle
                    if let Some(lw) = app_h.try_state::<TaskLogWriters>() {
                        if let Ok(mut writers) = lw.0.lock() {
                            writers.remove(&tid);
                        }
                    }
                    let status_str = if success { "completed" } else { "failed" };
                    let _ = app_h.emit("task-status", serde_json::json!({
                        "task_id": tid,
                        "status": status_str,
                    }));
                    break;
                }
                None => continue, // still running
            }
        }
    });

    Ok(())
}

/// Tauri command: stop a running task.
#[tauri::command]
fn stop_task(app: tauri::AppHandle, task_id: u64) -> Result<(), String> {
    let proc_map = app.state::<Mutex<TaskProcMap>>();
    let mut guard = proc_map.lock().map_err(|e| e.to_string())?;
    if let Some(task) = guard.0.remove(&task_id) {
        match task {
            RunningTask::External(mut child) => {
                let _ = child.kill();
                let _ = child.wait(); // reap zombie
            }
            RunningTask::Embedded(cancelled) => {
                // Signal the embedded runtime to stop
                cancelled.store(true, std::sync::atomic::Ordering::Relaxed);
            }
        }
        drop(guard); // release lock before emitting
        let _ = app.emit("task-status", serde_json::json!({
            "task_id": task_id,
            "status": "stopped",
        }));
        Ok(())
    } else {
        Err(format!("No running process for task {task_id}"))
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_dialog::init())
        .manage(Mutex::new(PtyMap(HashMap::new())))
        .manage(Mutex::new(TaskProcMap(HashMap::new())))
        .manage(TaskLogWriters(Mutex::new(HashMap::new())))
        .invoke_handler(tauri::generate_handler![
            list_devices,
            get_device_info,
            list_apps,
            launch_app,
            uninstall_app,
            run_hdc_shell,
            spawn_pty,
            list_shells,
            set_default_shell,
            get_default_shell,
            pty_write,
            pty_resize,
            kill_pty,
            get_pty_process_name,
            fetch_icons,
            get_icon_packs,
            set_icon_packs,
            get_app_data_dir,
            settings::get_settings,
            settings::save_settings,
            list_task_templates,
            read_task_entry,
            get_api_port,
            click_task_action,
            open_task_output_dir,
            run_task,
            stop_task,
        ])
        .setup(|app| {
            // Deploy tools (tasks/, bin/) to user data directory
            let tools_result = deploy_tools(app.handle());
            if let Err(e) = &tools_result {
                eprintln!("[FoxBox] Warning: tool deployment failed: {e}");
            }

            // Initialize icon cache database
            let app_data_dir = app.path().app_data_dir()
                .map_err(|e| format!("Failed to get app data dir: {e}"))?;
            std::fs::create_dir_all(&app_data_dir)
                .map_err(|e| format!("Failed to create app data dir: {e}"))?;
            let db_path = app_data_dir.join("icon_cache.db");
            let icon_cache = IconCache::new(&db_path)
                .map_err(|e| format!("Failed to initialize icon cache: {e}"))?;

            // Merge bundled seed database (if any) into the user's cache
            let db_version = app_data_dir.join("icon_cache.db.version");
            let seed_needs_merge = if db_path.is_file() {
                let current_ver = std::fs::read_to_string(&db_version)
                    .unwrap_or_default().trim().to_string();
                current_ver != APP_VERSION
            } else {
                true
            };
            if seed_needs_merge {
                if let Some(seed_path) = find_seed_db(app.handle()) {
                    if let Err(e) = icon_cache.merge_from(&seed_path) {
                        eprintln!("[FoxBox] Warning: seed DB merge failed: {e}");
                    }
                }
                let _ = std::fs::write(&db_version, APP_VERSION);
            }

            // Always patch invalid entries from seed DB
            if let Some(seed_path) = find_seed_db(app.handle()) {
                if let Err(e) = icon_cache.patch_from_seed(&seed_path) {
                    eprintln!("[FoxBox] Warning: seed DB patch failed: {e}");
                }
            }
            let icon_cache_arc = Arc::new(Mutex::new(icon_cache));
            app.manage(icon_cache_arc.clone());

            // Icon pack overlay (live, never persisted to the DB)
            let packs_arc = Arc::new(std::sync::Mutex::new(PackStore::default()));
            app.manage(packs_arc.clone());

            // App settings: preload cache from settings.json
            settings::init(app.handle());

            // Start the task API server (share icon cache for /icon/ endpoint)
            let ws_map = Arc::new(Mutex::new(HashMap::new()));
            let ws_map_clone = ws_map.clone();
            let app_handle_for_server = app.handle().clone();
            let packs_for_server = packs_arc.clone();

            let (port_tx, port_rx) = std::sync::mpsc::channel::<u16>();

            // Warm-up: reload registered icon packs (spawn foxpack) off the
            // main thread; the frontend refreshes on the completion event.
            let app_for_packs = app.handle().clone();
            let packs_for_load = packs_arc.clone();
            tauri::async_runtime::spawn_blocking(move || {
                let stats = reload_packs(&app_for_packs, &packs_for_load);
                let _ = app_for_packs.emit("icon-packs-loaded", stats);
            });

            tauri::async_runtime::spawn(async move {
                let port = api_server::start(app_handle_for_server, ws_map_clone, icon_cache_arc, packs_for_server).await;
                let _ = port_tx.send(port);
            });

            let api_port = port_rx
                .recv()
                .map_err(|e| format!("API server startup failed: {e}"))?;

            app.manage(ApiPort(api_port));
            app.manage(api_server::WsMap(ws_map));

            // Initialize task process map
            // (already managed above via .manage())

            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
