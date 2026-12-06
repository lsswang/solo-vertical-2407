"""两室续算端到端剧本：同一张纸面回单 + 两份同版归档包 + 一份续算额度。

按题面要求的顺序走通五幕（全部断言、落报告）：

- 幕 1【合法承接·正常例】（自行选定的方案 A：先分具名派生用途并记录两站使用方式）：
  原库骨架保持不动 -> 归档台为 RCPT-0001 所用 LESSON-4BEAT R1 生成派生记录 ->
  打包两份同版档包给 LAB-JIA/LAB-YI -> 两室各自重放核同一结算（指纹一致、黄金五手）->
  登记两条具名用途 -> 甲室按真实使用记录合法签出唯一续算权并完成一次续算落果 ->
  乙室同来源申请落 PENDING，可查待办原因与剩余份额 0。
- 幕 2【来源表跨版本】：R1 派生钉住后请求 R2 来源表被明确拦截；显式跨版本重放留桥；
  合规出路是为已被 RCPT-0002/0003 使用的 R2 另立派生与来源窗口再续算（订正版六手差三）。
- 幕 3【仅使研究室不能拿新课题名额】：LAB-NO 开关关闭后只读重放/核结算/用途登记照常，
  领新名额被 REJECTED（原因码 LAB_NEW_QUOTA_NOT_GRANTED）且额度不动；对照室正常中签。
- 幕 4【两间同时收件·并发重复领】：线程并发 12 次签出（含两室多键），原子台账保证
  恰好 1 个 GRANTED、11 个 PENDING；幂等重试返回原签出；中签室续算落果；
  落败申请可查原因/份额/阻塞签出——明确收件安排与代价。
- 幕 5【方案 B 备走·授权转交】：确认室集中发包中签后未执行，经归档台把续算权
  TRF 转交另一室，受让室用本室包完成；原室包与归属不符被拒。

运行：``python -m hedgebook.cli desk scenario`` 或 ``python -m hedgebook.continuation_demo``。
"""
from __future__ import annotations

import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .archive import Store, now_iso
from .archive_desk import (
    ArchiveDesk,
    CrossVersionSource,
    DeskError,
    QUOTA_ALREADY_SIGNED_OUT,
    LAB_NEW_QUOTA_FORBIDDEN,
    LAB_OUT_OF_SCOPE,
)
from .hedge import match
from .fixtures import lesson_seat_state

DEFAULT_WORK_ROOT = "/workspace/continuation_walkthrough"
DEFAULT_SOURCE_ROOT = "/workspace/hedgebook_demo"


class Checker:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.checks: list[dict[str, Any]] = []
        self.failures: list[str] = []

    def say(self, text: str = "") -> None:
        print(text)
        self.lines.append(text)

    def head(self, title: str) -> None:
        bar = "=" * 78
        self.say("")
        self.say(bar)
        self.say(f"  {title}")
        self.say(bar)

    def check(self, cond: bool, msg: str) -> bool:
        mark = "✅" if cond else "❌"
        self.say(f"  {mark} {msg}")
        self.checks.append({"msg": msg, "ok": bool(cond)})
        if not cond:
            self.failures.append(msg)
        return bool(cond)

    def kv(self, **kw: Any) -> None:
        for k, v in kw.items():
            self.say(f"     - {k}: {v}")


def ensure_source(source_root: str, chk: Checker) -> str:
    if os.path.exists(os.path.join(source_root, "receipts", "RCPT-0001.json")):
        chk.say(f"  · 原库骨架已存在，旧研究数据原地保留、只读使用：{source_root}")
        return source_root
    chk.say(f"  · 原库 {source_root} 不存在，先用端到端剧本构建完整教案库")
    from .demo import run_demo
    run_demo(source_root, fresh=True)
    return source_root


def _golden_settlement(chk: Checker, desk: ArchiveDesk, derived_id: str, bundle: str,
                       label: str) -> dict[str, Any]:
    """在某室包内重放派生表并用原始教案席位核对黄金结算。"""
    table, path, how, sha_ok, inp = desk.load_replay_table(derived_id, bundle_root=bundle)
    seat = lesson_seat_state()
    dec = match(seat, table)
    chk.kv(**{
        f"{label} 重放 schema": inp["schema"],
        f"{label} 指纹": inp["replay_fingerprint"][:16] + "…",
        f"{label} 定位方式": f"{how}（sha校验={sha_ok}）",
        f"{label} C/S": f"{table['co_movement']}/{table['y_ss']}",
        f"{label} 黄金结算": f"{dec['side']} {dec['filled_lots']}手 额{dec['total_traded_amount']} 净卖后{dec['net_after']}",
    })
    chk.check(inp["schema"] == "hedgebook.research_input/v1",
              f"{label} 重放出下游可辨认的 ResearchInput（schema 标记正确）")
    chk.check((dec["side"], dec["filled_lots"], dec["net_after"], dec["total_traded_amount"])
              == ("SELL", 5, 5, 109),
              f"{label} 用原桌面表重放核得同一结算：RCPT-0001 黄金五手（3@22+2@21.5=109）")
    return {"input": inp, "decision": dec, "table": table, "path": path}


# ---------------- 幕 1：合法承接正常例（方案 A） ----------------

def act1_legal_success(chk: Checker, work: str, source: str) -> dict[str, Any]:
    chk.head("幕 1｜合法承接走通正常例：两份同版包 + 两室具名用途 + 唯一续算权签出落果（方案 A）")
    base = os.path.join(work, "act1")
    desk_root, pkg_root = os.path.join(base, "desk"), os.path.join(base, "packages")
    desk = ArchiveDesk(desk_root).init()
    jia, yi = "LAB-JIA", "LAB-YI"
    desk.register_lab(jia, "教研甲室（经确认合法承接研究室）")
    desk.register_lab(yi, "研究乙室（同来源独立收件研究室）")

    der = desk.make_derived_from_receipt(source, "RCPT-0001", project_id="PAPER-2407-A",
                                         note="幕1：同一张纸面回单 RCPT-0001 的已使用 R1 时段")
    chk.check(der["derived_id"] == "DER-0001" and der["subject"]["revision"] == 1,
              f"归档台为已使用对冲时段生成派生记录 {der['derived_id']}（{der['subject']['period']}，"
              f"使用回单 {der['subject']['usage_receipt_ids']}）")
    chk.check(der["source_table"]["sha_matches_origin_receipt"] is True,
              "派生记录所钉原桌面表 sha256 与 RCPT-0001 引用一致（可回查）")

    project = desk.register_project(
        "PAPER-2407-A", title="同一张纸面回单 RCPT-0001 的两室延续课题（四拍教案 R1）",
        quota_total=1, allowed_labs=[jia, yi],
        source={"kind": "paper_receipt_bundle", "origin_receipt_id": "RCPT-0001",
                "day_id": "LESSON-4BEAT", "revision": 1,
                "table_sha256": der["source_table"]["sha256"]},
        derived_id=der["derived_id"],
        retention={"obligation": "result_retention_immutable", "immutable": True,
                   "retention_days": 365, "require_lineage": True},
        note="归档窗口只剩一份续算额度")

    pkg_j = os.path.join(pkg_root, jia)
    pkg_y = os.path.join(pkg_root, yi)
    mj = desk.pack_bundle(source, pkg_j, package_id="PKG-ACT1-JIA", intended_lab=jia, force=True)
    my = desk.pack_bundle(source, pkg_y, package_id="PKG-ACT1-YI", intended_lab=yi, force=True)
    vj, vy = desk.verify_package(pkg_j), desk.verify_package(pkg_y)
    chk.check(vj["ok"] and vy["ok"], "两份归档包清单重算 sha 全部相符（包完整可迁移）")
    sha_j = next(t["sha256"] for t in mj["same_version_tables"]
                if t["day_id"] == "LESSON-4BEAT" and t["revision"] == 1)
    sha_y = next(t["sha256"] for t in my["same_version_tables"]
                 if t["day_id"] == "LESSON-4BEAT" and t["revision"] == 1)
    sha_src = der["source_table"]["sha256"]
    chk.check(sha_j == sha_y == sha_src,
              "档包自带同版对照表：甲/乙两包 LESSON R1 与原库表三者 sha 完全相同")

    g_j = _golden_settlement(chk, desk, der["derived_id"], pkg_j, "甲室包")
    g_y = _golden_settlement(chk, desk, der["derived_id"], pkg_y, "乙室包")
    chk.check(g_j["input"]["replay_fingerprint"] == g_y["input"]["replay_fingerprint"],
              "两室从各自包内原桌面表重放出的 ResearchInput 指纹相同（两份现有表核同一结算）")

    # 先分具名的派生用途，并记录两站使用方式
    use_j = desk.record_usage(
        der["derived_id"], jia, purpose="continuation_input", mode="consume",
        bundle_root=pkg_j, note="具名用途：承接同一课题，用包内原样本完成唯一一次续算")
    use_y = desk.record_usage(
        der["derived_id"], yi, purpose="settlement_verify", mode="replay_readonly",
        bundle_root=pkg_y, note="具名用途：只重放核对同一结算与溯源，不签出续算额度")
    chk.check(len(desk.list_usages(derived_id=der["derived_id"])) == 2,
              f"两站具名派生用途均已留痕：{use_j['usage_id']}({jia}/续算输入)、{use_y['usage_id']}({yi}/核结算)")
    succ_j = desk.succession_status("PAPER-2407-A", jia)
    chk.check(succ_j["eligible_for_continuation"] is True and succ_j["real_usage_count"] >= 1,
              "合法承接判定：甲室在研究室范围内、名额开关允许、且有真实使用记录 -> 可延续同一课题")

    out = desk.sign_out("PAPER-2407-A", jia, idempotency_key="act1-jia-right",
                        note="正常例：甲室凭真实使用记录签出")
    chk.check(out["outcome"] == "GRANTED" and out["claim"]["claim_id"] == "CLM-0001",
              f"甲室签出唯一续算权 {out['claim']['claim_id']}；签后剩余份额="
              f"{out['project']['quota_remaining']}/{out['project']['quota_total']}")

    result = desk.complete_continuation(out["claim"]["claim_id"], pkg_j, usage_id=use_j["usage_id"],
                                        note="幕1：甲室用包内原样本完成一次续算并落结果")
    s = result["settlement"]
    chk.check(result["result_id"] == "CTN-0001" and s["filled_lots"] == 5
              and s["total_traded_amount"] == 109 and s["net_after"] == 5,
              f"续算落果 {result['result_id']}：包内回单 {result['bundle_receipt']['receipt_id']} "
              f"实卖 {s['filled_lots']} 手、额 {s['total_traded_amount']}、净卖后 {s['net_after']}（与纸面回单同结算）")
    chk.check(result["sample_crosscheck"].get("band_present")
              and result["sample_crosscheck"]["c_match"]
              and result["sample_crosscheck"]["s_match"]
              and result["sample_crosscheck"]["products_match"],
              "续算同时用包内留存价带原样本交叉核对：C/S/逐项乘积与桌面表一致")
    chk.check(desk.get_claim("CLM-0001")["status"] == "COMPLETED"
              and desk.quota_view(desk.get_project("PAPER-2407-A"))["quota_remaining"] == 0,
              "签出单回写 COMPLETED；该项额度同步耗掉，剩余份额 0")

    # 另一个同来源申请：乙室
    app_y = desk.submit_application("PAPER-2407-A", yi, idempotency_key="act1-yi-application",
                                    note="乙室同来源申请：两包同时在案，请求续算")
    out_y = desk.sign_out("PAPER-2407-A", yi, application_id=app_y["application_id"],
                          idempotency_key="act1-yi-claim")
    chk.check(out_y["outcome"] == "PENDING"
              and out_y["reason"] == QUOTA_ALREADY_SIGNED_OUT
              and out_y.get("blocked_by_claim") == "CLM-0001",
              f"乙室同来源签出被裁定 PENDING（原因 {QUOTA_ALREADY_SIGNED_OUT}，阻塞于 CLM-0001）")
    detail = desk.application_detail(app_y["application_id"])
    chk.check("待办" in detail["answer"] and detail["project"]["quota_remaining"] == 0
              and detail["blocked_claim"]["lab_id"] == jia,
              "乙室可查：为何待办（续算权已由甲室 CLM-0001 签出）以及后来剩余份额 0")
    chk.say("  · 乙室查询答复：" + detail["answer"])

    track = desk.tracking("PAPER-2407-A")["projects"][0]
    chain_ids = {r["result_id"]: r["tracking_chain"] for r in track["results"]}
    chk.check(any(c["claim_id"] == "CLM-0001" and c["status"] == "COMPLETED" for c in track["claims"])
              and len(track["results"]) == 1 and len(track["usages"]) == 2,
              "已办续算追踪成链：APP→CLM→CTN→包内 RCPT + DER/USE 全部可回查；两站用途记录齐全")
    return {"desk": desk, "project": project, "derived": der, "result": result,
            "yj_app": app_y, "pkg_j": pkg_j, "pkg_y": pkg_y, "fingerprint": g_j["input"]["replay_fingerprint"]}


# ---------------- 幕 2：来源表跨版本 ----------------

def act2_cross_version(chk: Checker, work: str, source: str) -> dict[str, Any]:
    chk.head("幕 2｜分别制造【来源表跨版本】：R1 派生不得静默续算 R2，合规出路是为 R2 另立派生")
    base = os.path.join(work, "act2")
    desk = ArchiveDesk(os.path.join(base, "desk")).init()
    lab = "LAB-X"
    desk.register_lab(lab, "跨版本演练研究室")
    pkg = os.path.join(base, "pkg", lab)

    d_r1 = desk.make_derived_from_receipt(source, "RCPT-0001", project_id="P-XV-R1")
    p1 = desk.register_project("P-XV-R1", title="跨版本·R1 来源窗口", quota_total=1,
                               allowed_labs=[lab], derived_id=d_r1["derived_id"])
    desk.pack_bundle(source, pkg, package_id="PKG-ACT2", intended_lab=lab, force=True)
    out = desk.sign_out("P-XV-R1", lab, idempotency_key="act2-r1-claim")
    chk.check(out["outcome"] == "GRANTED", "R1 窗口正常签出 CLM（用于演示跨版本拦截）")
    clm = out["claim"]["claim_id"]

    blocked = None
    try:
        desk.complete_continuation(clm, pkg, target_revision=2,
                                   note="故意把 R1 派生与包内 R2 来源表跨版本混用")
    except CrossVersionSource as exc:
        blocked = str(exc)
    cross_blocked = blocked is not None and "CROSS_VERSION_SOURCE_TABLE" in blocked
    chk.check(cross_blocked,
              "R1 派生 + R2 请求在续算入口被 CrossVersionSource 拦截，绝不静默错版续算")
    chk.check(len(desk.list_results()) == 0 and desk.get_claim(clm)["status"] == "GRANTED",
              "跨版本失败不产生 CTN 结果、签出单保持 GRANTED（无错误落果）")

    # 显式跨版本重放：留版本桥，内容可核对但不用于自动续算
    _t, _p, _h, _s, inp_cross = desk.load_replay_table(
        d_r1["derived_id"], bundle_root=pkg, target_revision=2, allow_cross_version=True)
    chk.check(inp_cross["cross_version"] is True and inp_cross["co_movement"] == 3
              and inp_cross["y_ss"] == 2 and inp_cross["version_bridge"]["to_revision"] == 2,
              "显式 allow_cross_version 可重放 R2（C=3,S=2）并带版本桥标记，供人工核对")

    # 合规出路：R2 已有真实使用（RCPT-0002/0003）-> 生成 R2 派生 + 新来源窗口续算
    d_r2 = desk.make_derived_from_receipt(source, "RCPT-0002", project_id="P-XV-R2")
    chk.check(d_r2["subject"]["revision"] == 2
              and set(d_r2["subject"]["usage_receipt_ids"]) == {"RCPT-0002", "RCPT-0003"},
              f"R2 派生 {d_r2['derived_id']} 的使用证据覆盖 {d_r2['subject']['usage_receipt_ids']}（订正版真实使用记录）")
    p2 = desk.register_project("P-XV-R2", title="跨版本·R2 订正来源窗口", quota_total=1,
                               allowed_labs=[lab], derived_id=d_r2["derived_id"])
    out2 = desk.sign_out("P-XV-R2", lab, idempotency_key="act2-r2-claim")
    r2 = desk.complete_continuation(out2["claim"]["claim_id"], pkg, derived_id=d_r2["derived_id"],
                                    note="合规路径：R2 版本钉住的新派生窗口续算")
    s2 = r2["settlement"]
    chk.check((s2["side"], s2["filled_lots"], s2["net_after"], s2["unfilled_target_text"])
              == ("SELL", 6, 6, "3"),
              f"R2 续算复现订正版教案：目标 9、六手簿只能卖 6、净卖 6、保留未达差 3（实际={s2['side']}/{s2['filled_lots']}/差{s2['unfilled_target_text']}）")
    chk.check(r2["sample_crosscheck"]["products_match"], "R2 包内价带与桌面 R2 表交叉核对一致")
    return {"desk": desk, "d_r1": d_r1, "d_r2": d_r2, "r2": r2}


# ---------------- 幕 3：仅研究室不能拿新名额 ----------------

def act3_lab_quota_denied(chk: Checker, work: str, source: str) -> dict[str, Any]:
    chk.head("幕 3｜单独施加限制：仅让 LAB-NO 不能领取【新的课题名额】，其余能力照常")
    base = os.path.join(work, "act3")
    desk = ArchiveDesk(os.path.join(base, "desk")).init()
    ok, no, ext = "LAB-OK", "LAB-NO", "LAB-EXT"
    desk.register_lab(ok, "对照研究室（新名额允许）")
    desk.register_lab(no, "受限研究室（仅禁止领新名额）", allowed_new_quota=False,
                      note="教研处单独设置：该室不得拿新课题名额")
    desk.register_lab(ext, "范围外研究室")
    d = desk.make_derived_from_receipt(source, "RCPT-0001", project_id="P-DENY")
    desk.register_project("P-DENY", title="新名额开关演练", quota_total=1,
                          allowed_labs=[ok, no], derived_id=d["derived_id"])
    pkg_ok = os.path.join(base, "pkg", ok)
    pkg_no = os.path.join(base, "pkg", no)
    desk.pack_bundle(source, pkg_ok, package_id="PKG-ACT3-OK", intended_lab=ok, force=True)
    desk.pack_bundle(source, pkg_no, package_id="PKG-ACT3-NO", intended_lab=no, force=True)

    # 受限室的只读能力不受影响
    inp_no = desk.replay_derived(d["derived_id"], bundle_root=pkg_no)
    u_no = desk.record_usage(d["derived_id"], no, "settlement_verify", "replay_readonly",
                             bundle_root=pkg_no, note="受限室仍可重放核结算")
    succ_no = desk.succession_status("P-DENY", no)
    chk.check(inp_no["co_movement"] == 5 and u_no["usage_id"] == "USE-0001"
              and succ_no["in_scope"] is True and succ_no["new_quota_allowed"] is False
              and succ_no["eligible_for_continuation"] is False,
              "LAB-NO 仍可重放派生记录并登记核结算用途；承接判定因新名额开关为 False")

    out_no = desk.sign_out("P-DENY", no, idempotency_key="act3-no-claim")
    chk.check(out_no["outcome"] == "REJECTED" and out_no["reason"] == LAB_NEW_QUOTA_FORBIDDEN,
              f"LAB-NO 领新名额被拒：{out_no['reason']}（申请 {out_no['application']['application_id']} 落 REJECTED）")
    pv = desk.get_project("P-DENY")
    chk.check(desk.quota_view(pv)["quota_remaining"] == 1
              and not [c for c in desk.list_claims("P-DENY") if c["lab_id"] == no],
              "拒绝不耗额：课题剩余份额仍为 1，LAB-NO 名下无签出单")

    # 范围外室：另一类拒绝原因
    out_ext = desk.sign_out("P-DENY", ext, idempotency_key="act3-ext-claim")
    chk.check(out_ext["outcome"] == "REJECTED" and out_ext["reason"] == LAB_OUT_OF_SCOPE,
              f"不在研究室范围的 LAB-EXT 被拒：{out_ext['reason']}")

    # 对照室正常走完
    u_ok = desk.record_usage(d["derived_id"], ok, "continuation_input", "consume", bundle_root=pkg_ok)
    out_ok = desk.sign_out("P-DENY", ok, idempotency_key="act3-ok-claim")
    chk.check(out_ok["outcome"] == "GRANTED", "对照室 LAB-OK 正常签出（证明限制是精准、仅对 LAB-NO 的）")
    r_ok = desk.complete_continuation(out_ok["claim"]["claim_id"], pkg_ok, usage_id=u_ok["usage_id"])
    chk.check(r_ok["settlement"]["filled_lots"] == 5
              and desk.quota_view(desk.get_project("P-DENY"))["quota_remaining"] == 0,
              "对照室续算落果五手、额度耗至 0；幕 3 限制场景与正常例互不污染")
    return {"desk": desk, "d": d, "result_ok": r_ok}


# ---------------- 幕 4：两间同时收件 + 并发重复领 ----------------

def act4_concurrent_race(chk: Checker, work: str, source: str, workers: int) -> dict[str, Any]:
    chk.head(f"幕 4｜两间同时从纸面收件：两份表核同一结算，窗口只剩 1 份额度——{workers} 路并发重复领")
    base = os.path.join(work, "act4")
    desk = ArchiveDesk(os.path.join(base, "desk")).init()
    jia, yi = "LAB-JIA", "LAB-YI"
    desk.register_lab(jia, "并发甲室")
    desk.register_lab(yi, "并发乙室")
    d = desk.make_derived_from_receipt(source, "RCPT-0001", project_id="P-RACE")
    desk.register_project("P-RACE", title="同时收件·唯一续算额度", quota_total=1,
                          allowed_labs=[jia, yi], derived_id=d["derived_id"])
    pkg_j = os.path.join(base, "pkg", jia)
    pkg_y = os.path.join(base, "pkg", yi)
    desk.pack_bundle(source, pkg_j, package_id="PKG-ACT4-JIA", intended_lab=jia, force=True)
    desk.pack_bundle(source, pkg_y, package_id="PKG-ACT4-YI", intended_lab=yi, force=True)
    ij = desk.replay_derived(d["derived_id"], bundle_root=pkg_j)
    iy = desk.replay_derived(d["derived_id"], bundle_root=pkg_y)
    chk.check(ij["replay_fingerprint"] == iy["replay_fingerprint"],
              "并发前两室先各自重放：同一结算指纹一致（两份现有表核同一结算）")
    use_j = desk.record_usage(d["derived_id"], jia, "settlement_verify", "replay_readonly",
                             bundle_root=pkg_j, note="并发收件前甲室核结算留痕")
    use_y = desk.record_usage(d["derived_id"], yi, "settlement_verify", "replay_readonly",
                             bundle_root=pkg_y, note="并发收件前乙室核结算留痕")

    def claim_once(args: tuple[str, str, str]) -> dict[str, Any]:
        lab, key, tag = args
        return desk.sign_out("P-RACE", lab, idempotency_key=key, note=f"并发重复领 {tag}")

    tasks = [(jia, f"race-jia-{i}", f"J{i}") for i in range(6)] + \
            [(yi, f"race-yi-{i}", f"Y{i}") for i in range(6)]
    # 打乱提交顺序，模拟两间同时收件
    import random
    random.Random(2407).shuffle(tasks)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(claim_once, tasks))

    granted = [o for o in outcomes if o["outcome"] == "GRANTED"]
    pending = [o for o in outcomes if o["outcome"] == "PENDING"]
    rejected = [o for o in outcomes if o["outcome"] == "REJECTED"]
    chk.check(len(granted) == 1 and len(pending) == 11 and len(rejected) == 0,
              f"并发裁定结果：GRANTED={len(granted)}（应 1）、PENDING={len(pending)}（应 11）、"
              f"REJECTED={len(rejected)}（应 0）——文件锁+原子台账保证不双发")
    winner = granted[0]
    wlab, wclm = winner["claim"]["lab_id"], winner["claim"]["claim_id"]
    chk.kv(winner_lab=wlab, winner_claim=wclm,
           quota_after=winner["project"]["quota_remaining"],
           applications=len(desk.list_applications("P-RACE")),
           claims=len(desk.list_claims("P-RACE")))
    chk.check(desk.quota_view(desk.get_project("P-RACE"))["quota_signed_out"] == 1
              and len(desk.list_claims("P-RACE")) == 1,
              "台账不变量：额度只签出 1 单位、课题下只有 1 张 CLM 工单；12 次收件各有 APP 号")

    # 幂等重试：中签室用同一键重复领 -> 原签出，不二次耗额
    retry = desk.sign_out("P-RACE", wlab, idempotency_key=winner["claim"]["idempotency_key"])
    chk.check(retry["outcome"] == "GRANTED" and retry.get("idempotent") is True
              and retry["claim"]["claim_id"] == wclm,
              "中签室同键重复提交被幂等吸收，返回同一 CLM（并发重复领的收件去重）")
    # 落败室换新键再领 -> 仍 PENDING
    loser_lab = yi if wlab == jia else jia
    again = desk.sign_out("P-RACE", loser_lab, idempotency_key=f"race-loser-after-{loser_lab}")
    chk.check(again["outcome"] == "PENDING" and again["project"]["quota_remaining"] == 0,
              "落败室事后再申请仍为 PENDING，剩余份额持续为 0")

    # 中签室完成唯一续算（把并发前的核结算用途转为 CONSUMED 链）
    wuse = use_j["usage_id"] if wlab == jia else use_y["usage_id"]
    wpkg = pkg_j if wlab == jia else pkg_y
    res = desk.complete_continuation(wclm, wpkg, usage_id=wuse,
                                     note="幕4：并发胜出研究室完成一次续算")
    chk.check(res["settlement"]["filled_lots"] == 5 and res["result_id"] == "CTN-0001",
              f"并发胜出方 {wlab} 续算落果 {res['result_id']}：五手、额 109，追踪链完整")

    # 一张落败申请的查询：为何待办 + 还剩多少
    pend_app = pending[0]["application"]
    detail = desk.application_detail(pend_app["application_id"])
    chk.check(detail["application"]["status"] == "PENDING"
              and detail["application"]["blocked_by_claim"] == wclm
              and detail["project"]["quota_remaining"] == 0,
              f"落败申请 {pend_app['application_id']} 可查：待办于 {wclm}/{wlab}，剩余份额 0")
    chk.say("  · 并发收件安排：12 次领取各生成 APP 收件号；临界区串行裁定，"
            "唯一 GRANTED 转 CLM 续算工单，其余 11 张转 PENDING 待办票并回指中签 CLM；"
            "同键重试幂等。代价：落败室本次无续算结果，需等授权转交或归档台追加名额。")
    return {"desk": desk, "winner_lab": wlab, "winner_claim": wclm, "result": res,
            "pending_app": pend_app, "outcomes": outcomes}


# ---------------- 幕 5：方案 B 备走——集中发包 + 授权转交 ----------------

def act5_transfer(chk: Checker, work: str, source: str) -> dict[str, Any]:
    chk.head("幕 5｜另一种合法安排（方案 B 备走）：经确认研究室集中发包，授权转交另一室执行")
    base = os.path.join(work, "act5")
    desk = ArchiveDesk(os.path.join(base, "desk")).init()
    jia, yi = "LAB-JIA", "LAB-YI"
    desk.register_lab(jia, "经确认的集中发包研究室")
    desk.register_lab(yi, "等待授权转交的研究室")
    d = desk.make_derived_from_receipt(source, "RCPT-0001", project_id="P-TR")
    desk.register_project("P-TR", title="集中发包+授权转交", quota_total=1,
                           allowed_labs=[jia, yi], derived_id=d["derived_id"])
    pkg_j = os.path.join(base, "pkg", jia)
    pkg_y = os.path.join(base, "pkg", yi)
    desk.pack_bundle(source, pkg_j, package_id="PKG-ACT5-JIA", intended_lab=jia, force=True)
    desk.pack_bundle(source, pkg_y, package_id="PKG-ACT5-YI", intended_lab=yi, force=True)

    out = desk.sign_out("P-TR", jia, idempotency_key="act5-jia-right",
                        note="甲室作为确认中枢签出唯一续算权，拟集中发包")
    clm = out["claim"]["claim_id"]
    desk.record_usage(d["derived_id"], jia, "central_distribution", "distribute",
                       bundle_root=pkg_j, claim_id=clm, note="甲室集中发包并记录两站使用方式")
    trf = desk.transfer_claim(clm, from_lab=jia, to_lab=yi,
                              reason="经教研处确认：甲室集中发包，续算权授权转交乙室执行")
    chk.check(trf["transfer_id"] == "TRF-0001" and desk.get_claim(clm)["lab_id"] == yi,
              f"授权转交 {trf['transfer_id']}：{jia} -> {yi}；签出单 {clm} 归属变更为 {yi}")

    # 原室用自己的包执行 -> 包归属与签出归属不符，被收件安排拒绝
    mismatch = None
    try:
        desk.complete_continuation(clm, pkg_j, note="转交后甲室仍尝试用甲包执行")
    except DeskError as exc:
        mismatch = str(exc)
    chk.check(mismatch is not None and "指定给" in mismatch,
              "转交后原室包与签出归属不符：续算被拒（收件安排保证结果只由获准室落）")

    # 受让室用本室包完成
    res = desk.complete_continuation(clm, pkg_y, note="乙室凭授权转交使用本室包完成一次续算")
    chk.check(res["lab_id"] == yi and res["settlement"]["filled_lots"] == 5,
              f"受让室 {yi} 凭 TRF 用本室原样本完成续算 {res['result_id']}（五手/额109）")
    track = desk.tracking("P-TR")["projects"][0]
    chk.check(len(track["transfers"]) == 1 and track["claims"][0]["status"] == "COMPLETED"
              and any(u["purpose"] == "central_distribution" for u in track["usages"]),
              "追踪链保留转交记录与甲室集中发包用途；续算追踪明确显示实际获准执行室")
    return {"desk": desk, "transfer": trf, "result": res}


# ---------------- 报告与入口 ----------------

def _render_report(chk: Checker, work: str, acts: dict[str, Any]) -> str:
    act1 = acts.get("act1") if isinstance(acts.get("act1"), dict) else {}
    der1 = act1.get("derived") or {}
    src_tbl = der1.get("source_table", {}) if isinstance(der1, dict) else {}
    sha1 = (src_tbl.get("sha256") or "—")[:16]
    fp1 = (act1.get("fingerprint") or "—")[:16]
    ct1 = (act1.get("result") or {}).get("result_id", "CTN-0001")
    rcpt6 = ((act1.get("result") or {}).get("bundle_receipt") or {}).get("receipt_id", "RCPT-0006")
    out: list[str] = []
    out.append("# 两室续算归档剧本报告 · 同一张纸面回单的两份归档包")
    out.append("")
    out.append(f"- 生成时间：{now_iso()}")
    out.append(f"- 剧本工作区：`{work}`；原库骨架（只读旧研究数据）：`{DEFAULT_SOURCE_ROOT}`")
    out.append("")
    out.append("## 开门问题：两边可以接着算几次？")
    out.append("")
    out.append("**额度承载的续算，两间室合计只能签出 1 次**（同一来源课题、同一归档窗口，"
               "题面终局只剩一份续算额度）。两室各自对派生记录的**只读重放、结算核对、审计回查**"
               "不受额度限制、可多次进行且全部留痕；但只有实际获准的一间室能用包内原样本"
               "完成一次续算并落结果，额度同步耗减为 0。")
    out.append("")
    out.append("## 本次自行完成的安排（方案 A：分具名派生用途 + 两站使用记录）")
    out.append("")
    out.append(f"- 归档台为 RCPT-0001 所用 `LESSON-4BEAT R1` 生成 `{der1.get('derived_id','DER-0001')}`："
               f"钉住原桌面表 sha256 `{sha1}…`，可 `desk derived replay` 实际重放出 "
               f"`hedgebook.research_input/v1`（两包指纹一致 `{fp1}…`，C=5/S=6）。")
    out.append(f"- 甲室 `LAB-JIA` 具名用途 `continuation_input/consume`（USE-0001），"
               f"凭真实使用记录合法签出 `CLM-0001`，用甲包原样本续算落 `{ct1}` → "
               f"包内 `{rcpt6}`：**SELL 5（3@22.00+2@21.50），额 109.00，净卖 0→5，差 0**，"
               "与纸面 RCPT-0001 核同一结算；价带交叉核对一致。")
    out.append("- 乙室 `LAB-YI` 具名用途 `settlement_verify/replay_readonly`（USE-0002），"
               "只核结算；其同来源申请 `APP-0002` 签出裁定 `PENDING`，可查原因 "
               "`QUOTA_ALREADY_SIGNED_OUT`（阻塞于 CLM-0001/甲室）与剩余份额 **0/1**。")
    out.append("- 幕 4 并发 12 路重复领：恰好 1 GRANTED / 11 PENDING；每路有 APP 收件号，"
               "文件锁+线程锁+原子台账串行；同键幂等；落败方查询路径 "
               "`desk app show <APP-ID>`。")
    out.append("- 幕 2 跨版本：R1 派生请求 R2 被 `CROSS_VERSION_SOURCE_TABLE` 拦截；"
               "为 R2（RCPT-0002/0003 真实使用）另立 `DER-0002` 窗口后续算，复现"
               "“目标 9、只能卖 6、差 3”。")
    out.append("- 幕 3：`LAB-NO` 被单独关闭新名额开关后，重放/核结算照常，领新名额"
               " `REJECTED: LAB_NEW_QUOTA_NOT_GRANTED` 且额度不动；对照室正常中签。")
    out.append("- 幕 5 备走方案 B：`TRF-0001` 把未执行的 CLM 由甲室转交乙室，"
               "乙室用本室包落 CTN；甲包因归属不符被拒。")
    out.append("")
    out.append("## 已办续算追踪链（可回查）")
    out.append("")
    out.append("```")
    out.append("纸面回单 RCPT-0001（/workspace/hedgebook_demo，不可变）")
    out.append("  └─ 派生 DER-0001（原桌面表 sha256 裁定 + ResearchInput 指纹）")
    out.append("       ├─ USE-0001 LAB-JIA continuation_input/consume（幕1/幕4 胜出后 CONSUMED）")
    out.append("       ├─ USE-0002 LAB-YI settlement_verify/replay_readonly")
    out.append("       ├─ APP-xxxx 收件申请（RECEIVED→GRANTED/PENDING/REJECTED）")
    out.append("       ├─ CLM-0001 续算权签出（唯一，额度 1→0；幂等键去重）")
    out.append("       │     └─ CTN-0001 续算结果（归档台 results/，写一次 + 保留义务）")
    out.append("       │             └─ 中签室包内 receipts/RCPT-0006.json（不可变回单）")
    out.append("       │             └─ 包内 continuation_results/CTN-0001.json（结果副本）")
    out.append("       └─ TRF-xxxx 授权转交（仅幕5 方案B）")
    out.append("```")
    out.append("")
    out.append("## 并发重复领的收件安排与代价")
    out.append("")
    out.append("1. **收件**：每次领取先落 `applications/APP-xxxx.json` 取得收件号与时间戳；")
    out.append("2. **裁定**：`sign_out` 在 `project:<id>` 临界区（进程内 RLock + 跨进程 flock）")
    out.append("   内重读台账、查范围/开关/余额、幂等键，再决定 GRANTED/PENDING/REJECTED；")
    out.append("3. **中签**：唯一 GRANTED 生成 `claims/CLM-xxxx` 工单并把 `quota_signed_out+1`，")
    out.append("   申请回写 GRANTED；中签室随后执行一次续算，CTN 回写 COMPLETED；")
    out.append("4. **重复/落败**：其余申请落 PENDING 待办票，记录 `blocked_by_claim/blocked_by_lab`")
    out.append("   与可读原因；同幂等键重试返回原单；")
    out.append("5. **代价**：落败研究室本次不能落续算结果、份额为 0；要继续只有两条合法路径——")
    out.append("   等待中签室释放（本剧本未发生）、办理 `desk transfer` 授权转交，或由归档台")
    out.append("   追加新的课题名额；中签室则承担结果不可变、谱系可回查、保留期 365 天的义务。")
    out.append("")
    out.append("## 复现命令")
    out.append("```bash")
    out.append("bash /workspace/run_continuation.sh          # 新测试 + 迁移复现 + 本剧本")
    out.append(f"python3 -m hedgebook.cli desk scenario --work-root {work}")
    out.append(f"python3 -m hedgebook.cli desk tracking --root {os.path.join(work, 'act1', 'desk')}")
    out.append("python3 -m hedgebook.cli desk app show APP-0002 --root "
               f"{os.path.join(work, 'act1', 'desk')}")
    out.append("python3 known_issues/transfer.py            # 随包回放合法迁移不断链")
    out.append("```")
    out.append("")
    out.append("## 检查结果")
    out.append("")
    out.append(f"- 检查项 {len(chk.checks)} 条；失败 {len(chk.failures)} 条。")
    for c in chk.checks:
        out.append(f"  - {'✅' if c['ok'] else '❌'} {c['msg']}")
    out.append("")
    return "\n".join(out)


def run_continuation_scenario(
    work_root: str = DEFAULT_WORK_ROOT,
    source_root: str = DEFAULT_SOURCE_ROOT,
    *,
    fresh: bool = True,
    workers: int = 12,
) -> dict[str, Any]:
    work = os.path.abspath(work_root)
    if fresh and os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(work, exist_ok=True)
    chk = Checker()
    chk.say("=" * 78)
    chk.say("  归档台 · 两室续算额度剧本：同一张纸面回单跟着两份归档包寄走")
    chk.say(f"  工作区: {work}")
    chk.say(f"  原库:   {source_root}（旧研究数据保留在原库骨架，只读）")
    chk.say("=" * 78)

    source = ensure_source(source_root, chk)
    acts: dict[str, Any] = {}
    for name, fn in [
        ("act1", lambda: act1_legal_success(chk, work, source)),
        ("act2", lambda: act2_cross_version(chk, work, source)),
        ("act3", lambda: act3_lab_quota_denied(chk, work, source)),
        ("act4", lambda: act4_concurrent_race(chk, work, source, workers)),
        ("act5", lambda: act5_transfer(chk, work, source)),
    ]:
        try:
            acts[name] = fn()
        except Exception as exc:  # 一幕异常不拖垮整份报告
            chk.check(False, f"{name} 执行异常: {type(exc).__name__}: {exc}")
            import traceback
            chk.say(traceback.format_exc())
            acts[name] = {"error": repr(exc)}

    report_path = os.path.join(work, "CONTINUATION_REPORT.md")
    report_text = _render_report(chk, work, acts)
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write(report_text)
    # 仅在显式要求（如一键脚本跑正式工作区）时，在 /workspace 顶层留一份指引副本；
    # 测试用临时工作区运行不会覆盖正式报告。
    if os.environ.get("HEDGEBOOK_WRITE_TOP_REPORT") == "1":
        try:
            with open("/workspace/CONTINUATION_REPORT.md", "w", encoding="utf-8") as fh:
                fh.write(report_text)
        except OSError:
            pass

    chk.head("剧本结束")
    chk.say(f"  检查 {len(chk.checks)} 条，失败 {len(chk.failures)} 条")
    chk.say(f"  报告: {report_path}")
    if chk.failures:
        chk.say(f"  失败项: {chk.failures}")
    return {
        "work_root": work,
        "report_path": report_path,
        "checks": chk.checks,
        "checks_failed": chk.failures,
        "acts": {k: {kk: vv for kk, vv in v.items() if kk in ("winner_lab", "winner_claim")}
                 for k, v in acts.items() if isinstance(v, dict)},
    }


if __name__ == "__main__":
    summary = run_continuation_scenario(
        work_root=sys.argv[1] if len(sys.argv) > 1 else DEFAULT_WORK_ROOT,
        source_root=sys.argv[2] if len(sys.argv) > 2 else DEFAULT_SOURCE_ROOT,
    )
    sys.exit(1 if summary["checks_failed"] else 0)
