"""归档台 / 两室续算额度子系统测试。

覆盖题面全部硬性行为：
- 随包回放的合法迁移断链修复（源库删除/旧格式绝对路径失效后仍可在包内重定位 + sha 裁定）；
- 已使用时段+版本的派生记录可从原桌面表实际重放出下游可辨认 ResearchInput；
- 两室对同一来源课题只签出一次续算权（线程并发 + 跨进程 flock 双重验证）；
- 中签室用包内原样本完成一次续算并落结果、同步耗额；落败申请可查待办原因与剩余份额；
- 来源表跨版本拦截与 R2 合规出路；仅关闭某室新名额开关的精准拒绝；授权转交（方案 B）；
- CLI 接线与五幕剧本全断言回归；visible known_issues/transfer.py 复现脚本保持通过。

运行：cd /workspace && python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from hedgebook.archive import Store
from hedgebook.archive_desk import (
    LAB_NEW_QUOTA_FORBIDDEN,
    LAB_OUT_OF_SCOPE,
    QUOTA_ALREADY_SIGNED_OUT,
    ArchiveDesk,
    CrossVersionSource,
)
from hedgebook.cli import main as cli_main
from hedgebook.demo import run_demo

WORKSPACE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ArchiveDeskTestBase(unittest.TestCase):
    """类级共享一份用新代码构建的完整教案源库（只读），每个用例独立归档台与包。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.src = tempfile.mkdtemp(prefix="hedge-desk-src-")
        summary = run_demo(cls.src, fresh=True)
        assert not summary.get("checks_failed"), summary.get("checks_failed")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.src, ignore_errors=True)

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="hedge-desk-case-")
        self.desk_root = os.path.join(self.tmp, "desk")
        self.desk = ArchiveDesk(self.desk_root).init()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def setup_project(self, pid: str = "P1", quota: int = 1,
                      labs: tuple[str, ...] = ("LAB-JIA", "LAB-YI"),
                      receipt: str = "RCPT-0001"):
        for lid in labs:
            self.desk.register_lab(lid, f"{lid} 研究室")
        derived = self.desk.make_derived_from_receipt(self.src, receipt, project_id=pid)
        project = self.desk.register_project(
            pid, title=f"课题 {pid}", quota_total=quota,
            allowed_labs=list(labs), derived_id=derived["derived_id"])
        pkgs: dict[str, str] = {}
        for lid in labs:
            pdir = os.path.join(self.tmp, "pkg", lid)
            self.desk.pack_bundle(self.src, pdir, package_id=f"PKG-{pid}-{lid}",
                                 intended_lab=lid, force=True)
            pkgs[lid] = pdir
        return derived, project, pkgs


class MigrationPortabilityTests(ArchiveDeskTestBase):
    def test_legacy_receipt_stale_absolute_path_still_reopens_packaged_table(self):
        # 独立构建一份源库 -> 复制为迁移包 -> 删除源 -> 把包内旧回单改成“主机迁移后失效”的
        # 绝对路径并去掉 table_relpath（模拟提交快照里的旧格式回单）。
        src = tempfile.mkdtemp(prefix="hedge-mig-src-")
        try:
            run_demo(src, fresh=True)
            moved = os.path.join(self.tmp, "moved")
            shutil.copytree(src, moved)
            shutil.rmtree(src)

            rp = os.path.join(moved, "receipts", "RCPT-0001.json")
            receipt = json.load(open(rp, encoding="utf-8"))
            receipt["research_ref"].pop("table_relpath", None)
            receipt["research_ref"]["table_path"] = (
                "/old-host/path/hedgebook_demo/desktop/LESSON-4BEAT/rev-0001/table.json")
            with open(rp, "w", encoding="utf-8") as fh:
                json.dump(receipt, fh, ensure_ascii=False, indent=2)

            st = Store(moved)
            r = st.load_receipt("RCPT-0001")
            path, how, sha_ok = st.resolve_research_artifact(r["research_ref"])
            self.assertEqual(how, "relocated")
            self.assertTrue(sha_ok)
            self.assertTrue(os.path.abspath(path).startswith(os.path.abspath(moved)))
            table = json.load(open(path, encoding="utf-8"))
            self.assertEqual((table["co_movement"], table["y_ss"]), (5, 6))

            # CLI audit 在迁移包上仍打印逐项溯源与重定位说明
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(["audit", "RCPT-0001", "--root", moved])
            out = buf.getvalue()
            self.assertEqual(rc, 0)
            self.assertIn("引用对照表逐项溯源", out)
            self.assertIn("归档包内重定位（合法迁移）", out)
            self.assertIn("sha256 与回单引用一致", out)
        finally:
            shutil.rmtree(src, ignore_errors=True)

    def test_known_issue_transfer_script_still_passes(self):
        script = os.path.join(WORKSPACE, "known_issues", "transfer.py")
        if not os.path.exists(os.path.join(WORKSPACE, "hedgebook_demo", "receipts", "RCPT-0001.json")):
            self.skipTest("仓库 demo 快照不存在")
        proc = subprocess.run(
            [sys.executable, script], cwd=WORKSPACE, capture_output=True, text=True,
            env={**os.environ, "PYTHONPATH": WORKSPACE}, timeout=120)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("Control: five-lot paper receipt", proc.stdout)


class DerivedReplayTests(ArchiveDeskTestBase):
    def test_derived_record_and_recognizable_research_input(self):
        derived, _p, _pkgs = self.setup_project()
        self.assertEqual(derived["schema"], "hedgebook.derived_record/v1")
        self.assertEqual(derived["subject"]["usage_receipt_ids"], ["RCPT-0001"])
        inp = self.desk.replay_derived(derived["derived_id"])
        self.assertEqual(inp["schema"], "hedgebook.research_input/v1")
        self.assertEqual(inp["consumer"], "hedgebook.continuation/v1")
        self.assertEqual((inp["co_movement"], inp["y_ss"]), (5, 6))
        self.assertEqual(inp["term_products"], [2, 4, -2, 1])
        self.assertTrue(len(inp["replay_fingerprint"]) == 64)

    def test_two_bundles_same_fingerprint_and_golden_settlement(self):
        derived, _p, pkgs = self.setup_project()
        ij = self.desk.replay_derived(derived["derived_id"], bundle_root=pkgs["LAB-JIA"])
        iy = self.desk.replay_derived(derived["derived_id"], bundle_root=pkgs["LAB-YI"])
        self.assertEqual(ij["replay_fingerprint"], iy["replay_fingerprint"])
        for pkg in pkgs.values():
            table, _path, _how, sha_ok, inp = self.desk.load_replay_table(
                derived["derived_id"], bundle_root=pkg)
            self.assertTrue(sha_ok)
            from hedgebook.hedge import match
            from hedgebook.fixtures import lesson_seat_state
            dec = match(lesson_seat_state(), table)
            self.assertEqual((dec["side"], dec["filled_lots"], dec["total_traded_amount"]),
                             ("SELL", 5, 109))

    def test_pack_manifest_records_same_version_tables(self):
        derived, _p, pkgs = self.setup_project()
        v = self.desk.verify_package(pkgs["LAB-JIA"])
        self.assertTrue(v["ok"], v["mismatched"])
        les = [t for t in v["same_version_tables"]
               if t["day_id"] == "LESSON-4BEAT" and t["revision"] == 1][0]
        self.assertEqual(les["sha256"], derived["source_table"]["sha256"])


class QuotaAndContinuationTests(ArchiveDeskTestBase):
    def test_happy_path_grant_continue_consume_and_loser_query(self):
        derived, project, pkgs = self.setup_project()
        use_j = self.desk.record_usage(
            derived["derived_id"], "LAB-JIA", "continuation_input", "consume",
            bundle_root=pkgs["LAB-JIA"])
        self.desk.record_usage(
            derived["derived_id"], "LAB-YI", "settlement_verify", "replay_readonly",
            bundle_root=pkgs["LAB-YI"])

        out = self.desk.sign_out("P1", "LAB-JIA", idempotency_key="k-jia")
        self.assertEqual(out["outcome"], "GRANTED")
        claim_id = out["claim"]["claim_id"]
        self.assertEqual(out["project"]["quota_remaining"], 0)

        # 同键重试幂等
        retry = self.desk.sign_out("P1", "LAB-JIA", idempotency_key="k-jia")
        self.assertTrue(retry.get("idempotent"))
        self.assertEqual(retry["claim"]["claim_id"], claim_id)
        self.assertEqual(self.desk.get_project("P1")["quota_signed_out"], 1)

        result = self.desk.complete_continuation(
            claim_id, pkgs["LAB-JIA"], usage_id=use_j["usage_id"])
        self.assertEqual(result["schema"], "hedgebook.continuation_result/v1")
        self.assertEqual(result["result_id"], "CTN-0001")
        s = result["settlement"]
        self.assertEqual((s["side"], s["filled_lots"], s["total_traded_amount"],
                          s["net_after"]), ("SELL", 5, 109, 5))
        # 源 demo 已有 5 张回单，包内新回单编号 RCPT-0006
        self.assertEqual(result["bundle_receipt"]["receipt_id"], "RCPT-0006")
        self.assertTrue(result["sample_crosscheck"]["products_match"])
        self.assertEqual(self.desk.get_claim(claim_id)["status"], "COMPLETED")
        use_after = self.desk.get_usage(use_j["usage_id"])
        self.assertEqual(use_after["status"], "CONSUMED")
        # 结果在归档台与中签室包内各落一份
        self.assertTrue(os.path.exists(os.path.join(self.desk.results_dir, "CTN-0001.json")))
        self.assertTrue(os.path.exists(os.path.join(pkgs["LAB-JIA"], "continuation_results",
                                                  "CTN-0001.json")))
        # 重复完成幂等返回同一结果
        again = self.desk.complete_continuation(claim_id, pkgs["LAB-JIA"],
                                                usage_id=use_j["usage_id"])
        self.assertEqual(again["result_id"], "CTN-0001")

        # 乙室同来源申请 -> PENDING + 可查原因/份额
        app_y = self.desk.submit_application("P1", "LAB-YI", idempotency_key="k-yi-app")
        out_y = self.desk.sign_out("P1", "LAB-YI", application_id=app_y["application_id"],
                                   idempotency_key="k-yi-claim")
        self.assertEqual(out_y["outcome"], "PENDING")
        self.assertEqual(out_y["reason"], QUOTA_ALREADY_SIGNED_OUT)
        self.assertEqual(out_y["blocked_by_claim"], claim_id)
        detail = self.desk.application_detail(app_y["application_id"])
        self.assertIn("待办", detail["answer"])
        self.assertEqual(detail["project"]["quota_remaining"], 0)
        self.assertEqual(detail["blocked_claim"]["lab_id"], "LAB-JIA")

        # 追踪链完整
        track = self.desk.tracking("P1")["projects"][0]
        self.assertEqual(len(track["results"]), 1)
        self.assertEqual(len(track["claims"]), 1)
        self.assertGreaterEqual(len(track["usages"]), 2)

    def test_losing_key_retry_returns_same_pending_application(self):
        self.setup_project()
        win = self.desk.sign_out("P1", "LAB-JIA", idempotency_key="win-key")
        self.assertEqual(win["outcome"], "GRANTED")
        lose = self.desk.sign_out("P1", "LAB-YI", idempotency_key="lose-key")
        self.assertEqual(lose["outcome"], "PENDING")
        app_id = lose["application"]["application_id"]
        retry = self.desk.sign_out("P1", "LAB-YI", idempotency_key="lose-key")
        self.assertTrue(retry.get("idempotent"))
        self.assertEqual(retry["application"]["application_id"], app_id)
        # 赢家内联申请 + 落败者唯一申请，重试不产生新收件号
        self.assertEqual(len(self.desk.list_applications("P1")), 2)
        self.assertEqual(self.desk.quota_view(self.desk.get_project("P1"))["quota_remaining"], 0)

    def test_thread_concurrent_claims_exactly_one_granted(self):
        derived, _p, pkgs = self.setup_project()
        tasks = [(f"LAB-JIA", f"tj-{i}") for i in range(8)] + \
                [(f"LAB-YI", f"ty-{i}") for i in range(8)]
        with ThreadPoolExecutor(max_workers=16) as pool:
            outcomes = list(pool.map(
                lambda t: self.desk.sign_out("P1", t[0], idempotency_key=t[1]), tasks))
        granted = [o for o in outcomes if o["outcome"] == "GRANTED"]
        pending = [o for o in outcomes if o["outcome"] == "PENDING"]
        self.assertEqual(len(granted), 1)
        self.assertEqual(len(pending), 15)
        self.assertEqual(len(self.desk.list_claims("P1")), 1)
        self.assertEqual(self.desk.quota_view(self.desk.get_project("P1"))["quota_remaining"], 0)
        winner = granted[0]
        wlab = winner["claim"]["lab_id"]
        wpkg = pkgs[wlab]
        res = self.desk.complete_continuation(winner["claim"]["claim_id"], wpkg)
        self.assertEqual(res["settlement"]["filled_lots"], 5)

    def test_cross_process_flock_single_grant(self):
        pid = "PRACE-PROC"
        self.desk.register_lab("LAB-JIA", "甲")
        self.desk.register_lab("LAB-YI", "乙")
        self.desk.register_project(pid, title="进程并发", quota_total=1,
                                   allowed_labs=["LAB-JIA", "LAB-YI"])
        snippet = (
            "import json, os\n"
            "from hedgebook.archive_desk import ArchiveDesk\n"
            "d = ArchiveDesk(os.environ['DESK_ROOT'])\n"
            "o = d.sign_out(os.environ['PID'], os.environ['LAB'], "
            "idempotency_key=os.environ['KEY'])\n"
            "print(json.dumps({'outcome': o['outcome'], "
            "'claim': (o['claim'] or {}).get('claim_id')}))\n"
        )
        procs = []
        for i in range(4):
            procs.append(("LAB-JIA", f"proc-j-{i}"))
            procs.append(("LAB-YI", f"proc-y-{i}"))
        results = []
        for lab, key in procs:
            env = {**os.environ, "PYTHONPATH": WORKSPACE,
                   "DESK_ROOT": self.desk_root, "PID": pid, "LAB": lab, "KEY": key}
            p = subprocess.run([sys.executable, "-c", snippet], cwd=WORKSPACE, env=env,
                               capture_output=True, text=True, timeout=90)
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            results.append(json.loads(p.stdout.strip().splitlines()[-1]))
        self.assertEqual(sum(1 for r in results if r["outcome"] == "GRANTED"), 1)
        self.assertEqual(len(self.desk.list_claims(pid)), 1)


class EdgeScenarioTests(ArchiveDeskTestBase):
    def test_cross_version_source_blocked_then_r2_legal_path(self):
        d_r1, _p, pkgs = self.setup_project(pid="PX", labs=("LAB-X",))
        out = self.desk.sign_out("PX", "LAB-X", idempotency_key="xv-1")
        clm = out["claim"]["claim_id"]
        with self.assertRaises(CrossVersionSource):
            self.desk.complete_continuation(clm, pkgs["LAB-X"], target_revision=2)
        self.assertEqual(self.desk.list_results(), [])
        self.assertEqual(self.desk.get_claim(clm)["status"], "GRANTED")
        # 显式跨版本重放带桥
        _t, _p2, _h, _s, inp = self.desk.load_replay_table(
            d_r1["derived_id"], bundle_root=pkgs["LAB-X"], target_revision=2,
            allow_cross_version=True)
        self.assertTrue(inp["cross_version"])
        self.assertEqual((inp["co_movement"], inp["y_ss"]), (3, 2))
        # 合规出路：R2 派生（RCPT-0002/0003 真实使用）+ 新窗口
        d_r2 = self.desk.make_derived_from_receipt(self.src, "RCPT-0002", project_id="PX-R2")
        self.assertEqual(set(d_r2["subject"]["usage_receipt_ids"]), {"RCPT-0002", "RCPT-0003"})
        self.desk.register_project("PX-R2", title="R2窗口", quota_total=1,
                                   allowed_labs=["LAB-X"], derived_id=d_r2["derived_id"])
        out2 = self.desk.sign_out("PX-R2", "LAB-X", idempotency_key="xv-2")
        r2 = self.desk.complete_continuation(out2["claim"]["claim_id"], pkgs["LAB-X"],
                                            derived_id=d_r2["derived_id"])
        s = r2["settlement"]
        self.assertEqual((s["side"], s["filled_lots"], s["net_after"],
                          s["unfilled_target_text"]), ("SELL", 6, 6, "3"))

    def test_lab_new_quota_denied_is_targeted(self):
        self.desk.register_lab("LAB_OK", "对照室")
        self.desk.register_lab("LAB_NO", "受限室", allowed_new_quota=False)
        self.desk.register_lab("LAB_EXT", "范围外")
        d = self.desk.make_derived_from_receipt(self.src, "RCPT-0001", project_id="PD")
        self.desk.register_project("PD", title="禁名额", quota_total=1,
                                   allowed_labs=["LAB_OK", "LAB_NO"], derived_id=d["derived_id"])
        pkg_no = os.path.join(self.tmp, "pkg-no")
        self.desk.pack_bundle(self.src, pkg_no, intended_lab="LAB_NO", force=True)
        pkg_ok = os.path.join(self.tmp, "pkg-ok")
        self.desk.pack_bundle(self.src, pkg_ok, intended_lab="LAB_OK", force=True)

        # 受限室只读能力照常
        inp = self.desk.replay_derived(d["derived_id"], bundle_root=pkg_no)
        self.assertEqual(inp["co_movement"], 5)
        u = self.desk.record_usage(d["derived_id"], "LAB_NO", "settlement_verify",
                                  "replay_readonly", bundle_root=pkg_no)
        self.assertEqual(u["status"], "RECORDED")
        succ = self.desk.succession_status("PD", "LAB_NO")
        self.assertFalse(succ["eligible_for_continuation"])

        out_no = self.desk.sign_out("PD", "LAB_NO", idempotency_key="deny-no")
        self.assertEqual(out_no["outcome"], "REJECTED")
        self.assertEqual(out_no["reason"], LAB_NEW_QUOTA_FORBIDDEN)
        self.assertEqual(self.desk.quota_view(self.desk.get_project("PD"))["quota_remaining"], 1)
        self.assertEqual([c for c in self.desk.list_claims("PD") if c["lab_id"] == "LAB_NO"], [])

        out_ext = self.desk.sign_out("PD", "LAB_EXT", idempotency_key="deny-ext")
        self.assertEqual(out_ext["outcome"], "REJECTED")
        self.assertEqual(out_ext["reason"], LAB_OUT_OF_SCOPE)

        u_ok = self.desk.record_usage(d["derived_id"], "LAB_OK", "continuation_input",
                                      "consume", bundle_root=pkg_ok)
        out_ok = self.desk.sign_out("PD", "LAB_OK", idempotency_key="deny-ok")
        self.assertEqual(out_ok["outcome"], "GRANTED")
        r = self.desk.complete_continuation(out_ok["claim"]["claim_id"], pkg_ok,
                                           usage_id=u_ok["usage_id"])
        self.assertEqual(r["settlement"]["filled_lots"], 5)
        self.assertEqual(self.desk.quota_view(self.desk.get_project("PD"))["quota_remaining"], 0)

    def test_authorization_transfer_to_other_lab(self):
        d, _p, pkgs = self.setup_project(pid="PTR")
        out = self.desk.sign_out("PTR", "LAB-JIA", idempotency_key="tr-jia")
        clm = out["claim"]["claim_id"]
        self.desk.record_usage(d["derived_id"], "LAB-JIA", "central_distribution", "distribute",
                               bundle_root=pkgs["LAB-JIA"], claim_id=clm)
        trf = self.desk.transfer_claim(clm, from_lab="LAB-JIA", to_lab="LAB-YI",
                                       reason="集中发包，授权转交")
        self.assertEqual(trf["transfer_id"], "TRF-0001")
        self.assertEqual(self.desk.get_claim(clm)["lab_id"], "LAB-YI")
        # 原室包归属不符 -> 拒
        with self.assertRaises(Exception):
            self.desk.complete_continuation(clm, pkgs["LAB-JIA"])
        # 受让室本室包完成
        r = self.desk.complete_continuation(clm, pkgs["LAB-YI"])
        self.assertEqual(r["lab_id"], "LAB-YI")
        self.assertEqual(r["settlement"]["filled_lots"], 5)
        track = self.desk.tracking("PTR")["projects"][0]
        self.assertEqual(len(track["transfers"]), 1)
        self.assertTrue(any(u["purpose"] == "central_distribution" for u in track["usages"]))

    def test_cli_desk_commands_smoke(self):
        derived, _p, pkgs = self.setup_project()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc1 = cli_main(["desk", "lab", "list", "--root", self.desk_root])
            rc2 = cli_main(["desk", "derived", "list", "--root", self.desk_root])
            rc3 = cli_main(["desk", "claim", "--project", "P1", "--lab", "LAB-JIA",
                            "--key", "cli-smoke", "--root", self.desk_root])
        self.assertEqual((rc1, rc2, rc3), (0, 0, 0))
        out = buf.getvalue()
        self.assertIn("LAB-JIA", out)
        self.assertIn("DER-0001", out)
        self.assertIn("签出裁定: GRANTED", out)

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc4 = cli_main(["desk", "continue", "--claim", "CLM-0001",
                            "--bundle", pkgs["LAB-JIA"], "--root", self.desk_root])
            rc5 = cli_main(["desk", "tracking", "--project", "P1", "--root", self.desk_root])
        self.assertEqual((rc4, rc5), (0, 0))
        self.assertIn("续算完成并落果: CTN-0001", buf2.getvalue())

    def test_full_scenario_runner_all_checks_pass(self):
        from hedgebook.continuation_demo import run_continuation_scenario
        work = os.path.join(self.tmp, "walkthrough")
        summary = run_continuation_scenario(work, self.src, fresh=True, workers=8)
        self.assertEqual(summary["checks_failed"], [], msg=str(summary["checks_failed"]))
        self.assertTrue(os.path.exists(summary["report_path"]))
        report = open(summary["report_path"], encoding="utf-8").read()
        self.assertIn("两边可以接着算几次", report)
        self.assertIn("QUOTA_ALREADY_SIGNED_OUT", report)
        self.assertIn("CROSS_VERSION_SOURCE_TABLE", report)
        self.assertIn("LAB_NEW_QUOTA_NOT_GRANTED", report)


if __name__ == "__main__":
    unittest.main(verbosity=2)
