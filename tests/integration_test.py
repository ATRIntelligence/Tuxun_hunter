"""Tuxun Geo Monitor 集成测试（真实 uvicorn + 真实 WebSocket 客户端）。

覆盖验收标准 2/3/4/5/6/7/8/9/13 的自动化可测部分。
运行：.venv\\Scripts\\python.exe tests\\integration_test.py
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import httpx
import uvicorn
import websockets

import config as config_mod
from main import create_app

TOKEN = "integration-test-token-0123456789"
PORT = 18765
PORT_RELAX = 18766

RESULTS: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = ""):
    RESULTS.append((name, ok, detail))
    print(("PASS" if ok else "FAIL") + f"  {name}" + (f"  -- {detail}" if detail else ""))


def iso(offset_seconds: float = 0.0) -> str:
    """动态时间戳：以真实时钟为基准偏移（回溯窗口依赖真实时钟）。"""
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat(
        timespec="milliseconds")


def start_server(port: int, strict: bool, db_dir: str) -> uvicorn.Server:
    cfg = dict(config_mod.DEFAULTS, token=TOKEN, strict_verification=strict,
               port=port, stale_connection_seconds=5)
    app = create_app(cfg, db_path=Path(db_dir) / f"test-{port}.db")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    return server


async def recv_all(ws, quiet: float = 1.2, cap: int = 40) -> list[dict]:
    """持续收集消息，直到静默 quiet 秒（用于一次性收齐一批广播）。"""
    got: list[dict] = []
    while len(got) < cap:
        try:
            got.append(json.loads(await asyncio.wait_for(ws.recv(), quiet)))
        except asyncio.TimeoutError:
            break
    return got


async def run_tests():
    base = f"http://127.0.0.1:{PORT}"
    headers = {"X-Token": TOKEN}

    async with httpx.AsyncClient(base_url=base) as http:
        # T1 鉴权：无 token 拒绝
        r = await http.get("/status")
        record("T1 鉴权拒绝无 token 请求", r.status_code == 401, f"status={r.status_code}")

        async with websockets.connect(f"ws://127.0.0.1:{PORT}/ws") as ws:
            first = json.loads(await asyncio.wait_for(ws.recv(), 5))
            record("T2 WS 连接收到 connection_status",
                   first.get("type") == "connection_status", str(first)[:80])
            r = await http.post("/ingest/burp", json={"kind": "http"}, headers={"X-Token": "wrong"})
            record("T3 错误 token 被拒绝", r.status_code == 401, f"status={r.status_code}")

            # T4 域名过滤
            r = await http.post("/ingest/burp", headers=headers, json={
                "kind": "http", "event_id": "e0", "method": "GET", "host": "example.com",
                "path": "/x", "status": 200, "content_type": "application/json",
                "response_body": "{}", "response_time": iso()})
            record("T4 非 Tuxun 域名被跳过", r.json().get("skipped") == "domain", r.text)
            await recv_all(ws, 0.3)

            # T5 新接口发现
            r = await http.post("/ingest/burp", headers=headers, json={
                "kind": "http", "event_id": "e1", "method": "POST", "host": "api.tuxun.example",
                "path": "/api/v2/round/result", "status": 200,
                "content_type": "application/json",
                "response_body": json.dumps({"ok": True}),
                "response_time": iso()})
            msgs = await recv_all(ws)
            record("T5 新接口被发现并广播",
                   any(m.get("type") == "api_discovered" and m.get("path") == "/api/v2/round/result"
                       for m in msgs), str([m["type"] for m in msgs]))

            # T6 坐标提取与角色分类（严格模式：不发 round_completed）
            payload = {"roundId": "r-20261127-01", "data": {
                "player_lat": 31.2304, "player_lng": 121.4737,
                "answer": {"lat": 35.681236, "lng": 139.767125},
                "geo": {"type": "Point", "coordinates": [139.767125, 35.681236]}}}
            r = await http.post("/ingest/burp", headers=headers, json={
                "kind": "http", "event_id": "e2", "method": "POST", "host": "api.tuxun.example",
                "path": "/api/v2/round/result", "status": 200,
                "content_type": "application/json",
                "response_body": json.dumps(payload),
                "response_time": iso()})
            msgs = await recv_all(ws)
            cands = [m for m in msgs if m.get("type") == "target_candidate"]
            roles = {(c.get("role"), round(c.get("latitude", 0), 3)) for c in cands}
            ok_roles = ("TARGET", 35.681) in roles and ("PLAYER", 31.23) in roles
            record("T6 坐标分类 TARGET/PLAYER 正确", ok_roles and len(cands) >= 3, str(roles))
            record("T6b 严格模式下网络证据不触发 round_completed",
                   not any(m.get("type") == "round_completed" for m in msgs))

            # T7 页面状态关联 → verified
            for state in ("IN_ROUND", "RESULT"):
                await http.post("/ingest/browser", headers=headers,
                                json={"kind": "page_state", "state": state, "timestamp": iso()})
            msgs = await recv_all(ws)
            done = [m for m in msgs if m.get("type") == "round_completed"]
            ok = (len(done) == 1 and done[0].get("confidence") == "verified"
                  and done[0].get("target", {}).get("latitude") == 35.681236
                  and done[0].get("round_id") == "r-20261127-01")
            record("T7 IN_ROUND→RESULT 关联出 verified round_completed", ok, str(done)[:120])

            # T8 同轮不重复
            for state in ("IN_ROUND", "RESULT"):
                await http.post("/ingest/browser", headers=headers,
                                json={"kind": "page_state", "state": state, "timestamp": iso()})
            msgs = await recv_all(ws)
            dup = [m for m in msgs if m.get("type") == "round_completed"]
            record("T8 同轮次不重复生成 round_completed", len(dup) == 0,
                   str([m["type"] for m in msgs]))

            # T9 请求体中的猜测坐标 → GUESS
            r = await http.post("/ingest/burp", headers=headers, json={
                "kind": "http", "event_id": "e3", "method": "POST", "host": "api.tuxun.example",
                "path": "/api/v2/round/guess", "status": 200,
                "content_type": "application/json",
                "request_body": json.dumps({"guess_lat": 30.0, "guess_lng": 120.0}),
                "response_body": json.dumps({"accepted": True}),
                "response_time": iso()})
            msgs = await recv_all(ws)
            guess = [m for m in msgs if m.get("type") == "target_candidate"
                     and m.get("role") == "GUESS"]
            record("T9 请求体坐标分类为 GUESS", len(guess) >= 1,
                   str([(c.get("role"), c.get("field_path")) for c in guess])[:120])

            # T11 陈旧证据（超过回溯窗口）不生成轮次
            await http.post("/ingest/burp", headers=headers, json={
                "kind": "http", "event_id": "e4", "method": "POST", "host": "api.tuxun.example",
                "path": "/api/v2/round/stale", "status": 200,
                "content_type": "application/json",
                "response_body": json.dumps({"answer": {"lat": -33.856784, "lng": 151.215297}}),
                "response_time": iso(-400)})
            await recv_all(ws)
            for state in ("IN_ROUND", "RESULT"):
                await http.post("/ingest/browser", headers=headers,
                                json={"kind": "page_state", "state": state, "timestamp": iso()})
            msgs = await recv_all(ws)
            stale_done = [m for m in msgs if m.get("type") == "round_completed"]
            record("T11 陈旧证据被回溯窗口正确过滤", len(stale_done) == 0,
                   str([m["type"] for m in msgs]))

            # T13 连接状态查询
            r = await http.get("/status", headers=headers)
            st = r.json()
            record("T13 /status 返回连接状态与统计",
                   st.get("connections", {}).get("burp") == "connected"
                   and st.get("stats", {}).get("endpoints", 0) >= 3
                   and st.get("stats", {}).get("rounds", 0) == 1,
                   json.dumps(st, ensure_ascii=False)[:150])

    # T10 宽松模式：强网络证据 → network_only
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT_RELAX}") as http:
        async with websockets.connect(f"ws://127.0.0.1:{PORT_RELAX}/ws") as ws:
            await asyncio.wait_for(ws.recv(), 5)  # connection_status
            await http.post("/ingest/burp", headers=headers, json={
                "kind": "http", "event_id": "r1", "method": "POST", "host": "api.tuxun.example",
                "path": "/api/game/result", "status": 200,
                "content_type": "application/json",
                "response_body": json.dumps({"answer": {"lat": 48.858370, "lng": 2.294481}}),
                "response_time": iso()})
            msgs = await recv_all(ws)
            done = [m for m in msgs if m.get("type") == "round_completed"]
            ok = len(done) == 1 and done[0].get("confidence") == "network_only"
            record("T10 宽松模式生成 network_only 轮次事件", ok, str(done)[:120])


async def main():
    tmp1 = tempfile.mkdtemp(prefix="tuxun-test-")
    tmp2 = tempfile.mkdtemp(prefix="tuxun-test-")
    try:
        s1 = start_server(PORT, True, tmp1)
        s2 = start_server(PORT_RELAX, False, tmp2)
        await run_tests()
        s1.should_exit = True
        s2.should_exit = True
        time.sleep(0.5)
    finally:
        shutil.rmtree(tmp1, ignore_errors=True)
        shutil.rmtree(tmp2, ignore_errors=True)
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"\n共 {len(RESULTS)} 项，通过 {len(RESULTS) - len(failed)} 项，失败 {len(failed)} 项。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
