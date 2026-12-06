"""命令行入口：`python -m hedgebook.cli <command>`。

常用：
  demo                              跑完整端到端剧本（默认工作区 /workspace/hedgebook_demo）
  selftest                          运行 unittest 黄金口径测试
  init --root DIR                   初始化工作区
  research seed                     把夹具行情/价带灌入工作区
  research publish --day ID --rev R 从留存价带计算并归档逐段对照表（+桌面投递）
  research calc --day ID --rev R    现算（受计算闸门控制）
  research suspend / resume / gate / jobs
  seat list / seat show --id
  hedge order --seat lesson --day LESSON-4BEAT --rev 1 --source table
  hedge retry --order ORD-0003
  receipt show RCPT-0001 / receipts
  audit RCPT-0004
  serve --port 8765                  本地只读看板
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .archive import Store, load_json, now_iso
from .domain import dumps, sha256_file
from .hedge import complete_pending_order, issue_from_table
from .kernel import process_waiting_jobs_sync
from .research import table_from_band
from .desk_cli import register_desk_commands


DEFAULT_ROOT = "/workspace/hedgebook_data"
DEMO_ROOT = "/workspace/hedgebook_demo"


def _store(args: argparse.Namespace) -> Store:
    return Store(args.root).init()


def _print_receipt_summary(r: dict, root: str) -> None:
    print(f"回单 {r['receipt_id']} / 订单 {r['order_id']} / 席位 {r['seat_id']}")
    print(f"  状态={r['status']} 方向={r['side']} 新增q={r['new_lots_q']:+d} "
          f"成交手数={r['filled_lots']} 成交额={r['total_traded_amount']}")
    print(f"  目标净卖={r.get('target_text')}（E={r.get('x_exposure')}） "
          f"净卖 {r['net_sold_before']} -> {r['net_sold_after']} "
          f"距目标={r['objective']['abs_diff_text'] if r.get('objective') else '-'}")
    for tf in r.get("tier_fills", []):
        print(f"  按档 {tf['side']} 档#{tf['level_index']} 价{tf['price']} "
              f"吃{tf['filled_lots']}手 成交额{tf['traded_amount']}")
    rr = r["research_ref"]
    print(f"  引用 {rr['day_id']} {rr['revision_label']} C={rr['co_movement']} S={rr['y_ss']} "
          f"source={rr['source']}")
    print(f"  表/凭据: {rr['table_path']}")
    print(f"  回单文件: {os.path.join(root, 'receipts', r['receipt_id'] + '.json')}")


# ---------------- commands ----------------

def cmd_demo(args: argparse.Namespace) -> int:
    from .demo import run_demo
    summary = run_demo(args.root, fresh=not args.no_fresh)
    print("\n[cli] demo 完成；失败断言数 =", len(summary.get("checks_failed", [])))
    return 0 if not summary.get("checks_failed") else 1


def cmd_selftest(args: argparse.Namespace) -> int:
    import unittest
    here = os.path.dirname(os.path.abspath(__file__))
    tests_dir = os.path.abspath(os.path.join(here, "..", "tests"))
    suite = unittest.TestLoader().discover(tests_dir, pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def cmd_init(args: argparse.Namespace) -> int:
    st = _store(args)
    print(f"工作区已初始化: {st.root}")
    print("目录: receipts/ orders/ jobs/ seats/ research/{raw,bands,tables,calc_results} desktop/")
    return 0


def cmd_research_seed(args: argparse.Namespace) -> int:
    from . import fixtures as F
    st = _store(args)
    n = 0
    for day in F.all_days():
        batch = [q.__dict__ for tape in day.contracts.values() for q in tape.quotes]
        st.append_ticks(batch)
        n += len(batch)
        revs = [1, 2] if day.day_id in (F.LESSON_DAY_ID, F.FULL_DAY_ID) else [1]
        for rev in revs:
            st.save_band(day.day_id, rev, F.band_snapshot(day, rev))
    st.event("fixtures_seeded", ticks=n)
    print(f"已灌入 {n} 条原始行情与各修订价带到 {st.root}")
    return 0


def _load_band_table(st: Store, day: str, rev: int):
    if not st.has_band(day, rev):
        raise SystemExit(f"缺少价带 {day} R{rev}；先运行 `research seed` 或由 demo 生成")
    band = st.load_band(day, rev)
    return table_from_band(band, published_at=now_iso())


def cmd_research_publish(args: argparse.Namespace) -> int:
    st = _store(args)
    if not st.gate().get("calculation_enabled", True):
        raise SystemExit("研究席计算职能已暂停（gate.calculation_enabled=false）；不能发布新表。"
                         "已归档旧表仍可被套保席读取；恢复请运行 `research resume`。")
    table = _load_band_table(st, args.day, args.rev)
    paths = st.publish_table(table)
    print(f"已归档并投递桌面：{args.day} R{args.rev}")
    print(f"  C(共同变动)={table['co_movement']}  S(Y平方和)={table['y_ss']}  "
          f"重叠项={len(table['overlap_terms'])}  平方项={len(table['y_square_items'])}")
    print(f"  对照表: {paths['table']}")
    print(f"  桌面:   {paths['desktop_table']}")
    print(f"  Markdown: {paths['markdown']}")
    return 0


def cmd_research_calc(args: argparse.Namespace) -> int:
    st = _store(args)
    if not st.gate().get("calculation_enabled", True):
        raise SystemExit("研究席计算职能已暂停；现算请求被闸门拒绝（委托应等待恢复）。")
    table = _load_band_table(st, args.day, args.rev)
    print(dumps({
        "day_id": table["day_id"], "revision": table["revision"],
        "co_movement": table["co_movement"], "y_ss": table["y_ss"],
        "denominator_zero": table["denominator_zero"],
        "overlap_terms": table["overlap_terms"],
        "y_square_items": table["y_square_items"],
    }, indent=2))
    return 0


def cmd_research_gate(args: argparse.Namespace) -> int:
    st = _store(args)
    print(json.dumps(st.gate(), ensure_ascii=False, indent=2))
    return 0


def cmd_research_suspend(args: argparse.Namespace) -> int:
    st = _store(args)
    g = st.set_gate(False, args.reason or "CLI 手动暂停研究席计算职能")
    print("计算职能已暂停：", json.dumps(g, ensure_ascii=False))
    print("提示：已归档桌面对照表仍可用于 `hedge order --source table`；现算委托将挂起。")
    return 0


def cmd_research_resume(args: argparse.Namespace) -> int:
    st = _store(args)
    st.set_gate(True, args.reason or "CLI 恢复研究席计算职能")
    drained = process_waiting_jobs_sync(st)
    print(f"计算职能已恢复；同步排空等待作业 {len(drained)} 个：")
    for j in drained:
        print(f"  {j['job_id']} {j['day_id']} R{j['revision']} -> {j['status']} "
              f"C={j.get('co_movement')} S={j.get('y_ss')}")
    print("挂起的现算委托可用 `hedge retry --order ORD-xxxx` 完成。")
    return 0


def cmd_research_jobs(args: argparse.Namespace) -> int:
    st = _store(args)
    for j in st.list_jobs():
        print(f"{j['job_id']}  {j['day_id']:20s} R{j['revision']}  {j['status']:14s} "
              f"C={j.get('co_movement')} S={j.get('y_ss')} {j.get('result_path') or ''}")
    return 0


def cmd_seat_init(args: argparse.Namespace) -> int:
    from . import fixtures as F
    st = _store(args)
    if args.template == "lesson":
        state = F.lesson_seat_state()
    elif args.template == "fullday":
        state = F.full_seat_state()
    else:
        if not args.id:
            raise SystemExit("custom 模板需要 --id")
        state = {
            "seat_id": args.id,
            "name": args.name or args.id,
            "x_exposure": int(args.exposure or 0),
            "net_sold": int(args.net),
            "limits": {"min_net_sold": int(args.min_net), "max_net_sold": int(args.max_net)},
            "book": {"bids": json.loads(args.bids), "asks": json.loads(args.asks)},
            "created_at": None, "updated_at": None, "note": args.note or "CLI 自定义席位",
        }
    if st.seat_exists(state["seat_id"]) and not args.force:
        raise SystemExit(f"席位 {state['seat_id']} 已存在（状态会随成交变化）；加 --force 可按模板重置。")
    state["created_at"] = now_iso()
    state["updated_at"] = now_iso()
    st.save_seat(state)
    st.event("seat_initialized", seat_id=state["seat_id"], template=args.template)
    print(f"席位已初始化: {state['seat_id']}（E={state['x_exposure']}，净卖={state['net_sold']}，"
          f"限[{state['limits']['min_net_sold']},{state['limits']['max_net_sold']}]）")
    return 0


def cmd_seat_list(args: argparse.Namespace) -> int:
    st = _store(args)
    for s in st.list_seats():
        bids = sum(int(l["size"]) for l in s.get("book", {}).get("bids", []))
        asks = sum(int(l["size"]) for l in s.get("book", {}).get("asks", []))
        print(f"{s['seat_id']:10s} {s.get('name','')}  E(X暴露)={s.get('x_exposure')} "
              f"净卖={s.get('net_sold')} 限[{s['limits']['min_net_sold']},{s['limits']['max_net_sold']}] "
              f"买档(吃卖)深度={bids} 卖档(吃买)深度={asks}")
    return 0


def cmd_seat_show(args: argparse.Namespace) -> int:
    st = _store(args)
    print(dumps(st.load_seat(args.id), indent=2))
    return 0


def _resolve_table_for_order(st: Store, args: argparse.Namespace) -> tuple[dict, str]:
    if args.table:
        if not os.path.exists(args.table):
            raise SystemExit(f"找不到对照表文件: {args.table}")
        return load_json(args.table), os.path.abspath(args.table)
    path = st.resolve_table_path(args.day, args.rev, source="table")
    return load_json(path), path


def cmd_hedge_order(args: argparse.Namespace) -> int:
    st = _store(args)
    if not st.seat_exists(args.seat):
        raise SystemExit(f"席位 {args.seat} 不存在；demo 会创建 lesson/fullday，或先用 demo/夹具初始化。")

    if args.source == "table":
        table, path = _resolve_table_for_order(st, args)
        order, receipt, decision = issue_from_table(
            st, args.seat, table, source="table", table_path=path,
            exposure=args.exposure, note=args.note or "CLI 据归档对照表委托",
        )
        _print_receipt_summary(receipt, st.root)
        if args.json:
            print(dumps(receipt))
        print(f"\n[cli] 订单 {order['order_id']} 回单 {receipt['receipt_id']} -> {st.receipt_path(receipt['receipt_id'])}")
        return 0

    # source=live：现算路径受闸门控制
    if not st.gate().get("calculation_enabled", True):
        jid = st.next_job_id()
        job = {"job_id": jid, "kind": "on_demand_table", "day_id": args.day, "revision": args.rev,
               "status": "waiting_gate", "created_at": now_iso(), "updated_at": now_iso(),
               "gate_enabled_at_submit": False, "result_path": None, "error": None}
        st.save_job(job)
        from .hedge import create_pending_live_order
        order = create_pending_live_order(st, args.seat, args.day, args.rev, jid,
                                          note=args.note or "CLI 现算委托（闸门暂停）")
        print(f"计算职能暂停：现算委托 {order['order_id']} 与作业 {jid} 已挂起（WAITING_CALC）。")
        print("恢复后执行：")
        print(f"  python -m hedgebook.cli research resume --root {st.root}")
        print(f"  python -m hedgebook.cli hedge retry --order {order['order_id']} --root {st.root}")
        return 0

    table = _load_band_table(st, args.day, args.rev)
    band_path = st.band_path(args.day, args.rev)
    order, receipt, decision = issue_from_table(
        st, args.seat, table, source="live", table_path=band_path,
        exposure=args.exposure, note=args.note or "CLI 按留存价带现场计算委托",
    )
    _print_receipt_summary(receipt, st.root)
    print(f"\n[cli] 订单 {order['order_id']} 回单 {receipt['receipt_id']} -> {st.receipt_path(receipt['receipt_id'])}")
    return 0


def cmd_hedge_retry(args: argparse.Namespace) -> int:
    st = _store(args)
    order = st.load_order(args.order)
    if order.get("status") != "WAITING_CALC":
        print(f"订单 {args.order} 状态为 {order.get('status')}，无需重试。")
        return 0
    if not st.gate().get("calculation_enabled", True):
        raise SystemExit("计算闸门仍关闭；请先 `research resume`。")
    day, rev = order["request"]["day_id"], int(order["request"]["revision"])
    table = _load_band_table(st, day, rev)
    o, r, d = complete_pending_order(st, args.order, table)
    _print_receipt_summary(r, st.root)
    print(f"\n[cli] 挂起委托已完成：{o['order_id']} -> 回单 {r['receipt_id']}")
    return 0


def cmd_receipt_show(args: argparse.Namespace) -> int:
    st = _store(args)
    r = st.load_receipt(args.id)
    print(dumps(r, indent=2) if args.json else _format_receipt_human(r, st))
    return 0


def _format_receipt_human(r: dict, st: Store) -> str:
    lines = [f"回单 {r['receipt_id']}  订单 {r['order_id']}  席位 {r['seat_id']}（{r.get('seat_name','')}）",
             f"时间 {r['created_at']}  状态 {r['status']}  方向 {r['side']}",
             f"目标净卖 {r.get('target_text')}（X 暴露 E={r.get('x_exposure')}）",
             f"净卖 {r['net_sold_before']} -> {r['net_sold_after']}；新增 q={r['new_lots_q']:+d}；"
             f"成交 {r['filled_lots']} 手；距目标 {r['objective']['abs_diff_text'] if r.get('objective') else '-'}",
             f"未成交目标差 {r.get('unfilled_target_text')}（目标-成交后净卖）",
             f"真实按档成交额合计 {r['total_traded_amount']}",
             "按档成交明细:"]
    for tf in r.get("tier_fills", []):
        lines.append(f"  - {tf['side']} 档#{tf['level_index']} 价格 {tf['price']}："
                     f"吃 {tf['filled_lots']}/{tf['available_lots_before']} 手，成交额 {tf['traded_amount']}")
    if not r.get("tier_fills"):
        lines.append("  （无成交档位）")
    rr = r["research_ref"]
    lines += [
        "研究引用（当时版本，不随后续更正改写）:",
        f"  日={rr['day_id']} 修订={rr['revision_label']} 来源={rr['source']} 作业={rr.get('job_id')}",
        f"  C={rr['co_movement']} S={rr['y_ss']} 重叠项={rr.get('term_count')} 平方项={rr.get('square_item_count')}",
        f"  表路径={rr['table_path']}",
        f"  sha256={rr.get('table_sha256')}",
        f"回单文件={st.receipt_path(r['receipt_id'])}",
        f"说明: {r.get('message','')}",
    ]
    return "\n".join(lines)


def cmd_receipts(args: argparse.Namespace) -> int:
    st = _store(args)
    rs = st.list_receipts()
    if args.seat:
        rs = [r for r in rs if r["seat_id"] == args.seat]
    for r in rs:
        print(f"{r['receipt_id']} {r['created_at']} {r['seat_id']:9s} {r['status']:8s} "
              f"{r['side']:4s} fill={r['filled_lots']:>2} net={r['net_sold_after']:>3} "
              f"{r['research_ref']['day_id']} R{r['research_ref']['revision']} amt={r['total_traded_amount']}")
    print(f"共 {len(rs)} 张回单")
    return 0


def cmd_order_show(args: argparse.Namespace) -> int:
    st = _store(args)
    print(dumps(st.load_order(args.id), indent=2))
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    st = _store(args)
    r = st.load_receipt(args.receipt_id)
    print(_format_receipt_human(r, st))
    rr = r["research_ref"]
    try:
        tpath, how, sha_ok = st.resolve_research_artifact(rr)
    except FileNotFoundError as exc:
        print(f"\n[audit] {exc}")
        return 0
    location = "记录的绝对路径" if how == "recorded" else "归档包内重定位（合法迁移）"
    print(f"\n[audit] 引用产物定位: {tpath}")
    print(f"[audit] 定位方式={location}；sha256 与回单引用{'一致' if sha_ok else '未能比对/不一致'}")
    obj = load_json(tpath)
    table = obj.get("table", obj)  # live 凭据可能是 calc 包装文件
    print("\n=== 引用对照表逐项溯源 ===")
    print(f"{table['day_id']} {table['revision_label']}  C={table['co_movement']}  S={table['y_ss']}")
    for t in table["overlap_terms"]:
        print(f"  {t['term_id']}: {t['x_segment_id']} {t['x_interval']} × "
              f"{t['y_segment_id']} {t['y_interval']} 重叠{t['overlap_interval']} "
              f"ΔX={t['x_signed_delta']} ΔY={t['y_signed_delta']} 积={t['product']}")
    for q in table["y_square_items"]:
        print(f"  {q['square_id']}: {q['y_segment_id']} {q['interval']} ΔY={q['y_signed_delta']} 平方={q['square']}")
    actual_sha = sha256_file(tpath)
    print(f"\nsha256 校验: {actual_sha}")
    print(f"回单引用 sha: {rr.get('table_sha256')}")
    if rr.get("table_sha256") and actual_sha != rr["table_sha256"]:
        print("[audit] ⚠️ 实际文件 sha 与回单引用不符：包内表可能不是成交当时的同一版本，禁止据此续算。")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .web import serve
    serve(args.root, args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hedgebook", description="本地异步行情研究簿与纸面套保席")
    p.add_argument("--root", default=os.environ.get("HEDGEBOOK_ROOT", DEFAULT_ROOT), help="工作区根目录")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("demo", help="运行端到端剧本")
    sp.add_argument("--root", default=DEMO_ROOT)
    sp.add_argument("--no-fresh", action="store_true", help="不清理已有 demo 工作区")
    sp.set_defaults(func=cmd_demo)

    sp = sub.add_parser("selftest", help="运行测试")
    sp.set_defaults(func=cmd_selftest)

    sp = sub.add_parser("init", help="初始化工作区")
    sp.set_defaults(func=cmd_init)

    pr = sub.add_parser("research", help="研究席")
    rsub = pr.add_subparsers(dest="research_cmd", required=True)
    for name, fn in [("seed", cmd_research_seed), ("gate", cmd_research_gate),
                     ("suspend", cmd_research_suspend), ("resume", cmd_research_resume),
                     ("jobs", cmd_research_jobs)]:
        q = rsub.add_parser(name)
        q.add_argument("--root", default=DEFAULT_ROOT)
        if name in ("suspend",):
            q.add_argument("--reason", default="")
        if name == "resume":
            q.add_argument("--reason", default="")
        q.set_defaults(func=fn)
    q = rsub.add_parser("publish", help="从价带计算并归档对照表")
    q.add_argument("--day", required=True)
    q.add_argument("--rev", type=int, required=True)
    q.add_argument("--root", default=DEFAULT_ROOT)
    q.set_defaults(func=cmd_research_publish)
    q = rsub.add_parser("calc", help="现算对照表（受闸门控制）")
    q.add_argument("--day", required=True)
    q.add_argument("--rev", type=int, required=True)
    q.add_argument("--root", default=DEFAULT_ROOT)
    q.set_defaults(func=cmd_research_calc)

    sp = sub.add_parser("seat", help="套保席位")
    ssub = sp.add_subparsers(dest="seat_cmd", required=True)
    q = ssub.add_parser("init", help="按模板或自定义参数初始化席位（含净卖/上下限/量价档簿）")
    q.add_argument("--template", choices=["lesson", "fullday", "custom"], default="lesson")
    q.add_argument("--id", default=None)
    q.add_argument("--name", default=None)
    q.add_argument("--exposure", type=int, default=None, help="本席 X 暴露份数")
    q.add_argument("--net", type=int, default=0, help="初始净卖手数")
    q.add_argument("--min", dest="min_net", type=int, default=-100, help="净卖下限")
    q.add_argument("--max", dest="max_net", type=int, default=100, help="净卖上限")
    q.add_argument("--bids", default="[]", help="买盘（卖Y时吃）JSON，如 [{\"price\":22,\"size\":6}]")
    q.add_argument("--asks", default="[]", help="卖盘（买Y时吃）JSON")
    q.add_argument("--note", default="")
    q.add_argument("--force", action="store_true", help="已存在则重置")
    q.add_argument("--root", default=DEFAULT_ROOT)
    q.set_defaults(func=cmd_seat_init)
    q = ssub.add_parser("list"); q.add_argument("--root", default=DEFAULT_ROOT); q.set_defaults(func=cmd_seat_list)
    q = ssub.add_parser("show"); q.add_argument("--id", required=True); q.add_argument("--root", default=DEFAULT_ROOT); q.set_defaults(func=cmd_seat_show)

    sp = sub.add_parser("hedge", help="套保席委托")
    hsub = sp.add_subparsers(dest="hedge_cmd", required=True)
    q = hsub.add_parser("order", help="按研究结果下纸面委托")
    q.add_argument("--seat", required=True)
    q.add_argument("--day", required=True)
    q.add_argument("--rev", type=int, required=True)
    q.add_argument("--source", choices=["table", "live"], default="table")
    q.add_argument("--table", default=None, help="直接指定 table.json 路径")
    q.add_argument("--exposure", type=int, default=None)
    q.add_argument("--note", default="")
    q.add_argument("--json", action="store_true")
    q.add_argument("--root", default=DEFAULT_ROOT)
    q.set_defaults(func=cmd_hedge_order)
    q = hsub.add_parser("retry", help="完成挂起的现算委托")
    q.add_argument("--order", required=True)
    q.add_argument("--root", default=DEFAULT_ROOT)
    q.set_defaults(func=cmd_hedge_retry)

    sp = sub.add_parser("receipt", help="回单查询")
    rsub2 = sp.add_subparsers(dest="receipt_cmd", required=True)
    q = rsub2.add_parser("show"); q.add_argument("id"); q.add_argument("--json", action="store_true"); q.add_argument("--root", default=DEFAULT_ROOT); q.set_defaults(func=cmd_receipt_show)

    sp = sub.add_parser("receipts", help="回单台账")
    sp.add_argument("--seat", default=None)
    sp.add_argument("--root", default=DEFAULT_ROOT)
    sp.set_defaults(func=cmd_receipts)

    sp = sub.add_parser("order", help="订单查询")
    sp.add_argument("id"); sp.add_argument("--root", default=DEFAULT_ROOT); sp.set_defaults(func=cmd_order_show)

    sp = sub.add_parser("audit", help="回单->对照表->段逐项溯源")
    sp.add_argument("receipt_id"); sp.add_argument("--root", default=DEFAULT_ROOT); sp.set_defaults(func=cmd_audit)

    sp = sub.add_parser("serve", help="本地只读看板")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--root", default=DEFAULT_ROOT)
    sp.set_defaults(func=cmd_serve)

    # 归档台：派生记录 / 两室续算额度 / 并发签出 / 授权转交 / 续算剧本
    register_desk_commands(sub)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # 全局 --root 与子命令 --root：子命令默认值会覆盖；以子命令 args.root 为准
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
