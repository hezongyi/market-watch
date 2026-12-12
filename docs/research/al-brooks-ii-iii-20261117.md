# Al Brooks ii / iii：公开一手定义与实现边界

日期：2026-11-17。基线：`main@1f2005c3`。分类 P0，仅公开资料研究；未实现、未修改待实现清单、未提交/合并/部署。独立 worktree：`market-watch-brooks-patterns-analysis-20261117`。

## 核心结论

用户所指更接近 **Brooks 价格行为的 bar 关系/收缩与突破准备形态**，不宜继续围绕 TA-Lib 的日本蜡烛形态识别表设计。

Brooks 官方公开术语表已经给出可计算定义：[1]

> ii: “Consecutive inside bars, where the second is inside the first.”
>
> iii: “Three inside bars in a row...”
>
> inside bar: “A bar with a high that is at or below the high of the prior bar and a low that is at or above the low of the prior bar.”

因此 **ii 是连续两次逐根内包，需要母 bar + 两根 inside bar，共 3 根输入；iii 是连续三次逐根内包，需要共 4 根输入**。不能把“两个后续 bar 都在同一母 bar 范围里”一概算成 ii，因为第二根还必须包含在前一根 inside bar 里。

## 1. 精确高低点关系

用 `I_t` 表示第 t 根为 inside bar，严格按本次读到的官方术语表：[1]

```text
I_t = (H_t <= H[t-1]) AND (L_t >= L[t-1])

ii_t  = I[t-1] AND I_t
       要读取 t-2、t-1、t，共 3 根。

iii_t = I[t-2] AND I[t-1] AND I_t
       要读取 t-3、t-2、t-1、t，共 4 根。
```

这里使用整根 high/low，包含影线，不是 open/close 实体。“bodies-only ii”在同一官方术语表被单独称为忽略影线的较不可靠变体，不能混进标准 ii。[1]

例：母 bar `[low=90, high=110]`、第二根 `[94,106]`、第三根 `[92,108]`：后两根都在母 bar 内，但第三根包住第二根，**不是 ii**。

### 等高/等低

官方术语表使用 “at or below / at or above”，明确允许一边等高或等低。因此没有依据把 `H<前H AND L>前L` 声称为唯一 Brooks 定义。[1]

公开文字没有额外排除“高低两端同时完全相等”，所以按上式的机械实现，两端都相等也满足 inside。**这是该文字定义的直接推导**；本次未读到作者专门讨论“连续完全同区间 bar”如何标记 ii/iii 的公开例子，也未证明所有书籍、课程、交易平台脚本都采用一致边界。若产品额外要求至少一边严格收缩，应明确标为产品过滤，而非伪称原文已有规则。

本次一手来源未给出“容差一个 tick / 若干 pip 算 inside”的统一阈值；不应捏造。Al 本人 2016-09-15 文中说昨日低点比前低低 1 tick，因此只是 “almost formed an ii pattern”，支持超界不能直接当作标准 inside。[3]

计算时应对行情原精度比较 high/low；显示位数、供源 tick size、容差口径属于项目决策，不应从头寸计算器的简化价格精度直接推导。

## 2. ii / iii 是形态形成，不是已经突破

官方术语表将 breakout mode 定义为“a setup where a breakout in either direction should have follow-through”，ii 在一段行情末端可成为旗形延续或反转准备。[1]

这说明它描述的是**压缩后的双向准备状态**，不能仅凭 ii/iii 标签自动标为买入、卖出或已确认反转；也不意味着保证会出现成功突破。

Al 本人 2018-02-24 文章明确逐根解释：本周高点低于上周、低点高于上周，所以是 inside；上周也是 inside，构成 ii。他随后指出 ii 同时也是卖出准备，但强牛趋势与两根牛实体让大的向下突破不太可能。[2]

因此 Breakout Mode **不等于忽略语境后机械宣称上下各 50%**。趋势、位置与最后 bar 的强弱可以影响交易判断；不能把文章中特定市场日期的概率变成通用指标分数。

Al 本人 2022-01-19 文章将盘末 iii 称为 5 分钟图 Breakout Mode，分别描述多空双方期望，并提醒更大语境是交易区间。[4]

## 3. 四种事件需要分清

以下区分以官方术语及本人文章为依据；这是产品事件分层建议，不是新增交易法则：[1][2]

| 事件 | 能客观表达的内容 | 不应冒充的含义 |
| --- | --- | --- |
| 形态形成 | 最后一根收盘后，ii/iii 的 high/low 关系成立 | 已有方向、已突破 |
| 发生突破 | 价格越过一个明确选定的高/低边界 | 成功延续、已确认趋势 |
| 突破后跟随 | 后续一个或多个 bar 延伸原方向；官方称 follow-through | 仅仅首次越线 |
| 突破失败/反向 | 需另有失败边界或反向条件 | 任意回踩、任意未达目标 |

官方 glossary 对 breakout 的定义是当前 high/low 越过某个重要前价位；对 follow-through 的定义是初始移动之后一个或多个 bar 延伸。Al 2018 文章先称日图已突破 3-day ioi，再说下一周需要 follow-through 才能确认紧区间结束，两件事明确分开。[1][2]

“确认”一词也须区分：**已收盘、形态关系确定** 与 **突破后有跟随、走势得到确认**。给简报的首期识别只需要前者。

**本次没有找到可直接照抄的唯一统一机器规则，规定：所有 ii/iii 一律突破最后 bar / 母 bar、必须收盘越界、N 根内越界、N 根内回区间即失败。** 官方有交易说明与不同语境，但若做自动事件，必须明确选择边界与时限并标为本项目定义，不可冒称作者给了统一阈值。

单根后续 OHLC 同时越过上下边界，也不能仅靠它知道价格先向哪边突破。首期若只识别形态本身，可避免引入这些额外假设。

## 4. 少量相邻形态与后续顺序

优先只做 inside 关系、ii、iii；它们是同一条连续内包计数逻辑的不同长度。

官方 glossary 明确列出的邻近形态：[1]

| 名称 | 公开定义 | 实现注意 |
| --- | --- | --- |
| outside bar | 高点高于或等于前高，同时低点严格低于前低；或低点低于或等于前低，同时高点严格高于前高 | 至少一端严格越过，两端全相等不属于 outside |
| ioi | inside-outside-inside；文字明确“three consecutive bars”，中间为 outside，第三根为 inside；常作 breakout mode | 标准文字称3根形态，但首个 i 相对更早 bar 的关系是否必需，应另核查/明确定义，不要偷偷增为4根限制 |
| oo | outside-outside，outside bar 后接更大的 outside bar | 两次逐根 outside 关系，需要前置参考 bar；Al 2022文章也直接称 consecutive outside bars 为OO Breakout Mode |
| oio | outside-inside-outside | 有明确术语，首期无须一起加入 |
| bodies-only ii | 忽略影线，实体逐根内包 | 是单独变体；不要与完整high/low ii混淆 |

Outside 的官方文字可以写成：

```text
O_t = ((H_t >= H[t-1]) AND (L_t < L[t-1]))
   OR ((L_t <= L[t-1]) AND (H_t > H[t-1]))
```

如果进一步实现 ioi，建议先只做官方明确的“中间outside、最后inside”的3根结构，把首根名称作为结构的一部分；是否要求其对前根也inside，需要产品约定或更完整课程证据。不要在本次研究中把这个尚未充分核实的附加条件写成 Al 的确定规则。

## 5. 对产品设计的含义（研究建议）

- 名称可用“价格行为形态”，与 TA-Lib 蜡烛形态分类区分。
- 输出客观事实：`ii / iii`、周期、收盘时间、参与 bar 范围、最后 bar 与母 bar 的 high/low，方向先为中性。
- 先只认已收盘 bar，使历史标记可复查，适合后续简报扫描。
- iii 同时满足末尾 ii 是数学事实；同一末端只展示较长名称、ii 形成后又升级 iii 是否再提醒，属于展示/去重策略，不改变识别规则。
- 不因 inside 出现就强制加 ATR、均线或交易评分；需要过滤低波动或位置时另立明确需求。

这些是本项目设计建议，不是用户已确认方案；本次未加入待实现清单。

## 来源与可读范围

1. **官方公开术语表**，本次实际读取：<https://www.brookstradingcourse.com/price-action-trading-terms-glossary/>。关键条目：ii、iii、inside bar、outside bar、ioi、oo、oio、breakout、breakout mode、follow-through、failure。页面未在相关条目给出可核实的单独修订日期。
2. **Al 本人文章**，2018-02-24：*Emini has ii Breakout Mode pattern on weekly chart after FOMC*：<https://www.brookstradingcourse.com/analysis/emini-has-ii-breakout-mode-pattern-on-weekly-chart-after-fomc/>。实际读取公开正文与 “By Al” 署名。
3. **Al 本人文章**，2016-09-15：*Breakout mode candlestick pattern*：<https://www.brookstradingcourse.com/analysis/market-update/breakout-mode-candlestick-pattern/>。实际读取 “1 tick below the prior day’s low ... almost formed an ii pattern”。
4. **Al 本人文章**，2022-01-19：*Emini breakout below bull trend line and testing 100-day MA*：<https://www.brookstradingcourse.com/analysis/market-update/emini-breakout-below-bull-trend-line-and-testing-100-day-ma/>。实际读取 iii、OO 与市场语境描述。
5. 官方课程页 *Bonus Video 15: ii, ioi, OO Patterns: Definitions*：<https://www.brookstradingcourse.com/bonus-videos/ii-ioi-oo-patterns-definitions/>。本次只读到标题与 “restricted for Trading Course or Trading Room members only”；**未看到付费正文/视频，不把其内容当已核实证据**。

未读取或声称核实付费书籍完整文本，不依赖社区脚本、二手教程来填造 Al 的精确参数。主结论来自官方公开 glossary，并用 Al 本人公开文章交叉核对。
