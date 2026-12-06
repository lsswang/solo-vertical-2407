"""教案与演示数据。

- LESSON-4BEAT：题面四拍教案，数字为黄金口径（C=5,S=6,T=5；订正版 C=3,S=2,T=9）。
- FULL-OVERLAP-REV：研究人换用的整日带：开闭同拍、X/Y 中间各走各的、
  含多处正长度重叠与两对正好接头（不计）、同一拍同刻修订取末条、日后修订号 R2 更正。
- BAD-NO-CLOSE / BAD-GAP：缺结尾与被标断档的反面日，研究席必须拒绝且不得补价。
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from .domain import ContractTape, DayTape, Quote
from .hedge import match
from .research import compute_table, resolve_band

LESSON_DAY_ID = "LESSON-4BEAT"
FULL_DAY_ID = "FULL-OVERLAP-REV"
BAD_NO_CLOSE_ID = "BAD-NO-CLOSE"
BAD_GAP_ID = "BAD-GAP"


def _q(contract: str, day: str, t: int, price: int | float, rev: int, seq: int, note: str = "") -> Quote:
    return Quote(contract=contract, day=day, t=t, price=price, rev=rev, seq=seq, note=note)


def lesson_day() -> DayTape:
    d = LESSON_DAY_ID
    x = [
        _q("X", d, 0, 10, 1, 1),
        _q("X", d, 2, 12, 1, 2),
        _q("X", d, 4, 11, 1, 3),
    ]
    y = [
        _q("Y", d, 0, 20, 1, 4),
        _q("Y", d, 1, 21, 1, 5),
        _q("Y", d, 3, 23, 1, 6, "初版中间跳 +2"),
        _q("Y", d, 4, 22, 1, 7),
        # 订正版（日后录入的修订号 2）：Y 中间两跳改为 0、-1 => 21、21、20
        _q("Y", d, 3, 21, 2, 8, "订正版：该拍 23->21（1->3 跳变 0）"),
        _q("Y", d, 4, 20, 2, 9, "订正版：收盘 22->20（3->4 跳变 -1）"),
    ]
    return DayTape(
        day_id=d,
        name="四拍教案（X@0,2,4=10,12,11；Y@0,1,3,4=20,21,23,22）",
        open_t=0,
        close_t=4,
        contracts={"X": ContractTape("X", x), "Y": ContractTape("Y", y)},
        flags=[],
        note="题面四拍教案；修订 R2 为 Y 中间两跳更正。",
    )


def full_day() -> DayTape:
    d = FULL_DAY_ID
    x = [
        _q("X", d, 0, 100, 1, 1),
        _q("X", d, 2, 102, 1, 2),
        _q("X", d, 4, 101, 1, 3),
        _q("X", d, 6, 103, 1, 4),
        _q("X", d, 8, 102, 1, 5),
    ]
    y = [
        _q("Y", d, 0, 100, 1, 6),
        _q("Y", d, 1, 101, 1, 7),
        _q("Y", d, 3, 103, 1, 8),
        # 同一拍 t=4 的同刻修订：初报 102.6（seq9）被当期末条 102（seq10）取代
        _q("Y", d, 4, 102.6, 1, 9, "t=4 同刻初报（修订前，应被末条覆盖）"),
        _q("Y", d, 4, 102, 1, 10, "t=4 同刻修订末条（当期认可）"),
        _q("Y", d, 6, 105, 1, 11),
        _q("Y", d, 8, 103, 1, 12),
        # 日后更正 R2（次日归档的修订号）
        _q("Y", d, 3, 100, 2, 13, "日后更正：t=3 103->100"),
        _q("Y", d, 8, 101, 2, 14, "日后更正：t=8 103->101"),
    ]
    from .domain import ContractTape
    return DayTape(
        day_id=d,
        name="整日带·重叠端点·日后更正（0..8 拍，X 偶数拍，Y 不规则拍）",
        open_t=0,
        close_t=8,
        contracts={"X": ContractTape("X", x), "Y": ContractTape("Y", y)},
        flags=[],
        note=(
            "X 段边界 2/4/6 与 Y 段边界 4/6 多处重合：beat4、beat6 的跨合约相邻段正好接头"
            "（零长度，不计）；同拍内部另有正长度重叠六项。R2 为日后更正。"
        ),
    )


def bad_no_close_day() -> DayTape:
    from .domain import ContractTape
    d = BAD_NO_CLOSE_ID
    return DayTape(
        day_id=d,
        name="反面日·缺结尾（Y 与 X 均无收盘拍）",
        open_t=0,
        close_t=4,
        contracts={
            "X": ContractTape("X", [_q("X", d, 0, 10, 1, 1), _q("X", d, 2, 11, 1, 2)]),
            "Y": ContractTape("Y", [_q("Y", d, 0, 20, 1, 3), _q("Y", d, 1, 21, 1, 4), _q("Y", d, 3, 22, 1, 5)]),
        },
        flags=[],
        note="缺少结尾拍：系统不得补价。",
    )


def bad_gap_day() -> DayTape:
    from .domain import ContractTape
    d = BAD_GAP_ID
    return DayTape(
        day_id=d,
        name="反面日·被标断档",
        open_t=0,
        close_t=4,
        contracts={
            "X": ContractTape("X", [_q("X", d, 0, 10, 1, 1), _q("X", d, 2, 12, 1, 2), _q("X", d, 4, 11, 1, 3)]),
            "Y": ContractTape("Y", [_q("Y", d, 0, 20, 1, 4), _q("Y", d, 1, 21, 1, 5), _q("Y", d, 3, 23, 1, 6), _q("Y", d, 4, 22, 1, 7)]),
        },
        flags=["断档"],
        note="行情带被研究席标记断档（中间有缺失区间）：禁止插值补价。",
    )


def all_days() -> list[DayTape]:
    return [lesson_day(), full_day(), bad_no_close_day(), bad_gap_day()]


def band_snapshot(day: DayTape, revision: int) -> dict[str, Any]:
    """把某修订版解析后的末条价带固化为可留存/可现算的快照。"""
    return {
        "schema": "hedgebook.band/v1",
        "day_id": day.day_id,
        "day_name": day.name,
        "open_t": day.open_t,
        "close_t": day.close_t,
        "flags": day.flags,
        "note": day.note,
        "revision": revision,
        "quotes": {
            cid: [q.__dict__ for q in resolve_band(day, revision, cid)]
            for cid in ("X", "Y")
        },
    }


def lesson_seat_state() -> dict[str, Any]:
    return {
        "seat_id": "lesson",
        "name": "四拍教案纸面套保席",
        "x_exposure": 6,
        "net_sold": 0,
        "limits": {"min_net_sold": -20, "max_net_sold": 50},
        "book": {
            # 六手流动性，分两个有量价档：最佳档 22.00×3，次档 21.50×3
            "bids": [
                {"price": 22.0, "size": 3, "seq": 1},
                {"price": 21.5, "size": 3, "seq": 2},
            ],
            "asks": [],
        },
        "created_at": None,
        "updated_at": None,
        "note": "教案初始：原净卖零，簿内共六手可吃。",
    }


def full_seat_state() -> dict[str, Any]:
    return {
        "seat_id": "fullday",
        "name": "整日带纸面套保席（研究人换带后的实盘演练席）",
        "x_exposure": 19,
        "net_sold": 0,
        "limits": {"min_net_sold": -30, "max_net_sold": 60},
        "book": {
            "bids": [
                {"price": 105.0, "size": 5, "seq": 1},
                {"price": 104.5, "size": 4, "seq": 2},
                {"price": 104.0, "size": 6, "seq": 3},
            ],
            "asks": [
                {"price": 106.0, "size": 3, "seq": 1},
                {"price": 106.5, "size": 5, "seq": 2},
            ],
        },
        "created_at": None,
        "updated_at": None,
        "note": "整日带演练：X 暴露 19 份；买卖两侧均有量价档。",
    }


def _fresh_seat_like(base: dict[str, Any], *, net: int = 0, bids: list[dict] | None = None,
                     asks: list[dict] | None = None, exposure: int | None = None) -> dict[str, Any]:
    s = deepcopy(base)
    s["net_sold"] = net
    if bids is not None:
        s["book"]["bids"] = deepcopy(bids)
    if asks is not None:
        s["book"]["asks"] = deepcopy(asks)
    if exposure is not None:
        s["x_exposure"] = exposure
    return s


def lesson_case_results() -> dict[str, Any]:
    """四拍教案的三个黄金情形（纯引擎演练，不落主回单簿）。"""
    day = lesson_day()
    t1 = compute_table(day, 1, published_at="教案 R1")
    t2 = compute_table(day, 2, published_at="教案 R2 订正版")

    base = lesson_seat_state()

    # 情形 A：初版，目标卖五，六手簿 -> 实卖五
    seat_a = _fresh_seat_like(base)
    dec_a = match(seat_a, t1)

    # 情形 B：订正版 C=3 S=2 T=9；原六手簿（从净卖零起）最多卖六，还差三
    seat_b = _fresh_seat_like(base, bids=[{"price": 22.0, "size": 6, "seq": 1}], asks=[])
    dec_b = match(seat_b, t2)

    # 情形 C：恢复初版行情；对手只收两手 -> 实卖二
    seat_c = _fresh_seat_like(base, bids=[{"price": 22.0, "size": 2, "seq": 1}], asks=[])
    dec_c = match(seat_c, t1)

    return {
        "tables": {"r1": {"co_movement": t1["co_movement"], "y_ss": t1["y_ss"],
                          "terms": t1["overlap_terms"], "squares": t1["y_square_items"]},
                   "r2": {"co_movement": t2["co_movement"], "y_ss": t2["y_ss"],
                          "terms": t2["overlap_terms"], "squares": t2["y_square_items"]}},
        "cases": {
            "A_initial_sell_five": {"decision": dec_a, "expected": {"filled_lots": 5, "net_after": 5}},
            "B_corrected_book_six_short_three": {"decision": dec_b, "expected": {"filled_lots": 6, "net_after": 6, "unfilled_text": "3"}},
            "C_restored_book_two_sell_two": {"decision": dec_c, "expected": {"filled_lots": 2, "net_after": 2}},
        },
    }
