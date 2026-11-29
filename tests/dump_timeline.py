"""证据时间线诊断工具：按时间戳分组打印坐标证据（间隔/跳变距离）。

用于分析 pano 判定启发式的表现（开发调试用）。
运行：.venv\\Scripts\\python.exe tests\\dump_timeline.py [knowledge.db 路径]
默认读取 backend/data/knowledge.db。
"""
import math
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

db = sys.argv[1] if len(sys.argv) > 1 else str(
    Path(__file__).resolve().parent.parent / "backend" / "data" / "knowledge.db")
con = sqlite3.connect(db)
rows = list(con.execute(
    "SELECT id, event_id, field_path, latitude, longitude, role, observed_at "
    "FROM evidence ORDER BY id"))
groups = {}
for r in rows:
    groups.setdefault(r[6], []).append(r)
print(f"事件数(按时间戳分组)：{len(groups)}")


def hav(a, b):
    r = 6371000.0
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


prev_ts = None
prev_anchor = None
for ts in sorted(groups):
    ev = groups[ts]
    first = ev[0]   # DFS 首个候选 = 当前 pano
    gap = "-"
    dist = "-"
    if prev_ts:
        t1 = datetime.fromisoformat(prev_ts)
        t2 = datetime.fromisoformat(ts)
        gap = f"{(t2 - t1).total_seconds():.0f}s"
    if prev_anchor:
        dist = f"{hav(prev_anchor, (first[3], first[4])):.0f}m"
    print(f"{ts}  n={len(ev):3d}  gap={gap:>6}  dist={dist:>7}  "
          f"first=({first[3]:.5f},{first[4]:.5f}) role={first[5]}")
    prev_ts = ts
    prev_anchor = (first[3], first[4])
