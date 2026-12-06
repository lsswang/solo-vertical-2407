# hedgebook — 本地异步行情研究簿 + 纸面套保席

两条合约（X、Y）的行情从不同时跳价。本项目把题面口径落成一套**纯标准库、可离线运行**的
本地系统：研究席产出按行情修订号归档的逐段对照表，套保席按自己的 X 暴露份数换算 Y 目标，
在有量价档的模拟订单簿上按“距离优先、新增手数次之、顺序吃整手档”成交，回单不可变、
全程可逐项回溯到具体两段行情。

- 语言/运行：Python 3.11（仅标准库，无需 pip 安装）
- 一键复现：`bash /workspace/run_demo.sh`（先跑 18 项测试，再跑完整剧本，最后查回回单）
- 端到端剧本工作区：`/workspace/hedgebook_demo/`（每次 `demo` 默认重建）
- 测试：`python3 -m unittest discover -s tests -v` 或 `python3 -m hedgebook.cli selftest`

---

## 1. 口径（实现与题面逐条对应）

1. **具名完整采样日**：X、Y 各有具名日带，开闭拍时刻相同（整数拍坐标 `t`），中间报价各走各的。
2. **段**：同一合约相邻两条有效价生成一个左开右闭段 `(t_prev, t_cur]`，有符号价差
   `Δ = 末价 − 首价`。
3. **同刻修订**：第 R 版只承认 `rev ≤ R` 的记录；同一时刻有多条时，取 `(seq, rev)` 最大的
   **当期版本认可末条**（整日带里 `t=4` 的 102.6 初报被 102 末条覆盖，有测试断言）。
4. **共同变动量 C**：X 段与 Y 段只要**正长度重叠**（`min(hi) − max(lo) > 0`），就把
   `ΔX·ΔY` 计入一次；**正好接头**（重叠长度 0，如 `(2,4]` 与 `(4,6]`）不计、也不出现在表中。
   乘积为 0 的正重叠项仍逐项列示（订正版教案有两个零项）。
5. **Y 平方和 S**：单列 Y 自身各段 `ΔY²` 之和与逐段平方项。
6. **不补价**：缺结尾（无收盘拍）或被标 `断档/gap` 的日子，校验直接判不可用，
   `compute_table` 抛 `DayNotUsable`；代码里没有任何插值/补价路径（有测试）。
7. **套保目标**：`T = C / S × E`，E 为本席 X 暴露份数；`T > 0` 卖 Y，`T < 0` 买 Y；
   `S = 0` 列为**无标尺**（`NO_RULER`，不下自动委托）。分数用 `Fraction` 精确比较。
8. **成交优化（字典序）**：在持仓上下限与簿档深度内枚举所有可行新增整手数 q（卖正买负、
   q=0 可不动），先最小化 `|(净卖0 + q) − T|`，平局再最小化 `|q|`。
9. **顺序吃档**：卖 Y 吃 bids（价高优先），买 Y 吃 asks（价低优先）；沿档前缀扫单，
   档内按整数手吃，逐档记录成交手数与真实成交额 `价×手数`，并扣减档余量。
10. **留痕**：保存未成交目标差、全部候选 q 的距离、按档成交、成交后簿面；回单引用
    研究日/修订号/表路径/sha256，且回单文件**只写一次**（重复写被拒）。已发成交永远从
    原回单找当时引用，后续更正不改写旧回单。

## 2. 交接决策：采用「按修订号归档的逐段对照表」为常设交接

题面给了两种备料方式，本系统**两种都实现**，并明确选择第一种作为套保台的常设交接：

| 方案 | 实现位置 | 何时用 |
|---|---|---|
| **A（采用）** 研究席按修订号出**逐段对照表**（JSON+CSV+MD），归档于 `research/tables/<日>/rev-xxxx/` 并复制投递到 **`desktop/<日>/rev-xxxx/`**；表内含全部重叠区间、逐项乘积、Y 平方和与段 id | `research.publish_table`、`archive.Store.publish_table` | 日常交接。研究更正后**另发单独新版本**（rev+1），旧版与旧回单引用不动 |
| B（保留/补充）研究席留存**每版价带** `research/bands/<日>__rev-xxxx.json`，套保台指定日+修订号发起**异步现算作业**，回交可逐项核对结果 | `research.table_from_band`、`kernel.ResearchKernel`（asyncio 队列+闸门）、`research calc`、`hedge order --source live` | 临时指定版本现场核算/复核；结果落 `research/calc_results/JOB-*.json` |

选 A 的原因正是本次更正演练的要求：研究席计算职能被暂停后，**已经发布到桌面的新版对照表
仍可驱动新委托**；只有必须现算（`--source live`）而当版结果缺失的委托才挂起等待恢复。
系统用 `research/gate.json` 的 `calculation_enabled` 控制计算/发布/现算，
但**不拦截对已归档表的读取与据表委托**。

## 3. 四拍教案黄金结果（已被测试与剧本逐项断言）

| 情形 | X 拍/价 | Y 拍/价 | C | S | E | 目标 | 簿 | 结果 |
|---|---|---|---:|---:|---:|---:|---|---|
| 初版 | 0,2,4 → 10,12,11 | 0,1,3,4 → 20,21,23,22 | **5** | **6** | 6 | **卖 5** | 22.00×3 + 21.50×3（共6手） | **RCPT-0001 实卖 5**：3@22.00 + 2@21.50，额 109.00，净卖 0→5，差 0 |
| 订正版 | 同上 | 0,1,3,4 → 20,21,**21,20**（中间两跳 0、−1） | **3** | **2** | 6 | **卖 9** | 原六手簿（净卖从 0 看） | 纯引擎情形 B：只能卖 **6**，净卖 6，**还差 3** |
| 恢复初版 | 同上 | 初版 | 5 | 6 | 6 | 卖 5 | 对手只收 **2** 手 | 情形 C：**实卖 2**，留差 3 |

剧本里的版本更正演练在**同一教案席位、同一本六手簿**上保持状态连续：
RCPT-0001 先成交 5（吃掉两档中的 3+2，21.50 档剩 1）；录入 R2 订正版并发布新表、暂停计算后，
据桌面 R2 表下新委托 → **RCPT-0002 吃掉最后 1 手**（额 21.50），累计净卖 6、对照目标 9 仍差 3，
与教案变体“只能卖六还差三”一致；随后一笔 `--source live` 现算委托在闸门关闭时挂起
（`ORD-0003` / `JOB-0001 = waiting_gate`，无回单），`research resume` 排空作业（C=3,S=2 回交一致）
后 `hedge retry` 完成 → **RCPT-0003 = NO_FILL**（簿已空），明确保留未成交目标差 3。
**RCPT-0001 始终可查得实卖五手**，且重复写回单被不可变保护拒绝。

## 4. 研究人换用的整日带 `FULL-OVERLAP-REV`

`hedgebook/fixtures.py` 中的 `FULL-OVERLAP-REV`：
开闭同为拍 0 与拍 8；X 在偶数拍 `0,2,4,6,8 = 100,102,101,103,102`（4 段）；
Y 在不规则拍 `0,1,3,4,6,8 = 100,101,103,102,105,103`（5 段，含 t=4 同刻修订末条）。
拍 4、拍 6 是跨合约段边界重合点，制造了 4 个“正好接头”的零长度对（不计），
另有 **6 个正长度重叠项**：

- R1 乘积序列 `[2, 4, -2, 1, 6, 2]` → **C=13，S=19**；E=19 → 目标正好 **卖 13**。
  套保席簿：bids `105.00×5 / 104.50×4 / 104.00×6`，顺序吃
  `5@105.00 (525) + 4@104.50 (418) + 4@104.00 (416)` →
  **RCPT-0004 实卖 13 手，成交额 1359.00，净卖 0→13，差 0**。
- 日后更正 R2（次日修订号）：Y `t3: 103→100`、`t8: 103→101`，
  序列 `[2,-2,1,-2,6,4]` → **C=9，S=31**；目标 `9/31×19 = 171/31 ≈ 5.516`。
  当时净卖 13，最优整数动作是**买回 7 手**（成交后净卖 6，距离 `15/31`；
  买 8 手则距离 `16/31`，故买 7 为一级最优）：asks `106.00×3 + 106.50×5` 吃
  `3@106.00 (318) + 4@106.50 (426)` → **RCPT-0005 买入 7 手，额 744.00**。

事后找回：

```bash
python3 -m hedgebook.cli receipt show RCPT-0004 --root /workspace/hedgebook_demo
python3 -m hedgebook.cli audit  RCPT-0004 --root /workspace/hedgebook_demo
# audit 会打印 T-001..T-006 与 Q-001..Q-005，每项带 segment_id、区间、Δ、乘积/平方，
# 并对引用 table.json 做 sha256 校验（与回单内记录一致）。
```

重点项 `T-005` 可查回：`X:r1:X:S2 (4,6] 101→103 Δ=+2` 与
`Y:r1:Y:S3 (4,6] 102→105 Δ=+3` 全长重叠，乘积 `+6`。

## 5. 工作区布局

```
<root>/
  events.jsonl                 追加事件流（接入/归档/发布/闸门/作业/订单/回单）
  receipts.jsonl               回单索引；receipts/RCPT-0001.json ... 不可变回单
  orders.jsonl + orders/ORD-xxxx.json
  jobs.jsonl + jobs/JOB-xxxx.json + research/calc_results/JOB-*.json
  seats/<seat_id>/state.json    净卖、上下限、买卖档余量（每次成交后更新）
  research/raw/ticks.jsonl      异步接入的原始行情（含同刻修订多条）
  research/bands/<DAY>__rev-0001.json   每版价带快照（方案B现算依据）
  research/tables/<DAY>/rev-0001/       归档对照表 table.json/terms.csv/squares.csv/table.md
  research/gate.json            研究计算闸门
  desktop/<DAY>/rev-0001/       套保席桌面投递（同内容副本，委托默认读这里/归档表）
  desktop/<DAY>/LATEST.txt      最新版指针
  DEMO_REPORT.md                剧本汇总报告（demo 生成）
```

## 6. CLI 手册（`python3 -m hedgebook.cli ...`）

```bash
# 一键剧本 / 测试
python3 -m hedgebook.cli demo                         # 重建 /workspace/hedgebook_demo 并跑全流程
python3 -m hedgebook.cli selftest                     # 发现并运行 tests/

# 手工演练另一个工作区
R=/workspace/hedgebook_data
python3 -m hedgebook.cli init --root $R
python3 -m hedgebook.cli research seed --root $R      # 灌入四个夹具日的原始行情与价带
python3 -m hedgebook.cli seat init --template lesson --root $R
#   自定义席位：seat init --template custom --id my --exposure 10 --net 0 \
#     --min -20 --max 40 \
#     --bids '[{"price":22,"size":6}]' --asks '[{"price":21,"size":4}]' --root $R

python3 -m hedgebook.cli research publish --day LESSON-4BEAT --rev 1 --root $R
python3 -m hedgebook.cli hedge order --seat lesson --day LESSON-4BEAT --rev 1 \
    --source table --root $R                          # 据归档表委托 -> RCPT-0001 卖五
python3 -m hedgebook.cli research publish --day LESSON-4BEAT --rev 2 --root $R
python3 -m hedgebook.cli research suspend --reason "更正演练" --root $R
python3 -m hedgebook.cli hedge order --seat lesson --day LESSON-4BEAT --rev 2 \
    --source table --root $R                          # 暂停期据桌面新表仍成交
python3 -m hedgebook.cli hedge order --seat lesson --day LESSON-4BEAT --rev 2 \
    --source live --root $R                           # 现算委托 -> WAITING_CALC
python3 -m hedgebook.cli research resume --root $R    # 排空 waiting 作业
python3 -m hedgebook.cli hedge retry --order ORD-0003 --root $R
python3 -m hedgebook.cli receipts --root $R
python3 -m hedgebook.cli receipt show RCPT-0001 --root $R
python3 -m hedgebook.cli audit RCPT-0004 --root /workspace/hedgebook_demo
python3 -m hedgebook.cli research jobs --root /workspace/hedgebook_demo
python3 -m hedgebook.cli seat list --root /workspace/hedgebook_demo
python3 -m hedgebook.cli serve --root /workspace/hedgebook_demo --port 8765
# 浏览器打开 http://127.0.0.1:8765 ：回单/对照表/席位/作业/事件，点击可看逐项 JSON 与溯源
```

## 7. 代码结构

| 文件 | 职责 |
|---|---|
| `hedgebook/domain.py` | 类型、左开右闭区间与正长度重叠、JSON/Fraction 工具、sha256 |
| `hedgebook/research.py` | 修订末条解析、完整日校验、段构建、重叠乘积项、Y 平方和、表结构与 CSV/MD 渲染、价带现算 |
| `hedgebook/archive.py` | 工作区存储、事件流、ID、闸门、价带/对照表归档与桌面投递、回单/订单/作业/席位 |
| `hedgebook/hedge.py` | 目标换算、字典序优化、整手档顺序扫单、回单主体与挂起订单完成 |
| `hedgebook/kernel.py` | asyncio 研究计算队列、闸门挂起/恢复排空、同步排空 |
| `hedgebook/fixtures.py` | 四拍教案、整日带、两个反面日、席位簿与教案三情形 |
| `hedgebook/demo.py` | 端到端剧本（含全部断言与 `DEMO_REPORT.md`） |
| `hedgebook/cli.py` / `web.py` | 命令行 / 本地只读看板 |
| `tests/test_hedgebook.py` | 18 项测试（黄金数字、接头排除、末条规则、拒补价、优化器边界、不可变回单、完整 demo、Web API） |

## 8. 设计边界

- 这是**纸面研究/套保演练席**：订单簿为本地模拟量价档，不连接任何真实交易接口。
- 系统不做任何插值/臆造补价；不可用日只记录拒绝。
- 回单与已发布对照表不可变；更正通过**新修订号新版本**表达，溯源链永远指向成交当时引用。
- 异步体现在：行情按条异步接入事件流、研究现算为 asyncio 作业队列、看板 5 秒轮询；
  核心数学与成交规划是确定性纯函数，便于核对与测试。
