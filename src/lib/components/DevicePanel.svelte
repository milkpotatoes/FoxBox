<script lang="ts">
  import { devices, selectedDevices, pendingTerminalCommand } from "$lib/stores";
  import { invoke } from "@tauri-apps/api/core";
  import type { DeviceInfo } from "$lib/types";
  import Icon from "./Icon.svelte";

  let loading = $state(false);

  // SN tooltip (same pattern as bundle name tooltip in CenterPanel)
  let snTooltip = $state<{ text: string; x: number; y: number } | null>(null);
  let snTooltipTimer: ReturnType<typeof setTimeout> | undefined;

  function onSnMouseEnter(text: string, e: MouseEvent) {
    clearTimeout(snTooltipTimer);
    const el = e.currentTarget as HTMLElement;
    const rect = el.getBoundingClientRect();
    snTooltip = { text, x: rect.left, y: rect.top };
  }

  function onSnMouseLeave() {
    snTooltipTimer = setTimeout(() => { snTooltip = null; }, 120);
  }

  function onSnTooltipMouseEnter() {
    clearTimeout(snTooltipTimer);
  }

  function onSnTooltipMouseLeave() {
    snTooltipTimer = setTimeout(() => { snTooltip = null; }, 120);
  }

  async function copySn(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      snTooltip = null;
    } catch {
      // fallback
    }
  }

  async function refreshDevices() {
    loading = true;
    try {
      const result = await invoke<DeviceInfo[]>("list_devices");
      $devices = result;
    } catch (e) {
      console.error("Failed to list devices:", e);
      $devices = [];
    } finally {
      loading = false;
    }
  }

  function toggleDevice(device: DeviceInfo) {
    const idx = $selectedDevices.findIndex((d) => d.id === device.id);
    if (idx >= 0) {
      $selectedDevices = $selectedDevices.filter((d) => d.id !== device.id);
    } else {
      $selectedDevices = [...$selectedDevices, device];
    }
  }

  function isSelected(device: DeviceInfo): boolean {
    return $selectedDevices.some((d) => d.id === device.id);
  }

  function openDeviceShell(device: DeviceInfo) {
    $pendingTerminalCommand = `hdc -t ${device.id} shell`;
  }

  // Load on mount
  refreshDevices();
</script>

<div class="left-panel">
  <div class="panel-header">
    <h3>设备</h3>
    <button class="btn-icon" onclick={refreshDevices} title="刷新设备列表">
      {#if loading}
        <Icon name="hourglass_top" size={16} />
      {:else}
        <Icon name="refresh" size={16} />
      {/if}
    </button>
  </div>

  <div class="panel-body">
    {#if $devices.length === 0}
      <div class="empty-state">
        <Icon name="devices" size={32} class="icon" />
        <span>未发现设备</span>
        <button class="btn btn-secondary" onclick={refreshDevices}>
          刷新
        </button>
      </div>
    {:else}
      <div class="device-list">
        {#each $devices as device (device.id)}
          <div
            role="button"
            tabindex="0"
            class="device-card {device.state}"
            class:selected={isSelected(device)}
            onclick={() => toggleDevice(device)}
            onkeydown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggleDevice(device); } }}
          >
            <div class="card-row">
              <span class="product-name">{device.name}</span>
              <button
                class="device-shell-btn"
                onclick={(e) => { e.stopPropagation(); openDeviceShell(device); }}
                title="在终端中打开"
                disabled={device.state !== "online"}
              >
                <Icon name="terminal" size={14} />
              </button>
            </div>
            <div class="card-row">
              <span class="model">{device.model ?? '--'}</span>
              <span
                class="sn"
                role="presentation"
                title={device.id}
                onmouseenter={(e) => onSnMouseEnter(device.id, e)}
                onmouseleave={onSnMouseLeave}
              >{device.id}</span>
            </div>
            {#if isSelected(device)}
              <div class="corner-triangle"></div>
            {/if}
          </div>
        {/each}
      </div>
    {/if}
  </div>
</div>

{#if snTooltip}
  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <div
    class="sn-tooltip"
    style="left:{snTooltip.x}px;top:{snTooltip.y}px;"
    onmouseenter={onSnTooltipMouseEnter}
    onmouseleave={onSnTooltipMouseLeave}
  >
    <span class="sn-tooltip-text">{snTooltip.text}</span>
    <button class="sn-tooltip-copy" onclick={(e) => { e.stopPropagation(); copySn(snTooltip!.text); }} title="复制">
      <Icon name="content_copy" size={13} />
    </button>
  </div>
{/if}

<style>
  .device-list {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  .device-card {
    display: flex;
    flex-direction: column;
    gap: 4px;
    padding: 10px 12px;
    background: var(--bg-surface-light);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    cursor: pointer;
    transition: all var(--transition-fast);
    width: 100%;
    text-align: left;
    font-family: var(--font-sans);
    color: var(--text-primary);
    position: relative;
    overflow: hidden;
  }

  .device-card:hover {
    background: var(--bg-surface-hover);
    border-color: var(--border-light);
  }

  .device-card.selected {
    border-color: var(--accent);
  }

  .device-card.offline {
    opacity: 0.6;
  }

  .device-card.unauthorized {
    opacity: 0.7;
  }

  .card-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    min-width: 0;
  }

  .product-name {
    font-size: 13px;
    font-weight: 500;
    color: var(--text-primary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    flex: 1;
  }

  .device-shell-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 24px;
    height: 24px;
    padding: 0;
    border: none;
    border-radius: var(--radius-sm);
    background: transparent;
    color: var(--text-muted);
    cursor: pointer;
    flex-shrink: 0;
    opacity: 0;
    transition: all var(--transition-fast);
  }

  .device-card:hover .device-shell-btn {
    opacity: 1;
  }

  .device-shell-btn:hover {
    background: var(--bg-surface-hover);
    color: var(--text-primary);
  }

  .device-shell-btn:disabled {
    opacity: 0.2;
    pointer-events: none;
  }

  /* Right-corner selection triangle overlay */
  .corner-triangle {
    position: absolute;
    top: 0;
    right: 0;
    width: 0;
    height: 0;
    border-style: solid;
    border-width: 0 18px 18px 0;
    border-color: transparent var(--accent) transparent transparent;
  }

  .model {
    font-size: 11px;
    color: var(--text-secondary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    flex-shrink: 1;
  }

  .sn {
    font-size: 11px;
    font-family: var(--font-mono);
    color: var(--text-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    flex-shrink: 0;
    max-width: 50%;
    text-align: right;
  }

  /* SN tooltip — positioned at original text location */
  .sn-tooltip {
    position: fixed;
    display: flex;
    align-items: center;
    gap: 6px;
    max-width: min(600px, 92vw);
    padding: 1px 6px 1px 6px;
    background: var(--bg-surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    box-shadow: var(--popup-shadow);
    z-index: 200;
    pointer-events: auto;
  }

  .sn-tooltip-text {
    font-size: 11px;
    font-family: var(--font-mono);
    color: var(--text-secondary);
    white-space: nowrap;
    line-height: 1.45;
  }

  .sn-tooltip-copy {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    width: 20px;
    height: 20px;
    border: none;
    border-radius: var(--radius-sm);
    background: transparent;
    color: var(--text-muted);
    cursor: pointer;
    transition: all var(--transition-fast);
  }

  .sn-tooltip-copy:hover {
    background: var(--bg-surface-hover);
    color: var(--text-primary);
  }


</style>
