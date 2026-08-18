import { writable } from "svelte/store";

export type Theme = "dark" | "light";

const STORAGE_KEY = "foxbox-theme";

function getInitialTheme(): Theme {
  const stored = localStorage.getItem(STORAGE_KEY);
  if (stored === "dark" || stored === "light") return stored;
  // Follow system preference
  if (window.matchMedia("(prefers-color-scheme: light)").matches) return "light";
  return "dark";
}

export const theme = writable<Theme>(getInitialTheme());

export function setTheme(t: Theme) {
  theme.set(t);
  localStorage.setItem(STORAGE_KEY, t);
  document.documentElement.setAttribute("data-theme", t);
}

// Initialize on load
if (typeof document !== "undefined") {
  document.documentElement.setAttribute("data-theme", getInitialTheme());
}

// Listen for system preference changes
if (typeof window !== "undefined") {
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", (e) => {
    if (!localStorage.getItem(STORAGE_KEY)) {
      setTheme(e.matches ? "dark" : "light");
    }
  });
}
