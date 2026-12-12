# Bar / K 线形态识别库核查

核查日期：2026-11-17。仓库基线：`main@1f2005c3`。分类：P0，只读研究与文档；未实现、未修改待实现清单、未提交或部署。

## 结论

优先复用项目已有 **TA-Lib**。这是成熟的本地 OHLC 形态识别实现，官方当前列出 **61 个 `CDL*` 函数**；无需调用外部 AI 或在线识别服务。其 C 核心与 Python wrapper 均仍发布新版本，Python 仓库有约 1.24 万 stars，可支持“知名、仍维护”的选型判断，但 stars 与发布活动不代表交易有效性。[1][2][3][4][5]

项目 `pyproject.toml:13` 已固定 `TA-Lib==0.6.8`；`backend/alerts/chart_indicators.py` 已使用 `talib`。此次研究未发现后端已有 `CDL*` 形态接入。官方最新版本为 0.8.3，并不意味着为了增加这些已有形态就必须升级依赖；接入前应在项目固定版本中复核目标函数行为。

## 常用形态与准确边界

| 需求 | TA-Lib 函数 | 需要注意 |
| --- | --- | --- |
| 多空吞没 | `CDLENGULFING` | 实体吞没，不是整根 high/low 外包；不检查前置趋势 |
| 锤子线 | `CDLHAMMER` | 短实体、长下影等规则；不检查下降趋势，不等于所有自定义 Pin bar |
| 十字星 | `CDLDOJI` | `+100` 也不表示看多，源码明确它独立看是中性/犹豫 |
| 孕线 | `CDLHARAMI` | 实体包含，不能替代 high/low 内包 bar |
| 流星线 | `CDLSHOOTINGSTAR` | 有实体向上跳空要求，不是任意长上影 bar；不检查上升趋势 |
| 早晨之星 / 黄昏之星 | `CDLMORNINGSTAR` / `CDLEVENINGSTAR` | 经典多 bar 蜡烛组合，其中涉及 gap，外汇连续行情需先检验适用性 |
| 内包 / 外包 bar | 无独立同名函数 | 官方列表的 `CDL3INSIDE` / `CDL3OUTSIDE` 是三根蜡烛组合，不能按字面当两根 high/low 内包/外包 |
| Hikkake | `CDLHIKKAKE` | 包含 inside bar 后的假突破与后续确认逻辑，属于更具体形态 |

函数名称来自官方清单，[1][2] 具体返回值、趋势、gap 与内外包语义来自固定 tag 的官方 C 源码。[6][7][8][9][10][11][14] 若用户主要指价格行为中的 Pin bar、inside bar、outside bar，应另外定义清楚实体/影线比例、high/low 边界及等号规则，以很少量纯逻辑补足；不要把 TA-Lib 名称当作完全相同的定义。

## 不把返回整数解释成概率

`0` 通常表示本次未识别；非零是该函数定义的形态类别/方向/确认状态编码，不是概率或胜率：

- `CDLENGULFING` 的 `±100` 与 `±80` 区分严格吞没和一端实体相等，不是 100% / 80% 信心。[6]
- `CDLDOJI` 返回正数，但源码说明不是 bullish。[8]
- `CDLHIKKAKE` 可输出 `±100` 与后续确认的 `±200`，更说明不能全局解释成百分数。[10]
- `CDLHAMMER` 和 `CDLENGULFING` 官方源码均明确不检查此前趋势。因此“发现形状”和“形成可交易反转机会”应分开。[6][7]

针对外汇/黄金：优先在已收盘 bar 上识别；先挑少量解释清楚的形态。连续交易场景下，要求实体跳空的严格蜡烛定义可能比使用者心中的价格行为形态更苛刻，这是适用性判断，不应偷偷修改官方定义。[9][11]

## 当前维护证据

以下由官方 GitHub API 在 **2026-11-17 20:21 UTC 左右**实际返回；HTTP Date 同日，未以历史知识推测：

| 项目 | 最新 release | 发布时间 UTC | 其他只读证据 |
| --- | --- | --- | --- |
| `TA-Lib/ta-lib`（C 核心） | `v0.8.3` | `2026-10-25T18:22:34Z` | archived=false；约 1,739 stars；pushed_at=`2026-11-17T18:42:12Z` |
| `TA-Lib/ta-lib-python`（wrapper） | `v0.8.3` | `2026-10-28T22:43:19Z` | archived=false；约 12,418 stars；pushed_at=`2026-11-11T01:38:35Z` |

上述动态数据是查询时快照。`pushed_at` 只表示仓库推送活动，不等于每次都有逻辑修复。Python 0.8.3 release 明确说明更新到 C 0.8.3；项目当前固定的 Python `v0.6.8` 官方 release 发布时间为 `2025-10-20T20:47:55Z`。[3][4][5][12]

## TradingView 作为可视参考

TradingView 官方提供自动蜡烛形态指标：图上标注、悬停解释，并可作为告警条件。[13] 它适合查看识别形态的交互和术语，TA-Lib 更适合本项目自有后端计算与简报复用。

本次官方支持页当前标题为 **Automatic candlestick pattern detection**，并未在该页证实独立产品名 “Candlestick Patterns All” 的完整功能/代码清单；因此不把同名社区脚本冒充官方，也不声称可直接调用其 Python 引擎。此比较仅限核实到的官方能力。

## 对 Market Watch 的最小建议

先复用 TA-Lib 做少量已收盘 bar 形态识别，输出“品种、周期、收盘时间、具体形态”，供图表/告警/将来简报复用。初始可讨论吞没、锤子线、十字星，并补上独立定义的 inside/outside bar；不要首次开放全部 61 种制造噪音。

指标只负责识别；是否叠加趋势、位置或强度过滤以及是否称为“机会”，另按真实需求决定。此次不新增待实现事项。

## 一手来源

1. TA-Lib 官方函数列表：https://ta-lib.org/functions/ （抓取全部 `CDL[A-Z0-9]+` 去重得到 61）
2. Python 官方形态文档：https://ta-lib.github.io/ta-lib-python/func_groups/pattern_recognition.html （同样 61）
3. C 核心 release：https://github.com/TA-Lib/ta-lib/releases/tag/v0.8.3；API：https://api.github.com/repos/TA-Lib/ta-lib/releases/latest
4. Python wrapper release：https://github.com/TA-Lib/ta-lib-python/releases/tag/v0.8.3；API：https://api.github.com/repos/TA-Lib/ta-lib-python/releases/latest
5. 仓库 API：https://api.github.com/repos/TA-Lib/ta-lib ；https://api.github.com/repos/TA-Lib/ta-lib-python
6. `CDLENGULFING` 固定源码：https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLENGULFING.c
7. `CDLHAMMER` 固定源码：https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLHAMMER.c
8. `CDLDOJI` 固定源码：https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLDOJI.c
9. `CDLSHOOTINGSTAR` 固定源码：https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLSHOOTINGSTAR.c
10. `CDLHIKKAKE` 固定源码：https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLHIKKAKE.c
11. `CDLMORNINGSTAR` 固定源码：https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLMORNINGSTAR.c
12. 项目固定 Python 版 release：https://github.com/TA-Lib/ta-lib-python/releases/tag/v0.6.8
13. TradingView 官方说明：https://www.tradingview.com/support/solutions/43000584462-candlestick-patterns-all/
14. `CDLHARAMI`、`CDL3INSIDE`、`CDL3OUTSIDE` 固定源码：https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDLHARAMI.c ；https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDL3INSIDE.c ；https://github.com/TA-Lib/ta-lib/blob/v0.6.4/src/ta_func/ta_CDL3OUTSIDE.c

源码解释使用 C 0.6.4 固定 tag 便于复查，不把它冒称为已核实的项目实际运行 C 二进制版本。未安装或执行库、未对行情策略表现做回测；研究不证明预测能力。
