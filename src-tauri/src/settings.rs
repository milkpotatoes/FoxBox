//! App settings: `app_data/settings.json` persistence + proxy plumbing.
//!
//! Reconstructed from pre-incident build artifacts — the original source was
//! lost in the git incident. Shape evidence (incremental metadata field
//! tables): `Settings { appearance: AppearanceSettings { terminal_font,
//! terminal_font_size }, network: NetworkSettings { proxy_mode, proxy_url,
//! trust_invalid_certs }, output: OutputSettings { folder_template },
//! presets: PresetsSettings { apps } }`, plus methods
//! `Settings::load(&AppHandle)` / `Settings::write_proxy(&mut impl
//! ProxyEnv)` / `Settings::http_agent()` and lib.rs fragments
//! `strip_prefix("http://")` + `parse::<Authority>()` feeding `ureq` proxies.
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use tauri::Manager;

/// Environment target for proxy injection (portable-pty CommandBuilder,
/// std::process::Command, …).
pub trait ProxyEnv {
    fn set_env(&mut self, key: &str, value: &str);
}

impl ProxyEnv for std::process::Command {
    fn set_env(&mut self, key: &str, value: &str) {
        self.env(key, value);
    }
}

impl ProxyEnv for portable_pty::CommandBuilder {
    fn set_env(&mut self, key: &str, value: &str) {
        self.env(key, value);
    }
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct DeviceSettings {
    /// Device id preselected on startup ("" = none / remember last choice).
    pub default_device: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default)]
pub struct AppearanceSettings {
    /// Terminal font family (CSS font-family list member), e.g.
    /// "CaskaydiaCove NFM", "Hack Nerd Font", "MiSans VF".
    pub terminal_font: String,
    pub terminal_font_size: u8,
}

impl Default for AppearanceSettings {
    fn default() -> Self {
        Self { terminal_font: "CaskaydiaCove NFM".into(), terminal_font_size: 14 }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default)]
pub struct NetworkSettings {
    /// "system" (inherit env proxies) | "custom" (proxy_url) | "direct".
    pub proxy_mode: String,
    /// Custom proxy URL incl. scheme, e.g. http://127.0.0.1:7890.
    pub proxy_url: String,
    /// Accept self-signed / invalid TLS certificates (lab endpoints).
    pub trust_invalid_certs: bool,
}

impl Default for NetworkSettings {
    fn default() -> Self {
        Self { proxy_mode: "system".into(), proxy_url: String::new(), trust_invalid_certs: false }
    }
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct OutputSettings {
    /// Folder naming template for task output dirs; tokens {name} {date}
    /// {time} {id}; unknown tokens are dropped. Empty = script-provided path.
    pub folder_template: String,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct PresetsSettings {
    /// Preset app bundle names (quick-pick list).
    pub apps: Vec<String>,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    pub device: DeviceSettings,
    pub appearance: AppearanceSettings,
    pub network: NetworkSettings,
    pub output: OutputSettings,
    pub presets: PresetsSettings,
}

/// Process-wide cache so non-command paths (pty/task spawn, icon fetch)
/// can read without threading AppHandle everywhere.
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

impl Settings {
    pub fn load(app: &tauri::AppHandle) -> Settings {
        app.path()
            .app_data_dir()
            .ok()
            .and_then(|d| std::fs::read_to_string(d.join("settings.json")).ok())
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    }

    pub fn save(&self, app: &tauri::AppHandle) -> Result<(), String> {
        let dir = app.path().app_data_dir().map_err(|e| e.to_string())?;
        std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
        let j = serde_json::to_string_pretty(self).map_err(|e| e.to_string())?;
        std::fs::write(dir.join("settings.json"), j).map_err(|e| e.to_string())
    }

    /// Effective proxy URL per mode ("" = none). "system" inherits the
    /// parent http(s)_proxy environment variables.
    pub fn effective_proxy(&self) -> String {
        match self.network.proxy_mode.as_str() {
            "custom" => self.network.proxy_url.trim().to_string(),
            "system" => std::env::var("https_proxy")
                .or_else(|_| std::env::var("http_proxy"))
                .unwrap_or_default(),
            _ => String::new(),
        }
    }

    /// Write proxy env vars into a child-process environment.
    pub fn write_proxy<E: ProxyEnv>(&self, e: &mut E) {
        let proxy = self.effective_proxy();
        if proxy.is_empty() {
            return;
        }
        e.set_env("http_proxy", &proxy);
        e.set_env("https_proxy", &proxy);
        let no = std::env::var("no_proxy").unwrap_or_default();
        if !no.is_empty() {
            e.set_env("no_proxy", &no);
        }
    }

    /// ureq agent honoring proxy_mode/proxy_url + trust_invalid_certs (ureq 3).
    pub fn http_agent(&self) -> ureq::Agent {
        let mut b = ureq::Agent::config_builder()
            .timeout_global(Some(std::time::Duration::from_secs(10)));
        if self.network.trust_invalid_certs {
            b = b.tls_config(
                ureq::tls::TlsConfig::builder()
                    .disable_verification(true)
                    .build(),
            );
        }
        let proxy = self.effective_proxy();
        if !proxy.is_empty() {
            // Accept both scheme-qualified and bare-authority forms.
            let authority = proxy.strip_prefix("http://").unwrap_or(&proxy);
            match authority.parse::<ureq::http::Uri>() {
                Ok(uri) if uri.authority().is_some() => {
                    match ureq::Proxy::new(uri.authority().unwrap().as_str()) {
                        Ok(p) => b = b.proxy(Some(p)),
                        Err(e) => eprintln!("[FoxBox] bad proxy {proxy}: {e}"),
                    }
                }
                Ok(_) => eprintln!("[FoxBox] bad proxy {proxy}: missing authority"),
                Err(e) => eprintln!("[FoxBox] bad proxy {proxy}: {e}"),
            }
        }
        b.build().new_agent()
    }
}

#[tauri::command]
pub async fn get_settings() -> Settings {
    current()
}

#[tauri::command]
pub async fn save_settings(app: tauri::AppHandle, settings: Settings) -> Result<(), String> {
    settings.save(&app)?;
    put(&settings);
    eprintln!(
        "[FoxBox] settings saved (proxy_mode={}, proxy={})",
        settings.network.proxy_mode,
        if settings.effective_proxy().is_empty() { "off" } else { "on" }
    );
    Ok(())
}

/// Load + prime the process cache (called from setup).
pub fn init(app: &tauri::AppHandle) -> Settings {
    let s = Settings::load(app);
    put(&s);
    s
}

#[cfg(test)]
mod settings_tests {
    use super::*;

    struct Sink(Vec<(String, String)>);
    impl ProxyEnv for Sink {
        fn set_env(&mut self, k: &str, v: &str) {
            self.0.push((k.into(), v.into()));
        }
    }

    #[test]
    fn proxy_mode_semantics() {
        let mut s = Settings::default();
        s.network.proxy_mode = "direct".into();
        s.network.proxy_url = "http://x:1".into();
        assert_eq!(s.effective_proxy(), "");
        let mut sink = Sink(vec![]);
        s.write_proxy(&mut sink);
        assert!(sink.0.is_empty());

        s.network.proxy_mode = "custom".into();
        assert_eq!(s.effective_proxy(), "http://x:1");
        let mut sink = Sink(vec![]);
        s.write_proxy(&mut sink);
        assert_eq!(sink.0.len(), 2); // http_proxy + https_proxy (+ no_proxy only if inherited)
    }

    #[test]
    fn http_agent_accepts_proxy_forms() {
        // must not panic for any input shape
        for url in ["http://127.0.0.1:7890", "127.0.0.1:7890", "nonsense", ""] {
            let mut s = Settings::default();
            s.network.proxy_mode = "custom".into();
            s.network.proxy_url = url.into();
            s.network.trust_invalid_certs = true;
            let _ = s.http_agent();
        }
    }

    #[test]
    fn json_round_trip_partial_and_defaults() {
        let partial: Settings =
            serde_json::from_str(r#"{"network":{"proxy_mode":"custom","proxy_url":"http://p:1"}}"#)
                .unwrap();
        assert_eq!(partial.network.proxy_url, "http://p:1");
        assert_eq!(partial.appearance.terminal_font, "CaskaydiaCove NFM");
        assert_eq!(partial.appearance.terminal_font_size, 14);
        assert_eq!(partial.device.default_device, "");
    }
}
