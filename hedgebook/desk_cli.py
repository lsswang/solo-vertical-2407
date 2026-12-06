"""`python -m hedgebook.cli desk ...` 归档台命令组。

覆盖题面后半段的全部可操作入口：建账/登记研究室、为已使用时段版本生成派生记录、
按包重放 ResearchInput、打包可迁移归档包、登记具名用途、原子签出续算权、
续算落果、申请待办查询、授权转交、追踪总览与完整剧本。

命令采用与主 CLI 一致的两级子命令风格，例如：
  desk lab add / desk derived replay / desk usage add / desk app show。
"""
from __future__ import annotations

import argparse
import functools
import json
import os
import sys
from typing import Any

from .archive_desk import (
    ArchiveDesk,
    DeskError,
    bootstrap_source_project,
    desk_json,
    desk_overview_text,
)
from .domain import dumps

DESK_DEFAULT_ROOT = "/workspace/archive_desk"
DEMO_SOURCE_ROOT = "/workspace/hedgebook_demo"

PURPOSE_CHOICES = ["settlement_verify", "continuation_input", "audit_trace", "central_distribution"]
MODE_CHOICES = ["replay_readonly", "consume", "distribute"]


def _safe(fn):
    @functools.wraps(fn)
    def wrapper(args: argparse.Namespace) -> int:
        try:
            return int(fn(args) or 0)
        except DeskError as exc:
            print(f"[desk] 业务拒绝：{exc}", file=sys.stderr)
            return 2
        except FileNotFoundError as exc:
            print(f"[desk] 找不到记录/文件：{exc}", file=sys.stderr)
            return 2
    return wrapper


def _desk(args: argparse.Namespace) -> ArchiveDesk:
    return ArchiveDesk(args.root).init()


def _csv(text: str | None) -> list[str]:
    return [x.strip() for x in (text or "").split(",") if x.strip()]


def _lab_names(text: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in _csv(text):
        if "=" in item:
            k, v = item.split("=", 1)
            out[k.strip()] = v.strip()
    return out


# ---------------- 基础建账 ----------------

@_safe
def cmd_desk_init(args: argparse.Namespace) -> int:
    d = _desk(args)
    print(f"归档台已初始化: {d.root}")
    print("目录: labs/ projects/ derived/ usages/ applications/ claims/ results/ transfers/ locks/")
    return 0


@_safe
def cmd_desk_lab_add(args: argparse.Namespace) -> int:
    d = _desk(args)
    lab = d.register_lab(
        args.id, args.name,
        allowed_new_quota=not args.no_new_quota,
        scope_projects=_csv(args.scope) or None, note=args.note or "")
    print(f"研究室已登记: {lab['lab_id']}（{lab['name']}） 可领新名额={lab['allowed_new_quota']}")
    return 0


@_safe
def cmd_desk_lab_quota(args: argparse.Namespace) -> int:
    d = _desk(args)
    allowed = True if args.allow else False if args.deny else None
    if allowed is None:
        raise DeskError("需要 --allow 或 --deny 之一")
    lab = d.set_lab_new_quota(args.id, allowed, args.reason or "")
    print(f"研究室 {args.id} 的新课题名额开关 -> allowed_new_quota={allowed}"
          + (f"（原因：{args.reason}）" if args.reason else ""))
    print("说明：该开关只限制领取【新的】课题名额；派生记录重放、结算核对与审计回查不受影响。")
    return 0


@_safe
def cmd_desk_lab_list(args: argparse.Namespace) -> int:
    d = _desk(args)
    for l in d.list_labs():
        scope = l.get("scope_projects") or "全部课题"
        print(f"{l['lab_id']:12s} {l.get('name',''):24s} 新名额={'允许' if l.get('allowed_new_quota', True) else '禁止'} 范围={scope}")
    return 0


@_safe
def cmd_desk_project_register(args: argparse.Namespace) -> int:
    d = _desk(args)
    p = d.register_project(
        args.project_id, title=args.title or args.project_id,
        quota_total=args.quota, allowed_labs=_csv(args.labs), note=args.note or "")
    print(f"课题名额台账已建: {p['project_id']} 总额度={p['quota_total']} 范围={p['allowed_labs']}")
    return 0


@_safe
def cmd_desk_project_show(args: argparse.Namespace) -> int:
    d = _desk(args)
    p = d.get_project(args.project_id)
    if args.json:
        print(dumps({"project": p, "quota": d.quota_view(p)}))
    else:
        q = d.quota_view(p)
        print(f"课题 {p['project_id']}｜{p.get('title','')}")
        print(f"  状态={p['status']}  名额：总 {q['quota_total']} / 已签出 {q['quota_signed_out']} / 剩余 {q['quota_remaining']}")
        print(f"  研究室范围={p.get('allowed_labs')}  钉住派生={p.get('derived_id')}")
        print(f"  结果保留义务={json.dumps(p.get('retention', {}), ensure_ascii=False)}")
        if p.get("source"):
            print(f"  来源={json.dumps(p['source'], ensure_ascii=False)}")
    return 0


@_safe
def cmd_desk_projects(args: argparse.Namespace) -> int:
    d = _desk(args)
    for p in d.list_projects():
        q = d.quota_view(p)
        print(f"{p['project_id']:20s} {p['status']:10s} {q['shares_text']} 范围={p.get('allowed_labs')}")
    return 0


@_safe
def cmd_desk_bootstrap(args: argparse.Namespace) -> int:
    """一站式合法承接建账（正常例入口）。"""
    labs = _csv(args.labs)
    if len(labs) < 2:
        raise DeskError("bootstrap 至少需要两间研究室，用 --labs LAB-JIA,LAB-YI")
    out = bootstrap_source_project(
        args.root, source_root=args.source_root, receipt_id=args.receipt,
        project_id=args.project_id, title=args.title or args.project_id,
        allowed_labs=labs, lab_names=_lab_names(args.lab_names),
        quota_total=args.quota, note=args.note or "")
    d, p, der = out["desk"], out["project"], out["derived"]
    print(f"归档台建账完成: {d.root}")
    print(f"  课题 {p['project_id']}：额度 {p['quota_total']}，研究室范围 {p['allowed_labs']}")
    print(f"  派生记录 {der['derived_id']}：{der['subject']['period']} "
          f"（使用回单 {der['subject']['usage_receipt_ids']}）")
    print(f"  原桌面表 sha256={der['source_table']['sha256']}")
    print("下一步：")
    print(f"  python -m hedgebook.cli desk pack --source-root {args.source_root} "
          f"--out <包目录> --lab {labs[0]} --root {args.root}")
    print(f"  python -m hedgebook.cli desk claim --project {p['project_id']} --lab {labs[0]} --root {args.root}")
    return 0


# ---------------- 派生记录 / 重放 ----------------

@_safe
def cmd_desk_derived_make(args: argparse.Namespace) -> int:
    d = _desk(args)
    der = d.make_derived_from_receipt(args.source_root, args.receipt,
                                      project_id=args.project or None, note=args.note or "")
    print(f"派生记录已生成: {der['derived_id']}")
    print(f"  时段: {der['subject']['period']}")
    print(f"  已使用回单: {der['subject']['usage_receipt_ids']}")
    print(f"  原桌面表: {der['source_table']['table_path']}（定位={der['source_table']['resolve_how']}）")
    print(f"  sha256={der['source_table']['sha256']}  C={der['source_table']['co_movement']} "
          f"S={der['source_table']['y_ss']}  逐项={der['source_table']['term_count']}")
    return 0


@_safe
def cmd_desk_derived_list(args: argparse.Namespace) -> int:
    d = _desk(args)
    for x in d.list_derived():
        print(f"{x['derived_id']}  {x['subject']['day_id']:20s} R{x['subject']['revision']}  "
              f"使用回单={x['subject']['usage_receipt_ids']}  sha={x['source_table']['sha256'][:16]}…  "
              f"project={x.get('project_id') or '-'}")
    return 0


@_safe
def cmd_desk_derived_show(args: argparse.Namespace) -> int:
    d = _desk(args)
    x = d.get_derived(args.derived_id)
    print(dumps(x, indent=2) if args.json else json.dumps(x, ensure_ascii=False, indent=2))
    return 0


@_safe
def cmd_desk_derived_replay(args: argparse.Namespace) -> int:
    d = _desk(args)
    inp = d.replay_derived(
        args.derived_id, bundle_root=args.bundle or None,
        target_revision=args.rev, allow_cross_version=args.allow_cross)
    text = dumps(inp, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(f"ResearchInput 已重放写出: {args.out}（schema={inp['schema']}）", file=sys.stderr)
        print(f"fingerprint={inp['replay_fingerprint']}", file=sys.stderr)
    else:
        print(text)
        print(f"\n[replay] schema={inp['schema']} fingerprint={inp['replay_fingerprint']} "
              f"C={inp['co_movement']} S={inp['y_ss']} 项={len(inp['overlap_terms'])}", file=sys.stderr)
    return 0


# ---------------- 归档包 ----------------

@_safe
def cmd_desk_pack(args: argparse.Namespace) -> int:
    d = _desk(args)
    m = d.pack_bundle(args.source_root, args.out, package_id=args.package_id,
                      intended_lab=args.lab, force=args.force)
    print(f"归档包已打包: {args.out}")
    print(f"  package_id={m['package_id']} 指定研究室={m.get('intended_lab') or '-'}")
    print(f"  同版表 {len(m['same_version_tables'])} 个；清单文件 PACKAGE_MANIFEST.json / PACKAGE_README.md")
    for t in m["same_version_tables"]:
        print(f"    - {t['day_id']} R{t['revision']} sha={t['sha256'][:16]}… {t['table_relpath']}")
    return 0


@_safe
def cmd_desk_package_verify(args: argparse.Namespace) -> int:
    d = _desk(args)
    r = d.verify_package(args.bundle)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0 if r["ok"] else 1


# ---------------- 具名用途 / 承接资格 ----------------

@_safe
def cmd_desk_usage_add(args: argparse.Namespace) -> int:
    d = _desk(args)
    u = d.record_usage(args.derived, args.lab, args.purpose, args.mode,
                       bundle_root=args.bundle or None, claim_id=args.claim or None,
                       note=args.note or "")
    print(f"具名派生用途已登记: {u['usage_id']} {u['lab_id']} {u['purpose']}/{u['mode']} "
          f"-> {u['derived_id']}（状态={u['status']}）")
    return 0


@_safe
def cmd_desk_usage_list(args: argparse.Namespace) -> int:
    d = _desk(args)
    for u in d.list_usages(lab_id=args.lab, derived_id=args.derived):
        print(f"{u['usage_id']} {u['created_at']} {u['lab_id']:10s} {u['purpose']:18s} "
              f"{u['mode']:16s} {u['status']:8s} {u['derived_id']} claim={u.get('claim_id') or '-'}")
    return 0


@_safe
def cmd_desk_succession(args: argparse.Namespace) -> int:
    d = _desk(args)
    s = d.succession_status(args.project, args.lab)
    print(json.dumps(s, ensure_ascii=False, indent=2))
    return 0 if s["eligible_for_continuation"] else 3


# ---------------- 申请 / 签出 / 续算 / 查询 / 转交 / 追踪 ----------------

@_safe
def cmd_desk_claim(args: argparse.Namespace) -> int:
    d = _desk(args)
    out = d.sign_out(args.project, args.lab, idempotency_key=args.key,
                      application_id=args.app, note=args.note or "")
    if args.json:
        print(dumps(out, indent=2))
    else:
        o = out["outcome"]
        print(f"签出裁定: {o}" + ("（幂等重试，返回原签出）" if out.get("idempotent") else ""))
        a = out["application"]
        print(f"  收件申请: {a['application_id']} [{a['status']}] {a['lab_id']}")
        if o == "GRANTED":
            c = out["claim"]
            print(f"  续算权签出: {c['claim_id']} -> {c['lab_id']}（额度单位 1）")
            print(f"  剩余份额: {out['project']['quota_remaining']}/{out['project']['quota_total']}")
            print(f"  执行: python -m hedgebook.cli desk continue --claim {c['claim_id']} --bundle <本室包目录> --root {args.root}")
        else:
            print(f"  原因码: {out.get('reason')}")
            print(f"  待办说明: {a.get('pending_explanation') or a.get('rejection_explanation')}")
            print(f"  查询: python -m hedgebook.cli desk app show {a['application_id']} --root {args.root}")
    return 0


@_safe
def cmd_desk_continue(args: argparse.Namespace) -> int:
    d = _desk(args)
    r = d.complete_continuation(
        args.claim, args.bundle, seat_id=args.seat, derived_id=args.derived,
        usage_id=args.usage, exposure=args.exposure, target_revision=args.rev,
        note=args.note or "")
    if args.json:
        print(dumps(r, indent=2))
    else:
        s = r["settlement"]
        print(f"续算完成并落果: {r['result_id']}（签出 {r['claim_id']} / 研究室 {r['lab_id']}）")
        print(f"  研究输入指纹: {r['input_fingerprint']}")
        print(f"  包内回单: {r['bundle_receipt']['receipt_id']}（{r['bundle_root']}）")
        print(f"  结算: {s['status']} {s['side']} 目标={s['target_text']} E={s['x_exposure']} "
              f"成交 {s['filled_lots']} 手 额 {s['total_traded_amount']} "
              f"净卖 {s['net_before']}->{s['net_after']} 差={s.get('unfilled_target_text')}")
        if r.get("sample_crosscheck", {}).get("band_present"):
            cc = r["sample_crosscheck"]
            print(f"  包内价带原样本交叉核对: C/S/乘积一致={cc['c_match'] and cc['s_match'] and cc['products_match']}")
        print(f"  结果副本: {os.path.join(r['bundle_root'], 'continuation_results', r['result_id'] + '.json')}")
        print(f"  保留义务: immutable={r['retention'].get('immutable')} 保留天数={r['retention'].get('retention_days')}")
    return 0


@_safe
def cmd_desk_app_show(args: argparse.Namespace) -> int:
    d = _desk(args)
    detail = d.application_detail(args.app_id)
    if args.json:
        print(dumps(detail, indent=2))
    else:
        print(detail["answer"])
        a = detail["application"]
        print(f"  申请 {a['application_id']} 状态={a['status']} 研究室={a['lab_id']} "
              f"项目={a['project_id']}")
        q = detail["project"]
        print(f"  名额份额: 总 {q['quota_total']} 已签出 {q['quota_signed_out']} 剩余 {q['quota_remaining']}")
        if detail.get("blocked_claim"):
            c = detail["blocked_claim"]
            print(f"  阻塞签出: {c['claim_id']} 归属 {c['lab_id']} 状态={c['status']} 结果={c.get('result_id') or '-'}")
    return 0


@_safe
def cmd_desk_apps(args: argparse.Namespace) -> int:
    d = _desk(args)
    for a in d.list_applications(args.project):
        print(f"{a['application_id']} {a['received_at']} {a['project_id']:16s} {a['lab_id']:10s} "
              f"{a['status']:8s} {a.get('blocked_reason') or a.get('claim_id') or ''}")
    return 0


@_safe
def cmd_desk_transfer(args: argparse.Namespace) -> int:
    d = _desk(args)
    t = d.transfer_claim(args.claim, from_lab=args.from_lab, to_lab=args.to_lab,
                         reason=args.reason or "")
    print(f"授权转交已办理: {t['transfer_id']} {t['from_lab']} -> {t['to_lab']}（签出 {t['claim_id']}）")
    print("受让室现在可用本室归档包执行 `desk continue --claim ... --bundle <受让室包>`。")
    return 0


@_safe
def cmd_desk_tracking(args: argparse.Namespace) -> int:
    d = _desk(args)
    tracking = d.tracking(args.project)
    if args.json:
        print(dumps(tracking, indent=2))
    else:
        print(desk_overview_text(tracking) or "（归档台还没有课题台账）")
    return 0


@_safe
def cmd_desk_scenario(args: argparse.Namespace) -> int:
    from .continuation_demo import run_continuation_scenario
    summary = run_continuation_scenario(
        work_root=args.work_root, source_root=args.source_root,
        fresh=not args.keep, workers=args.workers)
    print(f"\n[desk] 续算剧本完成：{len(summary.get('checks', []))} 项检查，"
          f"失败 {len(summary.get('checks_failed', []))} 项")
    print(f"[desk] 报告: {summary.get('report_path')}")
    return 0 if not summary.get("checks_failed") else 1


def register_desk_commands(subparsers: argparse._SubParsersAction) -> None:
    sp = subparsers.add_parser("desk", help="归档台：派生记录 / 具名用途 / 两室续算额度 / 并发签出 / 转交")
    dsub = sp.add_subparsers(dest="desk_cmd", required=True)

    def leaf(parent: argparse._SubParsersAction, name: str, fn, *,
             root_default: str = DESK_DEFAULT_ROOT, help: str = "") -> argparse.ArgumentParser:
        q = parent.add_parser(name, help=help)
        q.add_argument("--root", default=root_default, help="归档台根目录（台账所在）")
        q.set_defaults(func=fn)
        return q

    # ---- 扁平叶子命令（参数在下方统一补充） ----
    leaf(dsub, "init", cmd_desk_init, help="初始化归档台骨架")
    leaf(dsub, "projects", cmd_desk_projects, help="列出课题与剩余份额")
    leaf(dsub, "bootstrap", cmd_desk_bootstrap, help="一站式合法承接建账（派生+课题+两室）")
    leaf(dsub, "claim", cmd_desk_claim, help="并发安全地签出一次续算权（两室只中一个）")
    leaf(dsub, "continue", cmd_desk_continue, help="中签室用包内原样本完成一次续算并落果")
    leaf(dsub, "apps", cmd_desk_apps, help="列出同来源申请")
    leaf(dsub, "transfer", cmd_desk_transfer, help="经确认研究室把未执行续算权授权转交另一室")
    leaf(dsub, "tracking", cmd_desk_tracking, help="已办续算全链追踪")
    leaf(dsub, "scenario", cmd_desk_scenario,
         root_default="/workspace/continuation_walkthrough",
         help="跑两室续算完整剧本（正常例/跨版本/禁名额/并发/转交）")
    leaf(dsub, "succession", cmd_desk_succession, help="按真实使用记录判定承接资格")

    # ---- desk lab ... ----
    lab = dsub.add_parser("lab", help="研究室登记与新名额开关")
    lsub = lab.add_subparsers(dest="lab_cmd", required=True)
    q = leaf(lsub, "add", cmd_desk_lab_add, help="登记一间研究室")
    q.add_argument("--id", required=True)
    q.add_argument("--name", default=None)
    q.add_argument("--no-new-quota", action="store_true", help="该室不得领取新课题名额（只读仍可用）")
    q.add_argument("--scope", default=None, help="全局课题范围，逗号分隔（默认全部）")
    q.add_argument("--note", default="")
    q = leaf(lsub, "quota", cmd_desk_lab_quota, help="拨动研究室新名额开关")
    q.add_argument("--id", required=True)
    g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--allow", action="store_true")
    g.add_argument("--deny", action="store_true")
    q.add_argument("--reason", default="")
    leaf(lsub, "list", cmd_desk_lab_list, help="列出研究室与名额开关")

    # ---- desk project ... ----
    proj = dsub.add_parser("project", help="课题名额台账")
    psub = proj.add_subparsers(dest="project_cmd", required=True)
    q = leaf(psub, "register", cmd_desk_project_register, help="登记同来源课题名额台账")
    q.add_argument("--project-id", required=True)
    q.add_argument("--title", default=None)
    q.add_argument("--quota", type=int, default=1)
    q.add_argument("--labs", required=True, help="研究室范围，逗号分隔")
    q.add_argument("--note", default="")
    q = leaf(psub, "show", cmd_desk_project_show)
    q.add_argument("project_id")
    q.add_argument("--json", action="store_true")

    # ---- desk derived ... ----
    der = dsub.add_parser("derived", help="派生记录与按包重放")
    desub = der.add_subparsers(dest="derived_cmd", required=True)
    q = leaf(desub, "make", cmd_desk_derived_make, help="为已使用时段+版本生成派生记录")
    q.add_argument("--source-root", default=DEMO_SOURCE_ROOT)
    q.add_argument("--receipt", required=True)
    q.add_argument("--project", default=None)
    q.add_argument("--note", default="")
    leaf(desub, "list", cmd_desk_derived_list)
    q = leaf(desub, "show", cmd_desk_derived_show)
    q.add_argument("derived_id")
    q.add_argument("--json", action="store_true")
    q = leaf(desub, "replay", cmd_desk_derived_replay, help="按原桌面表重放下游可辨认 ResearchInput")
    q.add_argument("derived_id")
    q.add_argument("--bundle", default=None, help="在指定归档包内重放（缺省用原库位置）")
    q.add_argument("--rev", type=int, default=None, help="目标修订号（跨版本需 --allow-cross）")
    q.add_argument("--allow-cross", action="store_true")
    q.add_argument("--out", default=None, help="把 ResearchInput 写入文件")

    # ---- desk pack / desk package verify ----
    q = leaf(dsub, "pack", cmd_desk_pack, help="把原库打包成可迁移归档包（含清单与同版表指纹）")
    q.add_argument("--source-root", default=DEMO_SOURCE_ROOT)
    q.add_argument("--out", required=True)
    q.add_argument("--package-id", default=None)
    q.add_argument("--lab", default=None, help="指定收件研究室")
    q.add_argument("--force", action="store_true")
    pkg = dsub.add_parser("package", help="归档包校验")
    pkgsub = pkg.add_subparsers(dest="package_cmd", required=True)
    q = leaf(pkgsub, "verify", cmd_desk_package_verify)
    q.add_argument("--bundle", required=True)

    # ---- desk usage ... ----
    use = dsub.add_parser("usage", help="具名派生用途 / 两站使用方式")
    usub = use.add_subparsers(dest="usage_cmd", required=True)
    q = leaf(usub, "add", cmd_desk_usage_add, help="登记具名派生用途")
    q.add_argument("--derived", required=True)
    q.add_argument("--lab", required=True)
    q.add_argument("--purpose", choices=PURPOSE_CHOICES, required=True)
    q.add_argument("--mode", choices=MODE_CHOICES, required=True)
    q.add_argument("--bundle", default=None)
    q.add_argument("--claim", default=None)
    q.add_argument("--note", default="")
    q = leaf(usub, "list", cmd_desk_usage_list)
    q.add_argument("--lab", default=None)
    q.add_argument("--derived", default=None)

    # ---- desk app show ----
    app = dsub.add_parser("app", help="同来源申请查询")
    apsub = app.add_subparsers(dest="app_cmd", required=True)
    q = leaf(apsub, "show", cmd_desk_app_show, help="查申请为何待办、剩余份额")
    q.add_argument("app_id")
    q.add_argument("--json", action="store_true")

    # ---- 扁平命令的参数补充 ----
    q = dsub.choices["bootstrap"]
    q.add_argument("--source-root", default=DEMO_SOURCE_ROOT, help="原库骨架（只读）")
    q.add_argument("--receipt", default="RCPT-0001")
    q.add_argument("--project-id", required=True)
    q.add_argument("--title", default=None)
    q.add_argument("--labs", required=True)
    q.add_argument("--lab-names", default=None, help="如 LAB-JIA=教研甲室,LAB-YI=研究乙室")
    q.add_argument("--quota", type=int, default=1)
    q.add_argument("--note", default="")

    q = dsub.choices["claim"]
    q.add_argument("--project", required=True)
    q.add_argument("--lab", required=True)
    q.add_argument("--key", default=None, help="幂等键（重复提交返回原签出）")
    q.add_argument("--app", default=None, help="已有申请号")
    q.add_argument("--note", default="")
    q.add_argument("--json", action="store_true")

    q = dsub.choices["continue"]
    q.add_argument("--claim", required=True)
    q.add_argument("--bundle", required=True)
    q.add_argument("--seat", default="continuation")
    q.add_argument("--derived", default=None)
    q.add_argument("--usage", default=None)
    q.add_argument("--exposure", type=int, default=None)
    q.add_argument("--rev", type=int, default=None, help="钉住的来源修订号；与派生版本不同即跨版本拦截")
    q.add_argument("--note", default="")
    q.add_argument("--json", action="store_true")

    q = dsub.choices["apps"]
    q.add_argument("--project", default=None)

    q = dsub.choices["transfer"]
    q.add_argument("--claim", required=True)
    q.add_argument("--from", dest="from_lab", required=True)
    q.add_argument("--to", dest="to_lab", required=True)
    q.add_argument("--reason", default="")

    q = dsub.choices["tracking"]
    q.add_argument("--project", default=None)
    q.add_argument("--json", action="store_true")

    q = dsub.choices["scenario"]
    q.add_argument("--work-root", default="/workspace/continuation_walkthrough")
    q.add_argument("--source-root", default=DEMO_SOURCE_ROOT)
    q.add_argument("--keep", action="store_true", help="保留已有工作区（默认重建）")
    q.add_argument("--workers", type=int, default=12)

    q = dsub.choices["succession"]
    q.add_argument("--project", required=True)
    q.add_argument("--lab", required=True)

    return sp
