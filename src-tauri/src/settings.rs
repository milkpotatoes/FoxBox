//! App settings persisted as app_data_dir/settings.json.
//!
//! Reconstructed from the pre-incident build's exported symbols
//! (`foxbox_lib::settings::{Settings, get_settings, save_settings}`,
//! field `proxy_url`) — the original source was lost in the git incident.
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use tauri::Manager;

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    /// Upstream proxy for icon/gallery HTTP requests, e.g. http://127.0.0.1:7890.
    /// Also exported as http_proxy/https_proxy to pty/task child processes.
    pub proxy_url: String,
    /// Comma-separated host suffixes exempt from the proxy.
    pub no_proxy: String,
    /// Global timeout for icon fetch requests, seconds (0 = default 10).
    pub icon_timeout_secs: u64,
    /// Show the embedded terminal on startup.
    pub terminal_on_start: bool,
}

/// Process-wide cache so non-command code paths (pty/task spawn, icon fetch)
/// can read settings without threading AppHandle everywhere.
static CACHED: Mutex<Option<Settings>> = Mutex::new(None);

pub fn current() -> Settings {
    CACHED
        .lock()
        .ok()
        .and_then(|g| g.clone())
        .unwrap_or_default()
}

pub fn put(s: &Settings) {
    if let Ok(mut g) = CACHED.lock() {
        *g = Some(s.clone());
    }
}

fn settings_path(app: &tauri::AppHandle) -> Option<std::path::PathBuf> {
    app.path().app_data_dir().ok().map(|d| d.join("settings.json"))
}

pub fn load(app: &tauri::AppHandle) -> Settings {
    settings_path(app)
        .and_then(|p| std::fs::read_to_string(p).ok())
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

pub fn save(app: &tauri::AppHandle, s: &Settings) -> Result<(), String> {
    let p = settings_path(app).ok_or("no app data dir")?;
    if let Some(dir) = p.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let j = serde_json::to_string_pretty(s).map_err(|e| e.to_string())?;
    std::fs::write(&p, j).map_err(|e| format!("write settings.json: {e}"))
}

/// Proxy environment pairs to inject into child processes; empty when no
/// proxy is configured.
pub fn proxy_env(s: &Settings) -> Vec<(String, String)> {
    let mut v = Vec::new();
    if !s.proxy_url.trim().is_empty() {
        v.push(("http_proxy".to_string(), s.proxy_url.clone()));
        v.push(("https_proxy".to_string(), s.proxy_url.clone()));
        if !s.no_proxy.trim().is_empty() {
            v.push(("no_proxy".to_string(), s.no_proxy.clone()));
        }
    }
    v
}

/// HTTP agent honoring proxy + icon timeout (ureq 3).
pub fn http_agent(s: &Settings) -> ureq::Agent {
    let secs = if s.icon_timeout_secs == 0 { 10 } else { s.icon_timeout_secs };
    let mut b = ureq::Agent::config_builder().timeout_global(Some(std::time::Duration::from_secs(secs)));
    if !s.proxy_url.trim().is_empty() {
        match ureq::Proxy::new(s.proxy_url.trim()) {
            Ok(p) => b = b.proxy(Some(p)),
            Err(e) => eprintln!("[FoxBox] invalid proxy_url {:?}: {e}", s.proxy_url),
        }
    }
    b.build().new_agent()
}

#[tauri::command]
pub async fn get_settings() -> Settings {
    current()
}

#[tauri::command]
pub async fn save_settings(app: tauri::AppHandle, settings: Settings) -> Result<(), String> {
    save(&app, &settings)?;
    put(&settings);
    eprintln!("[FoxBox] settings saved (proxy={})", if settings.proxy_url.is_empty() { "off" } else { "on" });
    Ok(())
}

#[cfg(test)]
mod settings_tests {
    use super::*;

    #[test]
    fn proxy_env_only_when_configured() {
        assert!(proxy_env(&Settings::default()).is_empty());
        let s = Settings {
            proxy_url: "http://127.0.0.1:7890".into(),
            no_proxy: "localhost".into(),
            ..Default::default()
        };
        let pairs = proxy_env(&s);
        assert_eq!(pairs.len(), 3);
        assert!(pairs.iter().any(|(k, _)| k == "no_proxy"));
    }

    #[test]
    fn serde_round_trip_with_defaults() {
        let s = Settings { icon_timeout_secs: 7, ..Default::default() };
        let j = serde_json::to_string(&s).unwrap();
        let back: Settings = serde_json::from_str(&j).unwrap();
        assert_eq!(back.icon_timeout_secs, 7);
        // partial json (older file) still parses
        let partial: Settings = serde_json::from_str(r#"{"proxy_url":"http://p:1"}"#).unwrap();
        assert_eq!(partial.proxy_url, "http://p:1");
        assert_eq!(partial.icon_timeout_secs, 0);
    }
}
