<script lang="ts">
  import Icon from "./Icon.svelte";
  import FoxLogo from "./FoxLogo.svelte";
  import { theme, setTheme } from "$lib/stores/theme";
  import { settingsOpen } from "$lib/stores/settings";
  const version = "v0.1.0";
</script>

<header class="app-header">
  <div class="header-left">
    <FoxLogo size={20} style="color: var(--accent)" />
    <span style="font-weight: 600; font-size: 14px;">狐狸工具箱</span>
    <span style="color: var(--text-muted); font-size: 12px;">FoxBox</span>
  </div>
  <div class="header-right">
    <button class="gear" onclick={() => settingsOpen.set(true)} title="设置" aria-label="设置">
      <Icon name="settings" size={16} />
    </button>
    <button
      class="theme-switch"
      class:light={$theme === "light"}
      onclick={() => setTheme($theme === "dark" ? "light" : "dark")}
      title={$theme === "dark" ? "切换到亮色主题" : "切换到暗色主题"}
      aria-label="切换主题"
    >
      <span class="switch-icon dim"><Icon name="dark_mode" size={10} /></span>
      <span class="switch-thumb">
        <Icon name={$theme === "light" ? "light_mode" : "dark_mode"} size={12} class="thumb-icon" />
      </span>
      <span class="switch-icon dim"><Icon name="light_mode" size={10} /></span>
    </button>
    <span class="version">{version}</span>
  </div>
</header>

<style>
  .gear {
    background: none;
    border: none;
    color: var(--text-muted);
    cursor: pointer;
    display: flex;
    align-items: center;
    padding: 3px;
    border-radius: 4px;
    flex-shrink: 0;
  }
  .gear:hover {
    background: var(--bg-surface-hover);
    color: var(--text-primary, #ddd);
  }
  .theme-switch {
    position: relative;
    display: flex;
    align-items: center;
    justify-content: space-between;
    width: 50px;
    height: 22px;
    padding: 0 4px;
    border: none;
    border-radius: 11px;
    background: #888;
    cursor: pointer;
    transition: background var(--transition-fast);
    flex-shrink: 0;
  }

  .theme-switch:hover {
    background: #777;
  }

  :global([data-theme="light"]) .theme-switch {
    background: #ccc;
  }

  :global([data-theme="light"]) .theme-switch:hover {
    background: #bbb;
  }

  .switch-icon.dim {
    z-index: 1;
    width: 14px;
    display: flex;
    align-items: center;
    justify-content: center;
    color: rgba(0, 0, 0, 0.3);
    flex-shrink: 0;
  }

  .switch-thumb {
    position: absolute;
    top: 2px;
    left: 2px;
    width: 18px;
    height: 18px;
    border-radius: 50%;
    background: white;
    display: flex;
    align-items: center;
    justify-content: center;
    transition: transform 0.3s cubic-bezier(0.4, 0, 0.2, 1);
    z-index: 2;
    overflow: hidden;
  }

  .theme-switch.light .switch-thumb {
    transform: translateX(28px);
  }

  .switch-thumb :global(.thumb-icon) {
    color: #555;
    animation: icon-pop 0.25s ease;
  }

  @keyframes icon-pop {
    0% {
      opacity: 0;
      transform: scale(0.5);
    }
    60% {
      transform: scale(1.15);
    }
    100% {
      opacity: 1;
      transform: scale(1);
    }
  }
</style>
