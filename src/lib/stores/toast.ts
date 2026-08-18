import { writable } from "svelte/store";

export type ToastModule = "task" | "device" | "system" | "terminal";

export interface ToastAction {
  label: string;
  handler: () => void;
}

export interface Toast {
  id: number;
  module: ToastModule;
  title: string;
  message: string;
  type: "info" | "warn" | "error" | "success";
  actions?: ToastAction[];
  expanded?: boolean;
}

let _nextId = 0;

export const toasts = writable<Toast[]>([]);
export const centerVisible = writable<boolean>(false);
export const dndMode = writable<boolean>(false);

// Popups: temporary toast notifications that auto-dismiss
export const popupToasts = writable<Toast[]>([]);

let _dndMode = false;
let _centerVisible = false;
dndMode.subscribe(($v) => { _dndMode = $v; });
centerVisible.subscribe(($v) => { _centerVisible = $v; });

export function showToast(title: string, message: string, type: Toast["type"] = "info", module: ToastModule = "system", actions?: ToastAction[]) {
  const id = _nextId++;
  const toast: Toast = { id, module, title, message, type, actions, expanded: false };
  toasts.update(($t) => [...$t, toast]);

  // Show as popup unless DND silences it or center is open
  const isDndSilenced = type === "info" || type === "success";
  if (!(isDndSilenced && _dndMode) && !_centerVisible) {
    popupToasts.update(($p) => [...$p, toast]);
  }
}

export function toggleToastExpand(id: number) {
  toasts.update(($t) => $t.map((t) => t.id === id ? { ...t, expanded: !t.expanded } : t));
  popupToasts.update(($p) => $p.map((t) => t.id === id ? { ...t, expanded: !t.expanded } : t));
}

/** Remove a toast from popup display (timer expired or manually closed) */
export function dismissPopup(id: number) {
  popupToasts.update(($p) => $p.filter((t) => t.id !== id));
}

export function dismissToast(id: number) {
  toasts.update(($t) => $t.filter((t) => t.id !== id));
  popupToasts.update(($p) => $p.filter((t) => t.id !== id));
}

export function dismissModuleToasts(mod: ToastModule) {
  toasts.update(($t) => $t.filter((t) => t.module !== mod));
  popupToasts.update(($p) => $p.filter((t) => t.module !== mod));
}

export function dismissAllToasts() {
  toasts.set([]);
  popupToasts.set([]);
}

export function toggleCenter() {
  centerVisible.update(($v) => {
    const next = !$v;
    if (next) {
      popupToasts.set([]);
    }
    return next;
  });
}

export function toggleDnd() {
  dndMode.update(($v) => !$v);
}
