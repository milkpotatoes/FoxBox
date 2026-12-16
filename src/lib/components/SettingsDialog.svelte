<script lang="ts">
  import { invoke } from "@tauri-apps/api/core";
  import { open, confirm } from "@tauri-apps/plugin-dialog";
  import { showToast } from "$lib/stores/toast";
  import { settingsOpen, settingsTab, appSettings, ensureSettings } from "$lib/stores/settings";
  import { theme, setTheme } from "$lib/stores/theme";
  import Icon from "./Icon.svelte";
  import type { PackDef, PackResult } from "$lib/types";

  type Tab = "appearance" | "network" | "output" | "packs" | "about";
  let tab = $derived($settingsTab);

  interface NetSettings { proxy_mode: string; proxy_url: string; trust_invalid_certs: boolean }
  interface AppSettings {
    appearance: { terminal_font: string; terminal_font_size: number };
    network: NetSettings;
    output: { folder_template: string };
    presets: { apps: string[] };
  }
  let s = $state<AppSettings>({
    appearance: { terminal_font: "CaskaydiaCove NFM", terminal_font_size: 14 },
    network: { proxy_mode: "system", proxy_url: "", trust_invalid_certs: false },
    output: { folder_template: "" },
    presets: { apps: [] },
  });

  const TERMINAL_FONTS = ["CaskaydiaCove NFM", "Hack Nerd Font", "MiSans VF", "monospace"];
const OUTPUT_PLACEHOLDER = "如：{name}-{date}（留空 = 由脚本决定）";
  const OUTPUT_NOTE =
    "令牌：{name} 任务名（净化+限长）· {date} YYYY-MM-DD · {time} HH:MM:SS · {id} 任务 ID；"
    + "未知令牌丢弃，未含 {id} 时自动追加 -<id> 后缀。目录在 data/output/ 下创建并以 FOXBOX_OUTPUT_DIR 传给脚本。";

  // ── packs registry ─────────────────────────────────────────
  let packs = $state<PackDef[]>([]);
  let overlayTotal = $state(0);
  let loading = $state(false);
  let saving = $state(false);
  let settingsSaving = $state(false);
  let results = $state<Record<string, PackResult>>({});

  const emptyForm = {
    name: "", type: "archive" as PackDef["type"], res_path: "", exe_path: "",
    command: "", args: "", env: "", allow_exec: false, enabled: true,
  };
  let f = $state({ ...emptyForm });

  $effect(() => {
    if ($settingsOpen) {
      void loadPacks();
      ensureSettings().then((v) => (s = structuredClone(v)));
    }
  });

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

  async function saveSettings() {
    settingsSaving = true;
    try {
      await invoke("save_settings", { settings: s });
      appSettings.set(structuredClone(s));
      showToast("设置已保存", s.network.proxy_mode === "custom" ? "网络/外观/输出写入 settings.json" : "已写入 settings.json", "success");
    } catch (e) {
      showToast("保存失败", String(e), "error");
    } finally {
      settingsSaving = false;
    }
  }

  function splitTokens(x: string): string[] { return x.trim() ? x.trim().split(/\s+/) : []; }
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

  function removePack(i: number) { packs = packs.filter((_, idx) => idx !== i); }
  function movePack(i: number, d: number) {
    const j = i + d;
    if (j < 0 || j >= packs.length) return;
    const arr = [...packs];
    [arr[i], arr[j]] = [arr[j], arr[i]];
    packs = arr;
  }
  function togglePack(i: number) {
    packs = packs.map((p, idx) => (idx === i ? { ...p, enabled: !p.enabled } : p));
  }
  function consentPack(name: string): PackDef[] {
    return packs.map((d) => d.name === name ? {
      ...d, allow_exec: true,
      type: d.type === "archive" ? "executable" : d.type,
      exe_path: d.type === "archive" ? d.res_path : d.exe_path,
      res_path: d.type === "archive" ? "" : d.res_path,
    } : d);
  }

  async function apply() {
    saving = true;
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
        if (ok) packs = consentPack(p.name);
        else packs = packs.map((d) => (d.name === p.name ? { ...d, enabled: false } : d));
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
        `${okn} 个已加载（覆盖层 ${overlayTotal}）` + (bad.length ? `；失败 ${bad.length}: ${bad.map((b) => `${b.name}(${b.status === "error" ? b.error : "路径缺失"})`).join(" ")}` : ""),
        bad.length ? "warn" : "success");
    } catch (e) {
      showToast("应用失败", String(e), "error");
    } finally {
      saving = false;
    }
  }
</script>

{#if $settingsOpen}
  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <div class="dlg-overlay" role="presentation" onclick={() => settingsOpen.set(false)}>
    <div class="dlg-panel" role="dialog" aria-modal="true" tabindex="-1" aria-label="设置" onclick={(e) => e.stopPropagation()}>
      <div class="dlg-header">
        <Icon name="settings" size={16} />
        <span class="dlg-title">设置</span>
        <button class="dlg-close" onclick={() => settingsOpen.set(false)} title="关闭"><Icon name="close" size={16} /></button>
      </div>

      <div class="dlg-main">
        <nav class="nav">
          {#each [
            { id: "appearance", icon: "palette", label: "外观" },
            { id: "network", icon: "vpn_lock", label: "网络" },
            { id: "output", icon: "folder_shortcut", label: "输出" },
            { id: "packs", icon: "image", label: "图标包" },
            { id: "about", icon: "info", label: "关于" },
          ] as t (t.id)}
            <button class="nav-item" class:active={tab === t.id} onclick={() => settingsTab.set(t.id as Tab)}>
              <Icon name={t.icon} size={14} />
              <span>{t.label}</span>
            </button>
          {/each}
        </nav>

        <div class="content">
          {#if tab === "appearance"}
            <div class="sec-title">外观</div>
            <div class="group col">
              <div class="field">
                <label for="th">主题</label>
                <div class="radios">
                  <label><input id="th" type="radio" name="theme" checked={$theme === "dark"} onchange={() => setTheme("dark")} /> 深色</label>
                  <label><input type="radio" name="theme" checked={$theme === "light"} onchange={() => setTheme("light")} /> 浅色</label>
                </div>
              </div>
              <div class="field">
                <label for="tf">终端字体</label>
                <select id="tf" class="inp narrow" bind:value={s.appearance.terminal_font}>
                  {#each TERMINAL_FONTS as fa}
                    <option value={fa}>{fa}</option>
                  {/each}
                </select>
              </div>
              <div class="field">
                <label for="ts">终端字号</label>
                <input id="ts" class="inp num" type="number" min="10" max="24" value={s.appearance.terminal_font_size}
                  oninput={(e) => (s.appearance.terminal_font_size = Number((e.target as HTMLInputElement).value) || 14)} />
              </div>
              <div class="row-end"><button class="btn primary" onclick={saveSettings} disabled={settingsSaving}>保存外观设置</button></div>
            </div>

          {:else if tab === "network"}
            <div class="sec-title">网络</div>
            <div class="group col">
              <div class="field">
                <label for="pm">代理模式</label>
                <select id="pm" class="inp narrow" bind:value={s.network.proxy_mode}>
                  <option value="system">跟随系统环境</option>
                  <option value="custom">自定义</option>
                  <option value="direct">直连</option>
                </select>
              </div>
              {#if s.network.proxy_mode === "custom"}
                <div class="field">
                  <label for="pu">代理地址</label>
                  <input id="pu" class="inp" placeholder="http://127.0.0.1:7890" bind:value={s.network.proxy_url} />
                </div>
              {/if}
              <label class="trust">
                <input type="checkbox" bind:checked={s.network.trust_invalid_certs} />
                信任无效 TLS 证书（仅限内网实验室端点）
              </label>
              <p class="note">影响：图标抓取、内嵌终端与任务子进程的 http_proxy/https_proxy。</p>
              <div class="row-end"><button class="btn primary" onclick={saveSettings} disabled={settingsSaving}>保存网络设置</button></div>
            </div>

          {:else if tab === "output"}
            <div class="sec-title">任务输出</div>
            <div class="group col">
              <div class="field">
                <label for="ft">目录模板</label>
                placeholder={OUTPUT_PLACEHOLDER} bind:value={s.output.folder_template} />
              </div>
              {OUTPUT_NOTE}
              <div class="row-end"><button class="btn primary" onclick={saveSettings} disabled={settingsSaving}>保存输出设置</button></div>
            </div>

          {:else if tab === "packs"}
            <div class="sec-title">图标包（运行时覆盖层，不写入数据库）</div>
            <div class="list-head">注册表 {packs.length} 项 · 覆盖层 {overlayTotal} 图标 · 顺序即优先级（后者优先）</div>
            {#if loading}
              <div class="empty">加载中…</div>
            {:else if packs.length === 0}
              <div class="empty">暂无注册项。可在下方添加，或从应用列表菜单快速加载。</div>
            {:else}
              <div class="rows">
                {#each packs as p, i (p.name + i)}
                  {@const st = results[p.name]}
                  <div class="row" class:off={!p.enabled}>
                    <input type="checkbox" checked={p.enabled} onchange={() => togglePack(i)} title="启用/停用" aria-label="启用 {p.name}" />
                    <span class="rname" title={p.res_path || p.exe_path || p.command.join(" ")}>{p.name}</span>
                    <span class="badge t-{p.type}">{p.type}</span>
                    <span class="rsrc">{p.type === "command" ? [...p.command, ...p.args].join(" ") : p.type === "executable" ? p.exe_path : p.res_path}</span>
                    {#if st?.status === "ok"}
                      <span class="badge ok">{st.bundles} 图标</span>
                    {:else if st?.status === "missing"}
                      <span class="badge bad">路径缺失</span>
                    {:else if st?.status === "needs_confirmation"}
                      <span class="badge warn">待确认</span>
                    {:else if st?.status === "error"}
                      <span class="badge bad" title={st.error}>错误</span>
                    {:else if p.bundles > 0}
                      <span class="badge dim">{p.bundles} 图标</span>
                    {/if}
                    <span class="spacer"></span>
                    <button class="mini" onclick={() => movePack(i, -1)} title="上移" disabled={i === 0}><Icon name="arrow_upward" size={12} /></button>
                    <button class="mini" onclick={() => movePack(i, 1)} title="下移" disabled={i === packs.length - 1}><Icon name="arrow_downward" size={12} /></button>
                    <button class="mini del" onclick={() => removePack(i)} title="移除"><Icon name="delete" size={12} /></button>
                  </div>
                {/each}
              </div>
            {/if}

            <div class="sec-title sub">添加图标包</div>
            <div class="group col">
              <div class="field">
                <label for="pk-name">名称</label>
                <input id="pk-name" class="inp" placeholder="如：轻雨（留空自动取文件名）" bind:value={f.name} />
              </div>
              <div class="field">
                <label for="pk-type">类型</label>
                <select id="pk-type" class="inp narrow" bind:value={f.type}>
                  <option value="archive">archive（压缩包/目录）</option>
                  <option value="executable">executable（可执行 pack）</option>
                  <option value="command">command（输出事件流的命令）</option>
                </select>
              </div>
              {#if f.type === "archive"}
                <div class="field">
                  <label for="pk-res">路径</label>
                  <div class="pathline">
                    <input id="pk-res" class="inp" placeholder="zip / tar / tar.gz 或目录" bind:value={f.res_path} />
                    <button class="mini2" onclick={() => browseRes(false)} title="选择文件"><Icon name="description" size={14} /></button>
                    <button class="mini2" onclick={() => browseRes(true)} title="选择目录"><Icon name="folder_open" size={14} /></button>
                  </div>
                </div>
              {:else if f.type === "executable"}
                <div class="field">
                  <label for="pk-exe">可执行文件</label>
                  <div class="pathline">
                    <input id="pk-exe" class="inp" placeholder="实现 foxpack 协议的 pack 程序" bind:value={f.exe_path} />
                    <button class="mini2" onclick={browseExe} title="选择文件"><Icon name="description" size={14} /></button>
                  </div>
                </div>
              {:else}
                <div class="field">
                  <label for="pk-cmd">命令 argv</label>
                  <input id="pk-cmd" class="inp" placeholder="程序 + 固定参数（空白分隔）" bind:value={f.command} />
                </div>
              {/if}
              <div class="field">
                <label for="pk-args">附加参数</label>
                <input id="pk-args" class="inp" placeholder="可选，空白分隔" bind:value={f.args} />
              </div>
              <div class="field">
                <label for="pk-env">环境变量</label>
                <textarea id="pk-env" class="inp" rows="2" placeholder="KEY=VALUE 每行一条" bind:value={f.env}></textarea>
              </div>
              {#if f.type !== "archive"}
                <label class="trust">
                  <input type="checkbox" bind:checked={f.allow_exec} />
                  我信任该程序，允许以我的用户权限运行{f.type === "executable" ? "（bwrap 可用时自动沙箱化）" : "（command 类型不经过沙箱）"}
                </label>
              {/if}
              <button class="btn add" onclick={addPack}><Icon name="add" size={14} /> 加入列表</button>
            </div>
            <div class="row-end">
              <button class="btn primary" onclick={apply} disabled={saving}>{saving ? "应用中…" : "应用图标包"}</button>
            </div>

          {:else if tab === "about"}
            <div class="sec-title">关于</div>
            <div class="group col">
              <div class="kv"><span>应用</span><b>狐狸工具箱 FoxBox</b></div>
              <div class="kv"><span>版本</span><b>{__APP_VERSION__}</b></div>
              <div class="kv"><span>运行时</span><b>Tauri v2 + Svelte 5</b></div>
              <p class="note">发行包不包含任何图标素材；图标能力 = 市场抓取 + 图标包覆盖层 + monogram 占位。</p>
            </div>
          {/if}
        </div>
      </div>
    </div>
  </div>
{/if}

<style>
  .dlg-overlay { position: fixed; inset: 0; background: rgba(0, 0, 0, 0.45); display: flex; align-items: center; justify-content: center; z-index: 1000; }
  .dlg-panel { width: min(880px, 94vw); height: min(660px, 88vh); display: flex; flex-direction: column; background: var(--bg-surface); border: 1px solid var(--bg-surface-hover); border-radius: 8px; box-shadow: 0 12px 40px rgba(0, 0, 0, 0.5); color: var(--text-primary, #ddd); font-size: 12px; }
  .dlg-header { display: flex; align-items: center; gap: 8px; padding: 10px 14px; border-bottom: 1px solid var(--bg-surface-hover); }
  .dlg-title { font-weight: 600; font-size: 13px; flex: 1; }
  .dlg-close { background: none; border: none; color: var(--text-muted); cursor: pointer; display: flex; padding: 2px; border-radius: 4px; }
  .dlg-close:hover { background: var(--bg-surface-hover); color: var(--text-primary, #ddd); }
  .dlg-main { flex: 1; display: flex; min-height: 0; }
  .nav { width: 120px; flex-shrink: 0; border-right: 1px solid var(--bg-surface-hover); padding: 10px 8px; display: flex; flex-direction: column; gap: 2px; }
  .nav-item { display: flex; align-items: center; gap: 8px; padding: 7px 10px; background: none; border: none; border-radius: 6px; color: var(--text-muted); cursor: pointer; font-size: 12px; text-align: left; }
  .nav-item:hover { background: var(--bg-surface-hover); color: var(--text-primary, #ddd); }
  .nav-item.active { background: var(--accent); color: #fff; }
  .content { flex: 1; overflow-y: auto; padding: 14px 16px; }
  .sec-title { font-weight: 600; font-size: 13px; margin-bottom: 10px; }
  .sec-title.sub { margin-top: 18px; font-size: 12px; }
  .list-head { color: var(--text-muted); margin: -4px 0 10px; }
  .group { display: flex; flex-wrap: wrap; gap: 14px; }
  .group.col { flex-direction: column; flex-wrap: nowrap; gap: 10px; }
  .radios { display: flex; gap: 16px; }
  .radios label { display: flex; gap: 6px; align-items: center; width: auto !important; }
  .field { display: flex; align-items: center; gap: 8px; }
  .field label { width: 86px; flex-shrink: 0; color: var(--text-muted); }
  .inp { flex: 1; background: var(--bg-primary); border: 1px solid var(--bg-surface-hover); border-radius: 5px; color: var(--text-primary, #ddd); padding: 5px 8px; font-size: 12px; font-family: inherit; min-width: 0; }
  .inp:focus { outline: none; border-color: var(--accent); }
  textarea.inp { resize: vertical; }
  .inp.num { max-width: 90px; flex: none; }
  .inp.narrow { max-width: 220px; flex: none; }
  .pathline { display: flex; gap: 4px; flex: 1; align-items: center; }
  .trust { display: flex; gap: 6px; align-items: center; color: #e5c576; margin-left: 94px; }
  .note { color: var(--text-muted); font-size: 11px; margin: 2px 0 0; }
  .rows { display: flex; flex-direction: column; gap: 4px; }
  .row { display: flex; align-items: center; gap: 8px; padding: 6px 8px; background: var(--bg-surface-light); border-radius: 6px; }
  .row.off { opacity: 0.5; }
  .rname { font-weight: 600; max-width: 150px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rsrc { color: var(--text-muted); flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .spacer { flex: 1; }
  .badge { padding: 1px 6px; border-radius: 8px; font-size: 10px; background: var(--bg-surface-hover); color: var(--text-muted); flex-shrink: 0; }
  .badge.ok { background: rgba(70, 160, 90, 0.25); color: #7fce8f; }
  .badge.bad { background: rgba(200, 80, 80, 0.25); color: #e69b9b; }
  .badge.warn { background: rgba(220, 170, 60, 0.25); color: #e5c576; }
  .badge.t-archive { color: #9ecbff; }
  .badge.t-executable { color: #e5c576; }
  .badge.t-command { color: #d2a8ff; }
  .mini, .mini2 { background: none; border: 1px solid transparent; border-radius: 4px; color: var(--text-muted); cursor: pointer; display: flex; align-items: center; padding: 3px; }
  .mini:hover:not(:disabled), .mini2:hover { background: var(--bg-surface-hover); color: var(--text-primary, #ddd); }
  .mini:disabled { opacity: 0.3; cursor: default; }
  .mini.del:hover { color: #e69b9b; }
  .empty { color: var(--text-muted); padding: 10px 0; }
  .row-end { display: flex; justify-content: flex-end; width: 100%; margin-top: 8px; }
  .btn { border: none; border-radius: 5px; padding: 6px 14px; cursor: pointer; font-size: 12px; display: inline-flex; align-items: center; gap: 4px; }
  .btn.add { background: var(--bg-surface-hover); color: var(--text-primary, #ddd); align-self: flex-start; }
  .btn.add:hover { background: #45454d; }
  .btn.primary { background: var(--accent); color: #fff; }
  .btn.primary:disabled { opacity: 0.6; cursor: default; }
  .kv { display: flex; gap: 12px; }
  .kv span { width: 86px; color: var(--text-muted); }
</style>
