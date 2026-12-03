"""停工复产回归测试：预期值与程序读出的夹具占用表逐格比较。

运行：
    python3 -m unittest discover -s tests -v
或：
    python3 tests/test_recovery_regression.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clockwork.engine import Engine, diff_states  # noqa: E402
from clockwork.scenarios import Runner, SCENARIOS  # noqa: E402
from clockwork.checks import run_all, _fixture_map  # noqa: E402


def _advance(runner: Runner, step_no: int) -> None:
    while runner.cursor <= step_no:
        runner.step()


class FixtureTableRegressionTest(unittest.TestCase):
    """核心回归：夹具占用表的期望值与程序实际读数必须一致。"""

    def test_staggered_occupancy_during_outage_and_after_delivery(self):
        scenario = SCENARIOS["staggered"]
        runner = Runner(scenario.script)
        _advance(runner, 8)

        expected_occupied = {
            "A|F1": "A-001", "A|F2": None, "A|F3": None, "A|F4": None,
            "B|F1": "B-001", "B|F2": None, "B|F3": None, "B|F4": None,
        }
        self.assertEqual(expected_occupied, _fixture_map(runner.incident))

        runner.run_full()
        expected_empty = {f"{ln}|F{i}": None for ln in ("A", "B") for i in range(1, 5)}
        self.assertEqual(expected_empty, _fixture_map(runner.incident))
        self.assertTrue(runner.incident.reconcile()["ok"])

    def test_fixture_released_before_and_held_after(self):
        scenario = SCENARIOS["fixture"]
        runner = Runner(scenario.script)
        _advance(runner, 7)
        table = _fixture_map(runner.incident)
        self.assertIsNone(table["A|F2"])                      # A-001 完工后释放
        self.assertEqual(table["A|F1"], "A-002")             # 加工中仍被占用
        _advance(runner, 15)
        table = _fixture_map(runner.incident)
        self.assertEqual(table["A|F1"], "A-002")
        self.assertEqual(table["A|F2"], "A-001")             # 复产重新领回
        self.assertEqual(table["A|F3"], "A-003")             # 新批次领用下一空闲夹具


class CheckpointAndInertiaTest(unittest.TestCase):
    def test_no_inertia_rolls_back_to_checkpoint(self):
        scenario = SCENARIOS["return"]
        runner = Runner(scenario.script)
        _advance(runner, 4)
        batch = runner.incident.batches["A-001"]
        self.assertEqual(batch.state, "RECOVER_PENDING")
        self.assertEqual(batch.progress, 0)
        self.assertEqual(batch.last_checkpoint, 0)
        self.assertEqual(batch.restart_remaining, 6)

    def test_inertia_coasts_one_minute_but_restart_counts_from_checkpoint(self):
        scenario = SCENARIOS["staggered"]
        runner = Runner(scenario.script)
        _advance(runner, 23)
        batch = runner.incident.batches["A-001"]
        self.assertEqual(batch.last_checkpoint, 5)
        self.assertEqual(batch.progress, 8)          # 5 检查点 + 2 加工 + 1 滑行
        self.assertEqual(batch.coast_minutes, 1)
        self.assertEqual(batch.restart_remaining, 5)  # 复工工时从检查点起算
        # 有效工时 = 冲压6 + 铣8 + 检查点5
        self.assertEqual(batch.completed_minutes + batch.last_checkpoint, 19)

    def test_staggered_restore_only_powers_one_line(self):
        scenario = SCENARIOS["staggered"]
        runner = Runner(scenario.script)
        _advance(runner, 13)
        grid = runner.incident.grid
        self.assertEqual(grid["A"], "POWERED")
        self.assertEqual(grid["B"], "DEAD")
        self.assertIn("incident_error", runner.step_log[-1])


class RecoveryRuleTest(unittest.TestCase):
    def test_return_allowed_only_before_first_output(self):
        scenario = SCENARIOS["return"]
        runner = Runner(scenario.script)
        _advance(runner, 7)
        first = runner.incident.batches["A-001"]
        self.assertEqual(first.state, "MATERIAL_RETURNED")
        self.assertEqual(runner.incident.material_stock["A"], 12)
        self.assertIsNone(first.fixture_id)
        _advance(runner, 16)
        second = runner.incident.batches["A-002"]
        self.assertEqual(second.state, "IN_PROGRESS")
        self.assertEqual(second.restart_remaining, 8)
        self.assertTrue(runner.incident.reconcile()["ok"])

    def test_precheck_blocks_restart_with_missing_occupancy(self):
        engine = Engine()
        engine.execute({"type": "add_order", "order_id": "O", "product": "钟", "qty": 1})
        engine.execute({"type": "start_batch", "line": "A", "order_id": "O"})
        engine.execute({"type": "post_issuance", "batch_id": "A-001"})
        engine.execute({"type": "work", "batch_id": "A-001", "minutes": 2})
        engine.execute({"type": "cut_power", "line": "A"})
        # 模拟夹具被异常挪走：核验必须拦下复产
        engine.fixtures[("A", "F1")] = None
        engine.grid["A"] = "POWERED"
        report = engine.execute({"type": "precheck", "line": "A"})
        self.assertFalse(report["ok"])
        with self.assertRaisesRegex(RuntimeError, "核验未通过"):
            engine.execute({"type": "recover", "batch_id": "A-001", "choice": "continue"})


class SavepointAndUniquenessTest(unittest.TestCase):
    def test_rollback_before_and_after_posting(self):
        scenario = SCENARIOS["savepoints"]
        runner = Runner(scenario.script)
        _advance(runner, 7)
        engine = runner.incident
        self.assertEqual(len(engine.ledger), 0)
        self.assertEqual(engine.batches["A-001"].state, "RESERVED")
        _advance(runner, 11)
        self.assertEqual(len(engine.ledger), 1)
        runner.run_full()
        self.assertEqual(engine.batches["A-001"].state, "DELIVERED")
        self.assertTrue(engine.reconcile()["ok"])

    def test_batch_ids_remain_unique_across_restarts(self):
        scenario = SCENARIOS["savepoints"]
        runner = Runner(scenario.script)
        runner.run_full()
        ids = list(runner.incident.batches)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids, ["A-001"])

    def test_two_savepoints_replay_to_delivery(self):
        engine = Engine()
        engine.execute({"type": "add_order", "order_id": "O", "product": "钟", "qty": 2})
        for name in ("X", "Y"):
            engine.execute({"type": "start_batch", "line": "A", "order_id": "O"})
            engine.execute({"type": "save", "name": f"sp_{name}"})
            engine.execute({"type": "post_issuance", "batch_id": f"A-00{1 if name == 'X' else 2}"})
        engine.execute({"type": "restore_savepoint", "name": "sp_X"})
        self.assertEqual(len(engine.ledger), 0)
        engine.execute({"type": "post_issuance", "batch_id": "A-001"})
        engine.execute({"type": "work", "batch_id": "A-001", "minutes": 50})
        engine.execute({"type": "deliver", "batch_id": "A-001"})
        self.assertTrue(engine.reconcile()["ok"])


class DivergenceTest(unittest.TestCase):
    def test_same_inputs_diverge_at_cut_step_and_converge_at_end(self):
        scenario = SCENARIOS["divergence"]
        runner = Runner(scenario.script)
        _advance(runner, 4)
        self.assertEqual(runner.first_divergence, 4)
        runner.run_full()
        # 最终两局均交货、夹具表一致
        self.assertEqual(_fixture_map(runner.baseline), _fixture_map(runner.incident))
        self.assertEqual(runner.baseline.delivered, ["A-001"])
        self.assertEqual(runner.incident.delivered, ["A-001"])
        diffs = diff_states(runner.baseline.comparable_state(),
                            runner.incident.comparable_state())
        # 仍有 tick/工时差异，但交付结果一致
        self.assertTrue(any("delivered" not in d for d in diffs))


class ScenarioCheckSuiteTest(unittest.TestCase):
    def test_all_scenario_expectations_hold(self):
        for report in run_all():
            for result in report["results"]:
                self.assertTrue(result["ok"],
                                msg=f"{report['scenario']} step {result['after_step']}: "
                                    f"{result['failures']}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
