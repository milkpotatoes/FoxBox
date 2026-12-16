import { writable } from "svelte/store";

/** Global settings dialog visibility (opened from header gear / menus). */
export const settingsOpen = writable(false);
