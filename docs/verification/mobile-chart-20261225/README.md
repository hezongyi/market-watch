# 移动主图验收记录 · 2026-12-25

[实施方案](../../plans/2026-12-25-mobile-lightweight-main-chart.md) · Web 实现 818aa88b、63cc0a39 · 专业图保持默认。更多 → 图表类型 → 轻量图表可选用，选择专业图表即可恢复原工作区。临时打开专业图不改默认偏好。

## C1 · T01、T15 性能

同一轮 Ubuntu Docker、Chromium 和授权构建，使用 chart-fixture 的 EURUSD H1/USDCAD 与 D1，裸 K 和 SMA20 各交错 20 轮。运行 web/tests/mobile-chart-comparison.browser.cjs。下表每格为中位数 / P95（最近秩），时间为毫秒。行情列为本段首个和最后一个历史响应，缓存无请求时不计入，括号是有效样本数。可见计到目标图与周期就绪，可交互为再等两帧的代理值，未直接计触摸延迟。SMA 场景专业图等待实例存在与 dataReady，轻量等待数值出现。两图沿用各自历史请求和视口策略。JS 为当前文档累计传输 KiB，堆为浏览器报告的近似 MiB。测试在最后一轮样式及定位修正前完成，夹具无连续实时报价，末响应不能当作 SSE 追平。无 Android 性能结论。

|配置|场景|图表|首响应|末响应|可见|可交互|请求数|JS|堆|
|---|---|---|---|---|---|---|---|---|---|
|裸K|冷开|专业|1953/3362|1953/3362|2150.5/3599|2215.5/3765|23/28|2747.5/2747.5|42.6/45.2|
|裸K|冷开|轻量|479/894|479/894|530.5/1024|609/1166|7.5/9|1837.4/1837.4|18.4/19.6|
|裸K|温开|专业|1230/2873 (19)|1230/2873 (19)|1405.5/2703|1586/2799|23.5/27|2747.5/2747.5|42.6/45.2|
|裸K|温开|轻量|486.5/749|486.5/749|585/865|637/900|12/15|1837.4/1837.4|18.4/19.6|
|裸K|预热|专业|1041.5/1928|1041.5/1928|1265.5/2074|1423/2213|16/20|2747.5/2747.5|42.6/45.2|
|裸K|预热|轻量|424/580|424/580|507/779|542.5/830|8/9|1837.4/1837.4|18.4/19.6|
|裸K|周期|专业|45.5/145|45.5/145|153/341|192.5/383|9/11|2747.5/2747.5|42.6/45.2|
|裸K|周期|轻量|122/197|122/197|149.5/264|207.5/356|10/13|1837.4/1837.4|18.4/19.6|
|裸K|品种|专业|92.5/136|92.5/136|192.5/354|226/420|26/31|2747.5/2747.5|42.6/45.2|
|裸K|品种|轻量|131.5/244|131.5/244|184.5/297|222/376|5/8|1837.4/1837.4|18.4/19.6|
|裸K|切回|专业|—|—|151.5/263|170/291|3.5/7|2747.5/2747.5|42.6/45.2|
|裸K|切回|轻量|153.5/320|153.5/320|187.5/382|222.5/406|7/11|1837.4/1837.4|18.4/19.6|
|裸K|前台|专业|—|—|36.5/89|88/136|13/16|2747.5/2747.5|42.6/45.2|
|裸K|前台|轻量|52/100 (18)|52/100 (18)|84/185|118.5/223|5.5/10|1837.4/1837.4|18.4/19.6|
|SMA|冷开|专业|2034.5/3422|2454/3857|2544/4124|2663/4233|31/33|2747.5/2747.5|45.2/51|
|SMA|冷开|轻量|421/818|491/893|599/1026|631.5/1093|12/13|1837.4/1837.4|20.1/22|
|SMA|温开|专业|1297/2222|1538.5/2550|1664.5/2615|1746/2756|31/36|2747.5/2747.5|45.2/51|
|SMA|温开|轻量|396/680|491/893|556.5/993|591.5/1170|14/15|1837.4/1837.4|20.1/22|
|SMA|预热|专业|1039/1910|1338/1961|1400.5/2453|1467.5/2607|26/30|2747.5/2747.5|45.2/51|
|SMA|预热|轻量|443/569|553/700|597.5/720|634.5/753|9/11|1837.4/1837.4|20.1/22|
|SMA|周期|专业|49/79|118/190|266/552|300.5/600|10/12|2747.5/2747.5|45.2/51|
|SMA|周期|轻量|98.5/228|126.5/258|199.5/381|235/410|10/15|1837.4/1837.4|20.1/22|
|SMA|品种|专业|126.5/180|219/315|385.5/545|431.5/592|32/35|2747.5/2747.5|45.2/51|
|SMA|品种|轻量|131/220|147.5/265|205.5/400|259/434|10/10|1837.4/1837.4|20.1/22|
|SMA|切回|专业|—|—|165/378|190/426|1/1|2747.5/2747.5|45.2/51|
|SMA|切回|轻量|159.5/347|211/384|253/517|291/559|12/14|1837.4/1837.4|20.1/22|
|SMA|前台|专业|—|—|74/158|112/227|14/18|2747.5/2747.5|45.2/51|
|SMA|前台|轻量|45/106|97/183|131.5/242|166/279|11/11|1837.4/1837.4|20.1/22|

裸 K 冷开可交互中位数由 2215.5 降至 609 ms，切页返回由 170 增至 222.5 ms，前台恢复由 88 增至 118.5 ms。切换和恢复没有全面提速。保留专业默认，待真机重复切换、内存和开市追平实测后按方案第 6 节复评。

## A1、A4 · T07 指标

使用真实自建 EURUSD H4 回包，observed_display_v1，同一份回包分别输入专业映射和手机 projectStudy。默认及变参各 513 根，逐行比较时间、值、有效位、偏移和专用对象。共 13 × 2 × 513 个柱位置。该比对验证显示映射，公式仍由同一后端计算。未归档用户原始数据。复测以 MOBILE_INDICATOR_SAMPLES 指向含 sample.json（cat 为目录）和 std-/alt-指标名.json（bars、result）的样本目录运行 mobile-chart-indicator-parity.cjs。

|指标|位置|绘制|输出|默认参数|变更参数|对象计数 默认/变参|
|---|---|---|---|---|---|---|
|SMA|main|generic|value|period=20|period=21|0/0|
|EMA|main|generic|value|period=20|period=21|0/0|
|LWMA|main|generic|value|period=5|period=6|0/0|
|BBANDS|main|generic|upper,middle,lower|period=20,deviation=2|period=21|0/0|
|RSI|sub|generic|value|period=14|period=15|0/0|
|MACD|sub|generic|macd,signal,histogram|fast=12,slow=26,signal=9|fast=13|0/0|
|ATR|sub|generic|value|period=14|period=15|0/0|
|STOCH|sub|generic|k,d|k=14,smooth=3,d=3|k=15|0/0|
|SWING_SR_V1|main|swing_sr_v1|high,high_left,low,low_left|high_strength=5,low_strength=5|high_strength=6|2/2|
|SUPERTREND_PINE_V1|main|supertrend_pine_v1|up,down,buy_price,sell_price,fill_reference,direction|period=10,source=hl2,multiplier=3,atr_method=wilder|period=11|0/0|
|ROLLING_RANGE_SQUEEZE|main|rolling_range_squeeze_v1|sma,ratio,threshold,pct_rank,signal|k=10,lookback=252,low_pct=5,confirm_on_close=True|k=11|507/463|
|NR4_NR7_BREAKOUT_V1|main|nr_breakout_v1|range_high,range_low,range_mid,range_start,range_end,pattern_high,pattern_low,pattern_type,pattern_start,pattern_end,up_signal,down_signal,period_start|timeframe=D,pattern_type=NR4/NR7|timeframe=W|126/21|
|PAIO_V1|main|paio_v1|gap_open_up,gap_open_down,gap_wick_up,gap_wick_down,gap_body_up,gap_body_down,specific_bar,pattern_oo,pattern_ii,pattern_ioi,ema_1,ema_2,ema_3,pv_1,pv_2,pv_3,bar_number,h_count,l_count|gs_open_use=True,gs_wick_use=True,gs_body_use=True,gs_wick_except_open=True,gs_body_except_open=True,gs_body_except_wick=True,bi_use=True,bi_timeframe=1D,bi_from=0,bc_length=999,bi_step=2,bi_offset=0,bi_specific=0,1,ma_1_use=True,ma_1_length=20,ma_1_offset=0,ma_1_timeframe=Chart,ma_1_source=close,ma_2_use=True,ma_2_length=20,ma_2_offset=0,ma_2_timeframe=15,ma_2_source=close,ma_3_use=True,ma_3_length=20,ma_3_offset=0,ma_3_timeframe=60,ma_3_source=close,pvDisplay=All,pvBaseChart=True,pvLineDraw=True,pv1stUse=True,pv1stTF=1D,pv1stSource=close,pv1stWidth=1,pv2ndUse=True,pv2ndTF=1D,pv2ndSource=high,pv2ndWidth=1,pv3rdUse=True,pv3rdTF=1D,pv3rdSource=low,pv3rdWidth=1,useOO=True,useII=True,useIOI=True,useHLC=True,HLCInterval=1|gs_open_use=False|1500/1500|

计数仅指专项脚本生成的 PAIO、NR 对象或 presentation 的 labels、boxes、current，不含普通曲线。截图取各项独立加载画面。

![指标矩阵](studies.jpg)

![窄屏、主题和大字号](screens.jpg)

![五套配色及背景组合](colors.jpg)

## 验收范围和证据

以下按执行过的检查记录。浏览器夹具使用隔离的行情、告警和交易响应。真实开发服务仅查询业务数据，图表可建立行情订阅及指标需求。未在共享实例创建告警、计划或委托。

|批次|编号|结果及边界|
|---|---|---|
|A1、C1|T01|见性能表。历史响应和绘制代理值已测，开市实时追平未测。|
|A2|T02|mobile-chart-switch.browser 连续切换 20 次，每次仅一个图表且无页面异常。轻量直开无专业库请求和 iframe，重启保留偏好。未做堆对象级监听泄漏分析。|
|A1、A3|T03|真实开发源 EURUSD、USDCAD、XAUUSD 和 BTCUSD，H1、H4、D1 共 12 组 5622 根，普通查询与锁定版本的 OHLC、start、end、chart_time 一致。NY17 日线两种 UTC 起始小时，UTC0 BTC 有周末柱。mobile-light-chart 单测拒绝异源和异版。|
|A3|T04|mobile-light-chart-recovery.browser 注入空历史、异源和迟到响应，确认未渲染错源，重试后切 H4。单测覆盖重叠前插、重复时间、周末缺口和版本不符。专业图完整回归覆盖失败重试。未穷举各来源多页修订。|
|A3|T05|mobile-light-chart.browser 回放连续更新、乱序和形成柱，断开状态后恢复 500 根权威历史，关闭 SSE 后重新订阅。mobile-chart-resume.browser 及前台事件对照通过。休市未实测真实连续跳价。|
|A3、A5|T06|320、375、412 宽度，100%、150%、真实主题开关、横屏和五套配色混合背景与反转。十字线分别调整至 760、680、812 高，核对画布报价包含选价。长按、双指和系统手势真机体验由用户核验。|
|A4|T07|见指标专项。夹具 EXTRA 通用指标直接添加，未知 FUTURE 提供专业入口。85 个消费者、13 个规格、跨批修订、参数长度均有断言。趋势线保存并重启进入计划；跨周末投影、历史修订及无效锚点由单测和 520 根交易图回归覆盖。|
|A2、A4|T08|注入 IndexedDB 写入失败，编辑器保留，重试后重启可读。损坏布局可临时回退再重置。离线冷启和会话失效隔离通过。授权桌面工作区保存和移动操作隔离回归通过。|
|A5|T09|品种搜索、底栏、简报原滚动位置、深链、离线重启和会话失效测试通过。未在手机安装旧 APK 进行升级。|
|B1|T10|夹具创建并编辑价格告警，刷新核对记录数与版本；精确、盘中、近似三类定位及专业 NY17 日线转 M5 通过。缺失引用不冒充精确定位。|
|B1|T11|mobile-trade-location、完整交易浏览器和轻量复盘刷新、引用失效测试。专业图修正初次前插时图形漂移。未逐笔抽样实盘跨月历史。|
|B2|T12|未开启图层时无交易查询，模拟账户显式选择，绑定源可读，错源不能直接取价。单测核对多空均价、券商线和计划目标。分页复用交易页同代校验。部分平仓、撤单及保护修改没有在共享账户发起。|
|B3|T13|取价及双锚点进入草稿，刷新不重放，交易请求限 GET。单测拒绝不兼容来源、价格步长、版本和锚点。未经用户确认不提交。|
|A5、B3|T14|授权完整构建的主图、告警、交易、交易入场预览、长趋势线、大字和取消编辑回归通过。无许可构建验证图表不可用和恢复路径。服务端执行逻辑未变。|
|C1|T15|性能、功能差异、证据边界和回退见本记录。真机不阻塞可选入口。|

![开发行情十字线与指标](cross.png)

## 来源能力和差异

|来源|轻量历史与实时|指标|告警和交易限制|
|---|---|---|---|
|自建 composite|按版本查询，支持实时来源订阅。复盘固定版本不追新|observed_display_v1，已实测|价格告警检查能力，计划还需匹配账户、修订、日历、报价侧与合约|
|历史 history|固定版本只读|observed_display_v1|不作为实时交易依据|
|provider、managed|按来源能力查询与订阅，未在本轮逐源联验|使用服务端严格确认策略|不能绕过自建源限制|
|未知能力|显式临时打开专业图|未知专用类型不绘制内部辅助线|不自动换源|

专业图保留原生工具和工作区。轻量保留独立布局、水平线和双锚点，不能直接运行平台专有研究。订单层按需读取，券商与计划目标分开；无可核实价位时只显示规则摘要。手机使用标准 Lightweight Charts 署名，不向公开构建打包专业授权库。

## 复测

Ubuntu 本机 Docker，Node 22，web 目录下执行 npm run build 或无许可的 npm run build:ui。分别运行 node tests/mobile-light-chart.cjs、node tests/mobile-light-chart.browser.cjs、node tests/mobile-light-chart-recovery.browser.cjs。授权构建再跑 mobile-chart-switch.browser、mobile-chart.browser、mobile-alert-event.browser、mobile-trading.browser 及上述性能脚本。后端 test_chart_indicator_contract.py 共 31 项通过。工作流增加公开构建检查，本地结果与远端 CI 分开。

## 开发实例和回退

2026-12-25，Ubuntu mw-dev，入口 https://192.168.7.232:18443/m/ 。HTTPS 使用本机 CA 验证。两次切换均仅重建 web，前后容器 ID 差异仅 mw-dev-web-1。最终 build-info.json 返回 63cc0a39d94592bd99f9a24333f5613baa55891a、dirty=false。最后提交仅含测试、工作流和报告。

直接使用实例静态资源复测 EURUSD H4，512 根裸 K，13 指标分成 12+1 全部 complete。EMA 与 PAIO 同屏十字线选中 1.06655，轴标与面板相同。本机画线成功。模拟账户与普通图来源不同，切换绑定源后图层开关与账户标识可见。首次图层脚本 11 秒等待曾超时，单独运行并将上限改为 60 秒后通过，不能据此承诺冷启动时延。脚本未记录页面异常或交易写请求。

补充回归 mobile-light-chart-recovery.browser 覆盖前述异常场景、水平线编辑取消与删除后重启、订单第二页和计划分组第二页。夹具在第二轮将 0.1 手改至 0.04 手，撤去挂单和已失效计划，止损从 99 改到 99.50，核对图层列表与均价数量。无许可构建独立执行相同回归。无专业库路径的专业交易复盘仅检查不可用反馈与重试，不能据此证明授权图可用。

回退时先核对运行中 web 的 Compose 配置路径与当前镜像，避免覆盖后续部署。单用户直接在更多页切回专业图。服务回退仅改现行配置中 services.web.image 为保留的 market-watch-web:dev-178ee481，在原项目执行 docker compose -p mw-dev -f "$cfg" up -d --no-build --no-deps web，再核验 build-info.json、移动入口和专业图。单独启停可使用相同项目前缀及 start web 或 stop web。不回退数据库或交易服务。

### 跨月复盘追加回归

授权和无许可两种构建分别执行 mobile-light-chart.browser。夹具使用 120 根日线，实际开始比 chart_time 早两小时，开平仓间隔 96 天，单页最多 27 根。检查至少四次非指标历史读取、成交定位成功和 SMA 数值出现。删除入场柱后重新加载，必须返回「该时段没有可核对的 K 线」，不可报告精确定位。此为合成数据。

![跨月开平仓](trade-month.png)

### 2026-12-26 专项收尾 · d37a5204

专业图保持默认。以下补充取代此前的切图内存结论和本次部署的回退目标。

- 授权版 Chromium 连续切换 20 次，每次回收后轻量图保持 1 个文档，专业图 2 个。修复前最后一次约 182.6 MB，抽出反复初始化的 React 包并清理宿主后，专业图末次约 31.8 MB，轻量图末次约 16.2 MB。末次与同引擎第 3 个样本比较，堆增长不超过 20%，监听器增加不超过 10。见[逐次采样](close-samples.json)。
- 授权和无许可构建的增量测试分别把 48 个事件合并为 5 和 4 次读取，末值 102.48。相同规格共用消费者，删除和关闭后释放。20 次恢复测试为两路请求各注入 180 ms 延迟，确认元数据与行情重叠加载。未重跑完整 560 条性能对照。
- 夹具验证分页期间账户切换、403 清空、部分平仓、挂单取消、止损更新和告警创建响应丢失后沿用请求标识。授权版专业图历史复盘、轻量图跨月定位与缺柱回退通过。无许可版另测异常恢复。
- 开发实例 Web 组合镜像 market-watch-web:hours-20884c51-d37a5204 保留并行 OMS 20884c51，因此 build-info 标记 dirty=true。仅更新 Web。回退前复核当前镜像和配置，按上文 Web 单服务步骤切回 market-watch-web:hours-20884c51-63cc0a39。
- 实例只读复核 EURUSD H4，13 项指标分 12+1 全部完成。模拟账户图层、画线、EMA 和 PAIO 十字线读数通过，三轮脚本均未记录页面异常或交易写入。13 项同屏用于压力检查，窄屏叠加较多时标记仍会重叠。Android 真机由用户验收，真实开市长时间断线追平未验。

[13 项指标同屏](close-studies.png) · [十字线与读数](close-cross.png)
