import { get, writable } from "svelte/store";
import { invoke } from "@tauri-apps/api/core";

/** Settings dialog visibility + active section (gear / menu entry points). */
export const settingsOpen = writable(false);
export const settingsTab = writable<
  "device" | "presets" | "appearance" | "network" | "tasks" | "packs" | "about"
>("device");

export interface AppSettings {
  device: { default_device: string };
  appearance: { terminal_font: string; terminal_font_size: number };
  network: { proxy_mode: string; proxy_url: string; trust_invalid_certs: boolean };
  output: { folder_template: string };
  presets: { apps: string[] };
}

export const DEFAULTS: AppSettings = {
  device: { default_device: "" },
  appearance: { terminal_font: "CaskaydiaCove NFM", terminal_font_size: 14 },
  network: { proxy_mode: "system", proxy_url: "", trust_invalid_certs: false },
  output: { folder_template: "" },
  presets: { apps: [] },
};

export const appSettings = writable<AppSettings>({ ...DEFAULTS });

/** Live terminal style stores (December parity: TerminalTab reads these,
 *  settings dialog hydrates them; existing terminals re-fit on change). */
export const terminalFont = writable(DEFAULTS.appearance.terminal_font);
export const terminalFontSize = writable(DEFAULTS.appearance.terminal_font_size);

export function hydrateTerminalStores(s: AppSettings) {
  terminalFont.set(s.appearance.terminal_font || DEFAULTS.appearance.terminal_font);
  terminalFontSize.set(s.appearance.terminal_font_size || DEFAULTS.appearance.terminal_font_size);
}

let loaded = false;
/** Load once (cached); returns the live settings object. */
export async function ensureSettings(): Promise<AppSettings> {
  if (!loaded) {
    try {
      const s = await invoke<AppSettings>("get_settings");
      const merged = { ...DEFAULTS, ...s };
      appSettings.set(merged);
      hydrateTerminalStores(merged);
      loaded = true;
    } catch {
      /* keep defaults; retry next time */
    }
  }
  return get(appSettings);
}
