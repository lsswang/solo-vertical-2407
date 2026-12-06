"""研究席核心计算：修订版解析、完整日校验、逐段对照。

口径（与题面逐条对应）：
1. 两个合约各有具名完整采样日，开闭拍相同；中间报价各自走。
2. 相邻有效价 -> 左开右闭段 (t_prev, t_cur]，有符号价差 = 末价 - 首价。
3. 同一时刻存在修订时，第 R 版只承认 rev<=R 的记录，并取同刻 seq 最大的末条。
4. X 段与 Y 段只要有正长度重叠就把两段价差乘积计入一次；正好接头（重叠长度 0）不计。
5. Y 自身各段价差平方和单列。
6. 缺结尾（无收盘拍）或被标断档的日子直接判不可用，绝不补价、不插值。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from .domain import (
    ContractTape,
    DayTape,
    Quote,
    overlap_bounds,
    interval_label,
)

GAP_FLAGS = {"gap", "断档", "dangdang", "discontinuity"}
MISSING_END = "MISSING_CLOSE"
MISSING_OPEN = "MISSING_OPEN"
FLAGGED_GAP = "FLAGGED_GAP"
OPEN_CLOSE_MISMATCH = "OPEN_CLOSE_MISMATCH"


@dataclass
class DayValidation:
    day_id: str
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def raise_if_unusable(self) -> None:
        if not self.ok:
            raise DayNotUsable(self.day_id, self.errors)


class DayNotUsable(RuntimeError):
    """缺结尾或标有断档的日子：不得补价，研究席拒绝出表。"""

    def __init__(self, day_id: str, errors: list[str]):
        self.day_id = day_id
        self.errors = errors
        super().__init__(f"交易日 {day_id} 不可用于研究：{'; '.join(errors)}")


def validate_day(day: DayTape) -> DayValidation:
    errors: list[str] = []
    warnings: list[str] = []

    if any(str(f).strip().lower() in GAP_FLAGS or f in GAP_FLAGS for f in day.flags):
        errors.append(f"{FLAGGED_GAP}: 日带被标记断档（flags={day.flags}），禁止擅自补价")

    for cid, tape in day.contracts.items():
        ts = {q.t for q in tape.quotes if q.valid}
        if day.open_t not in ts:
            errors.append(f"{MISSING_OPEN}: 合约 {cid} 缺少开盘拍 t={day.open_t} 的有效价")
        if day.close_t not in ts:
            errors.append(f"{MISSING_END}: 合约 {cid} 缺少结尾拍 t={day.close_t} 的有效价（缺结尾，不补价）")
        # 开闭时刻必须与整日声明一致
        if tape.quotes:
            qts = sorted(ts)
            if qts and (qts[0] != day.open_t or qts[-1] != day.close_t):
                warnings.append(
                    f"{OPEN_CLOSE_MISMATCH}: 合约 {cid} 实际首末拍 {qts[0]}..{qts[-1]} "
                    f"与声明开闭 {day.open_t}..{day.close_t} 不一致"
                )

    return DayValidation(day.day_id, not errors, errors, warnings)


def resolve_band(day: DayTape, revision: int, contract: str) -> list[Quote]:
    """把某合约在第 revision 版认可的行情解析为按拍排序、每拍一条的末条序列。"""
    tape = day.contracts[contract]
    recognized = [q for q in tape.quotes if q.valid and q.rev <= revision]
    by_t: dict[int, Quote] = {}
    for q in recognized:
        cur = by_t.get(q.t)
        # 当期版本认可的末条：同刻取 seq 最大；seq 相同则后录入者覆盖
        if cur is None or (q.seq, q.rev) >= (cur.seq, cur.rev):
            by_t[q.t] = q
    return [by_t[t] for t in sorted(by_t)]


@dataclass
class Segment:
    segment_id: str
    contract: str
    index: int
    t_prev: int
    t_cur: int
    p_prev: int | float
    p_cur: int | float
    delta: int | float

    @property
    def lo(self) -> int:
        return self.t_prev

    @property
    def hi(self) -> int:
        return self.t_cur

    @property
    def interval(self) -> str:
        return interval_label(self.t_prev, self.t_cur)

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "contract": self.contract,
            "index": self.index,
            "interval": self.interval,
            "t_prev": self.t_prev,
            "t_cur": self.t_cur,
            "price_prev": self.p_prev,
            "price_cur": self.p_cur,
            "signed_delta": self.delta,
        }


def build_segments(quotes: list[Quote], contract: str, day_id: str, revision: int) -> list[Segment]:
    segs: list[Segment] = []
    for i in range(1, len(quotes)):
        a, b = quotes[i - 1], quotes[i]
        if b.t <= a.t:
            raise ValueError(f"{day_id}/{contract} 修订 {revision} 存在非递增拍 {a.t}->{b.t}")
        segs.append(
            Segment(
                segment_id=f"{day_id}:r{revision}:{contract}:S{i-1}",
                contract=contract,
                index=i - 1,
                t_prev=a.t,
                t_cur=b.t,
                p_prev=a.price,
                p_cur=b.price,
                delta=b.price - a.price,
            )
        )
    return segs


@dataclass
class OverlapTerm:
    term_id: str
    x_segment_id: str
    y_segment_id: str
    x_interval: str
    y_interval: str
    overlap_interval: str
    overlap_length: int
    x_delta: int | float
    y_delta: int | float
    product: int | float
    x_index: int
    y_index: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "term_id": self.term_id,
            "x_segment_id": self.x_segment_id,
            "y_segment_id": self.y_segment_id,
            "x_interval": self.x_interval,
            "y_interval": self.y_interval,
            "overlap_interval": self.overlap_interval,
            "overlap_length": self.overlap_length,
            "x_signed_delta": self.x_delta,
            "y_signed_delta": self.y_delta,
            "product": self.product,
        }


@dataclass
class SquareItem:
    square_id: str
    y_segment_id: str
    interval: str
    y_delta: int | float
    square: int | float

    def to_dict(self) -> dict[str, Any]:
        return {
            "square_id": self.square_id,
            "y_segment_id": self.y_segment_id,
            "interval": self.interval,
            "y_signed_delta": self.y_delta,
            "square": self.square,
        }


def compute_table(day: DayTape, revision: int, *, published_at: str | None = None) -> dict[str, Any]:
    """计算某修订版的逐段对照表（含全部可追溯项与汇总）。

    对不可用日（断档/缺结尾）抛 DayNotUsable。
    """
    validation = validate_day(day)
    validation.raise_if_unusable()

    x_quotes = resolve_band(day, revision, "X")
    y_quotes = resolve_band(day, revision, "Y")
    x_segs = build_segments(x_quotes, "X", day.day_id, revision)
    y_segs = build_segments(y_quotes, "Y", day.day_id, revision)

    terms: list[OverlapTerm] = []
    for xs in x_segs:
        for ys in y_segs:
            bounds = overlap_bounds(xs.lo, xs.hi, ys.lo, ys.hi)
            if bounds is None:
                continue  # 无正长度重叠（含正好接头），不计
            lo, hi = bounds
            terms.append(
                OverlapTerm(
                    term_id=f"T-{len(terms)+1:03d}",
                    x_segment_id=xs.segment_id,
                    y_segment_id=ys.segment_id,
                    x_interval=xs.interval,
                    y_interval=ys.interval,
                    overlap_interval=interval_label(lo, hi),
                    overlap_length=hi - lo,
                    x_delta=xs.delta,
                    y_delta=ys.delta,
                    product=xs.delta * ys.delta,
                    x_index=xs.index,
                    y_index=ys.index,
                )
            )

    square_items: list[SquareItem] = [
        SquareItem(
            square_id=f"Q-{i+1:03d}",
            y_segment_id=ys.segment_id,
            interval=ys.interval,
            y_delta=ys.delta,
            square=ys.delta * ys.delta,
        )
        for i, ys in enumerate(y_segs)
    ]

    co_movement = sum(t.product for t in terms)
    y_ss = sum(q.square for q in square_items)
    denom_zero = y_ss == 0

    return {
        "schema": "hedgebook.research_table/v1",
        "day_id": day.day_id,
        "day_name": day.name,
        "revision": revision,
        "revision_label": f"R{revision}",
        "published_at": published_at,
        "handover": "archived_segment_table",
        "time_unit": "beat",
        "interval_convention": "(t_prev, t_cur]",
        "open_t": day.open_t,
        "close_t": day.close_t,
        "validation": {
            "ok": validation.ok,
            "errors": validation.errors,
            "warnings": validation.warnings,
        },
        "resolved_quotes": {
            "X": [q.__dict__ for q in x_quotes],
            "Y": [q.__dict__ for q in y_quotes],
        },
        "x_segments": [s.to_dict() for s in x_segs],
        "y_segments": [s.to_dict() for s in y_segs],
        "overlap_terms": [t.to_dict() for t in terms],
        "y_square_items": [q.to_dict() for q in square_items],
        "co_movement": co_movement,
        "y_ss": y_ss,
        "denominator_zero": denom_zero,
        "target_rule": "target_net_sold = co_movement / y_ss * x_exposure （套保席按自身暴露计算；负=买入）",
        "trace_note": "每个乘积项均带 x_segment_id/y_segment_id，可回查原始相邻价与重叠区间；接头对不出现在表中。",
    }


def table_from_band(band: dict[str, Any], *, published_at: str | None = None) -> dict[str, Any]:
    """从研究席留存的某版价带快照现场重算对照表（交接方案 B 的入口）。

    价带中每拍只剩当期认可末条；重建为 DayTape 后走同一套计算，
    保证“指定交易日及修订号现场计算，回交可逐项核对”。
    """
    day = DayTape(
        day_id=band["day_id"],
        name=band.get("day_name", band["day_id"]),
        open_t=int(band["open_t"]),
        close_t=int(band["close_t"]),
        contracts={
            cid: ContractTape(
                contract=cid,
                quotes=[Quote(**q) if isinstance(q, dict) else q for q in qs],
            )
            for cid, qs in band["quotes"].items()
        },
        flags=band.get("flags", []),
        note=band.get("note", ""),
    )
    return compute_table(day, int(band["revision"]), published_at=published_at or band.get("published_at"))


def target_for_exposure(table: dict[str, Any], exposure: int) -> Fraction | None:
    """套保席目标：共同变动量 / Y 平方和 × X 暴露份数。分母 0 -> None（无标尺）。"""
    if table["denominator_zero"] or table["y_ss"] == 0:
        return None
    return Fraction(int(table["co_movement"]), int(table["y_ss"])) * int(exposure)


# ---------- 渲染：CSV / Markdown ----------

def terms_csv(table: dict[str, Any]) -> str:
    lines = [
        "term_id,x_segment_id,y_segment_id,x_interval,y_interval,overlap_interval,"
        "overlap_length,x_signed_delta,y_signed_delta,product"
    ]
    for t in table["overlap_terms"]:
        lines.append(
            ",".join(
                [
                    t["term_id"],
                    t["x_segment_id"],
                    t["y_segment_id"],
                    t["x_interval"],
                    t["y_interval"],
                    t["overlap_interval"],
                    str(t["overlap_length"]),
                    str(t["x_signed_delta"]),
                    str(t["y_signed_delta"]),
                    str(t["product"]),
                ]
            )
        )
    return "\n".join(lines) + "\n"


def squares_csv(table: dict[str, Any]) -> str:
    lines = ["square_id,y_segment_id,interval,y_signed_delta,square"]
    for q in table["y_square_items"]:
        lines.append(
            ",".join(
                [q["square_id"], q["y_segment_id"], q["interval"], str(q["y_signed_delta"]), str(q["square"])]
            )
        )
    return "\n".join(lines) + "\n"


def table_markdown(table: dict[str, Any]) -> str:
    out: list[str] = []
    out.append(f"# 逐段对照表 · {table['day_name']}（{table['day_id']}）修订 {table['revision_label']}")
    out.append("")
    out.append(f"- 区间口径：左开右闭 `(t_prev, t_cur]`；重叠按正长度计，正好接头不计")
    out.append(f"- 共同变动量 Σ(ΔX·ΔY) = **{table['co_movement']}**")
    out.append(f"- Y 段价差平方和 ΣΔY² = **{table['y_ss']}**")
    if table["denominator_zero"]:
        out.append("- ⚠️ Y 平方和为 0：分母零，套保目标列为**无标尺**")
    out.append("")
    out.append("## X 段")
    out.append("| 段 | 区间 | 前价 | 末价 | 有符号价差 ΔX |")
    out.append("|---|---|---:|---:|---:|")
    for s in table["x_segments"]:
        out.append(f"| {s['segment_id']} | {s['interval']} | {s['price_prev']} | {s['price_cur']} | {s['signed_delta']} |")
    out.append("")
    out.append("## Y 段")
    out.append("| 段 | 区间 | 前价 | 末价 | 有符号价差 ΔY | ΔY² |")
    out.append("|---|---|---:|---:|---:|---:|")
    for s, q in zip(table["y_segments"], table["y_square_items"]):
        out.append(f"| {s['segment_id']} | {s['interval']} | {s['price_prev']} | {s['price_cur']} | {s['signed_delta']} | {q['square']} |")
    out.append("")
    out.append("## 重叠乘积逐项对照（每项可回查两段）")
    out.append("| 项 | X 段 / 区间 | Y 段 / 区间 | 重叠区间(长度) | ΔX | ΔY | 乘积 |")
    out.append("|---|---|---|---|---:|---:|---:|")
    for t in table["overlap_terms"]:
        out.append(
            f"| {t['term_id']} | `{t['x_segment_id']}` {t['x_interval']} "
            f"| `{t['y_segment_id']}` {t['y_interval']} "
            f"| {t['overlap_interval']}({t['overlap_length']}) "
            f"| {t['x_signed_delta']} | {t['y_signed_delta']} | **{t['product']}** |"
        )
    out.append("")
    out.append(f"**合计：共同变动量 = {table['co_movement']}；Y 平方和 = {table['y_ss']}。**")
    out.append("")
    return "\n".join(out)
