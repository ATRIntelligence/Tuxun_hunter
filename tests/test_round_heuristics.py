"""轮次判定启发式回归测试 —— 回放 2026-11-27 真实游玩时间线。

场景（与后台知识库证据一一对应）：
  大厅预载 panos（未 armed）→ 不标注
  game/join 开局 → 首个 pano = round-001（意大利）
  街景移动（锚点 500m 内）→ 不标注
  game/pin 落子回显（GUESS，远点）→ 不标注、不动锚点
  game/guess 提交 → 边界信号
  下一轮首个 pano（巴西，距锚点 9500km）→ round-002（回归主案例）
  结算屏答案回放 → 已见坐标去重、未见答案补标
  同区域新轮次（边界信号驱动）→ 标注
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from discovery import KnowledgeStore
from rounds import RoundManager

PASS = []


def check(name: str, ok: bool, detail: str = ""):
    PASS.append(ok)
    print(("PASS" if ok else "FAIL") + f"  {name}" + (f"  -- {detail}" if detail else ""))


def pano(lat, lon, role="UNKNOWN"):
    return {"db_id": 0, "field_path": "pano", "latitude": lat, "longitude": lon,
            "form": "pano", "role": role}


def feed(rm, store, cands, path, ts):
    for c in cands:
        c["db_id"] = store.add_evidence("t", 1, c, None)
    return rm.feed_network(cands, {"method": "GET", "path": path,
                                   "response_time": ts, "response_json": None})


def completed(outs):
    return [o for o in outs if o.get("type") == "round_completed"]


def main():
    tmp = Path(tempfile.mkdtemp(prefix="tuxun-heur-"))
    store = KnowledgeStore(tmp / "h.db")
    rm = RoundManager(store, strict=False, pano_new_round_distance_m=500)

    ITALY = (40.59078, 15.82581)
    BRAZIL = (-17.82403, -51.86894)
    NZ_GUESS = (-44.76669, 169.97671)

    # 1. 大厅预载（未 armed）→ 无 TARGET 无轮次
    outs = feed(rm, store, [pano(23.71521, 114.27940)], "/api/v0/tuxun/challenge/getGameInfo",
                "2026-11-27T15:36:07.269+00:00")
    roles = {o.get("role") for o in outs if o.get("type") == "target_candidate"}
    check("T-H1 大厅预载 pano 不判 TARGET", "TARGET" not in roles and not completed(outs), str(roles))

    # 2. 开局信号 → 首个 pano = round-001
    rm.feed_boundary_signal("/api/v0/tuxun/game/join")
    outs = feed(rm, store, [pano(*ITALY)], "/$rpc/MapsJsInternalService/GetMetadata",
                "2026-11-27T15:38:38.529+00:00")
    done = completed(outs)
    check("T-H2 开局后首个 pano 判为 round-001",
          len(done) == 1 and done[0]["target"]["latitude"] == ITALY[0], str(done)[:100])

    # 3. 街景移动（锚点内小位移）→ 不标注
    outs = feed(rm, store, [pano(40.59087, 15.82581), pano(40.59069, 15.82585)],
                "/$rpc/MapsJsInternalService/GetMetadata",
                "2026-11-27T15:38:38.553+00:00")
    check("T-H3 街景移动不产生轮次", not completed(outs))

    # 4. 落子回显（GUESS 远点）→ 不标注、锚点不动
    outs = feed(rm, store, [pano(*NZ_GUESS, role="GUESS")], "/api/v0/tuxun/game/pin",
                "2026-11-27T15:38:54.419+00:00")
    check("T-H4 落子回显不判 TARGET", not completed(outs))

    # 5. 提交猜测（边界）→ 下一轮首个 pano（18 秒后、9500km 外）= round-002 【回归主案例】
    rm.feed_boundary_signal("/api/v0/tuxun/game/guess")
    outs = feed(rm, store, [pano(*BRAZIL)], "/$rpc/MapsJsInternalService/GetMetadata",
                "2026-11-27T15:39:36.268+00:00")
    done = completed(outs)
    check("T-H5 提交后 18s 跨球跳变判为 round-002（回归）",
          len(done) == 1 and done[0]["target"]["latitude"] == BRAZIL[0], str(done)[:100])

    # 6. 结算屏答案回放：已见坐标去重，未见答案补标
    outs = feed(rm, store, [pano(*ITALY), pano(*BRAZIL), pano(-14.21924, -169.49399)],
                "/$rpc/MapsJsInternalService/GetMetadata",
                "2026-11-27T15:40:54.818+00:00")
    done = completed(outs)
    check("T-H6 结算屏去重补标（只标未见答案）",
          len(done) == 1 and done[0]["target"]["latitude"] == -14.21924, str(done)[:120])

    # 7. 同区域新轮次（边界信号驱动，距离不足以触发跳变）
    rm.feed_boundary_signal("/api/v0/tuxun/challenge/guess")
    outs = feed(rm, store, [pano(-14.22050, -169.49500)], "/$rpc/MapsJsInternalService/GetMetadata",
                "2026-11-27T15:42:00.000+00:00")
    done = completed(outs)
    check("T-H7 同区域新轮次由边界信号驱动", len(done) == 1, str(done)[:100])

    # 8. 无边界时的锚点内移动仍抑制
    outs = feed(rm, store, [pano(-14.22060, -169.49510)], "/$rpc/MapsJsInternalService/GetMetadata",
                "2026-11-27T15:42:05.000+00:00")
    check("T-H8 锚点内移动抑制", not completed(outs))

    store.close()
    failed = PASS.count(False)
    print(f"\n共 {len(PASS)} 项，通过 {len(PASS) - failed} 项，失败 {failed} 项。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
