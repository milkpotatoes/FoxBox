# 探查: 「应用启动→首次vsync发送完成」窗口在真实 trace 中的落点与影响。
import os
import sqlite3
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
ZIP = os.path.join(ROOT, "com.ss.hm.article.lite-26000613-R1-20260912_160809_456152.zip")
WORK = os.path.join(HERE, "_verify_tmp")
PKG = "com.ss.hm.article.lite"
os.makedirs(WORK, exist_ok=True)

htrace = os.path.join(WORK, "trace.htrace")
if not os.path.isfile(htrace):
    with zipfile.ZipFile(ZIP) as z:
        member = z.namelist()[0]
        z.extract(member, WORK)
    os.replace(os.path.join(WORK, os.path.basename(member)), htrace)
db = os.path.join(WORK, "trace.db")
if not os.path.isfile(db):
    binp = os.path.join(ROOT, "bin", "linux", "trace_streamer")
    r = subprocess.run([binp, htrace, "-e", db], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and os.path.isfile(db), f"转换失败 rc={r.returncode}"

conn = sqlite3.connect(db)
# 主线程节点 (与生产同口径)
tids = [x[0] for x in conn.execute(
    "SELECT t.id FROM thread t WHERE t.ipid IN (SELECT ipid FROM process WHERE name LIKE ?)"
    " AND t.is_main_thread=1", (f"%{PKG[-15:]}%",))]
ph = ",".join("?" * len(tids))
nodes = conn.execute(
    f"SELECT id, parent_id, name, depth, ts, dur FROM callstack WHERE callid IN ({ph})"
    " AND dur IS NOT NULL AND dur>=0 ORDER BY ts", tids).fetchall()
min_ts = min(n[4] for n in nodes)
print(f"主线程节点数={len(nodes)} min_ts={min_ts} (起点=应用启动)")

# 1. vsync 相关节点全名清单
print("\n-- 名称含 vsync 的节点 (去重: name, n, min_ts-offset_ms) --")
seen = {}
for _id, pid, nm, dep, ts, dur in nodes:
    if "vsync" in nm.lower():
        key = nm[:70]
        if key not in seen:
            seen[key] = [1, ts, dur]
        else:
            seen[key][0] += 1
for k, (c, ts, dur) in sorted(seen.items(), key=lambda kv: kv[1][1]):
    print(f"  t+{(ts-min_ts)/1e6:9.3f}ms dur={dur/1e6:8.4f}ms n={c:<5} {k}")

# 2. 首次 UIVsyncCallback 完成 vs 首帧 marker 完成
markers = ["firstDraw", "DrawFrame", "RSMainThread::DoWindowRender",
           "H:RSModifier::Draw", "H:RenderFrame"]
frame_end = next((ts + dur for _i, _p, nm, _d, ts, dur in nodes
                  if any(m in nm for m in markers)), None)
vsync_end = next((ts + dur for _i, _p, nm, _d, ts, dur in nodes
                  if "UIVsyncCallback" in nm), None)
print(f"\n首次 UIVsyncCallback 结束: t+{(vsync_end-min_ts)/1e6:.3f}ms" if vsync_end else "无 UIVsyncCallback")
print(f"首帧 marker 结束:        t+{(frame_end-min_ts)/1e6:.3f}ms" if frame_end else "无 frame marker")

# 3. 关键字在不同截止点下的总和 (子串直和, 跨界节点按端点裁剪)
def kw_sum(kw, win_end_ns):
    s = 0.0
    c = 0
    for _id, pid, nm, dep, ts, dur in nodes:
        if dur <= 0 or kw.lower() not in nm.lower():
            continue
        if win_end_ns is not None and ts >= win_end_ns:
            continue
        eff = dur if win_end_ns is None else max(0, min(ts + dur, win_end_ns) - ts)
        s += eff / 1e6
        c += 1
    return s, c

for kw in ("Instantiate", "LoadJSPandaFileSecure", "Evaluate"):
    print(f"\n[{kw}]")
    for label, we in (("无截止(现状v1.4.0)", None),
                      ("到首次UIVsyncCallback完成", vsync_end),
                      ("到首帧marker完成", frame_end),
                      ("到两者较早者(冷启动终点)", min(x for x in (vsync_end, frame_end) if x))):
        s, c = kw_sum(kw, we)
        print(f"  {label:28s} {s:10.5f}ms  n={c}")
conn.close()
print("\nPROBE_DONE")
