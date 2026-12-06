# hedgebook — 本地异步行情研究簿 + 纸面套保席

两条合约（X、Y）的行情从不同时跳价。本项目把题面口径落成一套**纯标准库、可离线运行**的
本地系统：研究席产出按行情修订号归档的逐段对照表，套保席按自己的 X 暴露份数换算 Y 目标，
在有量价档的模拟订单簿上按“距离优先、新增手数次之、顺序吃整手档”成交，回单不可变、
全程可逐项回溯到具体两段行情。

- 语言/运行：Python 3.11（仅标准库，无需 pip 安装）
- 一键复现：`bash /workspace/run_demo.sh`（先跑 32 项测试，再跑完整剧本，最后查回回单）
- 两室续算任务：`bash /workspace/run_continuation.sh`（32 项测试 + 迁移复现 + 归档台五幕剧本 + 追踪）
- 端到端剧本工作区：`/workspace/hedgebook_demo/`（每次 `demo` 默认重建）
- 两室续算剧本工作区：`/workspace/continuation_walkthrough/`（`desk scenario` 默认重建，报告 `CONTINUATION_REPORT.md`）
- 测试：`python3 -m unittest discover -s tests -v` 或 `python3 -m hedgebook.cli selftest`
- 旧版本留存：起始快照的 git worktree 在 `/workspace/legacy-worktree/`（与主工作区同一提交 7a8bf39，只读旧版代码与旧 demo）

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

**迁移可移植性（D3_PORTABLE_TABLE 修复）**：回单 `research_ref.table_path` 仍保留签发时的
绝对路径作轨迹，但新回单同时写 `table_relpath`（相对工作区根，如
`desktop/LESSON-4BEAT/rev-0001/table.json`）。`Store.resolve_research_artifact` 与
`audit` 按「记录绝对路径 → 包内相对路径 → desktop/research 标准版本坐标 → calc_results
同名包装」找回随包表，并优先用回单内 sha256 裁定同一版本；归档包整体复制/移动/换机器后
`audit RCPT-0001 --root <新包>` 仍能打开同版表并打印逐项溯源（旧格式回单同样适用）。
复现脚本 `known_issues/transfer.py` 与 `tests/test_archive_desk.py` 中的强迁移用例锁定该行为。

**归档台布局（两室续算子系统，见第 9 节）**：

```
<desk-root>/                    （默认 /workspace/archive_desk；剧本用 continuation_walkthrough/act*/desk）
  desk_meta.json  events.jsonl
  labs/<LAB>.json                研究室登记 + allowed_new_quota 新名额开关 + 课题范围
  projects/<PROJECT>.json        同来源课题：已领名额 quota_total、已签出 quota_signed_out、
                                 研究室范围 allowed_labs、结果保留义务 retention、来源/派生钉点
  derived/DER-xxxx.json          为【已被回单使用的时段+版本】生成的可回查派生记录
  usages/USE-xxxx.json           各室具名派生用途与使用方式（核结算/续算输入/回查/集中发包）
  applications/APP-xxxx.json     同来源续算申请收件（RECEIVED→GRANTED/PENDING/REJECTED）
  claims/CLM-xxxx.json          续算权签出工单（两室同项目只中一个；幂等键；状态 GRANTED→COMPLETED）
  results/CTN-xxxx.json          续算结果（写一次；含 ResearchInput 指纹、包内回单、结算、保留义务）
  transfers/TRF-xxxx.json        授权转交（集中发包模式）
  locks/*.lock                   临界区 flock（配合进程内 RLock，串行化并发重复领）
<package-root>/                  每间研究室一份的完整档包（pack 复制原库 + PACKAGE_MANIFEST.json）
  PACKAGE_MANIFEST.json          全部关键文件 sha + 同版表清单（两份包同版表 sha 一致）
  continuation_results/CTN-xxxx.json   中签室包内的续算结果副本
  receipts/RCPT-xxxx.json        续算在本室包内新落的不可变回单（沿用主库引擎）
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

归档台 / 两室续算（第 9 节）命令组（`desk` 下为两级子命令，所有台账命令都带 `--root`）：

```bash
# 一键五幕剧本（正常承接 / 跨版本 / 禁新名额 / 12 路并发 / 授权转交），产出 CONTINUATION_REPORT.md
python3 -m hedgebook.cli desk scenario --work-root /workspace/continuation_walkthrough \
    --source-root /workspace/hedgebook_demo

D=/workspace/archive_desk
python3 -m hedgebook.cli desk init --root $D
python3 -m hedgebook.cli desk lab add --id LAB-JIA --name 教研甲室 --root $D
python3 -m hedgebook.cli desk lab add --id LAB-YI --name 研究乙室 --root $D
python3 -m hedgebook.cli desk lab quota --id LAB-NO --deny --reason "仅禁领新名额" --root $D  # 精准开关
# 一站式合法承接建账：登记两室 + 从 RCPT-0001 生成 DER + 1 份名额的课题台账
python3 -m hedgebook.cli desk bootstrap --root $D --source-root /workspace/hedgebook_demo \
    --receipt RCPT-0001 --project-id PAPER-2407 --quota 1 \
    --labs LAB-JIA,LAB-YI --lab-names LAB-JIA=教研甲室,LAB-YI=研究乙室
python3 -m hedgebook.cli desk derived list --root $D
python3 -m hedgebook.cli desk derived replay DER-0001 --root $D --bundle /path/to/LAB-JIA-package
python3 -m hedgebook.cli desk pack --root $D --source-root /workspace/hedgebook_demo \
    --out /workspace/lab_packages/LAB-JIA --lab LAB-JIA
python3 -m hedgebook.cli desk package verify --bundle /workspace/lab_packages/LAB-JIA
# 两站具名用途留痕
python3 -m hedgebook.cli desk usage add --root $D --derived DER-0001 --lab LAB-JIA \
    --purpose continuation_input --mode consume --bundle /workspace/lab_packages/LAB-JIA
python3 -m hedgebook.cli desk usage add --root $D --derived DER-0001 --lab LAB-YI \
    --purpose settlement_verify --mode replay_readonly --bundle /workspace/lab_packages/LAB-YI
# 并发安全签出（同项目两室只中一个；--key 幂等）-> 中签室续算落果
python3 -m hedgebook.cli desk claim --root $D --project PAPER-2407 --lab LAB-JIA --key jia-1
python3 -m hedgebook.cli desk continue --root $D --claim CLM-0001 \
    --bundle /workspace/lab_packages/LAB-JIA --usage USE-0001
# 落败同来源申请：为何待办 + 剩余份额；全链追踪；授权转交（方案 B）
python3 -m hedgebook.cli desk app show APP-0002 --root $D
python3 -m hedgebook.cli desk tracking --root $D --project PAPER-2407
python3 -m hedgebook.cli desk transfer --root $D --claim CLM-0001 --from LAB-JIA --to LAB-YI \
    --reason "确认室集中发包，授权转交"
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
| `hedgebook/archive_desk.py` | **归档台**：派生记录生成与 ResearchInput 重放、归档包打包/清单、研究室范围与新名额开关、课题名额台账、线程+flock 并发签出、申请收件/待办查询、续算落果、授权转交、追踪总览 |
| `hedgebook/desk_cli.py` | `desk` 两级命令组（lab/project/derived/pack/usage/claim/continue/app/transfer/tracking/scenario） |
| `hedgebook/continuation_demo.py` | 两室续算五幕剧本（合法承接 / 跨版本 / 禁新名额 / 12 路并发 / 授权转交）与 `CONTINUATION_REPORT.md` |
| `hedgebook/cli.py` / `web.py` | 命令行 / 本地只读看板（`audit` 已改用可移植引用解析） |
| `tests/test_hedgebook.py` | 18 项测试（黄金数字、接头排除、末条规则、拒补价、优化器边界、不可变回单、完整 demo、Web API） |
| `tests/test_archive_desk.py` | 14 项归档台测试（迁移断链强用例、派生重放指纹、线程/跨进程并发唯一签出、落败/幂等查询、跨版本、禁名额、转交、CLI、五幕剧本回归） |
| `known_issues/transfer.py` | D3_PORTABLE_TABLE 随包迁移复现脚本（复制 demo 到临时包后 audit RCPT-0001） |
| `run_demo.sh` / `run_continuation.sh` | 原系统一键复现 / 两室续算任务一键复现 |

## 8. 设计边界

- 这是**纸面研究/套保演练席**：订单簿为本地模拟量价档，不连接任何真实交易接口。
- 系统不做任何插值/臆造补价；不可用日只记录拒绝。
- 回单与已发布对照表不可变；更正通过**新修订号新版本**表达，溯源链永远指向成交当时引用。
- 异步体现在：行情按条异步接入事件流、研究现算为 asyncio 作业队列、看板 5 秒轮询；
  核心数学与成交规划是确定性纯函数，便于核对与测试。

---

## 9. 归档台：同一张纸面回单跟着两份归档包，两间室能接着算几次？

题面后半段在原套保簿之上新增「归档台 + 两室续算」治理层，实现于
`hedgebook/archive_desk.py`、`hedgebook/desk_cli.py`、`hedgebook/continuation_demo.py`，
由 `tests/test_archive_desk.py`（14 项）与 `run_continuation.sh` 锁定。

### 9.1 直接答案

**额度承载的续算，两间独立研究室合计只能签出 1 次。** 同一张纸面回单 RCPT-0001 被教研处
完整复制进两份同版档包（甲/乙室各一，包内 `LESSON-4BEAT R1` 表 sha 与原库三者一致），
两份现有表都能重放出同一 ResearchInput（内容指纹相同 `8640d03a…`，C=5/S=6）并核得同一
黄金结算（实卖 5、3@22.00+2@21.50、额 109.00）。但归档窗口对该来源课题只登记
**1 份已领续算名额**：`sign_out` 在「进程内 RLock + 跨进程 flock + 台账原子读改写」的
临界区内裁定，并发 12 路重复领（线程实测；另有 8 进程 flock 测试）恰好 **1 个 GRANTED、
其余 PENDING**，`quota_signed_out` 只 +1、剩余份额归 0。两室的**只读**重放/核结算/审计
回查不占名额、不限次数且逐条留痕。

### 9.2 合法迁移断链先修（worktree 留旧版）

- 起始快照 `7a8bf39` 已拉为独立 worktree：`/workspace/legacy-worktree/`（旧代码 + 旧 demo，
  全程不改），主工作区 `/workspace` 在其上开发。
- 旧回单只记绝对路径，档包挪走后 audit 会指回原机路径（`known_issues/transfer.py` 在同机
  因原库还在而「假通过」）。真迁移复现（建源库→复制→删源）显示旧 audit 打不开包内表。
  修复见第 5 节「迁移可移植性」：新回单加 `table_relpath`，audit/重放用
  `Store.resolve_research_artifact` 在包内重定位并做 sha 裁定；旧格式回单同样通过。

### 9.3 派生记录：从原桌面表实际重放下游能辨认的研究输入

`desk derived make --receipt RCPT-0001` 只为**已有回单真实使用过**的 `(day, rev)` 生成
`DER-xxxx`：记录使用证据（同时段全部回单 id/席位/成交）、原桌面表坐标与 sha、版本谱系。
`desk derived replay DER --bundle <室包>` 真正读取包内 `desktop/.../table.json`（或
`research/tables/...`），sha 不符即拒，规范化为
`hedgebook.research_input/v1`（带 `consumer=hedgebook.continuation/v1` 与内容指纹）。
续算时还会用包内 `research/bands/` 价带现算交叉核对 C/S/逐项乘积，保证「用包里的原样本」。

### 9.4 名额、范围、保留义务与一次续算

课题台账 `projects/PAPER-*.json` 持有：已领名额 `quota_total`、已签出 `quota_signed_out`、
研究室范围 `allowed_labs`、各室 `allowed_new_quota` 开关、结果保留义务（不可变、谱系可回查、
保留 365 天）。签出规则顺序：研究室范围 → 全局范围 → 新名额开关 → 余额；幂等键重复提交
返回原签出。中签室 `desk continue` 在本室包内以教案原始席位（净卖 0/E=6/六手档）跑同一套
确定性引擎，落一张新的不可变回单（复制包内编号 RCPT-0006，复现五手 109），归档台落
`CTN-0001`（写一次）并把签出单回写 COMPLETED、具名用途转 CONSUMED，额度在签出时同步耗减。

### 9.5 另一个同来源申请：为何待办、还剩多少

落败申请落 `APP-xxxx = PENDING`，带 `blocked_reason=QUOTA_ALREADY_SIGNED_OUT`、
`blocked_by_claim=CLM-0001`、`blocked_by_lab` 与可读说明；
`desk app show APP-0002` 与 `application_detail` 返回待办原因、阻塞签出（含其结果 CTN）
和 `剩余 0/1`。若申请因范围/开关被拒则为 `REJECTED`（`LAB_OUT_OF_SCOPE` /
`LAB_NEW_QUOTA_NOT_GRANTED`），不耗额。

### 9.6 题面要求的三个分支（剧本幕次，均有断言）

1. **合法承接正常例（幕 1，自行完成的方案 A）**：先为两室分登记具名派生用途
   （甲 `continuation_input/consume`=USE-0001，乙 `settlement_verify/replay_readonly`=USE-0002）
   并记录两站使用方式；甲凭真实使用记录通过 `succession` 判定后签出、续算、落果；
   乙查询待办与零份额。
2. **来源表跨版本（幕 2）**：R1 派生钉住后请求 R2（`--rev 2`）在续算入口抛
   `CrossVersionSource`（`CROSS_VERSION_SOURCE_TABLE`），不产生结果；显式
   `--allow-cross` 仅留版本桥供核对；合规出路是为已有 RCPT-0002/0003 使用证据的 R2
   另立 `DER-0002` 与新来源窗口，续算复现订正版「目标 9、六手簿卖 6、净卖 6、差 3」。
3. **仅使研究室不能拿新名额（幕 3）**：`LAB-NO` 被 `desk lab quota --deny` 单独关闭
   新名额后，重放/核结算/用途登记照常，签新名额被精准拒绝且余额不动；范围外室另得
   `LAB_OUT_OF_SCOPE`；对照室正常中签五手。

### 9.7 并发收件安排与代价（终局两室同时收件）

- **收件安排**：每次领取先写 `applications/APP-xxxx.json` 拿收件号；临界区串行裁定；
  唯一 GRANTED 转 `claims/CLM-xxxx` 续算工单，其余转 PENDING 待办票并回指中签单；
  同键重试幂等；包清单 `PACKAGE_MANIFEST.json` 带指定研究室，续算时核对包归属，
  转交后原室包不得执行。
- **代价**：落败室本次拿不到续算结果、份额为 0；要继续只有两条合法路径——
  等待释放（本实现支持签出/释放语义的扩展位）、办理 `desk transfer` 授权转交
  （幕 5/方案 B：确认室集中发包中签后把未执行 CLM 的 `TRF-0001` 转给乙室，
  乙用本室包落 CTN，甲包因归属不符被拒），或由归档台追加新名额。
  中签室则承担结果不可变与谱系保留义务。
- **追踪**：`desk tracking` 输出 `纸面 RCPT → DER → USE/APP → CLM → CTN → 包内 RCPT`
  全链；`/workspace/CONTINUATION_REPORT.md` 与
  `/workspace/continuation_walkthrough/CONTINUATION_REPORT.md` 含 42 项检查明细。
