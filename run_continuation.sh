#!/usr/bin/env bash
# 两室续算任务一键复现：全量测试 -> 随包迁移复现 -> 五幕续算剧本 -> 追踪查回
# 用法：bash /workspace/run_continuation.sh
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONPATH="/workspace${PYTHONPATH:+:$PYTHONPATH}"

WORK="${HEDGEBOOK_CONT_WORK:-/workspace/continuation_walkthrough}"
SRC="${HEDGEBOOK_CONT_SOURCE:-/workspace/hedgebook_demo}"

echo "########## 1/4 全量单元/口径测试（共 32 项，含归档台 14 项） ##########"
python3 -m unittest discover -s tests 2>&1 | grep -E "^(Ran|OK|FAILED|ERROR:|FAIL:)"

echo "########## 2/4 随包回放合法迁移断链复现（known_issues/transfer.py） ##########"
python3 known_issues/transfer.py

echo "########## 3/4 两室续算五幕剧本（重建 $WORK） ##########"
HEDGEBOOK_WRITE_TOP_REPORT=1 python3 -m hedgebook.cli desk scenario \
  --work-root "$WORK" --source-root "$SRC" --workers 12

echo "########## 4/4 已办续算追踪（幕1 归档台） ##########"
python3 -m hedgebook.cli desk tracking --root "$WORK/act1/desk"

echo
echo "全部完成。关键入口："
echo "  报告:        $WORK/CONTINUATION_REPORT.md （副本 /workspace/CONTINUATION_REPORT.md）"
echo "  追踪:        python3 -m hedgebook.cli desk tracking --root $WORK/act1/desk"
echo "  落败申请:    python3 -m hedgebook.cli desk app show APP-0002 --root $WORK/act1/desk"
echo "  迁移审计:    python3 -m hedgebook.cli audit RCPT-0001 --root $WORK/act1/packages/LAB-JIA"
