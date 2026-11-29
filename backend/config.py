"""Tuxun Geo Monitor 后端配置加载。"""
import json
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
FRONTEND_FILE = BASE_DIR.parent / "frontend" / "tuxun_geo_monitor.html"
CONFIG_PATH = BASE_DIR / "config.json"

DEFAULTS = {
    "host": "127.0.0.1",
    "port": 8765,
    "token": "",                       # 首次启动生成；Burp 扩展配置需使用同一 token
    "domain_filters": ["tuxun"],       # 仅处理 host 命中任一子串的流量
    "strict_verification": True,       # True=必须页面状态+网络双重证据才发 round_completed
    "evidence_lookback_seconds": 120,  # RESULT 状态回溯网络证据的时间窗口
    "pano_new_round_distance_m": 500,  # pano 距本轮锚点超过该距离 → 判为新轮次
    "stale_connection_seconds": 20,    # 超过该时间无事件视为断开
    "max_body_chars": 262144,
}


def load_config() -> dict:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg = {}
    if CONFIG_PATH.exists():
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cfg = {}
    changed = False
    for key, value in DEFAULTS.items():
        if key not in cfg:
            cfg[key] = value
            changed = True
    if not cfg.get("token"):
        cfg["token"] = secrets.token_hex(24)
        changed = True
    if changed:
        CONFIG_PATH.write_text(
            json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    return cfg
