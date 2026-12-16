<script lang="ts">
  import { invoke } from "@tauri-apps/api/core";
  import { open, confirm } from "@tauri-apps/plugin-dialog";
  import { showToast } from "$lib/stores/toast";
  import { settingsOpen } from "$lib/stores/settings";
  import Icon from "./Icon.svelte";
  import type { PackDef, PackResult } from "$lib/types";

  let packs = $state<PackDef[]>([]);
  let overlayTotal = $state(0);
  let loading = $state(false);
  let saving = $state(false);
  let results = $state<Record<string, PackResult>>({});

  // add-form draft
  const emptyForm = {
    name: "",
    type: "archive" as PackDef["type"],
    res_path: "",
    exe_path: "",
    command: "",
    args: "",
    env: "",
    allow_exec: false,
    enabled: true,
  };
  let f = $state({ ...emptyForm });

  $effect(() => {
    if ($settingsOpen) void load();
  });

  async function load() {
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

  function splitTokens(s: string): string[] {
    return s.trim() ? s.trim().split(/\s+/) : [];
  }

  function parseEnv(s: string): Record<string, string> {
    const m: Record<string, string> = {};
    for (const line of s.split(/\r?\n/)) {
      const t = line.trim();
      if (!t || t.startsWith("#")) continue;
      const i = t.indexOf("=");
      if (i > 0) m[t.slice(0, i).trim()] = t.slice(i + 1).trim();
    }
    return m;
  }

  async function browseRes(dir: boolean) {
    const picked = await open(dir ? { directory: true, multiple: false } : { multiple: false });
    if (picked) f.res_path = String(picked);
  }

  async function browseExe() {
    const picked = await open({ multiple: false, title: "选择图标包可执行文件" });
    if (picked) f.exe_path = String(picked);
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
      // archive never executes; exec kinds require the explicit trust box
      allow_exec: f.type === "archive" ? true : f.allow_exec,
      enabled: f.enabled,
      added_at: Math.floor(Date.now() / 1000),
      bundles: 0,
    };
    if (def.type === "archive" && !def.res_path) return showToast("缺少路径", "请先选择压缩包或目录", "warn");
    if (def.type === "executable" && !def.exe_path) return showToast("缺少路径", "请先选择可执行 pack", "warn");
    if (def.type === "command" && def.command.length === 0) return showToast("缺少命令", "command 至少包含可执行文件名", "warn");
    if (def.type !== "archive" && !def.allow_exec) return showToast("需要执行确认", "请勾选“我信任该程序”后再添加", "warn");
    if (!def.name) def.name = (def.res_path || def.exe_path || def.command[0] || "pack").split(/[\\/]/).pop() || "pack";
    if (packs.some((p) => p.name === def.name)) def.name = def.name + "-" + (packs.length + 1);
    packs = [...packs, def];
    f = { ...emptyForm };
  }

  function removePack(i: number) {
    packs = packs.filter((_, idx) => idx !== i);
  }

  function movePack(i: number, delta: number) {
    const j = i + delta;
    if (j < 0 || j >= packs.length) return;
    const arr = [...packs];
    [arr[i], arr[j]] = [arr[j], arr[i]];
    packs = arr;
  }

  function togglePack(i: number) {
    packs = packs.map((p, idx) => (idx === i ? { ...p, enabled: !p.enabled } : p));
  }

  /** Convert a needs-confirmation entry into a consented executable pack. */
  function consentPack(name: string): PackDef[] {
    return packs.map((d) =>
      d.name === name
        ? {
            ...d,
            allow_exec: true,
            type: d.type === "archive" ? "executable" : d.type,
            exe_path: d.type === "archive" ? d.res_path : d.exe_path,
            res_path: d.type === "archive" ? "" : d.res_path,
          }
        : d,
    );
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
        if (ok) {
          packs = consentPack(p.name);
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
      showToast(
        "图标包设置已应用",
        `${okn} 个已加载（覆盖层 ${overlayTotal}）` +
          (bad.length ? `；失败 ${bad.length}: ${bad.map((b) => `${b.name}(${b.status === "error" ? b.error : "路径缺失"})`).join(" ")}` : ""),
        bad.length ? "warn" : "success",
      );
    } catch (e) {
      showToast("应用失败", String(e), "error");
    } finally {
      saving = false;
    }
  }

  function statusOf(p: PackDef): PackResult | undefined {
    return results[p.name];
  }
</script>

{#if $settingsOpen}
  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <div class="dlg-overlay" role="presentation" onclick={() => settingsOpen.set(false)}>
    <div class="dlg-panel" role="dialog" aria-modal="true" aria-label="设置" onclick={(e) => e.stopPropagation()}>
      <div class="dlg-header">
        <Icon name="settings" size={16} />
        <span class="dlg-title">设置</span>
        <span class="dlg-sub">图标包覆盖层 {overlayTotal} 个 · 注册表 {packs.length} 项（顺序即优先级，后者优先）</span>
        <button class="dlg-close" onclick={() => settingsOpen.set(false)} title="关闭"><Icon name="close" size={16} /></button>
      </div>

      <div class="dlg-body">
        <section class="section">
          <div class="section-title">已注册的图标包</div>
          {#if loading}
            <div class="empty">加载中…</div>
          {:else if packs.length === 0}
            <div class="empty">暂无注册项。用下方表单添加，或在应用列表菜单快速加载。</div>
          {:else}
            <div class="rows">
              {#each packs as p, i (p.name + i)}
                {@const st = statusOf(p)}
                <div class="row" class:off={!p.enabled}>
                  <input type="checkbox" checked={p.enabled} onchange={() => togglePack(i)} title="启用/停用" />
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
        </section>

        <section class="section">
          <div class="section-title">添加图标包</div>
          <div class="form">
            <div class="field">
              <label>名称</label>
              <input class="inp" placeholder="如：轻雨（留空自动取文件名）" bind:value={f.name} />
            </div>
            <div class="field">
              <label>类型</label>
              <select class="inp" bind:value={f.type}>
                <option value="archive">archive（压缩包/目录）</option>
                <option value="executable">executable（可执行 pack）</option>
                <option value="command">command（输出事件流的命令）</option>
              </select>
            </div>

            {#if f.type === "archive"}
              <div class="field">
                <label>路径</label>
                <div class="pathline">
                  <input class="inp" placeholder="zip / tar / tar.gz 或目录" bind:value={f.res_path} />
                  <button class="mini2" onclick={() => browseRes(false)} title="选择文件"><Icon name="description" size={14} /></button>
                  <button class="mini2" onclick={() => browseRes(true)} title="选择目录"><Icon name="folder_open" size={14} /></button>
                </div>
              </div>
            {:else if f.type === "executable"}
              <div class="field">
                <label>可执行文件</label>
                <div class="pathline">
                  <input class="inp" placeholder="实现 foxpack 协议的 pack 程序" bind:value={f.exe_path} />
                  <button class="mini2" onclick={browseExe} title="选择文件"><Icon name="description" size={14} /></button>
                </div>
              </div>
            {:else}
              <div class="field">
                <label>命令 argv</label>
                <input class="inp" placeholder="程序 + 固定参数（空白分隔），stdout 输出 JSONL 事件流" bind:value={f.command} />
              </div>
            {/if}

            <div class="field">
              <label>附加参数</label>
              <input class="inp" placeholder="追加到提供者调用尾部的参数（可选，空白分隔）" bind:value={f.args} />
            </div>
            <div class="field">
              <label>环境变量</label>
              <textarea class="inp" rows="2" placeholder="KEY=VALUE 每行一条（可选）" bind:value={f.env}></textarea>
            </div>

            {#if f.type !== "archive"}
              <label class="trust">
                <input type="checkbox" bind:checked={f.allow_exec} />
                我信任该程序，允许以我的用户权限运行{f.type === "executable" ? "（bwrap 可用时自动沙箱化）" : "（command 类型不经过沙箱）"}
              </label>
            {/if}

            <button class="btn add" onclick={addPack}><Icon name="add" size={14} /> 加入列表</button>
          </div>
        </section>
      </div>

      <div class="dlg-footer">
        <span class="hint">图标包仅提供运行时覆盖，不写入数据库；移除后立即生效、无残留。</span>
        <button class="btn secondary" onclick={() => settingsOpen.set(false)}>关闭</button>
        <button class="btn primary" onclick={apply} disabled={saving}>{saving ? "应用中…" : "应用"}</button>
      </div>
    </div>
  </div>
{/if}

<style>
  .dlg-overlay {
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, 0.45);
    display: flex;
    align-items: center;
    justify-content: center;
    z-index: 1000;
  }
  .dlg-panel {
    width: min(760px, 92vw);
    max-height: 86vh;
    display: flex;
    flex-direction: column;
    background: var(--bg-surface);
    border: 1px solid var(--bg-surface-hover);
    border-radius: 8px;
    box-shadow: 0 12px 40px rgba(0, 0, 0, 0.5);
    color: var(--text-primary, #ddd);
    font-size: 12px;
  }
  .dlg-header {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 10px 14px;
    border-bottom: 1px solid var(--bg-surface-hover);
  }
  .dlg-title { font-weight: 600; font-size: 13px; }
  .dlg-sub { color: var(--text-muted); flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .dlg-close {
    background: none;
    border: none;
    color: var(--text-muted);
    cursor: pointer;
    display: flex;
    padding: 2px;
    border-radius: 4px;
  }
  .dlg-close:hover { background: var(--bg-surface-hover); color: var(--text-primary, #ddd); }
  .dlg-body { overflow-y: auto; padding: 12px 14px; display: flex; flex-direction: column; gap: 16px; }
  .section-title { font-weight: 600; margin-bottom: 8px; color: var(--text-primary, #ddd); }
  .empty { color: var(--text-muted); padding: 10px 0; }
  .rows { display: flex; flex-direction: column; gap: 4px; }
  .row {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 8px;
    background: var(--bg-surface-light);
    border-radius: 6px;
  }
  .row.off { opacity: 0.5; }
  .rname { font-weight: 600; max-width: 160px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rsrc { color: var(--text-muted); flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .spacer { flex: 1; }
  .badge {
    padding: 1px 6px;
    border-radius: 8px;
    font-size: 10px;
    background: var(--bg-surface-hover);
    color: var(--text-muted);
    flex-shrink: 0;
  }
  .badge.ok { background: rgba(70, 160, 90, 0.25); color: #7fce8f; }
  .badge.bad { background: rgba(200, 80, 80, 0.25); color: #e69b9b; }
  .badge.warn { background: rgba(220, 170, 60, 0.25); color: #e5c576; }
  .badge.t-archive { color: #9ecbff; }
  .badge.t-executable { color: #e5c576; }
  .badge.t-command { color: #d2a8ff; }
  .mini, .mini2 {
    background: none;
    border: 1px solid transparent;
    border-radius: 4px;
    color: var(--text-muted);
    cursor: pointer;
    display: flex;
    align-items: center;
    padding: 3px;
  }
  .mini:hover:not(:disabled), .mini2:hover { background: var(--bg-surface-hover); color: var(--text-primary, #ddd); }
  .mini:disabled { opacity: 0.3; cursor: default; }
  .mini.del:hover { color: #e69b9b; }
  .form { display: flex; flex-direction: column; gap: 8px; }
  .field { display: flex; align-items: center; gap: 8px; }
  .field label { width: 76px; flex-shrink: 0; color: var(--text-muted); }
  .inp {
    flex: 1;
    background: var(--bg-primary);
    border: 1px solid var(--bg-surface-hover);
    border-radius: 5px;
    color: var(--text-primary, #ddd);
    padding: 5px 8px;
    font-size: 12px;
    font-family: inherit;
    min-width: 0;
  }
  .inp:focus { outline: none; border-color: var(--accent); }
  textarea.inp { resize: vertical; }
  .pathline { display: flex; gap: 4px; flex: 1; align-items: center; }
  .trust { display: flex; gap: 6px; align-items: center; color: #e5c576; margin-left: 84px; }
  .btn {
    border: none;
    border-radius: 5px;
    padding: 6px 14px;
    cursor: pointer;
    font-size: 12px;
    display: inline-flex;
    align-items: center;
    gap: 4px;
    align-self: flex-start;
  }
  .btn.add { background: var(--bg-surface-hover); color: var(--text-primary, #ddd); }
  .btn.add:hover { background: #45454d; }
  .btn.primary { background: var(--accent); color: #fff; }
  .btn.primary:disabled { opacity: 0.6; cursor: default; }
  .btn.secondary { background: transparent; color: var(--text-muted); border: 1px solid var(--bg-surface-hover); }
  .dlg-footer {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 10px 14px;
    border-top: 1px solid var(--bg-surface-hover);
  }
  .hint { flex: 1; color: var(--text-muted); font-size: 11px; }
</style>
