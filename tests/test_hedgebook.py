"""hedgebook 黄金口径与端到端测试。

运行：
  cd /workspace && python3 -m unittest discover -s tests -v
  cd /workspace && python3 -m hedgebook.cli selftest
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.request
from fractions import Fraction

from hedgebook.archive import Store, load_json
from hedgebook.demo import run_demo
from hedgebook.domain import Quote
from hedgebook.fixtures import (
    BAD_GAP_ID,
    BAD_NO_CLOSE_ID,
    FULL_DAY_ID,
    LESSON_DAY_ID,
    bad_gap_day,
    bad_no_close_day,
    full_day,
    lesson_case_results,
    lesson_day,
    lesson_seat_state,
)
from hedgebook.hedge import match
from hedgebook.research import DayNotUsable, compute_table, target_for_exposure, validate_day
from hedgebook.web import build_server


class LessonMathTests(unittest.TestCase):
    def test_lesson_r1_golden(self):
        t = compute_table(lesson_day(), 1)
        self.assertEqual(t["co_movement"], 5)
        self.assertEqual(t["y_ss"], 6)
        self.assertEqual([x["product"] for x in t["overlap_terms"]], [2, 4, -2, 1])
        self.assertEqual([q["square"] for q in t["y_square_items"]], [1, 4, 1])
        target = target_for_exposure(t, 6)
        self.assertEqual(target, Fraction(5))

    def test_lesson_r2_correction_golden(self):
        t = compute_table(lesson_day(), 2)
        self.assertEqual(t["co_movement"], 3)
        self.assertEqual(t["y_ss"], 2)
        self.assertEqual([x["product"] for x in t["overlap_terms"]], [2, 0, 0, 1])
        self.assertEqual([q["square"] for q in t["y_square_items"]], [1, 0, 1])
        self.assertEqual(target_for_exposure(t, 6), Fraction(9))

    def test_lesson_cases_engine_scenarios(self):
        res = lesson_case_results()
        a = res["cases"]["A_initial_sell_five"]["decision"]
        b = res["cases"]["B_corrected_book_six_short_three"]["decision"]
        c = res["cases"]["C_restored_book_two_sell_two"]["decision"]
        self.assertEqual((a["side"], a["filled_lots"], a["net_after"]), ("SELL", 5, 5))
        self.assertEqual(a["total_traded_amount"], 109)
        self.assertEqual((b["side"], b["filled_lots"], b["net_after"]), ("SELL", 6, 6))
        self.assertEqual(b["unfilled_target_text"], "3")
        self.assertEqual((c["side"], c["filled_lots"], c["net_after"]), ("SELL", 2, 2))


class FullDayTests(unittest.TestCase):
    def setUp(self):
        self.t1 = compute_table(full_day(), 1)
        self.t2 = compute_table(full_day(), 2)

    def test_same_timestamp_last_record_wins(self):
        y4 = [q for q in self.t1["resolved_quotes"]["Y"] if q["t"] == 4]
        self.assertEqual(len(y4), 1)
        self.assertEqual(y4[0]["price"], 102)  # 102.6 初报被末条覆盖

    def test_r1_overlaps_and_touch_exclusion(self):
        self.assertEqual([t["product"] for t in self.t1["overlap_terms"]], [2, 4, -2, 1, 6, 2])
        self.assertEqual([t["overlap_length"] for t in self.t1["overlap_terms"]], [1, 1, 1, 1, 2, 2])
        self.assertEqual(self.t1["co_movement"], 13)
        self.assertEqual(self.t1["y_ss"], 19)
        # 所有入表项都是正长度
        self.assertTrue(all(t["overlap_length"] > 0 for t in self.t1["overlap_terms"]))
        # 正好接头的零长度区间不得作为重叠项出现
        self.assertFalse(any(t["overlap_interval"] == "(4, 4]" for t in self.t1["overlap_terms"]))

    def test_r2_correction(self):
        self.assertEqual([t["product"] for t in self.t2["overlap_terms"]], [2, -2, 1, -2, 6, 4])
        self.assertEqual(self.t2["co_movement"], 9)
        self.assertEqual(self.t2["y_ss"], 31)
        self.assertEqual(target_for_exposure(self.t2, 19), Fraction(171, 31))

    def test_every_term_traceable_to_segments(self):
        xids = {s["segment_id"] for s in self.t1["x_segments"]}
        yids = {s["segment_id"] for s in self.t1["y_segments"]}
        for t in self.t1["overlap_terms"]:
            self.assertIn(t["x_segment_id"], xids)
            self.assertIn(t["y_segment_id"], yids)
        for q in self.t1["y_square_items"]:
            self.assertIn(q["y_segment_id"], yids)


class ValidationTests(unittest.TestCase):
    def test_missing_close_rejected(self):
        d = bad_no_close_day()
        v = validate_day(d)
        self.assertFalse(v.ok)
        self.assertTrue(any("MISSING_CLOSE" in e for e in v.errors))
        with self.assertRaises(DayNotUsable):
            compute_table(d, 1)

    def test_gap_flag_rejected(self):
        d = bad_gap_day()
        v = validate_day(d)
        self.assertFalse(v.ok)
        self.assertTrue(any("FLAGGED_GAP" in e for e in v.errors))
        with self.assertRaises(DayNotUsable):
            compute_table(d, 1)

    def test_no_interpolation_code_path(self):
        # 反面日的缺失拍在解析结果中也不存在，且系统不生成补价
        d = bad_no_close_day()
        from hedgebook.research import resolve_band
        yq = resolve_band(d, 1, "Y")
        self.assertEqual([q.t for q in yq], [0, 1, 3])


class MatcherObjectiveTests(unittest.TestCase):
    def _seat(self, **kw):
        s = lesson_seat_state()
        s.update(kw)
        return s

    def test_half_target_tie_prefers_min_new_lots(self):
        # 构造 C/S*E = 5.5：C=11,S=2,E=1（Y 两段平方和 2，共同量 11）
        table = {
            "denominator_zero": False, "co_movement": 11, "y_ss": 2,
        }
        seat = self._seat(net_sold=0, x_exposure=1,
                          book={"bids": [{"price": 100, "size": 10, "seq": 1}], "asks": []},
                          limits={"min_net_sold": -100, "max_net_sold": 100})
        dec = match(seat, table)
        # q=5 与 q=6 距 5.5 均为 0.5 -> 选新增更少的 q=5
        self.assertEqual(dec["chosen_q"], 5)
        self.assertEqual(dec["net_after"], 5)
        self.assertTrue(dec["objective"]["tie_break_min_new_lots"])

    def test_denominator_zero_is_no_ruler(self):
        table = {"denominator_zero": True, "co_movement": 0, "y_ss": 0}
        seat = self._seat()
        dec = match(seat, table)
        self.assertEqual(dec["status"], "NO_RULER")
        self.assertEqual(dec["filled_lots"], 0)
        self.assertEqual(seat["net_sold"], 0)  # 不动持仓

    def test_position_limit_clamps(self):
        table = {"denominator_zero": False, "co_movement": 9, "y_ss": 2}  # T=9 E=6? 用 seat E=6
        seat = self._seat(net_sold=0, x_exposure=6,
                          book={"bids": [{"price": 22, "size": 6, "seq": 1}], "asks": []},
                          limits={"min_net_sold": -20, "max_net_sold": 3})  # 上限只允许净卖3
        dec = match(seat, table)
        # 可行 q<=3；目标9 -> q=3 最优
        self.assertEqual(dec["chosen_q"], 3)
        self.assertEqual(dec["net_after"], 3)

    def test_buy_direction_and_ask_sweep(self):
        table = {"denominator_zero": False, "co_movement": 9, "y_ss": 31}  # T=9/31*E
        seat = self._seat(net_sold=13, x_exposure=19,
                          book={"bids": [], "asks": [{"price": 106.0, "size": 3, "seq": 1},
                                                     {"price": 106.5, "size": 5, "seq": 2}]},
                          limits={"min_net_sold": -30, "max_net_sold": 60})
        dec = match(seat, table)
        # T = 171/31 ≈ 5.516；从 13 出发最优 q=-7（净6，差15/31）
        self.assertEqual(dec["side"], "BUY")
        self.assertEqual(dec["chosen_q"], -7)
        self.assertEqual([f["filled_lots"] for f in dec["tier_fills"]], [3, 4])
        self.assertEqual(dec["total_traded_amount"], 744.0)
        self.assertEqual(seat["net_sold"], 6)
        self.assertEqual(seat["book"]["asks"][1]["size"], 1)

    def test_sequential_sweep_never_skips_levels(self):
        seat = self._seat(net_sold=0,
                          book={"bids": [{"price": 10, "size": 2, "seq": 1},
                                         {"price": 9, "size": 2, "seq": 2},
                                         {"price": 8, "size": 2, "seq": 3}], "asks": []})
        table = {"denominator_zero": False, "co_movement": 1, "y_ss": 1}  # T=E=6? E=6 -> 6
        dec = match(seat, table)
        self.assertEqual(dec["filled_lots"], 6)
        self.assertEqual([f["level_index"] for f in dec["tier_fills"]], [0, 1, 2])
        self.assertEqual([f["filled_lots"] for f in dec["tier_fills"]], [2, 2, 2])


class PersistenceAndDemoTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="hedgebook-test-")
        self.store = Store(self.root).init()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_receipt_immutable_and_chain(self):
        from hedgebook.hedge import issue_from_table
        seat = lesson_seat_state()
        self.store.save_seat(seat)
        table = compute_table(lesson_day(), 1, published_at="test")
        paths = self.store.publish_table(table)
        order, receipt, dec = issue_from_table(
            self.store, "lesson", table, source="table", table_path=paths["desktop_table"])
        self.assertEqual(receipt["receipt_id"], "RCPT-0001")
        self.assertEqual(receipt["filled_lots"], 5)
        with self.assertRaises(FileExistsError):
            self.store.save_receipt(receipt)
        # 回单可从磁盘查回，且引用表 sha 可校验
        again = self.store.load_receipt("RCPT-0001")
        self.assertEqual(again["research_ref"]["table_sha256"],
                         receipt["research_ref"]["table_sha256"])
        self.assertTrue(os.path.exists(receipt["research_ref"]["table_path"]))

    def test_full_demo_arc(self):
        summary = run_demo(self.root, fresh=True)
        ids = [r["receipt_id"] for r in summary["receipts"]]
        self.assertEqual(ids, ["RCPT-0001", "RCPT-0002", "RCPT-0003", "RCPT-0004", "RCPT-0005"])
        by_id = {r["receipt_id"]: r for r in summary["receipts"]}
        self.assertEqual(by_id["RCPT-0001"]["filled_lots"], 5)   # 第一张回单实卖五
        self.assertEqual(by_id["RCPT-0001"]["day"], LESSON_DAY_ID)
        self.assertEqual(by_id["RCPT-0004"]["filled_lots"], 13)  # 整日带当时成交13
        self.assertEqual(by_id["RCPT-0004"]["day"], FULL_DAY_ID)
        self.assertEqual(by_id["RCPT-0005"]["side"], "BUY")
        self.assertEqual(by_id["RCPT-0005"]["filled_lots"], 7)
        # 报告与桌面/归档产物存在
        self.assertTrue(os.path.exists(os.path.join(self.root, "DEMO_REPORT.md")))
        self.assertTrue(os.path.exists(os.path.join(
            self.root, "desktop", FULL_DAY_ID, "rev-0001", "table.md")))
        # 事件流记录了暂停/恢复/发单/回单
        kinds = {e["kind"] for e in self.store.read_events()}
        self.assertIn("research_gate", kinds)
        self.assertIn("table_published", kinds)
        self.assertIn("receipt_issued", kinds)
        self.assertIn("calc_job_waiting_gate", kinds)
        self.assertIn("calc_job_done", kinds)

    def test_web_api_overview_and_table(self):
        run_demo(self.root, fresh=True)
        httpd = build_server(self.root, port=0)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/overview", timeout=5) as resp:
                overview = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(len(overview["receipts"]), 5)
            self.assertTrue(overview["gate"]["calculation_enabled"])
            url = f"http://127.0.0.1:{port}/api/table/{FULL_DAY_ID}/1"
            with urllib.request.urlopen(url, timeout=5) as resp:
                table = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(table["co_movement"], 13)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
                page = resp.read().decode("utf-8")
            self.assertIn("hedgebook", page)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
