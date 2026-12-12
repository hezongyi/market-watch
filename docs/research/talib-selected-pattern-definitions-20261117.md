# TA-Lib 选定 K 线形态的精确定义

核查日期：2026-11-17。基线：`main@1f2005c3`。范围：吞没、锤头、十字星，以及 Pin Bar / Inside / Outside 与 TA-Lib 的对应边界。分类 P0，仅研究文档；未实现、未修改待实现清单、未执行应用测试或部署。

本次逐项读取官方 C 核心固定 tag **v0.6.4 与 v0.8.3** 的 `ta_global.c`、`ta_utility.h` 和下列五个函数。两版这些函数的核心判定、默认 candle settings 与 lookback 一致；新版有实现重排和新增 API，本文不声称源码逐字相同。项目 Python 依赖固定 `TA-Lib==0.6.8`，不将它与 C 核心版本混为一谈，也未声称已确认当前运行二进制版本。[1–7]

## 1. 符号与窗口

对第 `i` 根 bar，`O/H/L/C` 分别为开、高、低、收，假定输入是有效 OHLC。[2]

```text
B_i = abs(C_i - O_i)                 实体长度
U_i = H_i - max(O_i, C_i)            上影线
D_i = min(O_i, C_i) - L_i            下影线
R_i = H_i - L_i                     全振幅
Color_i = +1 if C_i >= O_i else -1  收开相等也归入 +1（白/非阴）

AvgB10(i) = (B[i-10] + ... + B[i-1]) / 10
AvgR10(i) = (R[i-10] + ... + R[i-1]) / 10
AvgR5(i)  = (R[i-5]  + ... + R[i-1]) / 5
```

窗口按数组中已有 bar 计数，不是自然日；H4 的 10 根就是之前 10 根 H4。`avgPeriod>0` 时均值排除正在比较的那根 bar，且先判定、再更新滚动和。[2–7]

默认 settings 如下，源自 `TA_RestoreCandleDefaultSettings`：[1]

| 设置 | rangeType | avgPeriod | factor | 在位置 `j` 的默认阈值 |
| --- | --- | ---: | ---: | --- |
| BodyShort | RealBody | 10 | 1.0 | `AvgB10(j)` |
| ShadowLong | RealBody | 0 | 1.0 | `B_j`，直接取当前实体，不取历史均值 |
| ShadowVeryShort | HighLow | 10 | 0.1 | `0.1 * AvgR10(j)` |
| Near | HighLow | 5 | 0.2 | `0.2 * AvgR5(j)` |
| BodyDoji | HighLow | 10 | 0.1 | `0.1 * AvgR10(j)` |

通用 `TA_CANDLEAVERAGE` 是 `factor * (sum/period)`；period 为 0 时改为 `factor * 当根range`。只有 `rangeType=Shadows` 才额外除以 2，本表没有该类型。[2]

这些是**默认设置**，可被官方 `TA_SetCandleSettings` 改写。以下公式均以未改动 defaults 为前提。比较直接使用 C 浮点数与 `<`、`<=`、`>`、`!=` 等运算符，不另加 pip 四舍五入、容差或 epsilon。[1–7]

## 2. 吞没：CDLENGULFING

这是**实体吞没**，不要求当前高低点包住前一根高低点；不要求达到某个平均实体长度。[3]

令 `p=i-1`。看多吞没满足全部条件：

```text
Color_i = +1
Color_p = -1
(C_i >= O_p AND O_i < C_p)
   OR
(C_i > O_p AND O_i <= C_p)
```

看空吞没满足全部条件：

```text
Color_i = -1
Color_p = +1
(O_i >= C_p AND C_i < O_p)
   OR
(O_i > C_p AND C_i <= O_p)
```

即相反颜色，当前实体完整覆盖前一实体，允许一端相等，但另一端必须严格越过。两端都相等不通过。若识别成功：[3]

```text
若 O_i != C_p 且 C_i != O_p：返回 Color_i * 100
否则：返回 Color_i * 80
其余：返回 0
```

因此 `±100` 表示两端严格越过，`±80` 表示一端相等。这些是规则编码，不是胜率。

`C=O` 被颜色规则视为 `+1`。它并非一律被过滤：当前黑实体可能吞没前一根 `O=C` 的零实体 bar；当前零实体 bar 不能满足上述吞没条件。不要自行添加“前根必须非十字星”的过滤然后仍宣称完全等价于该函数。

**lookback=2**（两版源码均直接返回 2）。虽然形态判定只读当前与前一根，标准 C 调用最早在零基下标 2 输出，因此至少要有 3 根输入才得到一个有效输出；不要把算法的最小公式窗口与库的 lookback 混为一谈。[3]

函数不检查此前下降/上升趋势；v0.6.4 注释明确提醒用户另行考虑趋势。[3]

## 3. 锤子线：CDLHAMMER

第 `i` 根必须同时满足四个条件：[4]

```text
1. B_i < AvgB10(i)
2. D_i > B_i
3. U_i < 0.1 * AvgR10(i)
4. min(O_i,C_i) <= L[i-1] + 0.2 * AvgR5(i-1)
```

第四项完全展开：

```text
min(O_i,C_i) <= L[i-1] + 0.2 * (R[i-6]+...+R[i-2]) / 5
```

关键细节：

- “短实体”与前 10 根实体均值比较，不是“实体小于本根振幅三分之一”。
- “长下影”默认只要求**严格长于本根实体**，不是常见手工 Pin Bar 的“至少 2 倍实体”。
- 上影与前 10 根全振幅均值的 10% 比较，不与本根实体比较；等于阈值不通过。
- 第四项参考**前一根低点**。其 Near 阈值用前一根再往前 5 根，即 `i-6..i-2`，不含 `i-1` 与当前 `i`。
- 第四项是单边 `<=`，不是绝对距离限制：当前实体下沿在前低以下也可通过，不要求它同时高于某个下界。
- 不要求阳线，不检查此前下降趋势，也不要求后续确认。

通过返回 `+100`，否则 `0`。这是函数的形态标记，不代表概率或单独的交易建议。

**默认 lookback=11**：`max(BodyShortPeriod, ShadowLongPeriod, ShadowVeryShortPeriod, NearPeriod)+1`，最早零基下标 11，至少 12 根输入得到一个有效输出。[4]

## 4. 十字星：CDLDOJI

唯一形态判定为：[5]

```text
B_i <= 0.1 * AvgR10(i)
```

即实体不超过前 10 根全振幅平均值的 10%，**允许等号**。不要求 `O=C`，不限制影线长短、上下影比例、当前振幅或蜡烛颜色。

通过返回 `+100`，否则 `0`。正值不代表看多，官方旧版注释明确说明十字星独立看是中性/犹豫。[5]

**默认 lookback=10**：最早零基下标 10，至少 11 根输入得到一个有效输出。

## 5. Pin Bar：没有单一对应的 TA-Lib 标准函数

官方形态列表没有通用 `CDLPINBAR`。不能把 Pin Bar 等同于 `CDLHAMMER`。[8]

相关的两个上影形态默认公式如下：[6][7]

| 函数 | 共同三条件 | 第四条件：实体跳空 | 返回 |
| --- | --- | --- | --- |
| `CDLINVERTEDHAMMER` 倒锤子 | `B_i < AvgB10(i)`；`U_i > B_i`；`D_i < 0.1*AvgR10(i)` | `max(O_i,C_i) < min(O[i-1],C[i-1])`，当前实体严格低于前实体 | `+100` 或 `0` |
| `CDLSHOOTINGSTAR` 流星 | 同上 | `min(O_i,C_i) > max(O[i-1],C[i-1])`，当前实体严格高于前实体 | `-100` 或 `0` |

两者默认 lookback 都是 11；不要求某种蜡烛颜色，也不在实现中检查此前趋势。这里的 gap 是**实体区间分离**，不等于要求整根 high/low 不重叠。实体刚好接触也不算 gap。

若本项目需要“长影拒绝型 Pin Bar”，必须另外确定实体占振幅比例、长短影比例、是否要求前后 bar 关系等；本次没有替用户选定自定义阈值。

## 6. Inside / Outside Bar：没有独立同名 TA-Lib 标准

官方没有 `CDLINSIDE` / `CDLOUTSIDE`。`CDL3INSIDE` / `CDL3OUTSIDE` 是三根蜡烛组合，`CDLHARAMI` 是实体包含；它们都不能直接替代两根 bar 的 high/low 内包外包。[8][9]

若只为说明常见**严格高低点关系**，可以写成：

```text
Inside:  H_i < H[i-1] AND L_i > L[i-1]
Outside: H_i > H[i-1] AND L_i < L[i-1]
```

**以上是明确写出的关系口径，不是 TA-Lib 现成独立函数的定义。** Inside 严格关系也确实出现在 `CDLHIKKAKE` 内部，但 Hikkake 还要求后续假突破等条件，不等同于只判断 Inside。[10]

实际产品仍需决定：高点或低点相等是否允许；如果用 `<=/>=`，是否排除两端都相等；是否附加颜色/突破条件。此次只列明边界，不把其中任何一种自行定为项目方案。

## 7. 读取源码的版本与来源

下列链接都指向官方仓库固定 tag；每组均已读取两版的相关代码。未修改应用代码、未安装或运行 TA-Lib，也未做收益/胜率回测。

1. 默认 candle settings：[`ta_global.c` v0.6.4](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_common/ta_global.c)、[v0.8.3](https://github.com/TA-Lib/ta-lib/blob/v0.8.3/src/ta_common/ta_global.c)
2. 实体/影线/颜色/平均阈值宏：[`ta_utility.h` v0.6.4](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_utility.h)、[v0.8.3](https://github.com/TA-Lib/ta-lib/blob/v0.8.3/src/ta_func/ta_utility.h)
3. [`CDLENGULFING` v0.6.4](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLENGULFING.c)、[v0.8.3](https://github.com/TA-Lib/ta-lib/blob/v0.8.3/src/ta_func/ta_CDLENGULFING.c)
4. [`CDLHAMMER` v0.6.4](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLHAMMER.c)、[v0.8.3](https://github.com/TA-Lib/ta-lib/blob/v0.8.3/src/ta_func/ta_CDLHAMMER.c)
5. [`CDLDOJI` v0.6.4](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLDOJI.c)、[v0.8.3](https://github.com/TA-Lib/ta-lib/blob/v0.8.3/src/ta_func/ta_CDLDOJI.c)
6. [`CDLINVERTEDHAMMER` v0.6.4](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLINVERTEDHAMMER.c)、[v0.8.3](https://github.com/TA-Lib/ta-lib/blob/v0.8.3/src/ta_func/ta_CDLINVERTEDHAMMER.c)
7. [`CDLSHOOTINGSTAR` v0.6.4](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLSHOOTINGSTAR.c)、[v0.8.3](https://github.com/TA-Lib/ta-lib/blob/v0.8.3/src/ta_func/ta_CDLSHOOTINGSTAR.c)
8. [官方完整形态函数清单](https://ta-lib.github.io/ta-lib-python/func_groups/pattern_recognition.html)
9. 相关函数的固定实现：[`CDLHARAMI`](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLHARAMI.c)、[`CDL3INSIDE`](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDL3INSIDE.c)、[`CDL3OUTSIDE`](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDL3OUTSIDE.c)
10. [`CDLHIKKAKE` v0.6.4](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLHIKKAKE.c)
