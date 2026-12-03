"""停工复产核心引擎：钟表作坊双产线、检查点、惯性滑行与夹具占用。

纯标准库实现，不依赖任何第三方包。图形入口与回归测试都建立在本引擎之上。
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Optional

# ---------------------------------------------------------------- 常量

LINE_A = "A"
LINE_B = "B"
LINES = (LINE_A, LINE_B)

POWERED = "POWERED"
DEAD = "DEAD"

# 批次状态
RESERVED = "RESERVED"            # 已扣料，记账未完成
READY = "READY"                  # 已记账，等待加工
IN_PROGRESS = "IN_PROGRESS"      # 工序进行中，占用夹具与工具
WAITING_NEXT = "WAITING_NEXT"    # 工序完成已释放资源，等待下一工序
RECOVER_PENDING = "RECOVER_PENDING"    # 停电时正在加工：资源仍占用，待复产决策
RECOVER_READY = "RECOVER_READY"        # 停电时处于工序间隙：无占用，检查点安全
COMPLETED = "COMPLETED"          # 全部工序完成，进入产成品
DELIVERED = "DELIVERED"
MATERIAL_RETURNED = "MATERIAL_RETURNED"  # 退回物料，批次终结

# 工序：键、名称、机床、工时、工序内有效检查点（分钟刻度）
OPERATIONS = (
    ("blanking",  "冲压扣料", "blanking",  6, (3,)),
    ("milling",   "粗铣夹板", "milling",   8, (4,)),
    ("turning",   "车铣齿轮", "turning",  10, (5,)),
    ("polishing", "抛光夹板", "polishing", 10, (5,)),
    ("assembly",  "装配机芯", "assembly",  8, (4,)),
    ("fitting",   "校表装针", "fitting",   8, (4,)),
)
OP_MAP = {key: {"key": key, "name": name, "machine": machine,
                "minutes": minutes, "checkpoints": cps}
          for key, name, machine, minutes, cps in OPERATIONS}

# 带惯量的机床：停电瞬间在制的一分钟原子完成（滑行一分钟），但不越过工序确认
MACHINE_INERTIA = {
    "blanking": False,
    "milling": False,
    "turning": True,
    "polishing": True,
    "assembly": False,
    "fitting": False,
}

FIXTURES_PER_LINE = 4
TOOLS_PER_LINE = 3
DEFAULT_MATERIAL = 12


# ---------------------------------------------------------------- 数据模型

@dataclass
class Batch:
    batch_id: str
    line: str
    order_id: str
    product: str
    state: str = RESERVED
    op_index: int = 0
    progress: int = 0                  # 当前工序已加工分钟
    last_checkpoint: int = 0           # 当前工序最近有效检查点
    completed_minutes: int = 0         # 已完成工序累计工时
    work_minutes_total: int = 0        # 实际走过的全部分钟（含被回滚部分）
    work_since_restart: int = 0        # 最近一次复产后累计工时
    coast_minutes: int = 0             # 惯性滑行保住的分钟数
    fixture_id: Optional[str] = None
    tool_id: Optional[str] = None
    hold_since: Optional[int] = None
    ledger_posted: bool = False
    material_returned: bool = False
    restart_remaining: Optional[int] = None   # 复产时从检查点起算的剩余工时
    trace: list = field(default_factory=list)

    @property
    def op_key(self) -> Optional[str]:
        if self.state in (COMPLETED, DELIVERED, MATERIAL_RETURNED):
            return None
        return OPERATIONS[self.op_index][0]

    @property
    def effective_minutes(self) -> int:
        """从有效检查点累计的工时：已完成工序 + 当前工序最近检查点。"""
        if self.state in (COMPLETED, DELIVERED):
            return self.completed_minutes
        return self.completed_minutes + self.last_checkpoint

    def to_row(self) -> dict:
        op = OP_MAP.get(self.op_key) if self.op_key else None
        return {
            "batch_id": self.batch_id,
            "line": self.line,
            "order_id": self.order_id,
            "product": self.product,
            "state": self.state,
            "op": op["name"] if op else "-",
            "machine": op["machine"] if op else "-",
            "progress": self.progress,
            "checkpoint": self.last_checkpoint,
            "op_minutes": op["minutes"] if op else 0,
            "fixture_id": self.fixture_id or "-",
            "tool_id": self.tool_id or "-",
            "work_since_restart": self.work_since_restart,
            "effective_minutes": self.completed_minutes + self.last_checkpoint,
            "ledger_posted": self.ledger_posted,
        }


class EngineError(RuntimeError):
    pass


# ---------------------------------------------------------------- 引擎

class Engine:
    def __init__(self, material_stock: Optional[dict] = None):
        self.tick = 0
        self.grid = {LINE_A: POWERED, LINE_B: POWERED}
        self.scheduled: list[dict] = []          # 错峰来电计划
        self.batches: dict[str, Batch] = {}
        self.registry_used: set[str] = set()
        self._line_seq = {LINE_A: 0, LINE_B: 0}
        self.fixtures: dict[tuple, Optional[str]] = {
            (ln, f"F{i}"): None
            for ln in LINES for i in range(1, FIXTURES_PER_LINE + 1)
        }
        self.tools: dict[tuple, Optional[str]] = {
            (ln, f"T{i}"): None
            for ln in LINES for i in range(1, TOOLS_PER_LINE + 1)
        }
        stock = material_stock or {ln: DEFAULT_MATERIAL for ln in LINES}
        self.initial_stock = dict(stock)
        self.material_stock = dict(stock)
        self.orders: dict[str, dict] = {}
        self.ledger: list[dict] = []
        self.finished: list[str] = []
        self.delivered: list[str] = []
        self.log: list[str] = []
        self.savepoints: dict[str, dict] = {}
        self.precheck_problems: list[str] = []
        self.last_event: dict = {}

    # ---------------------------------------------------------- 基础工具

    def _note(self, text: str) -> None:
        self.log.append(f"[t{self.tick} {text}]")

    def _new_batch_id(self, line: str) -> str:
        self._line_seq[line] += 1
        bid = f"{line}-{self._line_seq[line]:03d}"
        if bid in self.registry_used:
            raise EngineError(f"批次号冲突: {bid}")
        self.registry_used.add(bid)
        return bid

    def _free_fixture(self, line: str) -> Optional[str]:
        for (ln, fid), owner in self.fixtures.items():
            if ln == line and owner is None:
                return fid
        return None

    def _free_tool(self, line: str) -> Optional[str]:
        for (ln, tid), owner in self.tools.items():
            if ln == line and owner is None:
                return tid
        return None

    def _claim(self, batch: Batch) -> None:
        fid = self._free_fixture(batch.line)
        tid = self._free_tool(batch.line)
        if not fid or not tid:
            raise EngineError(f"{batch.batch_id} 无法领取夹具/工具：产线 {batch.line} 资源不足")
        self.fixtures[(batch.line, fid)] = batch.batch_id
        self.tools[(batch.line, tid)] = batch.batch_id
        batch.fixture_id, batch.tool_id = fid, tid
        batch.hold_since = self.tick
        batch.trace.append(f"t{self.tick}:领取 {fid}+{tid}")

    def _release(self, batch: Batch) -> None:
        if batch.fixture_id:
            self.fixtures[(batch.line, batch.fixture_id)] = None
            batch.trace.append(f"t{self.tick}:释放 {batch.fixture_id}")
            batch.fixture_id = None
        if batch.tool_id:
            self.tools[(batch.line, batch.tool_id)] = None
            batch.trace.append(f"t{self.tick}:释放 {batch.tool_id}")
            batch.tool_id = None
        batch.hold_since = None

    def _post_ledger(self, batch: Batch, kind: str, qty: int, note: str) -> None:
        self.ledger.append({
            "tick": self.tick, "batch_id": batch.batch_id, "line": batch.line,
            "kind": kind, "qty": qty, "note": note,
        })

    # ---------------------------------------------------------- 动作入口

    def execute(self, action: dict) -> dict:
        typ = action.get("type")
        # 加工节拍推进时钟；任何动作开始前先处理已到期的送电计划
        self._apply_scheduled()
        handler = {
            "add_order": self._act_add_order,
            "start_batch": self._act_start_batch,
            "post_issuance": self._act_post_issuance,
            "work": self._act_work,
            "cut_power": self._act_cut_power,
            "cut_staggered": self._act_cut_staggered,
            "restore_power": self._act_restore_power,
            "precheck": self._act_precheck,
            "recover": self._act_recover,
            "deliver": self._act_deliver,
            "save": self._act_save,
            "restore_savepoint": self._act_restore_savepoint,
        }.get(typ)
        if handler is None:
            raise EngineError(f"未知动作: {typ}")
        result = handler(action)
        self.last_event = {"action": action, "result": result}
        return result

    def _act_add_order(self, a: dict) -> dict:
        oid = a["order_id"]
        self.orders[oid] = {"order_id": oid, "product": a["product"],
                            "qty": int(a["qty"]), "delivered": 0}
        self._note(f"新增订单 {oid} x{a['qty']}")
        return {"ok": True, "message": f"订单 {oid} 已建档"}

    def _act_start_batch(self, a: dict) -> dict:
        line = a["line"]
        order = self.orders.get(a["order_id"])
        if not order:
            raise EngineError("订单不存在，无法扣料")
        if self.material_stock[line] <= 0:
            raise EngineError(f"产线 {line} 物料库存不足")
        bid = self._new_batch_id(line)
        batch = Batch(bid, line, order["order_id"], order["product"])
        self.batches[bid] = batch
        self.material_stock[line] -= 1      # 扣料：实物已出库
        self._note(f"{bid} 扣料（记账前），库存 {self.material_stock[line]}")
        return {"ok": True, "batch_id": bid,
                "message": f"{bid} 已扣料，待记账"}

    def _act_post_issuance(self, a: dict) -> dict:
        batch = self.batches[a["batch_id"]]
        if batch.state != RESERVED or batch.ledger_posted:
            raise EngineError(f"{batch.batch_id} 当前状态不可记账")
        batch.ledger_posted = True
        batch.state = READY
        self._post_ledger(batch, "ISSUE", 1, "物料出库")
        self._note(f"{batch.batch_id} 记账完成，进入可加工状态")
        return {"ok": True, "message": "记账完成"}

    def _act_work(self, a: dict) -> dict:
        minutes = int(a.get("minutes", 1))
        messages = []
        for _ in range(minutes):
            self.tick += 1
            self._apply_scheduled()
            messages.append(self._work_one_tick(a["batch_id"]))
        return {"ok": True, "message": " / ".join(m for m in messages if m)}

    def _work_one_tick(self, batch_id: str) -> str:
        batch = self.batches[batch_id]
        if self.grid[batch.line] != POWERED:
            return f"{batch_id} 产线停电，工时不计"
        if batch.state == WAITING_NEXT:
            batch.op_index += 1
            batch.progress, batch.last_checkpoint = 0, 0
            batch.state = IN_PROGRESS
            self._claim(batch)
        elif batch.state == RECOVER_READY:
            batch.state = WAITING_NEXT
            return self._work_one_tick(batch_id)
        elif batch.state == READY:
            batch.state = IN_PROGRESS
            self._claim(batch)
        elif batch.state != IN_PROGRESS:
            return f"{batch_id} 状态 {batch.state}，不可加工"

        op = OP_MAP[OPERATIONS[batch.op_index][0]]
        # 复产后若惯性滑行已把进度带到工序末端，先做一次通电复检确认
        if batch.progress >= op["minutes"]:
            self._finish_op(batch, op, coast_confirm=True)
            return f"{batch_id} 复检确认 {op['name']} 完成"

        batch.progress += 1
        batch.work_minutes_total += 1
        batch.work_since_restart += 1
        if batch.progress in op["checkpoints"]:
            batch.last_checkpoint = batch.progress
        if batch.progress >= op["minutes"]:
            self._finish_op(batch, op)
            return f"{batch_id} 完成 {op['name']}，释放 {batch.fixture_id}"
        return f"{batch_id} {op['name']} 进度 {batch.progress}/{op['minutes']}"

    def _finish_op(self, batch: Batch, op: dict, coast_confirm: bool = False) -> None:
        batch.completed_minutes += op["minutes"]
        batch.progress, batch.last_checkpoint = op["minutes"], op["minutes"]
        self._release(batch)
        if batch.op_index == len(OPERATIONS) - 1:
            batch.state = COMPLETED
            self.finished.append(batch.batch_id)
            self._post_ledger(batch, "FINISH", 1, "产成品入库")
            self._note(f"{batch.batch_id} 完工入产成品库")
        else:
            batch.state = WAITING_NEXT
        batch.trace.append(f"t{self.tick}:{op['name']}完成")

    # ---------------------------------------------------------- 停电/来电

    def _apply_scheduled(self) -> None:
        # 只处理恰好在当前时刻到期的计划，保留后续时刻的错峰安排
        due = [e for e in self.scheduled if e["at_tick"] == self.tick]
        for event in due:
            self.scheduled.remove(event)
            if self.grid[event["line"]] == DEAD:
                self.grid[event["line"]] = POWERED
                self._note(f"产线 {event['line']} 错峰来电")

    def _act_cut_power(self, a: dict) -> dict:
        targets = LINES if a.get("line") == "ALL" else (a["line"],)
        for line in targets:
            if self.grid[line] == DEAD:
                continue
            self.grid[line] = DEAD
            self._on_power_lost(line)
            self._note(f"产线 {line} 切断动力")
            if a.get("restore_delay") is not None:
                self.scheduled.append(
                    {"at_tick": self.tick + int(a["restore_delay"]), "line": line})
                self._note(f"产线 {line} 计划 {a['restore_delay']} 分钟后送电")
        return {"ok": True, "message": "动力已切断"}

    def _act_cut_staggered(self, a: dict) -> dict:
        a_delay, b_delay = int(a["a_delay"]), int(a["b_delay"])
        self.execute({"type": "cut_power", "line": "ALL"})
        self.scheduled = [
            {"at_tick": self.tick + a_delay, "line": LINE_A},
            {"at_tick": self.tick + b_delay, "line": LINE_B},
        ]
        self._note(f"错峰来电计划：A 延后 {a_delay} 分钟，B 延后 {b_delay} 分钟")
        return {"ok": True, "message": f"双线停电，A/{a_delay} B/{b_delay} 错峰恢复"}

    def _act_restore_power(self, a: dict) -> dict:
        line = a["line"]
        self.scheduled = [e for e in self.scheduled if e["line"] != line]
        if self.grid[line] == POWERED:
            return {"ok": True, "message": f"产线 {line} 本就有电"}
        self.grid[line] = POWERED
        self._note(f"产线 {line} 恢复送电")
        return {"ok": True, "message": f"产线 {line} 已来电"}

    def _on_power_lost(self, line: str) -> None:
        for batch in self.batches.values():
            if batch.line != line:
                continue
            if batch.state == IN_PROGRESS:
                op = OP_MAP[OPERATIONS[batch.op_index][0]]
                if MACHINE_INERTIA[op["machine"]] and batch.progress > batch.last_checkpoint:
                    # 惯性：在制的一分钟原子滑行完成，但不越过工序末端
                    before = batch.progress
                    batch.progress = min(batch.progress + 1, op["minutes"])
                    batch.coast_minutes += batch.progress - before
                    if batch.progress in op["checkpoints"]:
                        batch.last_checkpoint = batch.progress
                else:
                    # 无惯性：未达检查点的分钟全部丢弃
                    batch.progress = batch.last_checkpoint
                batch.state = RECOVER_PENDING
                batch.work_since_restart = 0
                batch.restart_remaining = op["minutes"] - batch.last_checkpoint
                batch.trace.append(
                    f"t{self.tick}:停电，停留检查点 {batch.last_checkpoint}/{op['minutes']}")
            elif batch.state == WAITING_NEXT:
                batch.state = RECOVER_READY
                batch.work_since_restart = 0

    # ---------------------------------------------------------- 复产

    def _act_precheck(self, a: dict) -> dict:
        line = a["line"]
        problems: list[str] = []
        if self.grid[line] != POWERED:
            problems.append(f"产线 {line} 尚未来电")
        for batch in self.batches.values():
            if batch.line != line or batch.state not in (RECOVER_PENDING, RECOVER_READY):
                continue
            if batch.state == RECOVER_PENDING:
                if not batch.fixture_id or self.fixtures[(line, batch.fixture_id)] != batch.batch_id:
                    problems.append(f"{batch.batch_id} 夹具占用缺失")
                if not batch.tool_id or self.tools[(line, batch.tool_id)] != batch.batch_id:
                    problems.append(f"{batch.batch_id} 工具占用缺失")
                op = OP_MAP[OPERATIONS[batch.op_index][0]]
                if batch.last_checkpoint not in (0,) + op["checkpoints"] + (op["minutes"],):
                    problems.append(f"{batch.batch_id} 检查点 {batch.last_checkpoint} 无效")
        self.precheck_problems = problems
        ok = not problems
        self._note(f"产线 {line} 复产前核验：{'通过' if ok else '；'.join(problems)}")
        return {"ok": ok, "problems": problems,
                "message": "核验通过" if ok else "；".join(problems)}

    def _act_recover(self, a: dict) -> dict:
        batch = self.batches[a["batch_id"]]
        choice = a["choice"]
        if self.grid[batch.line] != POWERED:
            raise EngineError("未来电，不能复产")
        if choice == "return":
            return self._recover_return(batch)
        if choice != "continue":
            raise EngineError("恢复规则只能是 continue 或 return")
        check = self._act_precheck({"line": batch.line})
        if not check["ok"]:
            raise EngineError("复产核验未通过：" + "；".join(check["problems"]))
        if batch.state == RECOVER_PENDING:
            op = OP_MAP[OPERATIONS[batch.op_index][0]]
            batch.restart_remaining = op["minutes"] - batch.last_checkpoint
            batch.state = IN_PROGRESS
        elif batch.state == RECOVER_READY:
            batch.restart_remaining = 0
            batch.state = WAITING_NEXT
        else:
            raise EngineError(f"{batch.batch_id} 无需复产")
        batch.work_since_restart = 0
        self._note(f"{batch.batch_id} 继续加工，剩余工时从检查点起算 {batch.restart_remaining}")
        return {"ok": True, "restart_remaining": batch.restart_remaining,
                "message": f"继续加工，剩余 {batch.restart_remaining} 分钟"}

    def _recover_return(self, batch: Batch) -> dict:
        # 退回物料仅允许发生在扣料后、任何工序产出前
        if batch.state != RECOVER_PENDING or batch.op_index != 0 \
                or batch.completed_minutes != 0:
            raise EngineError(f"{batch.batch_id} 已有工序产出，只能继续加工")
        self._release(batch)
        self.material_stock[batch.line] += 1
        batch.material_returned = True
        batch.state = MATERIAL_RETURNED
        self._post_ledger(batch, "RETURN", 1, "退回物料")
        self._note(f"{batch.batch_id} 退回物料并释放夹具，库存 {self.material_stock[batch.line]}")
        return {"ok": True, "message": "物料已退回，夹具已释放"}

    def _act_deliver(self, a: dict) -> dict:
        batch = self.batches[a["batch_id"]]
        if batch.state != COMPLETED:
            raise EngineError(f"{batch.batch_id} 未完工，不能交货")
        order = self.orders[batch.order_id]
        if order["delivered"] >= order["qty"]:
            raise EngineError(f"订单 {order['order_id']} 已交足")
        order["delivered"] += 1
        batch.state = DELIVERED
        self.delivered.append(batch.batch_id)
        self._post_ledger(batch, "DELIVER", 1, "交货")
        self._note(f"{batch.batch_id} 交付订单 {batch.order_id}")
        return {"ok": True, "message": "交货完成"}

    # ---------------------------------------------------------- 存点

    def _act_save(self, a: dict) -> dict:
        self.savepoints[a["name"]] = self.to_state()
        self._note(f"存点 {a['name']} 已建立")
        return {"ok": True, "message": f"存点 {a['name']}"}

    def _act_restore_savepoint(self, a: dict) -> dict:
        if a["name"] not in self.savepoints:
            raise EngineError(f"存点 {a['name']} 不存在")
        self.load_state(deepcopy(self.savepoints[a["name"]]))
        self._note(f"回滚到存点 {a['name']}")
        return {"ok": True, "message": f"已恢复存点 {a['name']}"}

    def to_state(self) -> dict:
        data = {k: deepcopy(v) for k, v in self.__dict__.items() if k != "savepoints"}
        data["batches"] = {bid: deepcopy(b.__dict__) for bid, b in self.batches.items()}
        data["fixtures"] = {f"{ln}|{fid}": owner for (ln, fid), owner in self.fixtures.items()}
        data["tools"] = {f"{ln}|{tid}": owner for (ln, tid), owner in self.tools.items()}
        return data

    def load_state(self, data: dict) -> None:
        self.savepoints = dict(self.savepoints)
        for key in ("tick", "grid", "scheduled", "registry_used", "_line_seq",
                    "material_stock", "initial_stock", "orders", "ledger",
                    "finished", "delivered", "log", "precheck_problems", "last_event"):
            setattr(self, key, deepcopy(data[key]))
        self.batches = {bid: Batch(**bdata) for bid, bdata in data["batches"].items()}
        self.fixtures = {tuple(k.split("|", 1)): owner for k, owner in data["fixtures"].items()}
        self.tools = {tuple(k.split("|", 1)): owner for k, owner in data["tools"].items()}

    # ---------------------------------------------------------- 读出表

    def fixture_table(self) -> list[dict]:
        rows = []
        for line in LINES:
            for i in range(1, FIXTURES_PER_LINE + 1):
                fid = f"F{i}"
                owner = self.fixtures[(line, fid)]
                if owner:
                    b = self.batches[owner]
                    op = OP_MAP[OPERATIONS[b.op_index][0]]
                    rows.append({"line": line, "resource": fid, "kind": "夹具",
                                 "status": "占用", "batch_id": owner,
                                 "machine": op["machine"], "op": op["name"],
                                 "since": b.hold_since})
                else:
                    rows.append({"line": line, "resource": fid, "kind": "夹具",
                                 "status": "空闲", "batch_id": "-",
                                 "machine": "-", "op": "-", "since": "-"})
        return rows

    def tool_table(self) -> list[dict]:
        rows = []
        for line in LINES:
            for i in range(1, TOOLS_PER_LINE + 1):
                tid = f"T{i}"
                owner = self.tools[(line, tid)]
                rows.append({"line": line, "resource": tid, "kind": "工具",
                             "status": "占用" if owner else "空闲",
                             "batch_id": owner or "-",
                             "machine": "-", "op": "-",
                             "since": self.batches[owner].hold_since if owner else "-"})
        return rows

    def batch_rows(self) -> list[dict]:
        return [b.to_row() for b in self.batches.values()]

    # ---------------------------------------------------------- 核对

    def reconcile(self) -> dict:
        """逐批核对订单、物料与产成品，并检查物料守恒与批次唯一。"""
        problems = []
        ids = list(self.batches)
        if len(set(ids)) != len(ids):
            problems.append("批次号出现重复")
        for line in LINES:
            outstanding = sum(
                1 for b in self.batches.values()
                if b.line == line and b.state not in (MATERIAL_RETURNED, DELIVERED)
                and not b.material_returned)
            delivered = sum(1 for b in self.batches.values()
                            if b.line == line and b.state == DELIVERED)
            finished_on_hand = sum(1 for b in self.batches.values()
                                   if b.line == line and b.state == COMPLETED)
            # 退回的物料已回到库存，不再单独计数，避免一次扣料记两遍
            lhs = self.initial_stock[line]
            rhs = self.material_stock[line] + outstanding + delivered + finished_on_hand
            if lhs != rhs:
                problems.append(f"产线 {line} 物料不守恒：{lhs} != {rhs}")
        issue = sum(e["qty"] for e in self.ledger if e["kind"] == "ISSUE")
        returned = sum(e["qty"] for e in self.ledger if e["kind"] == "RETURN")
        delivered = sum(e["qty"] for e in self.ledger if e["kind"] == "DELIVER")
        for oid, order in self.orders.items():
            if order["delivered"] > order["qty"]:
                problems.append(f"订单 {oid} 交货超量")
        return {
            "ok": not problems,
            "problems": problems,
            "ledger": {"ISSUE": issue, "RETURN": returned, "DELIVER": delivered},
            "stock": dict(self.material_stock),
            "finished": list(self.finished),
            "delivered": list(self.delivered),
        }

    def comparable_state(self) -> dict:
        """供两次相同玩法对照分岔的精简状态。"""
        return {
            "tick": self.tick,
            "grid": dict(self.grid),
            "batches": {bid: {
                "state": b.state, "op_index": b.op_index,
                "progress": b.progress, "checkpoint": b.last_checkpoint,
                "fixture": b.fixture_id, "tool": b.tool_id,
                "work_since_restart": b.work_since_restart,
            } for bid, b in self.batches.items()},
            "fixtures": {f"{ln}|{fid}": owner for (ln, fid), owner in self.fixtures.items()},
            "stock": dict(self.material_stock),
            "finished": list(self.finished),
            "delivered": list(self.delivered),
            "ledger_len": len(self.ledger),
        }


def diff_states(base: dict, other: dict, path: str = "") -> list[str]:
    """递归对照两份状态，返回分岔路径说明。"""
    diffs: list[str] = []
    if isinstance(base, dict) and isinstance(other, dict):
        for key in sorted(set(base) | set(other)):
            if key not in base:
                diffs.append(f"{path}{key}: 仅存在于对照局")
            elif key not in other:
                diffs.append(f"{path}{key}: 仅存在于当前局")
            else:
                diffs.extend(diff_states(base[key], other[key], f"{path}{key}."))
    elif base != other:
        diffs.append(f"{path.rstrip('.')}: {base!r} != {other!r}")
    return diffs
