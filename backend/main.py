"""Tuxun Geo Monitor 本地后端。

Burp 扩展 --POST /ingest/burp--> 本服务 --WebSocket /ws--> 前端。
仅监听 127.0.0.1；写入类接口均需 X-Token。
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

import config as config_mod
import coords as coords_mod
from discovery import KnowledgeStore, now_iso
from rounds import RoundManager

SENSITIVE_KEY_RE = re.compile(
    r"^(.*_)?(token|auth|authorization|session|cookie|password|passwd|secret|sign|signature|apikey|access_key|refresh_token)$",
    re.I,
)
REDACTED = "[REDACTED]"


def _redact(obj):
    if isinstance(obj, dict):
        return {k: (REDACTED if SENSITIVE_KEY_RE.match(str(k)) and isinstance(v, (str, int, float)) else _redact(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact(x) for x in obj[:200]]
    return obj


def _redact_text(text: str | None) -> str | None:
    """对 JSON 文本做键名脱敏；解析失败则按 query 风格正则兜底。"""
    if not text:
        return text
    try:
        return json.dumps(_redact(json.loads(text)), ensure_ascii=False)
    except (json.JSONDecodeError, TypeError):
        return re.sub(r"(?i)\b(token|auth|session|cookie|secret|sign|password)=([^&\s\"]+)",
                      lambda m: f"{m.group(1)}={REDACTED}", text)


class Bridge:
    """WebSocket 广播与连接状态跟踪。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.clients: set[WebSocket] = set()
        self.last_seen = {"burp": None, "browser": None}
        self.dropped_total = 0
        self._last_broadcast = None

    def touch(self, which: str):
        self.last_seen[which] = datetime.now(timezone.utc).timestamp()

    def status(self) -> dict:
        stale = self.cfg["stale_connection_seconds"]
        now = datetime.now(timezone.utc).timestamp()
        out = {}
        for which, ts in self.last_seen.items():
            out[which] = "connected" if ts is not None and now - ts < stale else "disconnected"
        return out

    async def broadcast(self, event: dict):
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_text(json.dumps(event, ensure_ascii=False))
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def send(self, ws: WebSocket, event: dict):
        await ws.send_text(json.dumps(event, ensure_ascii=False))

    async def status_heartbeat(self):
        """每 5 秒检查连接状态，变化即广播（修复状态灯停在建连时刻的问题）。"""
        while True:
            await asyncio.sleep(5)
            st = self.status()
            if st != self._last_broadcast:
                self._last_broadcast = st
                await self.broadcast({"type": "connection_status", **st,
                                      "timestamp": now_iso()})


def log_event(level: str, message: str, verbose_only: bool = False) -> dict:
    return {"type": "log", "level": level, "message": message,
            "timestamp": now_iso(), "verbose_only": verbose_only}


def create_app(cfg: dict | None = None, db_path: Path | None = None) -> FastAPI:
    cfg = cfg or config_mod.load_config()
    store = KnowledgeStore(db_path or (config_mod.DATA_DIR / "knowledge.db"))
    rounds = RoundManager(
        store,
        lookback_seconds=cfg["evidence_lookback_seconds"],
        strict=cfg["strict_verification"],
        pano_new_round_distance_m=cfg.get("pano_new_round_distance_m", 500),
    )
    bridge = Bridge(cfg)
    app = FastAPI(title="Tuxun Geo Monitor Backend")

    @app.on_event("startup")
    async def _start_heartbeat():
        app.state.hb_task = asyncio.create_task(bridge.status_heartbeat())

    @app.on_event("shutdown")
    async def _close_store():
        app.state.hb_task.cancel()
        store.close()

    def check_token(token: str | None):
        if token != cfg["token"]:
            raise HTTPException(status_code=401, detail="invalid token")

    def domain_ok(host: str) -> bool:
        return any(f.lower() in (host or "").lower() for f in cfg["domain_filters"])

    # ---------------- 静态前端 ----------------
    @app.get("/")
    async def index():
        if config_mod.FRONTEND_FILE.exists():
            return FileResponse(config_mod.FRONTEND_FILE, media_type="text/html")
        return JSONResponse({"detail": "frontend not found"}, status_code=404)

    # ---------------- 状态查询 ----------------
    @app.get("/status")
    async def status(x_token: str | None = Header(default=None)):
        check_token(x_token)
        return {"connections": bridge.status(), "stats": store.stats(),
                "strict_verification": cfg["strict_verification"],
                "game_state": rounds.state, "dropped_count": bridge.dropped_total}

    # ---------------- Burp 事件入口 ----------------
    @app.post("/ingest/burp")
    async def ingest_burp(request: Request, x_token: str | None = Header(default=None)):
        check_token(x_token)
        try:
            event = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid json")
        if event.get("kind") != "http":
            raise HTTPException(status_code=400, detail="unsupported kind")
        bridge.touch("burp")
        bridge.dropped_total += int(event.get("dropped_count") or 0)

        host = str(event.get("host") or "")
        if not domain_ok(host):
            return {"ok": True, "skipped": "domain"}

        method = str(event.get("method") or "?")
        path = str(event.get("path") or "/")
        content_type = str(event.get("content_type") or "")
        max_chars = cfg["max_body_chars"]
        resp_body = _redact_text((event.get("response_body") or "")[:max_chars]) or None
        req_body = _redact_text((event.get("request_body") or "")[:65536]) or None

        endpoint_id, is_new = store.record_endpoint(host, method, path, content_type or None)
        if is_new:
            await bridge.broadcast({
                "type": "api_discovered", "method": method, "path": path,
                "timestamp": event.get("response_time") or now_iso(),
            })

        response_json = None
        if "json" in content_type and resp_body:
            try:
                response_json = json.loads(resp_body)
            except json.JSONDecodeError:
                response_json = None
        if response_json is not None:
            store.record_fields(endpoint_id, response_json)

        all_candidates: list[dict] = []
        if response_json is not None:
            all_candidates += coords_mod.extract_candidates(response_json)
        request_json = None
        if req_body:
            try:
                request_json = json.loads(req_body)
            except json.JSONDecodeError:
                request_json = None
        if request_json is not None:
            for cand in coords_mod.extract_candidates(request_json):
                if cand["role"] == "UNKNOWN":
                    cand["role"] = "GUESS"   # 请求体里的坐标默认视为玩家提交
                all_candidates.append(cand)

        for cand in all_candidates:
            cand["db_id"] = store.add_evidence(
                event.get("event_id"), endpoint_id, cand, None)

        rounds.feed_boundary_signal(path)   # 游戏生命周期信号（开局/提交/下一题）
        net_event = {
            "method": method, "path": path,
            "response_time": event.get("response_time"),
            "response_json": response_json,
        }
        for out in rounds.feed_network(all_candidates, net_event):
            await bridge.broadcast(out)
            if out.get("type") == "round_completed":
                await bridge.broadcast(log_event(
                    "good",
                    f"答题完成 {out['round_id']}：目标 "
                    f"{out['target']['latitude']:.6f}, {out['target']['longitude']:.6f}"
                    f"（confidence={out['confidence']}）"))
        return {"ok": True, "endpoint_id": endpoint_id, "new": is_new,
                "candidates": len(all_candidates)}

    # ---------------- 浏览器状态入口 ----------------
    @app.post("/ingest/browser")
    async def ingest_browser(request: Request, x_token: str | None = Header(default=None)):
        check_token(x_token)
        try:
            event = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid json")
        bridge.touch("browser")
        if event.get("kind") == "page_state":
            new_state = str(event.get("state") or "").upper()
            result = rounds.feed_page_state(new_state, event.get("timestamp"))
            await bridge.broadcast({"type": "game_state", "state": rounds.state,
                                    "timestamp": now_iso()})
            if result and result.get("type") == "round_completed":
                await bridge.broadcast(result)
                await bridge.broadcast(log_event(
                    "good", f"页面状态 RESULT 与网络证据关联成功：{result['round_id']}"))
            elif result and result.get("kind") == "pending":
                await bridge.broadcast(log_event(
                    "warn", f"进入待确认状态：{result.get('reason')}（不生成 TARGET）"))
            return {"ok": True, "state": rounds.state}
        raise HTTPException(status_code=400, detail="unsupported kind")

    # ---------------- WebSocket 前端推送 ----------------
    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        await ws.accept()
        bridge.clients.add(ws)
        try:
            await bridge.send(ws, {"type": "connection_status",
                                   **bridge.status(), "timestamp": now_iso()})
            await bridge.send(ws, log_event("good", "前端 WebSocket 已连接。"))
            while True:
                await ws.receive_text()   # 心跳/占位，客户端可发 ping
        except WebSocketDisconnect:
            pass
        finally:
            bridge.clients.discard(ws)

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn
    cfg = config_mod.load_config()
    uvicorn.run(app, host=cfg["host"], port=cfg["port"], log_level="info")
