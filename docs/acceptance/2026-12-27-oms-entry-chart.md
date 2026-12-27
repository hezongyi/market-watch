# OMS 入场完整图表验证记录

基线 `09e81785`，分支 `feat/oms-entry-chart-interaction`，Web 代码 `8dc35832`。对应 [实施方案](../plans/2026-12-27-oms-entry-chart-interaction.md)。下表按实际验证范围记录，组合场景未逐一实测的部分单列。

| 项目 | 本次证据 |
| --- | --- |
| T01 | 入场预览浏览器测试切换周期后对比试算文本，重新进图恢复原周期。未逐个比对数据库草稿版本。 |
| T02 | 模拟延迟、乱序、空数据、重试。另测离线冷启动，尚未在真实弱网下反复切换。 |
| T03 | 数据测试核对日线缺口，长历史夹具覆盖周末及 520 根趋势线。未遍历所有夏冬令时边界。 |
| T04 | 数据测试拒绝过期、修订及未复核的异周期和历史取价。账户切换期间的系统中断留真机复核。 |
| T05–T06 | Chromium 触摸连续重抓十次、双指、定位最新与 touchCancel。 |
| T07–T08 | 纵轴调整保留取价并可恢复，缩放、定位与历史窗口测试。未对每个超屏标记做像素测量。 |
| T09 | 逐根移动、最小档微调及回填，价格数据测试含 0.05。金属、加密品种未在开发账户逐品种取价。 |
| T10–T11 | 固定止损、ATR、回撤、趋势线、动态止损偏移 0/1/2 夹具。未穷尽所有历史窗口与缺柱组合。 |
| T12 | 止损取价与手填试算，跨周期复核失败停留并允许重试。系统后台恢复待真机。 |
| T13 | 320、375、412 宽及 360×568、812×375，深浅色和 14/21 px 根字号。检查横向溢出、工具可见与选取前后图高。横屏初测遮挡，修正分栏后复测。 |
| T14 | 入场图隐藏署名，设置内保留第三方说明，其他图表沿用原配置。 |
| T15–T16 | 主体改动后的交易页、轻量图、长历史、旧模板、启动恢复、离线、入场与止损回归。最后横屏样式修订后复跑入场预览及完整 Web 构建。 |

复测入口为 web/tests 下的 trade-chart-data.cjs、mobile-trading.browser.cjs、mobile-light-chart.browser.cjs 和 mobile-entry-modes.browser.cjs。后者分别设置 MOBILE_ENTRY_PREVIEW、MOBILE_CANDLE_ONLY、MOBILE_LONG_LINE_ONLY、MOBILE_LIBRARY_ONLY、MOBILE_OFFLINE_RESTART、MOBILE_OPENING_ONLY 为 1 运行相应场景。

## T17 开发实例

Web 镜像 market-watch-web:entry-chart-8dc35832，移动壳 fad7fac3853ecec5。readyz 正常，其他服务容器 ID 不变。开发实例 Chromium 只读访问 Dukascopy Demo EURUSD，H4 → H1 → D1 → M15 → W1 → H4，周线 311 根，其余 512 根。拖动从 1.07290 到 1.07223，纵轴调整和等待 16 秒后原画布、选价保留。参考柱定位到最高 1.07096，返回后目标价仍为 1.06700。未保存或提交交易。休市期间未实测连续跳价。

本机证据位于 /tmp/mw-chart-prod/after/dev-{h4,d1,drag,reference}.png 和 end/expanded-*.png。Android 真机系统返回、触摸打断及前后台切换由用户复核。回退时恢复开发实例 Web 原镜像 market-watch-web:atr-ui-ffc71579，仅重建 Web。
