"""用真实 Burp 导出样本验证坐标提取与轮次裁决（脱敏样本驱动）。

样本：Burp XML 导出（tile.chao-fan.com 的 GetMetadata 响应）。
用户已确认：响应中首个 [null,null,lat,lng] 位置数组 = 本题答案坐标
(-15.795967112982238, -47.854780468607231)。

运行：.venv\\Scripts\\python.exe tests\\sample_validation.py <burp导出xml路径>
"""
from __future__ import annotations

import base64
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import coords
from discovery import KnowledgeStore
from rounds import RoundManager

EXPECTED = (-15.795967112982238, -47.854780468607231)


def parse_burp_xml(path: str):
    tree = ET.parse(path)
    items = []
    for item in tree.getroot().findall("item"):
        resp = item.find("response")
        body = None
        if resp is not None and resp.text:
            raw = base64.b64decode(resp.text) if resp.get("base64") == "true" else resp.text.encode()
            text = raw.decode("utf-8", errors="replace")
            # 剥掉 HTTP 头，留下响应体
            parts = re.split(r"\r?\n\r?\n", text, maxsplit=1)
            body = parts[1] if len(parts) > 1 else text
        items.append({
            "method": (item.findtext("method") or "?").strip(),
            "path": (item.findtext("path") or "/").strip(),
            "host": (item.findtext("host") or "").strip(),
            "response_body": body,
        })
    return items


def main():
    sample_path = sys.argv[1] if len(sys.argv) > 1 else str(
        Path(__file__).resolve().parents[2] / "sample" / "burp_export.xml")
    items = parse_burp_xml(sample_path)
    print(f"样本条目数：{len(items)}")
    ok = True
    store = KnowledgeStore(Path(__file__).resolve().parent / "sample_validation.db")
    rm = RoundManager(store, strict=False)
    rm.feed_boundary_signal("/api/v0/tuxun/game/join")   # 模拟开局信号（真实流量证据）

    for it in items:
        print(f"\n=== {it['method']} {it['host']}{it['path'][:80]} ===")
        try:
            obj = json.loads(it["response_body"])
        except (json.JSONDecodeError, TypeError) as exc:
            print(f"  响应体非 JSON，跳过：{exc}")
            continue
        cands = coords.extract_candidates(obj)
        print(f"  坐标候选数：{len(cands)}")
        for c in cands[:6]:
            print(f"    {c['form']:6s} {c['role']:8s} ({c['latitude']}, {c['longitude']})  {c['field_path'][:60]}")
        if cands:
            first = next((c for c in cands if c["form"] == "pano"), cands[0])
            match = (abs(first["latitude"] - EXPECTED[0]) < 1e-6
                     and abs(first["longitude"] - EXPECTED[1]) < 1e-6)
            print(f"  首个 pano 候选 == 用户确认答案坐标：{'是' if match else '否'}")
            if not match:
                ok = False
        # 走一遍宽松模式裁决链
        for c in cands:
            c["db_id"] = store.add_evidence("sample", 1, c, None)
        outs = rm.feed_network(cands, {
            "method": it["method"], "path": it["path"],
            "response_time": "2026-11-27T23:11:34.000Z", "response_json": obj})
        for o in outs:
            if o.get("type") == "round_completed":
                t = o["target"]
                hit = (abs(t["latitude"] - EXPECTED[0]) < 1e-6
                       and abs(t["longitude"] - EXPECTED[1]) < 1e-6)
                print(f"  → round_completed {o['round_id']} target=({t['latitude']}, {t['longitude']}) "
                      f"confidence={o['confidence']} 命中答案：{'是' if hit else '否'}")
                if not hit:
                    ok = False
    print("\n样本验证：" + ("通过" if ok else "未通过"))
    store.close()
    Path(__file__).resolve().parent.joinpath("sample_validation.db").unlink(missing_ok=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
