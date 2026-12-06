# 两室续算归档剧本报告 · 同一张纸面回单的两份归档包

- 生成时间：2026-12-06T13:59:21+00:00
- 剧本工作区：`/workspace/continuation_walkthrough`；原库骨架（只读旧研究数据）：`/workspace/hedgebook_demo`

## 开门问题：两边可以接着算几次？

**额度承载的续算，两间室合计只能签出 1 次**（同一来源课题、同一归档窗口，题面终局只剩一份续算额度）。两室各自对派生记录的**只读重放、结算核对、审计回查**不受额度限制、可多次进行且全部留痕；但只有实际获准的一间室能用包内原样本完成一次续算并落结果，额度同步耗减为 0。

## 本次自行完成的安排（方案 A：分具名派生用途 + 两站使用记录）

- 归档台为 RCPT-0001 所用 `LESSON-4BEAT R1` 生成 `DER-0001`：钉住原桌面表 sha256 `9c659264532cdd15…`，可 `desk derived replay` 实际重放出 `hedgebook.research_input/v1`（两包指纹一致 `8640d03a891b04b5…`，C=5/S=6）。
- 甲室 `LAB-JIA` 具名用途 `continuation_input/consume`（USE-0001），凭真实使用记录合法签出 `CLM-0001`，用甲包原样本续算落 `CTN-0001` → 包内 `RCPT-0006`：**SELL 5（3@22.00+2@21.50），额 109.00，净卖 0→5，差 0**，与纸面 RCPT-0001 核同一结算；价带交叉核对一致。
- 乙室 `LAB-YI` 具名用途 `settlement_verify/replay_readonly`（USE-0002），只核结算；其同来源申请 `APP-0002` 签出裁定 `PENDING`，可查原因 `QUOTA_ALREADY_SIGNED_OUT`（阻塞于 CLM-0001/甲室）与剩余份额 **0/1**。
- 幕 4 并发 12 路重复领：恰好 1 GRANTED / 11 PENDING；每路有 APP 收件号，文件锁+线程锁+原子台账串行；同键幂等；落败方查询路径 `desk app show <APP-ID>`。
- 幕 2 跨版本：R1 派生请求 R2 被 `CROSS_VERSION_SOURCE_TABLE` 拦截；为 R2（RCPT-0002/0003 真实使用）另立 `DER-0002` 窗口后续算，复现“目标 9、只能卖 6、差 3”。
- 幕 3：`LAB-NO` 被单独关闭新名额开关后，重放/核结算照常，领新名额 `REJECTED: LAB_NEW_QUOTA_NOT_GRANTED` 且额度不动；对照室正常中签。
- 幕 5 备走方案 B：`TRF-0001` 把未执行的 CLM 由甲室转交乙室，乙室用本室包落 CTN；甲包因归属不符被拒。

## 已办续算追踪链（可回查）

```
纸面回单 RCPT-0001（/workspace/hedgebook_demo，不可变）
  └─ 派生 DER-0001（原桌面表 sha256 裁定 + ResearchInput 指纹）
       ├─ USE-0001 LAB-JIA continuation_input/consume（幕1/幕4 胜出后 CONSUMED）
       ├─ USE-0002 LAB-YI settlement_verify/replay_readonly
       ├─ APP-xxxx 收件申请（RECEIVED→GRANTED/PENDING/REJECTED）
       ├─ CLM-0001 续算权签出（唯一，额度 1→0；幂等键去重）
       │     └─ CTN-0001 续算结果（归档台 results/，写一次 + 保留义务）
       │             └─ 中签室包内 receipts/RCPT-0006.json（不可变回单）
       │             └─ 包内 continuation_results/CTN-0001.json（结果副本）
       └─ TRF-xxxx 授权转交（仅幕5 方案B）
```

## 并发重复领的收件安排与代价

1. **收件**：每次领取先落 `applications/APP-xxxx.json` 取得收件号与时间戳；
2. **裁定**：`sign_out` 在 `project:<id>` 临界区（进程内 RLock + 跨进程 flock）
   内重读台账、查范围/开关/余额、幂等键，再决定 GRANTED/PENDING/REJECTED；
3. **中签**：唯一 GRANTED 生成 `claims/CLM-xxxx` 工单并把 `quota_signed_out+1`，
   申请回写 GRANTED；中签室随后执行一次续算，CTN 回写 COMPLETED；
4. **重复/落败**：其余申请落 PENDING 待办票，记录 `blocked_by_claim/blocked_by_lab`
   与可读原因；同幂等键重试返回原单；
5. **代价**：落败研究室本次不能落续算结果、份额为 0；要继续只有两条合法路径——
   等待中签室释放（本剧本未发生）、办理 `desk transfer` 授权转交，或由归档台
   追加新的课题名额；中签室则承担结果不可变、谱系可回查、保留期 365 天的义务。

## 复现命令
```bash
bash /workspace/run_continuation.sh          # 新测试 + 迁移复现 + 本剧本
python3 -m hedgebook.cli desk scenario --work-root /workspace/continuation_walkthrough
python3 -m hedgebook.cli desk tracking --root /workspace/continuation_walkthrough/act1/desk
python3 -m hedgebook.cli desk app show APP-0002 --root /workspace/continuation_walkthrough/act1/desk
python3 known_issues/transfer.py            # 随包回放合法迁移不断链
```

## 检查结果

- 检查项 42 条；失败 0 条。
  - ✅ 归档台为已使用对冲时段生成派生记录 DER-0001（LESSON-4BEAT R1，使用回单 ['RCPT-0001']）
  - ✅ 派生记录所钉原桌面表 sha256 与 RCPT-0001 引用一致（可回查）
  - ✅ 两份归档包清单重算 sha 全部相符（包完整可迁移）
  - ✅ 档包自带同版对照表：甲/乙两包 LESSON R1 与原库表三者 sha 完全相同
  - ✅ 甲室包 重放出下游可辨认的 ResearchInput（schema 标记正确）
  - ✅ 甲室包 用原桌面表重放核得同一结算：RCPT-0001 黄金五手（3@22+2@21.5=109）
  - ✅ 乙室包 重放出下游可辨认的 ResearchInput（schema 标记正确）
  - ✅ 乙室包 用原桌面表重放核得同一结算：RCPT-0001 黄金五手（3@22+2@21.5=109）
  - ✅ 两室从各自包内原桌面表重放出的 ResearchInput 指纹相同（两份现有表核同一结算）
  - ✅ 两站具名派生用途均已留痕：USE-0001(LAB-JIA/续算输入)、USE-0002(LAB-YI/核结算)
  - ✅ 合法承接判定：甲室在研究室范围内、名额开关允许、且有真实使用记录 -> 可延续同一课题
  - ✅ 甲室签出唯一续算权 CLM-0001；签后剩余份额=0/1
  - ✅ 续算落果 CTN-0001：包内回单 RCPT-0006 实卖 5 手、额 109、净卖后 5（与纸面回单同结算）
  - ✅ 续算同时用包内留存价带原样本交叉核对：C/S/逐项乘积与桌面表一致
  - ✅ 签出单回写 COMPLETED；该项额度同步耗掉，剩余份额 0
  - ✅ 乙室同来源签出被裁定 PENDING（原因 QUOTA_ALREADY_SIGNED_OUT，阻塞于 CLM-0001）
  - ✅ 乙室可查：为何待办（续算权已由甲室 CLM-0001 签出）以及后来剩余份额 0
  - ✅ 已办续算追踪成链：APP→CLM→CTN→包内 RCPT + DER/USE 全部可回查；两站用途记录齐全
  - ✅ R1 窗口正常签出 CLM（用于演示跨版本拦截）
  - ✅ R1 派生 + R2 请求在续算入口被 CrossVersionSource 拦截，绝不静默错版续算
  - ✅ 跨版本失败不产生 CTN 结果、签出单保持 GRANTED（无错误落果）
  - ✅ 显式 allow_cross_version 可重放 R2（C=3,S=2）并带版本桥标记，供人工核对
  - ✅ R2 派生 DER-0002 的使用证据覆盖 ['RCPT-0002', 'RCPT-0003']（订正版真实使用记录）
  - ✅ R2 续算复现订正版教案：目标 9、六手簿只能卖 6、净卖 6、保留未达差 3（实际=SELL/6/差3）
  - ✅ R2 包内价带与桌面 R2 表交叉核对一致
  - ✅ LAB-NO 仍可重放派生记录并登记核结算用途；承接判定因新名额开关为 False
  - ✅ LAB-NO 领新名额被拒：LAB_NEW_QUOTA_NOT_GRANTED（申请 APP-0001 落 REJECTED）
  - ✅ 拒绝不耗额：课题剩余份额仍为 1，LAB-NO 名下无签出单
  - ✅ 不在研究室范围的 LAB-EXT 被拒：LAB_OUT_OF_SCOPE
  - ✅ 对照室 LAB-OK 正常签出（证明限制是精准、仅对 LAB-NO 的）
  - ✅ 对照室续算落果五手、额度耗至 0；幕 3 限制场景与正常例互不污染
  - ✅ 并发前两室先各自重放：同一结算指纹一致（两份现有表核同一结算）
  - ✅ 并发裁定结果：GRANTED=1（应 1）、PENDING=11（应 11）、REJECTED=0（应 0）——文件锁+原子台账保证不双发
  - ✅ 台账不变量：额度只签出 1 单位、课题下只有 1 张 CLM 工单；12 次收件各有 APP 号
  - ✅ 中签室同键重复提交被幂等吸收，返回同一 CLM（并发重复领的收件去重）
  - ✅ 落败室事后再申请仍为 PENDING，剩余份额持续为 0
  - ✅ 并发胜出方 LAB-YI 续算落果 CTN-0001：五手、额 109，追踪链完整
  - ✅ 落败申请 APP-0002 可查：待办于 CLM-0001/LAB-YI，剩余份额 0
  - ✅ 授权转交 TRF-0001：LAB-JIA -> LAB-YI；签出单 CLM-0001 归属变更为 LAB-YI
  - ✅ 转交后原室包与签出归属不符：续算被拒（收件安排保证结果只由获准室落）
  - ✅ 受让室 LAB-YI 凭 TRF 用本室原样本完成续算 CTN-0001（五手/额109）
  - ✅ 追踪链保留转交记录与甲室集中发包用途；续算追踪明确显示实际获准执行室
