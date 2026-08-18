<script lang="ts">
  import { tasks, taskLogs, logSource } from "$lib/stores";
  import type { TaskInfo } from "$lib/types";
  import Icon from "./Icon.svelte";
  import { invoke } from "@tauri-apps/api/core";

  // Parse label with icon syntax: {icon_name} or {style:icon_name}
  function parseLabel(label: string): { type: "icon" | "text"; value: string; style?: string }[] {
    const parts: { type: "icon" | "text"; value: string; style?: string }[] = [];
    const regex = /\{(filled|outlined|thin|light|bold|grade-200|grade-negative|filled-bold|filled-grade-200):([^}]+)\}|\{([^}]+)\}/g;
    let lastIndex = 0;
    let match: RegExpExecArray | null;
    while ((match = regex.exec(label)) !== null) {
      if (match.index > lastIndex) {
        parts.push({ type: "text", value: label.slice(lastIndex, match.index) });
      }
      if (match[1] && match[2]) {
        parts.push({ type: "icon", value: match[2], style: match[1] });
      } else if (match[3]) {
        parts.push({ type: "icon", value: match[3], style: "filled" });
      }
      lastIndex = regex.lastIndex;
    }
    if (lastIndex < label.length) {
      parts.push({ type: "text", value: label.slice(lastIndex) });
    }
    return parts.length > 0 ? parts : [{ type: "text", value: label }];
  }

  function iconStyleClass(style?: string): string {
    if (!style || style === "filled") return "material-symbols-filled";
    return `material-symbols-${style}`;
  }

  type FilterKey = "all" | "running" | "done";

  let filter = $state<FilterKey>("all");

  function formatTime(iso: string): string {
    const d = new Date(iso);
    const pad = (n: number) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function statusLabel(s: TaskInfo["status"]): string {
    const map: Record<TaskInfo["status"], string> = {
      pending: "等待中",
      running: "运行中",
      completed: "已完成",
      failed: "失败",
      stopped: "已停止",
    };
    return map[s];
  }

  function progressColor(status: TaskInfo["status"]): string {
    const map: Record<TaskInfo["status"], string> = {
      running: "var(--accent)",
      completed: "var(--success)",
      failed: "var(--error)",
      pending: "var(--warning)",
      stopped: "var(--text-muted)",
    };
    return map[status];
  }

  const filtered = $derived.by(() => {
    let list = [...$tasks].reverse();
    if (filter === "running") list = list.filter((t) => t.status === "pending" || t.status === "running");
    else if (filter === "done") list = list.filter((t) => t.status === "completed" || t.status === "failed");
    return list;
  });

  function removeTask(id: number) {
    $tasks = $tasks.filter((t) => t.id !== id);
    $taskLogs = $taskLogs.filter((e) => e.task_id !== id);
    if ($logSource === id) $logSource = "internal";
  }

  async function stopTask(id: number) {
    try {
      await invoke("stop_task", { taskId: id });
    } catch (e) {
      console.error("Failed to stop task:", e);
      // Even if the backend fails (e.g. process already exited), update locally
      $tasks = $tasks.map((t) =>
        t.id === id ? { ...t, status: "stopped" as const, step: "已停止" } : t
      );
    }
  }

  async function openOutputDir(path: string) {
    try {
      await invoke("open_task_output_dir", { path });
    } catch (e) {
      console.error("Failed to open directory:", e);
    }
  }

  async function clickAction(taskId: number, actionId: string) {
    try {
      await invoke("click_task_action", { taskId, actionId });
    } catch (e) {
      console.error("Failed to send action click:", e);
    }
  }
</script>

<div class="right-panel">
  <div class="panel-header">
    <h3>任务</h3>
    <div class="header-right">
      <div class="filter-group">
        <button class="filter-btn" class:active={filter === "all"} onclick={() => (filter = "all")}>全部</button>
        <button class="filter-btn" class:active={filter === "running"} onclick={() => (filter = "running")}>运行中</button>
        <button class="filter-btn" class:active={filter === "done"} onclick={() => (filter = "done")}>已完成</button>
      </div>
      <span class="task-count">{filtered.length}</span>
    </div>
  </div>

  <div class="panel-body">
    {#if filtered.length === 0}
      <div class="empty-state">
        <Icon name="assignment" size={32} class="icon" />
        <span>暂无任务</span>
      </div>
    {:else}
      {#each filtered as task (task.id)}
        <div class="task-card">
          <!-- Row 1: name | status badge | #id -->
          <div class="task-row task-row-top">
            <span class="task-name" title={task.name}>
              {#each parseLabel(task.name) as part}
                {#if part.type === "icon"}
                  <Icon name={part.value} size={13} class={iconStyleClass(part.style)} />
                {:else}
                  {part.value}
                {/if}
              {/each}
            </span>
            <span class="badge {task.status}">{statusLabel(task.status)}</span>
            <span class="task-id">#{task.id}</span>
          </div>

          <!-- Row 2: creation time -->
          <div class="task-row">
            <span class="task-time">{formatTime(task.created_at)}</span>
          </div>

          <!-- Row 3 (optional): step + progress% -->
          {#if task.step != null || task.progress != null}
            <div class="task-row task-row-progress-info">
              <span class="task-step">{task.step ?? ""}</span>
              {#if task.progress != null}
                <span class="task-pct">{task.progress}%</span>
              {/if}
            </div>
          {/if}

          <!-- Row 4 (optional): progress bar -->
          {#if task.progress != null}
            <div class="progress-bar">
              <div
                class="progress-fill"
                style="width: {task.progress}%; background: {progressColor(task.status)}"
              ></div>
            </div>
          {/if}

          <!-- Row 5: custom task actions -->
          {#if task.actions && task.actions.length > 0}
            <div class="task-row task-row-custom-actions">
              {#each task.actions as action (action.id)}
                <button class="btn-ghost btn-action" onclick={() => clickAction(task.id, action.id)} title={action.label}>
                  {#if action.icon}
                    <Icon name={action.icon} size={14} />
                  {/if}
                  <span>{action.label}</span>
                </button>
              {/each}
            </div>
          {/if}

          <!-- Row 6: action buttons -->
          <div class="task-row task-row-actions">
            <div class="actions-left">
              <button class="btn-ghost" onclick={() => removeTask(task.id)} title="移除">
                <Icon name="delete" size={14} />
                <span>移除</span>
              </button>
              {#if task.status === "running"}
                <button class="btn-ghost btn-error" onclick={() => stopTask(task.id)} title="停止">
                  <Icon name="stop_circle" size={14} />
                  <span>停止</span>
                </button>
              {/if}
            </div>
            <div class="actions-right">
              {#if task.output_dir}
                <button class="btn-ghost" onclick={() => openOutputDir(task.output_dir!)} title={task.output_dir}>
                  <Icon name="folder_open" size={14} />
                  <span>打开目录</span>
                </button>
              {/if}
            </div>
          </div>
        </div>
      {/each}
    {/if}
  </div>
</div>

<style>
  /* Header right section */
  .header-right {
    display: flex;
    align-items: center;
    gap: 8px;
  }

  /* Filter group — matches components.css pattern */
  .filter-group {
    display: flex;
    gap: 0;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    overflow: hidden;
  }

  .filter-btn {
    padding: 3px 8px;
    font-size: 11px;
    color: var(--text-secondary);
    background: var(--bg-surface-light);
    border: none;
    border-right: 1px solid var(--border);
    cursor: pointer;
    transition: all var(--transition-fast);
    font-family: var(--font-sans);
  }

  .filter-btn:last-child {
    border-right: none;
  }

  .filter-btn:hover {
    color: var(--text-primary);
    background: var(--bg-surface-hover);
  }

  .filter-btn.active {
    color: var(--accent);
    background: var(--accent-dim);
  }

  /* Task count badge */
  .task-count {
    font-size: 11px;
    color: var(--text-muted);
    font-family: var(--font-mono);
  }

  /* Task card */
  .task-card {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 10px 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--bg-surface-light);
    margin-bottom: 6px;
    transition: border-color var(--transition-fast);
  }

  .task-card:hover {
    border-color: var(--border-light);
  }

  /* Generic row */
  .task-row {
    display: flex;
    align-items: center;
  }

  /* Row 1: name + badge + id */
  .task-row-top {
    gap: 6px;
  }

  .task-name {
    font-size: 13px;
    font-weight: 600;
    color: var(--text-primary);
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    display: inline-flex;
    align-items: center;
    gap: 3px;
  }

  .badge {
    display: inline-flex;
    align-items: center;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 500;
    border-radius: 10px;
    white-space: nowrap;
    flex-shrink: 0;
  }

  .badge.running {
    background: var(--accent-dim);
    color: var(--accent);
  }

  .badge.pending {
    background: var(--warning-dim);
    color: var(--warning);
  }

  .badge.completed {
    background: var(--success-dim);
    color: var(--success);
  }

  .badge.failed {
    background: var(--error-dim);
    color: var(--error);
  }

  .badge.stopped {
    background: var(--bg-surface-hover);
    color: var(--text-muted);
  }

  .task-id {
    font-size: 11px;
    color: var(--text-muted);
    font-family: var(--font-mono);
    flex-shrink: 0;
  }

  /* Row 2: time */
  .task-time {
    font-size: 11px;
    color: var(--text-muted);
    font-family: var(--font-mono);
  }

  /* Row 3: step + progress % */
  .task-row-progress-info {
    justify-content: space-between;
  }

  .task-step {
    font-size: 11px;
    color: var(--text-secondary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    flex: 1;
    min-width: 0;
  }

  .task-pct {
    font-size: 11px;
    color: var(--text-muted);
    font-family: var(--font-mono);
    flex-shrink: 0;
  }

  /* Row 4: progress bar */
  .progress-bar {
    height: 4px;
    border-radius: 2px;
    background: var(--bg-primary);
    overflow: hidden;
  }

  .progress-fill {
    height: 4px;
    border-radius: 2px;
    transition: width var(--transition-fast);
  }

  /* Row 5: custom task actions */
  .task-row-custom-actions {
    gap: 4px;
    flex-wrap: wrap;
  }

  .btn-action {
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
  }

  /* Row 6: action buttons */
  .task-row-actions {
    justify-content: space-between;
    margin-top: 2px;
  }

  .actions-left,
  .actions-right {
    display: flex;
    align-items: center;
    gap: 4px;
  }

  /* Ghost button — scoped override */
  .btn-ghost {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 4px;
    padding: 3px 7px;
    font-size: 11px;
    font-weight: 500;
    border-radius: var(--radius-sm);
    background: transparent;
    color: var(--text-secondary);
    border: none;
    cursor: pointer;
    transition: all var(--transition-fast);
    font-family: var(--font-sans);
  }

  .btn-ghost:hover:not(:disabled) {
    color: var(--text-primary);
    background: var(--bg-surface-hover);
  }

  .btn-ghost:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  .btn-ghost.btn-error {
    color: var(--error);
  }

  .btn-ghost.btn-error:hover:not(:disabled) {
    background: var(--error-dim);
    color: var(--error);
  }

  /* Empty state */
  .empty-state {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    height: 100%;
    color: var(--text-muted);
    font-size: 13px;
    gap: 8px;
  }

  .empty-state :global(.icon) {
    opacity: 0.5;
  }
</style>
