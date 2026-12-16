import { writable } from "svelte/store";

/** Global settings dialog visibility (opened from header gear / menus). */
export const settingsOpen = writable(false);

/** Active settings section; callers preselect it (e.g. "packs"). */
export const settingsTab = writable<"appearance" | "network" | "packs" | "about">("appearance");
