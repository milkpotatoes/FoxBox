<script lang="ts">
  import { invoke } from "@tauri-apps/api/core";
  import { listen } from "@tauri-apps/api/event";
  import { theme } from "$lib/stores/theme";
  import { appSettings } from "$lib/stores/settings";

  let {
    id,
    command,
    onexit,
    onref,
    onunref,
    onprocessname,
  }: {
    id: number;
    command?: string;
    onexit: () => void;
    onref: (id: number, ref: { fit: () => void; refresh: () => void; initializing: boolean }) => void;
    onunref: (id: number) => void;
    onprocessname: (id: number, name: string) => void;
  } = $props();

  let container = $state<HTMLDivElement>();
  let initializing = $state(true);
  let terminal: any;
  let fitAddon: any;
  let ptyId = $state<number | undefined>(undefined);

  // Terminal themes
  const darkTheme = {
    background: "#252526",
    foreground: "#cccccc",
    cursor: "#aeafad",
    selectionBackground: "rgba(173, 214, 255, 0.3)",
    selectionForeground: "#cccccc",
    black: "#252526",
    red: "#f44747",
    green: "#6a9955",
    yellow: "#d7ba7d",
    blue: "#569cd6",
    magenta: "#c586c0",
    cyan: "#4ec9b0",
    white: "#cccccc",
    brightBlack: "#666666",
    brightRed: "#f44747",
    brightGreen: "#6a9955",
    brightYellow: "#d7ba7d",
    brightBlue: "#569cd6",
    brightMagenta: "#c586c0",
    brightCyan: "#4ec9b0",
    brightWhite: "#e0e0e0",
  };

  const lightTheme = {
    background: "#f3f3f3",
    foreground: "#333333",
    cursor: "#333333",
    selectionBackground: "rgba(0, 120, 212, 0.3)",
    selectionForeground: "#333333",
    black: "#f3f3f3",
    red: "#cd3131",
    green: "#008000",
    yellow: "#949800",
    blue: "#0451a5",
    magenta: "#bc05bc",
    cyan: "#0598bc",
    white: "#333333",
    brightBlack: "#666666",
    brightRed: "#cd3131",
    brightGreen: "#008000",
    brightYellow: "#949800",
    brightBlue: "#0451a5",
    brightMagenta: "#bc05bc",
    brightCyan: "#0598bc",
    brightWhite: "#666666",
  };

  function getTermTheme() {
    return $theme === "light" ? lightTheme : darkTheme;
  }

  // Measure the system scrollbar width by creating a guaranteed-scrollable
  // temporary element.  This works even when .xterm-viewport currently shows
  // no scrollbar (overflow-y: auto), unlike xterm.js's own measurement which
  // falls back to 15px when the viewport has no scrollbar.
  function measureScrollBarWidth(): number {
    const outer = document.createElement('div');
    outer.style.cssText = 'visibility:hidden;overflow:scroll;position:absolute;top:-9999px;width:100px;height:100px';
    document.body.appendChild(outer);
    const width = outer.offsetWidth - outer.clientWidth;
    document.body.removeChild(outer);
    return width;
  }

  function fit() {
    if (!fitAddon || !terminal || terminal._disposed || !container) return;
    // Skip if container is not visible (display:none)
    if (container.clientWidth === 0 || container.clientHeight === 0) return;
    try {
      // Correct xterm.js's scrollBarWidth before FitAddon uses it.
      const actual = measureScrollBarWidth();
      if (terminal._core?.viewport) {
        terminal._core.viewport.scrollBarWidth = actual;
      }
      // Check proposed dimensions before fitting to avoid unnecessary
      // resize → PTY resize → content reflow when dimensions haven't changed
      const proposed = fitAddon.proposeDimensions();
      if (proposed && proposed.cols === terminal.cols && proposed.rows === terminal.rows) {
        return;
      }
      fitAddon.fit();
    } catch {}
  }

  function refresh() {
    if (!terminal || terminal._disposed) return;
    try {
      fitAddon?.fit();
      terminal.refresh(0, terminal.buffer.active.length - 1);
    } catch {}
  }

  // Register ref with parent whenever state changes
  $effect(() => {
    onref(id, { fit, refresh, initializing });
  });

  // Poll the foreground process name every 1 second
  $effect(() => {
    if (ptyId === undefined) return;
    const currentPtyId = ptyId;

    const interval = setInterval(async () => {
      try {
        const name = await invoke<string>("get_pty_process_name", { id: currentPtyId });
        onprocessname(id, name);
      } catch {
        // PTY may have exited or be unavailable
      }
    }, 1000);

    return () => clearInterval(interval);
  });

  $effect(() => {
    if (!container) return;

    let cancelled = false;
    let unlistenOutput: (() => void) | undefined;
    let unlistenExit: (() => void) | undefined;
    let resizeObserver: ResizeObserver | undefined;
    let term: any;
    let onPaste: EventListener | undefined;

    (async () => {
      if (cancelled) return;

      // Wait for fonts to load before creating the terminal,
      // so FitAddon can measure cell dimensions correctly.
      await document.fonts.ready;
      if (cancelled) return;

      const { Terminal } = await import("@xterm/xterm");
      const { FitAddon } = await import("@xterm/addon-fit");
      if (cancelled) return;

      term = new Terminal({
        theme: getTermTheme(),
        fontFamily: `'${$appSettings.appearance.terminal_font || "CaskaydiaCove NFM"}', monospace`,
        fontSize: $appSettings.appearance.terminal_font_size || 14,
        lineHeight: 1.2,
        cursorBlink: true,
        cursorStyle: "block",
        scrollback: 5000,
        convertEol: true,
      });

      const fa = new FitAddon();
      term.loadAddon(fa);
      term.open(container);

      fitAddon = fa;
      terminal = term;

      // Wait for the container to have stable dimensions before fitting.
      // This fixes the first-line-not-visible bug by ensuring xterm.js
      // calculates the correct terminal size before any content is written.
      await new Promise<void>((resolve) => {
        const tryFit = () => {
          if (cancelled) { resolve(); return; }
          if (!container) { resolve(); return; }
          const w = container.clientWidth;
          const h = container.clientHeight;
          if (w > 0 && h > 0) {
            fa.fit();
            resolve();
          } else {
            requestAnimationFrame(tryFit);
          }
        };
        requestAnimationFrame(() => requestAnimationFrame(tryFit));
      });

      if (cancelled) return;

      // Spawn PTY — now with terminal dimensions
      try {
        // Track whether we've received the first PTY output to fix
        // the first-line-not-visible bug on initial activation.
        let firstOutputReceived = false;

        // Use a mutable reference so the listener can match the ptyId
        // even though it's set before spawn_pty returns.
        let currentPtyId: number | undefined;

        // Listen for PTY output BEFORE spawning to avoid race condition:
        // fast processes (e.g. hdc shell) may emit the prompt before
        // the listener is registered.
        unlistenOutput = (await listen<{ id: number; data: string }>("pty-output", (event) => {
          if (event.payload.id === currentPtyId && terminal && !terminal._disposed) {
            const binary = atob(event.payload.data);
            const bytes = new Uint8Array(binary.length);
            for (let i = 0; i < binary.length; i++) {
              bytes[i] = binary.charCodeAt(i);
            }
            terminal.write(bytes);
            // Force a redraw after the first output to ensure the first line
            // is visible — the viewport scroll position may not be at 0.
            if (!firstOutputReceived) {
              firstOutputReceived = true;
              requestAnimationFrame(() => {
                if (terminal && !terminal._disposed) {
                  try {
                    terminal.refresh(0, terminal.buffer.active.length - 1);
                    // Scroll to top to ensure first line is visible
                    const viewport = container?.querySelector('.xterm-viewport') as HTMLElement | null;
                    if (viewport) {
                      viewport.scrollTop = 0;
                    }
                  } catch {}
                }
              });
            }
          }
        }));

        // Listen for PTY exit BEFORE spawning
        unlistenExit = (await listen<{ id: number }>("pty-exit", (event) => {
          if (event.payload.id === currentPtyId) {
            onexit();
          }
        }));

        // Now spawn the PTY — listeners are already in place
        const spawnArgs: Record<string, unknown> = { rows: term.rows, cols: term.cols };
        if (command) spawnArgs.command = command;
        const spawnedId = await invoke<number>("spawn_pty", spawnArgs);
        ptyId = spawnedId;
        currentPtyId = spawnedId;

        // Forward user input to PTY
        term.onData((data: string) => {
          invoke("pty_write", { id: ptyId, data }).catch((e) => {
            console.error("PTY write error:", e);
          });
        });

        // Handle paste from keyboard shortcut (Ctrl+Shift+V)
        onPaste = ((e: Event) => {
          const text = (e as CustomEvent).detail as string;
          if (ptyId !== undefined) {
            invoke("pty_write", { id: ptyId, data: text }).catch(() => {});
          }
        }) as EventListener;
        document.addEventListener("terminal-paste", onPaste);

        // Resize PTY when terminal resizes
        term.onResize(({ cols, rows }: { cols: number; rows: number }) => {
          invoke("pty_resize", { id: ptyId, rows, cols }).catch(() => {});
        });

        // Fetch initial process name
        try {
          const name = await invoke<string>("get_pty_process_name", { id: ptyId });
          onprocessname(id, name);
        } catch {}
      } catch (e) {
        console.error("Failed to spawn PTY:", e);
        term.writeln(`\r\n\x1b[31mError: Failed to spawn PTY: ${e}\x1b[0m`);
      }

      // ResizeObserver to refit when container size changes.
      // Debounced to avoid excessive fit → PTY resize cycles during
      // rapid container size changes (e.g. dragging the panel handle).
      let resizeTimer: number | undefined;
      resizeObserver = new ResizeObserver(() => {
        clearTimeout(resizeTimer);
        resizeTimer = window.setTimeout(() => {
          if (!cancelled && fa) {
            // Skip if container is hidden
            if (container && container.clientWidth > 0 && container.clientHeight > 0) {
              try {
                const actual = measureScrollBarWidth();
                if (term._core?.viewport) {
                  term._core.viewport.scrollBarWidth = actual;
                }
                const proposed = fa.proposeDimensions();
                if (proposed && proposed.cols === term.cols && proposed.rows === term.rows) {
                  return;
                }
                fa.fit();
              } catch {}
            }
          }
        }, 80);
      });
      resizeObserver.observe(container);

      initializing = false;
    })();

    return () => {
      cancelled = true;
      resizeObserver?.disconnect();
      unlistenOutput?.();
      unlistenExit?.();
      document.removeEventListener("terminal-paste", onPaste!);
      if (ptyId !== undefined) {
        invoke("kill_pty", { id: ptyId }).catch(() => {});
      }
      if (term && !term._disposed) {
        term.dispose();
      }
      onunref(id);
    };
  });

  // Update terminal theme when app theme changes
  $effect(() => {
    const currentTheme = $theme; // track dependency
    if (terminal && !terminal._disposed) {
      terminal.options.theme = currentTheme === "light" ? lightTheme : darkTheme;
    }
  });
</script>

<div class="terminal-container" bind:this={container}></div>
