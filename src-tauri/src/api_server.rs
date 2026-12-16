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
