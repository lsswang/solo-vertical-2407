#!/usr/bin/env bash
# 一键：跑测试 -> 跑端到端剧本 -> 查回第一张回单与整日带回单
set -euo pipefail
cd "$(dirname "$0")"

ROOT="${HEDGEBOOK_DEMO_ROOT:-/workspace/hedgebook_demo}"

echo "########## 1/3 单元/黄金口径测试 ##########"
python3 -m unittest discover -s tests -v

echo "########## 2/3 端到端剧本（重建 $ROOT） ##########"
python3 -m hedgebook.cli demo --root "$ROOT"

echo "########## 3/3 事后查回 ##########"
python3 -m hedgebook.cli receipt show RCPT-0001 --root "$ROOT" | sed -n '1,12p'
echo "..."
python3 -m hedgebook.cli receipts --root "$ROOT"

echo
echo "全部完成。看板： python3 -m hedgebook.cli serve --root \"$ROOT\" --port 8765"
echo "逐项溯源：     python3 -m hedgebook.cli audit RCPT-0004 --root \"$ROOT\""
