"""接口知识库（SQLite）：动态接口发现、字段结构分析、证据与轮次存储。"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timezone

from coords import extract_candidates, extract_round_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS endpoints(
  id INTEGER PRIMARY KEY,
  host TEXT NOT NULL,
  method TEXT NOT NULL,
  path_norm TEXT NOT NULL,
  content_type TEXT,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  hits INTEGER NOT NULL DEFAULT 1,
  UNIQUE(host, method, path_norm));
CREATE TABLE IF NOT EXISTS fields(
  id INTEGER PRIMARY KEY,
  endpoint_id INTEGER NOT NULL,
  field_path TEXT NOT NULL,
  json_type TEXT NOT NULL,
  role_hint TEXT,
  sample TEXT,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  UNIQUE(endpoint_id, field_path));
CREATE TABLE IF NOT EXISTS evidence(
  id INTEGER PRIMARY KEY,
  event_id TEXT,
  endpoint_id INTEGER,
  field_path TEXT,
  latitude REAL,
  longitude REAL,
  role TEXT,
  round_key TEXT,
  observed_at TEXT NOT NULL,
  used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS rounds(
  round_id TEXT PRIMARY KEY,
  latitude REAL,
  longitude REAL,
  completed_at TEXT,
  source_method TEXT,
  source_path TEXT,
  confidence TEXT,
  evidence_json TEXT);
"""

_NUM_SEG = re.compile(r"^\d{2,}$")
_ID_SEG = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-|^[0-9a-f]{16,}$", re.I)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def normalize_path(path: str) -> str:
    """把动态段归一化：数字段、UUID、长 hex → :id，便于去重聚合。"""
    parts = []
    for seg in path.split("/"):
        if _NUM_SEG.match(seg) or _ID_SEG.match(seg):
            parts.append(":id")
        else:
            parts.append(seg)
    return "/".join(parts)


def _json_type(value) -> str:
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return "null"


def _walk_fields(obj, path="", depth=0, limit=400, out=None):
    """递归采集 JSON 字段路径与类型（限量，防爆）。"""
    if out is None:
        out = []
    if len(out) >= limit or depth > 8:
        return out
    if isinstance(obj, dict):
        for key, value in list(obj.items())[:60]:
            child = f"{path}.{key}" if path else str(key)
            out.append((child, _json_type(value)))
            _walk_fields(value, child, depth + 1, limit, out)
    elif isinstance(obj, list) and obj:
        out.append((f"{path}[]", _json_type(obj[0])))
        _walk_fields(obj[0], f"{path}[]", depth + 1, limit, out)
    return out


class KnowledgeStore:
    def __init__(self, db_path):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    # ---------- 接口发现 ----------
    def record_endpoint(self, host: str, method: str, path: str, content_type: str | None):
        """返回 (endpoint_id, is_new)。"""
        path_norm = normalize_path(path)
        ts = now_iso()
        with self._lock:
            cur = self._conn.execute(
                "SELECT id FROM endpoints WHERE host=? AND method=? AND path_norm=?",
                (host, method, path_norm),
            )
            row = cur.fetchone()
            if row:
                self._conn.execute(
                    "UPDATE endpoints SET last_seen=?, hits=hits+1 WHERE id=?", (ts, row[0])
                )
                self._conn.commit()
                return row[0], False
            cur = self._conn.execute(
                "INSERT INTO endpoints(host, method, path_norm, content_type, first_seen, last_seen)"
                " VALUES(?,?,?,?,?,?)",
                (host, method, path_norm, content_type, ts, ts),
            )
            self._conn.commit()
            return cur.lastrowid, True

    def record_fields(self, endpoint_id: int, obj) -> list[dict]:
        """记录 JSON 结构，返回新发现的字段（含候选坐标标注）。"""
        ts = now_iso()
        new_fields = []
        with self._lock:
            for field_path, json_type in _walk_fields(obj):
                cur = self._conn.execute(
                    "SELECT id FROM fields WHERE endpoint_id=? AND field_path=?",
                    (endpoint_id, field_path),
                )
                if cur.fetchone():
                    self._conn.execute(
                        "UPDATE fields SET last_seen=? WHERE endpoint_id=? AND field_path=?",
                        (ts, endpoint_id, field_path),
                    )
                    continue
                sample = ""
                node = obj
                try:
                    for seg in field_path.replace("[]", "").strip(".").split("."):
                        node = node[int(seg)] if isinstance(node, list) else node.get(seg)
                    sample = json.dumps(node, ensure_ascii=False)[:200]
                except (KeyError, IndexError, TypeError, ValueError):
                    pass
                self._conn.execute(
                    "INSERT INTO fields(endpoint_id, field_path, json_type, role_hint, sample,"
                    " first_seen, last_seen) VALUES(?,?,?,?,?,?,?)",
                    (endpoint_id, field_path, json_type, None, sample, ts, ts),
                )
                new_fields.append({"field_path": field_path, "json_type": json_type})
            self._conn.commit()
        return new_fields

    # ---------- 证据与轮次 ----------
    def add_evidence(self, event_id, endpoint_id, cand: dict, round_key: str | None) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO evidence(event_id, endpoint_id, field_path, latitude, longitude,"
                " role, round_key, observed_at) VALUES(?,?,?,?,?,?,?,?)",
                (event_id, endpoint_id, cand.get("field_path"),
                 cand.get("latitude"), cand.get("longitude"), cand.get("role"),
                 round_key, now_iso()),
            )
            self._conn.commit()
            return cur.lastrowid

    def mark_evidence_used(self, evidence_ids: list[int]):
        if not evidence_ids:
            return
        with self._lock:
            self._conn.executemany("UPDATE evidence SET used=1 WHERE id=?", [(i,) for i in evidence_ids])
            self._conn.commit()

    def unused_evidence_since(self, since_iso: str, role_first: str = "TARGET") -> list[dict]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, event_id, endpoint_id, field_path, latitude, longitude, role,"
                " round_key, observed_at FROM evidence WHERE used=0 AND observed_at>=? "
                "ORDER BY CASE role WHEN ? THEN 0 ELSE 1 END, observed_at DESC",
                (since_iso, role_first),
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]

    def save_round(self, round_id, lat, lon, method, path, confidence, evidence_json) -> bool:
        """保存轮次；round_id 已存在返回 False（防重复）。"""
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO rounds(round_id, latitude, longitude, completed_at,"
                    " source_method, source_path, confidence, evidence_json) VALUES(?,?,?,?,?,?,?,?)",
                    (round_id, lat, lon, now_iso(), method, path, confidence, evidence_json),
                )
                self._conn.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def round_exists(self, round_id: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM rounds WHERE round_id=?", (round_id,)
            ).fetchone() is not None

    def round_by_coord(self, lat: float, lon: float, epsilon: float = 1e-6) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM rounds WHERE ABS(latitude-?)<? AND ABS(longitude-?)<?",
                (lat, epsilon, lon, epsilon),
            ).fetchone() is not None

    def stats(self) -> dict:
        with self._lock:
            eps = self._conn.execute("SELECT COUNT(*) FROM endpoints").fetchone()[0]
            rds = self._conn.execute("SELECT COUNT(*) FROM rounds").fetchone()[0]
            evs = self._conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]
        return {"endpoints": eps, "rounds": rds, "evidence": evs}
