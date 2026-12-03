"""停电演练关卡回归测试。

覆盖：
  1. 停电存档的两份半成品外观/库存相同、工序阶段不同（釉料烧结位）
  2. 供电恢复前拆夹具抢救：未跨不可逆可救、跨不可逆被拒
  3. 两车间共抢最后一个备用夹具：先到先得、第二车间被拒、完工释放
  4. 两条结局由同一存档重放，报废去向/合格数/按期交单/净额均不同
  5. 作者拖动断电时刻后重新生成可达结局
  6. 素材包变体的源件号能被夹具占用表追到
  7. 旧样例“两条线错峰来电”与“恢复计时从有效检查点开始”复测
运行：python3 -m unittest discover -s tests -v
"""
import os
import sys
import unittest
from copy import deepcopy

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clockwork.engine import (  # noqa: E402
    Engine, EngineError, LINE_A, LINE_B, RECOVER_PENDING,
    SCRAPPED, SALVAGED, DELIVERED, COMPLETED,
)
from clockwork.levels import (  # noqa: E402
    load_level_source, build_blackout_save, regenerate_endings,
    replay_ending, stage_summary, load_asset_pack,
)
from clockwork.checks import _fixture_map, _full_fixture_map  # noqa: E402
from clockwork.scenarios import SCENARIOS, Runner  # noqa: E402


def _load():
    return load_level_source("blackout_drill")


class BlackoutSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.source = _load()
        self.engine = build_blackout_save(self.source)

    def test_snapshot_sits_at_configured_blackout_tick(self):
        self.assertEqual(self.engine.tick, self.source.blackout_tick)
        self.assertEqual(set(self.engine.grid.values()), {"DEAD"})

    def test_two_wip_batches_look_alike_but_differ_by_irreversible_stage(self):
        a = self.engine.batches["A-001"]
        b = self.engine.batches["B-001"]
        # 外观与库存相同：都是在制、都持有 F1、都还没进产成品库
        self.assertEqual(a.state, RECOVER_PENDING)
        self.assertEqual(b.state, RECOVER_PENDING)
        self.assertTrue(a.fixture_id and b.fixture_id)
        self.assertEqual(self.engine.finished, [])
        # 工序阶段不同：A 釉料未烧结可抢救，B 已跨不可逆工序
        self.assertFalse(a.irreversible)
        self.assertTrue(b.irreversible)
        summary = stage_summary(self.engine)
        flags = {row["batch_id"]: row["irreversible"] for row in summary["batches"]}
        self.assertEqual(flags, {"A-001": False, "B-001": True,
                                 "A-002": False, "B-002": False})

    def test_single_shared_spare_fixture_starts_free(self):
        spare = self.engine.spare_table()
        self.assertEqual(len(spare), 1)
        self.assertEqual(spare[0]["status"], "空闲")
        self.assertEqual(spare[0]["source_ref"], "original#spare1")


class SalvageAndScrapTest(unittest.TestCase):
    def setUp(self):
        self.engine = build_blackout_save(_load())
        self.engine.execute({"type": "restore_power", "line": LINE_A})
        self.engine.execute({"type": "restore_power", "line": LINE_B})

    def test_salvage_allowed_before_irreversible_and_releases_fixture(self):
        before = _fixture_map(self.engine)["A|F1"]
        self.assertEqual(before, "A-001")
        result = self.engine.execute({"type": "salvage", "batch_id": "A-001"})
        self.assertGreater(result["recovered_amount"], 0)
        a = self.engine.batches["A-001"]
        self.assertEqual(a.state, SALVAGED)
        self.assertIsNone(a.fixture_id)
        self.assertIsNone(_fixture_map(self.engine)["A|F1"])

    def test_salvage_blocked_after_irreversible_only_scrap_allowed(self):
        with self.assertRaisesRegex(EngineError, "不可逆"):
            self.engine.execute({"type": "salvage", "batch_id": "B-001"})
        result = self.engine.execute(
            {"type": "scrap", "batch_id": "B-001", "destination": "FULL_LOSS"})
        self.assertEqual(result["destination"], "FULL_LOSS")
        b = self.engine.batches["B-001"]
        self.assertEqual(b.state, SCRAPPED)
        self.assertEqual(b.scrap_destination, "FULL_LOSS")

    def test_downgrade_blocked_for_irreversible_batch(self):
        with self.assertRaisesRegex(EngineError, "不能降级"):
            self.engine.execute(
                {"type": "scrap", "batch_id": "B-001", "destination": "DOWNGRADE"})

    def test_rework_restarts_from_current_operation_start(self):
        self.engine.execute({"type": "salvage", "batch_id": "A-001"})
        self.engine.execute({"type": "claim_spare", "batch_id": "A-001"})
        result = self.engine.execute({"type": "rework", "batch_id": "A-001"})
        # A-001 停在抛光（10 分钟工序），重做从该工序起点算 10 分钟
        self.assertEqual(result["restart_remaining"], 10)
        self.assertEqual(self.engine.batches["A-001"].progress, 0)


class SharedSpareContentionTest(unittest.TestCase):
    def setUp(self):
        self.engine = build_blackout_save(_load())
        self.engine.execute({"type": "restore_power", "line": LINE_A})
        self.engine.execute({"type": "restore_power", "line": LINE_B})

    def test_two_workshops_contend_for_one_spare(self):
        self.engine.execute({"type": "claim_spare", "batch_id": "A-002"})
        self.assertEqual(self.engine.spare_table()[0]["batch_id"], "A-002")
        with self.assertRaisesRegex(EngineError, "备用夹具池已空"):
            self.engine.execute({"type": "claim_spare", "batch_id": "B-002"})

    def test_spare_released_after_batch_completes_and_reusable(self):
        self.engine.execute({"type": "claim_spare", "batch_id": "A-002"})
        self.engine.execute({"type": "work", "batch_id": "A-002", "minutes": 50})
        self.assertEqual(self.engine.batches["A-002"].state, COMPLETED)
        self.assertEqual(self.engine.spare_table()[0]["status"], "空闲")
        # 释放后另一车间可领用
        self.engine.execute({"type": "claim_spare", "batch_id": "B-002"})
        self.assertEqual(self.engine.spare_table()[0]["batch_id"], "B-002")

    def test_work_records_explain_every_fixture_table_change(self):
        self.engine.execute({"type": "salvage", "batch_id": "A-001"})
        self.engine.execute({"type": "claim_spare", "batch_id": "A-002"})
        events = {(r["batch_id"], r["event"], r["fixture_id"])
                  for r in self.engine.work_records}
        self.assertIn(("A-001", "释放夹具", "F1"), events)
        self.assertIn(("A-002", "领用备用夹具", "SP1"), events)


class TwoEndingsReplayTest(unittest.TestCase):
    def setUp(self):
        self.source = _load()
        self.snapshot = build_blackout_save(self.source).to_state()

    def _play(self, key):
        return replay_ending(self.source, key, deepcopy(self.snapshot))

    def test_both_endings_reachable_from_same_snapshot(self):
        report = regenerate_endings(self.source)
        self.assertEqual(
            set(k for k, v in report["endings"].items() if v["reachable"]),
            {"protect_inventory", "protect_delivery"})

    def test_protect_inventory_saves_gears_and_loses_cases(self):
        engine = self._play("protect_inventory")
        sc = engine.scorecard()
        self.assertEqual(sc["qualified_count"], 2)
        self.assertEqual(sc["on_time_count"], 2)
        self.assertEqual(sc["scrap_destinations"],
                         {"FULL_LOSS": 1, "DOWNGRADE": 1})
        # 齿轮订单按期交足；表壳订单颗粒无收
        orders = {o["order_id"]: o for o in sc["orders"]}
        self.assertEqual(orders["OA"]["status"], "按期交单")
        self.assertEqual(orders["OB"]["delivered"], 0)
        self.assertTrue(engine.reconcile()["ok"])

    def test_protect_delivery_saves_cases_and_sacrifices_gear_batch(self):
        engine = self._play("protect_delivery")
        sc = engine.scorecard()
        self.assertEqual(sc["qualified_count"], 3)
        self.assertEqual(sc["on_time_count"], 2)
        self.assertEqual(sc["scrap_destinations"],
                         {"FULL_LOSS": 0, "DOWNGRADE": 1})
        orders = {o["order_id"]: o for o in sc["orders"]}
        self.assertEqual(orders["OB"]["status"], "按期交单")
        self.assertEqual(orders["OA"]["delivered"], 1)
        self.assertTrue(engine.reconcile()["ok"])

    def test_two_endings_produce_different_real_business_results(self):
        inv = self._play("protect_inventory").scorecard()
        delivery = self._play("protect_delivery").scorecard()
        self.assertNotEqual(inv["net_result"], delivery["net_result"])
        self.assertNotEqual(inv["qualified_count"], delivery["qualified_count"])
        self.assertNotEqual(inv["scrap_destinations"],
                            delivery["scrap_destinations"])
        # 保交期的合格数与收入都更高，但要牺牲一批齿轮
        self.assertGreater(delivery["qualified_count"], inv["qualified_count"])
        self.assertGreater(delivery["net_result"], inv["net_result"])

    def test_delivered_batches_are_marked_on_time_against_deadline(self):
        engine = self._play("protect_delivery")
        for bid in ("B-001", "B-002"):
            self.assertEqual(engine.batches[bid].state, DELIVERED)


class DragBlackoutTickTest(unittest.TestCase):
    def test_moving_blackout_earlier_regenerates_reachability(self):
        source = _load()
        early = deepcopy(source)
        early.blackout_tick = 58
        # 断电提前：两批次都还在抛光（未跨不可逆），结局乙的“B 装配复工”脚本失效
        early.timed_script = [
            {"type": "work", "batch_id": "A-001", "minutes": 6},
            {"type": "work", "batch_id": "B-001", "minutes": 6},
            {"type": "work", "batch_id": "A-001", "minutes": 8},
            {"type": "work", "batch_id": "B-001", "minutes": 8},
            {"type": "work", "batch_id": "A-001", "minutes": 10},
            {"type": "work", "batch_id": "B-001", "minutes": 10},
            {"type": "work", "batch_id": "A-001", "minutes": 5},
            {"type": "work", "batch_id": "B-001", "minutes": 5},
            {"type": "cut_power", "line": "ALL"},
        ]
        report = regenerate_endings(early)
        self.assertTrue(report["endings"]["protect_inventory"]["reachable"])
        self.assertFalse(report["endings"]["protect_delivery"]["reachable"])
        self.assertTrue(report["endings"]["protect_delivery"]["errors"])

    def test_blackout_tick_mismatch_with_script_raises(self):
        source = _load()
        source.blackout_tick = 999
        with self.assertRaises(EngineError):
            build_blackout_save(source)


class AssetPackTraceTest(unittest.TestCase):
    def test_pack_files_present_and_variant_replaces_only_spare(self):
        original = load_asset_pack("original")
        variant = load_asset_pack("variant_steel")
        self.assertEqual(original["spare_fixtures"][0]["source_ref"],
                         "original#spare1")
        self.assertEqual(variant["spare_fixtures"][0]["source_ref"],
                         "variant_steel#spare1")
        # 常驻夹具源件号保持原作不变
        self.assertEqual(variant["fixtures"][0]["source_ref"],
                         original["fixtures"][0]["source_ref"])

    def test_fixture_table_traces_variant_source(self):
        engine = build_blackout_save(_load(), asset_pack="variant_steel")
        spare = engine.spare_table()[0]
        self.assertEqual(spare["source_ref"], "variant_steel#spare1")
        full = _full_fixture_map(engine)
        self.assertIn("SPARE|SP1", full)

    def test_variant_pack_keeps_endings_reachable_with_same_scores(self):
        source = _load()
        base = regenerate_endings(source)["endings"]
        variant = regenerate_endings(source, "variant_steel")["endings"]
        for key in ("protect_inventory", "protect_delivery"):
            self.assertTrue(variant[key]["reachable"])
            self.assertEqual(variant[key]["scorecard"]["net_result"],
                             base[key]["scorecard"]["net_result"])


class AcceptanceScoreAndLedgerTest(unittest.TestCase):
    """验收从成品合格数、报废去向、按期交单读取真实得分；逐批账目可追溯。"""

    def test_scorecard_reads_from_real_engine_records_only(self):
        source = _load()
        engine = replay_ending(source, "protect_delivery",
                               build_blackout_save(source).to_state())
        sc = engine.scorecard()
        # 得分全部来自引擎账本/批次状态，而非脚本声明
        self.assertEqual(set(sc["qualified_batches"]),
                         {"B-001", "B-002", "A-001"})
        self.assertEqual(set(sc["on_time_batches"]), {"B-001", "B-002"})
        # 金额账目可逐批解释
        money_kinds = {e["kind"] for e in engine.money_ledger}
        self.assertIn("DELIVER", money_kinds)
        self.assertIn("SCRAP", money_kinds)
        self.assertIn("ISSUE", money_kinds)
        # 净额 = 收入 + 回收 - 物料成本 - 罚没
        expect_net = round(sc["revenue"] + sc["recovery_total"]
                           - sc["material_cost"] - sc["penalty_total"], 2)
        self.assertEqual(sc["net_result"], expect_net)

    def test_batch_ledger_explains_fixture_occupancy_timeline(self):
        source = _load()
        engine = build_blackout_save(source)
        engine.execute({"type": "restore_power", "line": LINE_A})
        engine.execute({"type": "restore_power", "line": LINE_B})
        engine.execute({"type": "salvage", "batch_id": "A-001"})
        engine.execute({"type": "claim_spare", "batch_id": "A-002"})
        # 开工记录按时刻排序，且每条都带夹具与来源，能解释夹具表何时变
        records = engine.work_records
        self.assertEqual(records, sorted(records, key=lambda r: r["tick"]))
        spare_events = [r for r in records if r["fixture_id"] == "SP1"]
        self.assertTrue(all(r["source_ref"].endswith("#spare1")
                            for r in spare_events))
        self.assertTrue(all(r["event"] for r in records))


class LegacyStaggeredRegressionTest(unittest.TestCase):

    def test_staggered_two_lines_power_on_at_different_ticks(self):
        runner = Runner(SCENARIOS["staggered"].script)
        while runner.cursor <= 13:
            runner.step()
        grid = runner.incident.grid
        self.assertEqual(grid[LINE_A], "POWERED")
        self.assertEqual(grid[LINE_B], "DEAD")
        # B 线在来电前复产必须被拒
        self.assertIn("incident_error", runner.step_log[-1])

    def test_restart_time_counts_from_valid_checkpoint(self):
        runner = Runner(SCENARIOS["staggered"].script)
        while runner.cursor <= 23:
            runner.step()
        batch = runner.incident.batches["A-001"]
        # 车铣惯性滑行 1 分钟到进度 8，但有效检查点仍是 5
        self.assertEqual(batch.last_checkpoint, 5)
        self.assertEqual(batch.progress, 8)
        self.assertEqual(batch.coast_minutes, 1)
        # 复工剩余工时从有效检查点起算，而不是从滑行后的进度
        self.assertEqual(batch.restart_remaining, 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
