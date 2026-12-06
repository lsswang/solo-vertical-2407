"""归档台（Archive Desk）：派生记录、两室续算额度与并发签出。

把题面后半段的“归档台 + 续算端”落成纯标准库、可离线运行的本地子系统：

1. **派生记录（DerivedRecord）**：为研究库里“已被回单实际使用过”的对冲时段+版本
   （``(day_id, revision)``）生成带 sha 与来源证据的可回查记录；其
   :meth:`ArchiveDesk.replay_derived` 会**实际读取随包携带的原桌面表**、校验
   sha256、重放出下游可辨认的 ``hedgebook.research_input/v1`` 研究输入。
2. **具名派生用途（DerivedUse）**：每间研究室对同一份派生材料的使用方式都登记留痕
   （核结算 / 续算输入 / 回查 / 集中发包），“能否延续同一课题”按真实使用记录判定。
3. **续算名额（ProjectQuota）**：同一来源课题在一个归档窗口内只有有限份额
   （题面终局为 1 份）；两间独立研究室对同一项目**只签出一次续算权**。
   签出在文件锁 + 线程锁 + 原子台账的临界区内完成，并发重复领只有一个 GRANTED，
   其余同来源申请落为 PENDING（可查待办原因与剩余份额）或 REJECTED（越范围/
   被禁止领新名额）。
4. **续算落果（ContinuationResult）**：中签研究室用包内原样本（桌面表 + 留存价带
   交叉核对）完成一次确定性续算，在本室包内落不可变回单、在归档台落 CTN 结果，
   同步耗掉额度并承担结果保留义务。
5. **授权转交（AuthorizationTransfer）**：集中发包模式下，已签出但未执行的续算权
   可经归档台确认转交另一间室，原室使用记录保留为“集中发包”。

所有产物仍是 JSON/JSONL 文件，事件追加到 ``events.jsonl``，与主库骨架一致。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from .archive import Store, now_iso
from .domain import dumps, load_json, sha256_file, write_json
from .fixtures import lesson_seat_state
from .hedge import issue_from_table
from .research import table_from_band

# ---------- 口径常量 / schema 标记（下游据此辨认） ----------

INPUT_SCHEMA = "hedgebook.research_input/v1"
DERIVED_SCHEMA = "hedgebook.derived_record/v1"
PROJECT_SCHEMA = "hedgebook.continuation_project/v1"
LAB_SCHEMA = "hedgebook.lab/v1"
APPLICATION_SCHEMA = "hedgebook.continuation_application/v1"
CLAIM_SCHEMA = "hedgebook.continuation_claim/v1"
RESULT_SCHEMA = "hedgebook.continuation_result/v1"
USAGE_SCHEMA = "hedgebook.derived_usage/v1"
TRANSFER_SCHEMA = "hedgebook.authorization_transfer/v1"
PACKAGE_MANIFEST_SCHEMA = "hedgebook.package_manifest/v1"

# 申请/签出结局原因码
QUOTA_ALREADY_SIGNED_OUT = "QUOTA_ALREADY_SIGNED_OUT"   # 额度已被同来源的另一次签出耗尽
LAB_OUT_OF_SCOPE = "LAB_OUT_OF_SCOPE"                   # 研究室不在该课题的研究室范围
LAB_NEW_QUOTA_FORBIDDEN = "LAB_NEW_QUOTA_NOT_GRANTED"   # 该室仅被禁止领取新的课题名额
CROSS_VERSION_SOURCE = "CROSS_VERSION_SOURCE_TABLE"     # 派生版本与请求来源表跨版本
DERIVED_SHA_MISMATCH = "DERIVED_TABLE_SHA_MISMATCH"


class DeskError(RuntimeError):
    """归档台业务规则拒绝（调用方应把它转成可读的拒绝信息）。"""


class CrossVersionSource(DeskError):
    """请求的来源表版本与派生记录钉住的版本不一致，且未走版本桥/重新派生。"""


class ClaimStateError(DeskError):
    """签出单状态不允许当前操作（如对已完成签出再次续算）。"""


# ---------- 纯函数：ResearchInput 规范化与指纹 ----------

def canonical_fingerprint(obj: Any) -> str:
    """对规范化核心内容求 sha256，作为“重放输入”的身份指纹。"""
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def build_research_input(
    table: dict[str, Any],
    *,
    derived_id: str | None = None,
    source_locator: dict[str, Any] | None = None,
    replayed_at: str | None = None,
    crossed: bool = False,
    version_bridge: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把原桌面对照表规范化为下游续算端可辨认的研究输入。

    只搬运表内已有的确定性字段（逐项乘积、平方、段坐标），不做任何重算/补价；
    ``replay_fingerprint`` 覆盖全部影响续算口径的核心字段。
    """
    terms = [
        {
            "term_id": t["term_id"],
            "x_segment_id": t["x_segment_id"],
            "y_segment_id": t["y_segment_id"],
            "x_interval": t["x_interval"],
            "y_interval": t["y_interval"],
            "overlap_interval": t["overlap_interval"],
            "overlap_length": t["overlap_length"],
            "x_signed_delta": t["x_signed_delta"],
            "y_signed_delta": t["y_signed_delta"],
            "product": t["product"],
        }
        for t in table.get("overlap_terms", [])
    ]
    squares = [
        {
            "square_id": q["square_id"],
            "y_segment_id": q["y_segment_id"],
            "interval": q["interval"],
            "y_signed_delta": q["y_signed_delta"],
            "square": q["square"],
        }
        for q in table.get("y_square_items", [])
    ]
    segments = [
        {
            "segment_id": s["segment_id"], "contract": s["contract"],
            "interval": s["interval"], "t_prev": s["t_prev"], "t_cur": s["t_cur"],
            "price_prev": s["price_prev"], "price_cur": s["price_cur"],
            "signed_delta": s["signed_delta"],
        }
        for s in table.get("x_segments", []) + table.get("y_segments", [])
    ]
    inp: dict[str, Any] = {
        "schema": INPUT_SCHEMA,
        "input_kind": "segment_comparison_table",
        "consumer": "hedgebook.continuation/v1",
        "derived_id": derived_id,
        "source": source_locator or {},
        "day_id": table["day_id"],
        "day_name": table.get("day_name", table["day_id"]),
        "revision": int(table["revision"]),
        "revision_label": table.get("revision_label", f"R{table['revision']}"),
        "time_unit": table.get("time_unit", "beat"),
        "interval_convention": table.get("interval_convention", "(t_prev, t_cur]"),
        "co_movement": table["co_movement"],
        "y_ss": table["y_ss"],
        "denominator_zero": bool(table["denominator_zero"]),
        "overlap_terms": terms,
        "y_square_items": squares,
        "segments": segments,
        "term_products": [t["product"] for t in terms],
        "replayed_at": replayed_at or now_iso(),
        "cross_version": bool(crossed),
        "version_bridge": version_bridge,
    }
    # 指纹只覆盖影响续算口径的研究内容；source 里的绝对 root/路径是迁移定位信息，
    # 不参与内容指纹——两间室不同包重放同一版本表必须得到同一指纹（可核同一结算）。
    fingerprinted = {
        k: v for k, v in inp.items()
        if k not in ("replayed_at", "source", "replay_fingerprint")
    }
    inp["replay_fingerprint"] = canonical_fingerprint(fingerprinted)
    return inp


def allocate_record_id(directory: str, prefix: str) -> str:
    """按已落盘 ``PREFIX-xxxx.json`` 扫描分配下一个顺序号（与主库 ID 习惯一致）。"""
    best = 0
    if os.path.isdir(directory):
        pat = re.compile(rf"^{re.escape(prefix)}-(\d+)\.json$")
        for name in os.listdir(directory):
            m = pat.match(name)
            if m:
                best = max(best, int(m.group(1)))
    return f"{prefix}-{best + 1:04d}"


# ---------- 并发原语：进程内 RLock + 跨进程 flock ----------

class _LockRegistry:
    _locks: dict[str, threading.RLock] = {}
    _guard = threading.Lock()

    @classmethod
    def get(cls, name: str) -> threading.RLock:
        with cls._guard:
            lk = cls._locks.get(name)
            if lk is None:
                lk = threading.RLock()
                cls._locks[name] = lk
            return lk


@contextmanager
def transaction(locks_dir: str, name: str) -> Iterator[None]:
    """同一名字的临界区：线程间用 RLock 串行，进程间用 flock 串行。"""
    os.makedirs(locks_dir, exist_ok=True)
    tlock = _LockRegistry.get(name)
    tlock.acquire()
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name)
    fh = open(os.path.join(locks_dir, f"{safe}.lock"), "a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()
            tlock.release()


# ---------- 归档台 ----------

class ArchiveDesk:
    def __init__(self, root: str | os.PathLike[str]):
        self.root = os.path.abspath(os.fspath(root))
        self.labs_dir = os.path.join(self.root, "labs")
        self.projects_dir = os.path.join(self.root, "projects")
        self.derived_dir = os.path.join(self.root, "derived")
        self.usages_dir = os.path.join(self.root, "usages")
        self.apps_dir = os.path.join(self.root, "applications")
        self.claims_dir = os.path.join(self.root, "claims")
        self.results_dir = os.path.join(self.root, "results")
        self.transfers_dir = os.path.join(self.root, "transfers")
        self.locks_dir = os.path.join(self.root, "locks")
        self.events_path = os.path.join(self.root, "events.jsonl")
        self.meta_path = os.path.join(self.root, "desk_meta.json")
        self._event_seq: int | None = None

    # ----- 骨架 / 事件 -----
    def init(self) -> "ArchiveDesk":
        for d in [self.root, self.labs_dir, self.projects_dir, self.derived_dir,
                  self.usages_dir, self.apps_dir, self.claims_dir, self.results_dir,
                  self.transfers_dir, self.locks_dir]:
            os.makedirs(d, exist_ok=True)
        if not os.path.exists(self.events_path):
            open(self.events_path, "a", encoding="utf-8").close()
        if not os.path.exists(self.meta_path):
            write_json(self.meta_path, {
                "schema": "hedgebook.archive_desk/v1",
                "created_at": now_iso(),
                "convention": "同一来源课题的续算额度在两室间只签出一次；只读重放不限次",
            })
        self.event("desk_initialized", root=self.root)
        return self

    def event(self, kind: str, **data: Any) -> dict[str, Any]:
        if self._event_seq is None:
            self._event_seq = self._count_events()
        self._event_seq += 1
        rec = {"ts": now_iso(), "seq": self._event_seq, "kind": kind, **data}
        with open(self.events_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def _count_events(self) -> int:
        if not os.path.exists(self.events_path):
            return 0
        n = 0
        with open(self.events_path, "rb") as fh:
            for _ in fh:
                n += 1
        return n

    def read_events(self) -> list[dict[str, Any]]:
        if not os.path.exists(self.events_path):
            return []
        with open(self.events_path, "r", encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    @contextmanager
    def _txn(self, name: str) -> Iterator[None]:
        with transaction(self.locks_dir, name):
            yield

    def _write_json_record(self, directory: str, prefix: str, obj: dict[str, Any],
                           id_key: str) -> tuple[str, str]:
        """分配编号并落盘一条新记录（调用方须已在临界区内或自行保证无并发）。"""
        os.makedirs(directory, exist_ok=True)
        rid = allocate_record_id(directory, prefix)
        obj[id_key] = rid
        path = os.path.join(directory, f"{rid}.json")
        if os.path.exists(path):
            raise FileExistsError(f"归档台记录 {rid} 已存在，拒绝覆盖")
        write_json(path, obj)
        return rid, path

    # ----- 研究室（范围 + 新名额开关） -----
    def lab_path(self, lab_id: str) -> str:
        return os.path.join(self.labs_dir, f"{re.sub(r'[^A-Za-z0-9_.-]+', '_', lab_id)}.json")

    def register_lab(self, lab_id: str, name: str | None = None, *,
                     allowed_new_quota: bool = True,
                     scope_projects: list[str] | None = None, note: str = "") -> dict[str, Any]:
        path = self.lab_path(lab_id)
        if os.path.exists(path):
            return self.get_lab(lab_id)
        lab = {
            "schema": LAB_SCHEMA,
            "lab_id": lab_id,
            "name": name or lab_id,
            "allowed_new_quota": bool(allowed_new_quota),
            "scope_projects": scope_projects,
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "history": [{
                "at": now_iso(), "action": "registered",
                "allowed_new_quota": bool(allowed_new_quota), "note": note,
            }],
            "note": note,
        }
        write_json(path, lab)
        self.event("lab_registered", lab_id=lab_id, name=lab["name"],
                   allowed_new_quota=lab["allowed_new_quota"])
        return lab

    def get_lab(self, lab_id: str) -> dict[str, Any]:
        return load_json(self.lab_path(lab_id))

    def lab_exists(self, lab_id: str) -> bool:
        return os.path.exists(self.lab_path(lab_id))

    def list_labs(self) -> list[dict[str, Any]]:
        if not os.path.isdir(self.labs_dir):
            return []
        return [load_json(os.path.join(self.labs_dir, n))
                for n in sorted(os.listdir(self.labs_dir)) if n.endswith(".json")]

    def set_lab_new_quota(self, lab_id: str, allowed: bool, reason: str = "") -> dict[str, Any]:
        """单独拨动“该研究室能否领取新课题名额”开关（不影响其只读重放/核结算）。"""
        lab = self.get_lab(lab_id)
        lab["allowed_new_quota"] = bool(allowed)
        lab["updated_at"] = now_iso()
        lab.setdefault("history", []).append({
            "at": now_iso(), "action": "set_new_quota_allowed",
            "allowed_new_quota": bool(allowed), "reason": reason,
        })
        write_json(self.lab_path(lab_id), lab)
        self.event("lab_new_quota_flag", lab_id=lab_id, allowed=bool(allowed), reason=reason)
        return lab

    # ----- 课题名额（同来源项目台账） -----
    def project_path(self, project_id: str) -> str:
        return os.path.join(self.projects_dir,
                            f"{re.sub(r'[^A-Za-z0-9_.-]+', '_', project_id)}.json")

    def register_project(
        self,
        project_id: str,
        *,
        title: str,
        quota_total: int = 1,
        allowed_labs: list[str],
        source: dict[str, Any] | None = None,
        derived_id: str | None = None,
        retention: dict[str, Any] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        path = self.project_path(project_id)
        if os.path.exists(path):
            return self.get_project(project_id)
        project = {
            "schema": PROJECT_SCHEMA,
            "project_id": project_id,
            "title": title,
            "status": "OPEN",
            "quota_total": int(quota_total),
            "quota_signed_out": 0,
            "allowed_labs": list(allowed_labs),
            "source": source or {},
            "derived_id": derived_id,
            "retention": retention or {
                "obligation": "result_retention",
                "immutable": True,
                "retention_days": 365,
                "require_lineage": True,
                "storage": "归档台 results/CTN-*.json 与中签室包内 continuation_results/CTN-*.json",
            },
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "note": note,
        }
        write_json(path, project)
        self.event("project_registered", project_id=project_id, quota_total=quota_total,
                   allowed_labs=list(allowed_labs), derived_id=derived_id)
        return project

    def get_project(self, project_id: str) -> dict[str, Any]:
        return load_json(self.project_path(project_id))

    def list_projects(self) -> list[dict[str, Any]]:
        if not os.path.isdir(self.projects_dir):
            return []
        return [load_json(os.path.join(self.projects_dir, n))
                for n in sorted(os.listdir(self.projects_dir)) if n.endswith(".json")]

    def quota_view(self, project: dict[str, Any]) -> dict[str, int]:
        total = int(project["quota_total"])
        signed = int(project.get("quota_signed_out", 0))
        completed = sum(
            1 for c in self.list_claims(project["project_id"]) if c.get("status") == "COMPLETED"
        )
        return {
            "quota_total": total,
            "quota_signed_out": signed,
            "quota_remaining": max(0, total - signed),
            "continuations_completed": completed,
            "shares_text": f"已签出 {signed}/{total}，剩余份额 {max(0, total - signed)}/{total}",
        }

    def _save_project(self, project: dict[str, Any]) -> None:
        project["updated_at"] = now_iso()
        write_json(self.project_path(project["project_id"]), project)

    # ----- 派生记录 -----
    def get_derived(self, derived_id: str) -> dict[str, Any]:
        return load_json(os.path.join(self.derived_dir, f"{derived_id}.json"))

    def list_derived(self) -> list[dict[str, Any]]:
        if not os.path.isdir(self.derived_dir):
            return []
        return [load_json(os.path.join(self.derived_dir, n))
                for n in sorted(os.listdir(self.derived_dir)) if n.endswith(".json")]

    def make_derived_from_receipt(
        self,
        source_root: str | os.PathLike[str],
        receipt_id: str,
        *,
        project_id: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """从原库骨架里一张**已存在的回单**出发，为其使用的时段+版本生成派生记录。

        旧研究数据原样保留在 ``source_root`` 骨架中，本方法只读不写源库。
        """
        src = Store(source_root)
        receipt = src.load_receipt(receipt_id)
        ref = receipt.get("research_ref", {})
        tpath, how, _sha_ok = src.resolve_research_artifact(ref)
        obj = load_json(tpath)
        table = obj.get("table", obj)
        day = table["day_id"]
        rev = int(table["revision"])

        evidence: list[dict[str, Any]] = []
        for r in src.list_receipts():
            rr = r.get("research_ref", {})
            if rr.get("day_id") == day and int(rr.get("revision", -1)) == rev:
                evidence.append({
                    "receipt_id": r["receipt_id"],
                    "order_id": r.get("order_id"),
                    "seat_id": r.get("seat_id"),
                    "status": r.get("status"),
                    "side": r.get("side"),
                    "filled_lots": r.get("filled_lots"),
                    "table_sha256": rr.get("table_sha256"),
                })
        if not evidence:
            raise DeskError(f"时段 {day} R{rev} 没有任何已使用回单，不能为未使用时段生成派生记录")

        actual_sha = sha256_file(tpath)
        try:
            rel = os.path.relpath(os.path.abspath(tpath), src.root)
            table_relpath = None if rel == os.pardir or rel.startswith(os.pardir + os.sep) else rel
        except ValueError:
            table_relpath = None

        # 同一交易日已有派生版本 -> 记录版本谱系（跨版本处置时可回查）
        same_day = [d for d in self.list_derived()
                    if d["subject"]["day_id"] == day and d["derived_id"] != ""]
        lineage = {
            "day_id": day,
            "revisions_derived": sorted({int(d["subject"]["revision"]) for d in same_day} | {rev}),
            "same_day_derived_ids": [d["derived_id"] for d in same_day],
        }

        derived: dict[str, Any] = {
            "schema": DERIVED_SCHEMA,
            "created_at": now_iso(),
            "project_id": project_id,
            "subject": {
                "kind": "used_hedge_period_version",
                "day_id": day,
                "revision": rev,
                "revision_label": table.get("revision_label", f"R{rev}"),
                "period": f"{day} {table.get('revision_label', f'R{rev}')}",
                "usage_receipt_ids": [e["receipt_id"] for e in evidence],
                "usage_evidence": evidence,
            },
            "source_table": {
                "source_root": src.root,
                "origin_receipt_id": receipt_id,
                "table_path": tpath,
                "table_relpath": table_relpath,
                "resolve_how": how,
                "sha256": actual_sha,
                "receipt_ref_sha256": ref.get("table_sha256"),
                "sha_matches_origin_receipt": (
                    ref.get("table_sha256") == actual_sha if ref.get("table_sha256") else None
                ),
                "co_movement": table["co_movement"],
                "y_ss": table["y_ss"],
                "term_count": len(table.get("overlap_terms", [])),
            },
            "replay": {
                "entrypoint": "hedgebook.archive_desk.ArchiveDesk.replay_derived",
                "input_schema": INPUT_SCHEMA,
                "method": (
                    "读取随包/原库中的原桌面 table.json（或 calc 包装内表）-> "
                    "sha256 裁定为同一版本 -> 规范化为 ResearchInput；"
                    "重放只搬运表内确定性口径，不插值、不补价、不臆造样本"
                ),
            },
            "version_lineage": lineage,
            "status": "READY",
            "note": note or "归档台为【已使用对冲时段+版本】生成的可回查派生记录",
        }
        with self._txn("ledger"):
            did, path = self._write_json_record(self.derived_dir, "DER", derived, "derived_id")
        self.event("derived_record_created", derived_id=did, day_id=day, revision=rev,
                   origin_receipt=receipt_id, source_root=src.root, sha256=actual_sha,
                   usage_receipts=derived["subject"]["usage_receipt_ids"])
        return self.get_derived(did)

    def _available_revisions(self, root: str, day_id: str) -> list[int]:
        st = Store(root)
        revs: set[int] = set()
        for base in (st.desktop_table_dir(day_id, 0), st.table_dir(day_id, 0)):
            parent = os.path.dirname(base)  # .../<day>
            if os.path.isdir(parent):
                for name in os.listdir(parent):
                    m = re.match(r"^rev-(\d+)$", name)
                    if m and os.path.exists(os.path.join(parent, name, "table.json")):
                        revs.add(int(m.group(1)))
        return sorted(revs)

    def load_replay_table(
        self,
        derived_id: str,
        *,
        bundle_root: str | os.PathLike[str] | None = None,
        target_revision: int | None = None,
        allow_cross_version: bool = False,
    ) -> tuple[dict[str, Any], str, str, bool, dict[str, Any]]:
        """按派生记录实际重放：定位原桌面表 -> sha 裁定 -> 返回 (表, 路径, how, sha_ok, 输入)。"""
        d = self.get_derived(derived_id)
        day = d["subject"]["day_id"]
        rev = int(d["subject"]["revision"])
        target_rev = int(target_revision) if target_revision is not None else rev
        crossed = target_rev != rev
        root = os.path.abspath(os.fspath(bundle_root)) if bundle_root else d["source_table"]["source_root"]

        if crossed and not allow_cross_version:
            avail = self._available_revisions(root, day)
            raise CrossVersionSource(
                f"{CROSS_VERSION_SOURCE}: 派生记录 {derived_id} 钉住 {day} R{rev} "
                f"（sha={d['source_table']['sha256'][:12]}…），请求重放 R{target_rev}；"
                f"该来源位置可用版本={avail}。跨版本续算必须为目标版本另行生成派生记录"
                f"（新版本有真实使用记录时即可 `desk derived make`），或显式 allow_cross_version 并附版本桥。"
            )

        st = Store(root)
        ref = {
            "day_id": day,
            "revision": target_rev,
            "table_relpath": d["source_table"].get("table_relpath") if target_rev == rev else None,
            "table_path": None,
            "table_sha256": None if crossed else d["source_table"]["sha256"],
        }
        tpath, how, sha_ok = st.resolve_research_artifact(ref)
        obj = load_json(tpath)
        table = obj.get("table", obj)
        if int(table.get("revision", -1)) != target_rev:
            raise DeskError(f"重放得到的表版本为 R{table.get('revision')}，与请求 R{target_rev} 不符")
        actual_sha = sha256_file(tpath)
        if not crossed and actual_sha != d["source_table"]["sha256"]:
            raise DeskError(
                f"{DERIVED_SHA_MISMATCH}: 重放表 {tpath} sha={actual_sha[:12]}… 与派生记录 "
                f"{d['source_table']['sha256'][:12]}… 不一致，拒绝把不同版本当作同一研究输入"
            )
        bridge = None
        if crossed:
            bridge = {
                "from_derived_id": derived_id, "from_revision": rev,
                "to_revision": target_rev,
                "rule": "跨版本仅做可追溯重放；续算额度仍按项目来源钉住版本，须另立版本派生/项目",
            }
        locator = {
            "derived_id": derived_id,
            "root": root,
            "table_path": tpath,
            "resolve_how": how,
            "table_sha256": actual_sha,
            "origin_receipt_id": d["source_table"].get("origin_receipt_id"),
        }
        inp = build_research_input(table, derived_id=derived_id, source_locator=locator,
                                  crossed=crossed, version_bridge=bridge)
        return table, tpath, how, sha_ok, inp

    def replay_derived(self, derived_id: str, **kwargs: Any) -> dict[str, Any]:
        """重放并返回下游可辨认的 ResearchInput（``hedgebook.research_input/v1``）。"""
        _table, _path, _how, _sha, inp = self.load_replay_table(derived_id, **kwargs)
        self.event("derived_replayed", derived_id=derived_id,
                   fingerprint=inp["replay_fingerprint"][:16],
                   bundle_root=kwargs.get("bundle_root"),
                   target_revision=kwargs.get("target_revision"))
        return inp

    # ----- 具名派生用途 / 两站使用方式 -----
    def get_usage(self, usage_id: str) -> dict[str, Any]:
        return load_json(os.path.join(self.usages_dir, f"{usage_id}.json"))

    def list_usages(self, *, lab_id: str | None = None, derived_id: str | None = None) -> list[dict[str, Any]]:
        if not os.path.isdir(self.usages_dir):
            return []
        out = []
        for n in sorted(os.listdir(self.usages_dir)):
            if not n.endswith(".json"):
                continue
            u = load_json(os.path.join(self.usages_dir, n))
            if lab_id and u.get("lab_id") != lab_id:
                continue
            if derived_id and u.get("derived_id") != derived_id:
                continue
            out.append(u)
        return out

    def record_usage(
        self,
        derived_id: str,
        lab_id: str,
        purpose: str,
        mode: str,
        *,
        bundle_root: str | None = None,
        claim_id: str | None = None,
        result_id: str | None = None,
        fingerprint: str | None = None,
        status: str = "RECORDED",
        note: str = "",
    ) -> dict[str, Any]:
        """登记一间研究室对一份派生材料的**具名使用方式**（真实使用记录）。"""
        if not self.lab_exists(lab_id):
            raise DeskError(f"研究室 {lab_id} 未在归档台登记；先 `desk lab add`")
        d = self.get_derived(derived_id)
        usage = {
            "schema": USAGE_SCHEMA,
            "created_at": now_iso(),
            "derived_id": derived_id,
            "subject_period": f"{d['subject']['day_id']} {d['subject']['revision_label']}",
            "lab_id": lab_id,
            "purpose": purpose,            # 具名用途：settlement_verify / continuation / audit_trace / central_distribution
            "mode": mode,                 # replay_readonly / consume / distribute
            "status": status,             # RECORDED / CONSUMED
            "bundle_root": bundle_root,
            "claim_id": claim_id,
            "result_id": result_id,
            "input_fingerprint": fingerprint,
            "note": note,
        }
        with self._txn("ledger"):
            uid, _path = self._write_json_record(self.usages_dir, "USE", usage, "usage_id")
        self.event("derived_usage_recorded", usage_id=uid, derived_id=derived_id,
                   lab_id=lab_id, purpose=purpose, mode=mode, claim_id=claim_id)
        return self.get_usage(uid)

    def succession_status(self, project_id: str, lab_id: str) -> dict[str, Any]:
        """承接资格按真实使用记录判定：该室对项目钉住的派生记录有无实际使用/重放留痕。"""
        p = self.get_project(project_id)
        did = p.get("derived_id")
        usages = [u for u in self.list_usages(lab_id=lab_id) if u.get("derived_id") == did] if did else []
        lab = self.get_lab(lab_id) if self.lab_exists(lab_id) else None
        in_scope = lab_id in p.get("allowed_labs", [])
        quota_ok = bool(lab and lab.get("allowed_new_quota", True))
        has_real_usage = len(usages) > 0
        eligible = in_scope and quota_ok and has_real_usage
        return {
            "project_id": project_id,
            "lab_id": lab_id,
            "derived_id": did,
            "in_scope": in_scope,
            "new_quota_allowed": quota_ok,
            "real_usage_count": len(usages),
            "usages": [{"usage_id": u["usage_id"], "purpose": u["purpose"], "mode": u["mode"],
                        "status": u["status"]} for u in usages],
            "eligible_for_continuation": eligible,
            "decision_basis": (
                "承接与否按真实使用记录决定：研究室范围 + 新名额开关 + 对同版派生材料的实际使用留痕"
            ),
        }

    # ----- 归档包（随包迁移） -----
    def pack_bundle(
        self,
        source_root: str | os.PathLike[str],
        out_dir: str | os.PathLike[str],
        *,
        package_id: str | None = None,
        intended_lab: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """把完整纸面对冲练习库复制成一份可整体迁移的归档包，并写包清单（含同版表指纹）。"""
        import shutil

        src = os.path.abspath(os.fspath(source_root))
        out = os.path.abspath(os.fspath(out_dir))
        if os.path.exists(out) and os.listdir(out) and not force:
            raise DeskError(f"包目录已存在且非空：{out}（force=True 可并入/覆盖同名文件）")
        os.makedirs(out, exist_ok=True)
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.tmp", ".pytest_cache")
        shutil.copytree(src, out, dirs_exist_ok=True, ignore=ignore)

        key_files: list[dict[str, Any]] = []
        same_version: dict[str, dict[str, Any]] = {}
        for sub in ("receipts", "desktop", "research/tables", "research/bands"):
            base = os.path.join(out, sub)
            if not os.path.isdir(base):
                continue
            for dirpath, _dirnames, filenames in os.walk(base):
                for name in sorted(filenames):
                    if not name.endswith((".json", ".csv", ".md", ".jsonl", ".txt")):
                        continue
                    fp = os.path.join(dirpath, name)
                    rel = os.path.relpath(fp, out)
                    rec = {"relpath": rel, "sha256": sha256_file(fp),
                           "size": os.path.getsize(fp)}
                    key_files.append(rec)
                    if rel.startswith(os.path.join("desktop", "")) and name == "table.json":
                        parts = rel.split(os.sep)
                        # desktop/<day>/rev-xxxx/table.json
                        if len(parts) >= 4:
                            day, revdir = parts[1], parts[2]
                            m = re.match(r"^rev-(\d+)$", revdir)
                            if m:
                                same_version[f"{day} R{int(m.group(1))}"] = {
                                    "day_id": day, "revision": int(m.group(1)),
                                    "table_relpath": rel, "sha256": rec["sha256"],
                                }
        manifest = {
            "schema": PACKAGE_MANIFEST_SCHEMA,
            "package_id": package_id or f"PKG-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}",
            "created_at": now_iso(),
            "origin_source_root": src,
            "intended_lab": intended_lab,
            "portable": True,
            "migration_note": (
                "本包是完整纸面对冲练习的独立归档副本：回单内绝对路径仅为签发轨迹；"
                "在任何新位置用 `python -m hedgebook.cli audit <RCPT> --root <本包目录>` "
                "都会按包内 desktop/research 标准坐标重定位同版 table.json 并校验 sha256。"
            ),
            "same_version_tables": list(same_version.values()),
            "files": key_files,
        }
        write_json(os.path.join(out, "PACKAGE_MANIFEST.json"), manifest)
        with open(os.path.join(out, "PACKAGE_README.md"), "w", encoding="utf-8") as fh:
            fh.write(
                "# 纸面套保练习 · 随包归档（可合法迁移）\n\n"
                f"- 包编号：{manifest['package_id']}；指定研究室：{intended_lab or '（未指定）'}\n"
                f"- 生成时间：{manifest['created_at']}\n"
                "- 包内自带与回单**同版**的逐段对照表（desktop/ 与 research/tables/ 双份）、\n"
                "  每版价带（research/bands/）、不可变回单（receipts/）与事件流。\n"
                "- 迁移到任意目录/机器后，audit 会在本包骨架内重定位引用表并做 sha 裁定，不断链。\n"
                "- 回单与已发布表不可变；更正只能发新修订号新版本。\n"
                "- 续算额度由归档台统一台账裁定：两间室对同一来源课题只签出一次续算权。\n"
            )
        self.event("package_packed", package_id=manifest["package_id"], out=out,
                   intended_lab=intended_lab, key_files=len(key_files),
                   same_versions=len(same_version))
        return manifest

    def verify_package(self, bundle_root: str | os.PathLike[str]) -> dict[str, Any]:
        """按清单重算关键文件 sha，确认包完整且同版表可核。"""
        root = os.path.abspath(os.fspath(bundle_root))
        manifest = load_json(os.path.join(root, "PACKAGE_MANIFEST.json"))
        bad = []
        for f in manifest.get("files", []):
            p = os.path.join(root, f["relpath"])
            if not os.path.exists(p) or sha256_file(p) != f["sha256"]:
                bad.append(f["relpath"])
        return {"package_id": manifest.get("package_id"), "intended_lab": manifest.get("intended_lab"),
                "ok": not bad, "mismatched": bad,
                "same_version_tables": manifest.get("same_version_tables", [])}

    # ----- 申请收件 + 原子签出（并发核心） -----
    def get_application(self, app_id: str) -> dict[str, Any]:
        return load_json(os.path.join(self.apps_dir, f"{app_id}.json"))

    def list_applications(self, project_id: str | None = None) -> list[dict[str, Any]]:
        if not os.path.isdir(self.apps_dir):
            return []
        out = []
        for n in sorted(os.listdir(self.apps_dir)):
            if n.endswith(".json"):
                a = load_json(os.path.join(self.apps_dir, n))
                if project_id and a.get("project_id") != project_id:
                    continue
                out.append(a)
        return out

    def get_claim(self, claim_id: str) -> dict[str, Any]:
        return load_json(os.path.join(self.claims_dir, f"{claim_id}.json"))

    def list_claims(self, project_id: str | None = None) -> list[dict[str, Any]]:
        if not os.path.isdir(self.claims_dir):
            return []
        out = []
        for n in sorted(os.listdir(self.claims_dir)):
            if n.endswith(".json"):
                c = load_json(os.path.join(self.claims_dir, n))
                if project_id and c.get("project_id") != project_id:
                    continue
                out.append(c)
        return out

    def get_result(self, result_id: str) -> dict[str, Any]:
        return load_json(os.path.join(self.results_dir, f"{result_id}.json"))

    def list_results(self, project_id: str | None = None) -> list[dict[str, Any]]:
        if not os.path.isdir(self.results_dir):
            return []
        out = []
        for n in sorted(os.listdir(self.results_dir)):
            if n.endswith(".json"):
                r = load_json(os.path.join(self.results_dir, n))
                if project_id and r.get("project_id") != project_id:
                    continue
                out.append(r)
        return out

    def get_transfer(self, transfer_id: str) -> dict[str, Any]:
        return load_json(os.path.join(self.transfers_dir, f"{transfer_id}.json"))

    def list_transfers(self, project_id: str | None = None) -> list[dict[str, Any]]:
        if not os.path.isdir(self.transfers_dir):
            return []
        out = []
        for n in sorted(os.listdir(self.transfers_dir)):
            if n.endswith(".json"):
                t = load_json(os.path.join(self.transfers_dir, n))
                if project_id and t.get("project_id") != project_id:
                    continue
                out.append(t)
        return out

    def _find_by_idempotency(self, key: str) -> dict[str, Any] | None:
        for c in self.list_claims():
            if c.get("idempotency_key") == key:
                return {"kind": "claim", "record": c}
        for a in self.list_applications():
            if a.get("idempotency_key") == key:
                return {"kind": "application", "record": a}
        return None

    def submit_application(
        self,
        project_id: str,
        lab_id: str,
        *,
        idempotency_key: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """登记一张同来源续算申请（收件），状态 RECEIVED；幂等键重复时返回原申请。"""
        self.get_project(project_id)
        if not self.lab_exists(lab_id):
            raise DeskError(f"研究室 {lab_id} 未登记")
        if idempotency_key:
            found = self._find_by_idempotency(idempotency_key)
            if found and found["kind"] == "application":
                return found["record"]
            if found and found["kind"] == "claim":
                c = found["record"]
                app = self.get_application(c["application_id"]) if c.get("application_id") else None
                if app:
                    return app
        app = {
            "schema": APPLICATION_SCHEMA,
            "project_id": project_id,
            "lab_id": lab_id,
            "idempotency_key": idempotency_key,
            "status": "RECEIVED",
            "blocked_reason": None,
            "blocked_by_claim": None,
            "claim_id": None,
            "received_at": now_iso(),
            "resolved_at": None,
            "note": note,
            "intake_arrangement": "每张申请先取得 APP 收件号；签出临界区裁定后转 GRANTED 工单或 PENDING 待办",
        }
        with self._txn("ledger"):
            aid, _path = self._write_json_record(self.apps_dir, "APP", app, "application_id")
        self.event("continuation_application_received", application_id=aid,
                   project_id=project_id, lab_id=lab_id, key=idempotency_key)
        return self.get_application(aid)

    def sign_out(
        self,
        project_id: str,
        lab_id: str,
        *,
        idempotency_key: str | None = None,
        application_id: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """两室并发领用时的唯一裁定入口：原子签出一次续算权。

        返回 ``{"outcome": "GRANTED"|"PENDING"|"REJECTED", ...}``。
        业务拒绝不抛异常（便于并发收集与查询）；参数/台账缺失才抛 :class:`DeskError`。
        """
        with self._txn(f"project:{project_id}"):
            project = self.get_project(project_id)
            if not self.lab_exists(lab_id):
                raise DeskError(f"研究室 {lab_id} 未在归档台登记")
            lab = self.get_lab(lab_id)
            reuse_app: dict[str, Any] | None = None

            # 幂等重试：同一客户端键直接返回原签出/原申请，绝不二次耗额或重复收件
            if idempotency_key:
                found = self._find_by_idempotency(idempotency_key)
                if found and found["kind"] == "claim":
                    c = found["record"]
                    return {
                        "outcome": "GRANTED", "idempotent": True,
                        "application": self._safe_app(c.get("application_id")),
                        "claim": c, "project": self.quota_view(project),
                        "reason": None,
                    }
                if found and found["kind"] == "application":
                    old_app = found["record"]
                    pv = self.quota_view(project)
                    if old_app.get("status") == "GRANTED" and old_app.get("claim_id"):
                        c = self.get_claim(old_app["claim_id"])
                        return {"outcome": "GRANTED", "idempotent": True,
                                "application": old_app, "claim": c, "project": pv, "reason": None}
                    if old_app.get("status") == "PENDING":
                        return {"outcome": "PENDING", "idempotent": True,
                                "application": old_app, "claim": None, "project": pv,
                                "reason": old_app.get("blocked_reason"),
                                "blocked_by_claim": old_app.get("blocked_by_claim")}
                    if old_app.get("status") == "REJECTED":
                        return {"outcome": "REJECTED", "idempotent": True,
                                "application": old_app, "claim": None, "project": pv,
                                "reason": old_app.get("blocked_reason"),
                                "explanation": old_app.get("rejection_explanation")}
                    reuse_app = old_app  # RECEIVED：复用原收件号继续裁定

            app = self.get_application(application_id) if application_id else None
            if app is None and reuse_app is not None:
                app = dict(reuse_app)
            if app is None:
                app = {
                    "schema": APPLICATION_SCHEMA,
                    "project_id": project_id,
                    "lab_id": lab_id,
                    "idempotency_key": idempotency_key,
                    "status": "RECEIVED",
                    "blocked_reason": None,
                    "blocked_by_claim": None,
                    "claim_id": None,
                    "received_at": now_iso(),
                    "resolved_at": None,
                    "note": note,
                    "intake_arrangement": "每张申请先取得 APP 收件号；签出临界区裁定后转 GRANTED 工单或 PENDING 待办",
                }
                aid = allocate_record_id(self.apps_dir, "APP")
                app["application_id"] = aid
                write_json(os.path.join(self.apps_dir, f"{aid}.json"), app)
            else:
                app = dict(app)

            # 1) 研究室范围（课题指定）+ 研究室全局范围
            if lab_id not in project.get("allowed_labs", []):
                return self._reject_application(app, project, lab, LAB_OUT_OF_SCOPE,
                                               f"研究室 {lab_id} 不在课题 {project_id} 的研究室范围 "
                                               f"{project.get('allowed_labs')} 内")
            scope = lab.get("scope_projects")
            if scope is not None and project_id not in scope:
                return self._reject_application(app, project, lab, LAB_OUT_OF_SCOPE,
                                               f"研究室 {lab_id} 的全局范围 {scope} 不含课题 {project_id}")
            # 2) 仅拨动“能否领新名额”的开关：关闭则该室不能拿新课题名额（只读能力不受影响）
            if not lab.get("allowed_new_quota", True):
                return self._reject_application(
                    app, project, lab, LAB_NEW_QUOTA_FORBIDDEN,
                    f"研究室 {lab_id} 被设置为不得领取新的课题名额（allowed_new_quota=false）；"
                    "其派生记录重放与结算核对仍可正常进行")

            remaining = int(project["quota_total"]) - int(project.get("quota_signed_out", 0))
            # 3) 额度：同来源课题在窗口内只签出一次
            if remaining <= 0:
                winner = self._winner_claim(project_id)
                app["status"] = "PENDING"
                app["blocked_reason"] = QUOTA_ALREADY_SIGNED_OUT
                app["blocked_by_claim"] = winner["claim_id"] if winner else None
                app["blocked_by_lab"] = winner.get("lab_id") if winner else None
                app["resolved_at"] = now_iso()
                app["pending_explanation"] = (
                    f"同来源课题 {project_id} 的 {project['quota_total']} 份续算额度已被 "
                    f"{winner['claim_id'] if winner else '另一申请'}（研究室 "
                    f"{winner.get('lab_id') if winner else '?'}）签出；本申请登记为待办，"
                    "可查询剩余份额（当前 0），或等待授权转交/归档台追加名额"
                )
                write_json(os.path.join(self.apps_dir, f"{app['application_id']}.json"), app)
                self.event("continuation_application_pending",
                           application_id=app["application_id"], project_id=project_id,
                           lab_id=lab_id, blocked_by=app["blocked_by_claim"])
                return {"outcome": "PENDING", "idempotent": False, "application": app,
                        "claim": None, "project": self.quota_view(project),
                        "reason": QUOTA_ALREADY_SIGNED_OUT,
                        "blocked_by_claim": app["blocked_by_claim"]}

            # 4) 中签：原子签出续算权，同步耗掉该项额度
            cid = allocate_record_id(self.claims_dir, "CLM")
            claim = {
                "schema": CLAIM_SCHEMA,
                "claim_id": cid,
                "project_id": project_id,
                "lab_id": lab_id,
                "application_id": app["application_id"],
                "idempotency_key": idempotency_key,
                "status": "GRANTED",
                "quota_units": 1,
                "signed_out_at": now_iso(),
                "completed_at": None,
                "result_id": None,
                "transfer_id": None,
                "last_error": None,
                "history": [{"at": now_iso(), "action": "signed_out", "lab_id": lab_id,
                             "note": note or "归档台原子签出唯一续算权"}],
            }
            write_json(os.path.join(self.claims_dir, f"{cid}.json"), claim)

            app["status"] = "GRANTED"
            app["claim_id"] = cid
            app["resolved_at"] = now_iso()
            write_json(os.path.join(self.apps_dir, f"{app['application_id']}.json"), app)

            project["quota_signed_out"] = int(project.get("quota_signed_out", 0)) + 1
            project["status"] = "EXHAUSTED" if project["quota_signed_out"] >= int(project["quota_total"]) else "OPEN"
            project["last_claim_id"] = cid
            self._save_project(project)
            self.event("continuation_right_signed_out", claim_id=cid, project_id=project_id,
                       lab_id=lab_id, application_id=app["application_id"],
                       remaining_after=self.quota_view(project)["quota_remaining"])
            return {"outcome": "GRANTED", "idempotent": False, "application": app,
                    "claim": claim, "project": self.quota_view(project), "reason": None}

    def _safe_app(self, app_id: str | None) -> dict[str, Any] | None:
        if not app_id:
            return None
        p = os.path.join(self.apps_dir, f"{app_id}.json")
        return load_json(p) if os.path.exists(p) else None

    def _winner_claim(self, project_id: str) -> dict[str, Any] | None:
        claims = [c for c in self.list_claims(project_id)
                  if c.get("status") in ("GRANTED", "COMPLETED")]
        return claims[0] if claims else None

    def _reject_application(self, app: dict[str, Any], project: dict[str, Any],
                            lab: dict[str, Any], reason: str, explanation: str) -> dict[str, Any]:
        app["status"] = "REJECTED"
        app["blocked_reason"] = reason
        app["resolved_at"] = now_iso()
        app["rejection_explanation"] = explanation
        write_json(os.path.join(self.apps_dir, f"{app['application_id']}.json"), app)
        self.event("continuation_application_rejected", application_id=app["application_id"],
                   project_id=project["project_id"], lab_id=lab["lab_id"], reason=reason)
        return {"outcome": "REJECTED", "idempotent": False, "application": app,
                "claim": None, "project": self.quota_view(project), "reason": reason,
                "explanation": explanation}

    def application_detail(self, app_id: str) -> dict[str, Any]:
        """另一同来源申请查“为何待办 + 后来还剩多少份额”。"""
        app = self.get_application(app_id)
        project = self.get_project(app["project_id"])
        view = self.quota_view(project)
        blocked_claim = None
        if app.get("blocked_by_claim"):
            try:
                blocked_claim = self.get_claim(app["blocked_by_claim"])
            except FileNotFoundError:
                blocked_claim = None
        if app["status"] == "PENDING":
            answer = (
                f"申请 {app_id} 待办原因：{app.get('blocked_reason')}——"
                f"同来源续算权已由 {app.get('blocked_by_claim')}（研究室 {app.get('blocked_by_lab')}）签出；"
                f"归档窗口当前剩余份额 {view['quota_remaining']}/{view['quota_total']}。"
                "可选处置：等待中签室完成/释放，或由归档台办理授权转交、追加新名额。"
            )
        elif app["status"] == "REJECTED":
            answer = f"申请 {app_id} 被拒绝：{app.get('blocked_reason')}；{app.get('rejection_explanation', '')}"
        elif app["status"] == "GRANTED":
            answer = f"申请 {app_id} 已中签并关联签出单 {app.get('claim_id')}。"
        else:
            answer = f"申请 {app_id} 当前状态 {app['status']}。"
        return {"application": app, "project": {"project_id": project["project_id"],
                                                "title": project.get("title"), **view},
                "blocked_claim": blocked_claim, "answer": answer}

    # ----- 授权转交（集中发包模式） -----
    def transfer_claim(self, claim_id: str, *, from_lab: str, to_lab: str,
                       reason: str = "", authorized_by: str = "archive_desk") -> dict[str, Any]:
        """把已签出但尚未完成的续算权从一间确认研究室转交给另一间（另一间等授权转交）。"""
        with self._txn(f"claim:{claim_id}"):
            claim = self.get_claim(claim_id)
            if claim.get("status") != "GRANTED":
                raise ClaimStateError(f"签出单 {claim_id} 状态为 {claim.get('status')}，只有 GRANTED 可转交")
            if claim.get("lab_id") != from_lab:
                raise DeskError(f"转交方 {from_lab} 不是 {claim_id} 的中签室 {claim.get('lab_id')}")
            project = self.get_project(claim["project_id"])
            if to_lab not in project.get("allowed_labs", []):
                raise DeskError(f"受让研究室 {to_lab} 不在课题范围 {project.get('allowed_labs')} 内")
            if not self.lab_exists(to_lab):
                raise DeskError(f"受让研究室 {to_lab} 未登记")
            trf = {
                "schema": TRANSFER_SCHEMA,
                "claim_id": claim_id,
                "project_id": claim["project_id"],
                "from_lab": from_lab,
                "to_lab": to_lab,
                "reason": reason or "经确认的研究室集中发包，授权转交另一间室续算",
                "authorized_by": authorized_by,
                "status": "EXECUTED",
                "created_at": now_iso(),
            }
            tid, _p = self._write_json_record(self.transfers_dir, "TRF", trf, "transfer_id")
            claim["lab_id"] = to_lab
            claim["transfer_id"] = tid
            claim.setdefault("history", []).append(
                {"at": now_iso(), "action": "authorization_transferred",
                 "from_lab": from_lab, "to_lab": to_lab, "transfer_id": tid, "reason": reason})
            write_json(os.path.join(self.claims_dir, f"{claim_id}.json"), claim)
        self.event("authorization_transferred", transfer_id=tid, claim_id=claim_id,
                   project_id=claim["project_id"], from_lab=from_lab, to_lab=to_lab)
        return self.get_transfer(tid)

    # ----- 续算执行与落果 -----
    def complete_continuation(
        self,
        claim_id: str,
        bundle_root: str | os.PathLike[str],
        *,
        seat_id: str = "continuation",
        derived_id: str | None = None,
        usage_id: str | None = None,
        exposure: int | None = None,
        target_revision: int | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """中签室用包内原样本完成**一次**续算并落结果；额度在签出时已同步耗减。

        流程：校验签出/归属 -> 从本室包重放派生表（sha 裁定/跨版本拦截）->
        与包内留存价带交叉核对原样本 -> 在本室包内跑确定性套保引擎并落不可变回单 ->
        归档台落 CTN 结果（写一次）、回写签出单与具名用途。
        """
        claim = self.get_claim(claim_id)
        if claim.get("status") == "COMPLETED" and claim.get("result_id"):
            return self.get_result(claim["result_id"])  # 重复完成幂等返回同一结果
        if claim.get("status") != "GRANTED":
            raise ClaimStateError(f"签出单 {claim_id} 状态 {claim.get('status')}，不能执行续算")

        project = self.get_project(claim["project_id"])
        lab_id = claim["lab_id"]
        did = derived_id or project.get("derived_id")
        if not did:
            raise DeskError(f"课题 {project['project_id']} 未钉住派生记录，无法续算")
        bundle = os.path.abspath(os.fspath(bundle_root))

        # 包归属核对（包清单指明研究室时，必须与当前中签/受让室一致）
        manifest_path = os.path.join(bundle, "PACKAGE_MANIFEST.json")
        if os.path.exists(manifest_path):
            manifest = load_json(manifest_path)
            intended = manifest.get("intended_lab")
            if intended and intended != lab_id:
                raise DeskError(
                    f"归档包 {bundle} 指定给 {intended}，但签出单 {claim_id} 当前归属 {lab_id}；"
                    "研究室须使用本室收到的包（授权转交后使用受让室自己的包）")

        # 1) 实际按原桌面表重放研究输入（跨版本/sha 不符在此被拦）
        table, table_path, how, sha_ok, inp = self.load_replay_table(
            did, bundle_root=bundle, target_revision=target_revision)

        # 2) 包内原样本交叉核对：留存价带现算必须与桌面表同 C/S/乘积序列
        bst = Store(bundle)
        day, rev = table["day_id"], int(table["revision"])
        crosscheck: dict[str, Any] = {"band_present": False}
        if bst.has_band(day, rev):
            band_table = table_from_band(bst.load_band(day, rev), published_at=now_iso())
            crosscheck = {
                "band_present": True,
                "c_match": int(band_table["co_movement"]) == int(table["co_movement"]),
                "s_match": int(band_table["y_ss"]) == int(table["y_ss"]),
                "products_match": [t["product"] for t in band_table["overlap_terms"]]
                                  == [t["product"] for t in table["overlap_terms"]],
                "band_c": band_table["co_movement"], "band_s": band_table["y_ss"],
            }
            if not (crosscheck["c_match"] and crosscheck["s_match"] and crosscheck["products_match"]):
                raise DeskError("包内价带原样本与桌面对照表交叉核对不一致，拒绝续算（疑似错版/篡改）")

        # 3) 本室续算席：以教案原始样本状态开局（净卖 0、E=6、六手档），与原纸面回单同口径
        seat_path = bst.seat_path(seat_id)
        if os.path.exists(seat_path):
            seat = bst.load_seat(seat_id)
        else:
            seat = lesson_seat_state()
            seat["seat_id"] = seat_id
            seat["name"] = f"{lab_id} 续算席（按包内原样本重放）"
            seat["created_at"] = now_iso()
            seat["updated_at"] = now_iso()
            bst.save_seat(seat)

        # 4) 跑同一套确定性成交引擎，在本室包落订单 + 不可变回单
        order, receipt, decision = issue_from_table(
            bst, seat_id, table, source="table", table_path=table_path,
            exposure=exposure,
            note=note or f"归档台续算 {claim_id}/{did}：{lab_id} 用包内原样本完成一次续算",
        )

        # 5) 归档台落可回查续算结果（写一次），回写签出/用途
        settlement = {
            "status": receipt["status"],
            "side": receipt["side"],
            "target_text": receipt.get("target_text"),
            "x_exposure": receipt.get("x_exposure"),
            "net_before": receipt["net_sold_before"],
            "net_after": receipt["net_sold_after"],
            "new_lots_q": receipt["new_lots_q"],
            "filled_lots": receipt["filled_lots"],
            "total_traded_amount": receipt["total_traded_amount"],
            "unfilled_target_text": receipt.get("unfilled_target_text"),
            "tier_fills": receipt.get("tier_fills", []),
            "message": receipt.get("message"),
        }
        result = {
            "schema": RESULT_SCHEMA,
            "created_at": now_iso(),
            "claim_id": claim_id,
            "application_id": claim.get("application_id"),
            "project_id": claim["project_id"],
            "lab_id": lab_id,
            "derived_id": did,
            "research_input_schema": INPUT_SCHEMA,
            "input_fingerprint": inp["replay_fingerprint"],
            "bundle_root": bundle,
            "bundle_receipt": {
                "order_id": order["order_id"],
                "receipt_id": receipt["receipt_id"],
                "receipt_relpath": os.path.join("receipts", f"{receipt['receipt_id']}.json"),
                "seat_id": seat_id,
            },
            "source": {
                "day_id": day, "revision": rev,
                "table_sha256": sha256_file(table_path),
                "resolve_how": how, "sha_verified": sha_ok,
                "origin_receipt_id": d_origin(did, self),
            },
            "sample_crosscheck": crosscheck,
            "settlement": settlement,
            "retention": project.get("retention", {}),
            "tracking_chain": {
                "paper_receipt": d_origin(did, self),
                "derived_id": did,
                "usage_id": usage_id,
                "application_id": claim.get("application_id"),
                "claim_id": claim_id,
                "continuation_result": None,  # 落号后回填
                "bundle_receipt": receipt["receipt_id"],
            },
            "note": note or "中签研究室使用包内原样本完成的唯一一次续算结果",
        }
        with self._txn("ledger"):
            rid, _rp = self._write_json_record(self.results_dir, "CTN", result, "result_id")
            result["result_id"] = rid
            result["tracking_chain"]["continuation_result"] = rid
            write_json(os.path.join(self.results_dir, f"{rid}.json"), result)  # 回填追踪链后定稿
            claim = self.get_claim(claim_id)
            claim["status"] = "COMPLETED"
            claim["completed_at"] = now_iso()
            claim["result_id"] = rid
            claim.setdefault("history", []).append(
                {"at": now_iso(), "action": "continuation_completed", "result_id": rid,
                 "bundle_receipt": receipt["receipt_id"]})
            write_json(os.path.join(self.claims_dir, f"{claim_id}.json"), claim)
            usage_id_final = usage_id
            if usage_id:
                try:
                    u = self.get_usage(usage_id)
                    if u.get("lab_id") == lab_id and u.get("derived_id") == did:
                        u["status"] = "CONSUMED"
                        u["claim_id"] = claim_id
                        u["result_id"] = rid
                        u["input_fingerprint"] = inp["replay_fingerprint"]
                        u["updated_at"] = now_iso()
                        write_json(os.path.join(self.usages_dir, f"{usage_id}.json"), u)
                except FileNotFoundError:
                    usage_id_final = None
            if not usage_id_final:
                usage = {
                    "schema": USAGE_SCHEMA, "created_at": now_iso(),
                    "derived_id": did,
                    "subject_period": f"{day} R{rev}",
                    "lab_id": lab_id, "purpose": "continuation", "mode": "consume",
                    "status": "CONSUMED", "bundle_root": bundle,
                    "claim_id": claim_id, "result_id": rid,
                    "input_fingerprint": inp["replay_fingerprint"],
                    "note": "续算执行时的实际重放使用",
                }
                uid, _ = self._write_json_record(self.usages_dir, "USE", usage, "usage_id")
                result["tracking_chain"]["usage_id"] = uid
                write_json(os.path.join(self.results_dir, f"{rid}.json"), result)
        # 结果同步落一份到中签室包内（“落结果”在使用现场也可查）
        try:
            cdir = os.path.join(bundle, "continuation_results")
            write_json(os.path.join(cdir, f"{rid}.json"), result)
        except OSError:
            pass
        self.event("continuation_completed", result_id=rid, claim_id=claim_id,
                   project_id=claim["project_id"], lab_id=lab_id,
                   bundle_receipt=receipt["receipt_id"], filled_lots=receipt["filled_lots"],
                   remaining=self.quota_view(project)["quota_remaining"])
        return self.get_result(rid)

    # ----- 追踪总览 -----
    def tracking(self, project_id: str | None = None) -> dict[str, Any]:
        projects = [p for p in self.list_projects() if project_id is None or p["project_id"] == project_id]
        out = []
        for p in projects:
            pid = p["project_id"]
            project_derived_ids = {d["derived_id"] for d in self.list_derived()
                                   if d.get("project_id") == pid or d["derived_id"] == p.get("derived_id")}
            project_claim_ids = {c["claim_id"] for c in self.list_claims(pid)}
            out.append({
                "project": p,
                "quota": self.quota_view(p),
                "labs": [l for l in self.list_labs() if l["lab_id"] in p.get("allowed_labs", [])],
                "derived": [d for d in self.list_derived() if d["derived_id"] in project_derived_ids],
                "applications": self.list_applications(pid),
                "claims": self.list_claims(pid),
                "results": self.list_results(pid),
                "usages": [u for u in self.list_usages()
                           if u.get("derived_id") in project_derived_ids
                           or u.get("claim_id") in project_claim_ids],
                "transfers": self.list_transfers(pid),
            })
        return {"desk_root": self.root, "projects": out}


def d_origin(derived_id: str, desk: ArchiveDesk) -> str | None:
    try:
        return desk.get_derived(derived_id)["source_table"].get("origin_receipt_id")
    except Exception:
        return None


def bootstrap_source_project(
    desk_root: str | os.PathLike[str],
    *,
    source_root: str | os.PathLike[str],
    receipt_id: str,
    project_id: str,
    title: str,
    allowed_labs: list[str],
    lab_names: dict[str, str] | None = None,
    quota_total: int = 1,
    retention: dict[str, Any] | None = None,
    note: str = "",
) -> dict[str, Any]:
    """一站式“合法承接”建账：归档台初始化 -> 登记两室 -> 派生记录 -> 课题名额台账。"""
    desk = ArchiveDesk(desk_root).init()
    for lid in allowed_labs:
        desk.register_lab(lid, (lab_names or {}).get(lid, lid))
    derived = desk.make_derived_from_receipt(source_root, receipt_id, project_id=project_id)
    src = derived["source_table"]
    project = desk.register_project(
        project_id, title=title, quota_total=quota_total, allowed_labs=allowed_labs,
        source={
            "kind": "paper_receipt_bundle",
            "source_root": src["source_root"],
            "origin_receipt_id": receipt_id,
            "day_id": derived["subject"]["day_id"],
            "revision": derived["subject"]["revision"],
            "table_relpath": src.get("table_relpath"),
            "table_sha256": src["sha256"],
        },
        derived_id=derived["derived_id"], retention=retention, note=note,
    )
    return {"desk": desk, "project": project, "derived": derived}


def desk_overview_text(tracking: dict[str, Any]) -> str:
    """给 CLI/报告用的人读追踪摘要。"""
    lines: list[str] = []
    for block in tracking["projects"]:
        p = block["project"]
        q = block["quota"]
        lines.append(f"课题 {p['project_id']}｜{p.get('title','')}")
        lines.append(f"  名额: {q['shares_text']}｜状态={p['status']}｜范围={p.get('allowed_labs')}")
        lines.append(f"  派生记录: {[d['derived_id'] + '(' + d['subject']['period'] + ')' for d in block['derived']]}")
        for a in block["applications"]:
            lines.append(f"  申请 {a['application_id']} {a['lab_id']:10s} {a['status']:8s} "
                         f"{a.get('blocked_reason') or a.get('claim_id') or ''}")
        for c in block["claims"]:
            lines.append(f"  签出 {c['claim_id']} {c['lab_id']:10s} {c['status']:10s} "
                         f"结果={c.get('result_id') or '-'} 转交={c.get('transfer_id') or '-'}")
        for r in block["results"]:
            s = r["settlement"]
            lines.append(f"  续算结果 {r['result_id']} [{r['lab_id']}] -> 包内 {r['bundle_receipt']['receipt_id']} "
                         f"{s['side']} 成交{s['filled_lots']}手 额{s['total_traded_amount']} "
                         f"净卖{s['net_before']}->{s['net_after']} 指纹={r['input_fingerprint'][:12]}…")
        for t in block["transfers"]:
            lines.append(f"  转交 {t['transfer_id']}: {t['from_lab']} -> {t['to_lab']}（{t['claim_id']}）")
    return "\n".join(lines)


def desk_json(obj: Any) -> str:
    return dumps(obj, indent=2)
