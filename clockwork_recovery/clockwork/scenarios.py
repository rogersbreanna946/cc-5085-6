"""可重复输入的停工复产剧本与逐步回放器。

每个剧本是确定性的动作序列；incident_only=True 的动作只在“事故局”执行，
“正常局”跳过，从而用完全相同的行为再玩一次并定位分岔步骤。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .engine import (
    Engine, EngineError, diff_states, LINE_A, LINE_B, POWERED, DEAD,
    RECOVER_PENDING, RECOVER_READY, IN_PROGRESS,
)


@dataclass
class Scenario:
    key: str
    title: str
    description: str
    script: list[dict]
    checks: list[dict] = field(default_factory=list)
    divergence_hint: Optional[int] = None


class Runner:
    """逐动作回放；同时维护正常局与事故局用于分岔对照。"""

    def __init__(self, script: list[dict]):
        self.script = script
        self.incident = Engine()
        self.baseline = Engine()
        self.cursor = 0
        self.step_log: list[dict] = []
        self.first_divergence: Optional[int] = None

    def run_full(self) -> None:
        while self.cursor < len(self.script):
            self.step()

    def step(self) -> dict:
        if self.cursor >= len(self.script):
            return {"done": True}
        action = self.script[self.cursor]
        idx = self.cursor
        self.cursor += 1
        entry = {"step": idx, "action": action,
                 "incident_only": bool(action.get("incident_only"))}
        try:
            entry["incident_result"] = self.incident.execute(action)
        except EngineError as exc:
            entry["incident_error"] = str(exc)
        if action.get("incident_only"):
            entry["baseline_result"] = {"ok": True, "message": "正常局跳过停电动作"}
        else:
            try:
                entry["baseline_result"] = self.baseline.execute(action)
            except EngineError as exc:
                entry["baseline_error"] = str(exc)
        entry["divergence"] = diff_states(
            self.baseline.comparable_state(), self.incident.comparable_state())
        if entry["divergence"] and self.first_divergence is None:
            self.first_divergence = idx
        self.step_log.append(entry)
        return entry


# ---------------------------------------------------------------- 剧本

def scenario_staggered() -> Scenario:
    script = [
        {"type": "add_order", "order_id": "OA", "product": "航海钟", "qty": 1},
        {"type": "add_order", "order_id": "OB", "product": "天文钟", "qty": 1},
        {"type": "start_batch", "line": LINE_A, "order_id": "OA"},
        {"type": "start_batch", "line": LINE_B, "order_id": "OB"},
        {"type": "post_issuance", "batch_id": "A-001"},
        {"type": "post_issuance", "batch_id": "B-001"},
        {"type": "work", "batch_id": "A-001", "minutes": 5},
        {"type": "work", "batch_id": "B-001", "minutes": 5},
        # 第一次停电：冲压无惯性，进度回退到检查点 3；双线错峰来电（A 先、B 后）
        {"type": "cut_staggered", "a_delay": 2, "b_delay": 4, "incident_only": True},
        {"type": "work", "batch_id": "A-001", "minutes": 2},
        # 此刻 A 按计划来电、B 仍停电：错峰的易错点
        {"type": "precheck", "line": LINE_A, "incident_only": True},
        {"type": "precheck", "line": LINE_B, "incident_only": True},
        {"type": "recover", "batch_id": "A-001", "choice": "continue", "incident_only": True},
        {"type": "recover", "batch_id": "B-001", "choice": "continue",
         "incident_only": True, "expect_error": True},
        {"type": "work", "batch_id": "B-001", "minutes": 2},
        {"type": "precheck", "line": LINE_B, "incident_only": True},
        {"type": "recover", "batch_id": "B-001", "choice": "continue", "incident_only": True},
        {"type": "work", "batch_id": "A-001", "minutes": 3},
        {"type": "work", "batch_id": "B-001", "minutes": 3},
        # 冲压完成，继续铣、车（车铣机床有惯性）
        {"type": "work", "batch_id": "A-001", "minutes": 8},
        {"type": "work", "batch_id": "B-001", "minutes": 8},
        {"type": "work", "batch_id": "A-001", "minutes": 7},
        {"type": "work", "batch_id": "B-001", "minutes": 7},
        # 第二次停电落在夹具释放前：车铣惯性滑行 1 分钟，但检查点仍为 5
        {"type": "cut_power", "line": "ALL", "restore_delay": 0, "incident_only": True},
        {"type": "precheck", "line": LINE_A, "incident_only": True},
        {"type": "precheck", "line": LINE_B, "incident_only": True},
        {"type": "recover", "batch_id": "A-001", "choice": "continue", "incident_only": True},
        {"type": "recover", "batch_id": "B-001", "choice": "continue", "incident_only": True},
        {"type": "work", "batch_id": "A-001", "minutes": 5},
        {"type": "work", "batch_id": "B-001", "minutes": 5},
        # 剩余工序：抛10 装8 校8 = 26 分钟，加上惯性后复检确认 1 拍，共 30 分钟完工
        {"type": "work", "batch_id": "A-001", "minutes": 30},
        {"type": "work", "batch_id": "B-001", "minutes": 30},
        {"type": "deliver", "batch_id": "A-001"},
        {"type": "deliver", "batch_id": "B-001"},
    ]
    checks = [
        # 步骤 8 之后：双线停电，夹具仍被 RECOVER_PENDING 批次占用
        {"after_step": 8, "grid": {LINE_A: DEAD, LINE_B: DEAD},
         "fixture_table": {"A|F1": "A-001", "A|F2": None, "A|F3": None, "A|F4": None,
                           "B|F1": "B-001", "B|F2": None, "B|F3": None, "B|F4": None},
         "batch": {"A-001": {"state": RECOVER_PENDING, "progress": 3, "last_checkpoint": 3,
                             "restart_remaining": 3}}},
        # 步骤 13 复产：A 已来电完成复产，B 仍停电（错峰的易错点，复产被拒）
        {"after_step": 13, "grid": {LINE_A: POWERED, LINE_B: DEAD},
         "batch": {"A-001": {"state": IN_PROGRESS, "restart_remaining": 3},
                   "B-001": {"state": RECOVER_PENDING}},
         "last_action_errored": True},
        # 步骤 23 第二次停电（车铣惯性）：进度 8、检查点 5、剩余从检查点起算 5
        {"after_step": 23,
         "batch": {"A-001": {"state": RECOVER_PENDING, "progress": 8, "last_checkpoint": 5,
                             "coast_minutes": 1, "restart_remaining": 5,
                             "effective_minutes": 19}}},
        # 最终：两批交货，夹具全部归还
        {"after_step": 33, "reconcile_ok": True,
         "fixture_table": {f"{ln}|F{i}": None for ln in (LINE_A, LINE_B)
                           for i in range(1, 5)},
         "delivered": ["A-001", "B-001"]},
    ]
    return Scenario(
        "staggered", "两条线错峰来电",
        "双线各开一批，两次停电：先在冲压（无惯性）错峰恢复，再在车铣（有惯性）中断，"
        "验证惯性滑行、检查点回退与从有效检查点起算的复工工时。",
        script, checks)


def scenario_return_material() -> Scenario:
    script = [
        {"type": "add_order", "order_id": "OC", "product": "闹钟", "qty": 2},
        {"type": "start_batch", "line": LINE_A, "order_id": "OC"},
        {"type": "post_issuance", "batch_id": "A-001"},
        # 只走 2 分钟，未到检查点 3
        {"type": "work", "batch_id": "A-001", "minutes": 2},
        {"type": "cut_power", "line": LINE_A},
        {"type": "precheck", "line": LINE_A},
        # 停电点位于扣料后、产出前：来电核验后允许退回物料
        {"type": "restore_power", "line": LINE_A},
        {"type": "recover", "batch_id": "A-001", "choice": "return"},
        # 第二批：跨过第一道工序后再停电，退回必须被拒绝，只能继续
        {"type": "start_batch", "line": LINE_A, "order_id": "OC"},
        {"type": "post_issuance", "batch_id": "A-002"},
        {"type": "work", "batch_id": "A-002", "minutes": 6},
        {"type": "work", "batch_id": "A-002", "minutes": 2},
        {"type": "cut_power", "line": LINE_A},
        {"type": "precheck", "line": LINE_A},
        {"type": "restore_power", "line": LINE_A},
        {"type": "recover", "batch_id": "A-002", "choice": "return", "expect_error": True},
        {"type": "recover", "batch_id": "A-002", "choice": "continue"},
    ]
    checks = [
        {"after_step": 4,
         "batch": {"A-001": {"state": RECOVER_PENDING, "progress": 0, "last_checkpoint": 0,
                             "fixture_id": "F1", "tool_id": "T1"}},
         "fixture_table": {"A|F1": "A-001", "A|F2": None, "A|F3": None, "A|F4": None}},
        {"after_step": 7,
         "batch": {"A-001": {"state": "MATERIAL_RETURNED", "fixture_id": None}},
         "fixture_table": {"A|F1": None, "A|F2": None, "A|F3": None, "A|F4": None},
         "stock": {LINE_A: 12}, "ledger_kinds": {"RETURN": 1}},
        {"after_step": 15, "last_action_errored": True},
        {"after_step": 16,
         "batch": {"A-002": {"state": IN_PROGRESS, "op_index": 1, "restart_remaining": 8}},
         "reconcile_ok": True},
    ]
    return Scenario(
        "return", "继续加工与退回物料",
        "停电点在扣料后、产出前：未过检查点的第一批可退回物料并释放夹具；"
        "已有工序产出的第二批禁止退回，只能继续加工。",
        script, checks)


def scenario_savepoints() -> Scenario:
    script = [
        {"type": "add_order", "order_id": "OD", "product": "座钟", "qty": 1},
        {"type": "start_batch", "line": LINE_A, "order_id": "OD"},
        {"type": "save", "name": "before_post"},          # 记账前存点
        {"type": "post_issuance", "batch_id": "A-001"},
        {"type": "save", "name": "after_post"},           # 记账后存点
        {"type": "work", "batch_id": "A-001", "minutes": 4},
        {"type": "cut_power", "line": LINE_A},
        {"type": "restore_savepoint", "name": "before_post"},
        {"type": "post_issuance", "batch_id": "A-001"},
        {"type": "work", "batch_id": "A-001", "minutes": 10},
        {"type": "save", "name": "midway"},
        {"type": "restore_savepoint", "name": "after_post"},   # 回到记账后存点
        {"type": "work", "batch_id": "A-001", "minutes": 50},
        {"type": "deliver", "batch_id": "A-001"},
    ]
    checks = [
        {"after_step": 2, "batch": {"A-001": {"state": "RESERVED", "ledger_posted": False}},
         "ledger_len": 0, "stock": {LINE_A: 11}},
        {"after_step": 4, "ledger_len": 1,
         "batch": {"A-001": {"state": "READY", "ledger_posted": True}}},
        # 回滚到记账前：账本清空、批次回到 RESERVED、批次号仍唯一保留
        {"after_step": 7, "ledger_len": 0,
         "batch": {"A-001": {"state": "RESERVED", "ledger_posted": False}}},
        # 回滚到记账后：账本恢复一条出库
        {"after_step": 11, "ledger_len": 1,
         "batch": {"A-001": {"state": "READY"}}},
        {"after_step": 13, "reconcile_ok": True, "delivered": ["A-001"],
         "ledger_kinds": {"ISSUE": 1, "DELIVER": 1}},
    ]
    return Scenario(
        "savepoints", "记账前后两个存点",
        "分别在记账前、记账后建立存点，中断后从两个存点分别推进至交货，"
        "核对账本、物料与批次号唯一性。",
        script, checks)


def scenario_fixture_release() -> Scenario:
    script = [
        {"type": "add_order", "order_id": "OE", "product": "台钟", "qty": 3},
        {"type": "start_batch", "line": LINE_A, "order_id": "OE"},
        {"type": "start_batch", "line": LINE_A, "order_id": "OE"},
        {"type": "post_issuance", "batch_id": "A-001"},
        {"type": "post_issuance", "batch_id": "A-002"},
        # A-001 做完冲压：夹具已释放；A-002 仍在冲压中：夹具占用
        {"type": "work", "batch_id": "A-001", "minutes": 6},
        {"type": "work", "batch_id": "A-002", "minutes": 4},
        # 一次中断，分别落在夹具释放之后（A-001）与释放之前（A-002）
        {"type": "cut_power", "line": LINE_A},
        {"type": "precheck", "line": LINE_A},
        {"type": "restore_power", "line": LINE_A},
        {"type": "recover", "batch_id": "A-001", "choice": "continue"},
        {"type": "recover", "batch_id": "A-002", "choice": "continue"},
        # A-001 复产，证明空闲夹具可被再次领用
        {"type": "work", "batch_id": "A-001", "minutes": 2},
        {"type": "start_batch", "line": LINE_A, "order_id": "OE"},
        {"type": "post_issuance", "batch_id": "A-003"},
        {"type": "work", "batch_id": "A-003", "minutes": 1},
    ]
    checks = [
        # 停电瞬间：A-001 已完工释放 F2，A-002 仍占用开工时领取的 F1
        {"after_step": 7,
         "batch": {"A-001": {"state": RECOVER_READY, "fixture_id": None},
                   "A-002": {"state": RECOVER_PENDING, "fixture_id": "F1",
                             "last_checkpoint": 3}}},
        {"after_step": 9, "precheck_ok": True},
        # 复产后 A-001 重新领回 F2；新批次 A-003 领到下一空闲夹具 F3
        {"after_step": 15,
         "batch": {"A-003": {"state": IN_PROGRESS, "fixture_id": "F3", "tool_id": "T3"}},
         "fixture_table": {"A|F1": "A-002", "A|F2": "A-001", "A|F3": "A-003", "A|F4": None},
         "reconcile_ok": True},
    ]
    return Scenario(
        "fixture", "夹具释放前后各中断一次",
        "同线两批：一批在工序间隙（夹具已释放）停电，一批在加工中（夹具占用）停电，"
        "对照半成品留存与可再次领用的夹具。",
        script, checks)


def scenario_divergence() -> Scenario:
    script = [
        {"type": "add_order", "order_id": "OF", "product": "怀表", "qty": 1},
        {"type": "start_batch", "line": LINE_A, "order_id": "OF"},
        {"type": "post_issuance", "batch_id": "A-001"},
        {"type": "work", "batch_id": "A-001", "minutes": 5},
        {"type": "cut_power", "line": LINE_A, "restore_delay": 0, "incident_only": True},
        {"type": "precheck", "line": LINE_A, "incident_only": True},
        {"type": "recover", "batch_id": "A-001", "choice": "continue", "incident_only": True},
        {"type": "work", "batch_id": "A-001", "minutes": 51},
        {"type": "deliver", "batch_id": "A-001"},
    ]
    checks = [
        # 分岔从停电动作（步骤 4）开始
        {"after_step": 4, "divergence_started": True},
        {"after_step": 8,
         "batch": {"A-001": {"state": "DELIVERED"}},
         "delivered": ["A-001"], "reconcile_ok": True},
    ]
    return Scenario(
        "divergence", "相同行为再玩一次，标出分岔",
        "正常局跳过全部停电动作，事故局完整执行；两局用相同输入推进，"
        "画面标出局面从哪一步开始分岔，最终两局都交货、夹具表重新收敛一致。",
        script, checks, divergence_hint=4)


SCENARIOS = {
    s.key: s for s in (
        scenario_staggered(),
        scenario_return_material(),
        scenario_savepoints(),
        scenario_fixture_release(),
        scenario_divergence(),
    )
}
