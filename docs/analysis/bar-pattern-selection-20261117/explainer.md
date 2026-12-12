---
title: K 线形态识别：优先复用 TA-Lib
subtitle: 面向 market-watch 的外汇、黄金观察与后续简报
template: sheet
cols: 2
lang: zh
---

## A 推荐选择

**TA-Lib 提供 61 种蜡烛形态识别函数。**

market-watch 已依赖 TA-Lib 0.6.8，用于均线、RSI、ATR。
当前尚未接入其中的蜡烛形态函数。
可以复用现有依赖，不必新增识别库。

这是有明确规则的识别库。形态出现，不代表交易胜率。

## B 先选哪些形态

| 观察目标 | 可用能力 | 使用边界 |
|---|---|---|
| 看涨／看跌吞没 | CDLENGULFING | 判断实体吞没，不自动判断此前趋势 |
| 锤头 | CDLHAMMER | 不等同于所有 Pin Bar 定义 |
| 十字星 | CDLDOJI | 中性观察项，不直接给出多空方向 |
| 通用 Pin Bar | 按影线比例另写简单规则 | 先明确实体、影线及收盘位置要求 |
| Inside／Outside Bar | 按两根 K 线高低点另写规则 | TA-Lib 没有对应的独立函数 |

CDL3INSIDE、CDL3OUTSIDE 是三根蜡烛组合。
不能把它们当作普通两根 K 线的包含关系。

## C 外汇与黄金的适配

**先覆盖无需跳空条件的形态。**

TA-Lib 的流星、晨星规则包含实体跳空条件。
外汇日内交易较连续，不能直接套用为通用反转形态。

未来接入简报时，只扫描已收盘 K 线。
报告保留品种、周期、形态与发生时间。
趋势、关键价位、ATR 筛选可按实际需要逐步添加。

返回值是规则编码，不是概率。
例如吞没的 80／100，不表示 80%／100% 胜率。
十字星的 +100 也不代表看涨。

## D 维护证据与官方资料

核查日期：2026-11-17。

| 官方组件 | 最新 release | 发布时间 |
|---|---|---|
| TA-Lib 核心 | v0.8.3 | 2026-10-25 |
| Python 封装 | v0.8.3 | 2026-10-28 |

上述版本用于核查维护情况，不代表本次建议升级。

- [官方函数目录](https://ta-lib.org/functions/)
- [核心 release](https://github.com/TA-Lib/ta-lib/releases/tag/v0.8.3)
- [Python 封装 release](https://github.com/TA-Lib/ta-lib-python/releases/tag/v0.8.3)
- [吞没源码](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLENGULFING.c)
- [锤头源码](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLHAMMER.c)
- [十字星源码](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLDOJI.c)
- [流星源码](https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLSHOOTINGSTAR.c)
