<script lang="ts">
  import { popupToasts, dismissPopup, dismissToast, toggleToastExpand } from "$lib/stores/toast";
  import Icon from "./Icon.svelte";

  const iconMap: Record<string, string> = {
    info: "info",
    warn: "warning",
    error: "error",
    success: "check_circle",
  };

  const POPUP_DURATION = 5000;

  const timers = new Map<number, { remaining: number; startedAt: number; timerId: ReturnType<typeof setTimeout> }>();

  function scheduleDismiss(id: number, duration: number) {
    const startedAt = Date.now();
    const timerId = setTimeout(() => {
      timers.delete(id);
      dismissPopup(id);
    }, duration);
    timers.set(id, { remaining: duration, startedAt, timerId });
  }

  function pauseTimer(id: number) {
    const t = timers.get(id);
    if (!t) return;
    clearTimeout(t.timerId);
    t.remaining = Math.max(0, t.remaining - (Date.now() - t.startedAt));
  }

  function resumeTimer(id: number) {
    const t = timers.get(id);
    if (!t) return;
    t.startedAt = Date.now();
    t.timerId = setTimeout(() => {
      timers.delete(id);
      dismissPopup(id);
    }, t.remaining);
  }

  $effect(() => {
    const currentIds = new Set($popupToasts.map((t) => t.id));
    for (const toast of $popupToasts) {
      if (!timers.has(toast.id)) {
        scheduleDismiss(toast.id, POPUP_DURATION);
      }
    }
    for (const id of timers.keys()) {
      if (!currentIds.has(id)) {
        clearTimeout(timers.get(id)!.timerId);
        timers.delete(id);
      }
    }
  });

  function onMouseEnter(id: number) {
    pauseTimer(id);
  }

  function onMouseLeave(id: number) {
    resumeTimer(id);
  }

  function onClose(id: number) {
    const t = timers.get(id);
    if (t) {
      clearTimeout(t.timerId);
      timers.delete(id);
    }
    dismissToast(id);
  }

  function onAction(action: () => void, id: number) {
    action();
    dismissToast(id);
  }

  function onExpand(id: number) {
    toggleToastExpand(id);
  }
</script>

{#if $popupToasts.length > 0}
  <div class="toast-container">
    {#each $popupToasts as toast (toast.id)}
      <!-- svelte-ignore a11y_no_static_element_interactions -->
      <div
        class="toast {toast.type}"
        onmouseenter={() => onMouseEnter(toast.id)}
        onmouseleave={() => onMouseLeave(toast.id)}
      >
        <!-- Title row -->
        <div class="toast-title">
          <Icon name={iconMap[toast.type] ?? "info"} size={16} />
          <span class="toast-title-text">{toast.title}</span>
          <button class="toast-close" onclick={() => onClose(toast.id)} title="关闭">
            <Icon name="close" size={12} />
          </button>
        </div>
        <!-- Content -->
        {#if toast.expanded || !toast.message.slice(0, 60).includes("\n") && toast.message.length <= 60}
          <div class="toast-content">{toast.message}</div>
        {:else}
          <div class="toast-content collapsed">{toast.message.slice(0, 60)}…</div>
        {/if}
        <!-- Footer: expand + actions -->
        {#if toast.message.length > 60 || (toast.actions && toast.actions.length > 0)}
          <div class="toast-footer">
            {#if toast.message.length > 60}
              <button class="toast-expand-btn" onclick={() => onExpand(toast.id)}>
                <Icon name={toast.expanded ? "expand_less" : "expand_more"} size={12} />
                <span>{toast.expanded ? "收起" : "展开"}</span>
              </button>
            {/if}
            {#if toast.actions && toast.actions.length > 0}
              {#each toast.actions as action}
                <button class="toast-action-btn" onclick={() => onAction(action.handler, toast.id)}>
                  {action.label}
                </button>
              {/each}
            {/if}
          </div>
        {/if}
      </div>
    {/each}
  </div>
{/if}

<style>
  .toast-container {
    position: fixed;
    bottom: 32px;
    right: 12px;
    display: flex;
    flex-direction: column;
    gap: 6px;
    z-index: 9999;
    pointer-events: none;
    max-width: 380px;
    min-width: 260px;
  }

  .toast {
    pointer-events: auto;
    background: var(--bg-surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-md);
    animation: toast-in 0.2s ease;
    overflow: hidden;
  }

  /* Title row */
  .toast-title {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 8px 8px 8px 12px;
  }

  .toast-title :global(.icon) {
    flex-shrink: 0;
  }

  .toast.info .toast-title :global(.icon) {
    color: var(--accent);
  }

  .toast.warn .toast-title :global(.icon) {
    color: var(--warning);
  }

  .toast.error .toast-title :global(.icon) {
    color: var(--error);
  }

  .toast.success .toast-title :global(.icon) {
    color: var(--success);
  }

  .toast-title-text {
    flex: 1;
    font-size: 13px;
    font-weight: 600;
    font-family: var(--font-sans);
    color: var(--text-primary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .toast-close {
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

  .toast-close:hover {
    color: var(--text-primary);
    background: var(--bg-surface-hover);
  }

  /* Content */
  .toast-content {
    padding: 0 12px 8px 34px; /* aligned past icon (16px) + gap (6px) + padding (12px) */
    font-size: 12px;
    font-family: var(--font-sans);
    color: var(--text-secondary);
    line-height: 1.4;
    word-break: break-word;
  }

  .toast-content.collapsed {
    overflow: hidden;
  }

  /* Footer: expand + actions */
  .toast-footer {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 4px 12px 8px 34px;
  }

  .toast-expand-btn {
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

  .toast-expand-btn:hover {
    color: var(--text-primary);
    background: var(--bg-surface-hover);
  }

  .toast-action-btn {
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

  .toast-action-btn:hover {
    background: var(--accent);
    color: white;
  }

  @keyframes toast-in {
    from {
      opacity: 0;
      transform: translateX(16px);
    }
    to {
      opacity: 1;
      transform: translateX(0);
    }
  }
</style>
