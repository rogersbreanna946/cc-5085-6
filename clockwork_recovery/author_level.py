#!/usr/bin/env python3
"""关卡作者工具：在可编辑源件上重新生成停电存档与可达结局。

用法：
  python3 author_level.py list
  python3 author_level.py regenerate blackout_drill
  python3 author_level.py stages blackout_drill
  python3 author_level.py regenerate blackout_drill --pack variant_steel
  python3 author_level.py drag blackout_drill --tick 58   # 只校验，不落盘
"""
from __future__ import annotations

import argparse
import json
import sys

from clockwork.levels import (
    load_level_source, save_level_source, regenerate_endings,
    build_blackout_save, stage_summary, load_asset_pack, LEVELS_DIR,
)


def _print_report(report: dict) -> None:
    print(f"停电时刻 t{report['blackout_tick']}")
    print("工序阶段：")
    for row in report["stage_summary"]["batches"]:
        flag = "不可逆" if row["irreversible"] else "可抢救"
        print(f"  {row['batch_id']} [{row['line']}] {row['op']} "
              f"进度{row['progress']} 检查点{row['checkpoint']} {flag} "
              f"夹具={row['fixture_id']} 状态={row['state']}")
    for key, entry in report["endings"].items():
        print(f"\n结局 {key} · {entry['title']}")
        print(f"  可达：{'是' if entry['reachable'] else '否'} {entry['errors']}")
        if entry["reachable"]:
            sc = entry["scorecard"]
            print(f"  成品合格数={sc['qualified_count']} "
                  f"按期交单数={sc['on_time_count']} "
                  f"报废去向={sc['scrap_destinations']} "
                  f"抢救={sc['salvaged_batches']}")
            print(f"  物料成本={sc['material_cost']} 回收={sc['recovery_total']} "
                  f"报废成本={sc['scrap_cost']} 罚没={sc['penalty_total']} "
                  f"收入={sc['revenue']} 净额={sc['net_result']}")
            for order in sc["orders"]:
                print(f"    订单 {order['order_id']}：{order['status']} "
                      f"交 {order['delivered']}/{order['qty']} "
                      f"按期 {order['on_time']}（交期 t{order['deadline']}）")
            print(f"  物料守恒：{'通过' if entry['reconcile_ok'] else '失败'}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="停电演练关卡作者工具")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_regen = sub.add_parser("regenerate")
    p_regen.add_argument("key")
    p_regen.add_argument("--pack", default=None)
    p_regen.add_argument("--write", action="store_true",
                         help="把新存档写回关卡源件")
    p_stage = sub.add_parser("stages")
    p_stage.add_argument("key")
    p_drag = sub.add_parser("drag")
    p_drag.add_argument("key")
    p_drag.add_argument("--tick", type=int, required=True)
    args = parser.parse_args(argv)

    if args.cmd == "list":
        for name in sorted(n for n in __import__("os").listdir(LEVELS_DIR)
                           if n.endswith(".json")):
            print(name[:-5])
        return 0

    source = load_level_source(args.key)
    if args.cmd == "stages":
        print(json.dumps(stage_summary(build_blackout_save(
            source, args.pack)), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "regenerate":
        report = regenerate_endings(source, args.pack)
        _print_report(report)
        if args.write:
            path = save_level_source(source)
            print(f"\n存档已写回 {path}")
        return 0

    if args.cmd == "drag":
        source.blackout_tick = args.tick
        # 仅校验时序脚本是否仍能在该时刻切电；不修改脚本本身
        try:
            report = regenerate_endings(source)
        except Exception as exc:  # noqa: BLE001 - 作者工具需要把错误呈现给人
            print(f"拖动到 t{args.tick} 后关卡不可生成：{exc}")
            print("请同步调整 timed_script 中的切电位置后再 regenerate。")
            return 1
        _print_report(report)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
