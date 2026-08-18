<script lang="ts">
  import { devices, selectedDevices, tasks } from "$lib/stores";
  import { toasts, centerVisible, dndMode, toggleCenter, toggleDnd, dismissToast, dismissAllToasts, dismissModuleToasts, toggleToastExpand } from "$lib/stores/toast";
  import type { ToastModule } from "$lib/stores/toast";
  import Icon from "./Icon.svelte";

  let runningCount = $derived($tasks.filter((t) => t.status === "running").length);
  let deviceCount = $derived($devices.length);
  let selectedCount = $derived($selectedDevices.length);
  let anySelectedOnline = $derived($selectedDevices.some((d) => d.state === "online"));
  let hasNotifications = $derived($toasts.length > 0);

  const iconMap: Record<string, string> = {
    info: "info",
    warn: "warning",
    error: "error",
    success: "check_circle",
  };

  const moduleInfo: Record<ToastModule, { label: string; icon: string }> = {
    task: { label: "任务", icon: "play_circle" },
    device: { label: "设备", icon: "devices" },
    system: { label: "系统", icon: "settings" },
    terminal: { label: "终端", icon: "terminal" },
  };

  // Notification center shows all notifications regardless of DND mode
  let visibleToasts = $derived($toasts);

  let grouped = $derived.by(() => {
    const order: ToastModule[] = [];
    const groups = new Map<ToastModule, typeof visibleToasts>();
    for (const t of visibleToasts) {
      if (!groups.has(t.module)) {
        order.push(t.module);
        groups.set(t.module, []);
      }
      groups.get(t.module)!.push(t);
    }
    return order.map((mod) => ({ module: mod, items: groups.get(mod)! }));
  });

  function onDismiss(id: number) {
    dismissToast(id);
  }

  function onDismissAll() {
    dismissAllToasts();
  }

  function onDismissModule(mod: ToastModule) {
    dismissModuleToasts(mod);
  }

  function onToggleDnd() {
    toggleDnd();
  }

  function onAction(action: () => void, id: number) {
    action();
    dismissToast(id);
  }

  // Close center on outside click
  function onDocumentClick(e: MouseEvent) {
    const target = e.target as HTMLElement;
    if (!target.closest(".notification-center") && !target.closest(".bell-btn")) {
      centerVisible.set(false);
    }
  }

  $effect(() => {
    if ($centerVisible) {
      document.addEventListener("click", onDocumentClick, true);
      return () => document.removeEventListener("click", onDocumentClick, true);
    }
  });
</script>

<footer class="status-bar">
  <div class="status-left">
    <!-- Device status -->
    <div class="status-item" class:status-ok={anySelectedOnline} class:status-warn={selectedCount > 0 && !anySelectedOnline} class:status-idle={selectedCount === 0}>
      <span class="status-dot"></span>
      <span class="status-text">
        {#if selectedCount > 0}
          {selectedCount} 台设备已选
        {:else if deviceCount > 0}
          {deviceCount} 台设备
        {:else}
          未连接设备
        {/if}
      </span>
    </div>

    <!-- Running tasks -->
    {#if runningCount > 0}
      <div class="status-item status-ok">
        <Icon name="progress_activity" size={12} class="spinning" />
        <span class="status-text">{runningCount} 个任务运行中</span>
      </div>
    {/if}
  </div>

  <div class="status-right">
    <!-- Notifications bell -->
    <div class="bell-wrapper">
      <button class="status-item status-item-btn bell-btn" class:status-warn={hasNotifications && !$dndMode} class:status-idle={$dndMode} onclick={toggleCenter} title={$dndMode ? "勿扰模式" : "通知"}>
        <Icon name={$dndMode ? "do_not_disturb_on" : hasNotifications ? "notifications_active" : "notifications"} size={12} />
        {#if hasNotifications}
          <span class="status-text">{$toasts.length}</span>
        {/if}
      </button>

      <!-- Notification center dropdown -->
      {#if $centerVisible}
        <div class="notification-center">
          <div class="center-header">
            <span class="center-title">
              {#if $toasts.length > 0}
                {$toasts.length} 条通知
              {:else}
                无通知
              {/if}
              {#if $dndMode}
                <span class="dnd-badge">勿扰</span>
              {/if}
            </span>
            <div class="center-actions">
              <button class="center-btn" onclick={onToggleDnd} class:active={$dndMode} title={$dndMode ? "关闭勿扰模式" : "勿扰模式：静默 info/success 通知"}>
                <Icon name={$dndMode ? "do_not_disturb_on" : "do_not_disturb_off"} size={14} />
              </button>
              <button class="center-btn" onclick={onDismissAll} disabled={$toasts.length === 0} title="清空全部通知">
                <Icon name="delete_sweep" size={14} />
              </button>
              <button class="center-btn" onclick={() => centerVisible.set(false)} title="关闭通知中心">
                <Icon name="expand_more" size={14} />
              </button>
            </div>
          </div>

          {#if grouped.length > 0}
            <div class="center-body">
              {#each grouped as group}
                <div class="notification-group">
                  <div class="group-header">
                    <Icon name={moduleInfo[group.module]?.icon ?? "info"} size={12} />
                    <span class="group-label">{moduleInfo[group.module]?.label ?? group.module}</span>
                    {#if group.items.length > 1}
                      <button class="group-dismiss-btn" onclick={() => onDismissModule(group.module)}>
                        <Icon name="close" size={10} />
                      </button>
                    {/if}
                  </div>
                  {#each group.items as toast (toast.id)}
                    <div class="notification {toast.type}">
                      <div class="notification-title">
                        <Icon name={iconMap[toast.type] ?? "info"} size={16} />
                        <span class="notification-title-text">{toast.title}</span>
                        <button class="notification-close" onclick={() => onDismiss(toast.id)} title="关闭">
                          <Icon name="close" size={12} />
                        </button>
                      </div>
                      <div class="notification-content" class:collapsed={!toast.expanded && toast.message.length > 60}>
                        {#if !toast.expanded && toast.message.length > 60}
                          {toast.message.slice(0, 60)}…
                        {:else}
                          {toast.message}
                        {/if}
                      </div>
                      {#if toast.message.length > 60 || (toast.actions && toast.actions.length > 0)}
                        <div class="notification-footer">
                          {#if toast.message.length > 60}
                            <button class="notification-expand-btn" onclick={() => toggleToastExpand(toast.id)}>
                              <Icon name={toast.expanded ? "expand_less" : "expand_more"} size={12} />
                              <span>{toast.expanded ? "收起" : "展开"}</span>
                            </button>
                          {/if}
                          {#if toast.actions && toast.actions.length > 0}
                            {#each toast.actions as action}
                              <button class="notification-action-btn" onclick={() => onAction(action.handler, toast.id)}>
                                {action.label}
                              </button>
                            {/each}
                          {/if}
                        </div>
                      {/if}
                    </div>
                  {/each}
                </div>
              {/each}
            </div>
          {:else}
            <div class="center-empty">
              <Icon name="notifications_off" size={24} />
              <span>暂无通知</span>
            </div>
          {/if}
        </div>
      {/if}
    </div>
  </div>
</footer>

<style>
  .status-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    height: 24px;
    padding: 0 8px;
    background: var(--bg-header);
    border-top: 1px solid var(--border);
    font-size: 11px;
    color: var(--text-secondary);
    flex-shrink: 0;
    position: relative;
  }

  .status-left,
  .status-right {
    display: flex;
    align-items: center;
    gap: 2px;
  }

  .status-item {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 0 6px;
    height: 20px;
    border-radius: var(--radius-sm);
    white-space: nowrap;
  }

  .status-item-btn {
    background: transparent;
    border: none;
    cursor: pointer;
    color: var(--text-secondary);
    font-family: var(--font-sans);
    font-size: 11px;
    transition: background var(--transition-fast), color var(--transition-fast);
  }

  .status-item-btn:hover {
    background: var(--bg-surface-hover);
    color: var(--text-primary);
  }

  .status-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    flex-shrink: 0;
    background: var(--text-muted);
  }

  .status-ok .status-dot {
    background: var(--success);
    box-shadow: 0 0 4px var(--success);
  }

  .status-warn .status-dot {
    background: var(--warning);
  }

  .status-idle .status-dot {
    background: var(--text-muted);
  }

  .status-ok :global(.icon) {
    color: var(--success);
  }

  .status-ok :global(.spinning) {
    animation: spin 1.5s linear infinite;
  }

  @keyframes spin {
    from { transform: rotate(0deg); }
    to { transform: rotate(360deg); }
  }

  .status-warn :global(.icon) {
    color: var(--warning);
  }

  .status-idle :global(.icon) {
    color: var(--text-muted);
  }

  .status-text {
    font-size: 11px;
    line-height: 1;
  }

  /* Bell wrapper for positioning the dropdown */
  .bell-wrapper {
    position: relative;
  }

  /* Notification center dropdown */
  .notification-center {
    position: absolute;
    bottom: 28px;
    right: 0;
    display: flex;
    flex-direction: column;
    min-width: 300px;
    max-width: 400px;
    max-height: 360px;
    background: var(--bg-surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-md);
    z-index: 9998;
    animation: center-in 0.15s ease;
    overflow: hidden;
  }

  @keyframes center-in {
    from {
      opacity: 0;
      transform: translateY(8px);
    }
    to {
      opacity: 1;
      transform: translateY(0);
    }
  }

  /* Center header */
  .center-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 4px 8px;
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
  }

  .center-title {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 11px;
    color: var(--text-secondary);
    font-family: var(--font-sans);
  }

  .dnd-badge {
    display: inline-flex;
    align-items: center;
    padding: 0 4px;
    height: 14px;
    border-radius: 3px;
    background: var(--warning-dim);
    color: var(--warning);
    font-size: 9px;
    font-weight: 600;
    letter-spacing: 0.3px;
  }

  .center-actions {
    display: flex;
    align-items: center;
    gap: 2px;
  }

  .center-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 22px;
    height: 22px;
    border-radius: var(--radius-sm);
    background: transparent;
    border: none;
    cursor: pointer;
    color: var(--text-muted);
    padding: 0;
    transition: color var(--transition-fast), background var(--transition-fast);
  }

  .center-btn:hover {
    color: var(--text-primary);
    background: var(--bg-surface-hover);
  }

  .center-btn.active {
    color: var(--warning);
  }

  .center-btn.active:hover {
    color: var(--warning);
    background: var(--warning-dim);
  }

  .center-btn:disabled {
    opacity: 0.35;
    cursor: default;
    pointer-events: none;
  }

  /* Center body */
  .center-body {
    overflow-y: auto;
    flex: 1;
    min-height: 0;
  }

  .center-empty {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 6px;
    padding: 20px;
    color: var(--text-muted);
    font-size: 12px;
  }

  .center-empty :global(.icon) {
    opacity: 0.4;
  }

  /* Group */
  .notification-group {
    display: flex;
    flex-direction: column;
  }

  .notification-group + .notification-group {
    border-top: 1px solid var(--border);
  }

  .group-header {
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 4px 10px;
    border-bottom: 1px solid var(--border);
    font-size: 11px;
    color: var(--text-secondary);
    background: var(--bg-surface-light);
  }

  .group-header :global(.icon) {
    color: var(--text-muted);
  }

  .group-label {
    flex: 1;
    font-weight: 500;
    text-transform: uppercase;
    letter-spacing: 0.3px;
  }

  .group-dismiss-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 16px;
    height: 16px;
    border-radius: var(--radius-sm);
    background: transparent;
    border: none;
    cursor: pointer;
    color: var(--text-muted);
    padding: 0;
    transition: color var(--transition-fast), background var(--transition-fast);
  }

  .group-dismiss-btn:hover {
    color: var(--text-primary);
    background: var(--bg-surface-hover);
  }

  /* Notification item */
  .notification {
    background: var(--bg-surface);
    border-bottom: 1px solid var(--border);
  }

  .notification:last-child {
    border-bottom: none;
  }

  .notification-title {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 8px 8px 8px 12px;
  }

  .notification-title :global(.icon) {
    flex-shrink: 0;
  }

  .notification.info .notification-title :global(.icon) {
    color: var(--accent);
  }

  .notification.warn .notification-title :global(.icon) {
    color: var(--warning);
  }

  .notification.error .notification-title :global(.icon) {
    color: var(--error);
  }

  .notification.success .notification-title :global(.icon) {
    color: var(--success);
  }

  .notification-title-text {
    flex: 1;
    font-size: 13px;
    font-weight: 600;
    font-family: var(--font-sans);
    color: var(--text-primary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .notification-close {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 20px;
    height: 20px;
    border-radius: var(--radius-sm);
    background: transparent;
    border: none;
    cursor: pointer;
    color: var(--text-muted);
    flex-shrink: 0;
    padding: 0;
    transition: color var(--transition-fast), background var(--transition-fast);
  }

  .notification-close:hover {
    color: var(--text-primary);
    background: var(--bg-surface-hover);
  }

  .notification-content {
    padding: 0 12px 8px 34px;
    font-size: 12px;
    font-family: var(--font-sans);
    color: var(--text-secondary);
    line-height: 1.4;
    word-break: break-word;
  }

  .notification-content.collapsed {
    overflow: hidden;
  }

  .notification-footer {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 4px 12px 8px 34px;
  }

  .notification-expand-btn {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    background: transparent;
    border: none;
    cursor: pointer;
    color: var(--text-muted);
    font-size: 11px;
    font-family: var(--font-sans);
    padding: 2px 4px;
    border-radius: var(--radius-sm);
    transition: color var(--transition-fast), background var(--transition-fast);
  }

  .notification-expand-btn:hover {
    color: var(--text-primary);
    background: var(--bg-surface-hover);
  }

  .notification-action-btn {
    padding: 3px 10px;
    font-size: 12px;
    font-family: var(--font-sans);
    color: var(--accent);
    background: transparent;
    border: 1px solid var(--accent);
    border-radius: var(--radius-sm);
    cursor: pointer;
    transition: background var(--transition-fast), color var(--transition-fast);
  }

  .notification-action-btn:hover {
    background: var(--accent);
    color: white;
  }
</style>
