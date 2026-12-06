# 端到端演练报告 · 本地异步行情研究簿与纸面套保席

- 生成时间：2026-12-02T07:58:26+00:00
- 工作区：`/workspace/hedgebook_demo`
- 交接方式（已决定并采用）：**按行情修订号归档的逐段对照表**（研究席出表、套保席桌面即读）；
  每版价带同时留存，现算路径（异步作业+计算闸门）作为补充；更正须发单独新版本。

## 回单台账（不可变）
| 回单 | 席位 | 状态 | 方向 | 成交手数 | 净卖后 | 引用日 | 修订 | 按档成交额 |
|---|---|---|---|---:|---:|---|---:|---:|
| RCPT-0001 | lesson | FILLED | SELL | 5 | 5 | LESSON-4BEAT | R1 | 109 |
| RCPT-0002 | lesson | FILLED | SELL | 1 | 6 | LESSON-4BEAT | R2 | 21.5 |
| RCPT-0003 | lesson | NO_FILL | NONE | 0 | 6 | LESSON-4BEAT | R2 | 0 |
| RCPT-0004 | fullday | FILLED | SELL | 13 | 13 | FULL-OVERLAP-REV | R1 | 1359 |
| RCPT-0005 | fullday | FILLED | BUY | 7 | 6 | FULL-OVERLAP-REV | R2 | 744 |

## 归档对照表版本
| 交易日 | 修订 | C 共同变动 | S Y平方和 | 路径 |
|---|---:|---:|---:|---|
| FULL-OVERLAP-REV | R1 | 13 | 19 | `research/tables/FULL-OVERLAP-REV/rev-0001/table.json` |
| FULL-OVERLAP-REV | R2 | 9 | 31 | `research/tables/FULL-OVERLAP-REV/rev-0002/table.json` |
| LESSON-4BEAT | R1 | 5 | 6 | `research/tables/LESSON-4BEAT/rev-0001/table.json` |
| LESSON-4BEAT | R2 | 3 | 2 | `research/tables/LESSON-4BEAT/rev-0002/table.json` |

## 关键结论
- 四拍教案 R1：C=5、S=6、E=6 → 目标卖 5；六手档顺序吃 3@22.00+2@21.50，**RCPT-0001 实卖五手**。
- 教案订正版 R2（Y=20,21,21,20）：C=3、S=2 → 目标 9；同一六手簿跨 RCPT-0001/0002 共成交 6，仍差 3。
- 计算暂停期间：桌面 R2 表驱动 RCPT-0002 正常成交；现算作业 JOB 挂起，恢复后回交并完成 RCPT-0003（NO_FILL，留差 3）。
- 整日带 FULL-OVERLAP-REV R1：六项正重叠乘积 [2,4,-2,1,6,2]，C=13、S=19、E=19 → 目标 13；
  RCPT-0004 顺序吃 5@105.00/4@104.50/4@104.00，**实卖 13 手、成交额 1359.00**，每一项可经 segment_id 回查两段。
- 整日带日后更正 R2：C=9、S=31 → 目标 171/31≈5.516；RCPT-0005 最优买回 7 手（3@106.00+4@106.50，额 744）。
- 缺结尾 BAD-NO-CLOSE 与断档 BAD-GAP 均被拒绝出表，系统不补价。

## 复现/查回命令
```bash
python -m hedgebook.cli receipts --root /workspace/hedgebook_demo
python -m hedgebook.cli receipt show RCPT-0001 --root /workspace/hedgebook_demo
python -m hedgebook.cli audit RCPT-0004 --root /workspace/hedgebook_demo
python -m hedgebook.cli serve --root /workspace/hedgebook_demo --port 8765
```
