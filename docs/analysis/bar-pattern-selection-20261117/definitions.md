---
title: TA-Lib 常用 K 线形态的精确定义
subtitle: 官方 C 源码规则与默认 CandleSettings
template: doc
lang: zh
---

## A 阅读约定

以下列出所问形态的默认规则。
源码依据固定版本 C v0.6.4。
本页不把教材定义当作 TA-Lib 实现。

用 `t` 表示当前 K 线，`t-1` 表示上一根。

| 符号 | 定义 |
|---|---|
| O、H、L、C | 开盘、最高、最低、收盘价 |
| B | 实体长度：`abs(C-O)` |
| U | 上影长度：`H-max(O,C)` |
| D | 下影长度：`min(O,C)-L` |
| R | 整根振幅：`H-L` |
| MB10(t) | 前 10 根实体 B 的算术平均，不含 t |
| MR10(t) | 前 10 根振幅 R 的算术平均，不含 t |
| MR5(t-1) | t-6 至 t-2 的振幅平均，不含 t-1 与 t |

这些阈值受 TA-Lib 的 CandleSettings 控制。
以下假定没有修改默认设置。

## B 看涨／看跌吞没：CDLENGULFING

**比较实体边界，不比较最高价和最低价。**

看涨吞没须全部满足：

- 上根为阴线：`C[t-1] < O[t-1]`。
- 本根按阳线分类：`C[t] >= O[t]`。
- 本根开盘不高于上根收盘：`O[t] <= C[t-1]`。
- 本根收盘不低于上根开盘：`C[t] >= O[t-1]`。
- 上述两个实体边界至少有一端严格越过。

看跌吞没须全部满足：

- 上根按阳线分类：`C[t-1] >= O[t-1]`。
- 本根为阴线：`C[t] < O[t]`。
- 本根开盘不低于上根收盘：`O[t] >= C[t-1]`。
- 本根收盘不高于上根开盘：`C[t] <= O[t-1]`。
- 上述两个实体边界至少有一端严格越过。

| 边界情况 | 看涨输出 | 看跌输出 |
|---|---|---|
| 两端严格越过 | +100 | -100 |
| 一端相等，另一端严格越过 | +80 | -80 |
| 两端都相等，或其他不满足 | 0 | 0 |

源码把 `C=O` 的平盘 K 线归到阳线颜色。
这会影响看跌吞没的边界情况。
没有最低实体长度、影线比例或前置趋势条件。
80／100 是规则编码，不是胜率。

## C 锤头：CDLHAMMER

以下四项须同时满足：

| 判断项 | 默认精确条件 |
|---|---|
| 短实体 | `B[t] < MB10(t)` |
| 长下影 | `D[t] > B[t]` |
| 极短上影 | `U[t] < 0.1 × MR10(t)` |
| 实体位置低 | `min(O[t],C[t]) <= L[t-1] + 0.2 × MR5(t-1)` |

最后一项是对实体下沿的单侧上界约束。
实体更低也满足，并非要求绝对距离小于某值。

满足输出 +100，否则输出 0。
实体可以是阳线、阴线，也可能是零实体。
函数不检查此前是否处于下跌趋势。

**默认下影只要求大于 1 倍实体，不要求达到 2 倍。**
前三项使用严格小于或大于，相等不通过。
最后一项允许相等。

## D 十字星：CDLDOJI

默认条件只有一项：

`B[t] <= 0.1 × MR10(t)`

实体不超过前 10 根平均振幅的 10%。
不是“实体不超过本根振幅的 10%”。
相等时通过，且不要求开盘价完全等于收盘价。

没有上下影长度或对称性要求。
没有前置趋势条件。
满足输出 +100，否则为 0。
这里的正号不代表看涨，单独十字星是中性形态。

## E Pin Bar 与相关原生函数

**TA-Lib 没有通用 PINBAR 函数，也没有统一 Pin Bar 定义。**
锤头不能直接当作所有下影 Pin Bar。
上影相关函数也包含额外条件。

| 条件 | 流星 CDLSHOOTINGSTAR | 倒锤头 CDLINVERTEDHAMMER |
|---|---|---|
| 短实体 | `B[t] < MB10(t)` | 同左 |
| 长上影 | `U[t] > B[t]` | 同左 |
| 极短下影 | `D[t] < 0.1 × MR10(t)` | 同左 |
| 额外条件 | `min(O[t],C[t]) > max(O[t-1],C[t-1])` | `max(O[t],C[t]) < min(O[t-1],C[t-1])` |
| 输出 | 满足为 -100，否则 0 | 满足为 +100，否则 0 |

额外条件分别是实体向上、向下跳空。
不要求整根 K 线的高低区间完全分离。
两函数均不检查此前趋势，也不限定本根阴阳颜色。

## F Inside／Outside Bar 与来源

TA-Lib 没有独立的两根 high/low 内包、外包函数。
因此不能列出这两者的“TA-Lib 默认定义”。

- CDLHARAMI：孕线，比较实体包含。
- CDL3INSIDE：三根蜡烛的 Three Inside Up/Down。
- CDL3OUTSIDE：三根蜡烛的 Three Outside Up/Down。

这些函数不能替代普通两根 K 线的高低点包含关系。
如需独立 Inside／Outside Bar，应另外明确高低点和等号规则。

固定版本官方源码：

- [默认参数 ta_global.c](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_common/ta_global.c#L134)
- [实体、影线、颜色与阈值宏](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_utility.h#L327)
- [吞没 CDLENGULFING](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLENGULFING.c#L211)
- [锤头 CDLHAMMER](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLHAMMER.c#L242)
- [十字星 CDLDOJI](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLDOJI.c#L217)
- [流星 CDLSHOOTINGSTAR](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLSHOOTINGSTAR.c#L233)
- [倒锤头 CDLINVERTEDHAMMER](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLINVERTEDHAMMER.c#L233)
- [官方形态函数目录](https://ta-lib.github.io/ta-lib-python/func_groups/pattern_recognition.html)
