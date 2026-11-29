"""坐标提取与分类。

支持的形态：
  1) 同级键值对：{"lat": .., "lng": ..} / {"latitude":..,"longitude":..}
  2) 键名携带语义：{"answer_lat":.., "answer_lng":..}
  3) GeoJSON：{"type":"Point","coordinates":[lon, lat]}（顺序 [经度, 纬度]）
  4) 数组形式：[lon, lat] / [lat, lon]（按范围判定，含糊则标记 UNKNOWN 并保留双解释）

角色分类（基于字段路径关键词，属启发式，需真实数据校验）：
  TARGET / PLAYER / GUESS / UNKNOWN
"""
from __future__ import annotations

import re
from typing import Any, Iterator

LAT_KEYS = {"lat", "latitude"}
LON_KEYS = {"lng", "lon", "long", "longitude"}

ROLE_PATTERNS = [
    ("TARGET", re.compile(r"target|answer|correct|truth|solution|result", re.I)),
    ("PLAYER", re.compile(r"player|self|\bmy\b|my[_\-]|origin|current|start|home|real.?pos", re.I)),
    ("GUESS", re.compile(r"guess|draw|submit|picked|choice|selected|pin|marker|dropped", re.I)),
]

ROUND_KEY_RE = re.compile(r"^(round_?id|round_?no|round_?number|game_?id|game_?round)$", re.I)


def _norm_key(key: str) -> str:
    return str(key).strip().lower().replace("-", "_")


def _is_lat(key: str) -> bool:
    return _norm_key(key).split("_")[-1] in LAT_KEYS


def _is_lon(key: str) -> bool:
    return _norm_key(key).split("_")[-1] in LON_KEYS


def valid_coord(lat: Any, lon: Any) -> bool:
    try:
        lat_f, lon_f = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    return -90 <= lat_f <= 90 and -180 <= lon_f <= 180


def infer_role(field_path: str) -> str:
    for role, pattern in ROLE_PATTERNS:
        if pattern.search(field_path):
            return role
    return "UNKNOWN"


def extract_round_key(obj: Any) -> str | None:
    """在响应顶层/浅层查找轮次标识字段（仅取标量）。"""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if ROUND_KEY_RE.match(_norm_key(key)) and isinstance(value, (str, int, float)):
                return str(value)
        for value in obj.values():
            if isinstance(value, dict):
                found = extract_round_key(value)
                if found:
                    return found
    return None


def _candidate(field_path: str, lat: float, lon: float, form: str,
               role_override: str | None = None) -> dict:
    role = role_override or infer_role(field_path)
    return {
        "field_path": field_path,
        "latitude": round(lat, 7),
        "longitude": round(lon, 7),
        "form": form,
        "role": role,
    }


def _walk_geojson(node: dict, path: str) -> Iterator[dict]:
    geo_type = str(node.get("type", "")).lower()
    coords = node.get("coordinates")
    if geo_type == "point" and isinstance(coords, (list, tuple)) and len(coords) >= 2:
        lon, lat = coords[0], coords[1]  # GeoJSON 顺序 [经度, 纬度]
        if valid_coord(lat, lon):
            yield _candidate(path + ".coordinates", float(lat), float(lon), "geojson")
    elif geo_type in ("linestring", "multipoint") and isinstance(coords, list):
        for i, pair in enumerate(coords[:20]):
            if isinstance(pair, (list, tuple)) and len(pair) >= 2 and valid_coord(pair[1], pair[0]):
                yield _candidate(f"{path}.coordinates[{i}]", float(pair[1]), float(pair[0]), "geojson")
    elif geo_type in ("polygon", "multilinestring") and isinstance(coords, list):
        try:
            first = coords[0][0] if geo_type == "polygon" else coords[0]
            if isinstance(first, (list, tuple)) and len(first) >= 2 and valid_coord(first[1], first[0]):
                yield _candidate(path + ".coordinates", float(first[1]), float(first[0]), "geojson")
        except (IndexError, TypeError):
            return


def _walk(node: Any, path: str, parent_path: str = "") -> Iterator[dict]:
    if isinstance(node, dict):
        # GeoJSON 检测
        if "type" in node and "coordinates" in node:
            yield from _walk_geojson(node, path)
        # 同级 lat/lon 键值对
        lat_items = [(k, v) for k, v in node.items() if _is_lat(k) and isinstance(v, (int, float))]
        lon_items = [(k, v) for k, v in node.items() if _is_lon(k) and isinstance(v, (int, float))]
        for lat_key, lat_val in lat_items:
            for lon_key, lon_val in lon_items:
                if valid_coord(lat_val, lon_val):
                    semantic = f"{path}.{lat_key}/{lon_key}"
                    override = None
                    lat_norm, lon_norm = _norm_key(lat_key), _norm_key(lon_key)
                    if lat_norm not in LAT_KEYS or lon_norm not in LON_KEYS:
                        override = infer_role(f"{lat_norm} {lon_norm}")  # 键名自带语义
                    yield _candidate(semantic, float(lat_val), float(lon_val), "pair", override)
        for key, value in node.items():
            child = f"{path}.{key}" if path else str(key)
            yield from _walk(value, child, path)
    elif isinstance(node, list):
        # 数组形式坐标：严格 [a, b] 二元组（三元及以上视为结构数组，防 [2,2,…] 误判）
        if len(node) == 2 and all(isinstance(x, (int, float)) for x in node):
            a, b = float(node[0]), float(node[1])
            small_int = all(float(x).is_integer() and abs(x) <= 5 for x in node)
            if not small_int:
                if valid_coord(b, a):  # GeoJSON 顺序 [lon, lat]
                    yield _candidate(path, b, a, "array")
                elif valid_coord(a, b):  # [lat, lon]
                    yield _candidate(path, a, b, "array")
        # protobuf-JSON 街景位置数组：[null, ..., lat, lng]（尾部两个数值、前部含 null）
        if len(node) in (3, 4):
            tail = node[-2:]
            if (all(isinstance(x, (int, float)) for x in tail)
                    and any(x is None for x in node[:-2])):
                lat, lon = float(tail[0]), float(tail[1])
                if valid_coord(lat, lon):
                    yield _candidate(path, lat, lon, "pano")
        for i, item in enumerate(node[:50]):
            yield from _walk(item, f"{path}[{i}]", path)


def extract_candidates(obj: Any) -> list[dict]:
    """返回去重后的坐标候选列表。"""
    seen: set[tuple] = set()
    results: list[dict] = []
    for cand in _walk(obj, ""):
        key = (cand["latitude"], cand["longitude"], cand["role"])
        if key in seen:
            continue
        seen.add(key)
        results.append(cand)
    return results
