<script lang="ts">
  import { activeTab, logs, bottomCollapsed, logSource, taskLogs, tasks, pendingTerminalCommand } from "$lib/stores";
  import type { BottomTab, LogEntry, ShellProfile } from "$lib/types";
  import TerminalTab from "./TerminalTab.svelte";
  import StartPanel from "./StartPanel.svelte";
  import Icon from "./Icon.svelte";
  import { invoke } from "@tauri-apps/api/core";

  // Strip icon syntax {icon_name} or {style:icon_name} from label for plain-text contexts (e.g. <option>)
  function stripLabelIcons(label: string): string {
    return label.replace(/\{(?:filled|outlined|thin|light|bold|grade-200|grade-negative|filled-bold|filled-grade-200):[^}]+\}|\{[^}]+\}/g, "").trim();
  }

  let bottomHeight = $state(220);
  let isResizing = $state(false);

  // Shell profile dropdown state
  let shellProfiles = $state<ShellProfile[]>([]);
  let shellDropdownOpen = $state(false);
  let shellDropdownPos = $state<{ x: number; y: number; above: boolean }>({ x: 0, y: 0, above: false });

  async function loadShellProfiles() {
    try {
      const profiles = await invoke<ShellProfile[]>("list_shells");
      shellProfiles = profiles;
    } catch (e) {
      console.error("Failed to list shells:", e);
    }
  }

  // Load shell profiles at app startup
  loadShellProfiles();

  async function setAsDefault(path: string) {
    try {
      await invoke("set_default_shell", { path });
      await loadShellProfiles();
    } catch (e) {
      console.error("Failed to set default shell:", e);
    }
  }

  function toggleShellDropdown(e: MouseEvent) {
    if (shellDropdownOpen) {
      shellDropdownOpen = false;
      return;
    }
    const btn = e.currentTarget as HTMLElement;
    const rect = btn.getBoundingClientRect();
    // Estimate dropdown height: ~30px per item + padding
    const estimatedHeight = Math.max(shellProfiles.length, 1) * 30 + 8;
    const spaceBelow = window.innerHeight - rect.bottom;
    const above = spaceBelow < estimatedHeight;
    shellDropdownPos = {
      x: rect.right,
      y: above ? rect.top : rect.bottom,
      above,
    };
    shellDropdownOpen = true;
  }

  function closeShellDropdown() {
    shellDropdownOpen = false;
  }

  function onShellDropdownSelect(path: string | null) {
    shellDropdownOpen = false;
    addTerminal(path ?? undefined);
  }

  let termTabs = $state<{ id: number; title: string }[]>([]);
  let activeTermId = $state<number | null>(null);
  let nextTermId = $state(1);
  let termRefs = new Map<number, { fit: () => void; refresh: () => void; initializing: boolean }>();
  let logListEl: HTMLDivElement | undefined = $state();

  // Track the previous bottom tab to detect user-initiated tab switches
  let prevBottomTab: string = $activeTab;

  const tabs: { id: BottomTab; label: string; icon: string }[] = [
    { id: "start", label: "开始", icon: "play_arrow" },
    { id: "terminal", label: "终端", icon: "terminal" },
    { id: "log", label: "日志", icon: "article" },
  ];


  // Unique task IDs that have logs
  let loggedTaskIds = $derived.by(() => {
    const ids = new Set<number>();
    for (const entry of $taskLogs) {
      if (entry.task_id != null) ids.add(entry.task_id);
    }
    return [...ids].sort((a, b) => a - b);
  });

  // Task name lookup (from tasks store + fallback from log entries)
  let taskNameMap = $derived.by(() => {
    const map = new Map<number, string>();
    for (const t of $tasks) {
      map.set(t.id, t.name);
    }
    // Fallback: generate name from task_id if not in tasks store
    for (const id of loggedTaskIds) {
      if (!map.has(id)) {
        map.set(id, `任务`);
      }
    }
    return map;
  });



  // Current displayed log source
  // Use $derived.by to ensure reactivity tracks both $logSource and store contents
  let currentLogs: LogEntry[] = $derived.by(() => {
    const src = $logSource;
    const taskLogEntries = $taskLogs;
    const internalEntries = $logs;
    if (src === "internal") {
      return internalEntries;
    }
    const tid = src as number;
    return taskLogEntries.filter((e: LogEntry) => e.task_id === tid);
  });

  // Auto-scroll log list to bottom when new entries arrive
  $effect(() => {
    // Read currentLogs to create dependency
    const len = currentLogs.length;
    if (len > 0 && $activeTab === "log" && logListEl) {
      requestAnimationFrame(() => {
        logListEl?.scrollTo({ top: logListEl.scrollHeight, behavior: "smooth" });
      });
    }
  });

  // Reformat copied log text: merge each entry into a single line
  function onLogCopy(e: ClipboardEvent) {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed) return;
    const text = sel.toString();
    if (!text) return;
    // Each log entry renders as multiple lines due to flex layout.
    // Detect entry boundaries by timestamp pattern [HH:MM:SS].
    const lines = text.split("\n");
    const merged: string[] = [];
    let buf = "";
    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      if (/^\[\d{1,2}:\d{2}:\d{2}/.test(trimmed)) {
        if (buf) merged.push(buf);
        buf = trimmed;
      } else {
        buf = buf ? buf + " " + trimmed : trimmed;
      }
    }
    if (buf) merged.push(buf);
    const result = merged.join("\n");
    if (result !== text) {
      e.preventDefault();
      navigator.clipboard.writeText(result).catch(() => {});
    }
  }

  function addTerminal(command?: string) {
    const id = nextTermId++;
    termTabs = [...termTabs, { id, title: `终端 ${id}`, command }];
    activeTermId = id;
  }

  function removeTerminal(id: number) {
    const idx = termTabs.findIndex((t) => t.id === id);
    if (idx === -1) return;
    termTabs = termTabs.filter((t) => t.id !== id);
    termRefs.delete(id);
    if (activeTermId === id) {
      if (termTabs.length > 0) {
        activeTermId = termTabs[Math.min(idx, termTabs.length - 1)].id;
      } else {
        activeTermId = null;
      }
    }
  }

  function onTermRef(id: number, ref: { fit: () => void; refresh: () => void; initializing: boolean }) {
    termRefs.set(id, ref);
  }

  function onTermUnref(id: number) {
    termRefs.delete(id);
  }

  function onTermProcessName(id: number, name: string) {
    termTabs = termTabs.map((t) => t.id === id ? { ...t, title: name } : t);
  }

  function togglePanel() {
    $bottomCollapsed = !$bottomCollapsed;
  }

  // Watch for pending terminal commands from other components (e.g. device panel)
  $effect(() => {
    const cmd = $pendingTerminalCommand;
    if (cmd) {
      $pendingTerminalCommand = null;
      $activeTab = "terminal";
      $bottomCollapsed = false;
      addTerminal(cmd);
    }
  });

  // Resize handle drag logic
  let startY = 0;
  let startHeight = 0;

  function onResizeStart(e: MouseEvent) {
    e.preventDefault();
    startY = e.clientY;
    startHeight = bottomHeight;
    isResizing = true;

    const onMove = (ev: MouseEvent) => {
      if (!isResizing) return;
      const delta = startY - ev.clientY;
      // Max: from status bar top to header bottom (viewport minus header minus status bar)
      const maxH = window.innerHeight - 48 - 24;
      const newHeight = Math.min(maxH, startHeight + delta);
      if (newHeight <= 32) {
        // Snap to collapsed when dragged below threshold
        $bottomCollapsed = true;
      } else {
        $bottomCollapsed = false;
        bottomHeight = newHeight;
      }
    };

    const onUp = () => {
      isResizing = false;
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      requestAnimationFrame(() => {
        if (activeTermId !== null) {
          termRefs.get(activeTermId)?.refresh();
        }
      });
    };

    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  }

  // Auto-create terminal only when user explicitly enters the terminal tab
  // and there are no terminal instances. Do NOT auto-create when the last
  // terminal exits while the user is already on the terminal tab.
  $effect(() => {
    const tab = $activeTab;
    const collapsed = $bottomCollapsed;

    if (tab === "terminal" && !collapsed && termTabs.length === 0 && prevBottomTab !== "terminal") {
      addTerminal();
    }
    prevBottomTab = tab;
  });

  // ── Keyboard shortcuts ──────────────────────────────────────
  // Ctrl+Shift+`  → activate/create terminal
  // Ctrl+Shift+W  → close active terminal tab
  // Ctrl+Shift+C  → copy selection in active terminal (via document.execCommand fallback)
  // Ctrl+Shift+V  → paste into active terminal (request clipboard text → pty_write)
  function onKeyDown(e: KeyboardEvent) {
    if (!e.ctrlKey || !e.shiftKey) return;

    // Use e.code for backtick since e.key may be `~` or vary with IME/layout
    const code = e.code;
    const key = e.key;

    if (code === "Backquote" || key === "`" || key === "~") {
      e.preventDefault();
      // Always create a new terminal and activate it
      $activeTab = "terminal";
      $bottomCollapsed = false;
      addTerminal();
      return;
    }

    switch (key) {
      case "W": {
        e.preventDefault();
        if (activeTermId !== null) {
          removeTerminal(activeTermId);
        }
        break;
      }
      case "C": {
        // Allow default browser copy when not in terminal context
        if ($activeTab !== "terminal" || activeTermId === null) break;
        e.preventDefault();
        const sel = window.getSelection();
        if (sel && sel.toString()) {
          navigator.clipboard.writeText(sel.toString()).catch(() => {});
        }
        break;
      }
      case "V": {
        if ($activeTab !== "terminal" || activeTermId === null) break;
        e.preventDefault();
        navigator.clipboard.readText().then((text) => {
          const evt = new CustomEvent("terminal-paste", { detail: text });
          document.dispatchEvent(evt);
        }).catch(() => {});
        break;
      }
    }
  }

  // Register keyboard shortcuts once using onMount to avoid re-registration
  // on every reactive change. The handler reads store values directly
  // so it always sees the latest state.
  $effect(() => {
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  });
</script>

<div
  class="bottom-panel"
  class:expanded={!$bottomCollapsed}
  class:collapsed={$bottomCollapsed}
  class:resizing={isResizing}
  style={!$bottomCollapsed ? `height: ${bottomHeight}px` : ""}
>
  {#if !$bottomCollapsed}
    <button class="resize-handle" aria-label="调整面板大小" onmousedown={onResizeStart}></button>
  {/if}
  <div class="tab-bar">
    {#each tabs as tab (tab.id)}
      <button
        class:active={$activeTab === tab.id}
        onclick={() => {
          $activeTab = tab.id;
          if ($bottomCollapsed) $bottomCollapsed = false;
        }}
      >
        <Icon name={tab.icon} size={14} class="tab-icon" />
        {tab.label}
      </button>
    {/each}
    <div style="flex:1"></div>

    {#if $activeTab === "log"}
      <select
        class="log-source-select"
        value={$logSource === "internal" ? "internal" : String($logSource)}
        onchange={(e) => {
          const v = (e.target as HTMLSelectElement).value;
          $logSource = v === "internal" ? "internal" : Number(v);
        }}
      >
        <option value="internal">工具日志</option>
        {#each loggedTaskIds as tid}
          <option value={String(tid)}>#{tid} {stripLabelIcons(taskNameMap.get(tid) ?? `任务`)}</option>
        {/each}
      </select>
    {/if}

    {#if $activeTab === "terminal"}
      <div class="new-terminal-group">
        <button class="btn-icon" onclick={() => addTerminal()} title="新建终端 (Ctrl+Shift+)">
          <Icon name="add" size={14} />
        </button>
        <button class="btn-icon shell-dropdown-arrow" onclick={toggleShellDropdown} title="选择 Shell 配置">
          <Icon name="arrow_drop_down" size={16} />
        </button>
      </div>
    {/if}

    <button class="btn-icon" onclick={togglePanel} title={$bottomCollapsed ? "展开" : "收起"}>
      <Icon name={$bottomCollapsed ? "expand_less" : "expand_more"} size={16} />
    </button>
  </div>

  {#if !$bottomCollapsed}
    <div class="tab-content" class:term-content={$activeTab === "terminal"}>
      <!-- 开始 tab -->
      <div class="tab-pane" class:visible={$activeTab === "start"}>
        <StartPanel />
      </div>

      <!-- 终端 tab -->
      <div class="tab-pane" class:visible={$activeTab === "terminal"}>
        <div class="term-area">
          <!-- Terminal content (left) -->
          <div class="term-instances">
            {#each termTabs as tab (tab.id)}
              <div
                class="terminal-wrapper"
                style="display: {activeTermId === tab.id ? 'flex' : 'none'}"
              >
                <TerminalTab
                  id={tab.id}
                  command={tab.command}
                  onexit={() => removeTerminal(tab.id)}
                  onref={onTermRef}
                  onunref={onTermUnref}
                  onprocessname={onTermProcessName}
                />
              </div>
            {/each}
            {#if termTabs.length === 0}
              <div class="term-empty">
                <span>Ctrl+Shift+` 新建终端</span>
              </div>
            {/if}
          </div>
          <!-- Vertical tab sidebar (right) -->
          <div class="term-sidebar">
            {#each termTabs as tab (tab.id)}
              <div
                class="term-tab"
                class:active={activeTermId === tab.id}
                onclick={() => (activeTermId = tab.id)}
                onkeydown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); activeTermId = tab.id; } }}
                role="tab"
                tabindex="0"
                title={tab.title}
              >
                <span class="term-tab-label">{tab.title}</span>
                <button class="close-btn" onclick={(e) => { e.stopPropagation(); removeTerminal(tab.id); }}><Icon name="close" size={10} /></button>
              </div>
            {/each}
          </div>
        </div>
      </div>

      <!-- 日志 tab -->
      <div class="tab-pane log-pane" class:visible={$activeTab === "log"}>
        <div class="log-list" bind:this={logListEl} oncopy={onLogCopy}>
          {#each currentLogs as entry, i (i + '_' + entry.timestamp + entry.message)}
            <div class="log-entry">
              <span class="timestamp">[{entry.timestamp}]</span>
              <span class="level {entry.level}">{entry.level}</span>
              <span class="message">{entry.message}</span>
            </div>
          {/each}
          {#if currentLogs.length === 0}
            <div class="log-empty">
              <Icon name="info" size={16} />
              <span>暂无日志</span>
            </div>
          {/if}
        </div>
      </div>
    </div>
  {/if}
</div>

<style>
  /* Log source selector */
  .log-source-select {
    appearance: none;
    background: var(--bg-surface-light);
    color: var(--text-secondary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    padding: 2px 22px 2px 8px;
    font-size: 11px;
    font-family: var(--font-sans);
    cursor: pointer;
    outline: none;
    margin-right: 4px;
    width: fit-content;
    min-width: 220px;
    max-width: min(440px, 60%);
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='10' fill='%238892a4'%3E%3Cpath d='M5 7L1 3h8z'/%3E%3C/svg%3E");
    background-repeat: no-repeat;
    background-position: right 6px center;
    transition: border-color var(--transition-fast);
  }

  .log-source-select:hover {
    border-color: var(--border-light);
  }

  .log-source-select:focus {
    border-color: var(--accent);
  }

  /* Tab icon */
  :global(.tab-icon) {
    position: relative;
    top: 1px;
  }

  /* Log pane — full height scrollable */
  .log-pane {
    overflow: hidden;
  }

  .log-list {
    overflow-y: auto;
    height: 100%;
    padding: 8px;
    user-select: text;
    -webkit-user-select: text;
    cursor: text;
  }

  .log-list * {
    user-select: text;
    -webkit-user-select: text;
  }

  .log-empty {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--text-muted);
    font-size: 12px;
    padding: 8px 0;
  }

  /* New terminal button group */
  .new-terminal-group {
    display: inline-flex;
    align-items: center;
  }

  .new-terminal-group > .btn-icon:first-child {
    border-top-right-radius: 0;
    border-bottom-right-radius: 0;
  }

  .shell-dropdown-arrow {
    border-top-left-radius: 0;
    border-bottom-left-radius: 0;
    margin-left: -1px;
    padding: 0;
    width: 16px;
    height: 28px;
  }

  .shell-dropdown-arrow :global(.material-symbols-outlined) {
    margin-top: 2px;
  }

  /* Shell dropdown overlay & menu */
  .shell-dropdown-overlay {
    position: fixed;
    inset: 0;
    z-index: 299;
  }

  .shell-dropdown {
    position: fixed;
    display: flex;
    flex-direction: column;
    min-width: 180px;
    max-width: 320px;
    max-height: min(400px, 60vh);
    overflow-y: auto;
    background: var(--bg-surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    box-shadow: var(--dropdown-shadow);
    z-index: 300;
    padding: 4px 0;
    /* Position anchored to right of trigger */
    transform: translateX(-100%);
  }

  .shell-dropdown.above {
    transform: translateX(-100%) translateY(-100%);
  }

  .shell-dropdown-item {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    padding: 6px 12px;
    border: none;
    background: transparent;
    color: var(--text-secondary);
    font-size: 12px;
    font-family: var(--font-sans);
    cursor: pointer;
    text-align: left;
    transition: all var(--transition-fast);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .shell-dropdown-item:hover {
    background: var(--bg-surface-hover);
    color: var(--text-primary);
  }

  .shell-default {
    font-weight: 500;
  }

  .set-default-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 20px;
    height: 20px;
    margin-left: auto;
    padding: 0;
    border: none;
    border-radius: var(--radius-sm);
    background: transparent;
    color: var(--text-muted);
    cursor: pointer;
    opacity: 0;
    transition: all var(--transition-fast);
    flex-shrink: 0;
  }

  .shell-dropdown-item:hover .set-default-btn {
    opacity: 1;
  }

  .set-default-btn:hover {
    background: var(--bg-surface-hover);
    color: var(--accent);
  }

  .shell-dropdown-empty {
    color: var(--text-muted);
    cursor: default;
  }

  .shell-dropdown-empty:hover {
    background: transparent;
    color: var(--text-muted);
  }
</style>

{#if shellDropdownOpen}
  <div class="shell-dropdown-overlay" role="button" tabindex="-1" onclick={closeShellDropdown} onkeydown={(e) => { if (e.key === 'Escape') closeShellDropdown(); }}>
    <div
      class="shell-dropdown" role="menu" tabindex="-1" class:above={shellDropdownPos.above}
      style="left:{shellDropdownPos.x}px;top:{shellDropdownPos.y}px;"
      onclick={(e) => e.stopPropagation()}
      onkeydown={(e) => e.stopPropagation()}
    >
      {#if shellProfiles.length === 0}
        <div class="shell-dropdown-item shell-dropdown-empty">未找到可用 Shell</div>
      {:else}
        {#each shellProfiles as profile (profile.path)}
          <button class="shell-dropdown-item" class:shell-default={profile.is_default} onclick={() => onShellDropdownSelect(profile.path)} title={profile.path}>
            <Icon name="terminal" size={14} />
            <span>{profile.name}{profile.is_default ? " (默认)" : ""}</span>
            {#if !profile.is_default}
              <span role="button" tabindex="0" class="set-default-btn" onclick={(e) => { e.stopPropagation(); setAsDefault(profile.path); }} onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); setAsDefault(profile.path); } }} title="设为默认">
                <Icon name="star" size={14} />
              </span>
            {/if}
          </button>
        {/each}
      {/if}
    </div>
  </div>
{/if}
