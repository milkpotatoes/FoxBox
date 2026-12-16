//! Embedded HTTP API server for task script communication.
//!
//! Endpoints:
//!   POST /api/task/:id/progress  — report step/progress
//!   POST /api/task/:id/output    — set output directory (auto-creates dir)
//!   POST /api/task/:id/actions   — register custom action buttons
//!   GET  /ws/task/:id            — WebSocket for receiving action clicks
//!
//! All updates are relayed to the frontend via Tauri events:
//!   task-progress, task-output, task-actions

use axum::{
    Router,
    extract::{Path, State, WebSocketUpgrade, ws::{Message, WebSocket}},
    response::IntoResponse,
    routing::{get, post},
    Json,
};
use futures_util::{SinkExt, StreamExt};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use tauri::{Emitter, Manager};
use tokio::sync::mpsc;

use crate::IconCache;
use crate::TaskLogWriters;

/// Shared WebSocket connection map, also accessed by Tauri commands.
pub struct WsMap(pub Arc<Mutex<HashMap<u64, mpsc::UnboundedSender<String>>>>);

/// Axum shared state.
pub struct AppState {
    pub app: tauri::AppHandle,
    pub ws_map: Arc<Mutex<HashMap<u64, mpsc::UnboundedSender<String>>>>,
    pub icon_cache: Arc<Mutex<IconCache>>,
    /// Live icon-pack overlay; takes precedence over the DB at serve time.
    /// Pack icons are deliberately never persisted into the SQLite cache.
    pub packs: Arc<Mutex<crate::PackStore>>,
}

// ── Request / response types ──────────────────────────────────

#[derive(Deserialize)]
struct ProgressBody {
    step: Option<String>,
    progress: Option<u32>,
}

#[derive(Deserialize)]
struct OutputBody {
    path: String,
}

#[derive(Deserialize, Serialize, Clone, Debug)]
pub struct ActionDef {
    pub id: String,
    pub label: String,
    #[serde(default)]
    pub icon: Option<String>,
}

#[derive(Deserialize)]
struct ActionsBody {
    actions: Vec<ActionDef>,
}

// ── HTTP handlers ─────────────────────────────────────────────

async fn report_progress(
    Path(task_id): Path<u64>,
    State(state): State<Arc<AppState>>,
    Json(body): Json<ProgressBody>,
) -> Json<serde_json::Value> {
    let _ = state.app.emit("task-progress", serde_json::json!({
        "task_id": task_id,
        "step": body.step,
        "progress": body.progress,
    }));
    Json(serde_json::json!({"ok": true}))
}

async fn set_output(
    Path(task_id): Path<u64>,
    State(state): State<Arc<AppState>>,
    Json(body): Json<OutputBody>,
) -> Json<serde_json::Value> {
    let _ = std::fs::create_dir_all(&body.path);

    // Open a log file in the output directory for this task
    let log_path = std::path::Path::new(&body.path).join("task.log");
    if let Ok(file) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_path)
    {
        if let Some(log_writers) = state.app.try_state::<TaskLogWriters>() {
            if let Ok(mut writers) = log_writers.0.lock() {
                writers.insert(task_id, Arc::new(Mutex::new(file)));
            }
        }
    }

    let _ = state.app.emit("task-output", serde_json::json!({
        "task_id": task_id,
        "path": body.path,
    }));
    Json(serde_json::json!({"ok": true}))
}

// ── Output-path template rendering (reconstructed) ─────────────

/// Sanitize a display name for use inside a folder token: strip path
/// separators / reserved chars / control chars, trim, and cap length.
fn sanitize_display_name(name: &str) -> String {
    let mut out: String = name
        .chars()
        .filter(|c| !matches!(c, '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|'))
        .filter(|c| !c.is_control())
        .collect();
    while out.starts_with('.') || out.starts_with(' ') {
        out.remove(0);
    }
    while out.ends_with('.') || out.ends_with(' ') {
        out.pop();
    }
    const CAP: usize = 60;
    if out.chars().count() > CAP {
        out = out.chars().take(CAP).collect();
    }
    out
}

/// Render the output folder for a task from a template with tokens
/// {name} {date} {time} {id}; unknown tokens drop, empty template = "".
/// Result gets a "-<task_id>" suffix unless the template already
/// embeds {id} (dir_named_after_task_folder_plus_suffix).
pub(crate) fn render_output_dir(template: &str, display_name: &str, task_id: u64) -> String {
    if template.trim().is_empty() {
        return String::new();
    }
    let now = chrono_free_now();
    let has_id = template.contains("{id}");
    let mut out = String::new();
    let mut rest = template;
    while let Some(i) = out_reserve(rest) {
        let (pre, tail) = rest.split_at(i);
        out.push_str(pre);
        let end = match tail.find('}') {
            Some(e) => e,
            None => break,
        };
        let token = &tail[1..end];
        match token {
            "name" => out.push_str(&sanitize_display_name(display_name)),
            "date" => out.push_str(&now.0),
            "time" => out.push_str(&now.1),
            "id" => out.push_str(&task_id.to_string()),
            _ => {} // unknown tokens are dropped
        }
        rest = &tail[end + 1..];
    }
    out.push_str(rest);
    let dir = sanitize_display_name(&out);
    if dir.is_empty() {
        return format!("task-{task_id}");
    }
    if has_id { dir } else { format!("{dir}-{task_id}") }
}

fn out_reserve(s: &str) -> Option<usize> {
    s.find('{')
}

/// Current local-ish date/time strings without pulling a datetime crate:
/// epoch-based UTC (fine for folder stamps).
fn chrono_free_now() -> (String, String) {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs() as i64;
    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    // civil-from-days (Howard Hinnant algorithm)
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if m <= 2 { y + 1 } else { y };
    (
        format!("{y:04}-{:02}-{d:02}", m),
        format!("{:02}:{:02}:{:02}", rem / 3600, (rem % 3600) / 60, rem % 60),
    )
}

#[cfg(test)]
mod output_path_tests {
    use super::*;

    #[test]
    fn template_expands_core_variables() {
        let dir = render_output_dir("{name}-{id}", "Cold Start", 42);
        assert_eq!(dir, "Cold Start-42");
    }

    #[test]
    fn template_date_time_formats() {
        let dir = render_output_dir("{date}T{time}-{id}", "x", 1);
        // YYYY-MM-DDTHH:MM:SS-1
        assert_eq!(dir.chars().nth(4), Some('-'));
        assert!(dir.ends_with("-1"));
    }

    #[test]
    fn template_unknown_tokens_dropped() {
        let dir = render_output_dir("a{bogus}b-{id}", "n", 7);
        assert_eq!(dir, "ab-7");
    }

    #[test]
    fn dir_named_after_task_folder_plus_suffix() {
        // template without {id} gets the id suffix appended
        assert_eq!(render_output_dir("{name}", "snap", 9), "snap-9");
    }

    #[test]
    fn display_name_is_sanitized() {
        assert_eq!(sanitize_display_name("a/b\\c:d*e"), "abcde");
        assert_eq!(render_output_dir("{name}-{id}", "../../evil", 3), "evil-3");
    }

    #[test]
    fn long_names_are_capped() {
        let long = "x".repeat(200);
        let dir = render_output_dir("{name}", &long, 1);
        // capped display + "-1" suffix
        assert!(dir.chars().count() <= 60 + 2, "len {}", dir.chars().count());
    }

    #[test]
    fn empty_template_disables() {
        assert_eq!(render_output_dir("", "n", 1), "");
    }
}

async fn register_actions(
    Path(task_id): Path<u64>,
    State(state): State<Arc<AppState>>,
    Json(body): Json<ActionsBody>,
) -> Json<serde_json::Value> {
    let _ = state.app.emit("task-actions", serde_json::json!({
        "task_id": task_id,
        "actions": body.actions,
    }));
    Json(serde_json::json!({"ok": true}))
}

// ── Icon serving handler ────────────────────────────────────────

async fn serve_icon(
    Path(bundle_name): Path<String>,
    State(state): State<Arc<AppState>>,
) -> impl IntoResponse {
    // Pack overlay first: an explicitly chosen pack wins over device-fetched
    // defaults (launcher semantics). Falls back to the SQLite cache.
    {
        let packs = state.packs.lock().unwrap();
        if let Some((bytes, mime, _)) = packs.get(&bundle_name) {
            return (
                [(axum::http::header::CONTENT_TYPE, mime.to_string())],
                bytes.to_vec(),
            ).into_response();
        }
    }
    let cache = state.icon_cache.lock().unwrap();
    match cache.get_blob(&bundle_name) {
        Some((blob, mime)) => (
            [(axum::http::header::CONTENT_TYPE, mime)],
            blob,
        ).into_response(),
        None => axum::http::StatusCode::NOT_FOUND.into_response(),
    }
}

// ── WebSocket handler ─────────────────────────────────────────

async fn ws_upgrade(
    ws: WebSocketUpgrade,
    Path(task_id): Path<u64>,
    State(state): State<Arc<AppState>>,
) -> impl IntoResponse {
    ws.on_upgrade(move |socket| handle_ws(socket, task_id, state))
}

async fn handle_ws(socket: WebSocket, task_id: u64, state: Arc<AppState>) {
    let (mut ws_sink, mut ws_stream) = socket.split();
    let (tx, mut rx) = mpsc::unbounded_channel::<String>();

    // Store the sender channel so Tauri commands can push messages
    {
        let mut map = state.ws_map.lock().unwrap();
        map.insert(task_id, tx);
    }

    // Forward channel → WebSocket
    let sink_task = tokio::spawn(async move {
        while let Some(msg) = rx.recv().await {
            if ws_sink.send(Message::Text(msg.into())).await.is_err() {
                break;
            }
        }
    });

    // Read incoming WebSocket messages (detect close)
    let stream_task = tokio::spawn(async move {
        while let Some(Ok(msg)) = ws_stream.next().await {
            if matches!(msg, Message::Close(_)) {
                break;
            }
        }
    });

    tokio::select! {
        _ = sink_task => {},
        _ = stream_task => {},
    }

    // Clean up
    state.ws_map.lock().unwrap().remove(&task_id);
}

// ── Server startup ────────────────────────────────────────────

/// Start the API server on a random port. Returns the port number.
pub async fn start(
    app: tauri::AppHandle,
    ws_map: Arc<Mutex<HashMap<u64, mpsc::UnboundedSender<String>>>>,
    icon_cache: Arc<Mutex<IconCache>>,
    packs: Arc<Mutex<crate::PackStore>>,
) -> u16 {
    let state = Arc::new(AppState {
        app,
        ws_map,
        icon_cache,
        packs,
    });

    let router = Router::new()
        .route("/api/task/:id/progress", post(report_progress))
        .route("/api/task/:id/output", post(set_output))
        .route("/api/task/:id/actions", post(register_actions))
        .route("/ws/task/:id", get(ws_upgrade))
        .route("/icon/:bundle_name", get(serve_icon))
        .with_state(state);

    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .expect("Failed to bind API server");
    let port = listener.local_addr().unwrap().port();

    tokio::spawn(async move {
        axum::serve(listener, router).await.expect("API server error");
    });

    port
}
