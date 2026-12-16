<script lang="ts">
  import { invoke } from "@tauri-apps/api/core";
  import { open, confirm } from "@tauri-apps/plugin-dialog";
  import { showToast } from "$lib/stores/toast";
  import { settingsOpen, settingsTab, appSettings, ensureSettings, type AppSettings } from "$lib/stores/settings";
  import { theme, setTheme } from "$lib/stores/theme";
  import { devices } from "$lib/stores";
  import Icon from "./Icon.svelte";
  import type { PackDef, PackResult } from "$lib/types";

  type Sec = "device" | "presets" | "appearance" | "network" | "tasks" | "packs" | "about";

  const NAV: { id: Sec; label: string; sub?: string }[] = [
    { id: "device", label: "设备" },
    { id: "presets", label: "应用预设" },
    { id: "appearance", label: "外观" },
    { id: "network", label: "网络代理" },
    { id: "tasks", label: "任务选项", sub: "输出目录" },
    { id: "packs", label: "图标包" },
    { id: "about", label: "关于" },
  ];

  let s = $state<AppSettings>({
    device: { default_device: "" },
    appearance: { terminal_font: "CaskaydiaCove NFM", terminal_font_size: 14 },
    network: { proxy_mode: "system", proxy_url: "", trust_invalid_certs: false },
    output: { folder_template: "" },
    presets: { apps: [] },
  });
  let snapshot = $state("");
  let contentEl: HTMLDivElement | undefined = $state();
  let saving = $state(false);
  let appDataDir = $state("");

  const dirty = $derived(JSON.stringify(s) !== snapshot);
  const expanded = $state<Record<string, boolean>>({ tasks: false });

  $effect(() => {
    if ($settingsOpen) {
      void loadAll();
    }
  });

  async function loadAll() {
    const v = await ensureSettings();
    s = structuredClone(v);
    snapshot = JSON.stringify(v);
    void loadPacks();
    appDataDir = await invoke<string>("get_app_data_dir").catch(() => "");
  }

  function navTo(id: Sec) {
    settingsTab.set(id);
    contentEl?.querySelector(`[data-sec="${id}"]`)?.scrollIntoView({ behavior: "smooth", block: "start" });
    if (id === "tasks") expanded.tasks = true;
  }

  async function saveAll() {
    saving = true;
    try {
      await invoke("save_settings", { settings: s });
      appSettings.set(structuredClone(s));
      snapshot = JSON.stringify(s);
      showToast("设置", "设置已保存", "success");
    } catch (e) {
      showToast("设置", `保存失败: ${e}`, "error");
    } finally {
      saving = false;
    }
  }

  // ── presets ────────────────────────────────────────────────
  let presetInput = $state("");
  let fileEl: HTMLInputElement | undefined = $state();

  function addPreset() {
    const b = presetInput.trim();
    if (!b || s.presets.apps.includes(b)) return;
    s.presets.apps = [...s.presets.apps, b];
    presetInput = "";
  }
  function removePreset(b: string) {
    s.presets.apps = s.presets.apps.filter((x) => x !== b);
  }
  async function importPresets() {
    const p = await open({ multiple: false, filters: [{ name: "JSON", extensions: ["json"] }] });
    if (!p) return;
    try {
      const text = await invoke<string>("read_text_file", { path: String(p) });
      const arr = JSON.parse(text);
      if (!Array.isArray(arr)) throw new Error("not a JSON array");
      s.presets.apps = Array.from(new Set<string>([...s.presets.apps, ...arr.map((x: unknown) => String(x))]));
      showToast("设置", `已导入 ${arr.length} 个预设`, "success");
    } catch (e) {
      showToast("设置", `导入失败: ${e}`, "error");
    }
  }
  function exportPresets() {
    const blob = new Blob([JSON.stringify(s.presets.apps, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "foxbox-presets.json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    showToast("设置", "已导出预设", "success");
  }

  // ── icon packs (live overlay registry; new feature section) ─
  let packs = $state<PackDef[]>([]);
  let overlayTotal = $state(0);
  let loading = $state(false);
  let packsSaving = $state(false);
  let results = $state<Record<string, PackResult>>({});
  const emptyForm = {
    name: "", type: "archive" as PackDef["type"], res_path: "", exe_path: "",
    command: "", args: "", env: "", allow_exec: false, enabled: true,
  };
  let f = $state({ ...emptyForm });

  async function loadPacks() {
    loading = true;
    try {
      const r = await invoke<{ packs: PackDef[]; overlay_total: number }>("get_icon_packs");
      packs = r.packs ?? [];
      overlayTotal = r.overlay_total ?? 0;
    } catch (e) {
      showToast("读取图标包注册表失败", String(e), "error");
    } finally {
      loading = false;
    }
  }
  const splitTokens = (x: string) => (x.trim() ? x.trim().split(/\s+/) : []);
  function parseEnv(x: string): Record<string, string> {
    const m: Record<string, string> = {};
    for (const line of x.split(/\r?\n/)) {
      const t = line.trim();
      if (!t || t.startsWith("#")) continue;
      const i = t.indexOf("=");
      if (i > 0) m[t.slice(0, i).trim()] = t.slice(i + 1).trim();
    }
    return m;
  }
  async function browseRes(dir: boolean) {
    const p = await open(dir ? { directory: true, multiple: false } : { multiple: false });
    if (p) f.res_path = String(p);
  }
  async function browseExe() {
    const p = await open({ multiple: false, title: "选择图标包可执行文件" });
    if (p) f.exe_path = String(p);
  }
  function addPack() {
    const def: PackDef = {
      name: f.name.trim(),
      type: f.type,
      res_path: f.type === "archive" ? f.res_path.trim() : "",
      exe_path: f.type === "executable" ? f.exe_path.trim() : "",
      command: f.type === "command" ? splitTokens(f.command) : [],
      args: splitTokens(f.args),
      env: parseEnv(f.env),
      allow_exec: f.type === "archive" ? true : f.allow_exec,
      enabled: f.enabled,
      added_at: Math.floor(Date.now() / 1000),
      bundles: 0,
    };
    if (def.type === "archive" && !def.res_path) return showToast("缺少路径", "请先选择压缩包或目录", "warn");
    if (def.type === "executable" && !def.exe_path) return showToast("缺少路径", "请先选择可执行 pack", "warn");
    if (def.type === "command" && def.command.length === 0) return showToast("缺少命令", "command 至少包含可执行文件名", "warn");
    if (!def.name) def.name = (def.res_path || def.exe_path || def.command[0] || "pack").split(/[\\/]/).pop() || "pack";
    if (packs.some((p) => p.name === def.name)) def.name = def.name + "-" + (packs.length + 1);
    packs = [...packs, def];
    f = { ...emptyForm };
  }
  function movePack(i: number, d: number) {
    const j = i + d;
    if (j < 0 || j >= packs.length) return;
    const arr = [...packs];
    [arr[i], arr[j]] = [arr[j], arr[i]];
    packs = arr;
  }
  async function applyPacks() {
    packsSaving = true;
    try {
      let r = await invoke<{ results: PackResult[]; overlay_total: number }>("set_icon_packs", { packs });
      const map: Record<string, PackResult> = {};
      for (const res of r.results) map[res.name] = res;
      const pending = r.results.filter((x) => x.status === "needs_confirmation");
      for (const p of pending) {
        const ok = await confirm(
          `“${p.name}” 是执行型图标包：将以你的用户权限运行（bwrap 可用时自动沙箱化）。\n\n仅在你信任且已合法获取该包时确认。`,
          { kind: "warning", title: "可执行图标包 — 安全确认", okLabel: "信任并加载", cancelLabel: "禁用该项" },
        );
        if (ok) {
          packs = packs.map((d) => d.name === p.name
            ? { ...d, allow_exec: true, type: d.type === "archive" ? "executable" : d.type,
                exe_path: d.type === "archive" ? d.res_path : d.exe_path, res_path: d.type === "archive" ? "" : d.res_path }
            : d);
        } else {
          packs = packs.map((d) => (d.name === p.name ? { ...d, enabled: false } : d));
        }
      }
      if (pending.length) {
        r = await invoke<{ results: PackResult[]; overlay_total: number }>("set_icon_packs", { packs });
        for (const res of r.results) map[res.name] = res;
      }
      results = map;
      overlayTotal = r.overlay_total;
      const cur = await invoke<{ packs: PackDef[] }>("get_icon_packs");
      packs = cur.packs ?? [];
      const bad = Object.values(map).filter((x) => x.status === "error" || x.status === "missing");
      const okn = Object.values(map).filter((x) => x.status === "ok").length;
      showToast("图标包设置已应用",
        `${okn} 个已加载（覆盖层 ${overlayTotal}）` + (bad.length ? `；失败 ${bad.map((b) => b.name).join(" ")}` : ""),
        bad.length ? "warn" : "success");
    } catch (e) {
      showToast("应用失败", String(e), "error");
    } finally {
      packsSaving = false;
    }
  }

  const OUTPUT_PLACEHOLDER = "如：{name}-{date}（留空 = 由脚本决定）";
</script>

{#if $settingsOpen}
  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <!-- svelte-ignore a11y_click_events_have_key_events -->
  <div class="modal-overlay" role="presentation" onclick={() => settingsOpen.set(false)}>
    <!-- svelte-ignore a11y_click_events_have_key_events -->
    <div class="modal" role="dialog" aria-modal="true" aria-label="设置" tabindex="-1" onclick={(e) => e.stopPropagation()}>
      <header class="modal-header">
        <h2>设置</h2>
        <div class="header-actions">
          <button class="btn btn-primary header-save" class:dirty onclick={saveAll} disabled={saving || !dirty}>
            {saving ? "保存中…" : "保存"}{#if dirty && !saving}<span class="dot"></span>{/if}
          </button>
          <button class="btn-icon" title="关闭" onclick={() => settingsOpen.set(false)}><Icon name="close" size={14} /></button>
        </div>
      </header>

      <div class="modal-body">
        <nav class="settings-nav">
          {#each NAV as g (g.id)}
            <div class="nav-group">
              <button class="nav-group-row" class:active={$settingsTab === g.id} onclick={() => navTo(g.id)}>
                {#if g.sub}
                  <span class="nav-chevron" class:open={expanded[g.id]}></span>
                {:else}
                  <span class="nav-chevron ph"></span>
                {/if}
                <span class="nav-label">{g.label}</span>
              </button>
              {#if g.sub && expanded[g.id]}
                <div class="nav-sub">
                  <button class="nav-sub-row" onclick={() => navTo(g.id)}>{g.sub}</button>
                </div>
              {/if}
            </div>
          {/each}
        </nav>

        <div class="settings-content" bind:this={contentEl}>
          <!-- 设备 -->
          <section class="settings-section" data-sec="device">
            <h3 class="section-title">设备</h3>
            <label class="field">
              <span class="field-label">默认设备</span>
              <select class="text-input" bind:value={s.device.default_device}>
                <option value="">无</option>
                {#each $devices as d (d.id)}
                  <option value={d.id}>{d.model || d.name || d.id}</option>
                {/each}
              </select>
            </label>
            <span class="field-hint">启动时自动选中的设备；未发现设备时留空。</span>
          </section>

          <div class="section-divider"></div>

          <!-- 应用预设 -->
          <section class="settings-section" data-sec="presets">
            <div class="section-title-row">
              <h3 class="section-title">应用预设</h3>
              <div class="section-actions">
                <button class="btn-ghost" onclick={() => fileEl?.click()} title="从 JSON 数组文件导入">导入</button>
                <button class="btn-ghost" onclick={exportPresets} disabled={s.presets.apps.length === 0}>导出</button>
              </div>
            </div>
            <input bind:this={fileEl} type="file" accept=".json" class="hidden-file" onchange={() => { void importPresets(); if (fileEl) fileEl.value = ""; }} />
            {#if s.presets.apps.length === 0}
              <div class="empty-state"><span>暂无预设应用</span></div>
            {:else}
              <div class="presets-table">
                <div class="presets-row presets-head"><span>名称</span><span>包名</span><span>操作</span></div>
                {#each s.presets.apps as b (b)}
                  <div class="presets-row">
                    <span class="cell-list" title="点击复制"><!-- svelte-ignore a11y_click_events_have_key_events --><span class="bundle-name" onclick={() => navigator.clipboard.writeText(b)}>{b.split(".").pop()}</span></span>
                    <span class="cell-bundles"><span class="bundles-preview">{b}</span></span>
                    <button class="btn-icon del" title="移除" onclick={() => removePreset(b)}><Icon name="delete" size={12} /></button>
                  </div>
                {/each}
              </div>
            {/if}
            <div class="preset-add">
              <input class="text-input" placeholder="添加包名，如 com.example.app" bind:value={presetInput}
                onkeydown={(e) => e.key === "Enter" && addPreset()} />
              <button class="btn btn-primary" onclick={addPreset} disabled={!presetInput.trim()}>添加</button>
            </div>
          </section>

          <div class="section-divider"></div>

          <!-- 外观 -->
          <section class="settings-section" data-sec="appearance">
            <h3 class="section-title">外观</h3>
            <div class="field">
              <span class="field-label">主题</span>
              <div class="radio-line">
                <label class="radio-option"><input type="radio" name="set-theme" checked={$theme === "dark"} onchange={() => setTheme("dark")} /><span>深色</span></label>
                <label class="radio-option"><input type="radio" name="set-theme" checked={$theme === "light"} onchange={() => setTheme("light")} /><span>浅色</span></label>
              </div>
            </div>
            <label class="field">
              <span class="field-label">终端字体</span>
              <select class="text-input" bind:value={s.appearance.terminal_font}>
                <option value="CaskaydiaCove NFM">CaskaydiaCove NFM</option>
                <option value="Hack Nerd Font">Hack Nerd Font</option>
                <option value="MiSans VF">MiSans VF</option>
              </select>
            </label>
            <label class="field">
              <span class="field-label">终端字号</span>
              <input class="text-input num" type="number" min="10" max="24"
                value={s.appearance.terminal_font_size}
                oninput={(e) => (s.appearance.terminal_font_size = Number((e.target as HTMLInputElement).value) || 14)} />
            </label>
          </section>

          <div class="section-divider"></div>

          <!-- 网络代理 -->
          <section class="settings-section" data-sec="network">
            <h3 class="section-title">网络代理</h3>
            <div class="field">
              <span class="field-label">代理模式</span>
              <div class="proxy-options">
                <label class="radio-option"><input type="radio" name="pmode" value="system" bind:group={s.network.proxy_mode} /><span>跟随系统</span></label>
                <label class="radio-option"><input type="radio" name="pmode" value="custom" bind:group={s.network.proxy_mode} /><span>自定义</span></label>
                <label class="radio-option"><input type="radio" name="pmode" value="direct" bind:group={s.network.proxy_mode} /><span>直连</span></label>
              </div>
            </div>
            {#if s.network.proxy_mode === "custom"}
              <label class="field">
                <span class="field-label">代理地址</span>
                <input class="text-input" placeholder="http://127.0.0.1:7890" bind:value={s.network.proxy_url} />
              </label>
              <span class="field-hint">需带 scheme（http://），形如 IP:端口。</span>
            {/if}
            <label class="cert-toggle">
              <input type="checkbox" bind:checked={s.network.trust_invalid_certs} />
              <span class="cert-toggle-label">信任无效证书</span>
              <span class="cert-toggle-hint">仅限内网实验室端点（HTTPS 证书校验放行）</span>
            </label>
          </section>

          <div class="section-divider"></div>

          <!-- 任务选项 -->
          <section class="settings-section" data-sec="tasks">
            <h3 class="section-title">任务选项</h3>
            <label class="field">
              <span class="field-label">输出目录模板</span>
              <input class="text-input" placeholder={OUTPUT_PLACEHOLDER} bind:value={s.output.folder_template} />
            </label>
            <span class="field-hint">
              令牌：{`{name}`} 任务名（净化+限长）· {`{date}`} YYYY-MM-DD · {`{time}`} HH:MM:SS · {`{id}`} 任务 ID；
              未知令牌丢弃，未含 id 时追加 “-&lt;id&gt;” 后缀。留空 = 由脚本决定。
            </span>
          </section>

          <div class="section-divider"></div>

          <!-- 图标包（新增功能） -->
          <section class="settings-section" data-sec="packs">
            <div class="section-title-row">
              <h3 class="section-title">图标包</h3>
              <div class="section-actions">
                <button class="btn btn-primary header-save" onclick={applyPacks} disabled={packsSaving}>{packsSaving ? "应用中…" : "应用"}</button>
              </div>
            </div>
            <span class="field-hint">运行时覆盖层（注册表 {packs.length} 项 · 覆盖 {overlayTotal} 图标 · 顺序即优先级）；不写入数据库，卸载零残留。</span>
            {#if loading}
              <div class="empty-state"><span>加载中…</span></div>
            {:else if packs.length === 0}
              <div class="empty-state"><span>暂无注册项，在下方添加</span></div>
            {:else}
              <div class="presets-table">
                <div class="presets-row presets-head"><span>名称/类型</span><span>来源</span><span>状态 · 操作</span></div>
                {#each packs as p, i (p.name + i)}
                  {@const st = results[p.name]}
                  <div class="presets-row" class:off={!p.enabled}>
                    <span class="cell-list">
                      <input type="checkbox" checked={p.enabled} onchange={() => { p.enabled = !p.enabled; packs = packs; }} title="启用/停用" aria-label="启用 {p.name}" />
                      <span class="bundle-name">{p.name}</span>
                      <span class="badge t-{p.type}">{p.type}</span>
                    </span>
                    <span class="cell-bundles"><span class="bundles-preview" title={p.res_path || p.exe_path || p.command.join(" ")}>
                      {p.type === "command" ? [...p.command, ...p.args].join(" ") : p.type === "executable" ? p.exe_path : p.res_path}</span></span>
                    <span class="cell-ops">
                      {#if st?.status === "ok"}<span class="badge ok">{st.bundles}</span>
                      {:else if st?.status === "missing"}<span class="badge bad">缺失</span>
                      {:else if st?.status === "needs_confirmation"}<span class="badge warn">待确认</span>
                      {:else if st?.status === "error"}<span class="badge bad" title={st.error}>错误</span>
                      {:else if p.bundles > 0}<span class="badge dim">{p.bundles}</span>{/if}
                      <button class="btn-icon" title="上移" disabled={i === 0} onclick={() => movePack(i, -1)}><Icon name="arrow_upward" size={11} /></button>
                      <button class="btn-icon" title="下移" disabled={i === packs.length - 1} onclick={() => movePack(i, 1)}><Icon name="arrow_downward" size={11} /></button>
                      <button class="btn-icon del" title="移除" onclick={() => (packs = packs.filter((_, x) => x !== i))}><Icon name="delete" size={11} /></button>
                    </span>
                  </div>
                {/each}
              </div>
            {/if}

            <div class="pack-form">
              <div class="pf-row">
                <input class="text-input" placeholder="名称（留空自动）" bind:value={f.name} />
                <select class="text-input sel" bind:value={f.type}>
                  <option value="archive">archive 压缩包/目录</option>
                  <option value="executable">executable 可执行 pack</option>
                  <option value="command">command 事件流命令</option>
                </select>
                {#if f.type === "archive"}
                  <input class="text-input" placeholder="zip/tar/tar.gz/目录" bind:value={f.res_path} />
                  <button class="btn-ghost" onclick={() => browseRes(false)}>文件</button>
                  <button class="btn-ghost" onclick={() => browseRes(true)}>目录</button>
                {:else if f.type === "executable"}
                  <input class="text-input" placeholder="pack 可执行文件" bind:value={f.exe_path} />
                  <button class="btn-ghost" onclick={browseExe}>选择</button>
                {:else}
                  <input class="text-input" placeholder="命令 argv（空白分隔）" bind:value={f.command} />
                {/if}
                <button class="btn btn-primary" onclick={addPack}>加入</button>
              </div>
              <div class="pf-row sub">
                <input class="text-input" placeholder="附加参数（可选）" bind:value={f.args} />
                <input class="text-input" placeholder="env：KEY=V KEY2=V2（可选）" bind:value={f.env} />
                {#if f.type !== "archive"}
                  <label class="cert-toggle">
                    <input type="checkbox" bind:checked={f.allow_exec} />
                    <span class="cert-toggle-label">我信任该程序（bwrap 可用时自动沙箱化）</span>
                  </label>
                {/if}
              </div>
            </div>
          </section>

          <div class="section-divider"></div>

          <!-- 关于 -->
          <section class="settings-section" data-sec="about">
            <h3 class="section-title">关于</h3>
            <div class="about-row"><span class="about-name">应用</span><span>狐狸工具箱 FoxBox</span></div>
            <div class="about-row"><span class="about-name">版本</span><span class="about-version">v{__APP_VERSION__}（GUI=内核 · 前端内嵌）</span></div>
            <div class="about-row"><span class="about-name">构建</span><span>{new Date().toLocaleDateString()}</span></div>
            <div class="about-row"><span class="about-name">前端框架</span><span>Svelte 5 + Vite</span></div>
            <div class="about-row"><span class="about-name">数据目录</span><span class="path" title={appDataDir}>{appDataDir || "—"}</span></div>
          </section>
        </div>
      </div>
    </div>
  </div>
{/if}

<style>
  /* CSS below transcribed from the pre-incident build (gui.bin bundle),
     component scope `svelte-1eaqpj` — structure and values restored. */
  .modal-overlay {
    position: fixed; inset: 0; display: flex; align-items: center; justify-content: center;
    background: rgba(0, 0, 0, 0.45); backdrop-filter: blur(2px); z-index: 9000;
    animation: fade-in 0.12s ease;
  }
  .modal {
    width: min(1000px, 94vw); max-height: 86vh; display: flex; flex-direction: column;
    background: var(--bg-surface); border: 1px solid var(--border); border-radius: var(--radius-lg);
    box-shadow: var(--shadow-md); overflow: hidden; animation: pop-in 0.15s ease;
  }
  @keyframes fade-in { from { opacity: 0; } to { opacity: 1; } }
  @keyframes pop-in { from { opacity: 0; transform: scale(0.97); } to { opacity: 1; transform: scale(1); } }
  .modal-header {
    display: flex; align-items: center; justify-content: space-between; min-height: 36px;
    padding: 6px 12px; border-bottom: 1px solid var(--border); background: var(--bg-header);
  }
  .modal-header h2 { font-size: 14px; font-weight: 600; margin: 0; }
  .header-actions { display: flex; align-items: center; gap: 8px; }
  .header-save {
    height: 24px; padding: 0 10px; font-size: 12px; border-radius: var(--radius-sm);
    background: var(--accent); color: #fff; border: none; cursor: pointer; position: relative;
    display: inline-flex; align-items: center; gap: 4px;
  }
  .header-save:disabled { opacity: 0.55; cursor: default; }
  .header-save.dirty { box-shadow: 0 0 0 1px #ffb74d; }
  .header-save.dirty .dot { width: 6px; height: 6px; border-radius: 50%; background: #ffb74d; }
  .btn-icon {
    background: none; border: none; color: var(--text-muted); cursor: pointer;
    width: 22px; height: 22px; display: inline-flex; align-items: center; justify-content: center;
    border-radius: var(--radius-sm);
  }
  .btn-icon:hover:not(:disabled) { background: var(--bg-surface-hover); color: var(--text-primary, #ddd); }
  .btn-icon:disabled { opacity: 0.3; cursor: default; }
  .btn-icon.del:hover { color: #e69b9b; }
  .modal-body { flex: 1; display: flex; min-height: 0; }
  .settings-nav {
    width: 150px; flex-shrink: 0; padding: 10px 8px; display: flex; flex-direction: column; gap: 2px;
    background: var(--bg-surface-light); border-right: 1px solid var(--border); overflow-y: auto;
  }
  .nav-group { display: flex; flex-direction: column; }
  .nav-group-row {
    display: flex; align-items: center; gap: 6px; height: 24px; padding: 0 6px; width: 100%;
    background: none; border: none; border-radius: var(--radius-sm); color: var(--text-secondary, #aaa);
    font-size: 12px; cursor: pointer; text-align: left; position: relative;
  }
  .nav-group-row:hover { background: var(--bg-surface-hover); color: var(--text-primary, #ddd); }
  .nav-group-row.active { background: var(--accent-soft, rgba(80, 140, 255, 0.15)); color: var(--accent); }
  .nav-group-row.active::before {
    content: ""; position: absolute; left: -4px; top: 4px; bottom: 4px; width: 2px;
    border-radius: 1px; background: var(--accent);
  }
  .nav-chevron {
    flex-shrink: 0; width: 0; height: 0; border-left: 4px solid currentColor;
    border-top: 4px solid transparent; border-bottom: 4px solid transparent;
    transition: transform var(--transition-fast); opacity: 0.7;
  }
  .nav-chevron.open { transform: rotate(90deg); }
  .nav-chevron.ph { opacity: 0; }
  .nav-label { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .nav-sub { display: flex; flex-direction: column; gap: 1px; padding-left: 14px; margin-top: 1px; }
  .nav-sub-row {
    background: none; border: none; text-align: left; padding: 2px 6px; font-size: 11px;
    color: var(--text-muted); border-radius: var(--radius-sm); cursor: pointer;
  }
  .nav-sub-row:hover { background: var(--bg-surface-hover); color: var(--text-primary, #ddd); }
  .settings-content { flex: 1; overflow-y: auto; padding: 16px 18px; display: flex; flex-direction: column; gap: 14px; }
  .settings-section { display: flex; flex-direction: column; gap: 8px; scroll-margin-top: 8px; }
  .section-title { font-size: 13px; font-weight: 600; color: var(--text-primary, #ddd); margin: 0; }
  .section-title-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
  .section-actions { display: flex; align-items: center; gap: 6px; }
  .btn-ghost {
    background: none; border: 1px solid var(--border); color: var(--text-secondary, #aaa);
    height: 22px; padding: 0 8px; font-size: 11px; border-radius: var(--radius-sm); cursor: pointer;
  }
  .btn-ghost:hover:not(:disabled) { background: var(--bg-surface-hover); color: var(--text-primary, #ddd); }
  .btn-ghost:disabled { opacity: 0.4; cursor: default; }
  .section-divider { height: 1px; background: var(--border); margin: 2px 0; opacity: 0.6; }
  .field { display: flex; flex-direction: column; gap: 4px; }
  .field-label { font-size: 11px; color: var(--text-muted); }
  .text-input {
    width: 100%; box-sizing: border-box; background: var(--bg-primary); color: var(--text-primary, #ddd);
    border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 4px 8px; font-size: 12px;
    font-family: inherit;
  }
  .text-input:focus { outline: none; border-color: var(--accent); }
  .text-input.num { width: 80px; }
  .field-hint { font-size: 11px; color: var(--text-muted); }
  .radio-line { display: flex; gap: 14px; }
  .proxy-options { display: flex; gap: 12px; flex-wrap: wrap; }
  .radio-option { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: var(--text-secondary, #aaa); cursor: pointer; }
  .cert-toggle { display: flex; align-items: center; gap: 6px; font-size: 12px; cursor: pointer; flex-wrap: wrap; }
  .cert-toggle-label { color: var(--text-secondary, #aaa); }
  .cert-toggle-hint { font-size: 11px; color: var(--text-muted); }
  .empty-state { color: var(--text-muted); padding: 14px 0; font-size: 12px; text-align: center; }
  .hidden-file { display: none; }
  .presets-table { border: 1px solid var(--border); border-radius: var(--radius-sm); overflow: hidden; }
  .presets-row {
    display: grid; grid-template-columns: minmax(120px, 1fr) minmax(0, 2fr) auto;
    align-items: center; gap: 8px; padding: 6px 8px; border-bottom: 1px solid var(--border);
  }
  .presets-row:last-child { border-bottom: none; }
  .presets-row.off { opacity: 0.55; }
  .presets-head { background: var(--bg-surface-light); font-size: 11px; font-weight: 600; color: var(--text-secondary, #aaa); text-transform: uppercase; letter-spacing: 0.04em; }
  .cell-list { min-height: 28px; min-width: 0; overflow: hidden; display: flex; align-items: center; gap: 6px; cursor: pointer; border-radius: var(--radius-sm); padding: 2px 6px; transition: background var(--transition-fast); }
  .cell-list:hover { background: var(--bg-surface-hover); }
  .bundle-name { font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .cell-bundles { min-width: 0; }
  .bundles-preview {
    display: block; font-size: 11px; color: var(--text-muted); max-width: 100%;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .cell-ops { display: flex; align-items: center; gap: 2px; justify-content: flex-end; }
  .preset-add { display: flex; gap: 8px; align-items: center; }
  .badge {
    padding: 1px 6px; border-radius: 8px; font-size: 10px; background: var(--bg-surface-hover);
    color: var(--text-muted); flex-shrink: 0;
  }
  .badge.ok { background: rgba(70, 160, 90, 0.25); color: #7fce8f; }
  .badge.bad { background: rgba(200, 80, 80, 0.25); color: #e69b9b; }
  .badge.warn { background: rgba(220, 170, 60, 0.25); color: #e5c576; }
  .badge.dim { opacity: 0.7; }
  .badge.t-archive { color: #9ecbff; }
  .badge.t-executable { color: #e5c576; }
  .badge.t-command { color: #d2a8ff; }
  .pack-form { display: flex; flex-direction: column; gap: 6px; margin-top: 2px; }
  .pf-row { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
  .pf-row .text-input { width: auto; flex: 1; min-width: 120px; }
  .pf-row .sel { flex: 0 0 170px; }
  .pf-row.sub .text-input { flex: 0 1 220px; }
  .btn { border: none; border-radius: var(--radius-sm); padding: 4px 10px; cursor: pointer; font-size: 12px; display: inline-flex; align-items: center; gap: 4px; }
  .btn.btn-primary { background: var(--accent); color: #fff; }
  .btn.btn-primary:disabled { opacity: 0.5; cursor: default; }
  .path { font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 340px; display: inline-block; vertical-align: bottom; }
  .about-row { display: flex; gap: 10px; font-size: 12px; align-items: baseline; }
  .about-name { width: 88px; flex-shrink: 0; color: var(--text-muted); }
  .about-version { font-weight: 600; }
</style>
