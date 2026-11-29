"""答题完成判定状态机。

证据规则（严格模式，默认）：
  round_completed 仅在 ① 页面状态 IN_ROUND→RESULT 跃迁 且
  ② 回溯窗口内存在含 TARGET 候选坐标的网络证据 时生成，每轮只生成一次。
  证据不足 → 待确认（仅日志，绝不伪造 TARGET）。

宽松模式（strict_verification=false，需显式配置）：
  强网络证据（角色 TARGET 且接口路径含结果语义）直接生成
  confidence="network_only" 的 round_completed，前端不据此上图。
"""
from __future__ import annotations

import json
import re
from collections import deque
from datetime import datetime, timezone

RESULT_PATH_RE = re.compile(r"result|answer|finish|complete|settle|score|round", re.I)

# 轮次边界信号（来源：真实流量接口知识库，非假定）：
#   /api/v0/tuxun/game/guess、/challenge/guess   提交猜测 = 本轮结束
#   /api/v0/tuxun/challenge/next                  进入下一挑战
#   /api/v0/tuxun/game/join、/solo/get、/matchTeam/startMatch  开局
BOUNDARY_RE = re.compile(
    r"/(game|challenge)/(guess|next)\b|/(game/join|solo/get|startMatch)\b", re.I)

import math


def _hav(a: tuple[float, float], b: tuple[float, float]) -> float:
    """两坐标球面距离（米）。"""
    r = 6371000.0
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="milliseconds")


class RoundManager:
    def __init__(self, store, lookback_seconds: int = 120, strict: bool = True,
                 pano_new_round_distance_m: int = 500):
        self.store = store
        self.lookback_seconds = lookback_seconds
        self.strict = strict
        self.pano_new_round_distance_m = pano_new_round_distance_m
        self.state = "PRE_GAME"
        self._recent: deque[dict] = deque(maxlen=500)   # 未消费的网络坐标证据（内存镜像）
        self._seq = 0
        self._round_ids_seen: set[str] = set()
        self._targets_seen: set[tuple[float, float]] = set()
        self._armed = False            # 已进入游戏上下文（见过开局/轮次边界信号）
        self._boundary_pending = False # 刚发生轮次切换（提交猜测/下一题/开局）
        self._anchor: tuple[float, float] | None = None  # 当前轮次起始坐标

    def feed_boundary_signal(self, path: str):
        """游戏生命周期信号：进入游戏上下文并标记轮次边界（证据驱动）。"""
        if BOUNDARY_RE.search(path or ""):
            self._armed = True
            self._boundary_pending = True

    # ---------- 页面状态 ----------
    def feed_page_state(self, new_state: str, timestamp: str | None = None) -> dict | None:
        """输入页面状态；返回需要发出的 round_completed 事件（或 None）。"""
        new_state = (new_state or "").upper()
        if new_state not in ("PRE_GAME", "IN_ROUND", "RESULT"):
            return None
        old = self.state
        if old == new_state:
            return None
        self.state = new_state
        if new_state != "RESULT" or old not in ("IN_ROUND", "RESULT"):
            # 仅 IN_ROUND→RESULT 视为一轮完成（PRE_GAME→RESULT 证据不足，走待确认）
            if new_state == "RESULT" and old == "PRE_GAME":
                return {"kind": "pending", "reason": "PRE_GAME→RESULT，缺少 IN_ROUND 上下文"}
            return {"kind": "state_change", "old": old, "new": new_state}
        return self._adjudicate(timestamp or _iso(_now()))

    def _adjudicate(self, ts: str) -> dict:
        cutoff = _now().timestamp() - self.lookback_seconds
        for ev in list(self._recent):
            ev_ts = datetime.fromisoformat(ev["observed_at"]).timestamp()
            if ev_ts < cutoff or ev.get("used"):
                continue
            if ev["role"] != "TARGET":
                continue
            ev["used"] = True
            self.store.mark_evidence_used([ev["db_id"]])
            return self._complete(ev, "verified", ts)
        return {"kind": "pending", "reason": "RESULT 已到但未找到匹配的 TARGET 网络证据"}

    # ---------- 网络证据 ----------
    def feed_network(self, candidates: list[dict], event: dict) -> list[dict]:
        """输入网络事件的坐标候选；返回需要外发的事件列表
        （target_candidate / round_completed / log）。

        pano 语义（用户样本确认 + 真实时间线验证）：街景元数据中的
        [null,null,lat,lng] 位置数组 = pano 位置。判定为"答案坐标"的条件
        （证据驱动，多重防护）：
          1. 处于游戏上下文（armed，见过开局/边界信号，屏蔽大厅预载噪声）；
          2. 且满足任一：① 刚发生轮次边界（提交猜测/下一题/开局，信号仅消费一次）；
             ② 距本轮锚点超过 pano_new_round_distance_m（世界随机出题的跨轮跳变）。
        锚点内小位移 = 街景移动（链接 pano 全在锚点邻域），不上图。
        落子/猜测回显（GUESS）不参与锚点。坐标去重保证每处答案只标一次。
        """
        out: list[dict] = []
        round_key = extract_round_key_safe(event.get("response_json"))
        path = event.get("path", "")
        method = event.get("method", "")
        ts = event.get("response_time") or _iso(_now())
        emit_budget = 8          # 每事件最多外发的候选日志数，防街景元数据刷屏
        for cand in candidates:
            role = cand["role"]
            if cand.get("form") == "pano" and role == "UNKNOWN":
                lat, lon = cand["latitude"], cand["longitude"]
                far = (self._anchor is None or
                       _hav(self._anchor, (lat, lon)) > self.pano_new_round_distance_m)
                if self._armed and (self._boundary_pending or far):
                    role = "TARGET"
                    self._anchor = (lat, lon)
                    self._boundary_pending = False
            record = {
                "db_id": cand["db_id"],
                "role": role,
                "latitude": cand["latitude"],
                "longitude": cand["longitude"],
                "field_path": cand["field_path"],
                "method": method,
                "path": path,
                "round_key": round_key,
                "observed_at": ts,
                "used": False,
            }
            self._recent.append(record)
            if emit_budget > 0:
                emit_budget -= 1
                out.append({
                    "type": "target_candidate",
                    "latitude": cand["latitude"],
                    "longitude": cand["longitude"],
                    "role": role,
                    "field_path": cand["field_path"],
                    "timestamp": ts,
                    "source": {"method": method, "path": path},
                    "note": "候选坐标，未经验证，不生成地图标记",
                })
            # 宽松模式：强网络证据直接裁决
            if (not self.strict and role == "TARGET"
                    and (RESULT_PATH_RE.search(path) or cand.get("form") == "pano")):
                if self._target_fresh(cand["latitude"], cand["longitude"]):
                    record["used"] = True
                    self.store.mark_evidence_used([record["db_id"]])
                    out.append(self._complete(record, "network_only", ts))
        return out

    def _target_fresh(self, lat: float, lon: float) -> bool:
        key = (round(lat, 6), round(lon, 6))
        if key in self._targets_seen:
            return False
        if self.store.round_by_coord(lat, lon):
            return False
        self._targets_seen.add(key)
        return True

    def _complete(self, ev: dict, confidence: str, ts: str) -> dict:
        round_id = ev.get("round_key") or self._next_round_id()
        if round_id in self._round_ids_seen or self.store.round_exists(round_id):
            round_id = self._next_round_id()
        self._round_ids_seen.add(round_id)
        self._targets_seen.add((round(ev["latitude"], 6), round(ev["longitude"], 6)))
        self.store.save_round(
            round_id, ev["latitude"], ev["longitude"],
            ev.get("method", ""), ev.get("path", ""), confidence,
            json.dumps({k: ev.get(k) for k in ("field_path", "role", "db_id")}, ensure_ascii=False),
        )
        return {
            "type": "round_completed",
            "round_id": round_id,
            "target": {"latitude": ev["latitude"], "longitude": ev["longitude"]},
            "timestamp": ts,
            "source": {"method": ev.get("method", ""), "path": ev.get("path", "")},
            "confidence": confidence,
        }

    def _next_round_id(self) -> str:
        self._seq += 1
        return f"round-{self._seq:03d}"


def extract_round_key_safe(response_json) -> str | None:
    if isinstance(response_json, (dict, list)):
        from coords import extract_round_key
        return extract_round_key(response_json)
    return None
