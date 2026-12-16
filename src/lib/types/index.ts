/** Icon-pack registry entry (mirrors Rust PackDef; "type" is the serde tag) */
export interface PackDef {
  name: string;
  type: "archive" | "executable" | "command";
  res_path: string;
  exe_path: string;
  command: string[];
  args: string[];
  env: Record<string, string>;
  allow_exec: boolean;
  enabled: boolean;
  added_at: number;
  bundles: number;
}

export interface PackResult {
  name: string;
  status: "ok" | "disabled" | "missing" | "needs_confirmation" | "error";
  bundles?: number;
  error?: string;
}

export interface DeviceInfo {
  id: string;
  name: string;
  model?: string;
  state: "online" | "offline" | "unauthorized";
}

export interface AppInfo {
  bundle_name: string;
  app_name: string;
  version: string;
  is_system: boolean;
  is_launchable: boolean;
  module_name: string;
  icon_url: string;
  /** How many selected devices have this app installed */
  device_count?: number;
}

export interface TaskAction {
  id: string;
  label: string;
  icon?: string;
}

export interface TaskInfo {
  id: number;
  name: string;
  status: "pending" | "running" | "completed" | "failed" | "stopped";
  duration: string;
  device_id?: string;
  created_at: string;
  step?: string;          // Current step description
  progress?: number;      // 0–100 percentage
  output_dir?: string;    // Task output directory
  template_id?: string;   // Template used
  actions?: TaskAction[];
}

export type BottomTab = "start" | "terminal" | "log";

export interface TaskParamDef {
  key: string;
  label: string;
  type: "string" | "number" | "boolean" | "select" | "path" | "device" | "app";
  required?: boolean;
  description?: string;
  options?: string[];
  default?: string | number | boolean;
}

export type TaskRuntime = "quickjs" | "nodejs" | "bunjs" | "python" | "lua" | "native";

export interface TaskSchema {
  name: string;
  description?: string;
  runtime: TaskRuntime;
  entry: string;
  workdir: string;
  env: Record<string, string>;
  params: TaskParamDef[];
}

export interface TaskTemplate {
  id: string;           // folder name, e.g. "ui-automation"
  path: string;         // absolute path to the task folder
  schema: TaskSchema;
}

export interface LogEntry {
  timestamp: string;
  level: "INFO" | "WARN" | "ERROR" | "DEBUG" | "SUCCESS";
  message: string;
  task_id?: number;
}

export type TaskFormValues = Record<string, string | number | boolean>;

export interface ShellProfile {
  path: string;
  name: string;
  is_default: boolean;
}
