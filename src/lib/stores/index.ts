import { writable, derived } from "svelte/store";
import type { DeviceInfo, AppInfo, TaskInfo, BottomTab, LogEntry, TaskSchema, TaskTemplate, TaskFormValues, TaskAction } from "$lib/types";
import { listen } from "@tauri-apps/api/event";
import { invoke } from "@tauri-apps/api/core";

// Selected devices (multi-select)
export const selectedDevices = writable<DeviceInfo[]>([]);

// Device list
export const devices = writable<DeviceInfo[]>([]);

// App list for selected device
export const apps = writable<AppInfo[]>([]);

// App list loading state
export const appsLoading = writable(false);

// App list filter
export const appFilter = writable<"all" | "launchable" | "system">("launchable");

// Selected apps (bundle_name set)
export const selectedApps = writable<Set<string>>(new Set());

// Task list
export const tasks = writable<TaskInfo[]>([]);

// Active bottom tab
export const activeTab = writable<BottomTab>("start");

// Log entries
export const logs = writable<LogEntry[]>([]);

// Is bottom panel collapsed
export const bottomCollapsed = writable(false);

// Pending terminal command: when set, BottomPanel will create a new terminal and run this command
export const pendingTerminalCommand = writable<string | null>(null);

// Task form values and schema
export const taskFormValues = writable<TaskFormValues>({});
export const taskSchema = writable<TaskSchema | null>(null);
export const taskTemplates = writable<TaskTemplate[]>([]);
export const logSource = writable<"internal" | number>("internal");
export const taskLogs = writable<LogEntry[]>([]);

// API server port (set once on app startup)
export const apiPort = writable<number | null>(null);

// Auto-incrementing task ID counter
let _nextTaskId = 1;
export function nextTaskId(): number {
  return _nextTaskId++;
}

// Initialize API: fetch port and set up event listeners
export async function initTaskApi() {
  try {
    const port = await invoke<number>("get_api_port");
    apiPort.set(port);
  } catch (e) {
    console.error("Failed to get API port:", e);
  }

  // Listen for task-progress events from the backend
  listen<{ task_id: number; step?: string; progress?: number }>("task-progress", (event) => {
    const { task_id, step, progress } = event.payload;
    tasks.update(($tasks) =>
      $tasks.map((t) =>
        t.id === task_id
          ? { ...t, ...(step != null ? { step } : {}), ...(progress != null ? { progress } : {}) }
          : t
      )
    );
  });

  // Listen for task-output events
  listen<{ task_id: number; path: string }>("task-output", (event) => {
    const { task_id, path } = event.payload;
    tasks.update(($tasks) =>
      $tasks.map((t) => (t.id === task_id ? { ...t, output_dir: path } : t))
    );
  });

  // Listen for task-actions events
  listen<{ task_id: number; actions: TaskAction[] }>("task-actions", (event) => {
    const { task_id, actions } = event.payload;
    tasks.update(($tasks) =>
      $tasks.map((t) => (t.id === task_id ? { ...t, actions } : t))
    );
  });

  // Listen for task-status events (running/completed/failed)
  listen<{ task_id: number; status: TaskInfo["status"] }>("task-status", (event) => {
    const { task_id, status } = event.payload;
    tasks.update(($tasks) =>
      $tasks.map((t) => {
        if (t.id !== task_id) return t;
        // Clear custom actions when task is no longer running
        const actions = (status === "completed" || status === "failed" || status === "stopped") ? [] : t.actions;
        return { ...t, status, actions };
      })
    );
    // Write to internal logs for lifecycle events
    const level: LogEntry["level"] = status === "failed" ? "ERROR" : status === "completed" ? "SUCCESS" : "INFO";
    const labels: Record<string, string> = {
      running: "启动",
      completed: "完成",
      failed: "失败",
      stopped: "已停止",
    };
    const entry: LogEntry = {
      timestamp: new Date().toLocaleTimeString(),
      level,
      message: `#${task_id} ${labels[status] ?? status}`,
    };
    logs.update(($logs) => [...$logs.slice(-500), entry]);
  });

  // Listen for task-log events (stdout/stderr from task scripts)
  listen<{ task_id: number; stream: string; data: string }>("task-log", (event) => {
    const { task_id, stream, data } = event.payload;
    const level: LogEntry["level"] = stream === "stderr" ? "ERROR" : "INFO";
    const entry: LogEntry = {
      timestamp: new Date().toLocaleTimeString(),
      level,
      message: data,
      task_id,
    };
    taskLogs.update(($taskLogs) => [...$taskLogs.slice(-1000), entry]);
  });
}

// Selected task
export const selectedTask = derived(tasks, ($tasks) =>
  $tasks.find((t) => t.status === "running") ?? null
);
