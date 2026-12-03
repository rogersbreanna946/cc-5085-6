"""停电演练关卡：可编辑源件、按工序阶段生成停电存档、同一存档重放两条结局。

设计选型（见关卡源件 design_options）：
  A. 按工序阶段生成停电关：断电时刻是源件里的可拖动参数，拖动后重算存档与
     可达结局（本模块 build_blackout_save / regenerate_endings 实现）。
  B. 以夹具短缺驱动分支挑战：两车间共抢最后一个备用夹具，分支由"夹具给谁"
     决定（引擎 spare_fixtures + claim_spare 实现）。
最终采用 A+B 混合：阶段生成负责"存档与可达性"，夹具短缺负责"分支与计分"。
纯标准库实现。
"""
from __future__ import annotations

import json
import os
from copy import deepcopy
from dataclasses import dataclass, field, asdict
from typing import Optional

from .engine import (
    Engine, EngineError, LINE_A, LINE_B, LINES, OPERATIONS, OP_MAP,
    RECOVER_PENDING, RECOVER_READY, READY, SALVAGED, SCRAPPED,
    SCRAP_FULL_LOSS, SCRAP_DOWNGRADE, IRREVERSIBLE_OP,
)

LEVELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "levels")
ASSETS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "assets")


# ---------------------------------------------------------------- 源件模型

@dataclass
class LevelSource:
    """可编辑的关卡源件：作者改这里，再 regenerate 出新的存档与结局。"""
    key: str
    title: str
    description: str
    asset_pack: str
    blackout_tick: int                     # 可拖动的断电时刻
    level_end_tick: int                    # 收账时刻
    spare_fixtures: int
    material: dict
    economics: dict
    orders: list
    prefab: list                           # 停电前的在制批次定义
    ready_batches: list                    # 停电时已就绪待投产的批次
    timed_script: list = field(default_factory=list)      # 可编辑时序脚本
    endings: dict = field(default_factory=dict)           # regenerate 后填充
    design_options: dict = field(default_factory=dict)
    blackout_snapshot: Optional[dict] = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "LevelSource":
        return cls(**data)


def load_level_source(key: str, directory: str = LEVELS_DIR) -> LevelSource:
    path = os.path.join(directory, f"{key}.json")
    with open(path, encoding="utf-8") as fh:
        return LevelSource.from_dict(json.load(fh))


def _json_safe(obj):
    """引擎存档里的 set 等非 JSON 类型转换为可序列化形式。"""
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, set):
        return sorted(obj)
    return obj


def save_level_source(source: LevelSource, directory: str = LEVELS_DIR) -> str:
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{source.key}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(_json_safe(source.to_dict()), fh, ensure_ascii=False, indent=2)
    return path


def load_asset_pack(pack_id: str, directory: str = ASSETS_DIR) -> dict:
    path = os.path.join(directory, f"{pack_id}.json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------- 引擎配置

def _configure(engine: Engine, source: LevelSource) -> None:
    eco = source.economics
    engine.material_cost = float(eco.get("material_cost", 100.0))
    engine.reclaim_rate = float(eco.get("reclaim_rate", 0.6))
    engine.downgrade_rate = float(eco.get("downgrade_rate", 0.4))
    engine.full_loss_rate = float(eco.get("full_loss_rate", 0.0))
    engine.spare_fee = float(eco.get("spare_fee", 0.0))
    engine.order_penalty_rate = float(eco.get("order_penalty_rate", 0.5))


def _new_engine(source: LevelSource, asset_pack: Optional[str] = None) -> Engine:
    engine = Engine(
        material_stock={ln: source.material.get(ln, 12) for ln in LINES},
        spare_fixtures=source.spare_fixtures,
        asset_pack=asset_pack or source.asset_pack,
    )
    _configure(engine, source)
    return engine


# ---------------------------------------------------------------- 存档生成

def build_blackout_save(source: LevelSource,
                        asset_pack: Optional[str] = None) -> Engine:
    """按工序阶段把时序脚本推进到断电时刻，切电后返回含停电存档的引擎。"""
    engine = _new_engine(source, asset_pack)
    for order in source.orders:
        engine.execute({"type": "add_order", **order})
    for spec in source.prefab:
        engine.execute({"type": "start_batch", "line": spec["line"],
                        "order_id": spec["order_id"],
                        "source_ref": spec.get("source_ref")})
        engine.execute({"type": "post_issuance", "batch_id": spec["batch_id"]})
    for spec in source.ready_batches:
        engine.execute({"type": "start_batch", "line": spec["line"],
                        "order_id": spec["order_id"],
                        "source_ref": spec.get("source_ref")})
        engine.execute({"type": "post_issuance", "batch_id": spec["batch_id"]})

    # 时序脚本是显式动作序列；cut_power 的位置必须与 blackout_tick 对齐
    for action in source.timed_script:
        if action["type"] == "cut_power":
            if engine.tick != source.blackout_tick:
                raise EngineError(
                    f"断电时刻不一致：脚本在 t{engine.tick} 切电，"
                    f"源件 blackout_tick=t{source.blackout_tick}")
        engine.execute(dict(action))

    if engine.tick != source.blackout_tick:
        raise EngineError(
            f"时序脚本结束于 t{engine.tick}，未到达断电时刻 t{source.blackout_tick}")
    return engine


def stage_summary(engine: Engine) -> dict:
    """读出停电瞬间每个批次所处的工序阶段（釉料是否已跨过不可逆工序）。"""
    rows = []
    for bid, batch in engine.batches.items():
        op = OP_MAP[OPERATIONS[batch.op_index][0]] if batch.op_index < len(OPERATIONS) else None
        rows.append({
            "batch_id": bid,
            "line": batch.line,
            "state": batch.state,
            "op": op["name"] if op else "-",
            "progress": batch.progress,
            "checkpoint": batch.last_checkpoint,
            "irreversible": batch.irreversible,
            "fixture_id": batch.fixture_id or "-",
        })
    return {"tick": engine.tick, "grid": dict(engine.grid), "batches": rows,
            "spare": engine.spare_table()}


# ---------------------------------------------------------------- 结局重放

def replay_ending(source: LevelSource, ending_key: str,
                  snapshot: Optional[dict] = None,
                  asset_pack: Optional[str] = None) -> Engine:
    """从同一停电存档重放一条结局；snapshot 缺省时现场生成存档。"""
    if snapshot is None:
        snapshot = build_blackout_save(source, asset_pack).to_state()
    ending = source.endings[ending_key]
    engine = _new_engine(source, asset_pack)
    engine.load_state(deepcopy(snapshot))
    for action in ending["script"]:
        engine.execute(dict(action))
    return engine


def regenerate_endings(source: LevelSource,
                       asset_pack: Optional[str] = None) -> dict:
    """作者拖动断电时刻后调用：重建存档，逐条重放结局并判定可达性与得分。"""
    engine = build_blackout_save(source, asset_pack)
    snapshot = engine.to_state()
    source.blackout_snapshot = snapshot
    report = {"blackout_tick": source.blackout_tick,
              "stage_summary": stage_summary(engine), "endings": {}}
    for ending_key, ending in source.endings.items():
        entry: dict = {"title": ending.get("title", ending_key),
                       "reachable": False, "errors": []}
        try:
            played = replay_ending(source, ending_key, snapshot, asset_pack)
            entry["reachable"] = True
            entry["scorecard"] = played.scorecard()
            entry["reconcile_ok"] = played.reconcile()["ok"]
            entry["final_tick"] = played.tick
        except EngineError as exc:
            entry["errors"].append(str(exc))
        report["endings"][ending_key] = entry
    return report


# ---------------------------------------------------------------- 可达性

def reachable_endings(source: LevelSource,
                      asset_pack: Optional[str] = None) -> list[str]:
    report = regenerate_endings(source, asset_pack)
    return [key for key, entry in report["endings"].items() if entry["reachable"]]
