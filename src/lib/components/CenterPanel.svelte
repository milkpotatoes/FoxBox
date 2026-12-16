<script lang="ts">
  import { selectedDevices, apps, appsLoading, selectedApps, apiPort } from "$lib/stores";
  import { showToast } from "$lib/stores/toast";
  import { invoke } from "@tauri-apps/api/core";
  import { listen } from "@tauri-apps/api/event";
  import type { AppInfo, PackDef, PackResult } from "$lib/types";
  import Icon from "./Icon.svelte";
  import FoxLogo from "./FoxLogo.svelte";
  import { open, confirm } from "@tauri-apps/plugin-dialog";
  import { settingsOpen, settingsTab } from "$lib/stores/settings";

  let searchQuery = $state("");
  let searchInput: HTMLInputElement | undefined = $state();
  let errorMsg = $state("");
  let menuOpen = $state(false);
  let menuBtn: HTMLButtonElement | undefined = $state();
  type SortKey = "name" | "bundle" | "devices";
  let sortKey: SortKey = $state("name");
  let showSystemApps = $state(true);
  let showHiddenApps = $state(false);

  // Device filter: "all" | "common" | device ID
  let deviceFilter: string = $state("all");
  // Map bundle_name -> Set of device IDs that have this app
  let appDeviceMap = $state<Map<string, Set<string>>>(new Map());

  // Bundle name tooltip
  let bundleTooltip = $state<{ text: string; x: number; y: number } | null>(null);
  let bundleTooltipTimer: ReturnType<typeof setTimeout> | undefined;

  function onBundleMouseEnter(text: string, e: MouseEvent) {
    clearTimeout(bundleTooltipTimer);
    const el = e.currentTarget as HTMLElement;
    const rect = el.getBoundingClientRect();
    bundleTooltip = { text, x: rect.left, y: rect.top };
  }

  function onBundleMouseLeave() {
    bundleTooltipTimer = setTimeout(() => { bundleTooltip = null; }, 120);
  }

  function onTooltipMouseEnter() {
    clearTimeout(bundleTooltipTimer);
  }

  function onTooltipMouseLeave() {
    bundleTooltipTimer = setTimeout(() => { bundleTooltip = null; }, 120);
  }

  async function copyBundleName(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      bundleTooltip = null;
    } catch {
      // fallback
    }
  }

  // Launch an app on the first selected device
  async function launchApp(app: AppInfo) {
    if (!app.is_launchable || !app.module_name) return;
    const device = $selectedDevices[0];
    if (!device) return;
    try {
      const result = await invoke<string>("launch_app", {
        deviceId: device.id,
        bundleName: app.bundle_name,
        abilityName: app.module_name,
      });
      showToast(app.app_name, `启动命令已发送: ${result || "ok"}`, "info", "system");
    } catch (e) {
      showToast(app.app_name, `启动失败: ${e}`, "error", "system");
    }
  }

  // Uninstall an app from all selected devices
  async function uninstallApp(app: AppInfo) {
    const device = $selectedDevices[0];
    if (!device) return;
    try {
      const result = await invoke<string>("uninstall_app", {
        deviceId: device.id,
        bundleName: app.bundle_name,
      });
      showToast(app.app_name, `卸载结果: ${result || "ok"}`, "success", "system");
    } catch (e) {
      showToast(app.app_name, `卸载失败: ${e}`, "error", "system");
    }
  }

  // Per-device runtime cache: stores AppInfo[] including is_system from background loading
  // Keyed by device ID. Persists across device selection changes.
  const appCache = new Map<string, AppInfo[]>();

  // Build icon URL from the HTTP API endpoint. Returns empty string if API port not ready.
  function iconUrl(bundleName: string): string {
    const port = $apiPort;
    if (!port) return "";
    return `http://localhost:${port}/icon/${encodeURIComponent(bundleName)}`;
  }

  // Monogram fallback: first character of the app name on a tint derived
  // deterministically from the bundle name (stable across reloads).
  function initialOf(name: string): string {
    const chars = [...(name || "").trim()];
    if (chars.length === 0) return "?";
    const c = chars[0]!;
    return /[a-z]/.test(c) ? c.toUpperCase() : c;
  }

  const MONO_HUES = [214, 158, 28, 342, 262, 96, 12, 190, 318, 56];
  function monoStyle(key: string): string {
    let h = 2166136261;
    for (let i = 0; i < key.length; i++) {
      h ^= key.charCodeAt(i);
      h = Math.imul(h, 16777619) >>> 0;
    }
    const hue = MONO_HUES[h % MONO_HUES.length]!;
    return `--mono-bg: hsl(${hue}, 42%, 40%); --mono-bg2: hsl(${(hue + 24) % 360}, 48%, 52%)`;
  }

  // Quick-add a pack through the registry API: get -> append def -> set.
  // An archive def pointing at an executable comes back as
  // needs_confirmation -> explicit consent -> resubmit as executable kind.
  async function quickAddPack(kind: "file" | "dir") {
    try {
      const picked = kind === "file"
        ? await open({
            multiple: false,
            title: "选择图标包（zip / tar / tar.gz / 可执行 pack）",
          })
        : await open({
            directory: true,
            multiple: false,
            title: "选择图标包目录（需包含 manifest.json 与 icons/）",
          });
      if (!picked) return;
      const p = String(picked).replace(/[\\/]+$/, "");
      const cur = await invoke<{ packs: PackDef[] }>("get_icon_packs");
      const base = p.split(/[\\/]/).pop() || "pack";
      const name = cur.packs.some((x) => x.name === base) ? `${base}-${cur.packs.length + 1}` : base;
      const def: PackDef = {
        name,
        type: "archive",
        res_path: p,
        exe_path: "",
        command: [],
        args: [],
        env: {},
        allow_exec: true,
        enabled: true,
        added_at: Math.floor(Date.now() / 1000),
        bundles: 0,
      };
      let r = await invoke<{ results: PackResult[]; overlay_total: number }>("set_icon_packs", { packs: [...cur.packs, def] });
      if (r.results.some((x) => x.status === "needs_confirmation" && x.name === name)) {
        const ok = await confirm(
          `“${name}” 是执行型图标包：加载将以你的用户权限运行（系统装有 bwrap 时会自动沙箱化）。\n\n仅加载你信任且已合法获取的包。`,
          { kind: "warning", title: "可执行图标包 — 安全确认", okLabel: "信任并加载", cancelLabel: "取消" },
        );
        if (ok) {
          const conv: PackDef = { ...def, type: "executable", exe_path: def.res_path, res_path: "" };
          r = await invoke("set_icon_packs", { packs: [...cur.packs, conv] });
        } else {
          r = await invoke("set_icon_packs", { packs: cur.packs });
          return;
        }
      }
      const mine = r.results.find((x) => x.name === name);
      if (mine?.status === "ok") {
        showToast("图标包已加载（内存覆盖，不写入数据库）", `${name}: ${mine.bundles} 个，覆盖层共 ${r.overlay_total}`, "success");
      } else if (mine) {
        showToast("图标包加载失败", `${name}: ${mine.status}${mine.error ? " — " + mine.error : ""}`, "error");
      }
      fetchIconsInBackground();
    } catch (e) {
      showToast("图标包操作失败", String(e), "error");
    }
  }

  async function clearIconPacks() {
    try {
      const ok = await confirm(
        "将卸载所有已注册的图标包并清空内存覆盖层（SQLite 缓存不受影响，因为 pack 图标从未入库）。",
        { kind: "warning", title: "清除图标包覆盖层", okLabel: "清除", cancelLabel: "取消" },
      );
      if (!ok) return;
      await invoke("set_icon_packs", { packs: [] });
      showToast("图标包覆盖层已清除", "注册表与内存覆盖均已卸载", "info");
      fetchIconsInBackground();
    } catch (e) {
      showToast("清除失败", String(e), "error");
    }
  }

  // Refresh apps for ALL selected devices, merge into unified list.
  // If `force` is true, re-fetch app list from devices (but preserve cached is_system).
  // If `force` is false (device selection change), use cache when available.
  async function refreshApps(force = false) {
    if ($selectedDevices.length === 0) {
      $apps = [];
      return;
    }
    $appsLoading = true;
    errorMsg = "";
    try {
      // Fetch apps from each selected device in parallel
      const results = await Promise.all(
        $selectedDevices.map(async (device) => {
          // Use cache if available and not forcing refresh
          if (!force && appCache.has(device.id)) {
            return { deviceId: device.id, apps: appCache.get(device.id)! };
          }
          try {
            const list = await invoke<AppInfo[]>("list_apps", { deviceId: device.id });
            // Merge is_system from cache if refreshing
            if (force && appCache.has(device.id)) {
              const cached = appCache.get(device.id)!;
              const cachedMap = new Map(cached.map((a) => [a.bundle_name, a.is_system]));
              for (const app of list) {
                if (cachedMap.has(app.bundle_name) && cachedMap.get(app.bundle_name)) {
                  app.is_system = true;
                }
              }
            }
            appCache.set(device.id, list);
            return { deviceId: device.id, apps: list };
          } catch {
            return { deviceId: device.id, apps: (appCache.get(device.id) ?? []) as AppInfo[] };
          }
        })
      );

      // Merge: key by bundle_name, count devices, set icon URLs
      const appMap = new Map<string, AppInfo>();
      const devMap = new Map<string, Set<string>>();
      for (const { deviceId, apps: deviceApps } of results) {
        for (const app of deviceApps) {
          const existing = appMap.get(app.bundle_name);
          if (existing) {
            existing.device_count = (existing.device_count ?? 1) + 1;
            devMap.get(app.bundle_name)!.add(deviceId);
          } else {
            appMap.set(app.bundle_name, {
              ...app,
              // Only preserve icon_url if it's already a valid HTTP URL (from cache).
              // Freshly fetched apps from the device have empty icon_url.
              // This prevents 404 errors from the browser requesting uncached icons.
              icon_url: app.icon_url?.startsWith("http") ? app.icon_url : "",
              device_count: 1,
            });
            devMap.set(app.bundle_name, new Set([deviceId]));
          }
        }
      }
      appDeviceMap = devMap;

      $apps = [...appMap.values()];

      // Trigger background fetch for uncached icons
      fetchIconsInBackground();
    } catch (e) {
      console.error("Failed to list apps:", e);
      errorMsg = String(e);
      $apps = [];
    } finally {
      $appsLoading = false;
    }
  }

  async function fetchIconsInBackground() {
    const bundles = $apps.map((a) => a.bundle_name);
    if (bundles.length === 0) return;

    try {
      // This triggers background fetching of uncached icons from the AppGallery API.
      // Cached icons are already served via the /icon/<bundle> HTTP endpoint.
      // Newly fetched icons will be announced via "icon-loaded" events.
      const results = await invoke<Array<{ bundle_name: string; cached: boolean; app_name: string }>>(
        "fetch_icons",
        { bundleNames: bundles }
      );

      // Apply icon_url for cached icons and app_name updates
      if (results && results.length > 0) {
        const resultMap = new Map(results.map((r) => [r.bundle_name, r]));
        $apps = $apps.map((app) => {
          const result = resultMap.get(app.bundle_name);
          if (!result) return app;
          const updates: Partial<AppInfo> = {};
          // Only set icon_url for apps that have a cached icon in SQLite
          if (result.cached) {
            updates.icon_url = iconUrl(app.bundle_name);
          }
          // Apply app_name from API if it's better than the bundle-derived default
          if (result.app_name && result.app_name !== app.bundle_name
            && app.app_name === app.bundle_name.split(".").pop()) {
            updates.app_name = result.app_name;
          }
          if (Object.keys(updates).length === 0) return app;
          // Sync icon_url to runtime cache as well
          if (updates.icon_url) {
            for (const [, cached] of appCache) {
              const ca = cached.find((a) => a.bundle_name === app.bundle_name);
              if (ca) ca.icon_url = updates.icon_url!;
            }
          }
          return { ...app, ...updates };
        });
      }
    } catch (e) {
      console.error("Failed to fetch icons:", e);
    }
  }

  // Refresh apps when selected devices change (use cache if available)
  $effect(() => {
    // Depend on selectedDevices
    const devs = $selectedDevices;
    if (devs.length > 0) {
      refreshApps(false);
      // Auto-focus the list body when devices are first selected
      requestAnimationFrame(() => listBodyEl?.focus());
    } else {
      $apps = [];
      $selectedApps = new Set();
    }
  });

  // Listen for background is_system updates from the backend
  let unlistenSystemInfo: (() => void) | undefined;
  $effect(() => {
    (async () => {
      unlistenSystemInfo = await listen<{ bundle_name: string; is_system: boolean }>(
        "app-system-info",
        (event) => {
          const { bundle_name, is_system } = event.payload;
          if (is_system) {
            // Update runtime cache
            for (const [, cached] of appCache) {
              const app = cached.find((a) => a.bundle_name === bundle_name);
              if (app) app.is_system = true;
            }
          }
          apps.update(($apps) =>
            $apps.map((a) =>
              a.bundle_name === bundle_name
                ? { ...a, is_system: a.is_system || is_system }
                : a
            )
          );
        }
      );
    })();
    return () => { unlistenSystemInfo?.(); };
  });

  // Listen for background icon-loaded events from the backend
  let unlistenIconLoaded: (() => void) | undefined;
  $effect(() => {
    (async () => {
      unlistenIconLoaded = await listen<{ bundle_name: string; icon_url: string; app_name: string }>(
        "icon-loaded",
        (event) => {
          const { bundle_name, app_name } = event.payload;
          // Icon is now in the SQLite cache; update icon_url with cache-busting param
          // so the browser re-fetches from the /icon/ HTTP endpoint.
          const newUrl = iconUrl(bundle_name) + "?t=" + Date.now();
          // Update runtime cache
          for (const [, cached] of appCache) {
            const app = cached.find((a) => a.bundle_name === bundle_name);
            if (app) {
              app.icon_url = newUrl;
              if (app_name && app_name !== bundle_name && app.app_name === bundle_name.split(".").pop()) {
                app.app_name = app_name;
              }
            }
          }
          apps.update(($apps) =>
            $apps.map((a) => {
              if (a.bundle_name !== bundle_name) return a;
              return {
                ...a,
                icon_url: newUrl,
                app_name: app_name && app_name !== bundle_name && a.app_name === bundle_name.split(".").pop()
                  ? app_name
                  : a.app_name,
              };
            })
          );
        }
      );
    })();
    return () => { unlistenIconLoaded?.(); };
  });

  // Startup pack warm-up finished -> re-query presence so overlay icons show
  let unlistenPacksLoaded: (() => void) | undefined;
  $effect(() => {
    (async () => {
      unlistenPacksLoaded = await listen("icon-packs-loaded", () => {
        fetchIconsInBackground();
      });
    })();
    return () => { unlistenPacksLoaded?.(); };
  });

  // Filtered & sorted apps
  let filteredApps = $derived.by(() => {
    let list = $apps;

    // Device filter
    if (deviceFilter === "common") {
      const total = $selectedDevices.length;
      list = list.filter((a) => (a.device_count ?? 0) >= total);
    } else if (deviceFilter !== "all") {
      list = list.filter((a) => appDeviceMap.get(a.bundle_name)?.has(deviceFilter));
    }

    if (!showHiddenApps) {
      // Only show launchable apps (have a main entry via wukong appinfo)
      list = list.filter((a) => a.is_launchable);
    }
    if (!showSystemApps) {
      // Exclude system apps regardless of hidden setting
      list = list.filter((a) => !a.is_system);
    }

    if (searchQuery.trim()) {
      const q = searchQuery.toLowerCase();
      list = list.filter(
        (a) =>
          a.app_name.toLowerCase().includes(q) ||
          a.bundle_name.toLowerCase().includes(q)
      );
    }

    // Sort
    list = [...list].sort((a, b) => {
      if (sortKey === "name") {
        return appDisplayName(a).localeCompare(appDisplayName(b));
      } else if (sortKey === "bundle") {
        return a.bundle_name.localeCompare(b.bundle_name);
      } else if (sortKey === "devices") {
        return (b.device_count ?? 0) - (a.device_count ?? 0);
      }
      return 0;
    });

    return list;
  });

  function appDisplayName(app: AppInfo): string {
    if (app.app_name && app.app_name !== app.bundle_name) {
      return app.app_name;
    }
    const parts = app.bundle_name.split(".");
    return parts[parts.length - 1] || app.bundle_name;
  }

  // Selection state
  let lastClickedIndex = $state(-1); // anchor for shift+click range

  // Box selection state
  let boxSelect = $state<{ active: boolean; startX: number; startY: number; currentX: number; currentY: number; mode: "replace" | "add" | "subtract" } | null>(null);
  let listBodyEl: HTMLDivElement | undefined = $state();
  let gridEl: HTMLDivElement | undefined = $state();

  function selectAll() {
    const next = new Set($selectedApps);
    for (const a of filteredApps) next.add(a.bundle_name);
    $selectedApps = next;
  }

  function invertSelection() {
    const next = new Set($selectedApps);
    for (const a of filteredApps) {
      if (next.has(a.bundle_name)) {
        next.delete(a.bundle_name);
      } else {
        next.add(a.bundle_name);
      }
    }
    $selectedApps = next;
  }

  function clearSelection() {
    const next = new Set($selectedApps);
    for (const a of filteredApps) next.delete(a.bundle_name);
    $selectedApps = next;
  }

  function handleCardClick(index: number, bundleName: string, e: MouseEvent) {
    if (e.shiftKey) {
      // Range selection: select from lastClickedIndex to current index
      const start = lastClickedIndex >= 0 ? lastClickedIndex : index;
      const from = Math.min(start, index);
      const to = Math.max(start, index);
      // Always append range to existing selection
      const next = new Set($selectedApps);
      for (let i = from; i <= to; i++) {
        next.add(filteredApps[i].bundle_name);
      }
      $selectedApps = next;
    } else {
      // Default click: toggle (append/remove)
      const next = new Set($selectedApps);
      if (next.has(bundleName)) {
        next.delete(bundleName);
      } else {
        next.add(bundleName);
      }
      $selectedApps = next;
    }
    // Update anchor: set when selecting, clear when deselecting
    if ($selectedApps.has(bundleName)) {
      lastClickedIndex = index;
    } else {
      lastClickedIndex = -1;
    }
  }

  // Focus tracking: the app-list-body owns focus for keyboard shortcuts.
  // When an input inside the toolbar is focused, shortcuts pass through to the browser.
  // When the list body itself or a card inside it has focus, shortcuts are active.
  let listFocused = $state(false);

  function onListBodyFocusIn() {
    // Focus entered the list body — check if it's on an input (shouldn't be, but guard)
    const active = document.activeElement;
    if (active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA" || (active as HTMLElement).isContentEditable)) {
      listFocused = false;
    } else {
      listFocused = true;
    }
  }

  function onListBodyFocusOut() {
    // Use rAF to check if focus moved to another element inside the list body
    // (Svelte re-renders can cause transient focusout)
    requestAnimationFrame(() => {
      if (listBodyEl && listBodyEl.contains(document.activeElement)) {
        const active = document.activeElement;
        if (active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA" || (active as HTMLElement).isContentEditable)) {
          listFocused = false;
        } else {
          listFocused = true;
        }
      } else {
        listFocused = false;
      }
    });
  }

  // Keyboard shortcuts — only active when the app list body has focus
  $effect(() => {
    const handler = (e: KeyboardEvent) => {
      if (!listFocused) return;
      if (e.key === "a" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        e.stopPropagation();
        selectAll();
      } else if (e.key === "Escape") {
        e.preventDefault();
        if (menuOpen) {
          menuOpen = false;
        } else {
          clearSelection();
        }
      } else if (e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        searchInput?.focus();
      }
    };
    window.addEventListener("keydown", handler, true);
    return () => window.removeEventListener("keydown", handler, true);
  });

  // Box (rubber-band) selection
  const AUTO_SCROLL_EDGE = 40; // px from edge to trigger auto-scroll
  const AUTO_SCROLL_MAX_SPEED = 12; // px per frame
  let autoScrollRaf = 0;

  function onListBodyMouseDown(e: MouseEvent) {
    // Only start on empty area (not on cards, buttons, inputs)
    if (e.button !== 0) return;
    if ((e.target as HTMLElement).closest(".app-card, button, input, a")) return;

    const rect = listBodyEl!.getBoundingClientRect();
    const scrollTop = listBodyEl!.scrollTop;
    const scrollLeft = listBodyEl!.scrollLeft;
    const mode = e.shiftKey ? "subtract" : e.ctrlKey || e.metaKey ? "add" : "replace";
    const sx = Math.max(0, Math.min(e.clientX - rect.left, rect.width)) + scrollLeft;
    const sy = Math.max(0, Math.min(e.clientY - rect.top, rect.height)) + scrollTop;

    boxSelect = {
      active: true,
      startX: sx,
      startY: sy,
      currentX: sx,
      currentY: sy,
      mode,
    };

    // For replace mode, clear selection immediately
    if (mode === "replace") {
      $selectedApps = new Set();
    }

    let lastMouseY = e.clientY;

    const onGlobalMouseMove = (ev: MouseEvent) => {
      if (!boxSelect?.active || !listBodyEl) return;
      ev.preventDefault();
      lastMouseY = ev.clientY;
      const r = listBodyEl.getBoundingClientRect();
      const st = listBodyEl.scrollTop;
      const sl = listBodyEl.scrollLeft;
      const cx = Math.max(0, Math.min(ev.clientX - r.left, r.width)) + sl;
      const cy = Math.max(0, Math.min(ev.clientY - r.top, r.height)) + st;
      boxSelect.currentX = cx;
      boxSelect.currentY = cy;
      applyBoxSelection();
    };

    // Auto-scroll loop
    const autoScroll = () => {
      if (!boxSelect?.active || !listBodyEl) return;
      const r = listBodyEl.getBoundingClientRect();
      const relY = lastMouseY - r.top;
      let scrolled = false;

      if (relY < 0 && listBodyEl.scrollTop > 0) {
        // Mouse above — scroll up
        const speed = Math.min(AUTO_SCROLL_MAX_SPEED, Math.ceil((-relY / AUTO_SCROLL_EDGE) * AUTO_SCROLL_MAX_SPEED));
        listBodyEl.scrollTop -= speed;
        scrolled = true;
      } else if (relY > r.height && listBodyEl.scrollTop < listBodyEl.scrollHeight - listBodyEl.clientHeight) {
        // Mouse below — scroll down
        const over = relY - r.height;
        const speed = Math.min(AUTO_SCROLL_MAX_SPEED, Math.ceil((over / AUTO_SCROLL_EDGE) * AUTO_SCROLL_MAX_SPEED));
        listBodyEl.scrollTop += speed;
        scrolled = true;
      }

      if (scrolled) {
        // Update box selection to reflect new scroll position
        const st = listBodyEl.scrollTop;
        const clampedY = Math.max(0, Math.min(lastMouseY - r.top, r.height)) + st;
        boxSelect.currentY = clampedY;
        applyBoxSelection();
      }

      autoScrollRaf = requestAnimationFrame(autoScroll);
    };

    const onGlobalMouseUp = () => {
      if (boxSelect?.active) {
        boxSelect.active = false;
        setTimeout(() => { boxSelect = null; }, 0);
      }
      cancelAnimationFrame(autoScrollRaf);
      window.removeEventListener("mouseup", onGlobalMouseUp);
      window.removeEventListener("mousemove", onGlobalMouseMove);
    };

    window.addEventListener("mouseup", onGlobalMouseUp);
    window.addEventListener("mousemove", onGlobalMouseMove);
    autoScrollRaf = requestAnimationFrame(autoScroll);
  }

  function applyBoxSelection() {
    if (!boxSelect?.active || !listBodyEl || !gridEl) return;

    const bodyRect = listBodyEl.getBoundingClientRect();
    const scrollTop = listBodyEl.scrollTop;
    const scrollLeft = listBodyEl.scrollLeft;
    const x1 = Math.min(boxSelect.startX, boxSelect.currentX);
    const y1 = Math.min(boxSelect.startY, boxSelect.currentY);
    const x2 = Math.max(boxSelect.startX, boxSelect.currentX);
    const y2 = Math.max(boxSelect.startY, boxSelect.currentY);

    const cards = gridEl.querySelectorAll(".app-card");
    const next = boxSelect.mode === "replace" ? new Set<string>() : new Set($selectedApps);

    cards.forEach((card, i) => {
      if (i >= filteredApps.length) return;
      const cardRect = card.getBoundingClientRect();
      const cx1 = cardRect.left - bodyRect.left + scrollLeft;
      const cy1 = cardRect.top - bodyRect.top + scrollTop;
      const cx2 = cx1 + cardRect.width;
      const cy2 = cy1 + cardRect.height;

      const intersects = cx1 < x2 && cx2 > x1 && cy1 < y2 && cy2 > y1;
      const bundle = filteredApps[i].bundle_name;

      if (boxSelect!.mode === "subtract") {
        if (intersects) next.delete(bundle);
      } else {
        if (intersects) next.add(bundle);
      }
    });

    $selectedApps = next;
  }

  // Reset anchor when filtered list changes
  let prevFilteredLength = $state(0);
  $effect(() => {
    if (filteredApps.length !== prevFilteredLength) {
      lastClickedIndex = -1;
      prevFilteredLength = filteredApps.length;
    }
  });

  let totalDevices = $derived($selectedDevices.length);
</script>

<div class="center-panel">
  {#if $selectedDevices.length === 0}
    <div class="welcome">
      <FoxLogo size={64} class="logo" />
      <h2>狐狸工具箱</h2>
      <p>选择设备并创建任务以开始</p>
      <p style="color: var(--warning);">← 请先在左侧选择设备</p>
    </div>
  {:else}
    <div class="app-list-header">
      <div class="app-list-title">
        <h3>应用列表</h3>
        <span class="app-count">{$selectedApps.size} / {filteredApps.length}</span>
      </div>
      <div class="app-list-toolbar">
        <button class="btn-icon" onclick={() => refreshApps(true)} title="刷新应用列表">
          {#if $appsLoading}
            <Icon name="hourglass_top" size={16} />
          {:else}
            <Icon name="refresh" size={16} />
          {/if}
        </button>
        <input
          type="text"
          placeholder="搜索应用..."
          bind:value={searchQuery}
          bind:this={searchInput}
          class="toolbar-search"
          onkeydown={(e) => {
            if (e.key === "Escape") {
              e.preventDefault();
              searchQuery = "";
              listBodyEl?.focus();
            }
          }}
        />
        <div class="filter-group">
          <button class="filter-btn" class:active={deviceFilter === "all"} onclick={() => (deviceFilter = "all")}>全部</button>
          <button class="filter-btn" class:active={deviceFilter === "common"} onclick={() => (deviceFilter = "common")}>公共</button>
          {#each $selectedDevices as device}
            <button class="filter-btn" class:active={deviceFilter === device.id} onclick={() => (deviceFilter = device.id)}>{device.id.length > 12 ? device.id.slice(0, 4) + '...' + device.id.slice(-4) : device.id}</button>
          {/each}
        </div>
        <div class="toolbar-spacer"></div>
        <button class="toolbar-btn" onclick={selectAll} title="全选">
          <Icon name="select_all" size={14} />
          <span>全选</span>
        </button>
        <button class="toolbar-btn" onclick={invertSelection} title="反选">
          <Icon name="swap_horiz" size={14} />
          <span>反选</span>
        </button>
        <button class="toolbar-btn" class:disabled={$selectedApps.size === 0} onclick={clearSelection} title="取消选择">
          <Icon name="deselect" size={14} />
          <span>取消</span>
        </button>
        <div class="menu-container">
          <button class="btn-icon" bind:this={menuBtn} onclick={() => (menuOpen = !menuOpen)} title="更多操作">
            <Icon name="more_vert" size={16} />
          </button>
          {#if menuOpen}
            <div class="menu-overlay" role="presentation" onclick={() => (menuOpen = false)}></div>
            <div class="menu-dropdown">
              <div class="menu-section">
                <div class="menu-section-title">排序</div>
                <button class="menu-item" class:active={sortKey === "name"} onclick={() => { sortKey = "name"; menuOpen = false; }}>
                  <Icon name="sort_by_alpha" size={16} />
                  <span>按名称</span>
                  {#if sortKey === "name"}<Icon name="check" size={14} class="menu-check" />{/if}
                </button>
                <button class="menu-item" class:active={sortKey === "bundle"} onclick={() => { sortKey = "bundle"; menuOpen = false; }}>
                  <Icon name="code" size={16} />
                  <span>按包名</span>
                  {#if sortKey === "bundle"}<Icon name="check" size={14} class="menu-check" />{/if}
                </button>
                <button class="menu-item" class:active={sortKey === "devices"} onclick={() => { sortKey = "devices"; menuOpen = false; }}>
                  <Icon name="devices" size={16} />
                  <span>按设备数</span>
                  {#if sortKey === "devices"}<Icon name="check" size={14} class="menu-check" />{/if}
                </button>
              </div>
              <div class="menu-divider"></div>
              <button class="menu-item" class:active={showHiddenApps} onclick={() => { showHiddenApps = !showHiddenApps; menuOpen = false; }}>
                <Icon name={showHiddenApps ? "check_box" : "check_box_outline_blank"} size={16} />
                <span>显示隐藏应用</span>
              </button>
              <button class="menu-item" class:active={showSystemApps} onclick={() => { showSystemApps = !showSystemApps; menuOpen = false; }}>
                <Icon name={showSystemApps ? "check_box" : "check_box_outline_blank"} size={16} />
                <span>显示系统应用</span>
              </button>
              <div class="menu-divider"></div>
              <button class="menu-item" onclick={() => { menuOpen = false; quickAddPack("file"); }}>
                <Icon name="folder_zip" size={16} />
                <span>加载图标包 (文件)</span>
              </button>
              <button class="menu-item" onclick={() => { menuOpen = false; quickAddPack("dir"); }}>
                <Icon name="folder_open" size={16} />
                <span>加载图标包 (目录)</span>
              </button>
              <button class="menu-item" onclick={() => { menuOpen = false; settingsTab.set("packs"); settingsOpen.set(true); }}>
                <Icon name="tune" size={16} />
                <span>图标包设置…</span>
              </button>
              <button class="menu-item" onclick={() => { menuOpen = false; clearIconPacks(); }}>
                <Icon name="layers_clear" size={16} />
                <span>清除图标包覆盖层</span>
              </button>
            </div>
          {/if}
        </div>
      </div>
    </div>

    <div
      class="app-list-body"
      role="listbox"
      bind:this={listBodyEl}
      tabindex="0"
      onfocusin={onListBodyFocusIn}
      onfocusout={onListBodyFocusOut}
      onmousedown={(e) => {
        // If clicking on empty area (not card/input), focus the list body
        if (!(e.target as HTMLElement).closest(".app-card, button, input, a")) {
          listBodyEl?.focus();
        }
        onListBodyMouseDown(e);
      }}
    >
      {#if $appsLoading}
        <div class="app-list-loading">
          <span>加载中...</span>
        </div>
      {:else if errorMsg}
        <div class="app-list-empty">
          <Icon name="warning" size={32} class="icon" />
          <span>{errorMsg}</span>
          <button class="btn btn-secondary" onclick={() => refreshApps(true)}>重试</button>
        </div>
      {:else if filteredApps.length === 0}
        <div class="app-list-empty">
          <Icon name="devices" size={32} class="icon" />
          <span>{searchQuery ? "未找到匹配的应用" : "无应用"}</span>
        </div>
      {:else}
        <!-- svelte-ignore a11y_no_static_element_interactions a11y_click_events_have_key_events -->
        <div
          class="app-grid"
          bind:this={gridEl}
        >
          {#each filteredApps as app, index (app.bundle_name + app.module_name)}
            {@const isSelected = $selectedApps.has(app.bundle_name)}
            <!-- svelte-ignore a11y_no_static_element_interactions a11y_click_events_have_key_events -->
            <div
              class="app-card"
              class:selected={isSelected}
              class:system-app={app.is_system}
              role="checkbox"
              aria-checked={isSelected}
              tabindex="0"
              onclick={(e) => handleCardClick(index, app.bundle_name, e)}
              onkeydown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); handleCardClick(index, app.bundle_name, e as any); } }}
            >
              <div class="app-icon">
                {#if app.icon_url}
                  <img
                    src={app.icon_url}
                    alt={app.app_name}
                    class="app-icon-img"
                    onerror={(e) => { const img = e.target as HTMLImageElement; img.style.display = "none"; }}
                  />
                {:else}
                  <div class="app-icon-mono" style={monoStyle(app.bundle_name)} aria-hidden="true">
                    {initialOf(appDisplayName(app) || app.bundle_name)}
                  </div>
                {/if}
                {#if app.is_launchable && app.module_name}
                  <!-- svelte-ignore a11y_no_static_element_interactions -->
                  <button
                    class="app-icon-launch"
                    title="启动应用"
                    onclick={(e) => { e.stopPropagation(); launchApp(app); }}
                  >
                    <Icon name="play_arrow" size={20} class="material-symbols-filled" />
                  </button>
                {/if}
              </div>
              <div class="app-details">
                <span class="app-name" title={appDisplayName(app)}>{appDisplayName(app)}</span>
                <span
                  class="app-bundle"
                  onmouseenter={(e) => onBundleMouseEnter(app.bundle_name, e)}
                  onmouseleave={onBundleMouseLeave}
                >{app.bundle_name}</span>
              </div>

              <div class="app-card-actions">
                <!-- Device count dot — also serves as selection indicator -->
                {#if app.device_count}
                  <span
                    class="device-count-dot"
                    class:selected={isSelected}
                    title="已安装在 {app.device_count}/{totalDevices} 台设备"
                  >
                    {app.device_count}
                  </span>
                {/if}
                {#if !app.is_system}
                  <!-- svelte-ignore a11y_no_static_element_interactions -->
                  <button
                    class="app-uninstall-btn"
                    title="卸载"
                    onclick={(e) => { e.stopPropagation(); uninstallApp(app); }}
                  >
                    <Icon name="delete" size={14} />
                  </button>
                {/if}
              </div>
            </div>
          {/each}
        </div>
      {/if}
      {#if boxSelect?.active}
        <div
          class="box-select-rect"
          style="left:{Math.min(boxSelect.startX, boxSelect.currentX)}px;top:{Math.min(boxSelect.startY, boxSelect.currentY)}px;width:{Math.abs(boxSelect.currentX - boxSelect.startX)}px;height:{Math.abs(boxSelect.currentY - boxSelect.startY)}px;"
        ></div>
      {/if}
    </div>
  {/if}
  {#if bundleTooltip}
    <!-- svelte-ignore a11y_no_static_element_interactions -->
    <div
      class="bundle-tooltip"
      style="left:{bundleTooltip.x}px;top:{bundleTooltip.y}px;"
      onmouseenter={onTooltipMouseEnter}
      onmouseleave={onTooltipMouseLeave}
    >
      <span class="bundle-tooltip-text">{bundleTooltip.text}</span>
      <button class="bundle-tooltip-copy" onclick={(e) => { e.stopPropagation(); copyBundleName(bundleTooltip!.text); }} title="复制">
        <Icon name="content_copy" size={13} />
      </button>
    </div>
  {/if}
</div>

<style>
  /* Selected count badge */
  :global(.selected-count) {
    font-size: 11px;
    color: var(--accent);
    font-weight: 500;
    font-family: var(--font-sans);
  }

  /* Toolbar layout: [refresh] [search] === [select menu] [more menu] */
  .toolbar-spacer {
    flex: 1;
    min-width: 0;
  }

  .toolbar-search {
    flex: 1;
    max-width: 200px;
    min-width: 60px;
  }

  .toolbar-btn {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 3px 8px;
    border: none;
    border-radius: var(--radius-sm);
    background: transparent;
    color: var(--text-secondary);
    font-size: 12px;
    font-family: var(--font-sans);
    cursor: pointer;
    transition: all var(--transition-fast);
    white-space: nowrap;
  }

  .toolbar-btn:hover {
    background: var(--bg-surface-hover);
    color: var(--text-primary);
  }

  .toolbar-btn.disabled {
    opacity: 0.4;
    pointer-events: none;
  }

  /* Selected card */
  .app-card.selected {
    border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 12%, var(--bg-surface-light));
  }

  .app-card.selected:hover {
    background: color-mix(in srgb, var(--accent) 18%, var(--bg-surface-hover));
  }

  /* Device count dot (top-right corner, inside card) — doubles as selection indicator */
  .device-count-dot {
    position: absolute;
    top: 5px;
    right: 5px;
    min-width: 18px;
    height: 18px;
    border-radius: 9px;
    background: var(--badge-bg);
    color: var(--badge-color);
    font-size: 10px;
    font-weight: 600;
    line-height: 1;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: 0 5px;
    pointer-events: none;
    transition: background var(--transition-fast), color var(--transition-fast);
  }

  /* Selected state: accent fill + white text */
  .device-count-dot.selected {
    background: var(--accent);
    color: white;
  }

  /* Monogram fallback: hashed tint + app initial */
  .app-icon-mono {
    width: 48px;
    height: 48px;
    flex-shrink: 0;
    border-radius: 22%;
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 600;
    font-size: 22px;
    color: #fff;
    background: linear-gradient(135deg, var(--mono-bg, #3d80fc), var(--mono-bg2, #4f8bfc));
    user-select: none;
  }

  /* Launch button overlay on app icon */
  .app-icon {
    position: relative;
  }

  /* When using fallback icon, background is in the SVG itself */

  /* Subtle filter for consistent visual depth */
  .app-icon-img,
  .app-icon-mono {
    filter: var(--icon-drop-shadow);
    transition: filter var(--transition-fast);
  }

  /* Darken icon on hover so the launch button is visible */
  .app-icon:hover .app-icon-img,
  .app-icon:hover .app-icon-mono {
    filter: brightness(var(--icon-brightness-hover)) var(--icon-drop-shadow);
  }

  .app-icon-launch:hover {
    background: var(--icon-overlay-hover);
  }
  .app-icon-launch {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    background: transparent;
    border: none;
    border-radius: 12px;
    color: white;
    cursor: pointer;
    opacity: 0;
    transition: opacity var(--transition-fast);
  }

  .app-icon:hover .app-icon-launch {
    opacity: 1;
  }

  .app-icon-launch:hover {
    background: var(--icon-overlay-hover);
  }

  /* Card actions (right side) */
  .app-card-actions {
    display: flex;
    align-items: center;
    gap: 4px;
    flex-shrink: 0;
    margin-left: auto;
  }

  .app-uninstall-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 24px;
    height: 24px;
    border-radius: 50%;
    border: none;
    background: transparent;
    color: var(--text-muted);
    cursor: pointer;
    transition: all var(--transition-fast);
    opacity: 0;
  }

  .app-card:hover .app-uninstall-btn {
    opacity: 1;
  }

  .app-uninstall-btn:hover {
    background: var(--error-dim);
    color: var(--error);
  }

  /* Override app-card to relative for positioning the dot */
  .app-card {
    position: relative;
  }

  /* App list body — focusable container for keyboard shortcuts */
  .app-list-body {
    position: relative;
    outline: none;
  }

  .box-select-rect {
    position: absolute;
    border: 1px solid var(--accent);
    background: color-mix(in srgb, var(--accent) 15%, transparent);
    pointer-events: none;
    z-index: 10;
  }

  /* Overflow menu */
  .menu-container {
    position: relative;
  }

  .menu-overlay {
    position: fixed;
    inset: 0;
    z-index: 90;
  }

  .menu-dropdown {
    position: absolute;
    top: calc(100% + 4px);
    right: 0;
    min-width: 180px;
    background: var(--bg-surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    box-shadow: var(--dropdown-shadow);
    padding: 4px 0;
    z-index: 100;
  }

  .menu-section-title {
    padding: 6px 12px 4px;
    font-size: 11px;
    font-weight: 600;
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: 0.5px;
  }

  .menu-divider {
    height: 1px;
    background: var(--border);
    margin: 4px 0;
  }

  .menu-item {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    padding: 6px 12px;
    border: none;
    background: transparent;
    color: var(--text-primary);
    font-size: 13px;
    font-family: var(--font-sans);
    cursor: pointer;
    transition: background var(--transition-fast);
    white-space: nowrap;
  }

  .menu-item:hover {
    background: var(--bg-surface-hover);
  }

  .menu-item.active {
    color: var(--accent);
  }

  :global(.menu-check) {
    margin-left: auto;
    color: var(--accent);
  }

  /* Bundle name tooltip — positioned at original text location */
  .bundle-tooltip {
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

  .bundle-tooltip-text {
    font-size: 11px;
    font-family: var(--font-mono);
    color: var(--text-secondary);
    white-space: nowrap;
    line-height: 1.45;
  }

  .bundle-tooltip-copy {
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

  .bundle-tooltip-copy:hover {
    background: var(--bg-surface-hover);
    color: var(--text-primary);
  }
</style>
