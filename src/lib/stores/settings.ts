import { get, writable } from "svelte/store";
import { invoke } from "@tauri-apps/api/core";

/** Settings dialog visibility + active section (gear / menu entry points). */
export const settingsOpen = writable(false);
export const settingsTab = writable<"appearance" | "network" | "output" | "packs" | "about">("appearance");

export interface AppSettings {
  appearance: { terminal_font: string; terminal_font_size: number };
  network: { proxy_mode: string; proxy_url: string; trust_invalid_certs: boolean };
  output: { folder_template: string };
  presets: { apps: string[] };
}

export const DEFAULTS: AppSettings = {
  appearance: { terminal_font: "CaskaydiaCove NFM", terminal_font_size: 14 },
  network: { proxy_mode: "system", proxy_url: "", trust_invalid_certs: false },
  output: { folder_template: "" },
  presets: { apps: [] },
};

export const appSettings = writable<AppSettings>({ ...DEFAULTS });

let loaded = false;
/** Load once (cached); returns the live settings object. */
export async function ensureSettings(): Promise<AppSettings> {
  if (!loaded) {
    try {
      const s = await invoke<AppSettings>("get_settings");
      appSettings.set({ ...DEFAULTS, ...s });
      loaded = true;
    } catch {
      /* keep defaults; retry next time */
    }
  }
  return get(appSettings);
}

export async function persistSettings(s: AppSettings): Promise<void> {
  appSettings.set(s);
  loaded = true;
  await invoke("save_settings", { settings: s });
}
