"""独立图形入口：用标准库 http.server 打开“交错送电的钟表作坊”。

启动：
    python3 -m clockwork.gui
或：
    python3 run_workshop.py
随后自动打开浏览器；无显示环境时给出本地访问地址。

两种模式：
  sandbox  旧的可重复输入剧本沙盘（事故局/正常局分岔对照）
  drill    停电演练关卡：从停电存档开始，手动分批送电、拆夹具抢救、
           抢备用夹具、报废，并按成品合格数/报废去向/按期交单读真实得分
"""
from __future__ import annotations

import json
import os
import threading
import webbrowser
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

from .scenarios import SCENARIOS, Runner
from .engine import EngineError
from .levels import (
    load_level_source, save_level_source, build_blackout_save,
    regenerate_endings, replay_ending, stage_summary,
    load_asset_pack, ASSETS_DIR, LEVELS_DIR,
)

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


class DrillSession:
    """停电演练会话：从关卡源件的停电存档开始，接受玩家直接操作。"""

    def __init__(self):
        self.level_key = "blackout_drill"
        self.asset_pack_id = "original"
        self.source = None
        self.engine = None
        self.snapshot = None
        self.before_table = None          # 操作前夹具表（用于前后差别）
        self.action_log: list[dict] = []

    def load(self, level_key: str, asset_pack_id: Optional[str] = None) -> None:
        self.level_key = level_key
        if asset_pack_id:
            self.asset_pack_id = asset_pack_id
        self.source = load_level_source(level_key)
        self.engine = build_blackout_save(self.source, self.asset_pack_id)
        self.snapshot = self.engine.to_state()
        self.before_table = self._fixture_snapshot()
        self.action_log = []

    @staticmethod
    def _fixture_snapshot_of(engine) -> dict:
        return {f"{r['line']}|{r['resource']}":
                {"status": r["status"], "batch_id": r["batch_id"],
                 "source_ref": r["source_ref"]}
                for r in engine.fixture_table()}

    def _fixture_snapshot(self) -> dict:
        return self._fixture_snapshot_of(self.engine)

    def act(self, action: dict) -> dict:
        before = self._fixture_snapshot()
        result = self.engine.execute(action)
        after = self._fixture_snapshot()
        changed = {k: {"before": before[k], "after": after[k]}
                   for k in after if before.get(k) != after[k]}
        entry = {"action": action, "result": result, "changed": changed,
                 "tick": self.engine.tick}
        self.action_log.append(entry)
        return entry

    def reset_to_snapshot(self) -> None:
        self.engine = build_blackout_save(self.source, self.asset_pack_id)
        self.snapshot = self.engine.to_state()
        self.before_table = self._fixture_snapshot()
        self.action_log = []

    def replay(self, ending_key: str) -> dict:
        engine = replay_ending(self.source, ending_key,
                               deepcopy(self.snapshot), self.asset_pack_id)
        return {"scorecard": engine.scorecard(),
                "reconcile": engine.reconcile(),
                "fixture_table": engine.fixture_table(),
                "work_records": engine.work_records}

    def regenerate(self) -> dict:
        return regenerate_endings(self.source, self.asset_pack_id)

    def save_source(self) -> str:
        self.source.blackout_snapshot = self.snapshot
        return save_level_source(self.source)

    def view(self) -> dict:
        engine = self.engine
        return {
            "mode": "drill",
            "level": {
                "key": self.source.key, "title": self.source.title,
                "description": self.source.description,
                "blackout_tick": self.source.blackout_tick,
                "level_end_tick": self.source.level_end_tick,
                "design_options": self.source.design_options,
                "asset_pack": self.asset_pack_id,
            },
            "tick": engine.tick,
            "grid": engine.grid,
            "batches": engine.batch_rows(),
            "fixture_table": engine.fixture_table(),
            "spare_table": engine.spare_table(),
            "tool_table": engine.tool_table(),
            "fixture_before": self.before_table,
            "fixture_now": self._fixture_snapshot(),
            "work_records": engine.work_records,
            "money_ledger": engine.money_ledger,
            "ledger": engine.ledger,
            "orders": list(engine.orders.values()),
            "stock": engine.material_stock,
            "reconcile": engine.reconcile(),
            "scorecard": engine.scorecard(),
            "stage_summary": stage_summary(engine),
            "action_log": self.action_log[-20:],
            "endings": [
                {"key": k, "title": v.get("title", k),
                 "description": v.get("description", "")}
                for k, v in self.source.endings.items()
            ],
            "log": engine.log[-12:],
        }


DRILL = DrillSession()


def list_asset_packs() -> list[dict]:
    packs = []
    for name in sorted(os.listdir(ASSETS_DIR)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(ASSETS_DIR, name), encoding="utf-8") as fh:
            data = json.load(fh)
        packs.append({"pack_id": data["pack_id"], "title": data["title"],
                      "description": data["description"],
                      "spare": data.get("spare_fixtures", [])})
    return packs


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
            if self.path.startswith("/state?mode=drill") or "mode=drill" in self.path:
                self._send_json(DRILL.view())
            else:
                view = "incident"
                if "view=baseline" in self.path:
                    view = "baseline"
                self._send_json(SESSION.view(view))
        elif self.path == "/scenarios":
            self._send_json([{"key": s.key, "title": s.title,
                              "description": s.description}
                             for s in SCENARIOS.values()])
        elif self.path == "/levels":
            self._send_json([{"key": n[:-5]} for n in sorted(os.listdir(LEVELS_DIR))
                             if n.endswith(".json")])
        elif self.path == "/asset-packs":
            self._send_json(list_asset_packs())
        elif self.path == "/drill/state":
            self._send_json(DRILL.view())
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
            elif self.path == "/drill/load":
                DRILL.load(payload.get("level", "blackout_drill"),
                           payload.get("pack"))
            elif self.path == "/drill/act":
                entry = DRILL.act(payload["action"])
                self._send_json({"ok": True, "entry": entry,
                                 "view": DRILL.view()})
                return
            elif self.path == "/drill/reset":
                DRILL.reset_to_snapshot()
            elif self.path == "/drill/replay":
                self._send_json({"ok": True,
                                 "report": DRILL.replay(payload["ending"])})
                return
            elif self.path == "/drill/regenerate":
                self._send_json({"ok": True, "report": DRILL.regenerate()})
                return
            elif self.path == "/drill/save-source":
                path = DRILL.save_source()
                self._send_json({"ok": True, "path": path})
                return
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
