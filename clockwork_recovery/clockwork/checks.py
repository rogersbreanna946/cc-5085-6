"""剧本期望值核对器：把预期值与引擎实际读出的夹具占用表等数据逐项比对。"""
from __future__ import annotations

from .engine import Engine
from .scenarios import Runner, Scenario, SCENARIOS


def _fixture_map(engine: Engine) -> dict:
    """两车间各 4 个常驻夹具的 8 格表（旧剧本回归口径，不含共用备用池）。"""
    return {f"{row['line']}|{row['resource']}":
            (row["batch_id"] if row["status"] == "占用" else None)
            for row in engine.fixture_table() if row["kind"] == "夹具"}


def _full_fixture_map(engine: Engine) -> dict:
    """含共用备用夹具池的全表：备用池单独以 SPARE|<id> 成格。"""
    table = _fixture_map(engine)
    for row in engine.spare_table():
        table[f"SPARE|{row['id']}"] = row["batch_id"] if row["status"] == "占用" else None
    return table


def _line_fixture_map(engine: Engine) -> dict:
    """只含两车间各 4 个常驻夹具（旧剧本的 8 格表），不含共用备用夹具池。"""
    return _fixture_map(engine)


def evaluate_check(engine: Engine, runner: Runner, check: dict) -> list[str]:
    failures: list[str] = []

    def expect(name, expected, actual):
        if expected != actual:
            failures.append(f"{name} 预期 {expected!r}，实际 {actual!r}")

    if "grid" in check:
        expect("电网", check["grid"], dict(engine.grid))
    if "stock" in check:
        for line, qty in check["stock"].items():
            expect(f"物料库存 {line}", qty, engine.material_stock.get(line))
    if "fixture_table" in check:
        actual = _line_fixture_map(engine)
        for key, owner in check["fixture_table"].items():
            expect(f"夹具表 {key}", owner, actual.get(key))
        expect("夹具表条目数", 8, len(actual))
    if "spare_table" in check:
        actual = {row["id"]: row["batch_id"] for row in engine.spare_table()}
        for sid, owner in check["spare_table"].items():
            expect(f"备用夹具 {sid}", owner, actual.get(sid))
    if "batch" in check:
        for bid, fields in check["batch"].items():
            batch = engine.batches.get(bid)
            if batch is None:
                failures.append(f"批次 {bid} 不存在")
                continue
            for field_name, expected in fields.items():
                expect(f"{bid}.{field_name}", expected, getattr(batch, field_name))
    if "ledger_len" in check:
        expect("账本条数", check["ledger_len"], len(engine.ledger))
    if "ledger_kinds" in check:
        kinds = {}
        for entry in engine.ledger:
            kinds[entry["kind"]] = kinds.get(entry["kind"], 0) + entry["qty"]
        for kind, qty in check["ledger_kinds"].items():
            expect(f"账本 {kind}", qty, kinds.get(kind, 0))
    if "delivered" in check:
        expect("交货批次", check["delivered"], list(engine.delivered))
    if "reconcile_ok" in check:
        report = engine.reconcile()
        expect("逐批核对通过", check["reconcile_ok"], report["ok"])
        if not report["ok"]:
            failures.extend(report["problems"])
    if "precheck_ok" in check:
        line = check.get("precheck_line", "A")
        report = engine.execute({"type": "precheck", "line": line})
        expect("复产前核验通过", check["precheck_ok"], report["ok"])
    if "divergence_started" in check:
        expect("已出现分岔", check["divergence_started"],
               runner.first_divergence is not None)
    if "last_action_errored" in check:
        last = runner.step_log[-1]
        expect("上一动作报错", check["last_action_errored"],
               "incident_error" in last or "baseline_error" in last)
    return failures


def run_scenario_checks(scenario: Scenario) -> dict:
    runner = Runner(scenario.script)
    results: list[dict] = []
    for check in scenario.checks:
        while runner.cursor <= check["after_step"] and runner.cursor < len(scenario.script):
            runner.step()
        failures = evaluate_check(runner.incident, runner, check)
        results.append({
            "after_step": check["after_step"],
            "ok": not failures,
            "failures": failures,
        })
    return {
        "scenario": scenario.key,
        "ok": all(r["ok"] for r in results),
        "results": results,
        "first_divergence": runner.first_divergence,
        "fixture_table_final": _fixture_map(runner.incident),
        "reconcile": runner.incident.reconcile(),
    }


def run_all() -> list[dict]:
    return [run_scenario_checks(s) for s in SCENARIOS.values()]
