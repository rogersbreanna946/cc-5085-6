"""独立图形入口：用标准库 http.server 打开“交错送电的钟表作坊”。

启动：
    python3 -m clockwork.gui
或：
    python3 run_workshop.py
随后自动打开浏览器；无显示环境时给出本地访问地址。
"""
from __future__ import annotations

import json
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .scenarios import SCENARIOS, Runner
from .engine import EngineError

HOST, PORT = "127.0.0.1", 8765
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


class WorkshopSession:
    """一个浏览器会话：同时维护事故局与正常局两个引擎。"""

    def __init__(self):
        self.scenario_key = next(iter(SCENARIOS))
        self.runner = Runner(SCENARIOS[self.scenario_key].script)

    def load(self, key: str) -> None:
        self.scenario_key = key
        self.runner = Runner(SCENARIOS[key].script)

    def step(self) -> dict:
        return self.runner.step()

    def run_to(self, target: int) -> list[dict]:
        entries = []
        while self.runner.cursor < target:
            entries.append(self.runner.step())
        return entries

    def view(self, view: str) -> dict:
        engine = self.runner.incident if view == "incident" else self.runner.baseline
        scenario = SCENARIOS[self.scenario_key]
        return {
            "scenario": {
                "key": scenario.key, "title": scenario.title,
                "description": scenario.description,
                "length": len(scenario.script),
            },
            "view": view,
            "cursor": self.runner.cursor,
            "first_divergence": self.runner.first_divergence,
            "tick": engine.tick,
            "grid": engine.grid,
            "scheduled": engine.scheduled,
            "batches": engine.batch_rows(),
            "fixture_table": engine.fixture_table(),
            "tool_table": engine.tool_table(),
            "ledger": engine.ledger,
            "orders": list(engine.orders.values()),
            "stock": engine.material_stock,
            "reconcile": engine.reconcile(),
            "log": engine.log[-12:],
            "script": [
                {"index": i, "action": action,
                 "incident_only": bool(action.get("incident_only"))}
                for i, action in enumerate(scenario.script)
            ],
        }


SESSION = WorkshopSession()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静默默认访问日志
        pass

    def _send_json(self, payload, code=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, name: str, ctype: str):
        path = os.path.join(STATIC_DIR, name)
        if not os.path.isfile(path):
            self.send_error(404)
            return
        with open(path, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send_file("index.html", "text/html; charset=utf-8")
        elif self.path == "/app.js":
            self._send_file("app.js", "application/javascript; charset=utf-8")
        elif self.path == "/styles.css":
            self._send_file("styles.css", "text/css; charset=utf-8")
        elif self.path.startswith("/state"):
            view = "incident"
            if "view=baseline" in self.path:
                view = "baseline"
            self._send_json(SESSION.view(view))
        elif self.path == "/scenarios":
            self._send_json([{"key": s.key, "title": s.title,
                              "description": s.description}
                             for s in SCENARIOS.values()])
        else:
            self.send_error(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send_json({"ok": False, "error": "请求体不是合法 JSON"}, 400)
            return
        try:
            if self.path == "/load":
                if payload.get("key") not in SCENARIOS:
                    raise EngineError("未知剧本")
                SESSION.load(payload["key"])
            elif self.path == "/step":
                if SESSION.runner.cursor >= len(SESSION.runner.script):
                    self._send_json({"ok": False, "error": "剧本已走完",
                                     "done": True})
                    return
                entry = SESSION.step()
                self._send_json({"ok": True, "entry": entry})
                return
            elif self.path == "/run":
                target = int(payload.get("target", len(SESSION.runner.script)))
                entries = SESSION.run_to(target)
                self._send_json({"ok": True, "entries": entries})
                return
            elif self.path == "/reset":
                SESSION.load(SESSION.scenario_key)
            else:
                self._send_json({"ok": False, "error": "未知接口"}, 404)
                return
            self._send_json({"ok": True})
        except EngineError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 409)


def serve(open_browser: bool = True) -> None:
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    url = f"http://{HOST}:{PORT}/"
    print(f"交错送电的钟表作坊已启动：{url}")
    print("按 Ctrl+C 退出。")
    if open_browser and os.environ.get("DISPLAY"):
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出。")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    serve()
