"""纸面套保席。

决策口径（题面硬性顺序）：
1. 目标净卖手数 T = 共同变动量 C / Y 平方和 S × 本席 X 暴露份数 E；T 为负即买入。
   S=0 -> “无标尺”，不下自动委托。
2. 只允许按价格优先顺序吃订单簿一侧“可得到的整手档”，每档可吃任意整数手（不足整档的零头不存在，档内均为整手）。
3. 在全部可行新增手数 q（卖为正、买为负、q=0 可不动）中，
   先最小化成交后净卖与 T 的绝对差 |(n0+q)-T|（Fraction 精确比较），
   再最小化新增成交手数 |q|（半档平局取少动）。
4. 成交按档前缀扫单，逐档记录成交手数与真实成交额 = 价 × 手数；
   保留未成交目标差与成交后簿面；回单引用当时研究表版本与 sha256。
"""
from __future__ import annotations

import copy
import os
from datetime import datetime
from fractions import Fraction
from typing import Any

from .archive import Store, now_iso
from .domain import sha256_file
from .research import target_for_exposure


def frac_text(f: Fraction | None) -> str:
    if f is None:
        return "无标尺"
    return str(f.numerator) if f.denominator == 1 else f"{f.numerator}/{f.denominator}"


def money(x: int | float) -> int | float:
    if isinstance(x, int):
        return x
    r = round(float(x) + 0.0, 2)
    return int(r) if r == int(r) else r


def sort_book(book: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    bids = sorted(copy.deepcopy(book.get("bids", [])), key=lambda lv: (-float(lv["price"]), int(lv.get("seq", 0))))
    asks = sorted(copy.deepcopy(book.get("asks", [])), key=lambda lv: (float(lv["price"]), int(lv.get("seq", 0))))
    return {"bids": bids, "asks": asks}


def feasible_range(seat: dict[str, Any]) -> tuple[int, int, dict[str, list[dict[str, Any]]]]:
    n0 = int(seat["net_sold"])
    lo = int(seat.get("limits", {}).get("min_net_sold", -10**9))
    hi = int(seat.get("limits", {}).get("max_net_sold", 10**9))
    book = sort_book(seat.get("book", {}))
    d_bid = sum(int(lv["size"]) for lv in book["bids"])
    d_ask = sum(int(lv["size"]) for lv in book["asks"])
    q_min = max(-d_ask, lo - n0)   # 买入 q<0：n0+q >= lo
    q_max = min(d_bid, hi - n0)    # 卖出 q>0：n0+q <= hi
    if q_min > q_max:
        # 当前持仓已越限且无法回到区间（极端情况）：至少允许 q=0 记录
        q_min = q_max = 0
    return q_min, q_max, book


def sweep_levels(levels: list[dict[str, Any]], lots: int, side: str) -> list[dict[str, Any]]:
    """按顺序吃整手档；返回逐档成交，并就地扣减档余量。"""
    fills: list[dict[str, Any]] = []
    remaining = int(lots)
    for idx, lv in enumerate(levels):
        if remaining <= 0:
            break
        avail = int(lv["size"])
        take = min(avail, remaining)
        if take <= 0:
            continue
        amount = money(float(lv["price"]) * take)
        fills.append(
            {
                "side": side,
                "level_index": idx,
                "price": lv["price"],
                "available_lots_before": avail,
                "filled_lots": take,
                "traded_amount": amount,
            }
        )
        lv["size"] = avail - take
        remaining -= take
    if remaining != 0:
        raise RuntimeError(f"扫单数量不足：请求 {lots}，剩余 {remaining}")
    return fills


def match(seat: dict[str, Any], table: dict[str, Any], exposure: int | None = None) -> dict[str, Any]:
    """在席位当前状态上做一次规划并就地成交（扣减簿档、更新净卖）。返回决策/回单主体。"""
    e = int(seat.get("x_exposure", 0) if exposure is None else exposure)
    target = target_for_exposure(table, e)
    n0 = int(seat["net_sold"])

    if target is None:
        return {
            "status": "NO_RULER",
            "ruler": "none",
            "target_text": "无标尺（Y 平方和为 0）",
            "target": None,
            "x_exposure": e,
            "net_before": n0,
            "net_after": n0,
            "chosen_q": 0,
            "side": "NONE",
            "filled_lots": 0,
            "tier_fills": [],
            "total_traded_amount": 0,
            "abs_diff": None,
            "unfilled_target": None,
            "candidates": [],
            "book_after": copy.deepcopy(seat.get("book", {})),
            "message": "分母为零，列为无标尺；不产生自动委托。",
        }

    q_min, q_max, book = feasible_range(seat)
    candidates = []
    for q in range(q_min, q_max + 1):
        n1 = n0 + q
        dist = abs(Fraction(n1) - target)
        candidates.append(
            {
                "q_new_lots": q,
                "net_sold_after": n1,
                "abs_diff": dist,
                "abs_diff_text": frac_text(dist),
                "new_lots": abs(q),
            }
        )
    # 一级目标：距离最小；二级目标：新增手数最少
    best = min(candidates, key=lambda c: (c["abs_diff"], c["new_lots"]))
    q = int(best["q_new_lots"])
    best_dist: Fraction = best["abs_diff"]
    tie_count = sum(
        1 for c in candidates if c["abs_diff"] == best_dist
    )
    tie_break = tie_count > 1

    tier_fills: list[dict[str, Any]] = []
    side = "NONE"
    if q > 0:
        side = "SELL"
        tier_fills = sweep_levels(book["bids"], q, "SELL")
    elif q < 0:
        side = "BUY"
        tier_fills = sweep_levels(book["asks"], -q, "BUY")

    n1 = n0 + q
    unfilled = target - Fraction(n1)
    total_amount = money(sum((f["traded_amount"] for f in tier_fills), start=0))
    status = "FILLED" if q != 0 else "NO_FILL"

    # 落回席位簿与净卖
    seat["book"] = book
    seat["net_sold"] = n1
    seat["updated_at"] = now_iso()

    return {
        "status": status,
        "ruler": "ok",
        "target": target,
        "target_text": frac_text(target),
        "target_decimal": float(target),
        "x_exposure": e,
        "net_before": n0,
        "net_after": n1,
        "limits": copy.deepcopy(seat.get("limits", {})),
        "chosen_q": q,
        "side": side,
        "filled_lots": abs(q),
        "objective": {
            "abs_diff": best_dist,
            "abs_diff_text": frac_text(best_dist),
            "abs_diff_decimal": round(float(best_dist), 6),
            "new_lots": abs(q),
            "tied_candidates": tie_count,
            "tie_break_min_new_lots": tie_break,
            "rule": "先最小化 |成交后净卖-目标|，再最小化 |新增成交手数|",
        },
        "tier_fills": tier_fills,
        "total_traded_amount": total_amount,
        "unfilled_target": unfilled,
        "unfilled_target_text": frac_text(unfilled),
        "unfilled_target_decimal": round(float(unfilled), 6),
        "book_after": book,
        "candidates": [
            {
                "q_new_lots": c["q_new_lots"],
                "net_sold_after": c["net_sold_after"],
                "abs_diff_text": c["abs_diff_text"],
                "abs_diff_decimal": round(float(c["abs_diff"]), 6),
                "new_lots": c["new_lots"],
            }
            for c in candidates
        ],
        "message": (
            f"目标净卖 {frac_text(target)}（E={e}），当前净卖 {n0}；"
            f"选择新增 {q:+d} 手（{side}），成交后净卖 {n1}，"
            f"与目标绝对差 {frac_text(best_dist)}"
            + ("；同距平局按最少新增手数选定。" if tie_break else "。")
        ),
    }


def build_research_ref(table: dict[str, Any], store: Store, table_path: str,
                       source: str, job_id: str | None = None) -> dict[str, Any]:
    try:
        digest = sha256_file(table_path) if os_path_exists(table_path) else None
    except Exception:
        digest = None
    # 包内相对坐标：归档包整体迁移后，接收方凭 day/rev + 此相对路径即可重开随包表
    table_relpath: str | None = None
    if table_path:
        try:
            rel = os.path.relpath(os.path.abspath(table_path), store.root)
            if rel != os.pardir and not rel.startswith(os.pardir + os.sep):
                table_relpath = rel
        except ValueError:
            table_relpath = None
    return {
        "source": source,
        "job_id": job_id,
        "day_id": table["day_id"],
        "day_name": table["day_name"],
        "revision": table["revision"],
        "revision_label": table.get("revision_label", f"R{table['revision']}"),
        "table_path": table_path,
        "table_relpath": table_relpath,
        "table_sha256": digest,
        "co_movement": table["co_movement"],
        "y_ss": table["y_ss"],
        "denominator_zero": table["denominator_zero"],
        "term_count": len(table["overlap_terms"]),
        "square_item_count": len(table["y_square_items"]),
        "cited_at": now_iso(),
    }


def os_path_exists(p: str) -> bool:
    import os
    return os.path.exists(p)


def issue_from_table(
    store: Store,
    seat_id: str,
    table: dict[str, Any],
    *,
    source: str = "table",
    table_path: str | None = None,
    exposure: int | None = None,
    job_id: str | None = None,
    order_id: str | None = None,
    note: str = "",
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """读取席位 -> 规划成交 -> 存席位 -> 写订单与不可变回单。返回 (order, receipt, decision)。"""
    seat = store.load_seat(seat_id)
    decision = match(seat, table, exposure=exposure)
    store.save_seat(seat)

    oid = order_id or store.next_order_id()
    rid = store.next_receipt_id()
    ref_path = table_path or store.resolve_table_path(table["day_id"], int(table["revision"]), source="table")
    ref = build_research_ref(table, store, ref_path, source, job_id)

    order = {
        "order_id": oid,
        "receipt_id": rid if decision["status"] != "NO_RULER" else None,
        "created_at": now_iso(),
        "seat_id": seat_id,
        "seat_name": seat.get("name", seat_id),
        "request": {
            "day_id": table["day_id"],
            "revision": table["revision"],
            "source": source,
            "exposure_used": decision.get("x_exposure", seat.get("x_exposure")),
            "note": note,
        },
        "status": "ISSUED" if decision["status"] in ("FILLED", "NO_FILL") else "NO_RULER",
        "decision_summary": {
            "status": decision["status"],
            "side": decision["side"],
            "chosen_q": decision["chosen_q"],
            "filled_lots": decision["filled_lots"],
            "net_before": decision["net_before"],
            "net_after": decision["net_after"],
            "target_text": decision.get("target_text"),
        },
        "research_ref": ref,
    }
    store.save_order(order)

    receipt = {
        "receipt_id": rid,
        "order_id": oid,
        "created_at": now_iso(),
        "seat_id": seat_id,
        "seat_name": seat.get("name", seat_id),
        "kind": "paper_hedge_fill_receipt",
        "note": note,
        "research_ref": ref,
        "target": _fraction_json(decision.get("target")),
        "target_text": decision.get("target_text"),
        "target_decimal": decision.get("target_decimal"),
        "x_exposure": decision.get("x_exposure"),
        "net_sold_before": decision["net_before"],
        "net_sold_after": decision["net_after"],
        "limits": decision.get("limits"),
        "status": decision["status"],
        "side": decision["side"],
        "new_lots_q": decision["chosen_q"],
        "filled_lots": decision["filled_lots"],
        "objective": _jsonable_decision_part(decision.get("objective")),
        "tier_fills": decision["tier_fills"],
        "total_traded_amount": decision["total_traded_amount"],
        "unfilled_target": _fraction_json(decision.get("unfilled_target")),
        "unfilled_target_text": decision.get("unfilled_target_text"),
        "unfilled_target_decimal": decision.get("unfilled_target_decimal"),
        "candidates": decision["candidates"],
        "book_after": decision["book_after"],
        "message": decision["message"],
    }
    store.save_receipt(receipt)
    store.event(
        "order_issued",
        order_id=oid, receipt_id=rid, seat_id=seat_id,
        day_id=table["day_id"], revision=table["revision"], source=source,
        status=decision["status"], filled_lots=decision["filled_lots"],
        net_after=decision["net_after"], target_text=decision.get("target_text"),
    )
    return order, receipt, decision


def _fraction_json(f: Fraction | None) -> dict[str, Any] | None:
    if f is None:
        return None
    return {"__fraction__": True, "num": f.numerator, "den": f.denominator, "text": frac_text(f)}


def _jsonable_decision_part(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: (_fraction_json(v) if isinstance(v, Fraction) else _jsonable_decision_part(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_jsonable_decision_part(v) for v in obj]
    return obj


def create_pending_live_order(
    store: Store, seat_id: str, day_id: str, revision: int, job_id: str, note: str = ""
) -> dict[str, Any]:
    """现算委托在计算被闸门拦住时先挂起为 WAITING_CALC（尚无回单）。"""
    seat = store.load_seat(seat_id)
    oid = store.next_order_id()
    order = {
        "order_id": oid,
        "receipt_id": None,
        "created_at": now_iso(),
        "seat_id": seat_id,
        "seat_name": seat.get("name", seat_id),
        "request": {"day_id": day_id, "revision": revision, "source": "live",
                    "exposure_used": seat.get("x_exposure"), "note": note},
        "status": "WAITING_CALC",
        "waiting_job_id": job_id,
        "research_ref": {"source": "live", "job_id": job_id, "day_id": day_id, "revision": revision},
        "decision_summary": None,
    }
    store.save_order(order)
    store.event("order_waiting_calc", order_id=oid, seat_id=seat_id, job_id=job_id, day_id=day_id, revision=revision)
    return order


def complete_pending_order(store: Store, order_id: str, table: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """计算恢复并拿到当版结果后，完成挂起的现算委托。"""
    order = store.load_order(order_id)
    if order["status"] != "WAITING_CALC":
        raise RuntimeError(f"订单 {order_id} 状态为 {order['status']}，不是 WAITING_CALC")
    seat_id = order["seat_id"]
    job_id = order.get("waiting_job_id")
    table_path = store.save_calc_result(job_id, table) if job_id else None
    # 现算结果不落桌面对照表（它是现场计算回交），ref 指向 calc 结果里的表不可直接 sha；
    # 这里把表也归档到 calc_results，并以 calc 结果路径作为引用凭据。
    order, receipt, decision = issue_from_table(
        store, seat_id, table, source="live",
        table_path=table_path or "",
        job_id=job_id, order_id=order_id,
        note=order["request"].get("note", ""),
    )
    # issue_from_table 会用同一 order_id 重写订单；补齐 waiting 溯源字段
    order["waiting_job_id"] = job_id
    order["calculated_from_band"] = True
    store.save_order(order)
    return order, receipt, decision
