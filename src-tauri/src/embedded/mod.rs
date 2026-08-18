pub mod lua;
pub mod js;

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use tauri::Emitter;

/// Context provided to embedded runtimes for communicating back to the host.
#[derive(Clone)]
pub struct HostContext {
    pub app: tauri::AppHandle,
    pub task_id: u64,
    pub output_dir: std::path::PathBuf,
    /// Cancellation token: set to true when the task should stop.
    pub cancelled: Arc<AtomicBool>,
    /// Accumulated actions for this task.
    actions: Arc<std::sync::Mutex<Vec<serde_json::Value>>>,
}

impl HostContext {
    pub fn new(app: tauri::AppHandle, task_id: u64, output_dir: std::path::PathBuf) -> Self {
        Self {
            app,
            task_id,
            output_dir,
            cancelled: Arc::new(AtomicBool::new(false)),
            actions: Arc::new(std::sync::Mutex::new(Vec::new())),
        }
    }

    /// Check if the task has been cancelled.
    #[allow(dead_code)]
    pub fn is_cancelled(&self) -> bool {
        self.cancelled.load(Ordering::Relaxed)
    }

    /// Emit a task-log event (stdout) and write to log file.
    pub fn log_stdout(&self, data: &str) {
        let _ = self.app.emit("task-log", serde_json::json!({
            "task_id": self.task_id,
            "stream": "stdout",
            "data": data,
        }));
        crate::write_task_log(&self.app, self.task_id, "stdout", data);
    }

    /// Emit a task-log event (stderr) and write to log file.
    pub fn log_stderr(&self, data: &str) {
        let _ = self.app.emit("task-log", serde_json::json!({
            "task_id": self.task_id,
            "stream": "stderr",
            "data": data,
        }));
        crate::write_task_log(&self.app, self.task_id, "stderr", data);
    }

    /// Flush accumulated actions to the UI as a task-actions event.
    fn flush_actions(&self) {
        let actions = {
            let mut guard = self.actions.lock().unwrap();
            std::mem::take(&mut *guard)
        };
        if !actions.is_empty() {
            let _ = self.app.emit("task-actions", serde_json::json!({
                "task_id": self.task_id,
                "actions": actions,
            }));
        }
    }
}

/// Report task progress to the UI.
/// `step` is a human-readable description of the current step.
/// `progress` is a 0–100 percentage (optional).
pub fn report_progress(ctx: &HostContext, step: &str, progress: Option<u32>) {
    let _ = ctx.app.emit("task-progress", serde_json::json!({
        "task_id": ctx.task_id,
        "step": step,
        "progress": progress,
    }));
}

/// Define a custom action button that appears in the task UI.
/// `id` is a unique identifier for the action.
/// `label` is the button text.
/// `icon` is an optional Material Symbols icon name.
pub fn define_action(ctx: &HostContext, id: &str, label: &str, icon: Option<&str>) {
    let action = serde_json::json!({
        "id": id,
        "label": label,
        "icon": icon,
    });
    {
        let mut guard = ctx.actions.lock().unwrap();
        guard.push(action);
    }
    ctx.flush_actions();
}

/// Get (or create) the data directory for this task.
/// Returns the path as a string.
pub fn require_data_dir(ctx: &HostContext) -> Result<String, String> {
    std::fs::create_dir_all(&ctx.output_dir)
        .map_err(|e| format!("Failed to create data dir: {e}"))?;
    ctx.output_dir.to_str()
        .map(|s| s.to_string())
        .ok_or_else(|| "Data dir path is not valid UTF-8".to_string())
}
