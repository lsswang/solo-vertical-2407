# 逐段对照表 · 整日带·重叠端点·日后更正（0..8 拍，X 偶数拍，Y 不规则拍）（FULL-OVERLAP-REV）修订 R2

- 区间口径：左开右闭 `(t_prev, t_cur]`；重叠按正长度计，正好接头不计
- 共同变动量 Σ(ΔX·ΔY) = **9**
- Y 段价差平方和 ΣΔY² = **31**

## X 段
| 段 | 区间 | 前价 | 末价 | 有符号价差 ΔX |
|---|---|---:|---:|---:|
| FULL-OVERLAP-REV:r2:X:S0 | (0, 2] | 100 | 102 | 2 |
| FULL-OVERLAP-REV:r2:X:S1 | (2, 4] | 102 | 101 | -1 |
| FULL-OVERLAP-REV:r2:X:S2 | (4, 6] | 101 | 103 | 2 |
| FULL-OVERLAP-REV:r2:X:S3 | (6, 8] | 103 | 102 | -1 |

## Y 段
| 段 | 区间 | 前价 | 末价 | 有符号价差 ΔY | ΔY² |
|---|---|---:|---:|---:|---:|
| FULL-OVERLAP-REV:r2:Y:S0 | (0, 1] | 100 | 101 | 1 | 1 |
| FULL-OVERLAP-REV:r2:Y:S1 | (1, 3] | 101 | 100 | -1 | 1 |
| FULL-OVERLAP-REV:r2:Y:S2 | (3, 4] | 100 | 102 | 2 | 4 |
| FULL-OVERLAP-REV:r2:Y:S3 | (4, 6] | 102 | 105 | 3 | 9 |
| FULL-OVERLAP-REV:r2:Y:S4 | (6, 8] | 105 | 101 | -4 | 16 |

## 重叠乘积逐项对照（每项可回查两段）
| 项 | X 段 / 区间 | Y 段 / 区间 | 重叠区间(长度) | ΔX | ΔY | 乘积 |
|---|---|---|---|---:|---:|---:|
| T-001 | `FULL-OVERLAP-REV:r2:X:S0` (0, 2] | `FULL-OVERLAP-REV:r2:Y:S0` (0, 1] | (0, 1](1) | 2 | 1 | **2** |
| T-002 | `FULL-OVERLAP-REV:r2:X:S0` (0, 2] | `FULL-OVERLAP-REV:r2:Y:S1` (1, 3] | (1, 2](1) | 2 | -1 | **-2** |
| T-003 | `FULL-OVERLAP-REV:r2:X:S1` (2, 4] | `FULL-OVERLAP-REV:r2:Y:S1` (1, 3] | (2, 3](1) | -1 | -1 | **1** |
| T-004 | `FULL-OVERLAP-REV:r2:X:S1` (2, 4] | `FULL-OVERLAP-REV:r2:Y:S2` (3, 4] | (3, 4](1) | -1 | 2 | **-2** |
| T-005 | `FULL-OVERLAP-REV:r2:X:S2` (4, 6] | `FULL-OVERLAP-REV:r2:Y:S3` (4, 6] | (4, 6](2) | 2 | 3 | **6** |
| T-006 | `FULL-OVERLAP-REV:r2:X:S3` (6, 8] | `FULL-OVERLAP-REV:r2:Y:S4` (6, 8] | (6, 8](2) | -1 | -4 | **4** |

**合计：共同变动量 = 9；Y 平方和 = 31。**
