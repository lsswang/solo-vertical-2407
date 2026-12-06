"""端到端剧本：四拍教案首笔五手 -> 订正版 -> 暂停计算 -> 据表新委托 + 现算委托等待恢复
-> 换入含重叠端点与日后更正的整日带 -> R1/R2 两版对照表与成交 -> 回单逐项回溯。

运行：``python -m hedgebook.cli demo``（或 ``python run_demo.py``）。
所有产物落在 --root（默认 /workspace/hedgebook_demo），可反复 --fresh 重跑。
"""
from __future__ import annotations

import asyncio
import os
import shutil
from typing import Any

from . import fixtures as F
from .archive import Store, load_json, now_iso
from .hedge import complete_pending_order, create_pending_live_order, issue_from_table
from .kernel import ResearchKernel
from .research import DayNotUsable, compute_table, validate_day


class DemoAssertion(RuntimeError):
    pass


class Script:
    def __init__(self, store: Store):
        self.store = store
        self.lines: list[str] = []
        self.failures: list[str] = []
        self.summary: dict[str, Any] = {}

    def say(self, text: str = "") -> None:
        print(text)
        self.lines.append(text)

    def head(self, title: str) -> None:
        bar = "=" * 78
        self.say("")
        self.say(bar)
        self.say(f"  {title}")
        self.say(bar)

    def check(self, cond: bool, msg: str) -> None:
        mark = "✅" if cond else "❌"
        self.say(f"  {mark} {msg}")
        if not cond:
            self.failures.append(msg)
            raise DemoAssertion(msg)

    def kv(self, **kw: Any) -> None:
        for k, v in kw.items():
            self.say(f"     - {k}: {v}")

    def receipt_block(self, r: dict[str, Any]) -> None:
        self.say(f"  ┌─ 回单 {r['receipt_id']}（订单 {r['order_id']}） {r['seat_name']}")
        self.say(f"  │ 状态={r['status']} 方向={r['side']} 新增 q={r['new_lots_q']:+d} "
                 f"成交手数={r['filled_lots']} 成交额={r['total_traded_amount']}")
        self.say(f"  │ 目标净卖={r.get('target_text')}（E={r.get('x_exposure')}） "
                 f"净卖 {r['net_sold_before']} -> {r['net_sold_after']} "
                 f"距目标={r['objective']['abs_diff_text'] if r.get('objective') else '-'}")
        for tf in r.get("tier_fills", []):
            self.say(f"  │   按档成交 {tf['side']} 档#{tf['level_index']} 价 {tf['price']} "
                     f"吃 {tf['filled_lots']} 手（档内原有 {tf['available_lots_before']}）"
                     f" 成交额 {tf['traded_amount']}")
        if not r.get("tier_fills"):
            self.say("  │   （无按档成交：簿内没有可吃的整手档或最优解为不动）")
        rr = r["research_ref"]
        self.say(f"  │ 引用研究版：{rr['day_id']} {rr['revision_label']} "
                 f"C={rr['co_movement']} S={rr['y_ss']} 来源={rr['source']}")
        self.say(f"  │ 对照表 {rr['table_path']}")
        if rr.get("table_sha256"):
            self.say(f"  │ sha256={rr['table_sha256'][:16]}…")
        self.say(f"  └─ {r['message']}")


async def _ingest(store: Store, script: Script) -> int:
    total = 0
    for day in F.all_days():
        batch = [q.__dict__ for tape in day.contracts.values() for q in tape.quotes]
        await asyncio.sleep(0)  # 异步到达：逐日写入原始行情流
        store.append_ticks(batch)
        store.event("ticks_ingested", day_id=day.day_id, count=len(batch))
        total += len(batch)
        script.say(f"  · 异步接入 {day.day_id}: {len(batch)} 条原始记录（X/Y 到达时刻交错）")
    return total


def _save_bands(store: Store, script: Script) -> None:
    for day in F.all_days():
        revs = [1, 2] if day.day_id in (F.LESSON_DAY_ID, F.FULL_DAY_ID) else [1]
        for rev in revs:
            band = F.band_snapshot(day, rev)
            path = store.save_band(day.day_id, rev, band)
            script.say(f"  · 留存价带 {day.day_id} R{rev} -> {os.path.relpath(path, store.root)}")


async def run_async(store: Store) -> dict[str, Any]:
    s = Script(store)
    s.say("=" * 78)
    s.say("  本地异步行情研究簿 + 纸面套保席 · 端到端剧本")
    s.say(f"  工作区: {store.root}")
    s.say(f"  时间:   {now_iso()}")
    s.say("  交接决策: 采用【按行情修订号归档的逐段对照表】为常设交接；")
    s.say("           每版价带同时留存，支持指定日/修订号现算（异步作业+闸门）作为补充。")
    s.say("=" * 78)

    # ---------- 0. 异步接入 + 价带留存 + 反面日校验 ----------
    s.head("场景 0｜异步行情接入、每版价带留存、完整日校验（缺结尾/断档不补价）")
    expected_ticks = sum(len(t.quotes) for day in F.all_days() for t in day.contracts.values())
    n_ticks = await _ingest(store, s)
    s.check(n_ticks == expected_ticks, f"原始行情共接入 {n_ticks} 条（与夹具记录数一致）")
    _save_bands(store, s)

    bad_results = {}
    for bid in (F.BAD_NO_CLOSE_ID, F.BAD_GAP_ID):
        day = next(d for d in F.all_days() if d.day_id == bid)
        v = validate_day(day)
        try:
            compute_table(day, 1)
            raised = False
        except DayNotUsable:
            raised = True
        bad_results[bid] = (v.ok, raised, v.errors)
        s.check((not v.ok) and raised, f"反面日 {bid} 被判不可用并拒绝出表：{'; '.join(v.errors)}")
        s.say(f"      → 系统没有任何插值/补价路径，该日不会产生对照表。")

    # 同刻修订末条规则（整日带 t=4：102.6 被 102.0 覆盖）
    t_f1_preview = compute_table(F.full_day(), 1)
    y_t4 = [q for q in t_f1_preview["resolved_quotes"]["Y"] if q["t"] == 4][0]["price"]
    s.check(y_t4 == 102.0, f"同刻修订只认当期末条：FULL R1 Y@t4 = {y_t4}（初报 102.6 已废弃）")

    # ---------- 1. 四拍教案黄金口径自检 ----------
    s.head("场景 1｜四拍教案黄金口径（先在纯引擎上核对题面全部数字）")
    cases = F.lesson_case_results()
    tr1, tr2 = cases["tables"]["r1"], cases["tables"]["r2"]
    s.kv(
        **{
            "教案 R1 共同变动量 C": tr1["co_movement"],
            "教案 R1 Y平方和 S": tr1["y_ss"],
            "教案 R2(订正版) C": tr2["co_movement"],
            "教案 R2(订正版) S": tr2["y_ss"],
        }
    )
    s.check((tr1["co_movement"], tr1["y_ss"]) == (5, 6), "教案初版 C=5、S=6（逐项乘积 2+4-2+1）")
    s.check((tr2["co_movement"], tr2["y_ss"]) == (3, 2), "教案订正版 C=3、S=2（乘积 2+0+0+1；平方 1+0+1）")

    ca, cb, cc = cases["cases"]["A_initial_sell_five"]["decision"], cases["cases"]["B_corrected_book_six_short_three"]["decision"], cases["cases"]["C_restored_book_two_sell_two"]["decision"]
    s.say("  三个教案情形（独立新鲜席位，不污染主回单簿）：")
    s.say(f"    A 初版/六手档/目标5      -> {ca['side']} {ca['filled_lots']} 手, 净卖后 {ca['net_after']}, "
          f"成交额 {ca['total_traded_amount']}（题面：实卖五）")
    s.say(f"    B 订正/六手簿/目标9      -> {cb['side']} {cb['filled_lots']} 手, 净卖后 {cb['net_after']}, "
          f"未达目标 {cb['unfilled_target_text']}（题面：只能卖六还差三）")
    s.say(f"    C 恢复初版/对手只收两手 -> {cc['side']} {cc['filled_lots']} 手, 净卖后 {cc['net_after']}"
          f"（题面：就实卖二）")
    s.check(ca["filled_lots"] == 5 and ca["net_after"] == 5, "情形 A 实卖五手")
    s.check(cb["filled_lots"] == 6 and cb["net_after"] == 6 and cb["unfilled_target_text"] == "3",
            "情形 B 六手簿只能卖六、还差三")
    s.check(cc["filled_lots"] == 2 and cc["net_after"] == 2, "情形 C 对手只收两手则实卖二")

    # ---------- 2. 教案主流程：第一张回单 = 实卖五 ----------
    s.head("场景 2｜版本更正演练（教案）：先按教案成交五手，落第一张不可变回单")
    seat_lesson = F.lesson_seat_state()
    seat_lesson["created_at"] = now_iso()
    store.save_seat(seat_lesson)

    t_l1 = compute_table(F.lesson_day(), 1, published_at=now_iso())
    p_l1 = store.publish_table(t_l1)
    s.say(f"  研究席发布教案 R1 逐段对照表并投递桌面：{os.path.relpath(p_l1['desktop_table'], store.root)}")
    for t in t_l1["overlap_terms"]:
        s.say(f"    {t['term_id']}: {t['x_segment_id'].split(':')[-1]} {t['x_interval']} × "
              f"{t['y_segment_id'].split(':')[-1]} {t['y_interval']} -> 重叠 {t['overlap_interval']} "
              f"ΔX={t['x_signed_delta']} ΔY={t['y_signed_delta']} 乘积={t['product']}")
    s.check(t_l1["co_movement"] == 5 and t_l1["y_ss"] == 6, "R1 表汇总 C=5 / S=6")

    o1, r1, d1 = issue_from_table(
        store, "lesson", t_l1, source="table", table_path=p_l1["desktop_table"],
        note="教案首笔：按 R1 对照表，X 暴露 6 份，目标卖 5",
    )
    s.receipt_block(r1)
    s.check(r1["receipt_id"] == "RCPT-0001", f"第一张回单编号为 {r1['receipt_id']}")
    s.check(r1["filled_lots"] == 5 and r1["side"] == "SELL", "★ 第一张回单查得实卖五手")
    s.check(r1["net_sold_after"] == 5 and r1["objective"]["abs_diff_text"] == "0",
            "成交后净卖 5，与目标绝对差 0（一级最优）；新增 5 手为最少")
    s.check([f["traded_amount"] for f in r1["tier_fills"]] == [66.0, 43.0],
            "按档真实成交额：22.00×3=66.00、21.50×2=43.00，合计 109.00")

    # ---------- 3. 录入订正版 + 发布新版表 + 暂停计算 ----------
    s.head("场景 3｜录入订正版（Y 中间两跳 0、-1 => 21/21/20），发单独 R2 版，暂停研究计算")
    t_l2 = compute_table(F.lesson_day(), 2, published_at=now_iso())
    p_l2 = store.publish_table(t_l2)
    s.say(f"  订正版 R2 已归档为独立一版：{os.path.relpath(p_l2['table'], store.root)}")
    s.say(f"  R2 逐项乘积：{[t['product'] for t in t_l2['overlap_terms']]}（含两个正重叠但乘积为 0 的项，仍逐项列示）")
    s.say(f"  R2 Y 平方项：{[q['square'] for q in t_l2['y_square_items']]}")
    s.check(t_l2["co_movement"] == 3 and t_l2["y_ss"] == 2, "订正版 C=3、S=2 -> 目标 = 3/2×6 = 9 手卖")

    gate = store.set_gate(False, reason="版本更正演练：暂停研究席计算职能；已发布对照表照常供套保席读取")
    s.check(gate["calculation_enabled"] is False, "研究席计算闸门已关闭（calc/publish 现算路径被拦）")

    # 3a. 桌面已有新版对照表 -> 新委托据表执行（不经过计算职能）
    o2, r2, d2 = issue_from_table(
        store, "lesson", t_l2, source="table", table_path=p_l2["desktop_table"],
        note="暂停期间：桌面已有 R2 新版对照表，新委托据表执行",
    )
    s.receipt_block(r2)
    s.check(r2["receipt_id"] == "RCPT-0002" and r2["filled_lots"] == 1 and r2["side"] == "SELL",
            "据 R2 表的新委托成交剩余 1 手（原六手档在 R1 后仅剩 21.50 档 1 手）")
    s.check(r2["net_sold_after"] == 6, "累计净卖 = 5 + 1 = 6")
    s.say("  对账：同一本六手簿跨两张回单共成交 6 手（RCPT-0001 五手 + RCPT-0002 一手），")
    s.say("        对照订正目标 9，净卖仍差 3 —— 与教案变体『原六手簿只能卖六还差三』完全一致。")

    # 3b. 须现算的委托：作业被闸门挂起 -> 等计算恢复
    s.head("场景 4｜须现算的委托缺当版结果：异步作业挂起，计算恢复后回交并完成")
    kernel = await ResearchKernel(store).start()
    jid = await kernel.submit_calc(F.LESSON_DAY_ID, 2)
    await asyncio.sleep(0.05)
    job_wait = store.load_job(jid)
    s.check(job_wait["status"] == "waiting_gate", f"现算作业 {jid} 在闸门关闭时状态={job_wait['status']}（挂起等待）")
    pending = create_pending_live_order(
        store, "lesson", F.LESSON_DAY_ID, 2, jid,
        note="现算委托：指定教案日 R2 价带现场计算；暂停期间不得出结果",
    )
    s.say(f"  现算委托 {pending['order_id']} 落为 WAITING_CALC，尚无回单；作业 {jid} 等待闸门。")
    n_receipts_before = len(store.list_receipts())
    s.check(n_receipts_before == 2, f"挂起期间回单簿仍只有 {n_receipts_before} 张（RCPT-0001/0002）")

    drained = await kernel.resume_and_drain(reason="演练：恢复研究席计算职能，排空等待作业")
    job_done = store.load_job(jid)
    s.check(job_done["status"] == "done", f"计算恢复后作业 {jid} 完成，结果={os.path.relpath(job_done['result_path'], store.root)}")
    live_table = load_json(job_done["result_path"])["table"]
    s.check((live_table["co_movement"], live_table["y_ss"]) == (3, 2), "现算回交结果与归档 R2 表逐项一致（C=3,S=2）")

    o3, r3, d3 = complete_pending_order(store, pending["order_id"], live_table)
    s.receipt_block(r3)
    s.check(r3["receipt_id"] == "RCPT-0003" and r3["status"] == "NO_FILL",
            "挂起现算委托在恢复后完成匹配：簿内已无整手档，记 NO_FILL 回单")
    s.check(r3["net_sold_after"] == 6 and r3["unfilled_target_text"] == "3",
            "保留未成交目标差：目标 9 - 成交后净卖 6 = 3 手（仍需卖出 3，簿内已无整手档）")
    await kernel.stop()

    # ---------- 4. 研究人换一份整日带 ----------
    s.head("场景 5｜研究人换用整日带：含重叠端点 + 日后更正，两版对照表驱动套保")
    seat_f = F.full_seat_state()
    seat_f["created_at"] = now_iso()
    store.save_seat(seat_f)

    t_f1 = compute_table(F.full_day(), 1, published_at=now_iso())
    p_f1 = store.publish_table(t_f1)
    prod1 = [t["product"] for t in t_f1["overlap_terms"]]
    lens1 = [t["overlap_length"] for t in t_f1["overlap_terms"]]
    s.say(f"  整日带 R1：{t_f1['day_name']}")
    s.say(f"  X 段 {len(t_f1['x_segments'])} 段：{[x['interval'] + 'Δ' + str(x['signed_delta']) for x in t_f1['x_segments']]}")
    s.say(f"  Y 段 {len(t_f1['y_segments'])} 段：{[y['interval'] + 'Δ' + str(y['signed_delta']) for y in t_f1['y_segments']]}")
    s.say(f"  正长度重叠项乘积序列 = {prod1}（重叠长度 {lens1}）")
    s.say("  被排除的接头对：X:S1(2,4]×Y:S3(4,6]、X:S2(4,6]×Y:S2(3,4]、"
          "X:S2(4,6]×Y:S4(6,8]、X:S3(6,8]×Y:S3(4,6] —— 长度 0，均未入表。")
    s.check(prod1 == [2, 4, -2, 1, 6, 2], "整日带 R1 六项乘积序列正确，合计 C=13")
    s.check(lens1 == [1, 1, 1, 1, 2, 2], "重叠长度序列正确（含两段全长重叠长度 2）")
    s.check(t_f1["co_movement"] == 13 and t_f1["y_ss"] == 19, "整日带 R1：C=13、S=19")

    o4, r4, d4 = issue_from_table(
        store, "fullday", t_f1, source="table", table_path=p_f1["desktop_table"],
        note="整日带 R1：X 暴露 19 份，目标 = 13/19×19 = 13 手卖",
    )
    s.receipt_block(r4)
    s.check(r4["receipt_id"] == "RCPT-0004" and r4["filled_lots"] == 13 and r4["side"] == "SELL",
            "整日带 R1 回单 RCPT-0004 实卖 13 手（目标精确达成）")
    s.check([f["filled_lots"] for f in r4["tier_fills"]] == [5, 4, 4], "顺序吃档：105.00×5 → 104.50×4 → 104.00 档再吃 4")
    s.check(r4["total_traded_amount"] == 1359.0, "真实按档成交额合计 525.00+418.00+416.00 = 1359.00")
    s.check(r4["net_sold_after"] == 13 and r4["objective"]["abs_diff_text"] == "0", "成交后净卖 13 = 目标 13")

    # 日后更正 R2
    t_f2 = compute_table(F.full_day(), 2, published_at=now_iso())
    p_f2 = store.publish_table(t_f2)
    prod2 = [t["product"] for t in t_f2["overlap_terms"]]
    s.say(f"  日后更正 R2（Y@t3 103→100、Y@t8 103→101）：乘积序列 = {prod2}")
    s.check(prod2 == [2, -2, 1, -2, 6, 4], "整日带 R2 六项乘积序列正确，合计 C=9")
    s.check(t_f2["co_movement"] == 9 and t_f2["y_ss"] == 31, "整日带 R2：C=9、S=31")
    from .research import target_for_exposure
    T_f2 = target_for_exposure(t_f2, 19)
    s.say(f"  套保席目标（E=19）：9/31×19 = {T_f2} ≈ {float(T_f2):.4f} 手净卖；当前净卖 13 -> 应买回约 7 手")

    o5, r5, d5 = issue_from_table(
        store, "fullday", t_f2, source="table", table_path=p_f2["desktop_table"],
        note="日后更正 R2 新表：目标降至 171/31，按距离最优买回",
    )
    s.receipt_block(r5)
    s.check(r5["receipt_id"] == "RCPT-0005" and r5["side"] == "BUY" and r5["filled_lots"] == 7,
            "R2 回单 RCPT-0005 触发买入 7 手（负目标调整方向）")
    s.check([f["traded_amount"] for f in r5["tier_fills"]] == [318.0, 426.0],
            "买档顺序吃：106.00×3=318.00、106.50×4=426.00，合计 744.00")
    s.check(r5["net_sold_after"] == 6 and r5["objective"]["abs_diff_text"] == "15/31",
            f"成交后净卖 6，距目标 171/31 绝对差 15/31（另一整数候选买8手差 16/31，故买7最优）")

    # ---------- 5. 事后找回：第一张回单 + 整日带当时成交与逐项溯源 ----------
    s.head("场景 6｜事后找回：第一张回单仍在；整日带当时究竟成交多少、由哪两段产生")
    r_first = store.load_receipt("RCPT-0001")
    s.say(f"  查回 RCPT-0001：{r_first['created_at']}  {r_first['side']} 实卖 "
          f"{r_first['filled_lots']} 手；引用 {r_first['research_ref']['day_id']} "
          f"R{r_first['research_ref']['revision']} 表 sha={r_first['research_ref']['table_sha256'][:16]}…")
    s.check(r_first["filled_lots"] == 5, "★ 第一张回单仍须查得实卖五手 —— 通过")

    # 不可变保护
    try:
        store.save_receipt(r_first)
        immutable = False
    except FileExistsError:
        immutable = True
    s.check(immutable, "回单文件不可变：重复写出 RCPT-0001 被拒绝")

    r_full = store.load_receipt("RCPT-0004")
    s.say(f"  整日带首笔回单 RCPT-0004：当时实卖 {r_full['filled_lots']} 手（净卖 0→13），"
          f"按档成交额 {r_full['total_traded_amount']}；引用 R1 表 {r_full['research_ref']['table_path']}")
    s.check(r_full["filled_lots"] == 13, "★ 可找回整日带对冲当时成交 = 13 手")

    s.say("  逐项溯源（R1 表每个乘积项 -> 实际两段报价）：")
    yq = {q["t"]: q for q in t_f1["resolved_quotes"]["Y"]}
    xq = {q["t"]: q for q in t_f1["resolved_quotes"]["X"]}
    for term in t_f1["overlap_terms"]:
        xs = next(x for x in t_f1["x_segments"] if x["segment_id"] == term["x_segment_id"])
        ys = next(y for y in t_f1["y_segments"] if y["segment_id"] == term["y_segment_id"])
        xp = f"X t{xs['t_prev']}={xs['price_prev']}→t{xs['t_cur']}={xs['price_cur']}"
        yp = f"Y t{ys['t_prev']}={ys['price_prev']}→t{ys['t_cur']}={ys['price_cur']}"
        s.say(f"    {term['term_id']}: {term['product']:>3} = ΔX {term['x_signed_delta']} × ΔY {term['y_signed_delta']}"
              f"  | 重叠 {term['overlap_interval']} | {xp} | {yp}")
    # 重点项 T-005 回查
    t5 = next(t for t in t_f1["overlap_terms"] if t["term_id"] == "T-005")
    s.check(
        xq[4]["price"] == 101 and xq[6]["price"] == 103 and yq[4]["price"] == 102 and yq[6]["price"] == 105
        and t5["product"] == 6,
        "T-005 可查回：X(4,6] 101→103 Δ=+2 与 Y(4,6] 102→105 Δ=+3 全长重叠，乘积 +6",
    )
    r_corr = store.load_receipt("RCPT-0005")
    s.say(f"  更正后回单 RCPT-0005：引用 {r_corr['research_ref']['day_id']} R{r_corr['research_ref']['revision']}，"
          f"买入 {r_corr['filled_lots']} 手；已发成交从原回单找当时引用，不随新版表改写。")

    # ---------- 汇总落报告 ----------
    receipts = store.list_receipts()
    s.summary = {
        "root": store.root,
        "receipts": [
            {"receipt_id": r["receipt_id"], "seat": r["seat_id"], "status": r["status"],
             "side": r["side"], "filled_lots": r["filled_lots"], "net_after": r["net_sold_after"],
             "day": r["research_ref"]["day_id"], "rev": r["research_ref"]["revision"],
             "amount": r["total_traded_amount"]}
            for r in receipts
        ],
        "tables": store.list_tables(),
        "jobs": [{"job_id": j["job_id"], "day": j["day_id"], "rev": j["revision"], "status": j["status"]}
                 for j in store.list_jobs()],
        "checks_failed": s.failures,
    }
    report_path = os.path.join(store.root, "DEMO_REPORT.md")
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write(_render_report(s, report_path))
    s.say("")
    s.head("剧本完成")
    s.say(f"  回单簿（{len(receipts)} 张，全部可 `python -m hedgebook.cli receipt show <ID>` 查回）：")
    for r in s.summary["receipts"]:
        s.say(f"    {r['receipt_id']} [{r['seat']:8s}] {r['status']:8s} {r['side']:4s} "
              f"成交 {r['filled_lots']:>2} 手  净卖后 {r['net_after']:>3}  "
              f"引用 {r['day']} R{r['rev']}  成交额 {r['amount']}")
    s.say(f"  报告已写入: {report_path}")
    s.say(f"  看板: python -m hedgebook.cli serve --root {store.root} --port 8765")
    if s.failures:
        raise DemoAssertion(f"{len(s.failures)} 项断言失败: {s.failures}")
    return s.summary


def _render_report(s: Script, report_path: str) -> str:
    out: list[str] = []
    out.append("# 端到端演练报告 · 本地异步行情研究簿与纸面套保席")
    out.append("")
    out.append(f"- 生成时间：{now_iso()}")
    out.append(f"- 工作区：`{s.store.root}`")
    out.append("- 交接方式（已决定并采用）：**按行情修订号归档的逐段对照表**（研究席出表、套保席桌面即读）；")
    out.append("  每版价带同时留存，现算路径（异步作业+计算闸门）作为补充；更正须发单独新版本。")
    out.append("")
    out.append("## 回单台账（不可变）")
    out.append("| 回单 | 席位 | 状态 | 方向 | 成交手数 | 净卖后 | 引用日 | 修订 | 按档成交额 |")
    out.append("|---|---|---|---|---:|---:|---|---:|---:|")
    for r in s.summary["receipts"]:
        out.append(f"| {r['receipt_id']} | {r['seat']} | {r['status']} | {r['side']} | {r['filled_lots']} "
                   f"| {r['net_after']} | {r['day']} | R{r['rev']} | {r['amount']} |")
    out.append("")
    out.append("## 归档对照表版本")
    out.append("| 交易日 | 修订 | C 共同变动 | S Y平方和 | 路径 |")
    out.append("|---|---:|---:|---:|---|")
    for t in s.summary["tables"]:
        out.append(f"| {t['day_id']} | R{t['revision']} | {t['co_movement']} | {t['y_ss']} | `{t['path']}` |")
    out.append("")
    out.append("## 关键结论")
    out.append("- 四拍教案 R1：C=5、S=6、E=6 → 目标卖 5；六手档顺序吃 3@22.00+2@21.50，**RCPT-0001 实卖五手**。")
    out.append("- 教案订正版 R2（Y=20,21,21,20）：C=3、S=2 → 目标 9；同一六手簿跨 RCPT-0001/0002 共成交 6，仍差 3。")
    out.append("- 计算暂停期间：桌面 R2 表驱动 RCPT-0002 正常成交；现算作业 JOB 挂起，恢复后回交并完成 RCPT-0003（NO_FILL，留差 3）。")
    out.append("- 整日带 FULL-OVERLAP-REV R1：六项正重叠乘积 [2,4,-2,1,6,2]，C=13、S=19、E=19 → 目标 13；")
    out.append("  RCPT-0004 顺序吃 5@105.00/4@104.50/4@104.00，**实卖 13 手、成交额 1359.00**，每一项可经 segment_id 回查两段。")
    out.append("- 整日带日后更正 R2：C=9、S=31 → 目标 171/31≈5.516；RCPT-0005 最优买回 7 手（3@106.00+4@106.50，额 744）。")
    out.append("- 缺结尾 BAD-NO-CLOSE 与断档 BAD-GAP 均被拒绝出表，系统不补价。")
    out.append("")
    out.append("## 复现/查回命令")
    out.append("```bash")
    out.append(f"python -m hedgebook.cli receipts --root {s.store.root}")
    out.append(f"python -m hedgebook.cli receipt show RCPT-0001 --root {s.store.root}")
    out.append(f"python -m hedgebook.cli audit RCPT-0004 --root {s.store.root}")
    out.append(f"python -m hedgebook.cli serve --root {s.store.root} --port 8765")
    out.append("```")
    out.append("")
    return "\n".join(out)


def run_demo(root: str = "/workspace/hedgebook_demo", fresh: bool = True) -> dict[str, Any]:
    if fresh and os.path.exists(root):
        shutil.rmtree(root)
    store = Store(root).init()
    return asyncio.run(run_async(store))


if __name__ == "__main__":
    run_demo()
