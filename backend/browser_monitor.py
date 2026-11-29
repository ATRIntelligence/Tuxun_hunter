"""浏览器页面状态监测模块（可选组件）。

通过 Chrome DevTools Protocol (CDP) 提供的 WebSocket 接口采集通用信号：
  - 页面导航（Page.frameNavigated）
  - 控制台消息（Runtime.consoleAPICalled）
  - 自定义探测表达式（Runtime.evaluate，按配置轮询）

页面状态判定完全由 page_state_rules.json 中的规则驱动；
默认规则为空 = 未校准，此时只上报原始信号，不推断状态。
不假定任何站点 DOM 结构；规则需在真实页面观察后填写。

用法：
  python browser_monitor.py --cdp http://127.0.0.1:9222 \
      --backend http://127.0.0.1:8765/ingest/browser --token <token>
Chrome 需以 --remote-debugging-port=9222 启动。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import websockets

RULES_PATH = Path(__file__).resolve().parent / "page_state_rules.json"

DEFAULT_RULES = {
    "_comment": "按真实页面校准后填写。source: url|console|probe；map: 匹配值→状态",
    "rules": [
        {"source": "url", "pattern": "", "map": {}},
        {"source": "console", "pattern": "", "map": {}},
        {"source": "probe", "expression": "", "interval_ms": 2000, "map": {}}
    ]
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class RuleEngine:
    def __init__(self, rules: list[dict]):
        self.rules = [r for r in rules if r.get("pattern") or r.get("expression")]
        self.state = "PRE_GAME"

    def evaluate(self, source: str, value: str) -> str | None:
        for rule in self.rules:
            if rule.get("source") != source:
                continue
            pattern = rule.get("pattern") or ""
            if source == "probe":
                mapped = rule.get("map", {}).get(str(value).strip())
                if mapped and mapped != self.state:
                    self.state = mapped
                    return mapped
                continue
            try:
                if pattern and re.search(pattern, value or ""):
                    for key, mapped in rule.get("map", {}).items():
                        if re.search(key, value or ""):
                            if mapped != self.state:
                                self.state = mapped
                                return mapped
                    first = next(iter(rule.get("map", {}).values()), None)
                    if first and first != self.state:
                        self.state = first
                        return first
            except re.error:
                continue
        return None


class BrowserMonitor:
    def __init__(self, cdp_url: str, backend_url: str, token: str, rules: list[dict]):
        self.cdp_url = cdp_url.rstrip("/")
        self.backend_url = backend_url
        self.token = token
        self.engine = RuleEngine(rules)
        self._probe_rules = [r for r in rules if r.get("source") == "probe" and r.get("expression")]

    # ---------- 事件上报 ----------
    def post(self, kind: str, **fields):
        payload = {"kind": kind, "timestamp": now_iso(), **fields}
        req = urllib.request.Request(
            self.backend_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Token": self.token},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status
        except Exception as exc:  # 上报失败不中断监测
            print(f"[monitor] post failed: {exc}", file=sys.stderr)
            return None

    def report_state(self, state: str, source: str, detail: str):
        self.post("page_state", state=state, source=source, detail=detail)

    # ---------- CDP ----------
    def _http_json(self, path: str):
        with urllib.request.urlopen(self.cdp_url + path, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    async def run(self):
        version = self._http_json("/json/version")
        ws_url = version["webSocketDebuggerUrl"]
        targets = [t for t in self._http_json("/json/list") if t.get("type") == "page"]
        if not targets:
            print("[monitor] 未找到 page 目标，请先用调试端口打开目标页面", file=sys.stderr)
            return
        async with websockets.connect(ws_url, max_size=8 * 1024 * 1024) as ws:
            msg_id = 0
            async def send(method, params=None, session_id=None):
                nonlocal msg_id
                msg_id += 1
                payload = {"id": msg_id, "method": method, "params": params or {}}
                if session_id:
                    payload["sessionId"] = session_id
                await ws.send(json.dumps(payload))
                return msg_id

            # 简化：附加到第一个 page 目标（多标签页场景按需扩展）
            session = targets[0].get("webSocketDebuggerUrl")
            sid = None
            if not session:
                # 新版 Chrome 需通过 Target.attachToTarget 获取 sessionId
                await send("Target.attachToTarget",
                           {"targetId": targets[0]["id"], "flatten": True})
            await send("Runtime.enable", session_id=sid)
            await send("Page.enable", session_id=sid)

            if not self.engine.rules:
                self.post("monitor_status", status="uncalibrated",
                          detail="page_state_rules.json 未配置规则，仅采集原始信号")

            probe_tasks = [
                asyncio.create_task(self._probe_loop(ws, send, rule))
                for rule in self._probe_rules
            ]
            try:
                async for raw in ws:
                    msg = json.loads(raw)
                    method = msg.get("method", "")
                    params = msg.get("params", {})
                    if method == "Page.frameNavigated":
                        url = params.get("frame", {}).get("url", "")
                        self.post("signal", source="url", value=url)
                        state = self.engine.evaluate("url", url)
                        if state:
                            self.report_state(state, "url", url)
                    elif method == "Runtime.consoleAPICalled":
                        texts = " ".join(str(a.get("value", a.get("description", "")))
                                         for a in params.get("args", []))
                        self.post("signal", source="console", value=texts[:500])
                        state = self.engine.evaluate("console", texts)
                        if state:
                            self.report_state(state, "console", texts[:200])
            finally:
                for t in probe_tasks:
                    t.cancel()

    async def _probe_loop(self, ws, send, rule):
        interval = max(0.5, (rule.get("interval_ms") or 2000) / 1000)
        while True:
            await asyncio.sleep(interval)
            try:
                await send("Runtime.evaluate",
                           {"expression": rule["expression"], "returnByValue": True})
                # 简化处理：探测结果经 evaluate 回包（id 匹配）；此处等待下一轮统一处理
            except Exception:
                continue


def main():
    parser = argparse.ArgumentParser(description="Tuxun 页面状态监测（CDP）")
    parser.add_argument("--cdp", default="http://127.0.0.1:9222")
    parser.add_argument("--backend", default="http://127.0.0.1:8765/ingest/browser")
    parser.add_argument("--token", required=True)
    parser.add_argument("--rules", default=str(RULES_PATH))
    args = parser.parse_args()

    rules_path = Path(args.rules)
    if not rules_path.exists():
        rules_path.write_text(json.dumps(DEFAULT_RULES, indent=2, ensure_ascii=False),
                              encoding="utf-8")
        print(f"[monitor] 已生成规则模板：{rules_path}（需校准后填写）")
    rules = json.loads(rules_path.read_text(encoding="utf-8")).get("rules", [])

    monitor = BrowserMonitor(args.cdp, args.backend, args.token, rules)
    asyncio.run(monitor.run())


if __name__ == "__main__":
    main()
