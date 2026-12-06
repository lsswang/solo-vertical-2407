"""基础类型与序列化工具。

时间坐标一律用整数“拍” t 表示（同一日历钟点在两个合约上换算到同一拍格）。
段统一为左开右闭区间 ``(t_prev, t_cur]``，与题面口径一致：
相邻有效价产生该段，有符号价差 = 末价 - 首价。
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from typing import Any, Iterable


def to_jsonable(obj: Any) -> Any:
    """把 Fraction / dataclass 等转成 JSON 可落盘结构。"""
    if isinstance(obj, Fraction):
        return {"__fraction__": True, "num": obj.numerator, "den": obj.denominator}
    if hasattr(obj, "__dataclass_fields__"):
        return {k: to_jsonable(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    return obj


def dumps(obj: Any, *, indent: int = 2) -> str:
    return json.dumps(to_jsonable(obj), ensure_ascii=False, indent=indent, sort_keys=False)


def load_json(path: str | os.PathLike[str]) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: str | os.PathLike[str], obj: Any) -> None:
    path = os.fspath(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(dumps(obj))
        fh.write("\n")
    os.replace(tmp, path)


def sha256_file(path: str | os.PathLike[str]) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def frac_from_jsonable(v: Any) -> Fraction | None:
    if isinstance(v, dict) and v.get("__fraction__"):
        return Fraction(int(v["num"]), int(v["den"]))
    return None


@dataclass(frozen=True)
class Quote:
    """一条行情记录。

    rev: 该记录所属/引入的行情修订号；解析第 R 版时只承认 rev <= R 的记录，
         同一时刻取 seq 最大（当期版本认可的末条）。
    seq: 异步到达/录入顺序，用于同刻修订定末条。
    """
    contract: str
    day: str
    t: int
    price: int | float
    rev: int
    seq: int
    note: str = ""
    valid: bool = True


@dataclass
class ContractTape:
    contract: str
    quotes: list[Quote] = field(default_factory=list)


@dataclass
class DayTape:
    day_id: str
    name: str
    open_t: int
    close_t: int
    contracts: dict[str, ContractTape]
    flags: list[str] = field(default_factory=list)
    note: str = ""


def interval_label(lo_exclusive: int, hi_inclusive: int) -> str:
    return f"({lo_exclusive}, {hi_inclusive}]"


def overlap_length(a_lo: int, a_hi: int, b_lo: int, b_hi: int) -> int:
    """两个左开右闭段的正长度重叠长度；正好接头（长度 0）返回 0。"""
    return max(0, min(a_hi, b_hi) - max(a_lo, b_lo))


def overlap_bounds(a_lo: int, a_hi: int, b_lo: int, b_hi: int) -> tuple[int, int] | None:
    """返回重叠段的 (开端, 闭端)；无正长度重叠返回 None。"""
    lo = max(a_lo, b_lo)
    hi = min(a_hi, b_hi)
    if hi > lo:
        return lo, hi
    return None
