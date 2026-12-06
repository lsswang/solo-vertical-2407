"""本地工作区：研究归档、桌面投递、回单/订单/作业、席位状态与事件流。

所有关键产物落盘为 JSON/CSV/MD，事件追加写 ``events.jsonl``；
回单一旦写出即不可变，保证“第一张回单”事后仍可查得。
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from typing import Any

from .domain import load_json, sha256_file, write_json
from .research import squares_csv, table_markdown, terms_csv


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def safe_day(day_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", day_id)


class Store:
    def __init__(self, root: str | os.PathLike[str]):
        self.root = os.path.abspath(os.fspath(root))
        self.receipts_dir = os.path.join(self.root, "receipts")
        self.orders_dir = os.path.join(self.root, "orders")
        self.jobs_dir = os.path.join(self.root, "jobs")
        self.seats_dir = os.path.join(self.root, "seats")
        self.raw_dir = os.path.join(self.root, "research", "raw")
        self.bands_dir = os.path.join(self.root, "research", "bands")
        self.tables_dir = os.path.join(self.root, "research", "tables")
        self.calc_dir = os.path.join(self.root, "research", "calc_results")
        self.desktop_dir = os.path.join(self.root, "desktop")
        self.events_path = os.path.join(self.root, "events.jsonl")
        self.receipts_index = os.path.join(self.root, "receipts.jsonl")
        self.orders_index = os.path.join(self.root, "orders.jsonl")
        self.jobs_index = os.path.join(self.root, "jobs.jsonl")
        self.gate_path = os.path.join(self.root, "research", "gate.json")
        self._event_seq: int | None = None

    # ---------- 初始化 ----------
    def init(self) -> "Store":
        for d in [
            self.root, self.receipts_dir, self.orders_dir, self.jobs_dir, self.seats_dir,
            self.raw_dir, self.bands_dir, self.tables_dir, self.calc_dir, self.desktop_dir,
        ]:
            os.makedirs(d, exist_ok=True)
        for p in [self.events_path, self.receipts_index, self.orders_index, self.jobs_index]:
            if not os.path.exists(p):
                open(p, "a", encoding="utf-8").close()
        if not os.path.exists(self.gate_path):
            write_json(self.gate_path, {"calculation_enabled": True, "updated_at": now_iso(), "reason": "初始：研究席计算职能开启"})
        self.event("workspace_init", root=self.root)
        return self

    # ---------- 事件流 ----------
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
        try:
            with open(self.events_path, "rb") as fh:
                for _ in fh:
                    n += 1
        except PermissionError:
            # 极端沙箱/权限瞬时问题下不阻断主流程：seq 仅为顺序提示，行序仍由追加保证
            n = 0
        return n

    def read_events(self) -> list[dict[str, Any]]:
        if not os.path.exists(self.events_path):
            return []
        out = []
        with open(self.events_path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out

    # ---------- ID 分配（按已落盘文件扫描，全局顺序） ----------
    def allocate_id(self, prefix: str, directory: str) -> str:
        best = 0
        if os.path.isdir(directory):
            for name in os.listdir(directory):
                m = re.match(rf"^{re.escape(prefix)}-(\d+)\.json$", name)
                if m:
                    best = max(best, int(m.group(1)))
        return f"{prefix}-{best + 1:04d}"

    def next_receipt_id(self) -> str:
        return self.allocate_id("RCPT", self.receipts_dir)

    def next_order_id(self) -> str:
        return self.allocate_id("ORD", self.orders_dir)

    def next_job_id(self) -> str:
        return self.allocate_id("JOB", self.jobs_dir)

    # ---------- 计算闸门 ----------
    def gate(self) -> dict[str, Any]:
        if not os.path.exists(self.gate_path):
            return {"calculation_enabled": True}
        return load_json(self.gate_path)

    def set_gate(self, enabled: bool, reason: str = "") -> dict[str, Any]:
        g = {"calculation_enabled": bool(enabled), "updated_at": now_iso(), "reason": reason}
        write_json(self.gate_path, g)
        self.event("research_gate", calculation_enabled=enabled, reason=reason)
        return g

    # ---------- 行情原始流与价带 ----------
    def append_ticks(self, records: list[dict[str, Any]]) -> str:
        path = os.path.join(self.raw_dir, "ticks.jsonl")
        with open(path, "a", encoding="utf-8") as fh:
            for r in records:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        return path

    def read_ticks(self) -> list[dict[str, Any]]:
        path = os.path.join(self.raw_dir, "ticks.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def band_path(self, day_id: str, revision: int) -> str:
        return os.path.join(self.bands_dir, f"{safe_day(day_id)}__rev-{revision:04d}.json")

    def save_band(self, day_id: str, revision: int, band: dict[str, Any]) -> str:
        path = self.band_path(day_id, revision)
        write_json(path, band)
        self.event("band_archived", day_id=day_id, revision=revision, path=os.path.relpath(path, self.root))
        return path

    def load_band(self, day_id: str, revision: int) -> dict[str, Any]:
        return load_json(self.band_path(day_id, revision))

    def has_band(self, day_id: str, revision: int) -> bool:
        return os.path.exists(self.band_path(day_id, revision))

    # ---------- 对照表归档 + 桌面投递 ----------
    def table_dir(self, day_id: str, revision: int) -> str:
        return os.path.join(self.tables_dir, safe_day(day_id), f"rev-{revision:04d}")

    def desktop_table_dir(self, day_id: str, revision: int) -> str:
        return os.path.join(self.desktop_dir, safe_day(day_id), f"rev-{revision:04d}")

    def publish_table(self, table: dict[str, Any]) -> dict[str, str]:
        day_id = table["day_id"]
        rev = int(table["revision"])
        tdir = self.table_dir(day_id, rev)
        ddir = self.desktop_table_dir(day_id, rev)
        os.makedirs(tdir, exist_ok=True)
        os.makedirs(ddir, exist_ok=True)

        table_path = os.path.join(tdir, "table.json")
        terms_path = os.path.join(tdir, "terms.csv")
        squares_path = os.path.join(tdir, "squares.csv")
        md_path = os.path.join(tdir, "table.md")
        write_json(table_path, table)
        with open(terms_path, "w", encoding="utf-8") as fh:
            fh.write(terms_csv(table))
        with open(squares_path, "w", encoding="utf-8") as fh:
            fh.write(squares_csv(table))
        with open(md_path, "w", encoding="utf-8") as fh:
            fh.write(table_markdown(table))

        # 桌面投递：套保席就地查看的那一份（同内容复制）
        d_table = os.path.join(ddir, "table.json")
        d_terms = os.path.join(ddir, "terms.csv")
        d_squares = os.path.join(ddir, "squares.csv")
        d_md = os.path.join(ddir, "table.md")
        for src, dst in [
            (table_path, d_table), (terms_path, d_terms),
            (squares_path, d_squares), (md_path, d_md),
        ]:
            with open(src, "rb") as a, open(dst, "wb") as b:
                b.write(a.read())

        # 桌面“最新版”指针，方便套保席发现新版
        latest = os.path.join(self.desktop_dir, safe_day(day_id), "LATEST.txt")
        with open(latest, "w", encoding="utf-8") as fh:
            fh.write(f"revision={rev}\npublished_at={table.get('published_at')}\ntable={os.path.relpath(d_table, self.root)}\n")

        self.event(
            "table_published",
            day_id=day_id,
            revision=rev,
            co_movement=table["co_movement"],
            y_ss=table["y_ss"],
            canonical=os.path.relpath(table_path, self.root),
            desktop=os.path.relpath(d_table, self.root),
            sha256=sha256_file(table_path),
        )
        return {
            "table": table_path,
            "terms": terms_path,
            "squares": squares_path,
            "markdown": md_path,
            "desktop_table": d_table,
            "desktop_terms": d_terms,
            "desktop_markdown": d_md,
            "sha256": sha256_file(table_path),
        }

    def resolve_table_path(self, day_id: str, revision: int, *, source: str = "table") -> str:
        """套保席按 交易日+修订号 找到桌面已有对照表。"""
        if source == "desktop":
            p = os.path.join(self.desktop_table_dir(day_id, revision), "table.json")
        else:
            p = os.path.join(self.table_dir(day_id, revision), "table.json")
        if not os.path.exists(p):
            raise FileNotFoundError(f"未找到 {day_id} R{revision} 的归档对照表：{p}")
        return p

    # ---------- 回单引用的可移植定位（归档包整体迁移不断链） ----------
    def _research_ref_candidates(self, ref: dict[str, Any]) -> list[str]:
        """按回单 research_ref 给出所有可能的随包产物位置（去重、保序）。"""
        candidates: list[str] = []
        rel = ref.get("table_relpath")
        if rel:
            candidates.append(os.path.join(self.root, str(rel)))
        recorded = ref.get("table_path")
        if recorded:
            candidates.append(str(recorded))
        day = ref.get("day_id")
        rev = ref.get("revision")
        if day and rev is not None:
            try:
                rev_i = int(rev)
            except (TypeError, ValueError):
                rev_i = None
            if rev_i is not None:
                candidates.append(os.path.join(self.desktop_table_dir(str(day), rev_i), "table.json"))
                candidates.append(os.path.join(self.table_dir(str(day), rev_i), "table.json"))
        if recorded:
            # 现算委托的引用可能是 research/calc_results/JOB-xxxx.json 包装文件
            candidates.append(os.path.join(self.calc_dir, os.path.basename(str(recorded))))
        seen: set[str] = set()
        out: list[str] = []
        for p in candidates:
            ap = os.path.abspath(p)
            if ap not in seen:
                seen.add(ap)
                out.append(p)
        return out

    def resolve_research_artifact(self, ref: dict[str, Any]) -> tuple[str, str, bool]:
        """找回单引用的随包研究产物（对照表 table.json 或 calc 包装）。

        回单 ``research_ref.table_path`` 是签发当时的**绝对路径**；归档包被复制/移动
        到别的目录或别的机器后，该绝对路径可能失效。本方法按
        「记录绝对路径 → 包内 table_relpath → desktop/archive 标准坐标 → calc_results
        同名包装」的顺序找回，并优先选择 sha256 与回单引用一致的候选，保证迁移后
        audit/重放仍打开**同一版本**的表。

        返回 ``(path, how, sha_verified)``；``how`` 为 ``recorded``（原记录路径命中）
        或 ``relocated``（在本工作区骨架内重定位命中）。找不到时抛 ``FileNotFoundError``。
        """
        want_sha = ref.get("table_sha256")
        recorded_abs = os.path.abspath(str(ref.get("table_path") or ""))
        existing = [p for p in self._research_ref_candidates(ref) if os.path.exists(p)]

        if want_sha:
            for p in existing:
                try:
                    if sha256_file(p) == want_sha:
                        how = "recorded" if os.path.abspath(p) == recorded_abs else "relocated"
                        return p, how, True
                except OSError:
                    continue
        for p in existing:
            how = "recorded" if os.path.abspath(p) == recorded_abs else "relocated"
            return p, how, False
        raise FileNotFoundError(
            f"回单引用的研究产物在工作区 {self.root} 内无法定位：记录路径={ref.get('table_path')}；"
            f"day={ref.get('day_id')} rev={ref.get('revision')}；已尝试包内相对路径与 "
            "desktop/research 标准版本坐标（归档包可能不完整或被截断）"
        )

    def list_tables(self) -> list[dict[str, Any]]:
        out = []
        if not os.path.isdir(self.tables_dir):
            return out
        for day in sorted(os.listdir(self.tables_dir)):
            ddir = os.path.join(self.tables_dir, day)
            if not os.path.isdir(ddir):
                continue
            for revdir in sorted(os.listdir(ddir)):
                tp = os.path.join(ddir, revdir, "table.json")
                if os.path.exists(tp):
                    t = load_json(tp)
                    out.append(
                        {
                            "day_id": t["day_id"],
                            "day_name": t["day_name"],
                            "revision": t["revision"],
                            "co_movement": t["co_movement"],
                            "y_ss": t["y_ss"],
                            "denominator_zero": t["denominator_zero"],
                            "path": os.path.relpath(tp, self.root),
                            "sha256": sha256_file(tp),
                            "published_at": t.get("published_at"),
                        }
                    )
        return out

    # ---------- 计算作业（异步现算） ----------
    def job_path(self, job_id: str) -> str:
        return os.path.join(self.jobs_dir, f"{job_id}.json")

    def save_job(self, job: dict[str, Any]) -> str:
        path = self.job_path(job["job_id"])
        write_json(path, job)
        with open(self.jobs_index, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"job_id": job["job_id"], "status": job["status"], "ts": job.get("updated_at", now_iso())}, ensure_ascii=False) + "\n")
        return path

    def load_job(self, job_id: str) -> dict[str, Any]:
        return load_json(self.job_path(job_id))

    def list_jobs(self) -> list[dict[str, Any]]:
        if not os.path.isdir(self.jobs_dir):
            return []
        out = []
        for name in sorted(os.listdir(self.jobs_dir)):
            if name.endswith(".json"):
                out.append(load_json(os.path.join(self.jobs_dir, name)))
        return out

    def save_calc_result(self, job_id: str, result: dict[str, Any]) -> str:
        path = os.path.join(self.calc_dir, f"{job_id}.json")
        write_json(path, {"job_id": job_id, "computed_at": now_iso(), "table": result})
        return path

    # ---------- 订单与回单（不可变回单） ----------
    def order_path(self, order_id: str) -> str:
        return os.path.join(self.orders_dir, f"{order_id}.json")

    def save_order(self, order: dict[str, Any]) -> str:
        path = self.order_path(order["order_id"])
        if os.path.exists(path) and order.get("_allow_overwrite"):
            pass
        write_json(path, order)
        with open(self.orders_index, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"order_id": order["order_id"], "seat": order.get("seat_id"), "status": order.get("status"), "ts": now_iso()}, ensure_ascii=False) + "\n")
        return path

    def load_order(self, order_id: str) -> dict[str, Any]:
        return load_json(self.order_path(order_id))

    def receipt_path(self, receipt_id: str) -> str:
        return os.path.join(self.receipts_dir, f"{receipt_id}.json")

    def save_receipt(self, receipt: dict[str, Any]) -> str:
        rid = receipt["receipt_id"]
        path = self.receipt_path(rid)
        if os.path.exists(path):
            raise FileExistsError(f"回单 {rid} 已存在且不可变，拒绝覆盖")
        write_json(path, receipt)
        with open(self.receipts_index, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(
                {"receipt_id": rid, "order_id": receipt.get("order_id"), "seat_id": receipt.get("seat_id"),
                 "side": receipt.get("side"), "filled_lots": receipt.get("filled_lots"),
                 "net_sold_after": receipt.get("net_sold_after"), "day_id": receipt.get("research_ref", {}).get("day_id"),
                 "revision": receipt.get("research_ref", {}).get("revision"), "ts": receipt.get("created_at")},
                ensure_ascii=False) + "\n")
        self.event("receipt_issued", receipt_id=rid, order_id=receipt.get("order_id"),
                   seat_id=receipt.get("seat_id"), side=receipt.get("side"),
                   filled_lots=receipt.get("filled_lots"), net_sold_after=receipt.get("net_sold_after"),
                   day_id=receipt.get("research_ref", {}).get("day_id"),
                   revision=receipt.get("research_ref", {}).get("revision"))
        return path

    def load_receipt(self, receipt_id: str) -> dict[str, Any]:
        return load_json(self.receipt_path(receipt_id))

    def list_receipts(self) -> list[dict[str, Any]]:
        if not os.path.isdir(self.receipts_dir):
            return []
        return [load_json(os.path.join(self.receipts_dir, n)) for n in sorted(os.listdir(self.receipts_dir)) if n.endswith(".json")]

    # ---------- 席位状态 ----------
    def seat_path(self, seat_id: str) -> str:
        return os.path.join(self.seats_dir, safe_day(seat_id), "state.json")

    def save_seat(self, state: dict[str, Any]) -> str:
        path = self.seat_path(state["seat_id"])
        write_json(path, state)
        return path

    def load_seat(self, seat_id: str) -> dict[str, Any]:
        return load_json(self.seat_path(seat_id))

    def seat_exists(self, seat_id: str) -> bool:
        return os.path.exists(self.seat_path(seat_id))

    def list_seats(self) -> list[dict[str, Any]]:
        out = []
        if not os.path.isdir(self.seats_dir):
            return out
        for name in sorted(os.listdir(self.seats_dir)):
            p = os.path.join(self.seats_dir, name, "state.json")
            if os.path.exists(p):
                out.append(load_json(p))
        return out

    def sleep_tick(self, seconds: float = 0.0) -> None:
        if seconds:
            time.sleep(seconds)
