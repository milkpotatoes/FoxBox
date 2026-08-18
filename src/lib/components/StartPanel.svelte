<script lang="ts">
  import { tasks, selectedDevices, selectedApps, taskSchema, taskFormValues, taskTemplates, apiPort, nextTaskId } from "$lib/stores";
  import { showToast } from "$lib/stores/toast";
  import type { TaskSchema, TaskParamDef, TaskInfo, TaskTemplate } from "$lib/types";
  import { invoke } from "@tauri-apps/api/core";
  import { open } from "@tauri-apps/plugin-dialog";
  import Icon from "./Icon.svelte";

  // Parse label with icon syntax: {icon_name} or {style:icon_name}
  // e.g. "{play_arrow} 原生测试" → [{type:"icon",value:"play_arrow",style:"filled"},{type:"text",value:" 原生测试"}]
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
        // {style:icon_name}
        parts.push({ type: "icon", value: match[2], style: match[1] });
      } else if (match[3]) {
        // {icon_name} — default filled
        parts.push({ type: "icon", value: match[3], style: "filled" });
      }
      lastIndex = regex.lastIndex;
    }
    if (lastIndex < label.length) {
      parts.push({ type: "text", value: label.slice(lastIndex) });
    }
    return parts.length > 0 ? parts : [{ type: "text", value: label }];
  }

  // Map style name to CSS class
  function iconStyleClass(style?: string): string {
    if (!style || style === "filled") return "material-symbols-filled";
    return `material-symbols-${style}`;
  }

  // State: at most one active template form at a time
  let activeTemplateId = $state<string | null>(null);
  let loading = $state(false);
  let loadError = $state<string | null>(null);

  // Form values for the currently active template
  let formValues = $state<Record<string, string | number | boolean>>({});

  // Derived: currently active template object
  let activeTemplate = $derived($taskTemplates.find((t) => t.id === activeTemplateId) ?? null);

  // Derived: schema for the active template
  let schema = $derived(activeTemplate?.schema ?? null);

  // Load task templates on mount
  async function loadTemplates() {
    loading = true;
    loadError = null;
    try {
      const result = await invoke<TaskTemplate[]>("list_task_templates");
      $taskTemplates = result;
    } catch (e) {
      loadError = String(e);
      $taskTemplates = [];
    } finally {
      loading = false;
    }
  }

  loadTemplates();

  // Auto-select the first template when templates are loaded
  $effect(() => {
    if ($taskTemplates.length > 0 && activeTemplateId === null) {
      selectTemplate($taskTemplates[0]);
    }
  });

  function selectTemplate(template: TaskTemplate) {
    activeTemplateId = template.id;

    // Initialize form values from defaults
    const values: Record<string, string | number | boolean> = {};
    for (const p of template.schema.params) {
      if (p.type === "device") {
        values[p.key] = JSON.stringify($selectedDevices.map((d) => d.id));
      } else if (p.type === "app") {
        values[p.key] = JSON.stringify([...$selectedApps]);
      } else if (p.default !== undefined) {
        values[p.key] = p.default;
      } else if (p.type === "boolean") {
        values[p.key] = false;
      } else if (p.type === "number") {
        values[p.key] = 0;
      } else {
        values[p.key] = "";
      }
    }
    formValues = values;
  }

  // ── Auto-sync device/app params from UI selectors ───────────────
  // When the schema has device or app type params, keep form values
  // in sync with the current UI selection. These are read-only fields
  // driven entirely by the device panel and app list selections.
  $effect(() => {
    const s = schema;
    if (!s) return;
    const updates: Record<string, string | number | boolean> = {};
    let changed = false;
    for (const p of s.params) {
      if (p.type === "device") {
        const ids = $selectedDevices.map((d) => d.id);
        const val = JSON.stringify(ids);
        if (formValues[p.key] !== val) {
          updates[p.key] = val;
          changed = true;
        }
      } else if (p.type === "app") {
        const bundles = [...$selectedApps];
        const val = JSON.stringify(bundles);
        if (formValues[p.key] !== val) {
          updates[p.key] = val;
          changed = true;
        }
      }
    }
    if (changed) {
      formValues = { ...formValues, ...updates };
    }
  });

  function updateFieldValue(key: string, value: string | number | boolean) {
    formValues = { ...formValues, [key]: value };
  }

  async function createTask() {
    if (!schema || !activeTemplateId) return;

    // Validate required fields
    for (const p of schema.params) {
      if (p.required) {
        const v = formValues[p.key];
        if (v === "" || v === undefined || v === null) {
          showToast("任务参数错误", `请填写必选参数: ${p.label}`, "warn", "task");
          return;
        }
        // For device/app types, an empty JSON array [] means nothing selected
        if ((p.type === "device" || p.type === "app") && v === "[]") {
          showToast("任务参数错误", `请选择: ${p.label}`, "warn", "task");
          return;
        }
      }
    }

    const taskId = nextTaskId();

    const newTask: TaskInfo = {
      id: taskId,
      name: schema.name,
      status: "pending",
      duration: "--:--",
      device_id: $selectedDevices.length > 0 ? $selectedDevices[0].id : undefined,
      created_at: new Date().toISOString(),
      template_id: activeTemplateId,
    };
    $tasks = [...$tasks, newTask];

    // Invoke the backend to actually run the task script
    try {
      const paramsObj: Record<string, string | number | boolean> = {};
      for (const p of schema.params) {
        const v = formValues[p.key];
        if (v !== undefined && v !== null && v !== "") {
          paramsObj[p.key] = v;
        }
      }
      await invoke("run_task", {
        taskId,
        templateId: activeTemplateId,
        params: paramsObj,
      });
    } catch (e) {
      console.error("Failed to run task:", e);
      $tasks = $tasks.map((t) =>
        t.id === taskId ? { ...t, status: "failed" as const, step: String(e) } : t
      );
    }
  }

  // Mouse wheel → horizontal scroll for the template grid
  function onGridWheel(e: WheelEvent) {
    const el = e.currentTarget as HTMLElement;
    if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
      el.scrollLeft += e.deltaY;
      e.preventDefault();
    }
  }

  // Sync stores for external consumers
  $effect(() => {
    $taskSchema = schema;
  });
  $effect(() => {
    $taskFormValues = formValues;
  });
</script>

<div class="start-panel">
  <!-- Tab bar row: scrolling cards + fixed action buttons -->
  <div class="tab-bar-row">
    <!-- svelte-ignore a11y_no_static_element_interactions -->
    <div class="tab-bar-scroll" onwheel={onGridWheel}>
      {#if $taskTemplates.length === 0 && !loading && !loadError}
        <div class="empty-templates">
          <Icon name="folder_off" size={16} class="icon" />
          <span>未发现任务模板</span>
        </div>
      {:else}
        {#each $taskTemplates as tmpl (tmpl.id)}
          {@const isActive = activeTemplateId === tmpl.id}
          <button
            class="template-card"
            class:card-active={isActive}
            onclick={() => selectTemplate(tmpl)}
          >
            <span class="card-name">
              {#each parseLabel(tmpl.schema.name) as part}
                {#if part.type === "icon"}
                  <Icon name={part.value} size={14} class={iconStyleClass(part.style)} />
                {:else}
                  {part.value}
                {/if}
              {/each}
            </span>
          </button>
        {/each}
      {/if}
    </div>
    <div class="tab-bar-actions">
      <button class="btn-icon" onclick={loadTemplates} title="刷新模板列表">
        {#if loading}
          <Icon name="hourglass_top" size={16} />
        {:else}
          <Icon name="refresh" size={16} />
        {/if}
      </button>
    </div>
  </div>

  {#if loadError}
    <div class="load-error">
      <Icon name="error" size={14} />
      <span>{loadError}</span>
    </div>
  {/if}

  <!-- Form view (shown when a template is selected) -->
  {#if activeTemplateId && schema}
    <div class="form-area">
      <div class="form-view">
        <div class="form-body">
          {#if schema.params && schema.params.length > 0}
            {#each schema.params as param (param.key)}
              <div class="form-field">
                <div class="field-header">
                  <label for="field-{param.key}">
                    {param.label}
                    {#if param.required}
                      <span class="required">*</span>
                    {/if}
                  </label>
                  {#if param.description}
                    <span class="field-desc">{param.description}</span>
                  {/if}
                </div>

                {#if param.type === "string"}
                  <input
                    id="field-{param.key}"
                    type="text"
                    class="input"
                    value={formValues[param.key] ?? ""}
                    oninput={(e) => updateFieldValue(param.key, (e.target as HTMLInputElement).value)}
                    placeholder={param.description ?? ""}
                  />
                {:else if param.type === "number"}
                  <input
                    id="field-{param.key}"
                    type="number"
                    class="input"
                    value={formValues[param.key] ?? 0}
                    oninput={(e) => updateFieldValue(param.key, Number((e.target as HTMLInputElement).value))}
                  />
                {:else if param.type === "boolean"}
                  <label class="toggle-row">
                    <input
                      id="field-{param.key}"
                      type="checkbox"
                      checked={!!formValues[param.key]}
                      onchange={(e) => updateFieldValue(param.key, (e.target as HTMLInputElement).checked)}
                    />
                    <span class="toggle-switch" class:checked={!!formValues[param.key]}></span>
                    <span class="toggle-label">{formValues[param.key] ? "开启" : "关闭"}</span>
                  </label>
                {:else if param.type === "select"}
                  <select
                    id="field-{param.key}"
                    class="input select"
                    value={String(formValues[param.key] ?? "")}
                    onchange={(e) => updateFieldValue(param.key, (e.target as HTMLSelectElement).value)}
                  >
                    {#each param.options ?? [] as opt (opt)}
                      <option value={opt}>{opt}</option>
                    {/each}
                  </select>
                {:else if param.type === "path"}
                  <div class="path-input">
                    <input
                      id="field-{param.key}"
                      type="text"
                      class="input"
                      value={formValues[param.key] ?? ""}
                      oninput={(e) => updateFieldValue(param.key, (e.target as HTMLInputElement).value)}
                      placeholder="输入路径..."
                    />
                    <button
                      class="btn btn-ghost path-btn"
                      title="浏览"
                      onclick={async () => {
                        const selected = await open({ directory: true, multiple: false });
                        if (selected) {
                          updateFieldValue(param.key, selected);
                        }
                      }}
                    >
                      <Icon name="folder_open" size={16} />
                    </button>
                  </div>
                {:else if param.type === "device"}
                  {#if $selectedDevices.length > 0}
                    <div class="selector-count">
                      <Icon name="devices" size={14} />
                      <span>{$selectedDevices.length} 台设备</span>
                    </div>
                  {:else}
                    <div class="selector-empty">
                      <Icon name="devices" size={14} />
                      <span>未选择设备</span>
                    </div>
                  {/if}
                {:else if param.type === "app"}
                  {#if $selectedApps.size > 0}
                    <div class="selector-count">
                      <Icon name="apps" size={14} />
                      <span>{$selectedApps.size} 个应用</span>
                    </div>
                  {:else}
                    <div class="selector-empty">
                      <Icon name="apps" size={14} />
                      <span>未选择应用</span>
                    </div>
                  {/if}
                {/if}
              </div>
            {/each}
          {:else}
            <div class="no-params">
              <Icon name="check_circle" size={16} />
              <span>此任务无需配置参数</span>
            </div>
          {/if}
        </div>
      </div>
    </div>

    <!-- Floating create button -->
    <button class="fab" onclick={createTask} title="创建任务">
      <Icon name="play_arrow" size={20} class="material-symbols-filled" />
    </button>
  {/if}
</div>

<style>
  .start-panel {
    display: flex;
    flex-direction: column;
    height: 100%;
    overflow: hidden;
    position: relative;
  }

  /* ── Tab bar row ────────────────────────────────────────────── */

  .tab-bar-row {
    display: flex;
    align-items: stretch;
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
  }

  .tab-bar-scroll {
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 4px 8px;
    flex: 1;
    min-width: 0;
    overflow-x: auto;
    scrollbar-width: none;
  }

  .tab-bar-scroll::-webkit-scrollbar {
    display: none;
  }

  .tab-bar-actions {
    display: flex;
    align-items: center;
    gap: 2px;
    padding: 4px 8px 4px 4px;
    flex-shrink: 0;
  }

  .template-card {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 4px 10px;
    border-radius: 999px;
    background: transparent;
    border: 1px solid transparent;
    cursor: pointer;
    transition: all var(--transition-fast);
    text-align: left;
    font-family: var(--font-sans);
    flex-shrink: 0;
    color: var(--text-secondary);
    font-size: 12px;
    font-weight: 500;
  }

  .template-card:hover {
    color: var(--text-primary);
    background: var(--bg-surface-hover);
  }

  .template-card.card-active {
    color: white;
    background: var(--accent);
    border-color: var(--accent);
  }

  .card-name {
    white-space: nowrap;
    display: inline-flex;
    align-items: center;
    gap: 2px;
  }

  .empty-templates {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--text-muted);
    font-size: 12px;
    white-space: nowrap;
    flex-shrink: 0;
  }

  .empty-templates :global(.icon) {
    opacity: 0.4;
  }

  .load-error {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 6px 12px;
    background: var(--error-dim);
    color: var(--error);
    font-size: 12px;
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
  }

  /* ── Form area ─────────────────────────────────────────────── */

  .form-area {
    display: flex;
    flex-direction: column;
    flex: 1;
    min-height: 0;
    border-top: 1px solid var(--border);
  }

  .form-view {
    display: flex;
    flex-direction: column;
    flex: 1;
    min-height: 0;
  }

  /* Form body */
  .form-body {
    flex: 1;
    overflow-y: auto;
    padding: 12px;
    padding-bottom: 56px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }

  .form-field {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }

  .field-header {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .field-header label {
    font-size: 12px;
    font-weight: 500;
    color: var(--text-primary);
    display: flex;
    align-items: center;
    gap: 4px;
  }

  .required {
    color: var(--accent);
    font-weight: 700;
  }

  .field-desc {
    font-size: 11px;
    color: var(--text-muted);
  }

  /* Inputs */
  .input {
    width: 100%;
    padding: 6px 8px;
    background: var(--bg-primary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    color: var(--text-primary);
    font-size: 12px;
    font-family: var(--font-sans);
    outline: none;
    transition: border-color var(--transition-fast);
  }

  .input:focus {
    border-color: var(--accent);
  }

  .input::placeholder {
    color: var(--text-muted);
  }

  /* Select */
  .select {
    appearance: none;
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' fill='%238892a4'%3E%3Cpath d='M6 8L1 3h10z'/%3E%3C/svg%3E");
    background-repeat: no-repeat;
    background-position: right 8px center;
    padding-right: 24px;
    cursor: pointer;
  }

  /* Path input */
  .path-input {
    display: flex;
    gap: 4px;
  }

  .path-input .input {
    flex: 1;
  }

  .path-btn {
    flex-shrink: 0;
    padding: 4px 6px;
  }

  /* ── Device / App selector fields ─────────────────────────────── */

  .selector-count {
    display: flex;
    align-items: center;
    gap: 5px;
    padding: 5px 8px;
    background: var(--bg-surface-hover);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    color: var(--text-primary);
    font-size: 12px;
  }

  .selector-count :global(.icon) {
    color: var(--text-secondary);
  }

  .selector-empty {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 5px 8px;
    background: var(--bg-surface-light);
    border: 1px dashed var(--border);
    border-radius: var(--radius-sm);
    color: var(--text-muted);
    font-size: 12px;
  }

  .selector-empty :global(.icon) {
    opacity: 0.4;
  }

  /* Toggle */
  .toggle-row {
    display: flex;
    align-items: center;
    gap: 8px;
    cursor: pointer;
  }

  .toggle-row input[type="checkbox"] {
    position: absolute;
    opacity: 0;
    width: 0;
    height: 0;
  }

  .toggle-switch {
    position: relative;
    width: 32px;
    height: 18px;
    background: var(--border);
    border-radius: 9px;
    transition: background var(--transition-fast);
    flex-shrink: 0;
  }

  .toggle-switch::after {
    content: "";
    position: absolute;
    top: 2px;
    left: 2px;
    width: 14px;
    height: 14px;
    background: var(--text-secondary);
    border-radius: 50%;
    transition: transform var(--transition-fast), background var(--transition-fast);
  }

  .toggle-switch.checked {
    background: var(--accent);
  }

  .toggle-switch.checked::after {
    transform: translateX(14px);
    background: white;
  }

  .toggle-label {
    font-size: 12px;
    color: var(--text-secondary);
  }

  /* No params */
  .no-params {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--text-muted);
    font-size: 12px;
    padding: 4px 0;
  }

  /* Floating action button */
  .fab {
    position: absolute;
    right: 12px;
    bottom: 12px;
    width: 40px;
    height: 40px;
    border-radius: 50%;
    background: var(--accent);
    color: white;
    border: none;
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: center;
    box-shadow: var(--shadow-md);
    transition: background var(--transition-fast), transform var(--transition-fast);
    z-index: 10;
  }

  .fab:hover {
    background: var(--accent-hover);
    transform: scale(1.08);
  }

  .fab:active {
    transform: scale(0.95);
  }

  /* Buttons */
  .btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 500;
    border-radius: var(--radius-sm);
    border: none;
    cursor: pointer;
    transition: background var(--transition-fast), color var(--transition-fast);
    font-family: var(--font-sans);
    white-space: nowrap;
  }

  .btn-ghost {
    background: transparent;
    color: var(--text-secondary);
    padding: 6px 8px;
  }

  .btn-ghost:hover {
    background: var(--bg-surface-light);
    color: var(--text-primary);
  }

  .btn-ghost:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  .btn-icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 28px;
    height: 28px;
    padding: 0;
    border-radius: var(--radius-sm);
    background: transparent;
    color: var(--text-secondary);
    border: none;
    cursor: pointer;
  }

  .btn-icon:hover {
    color: var(--text-primary);
    background: var(--bg-surface-hover);
  }
</style>
