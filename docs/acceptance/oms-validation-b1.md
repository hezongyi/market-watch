# R4 开发模拟证据 · B1

## 离线复现

在安装项目测试依赖、Linux Landlock 和 libseccomp 的仓库环境运行 `python scripts/oms_validate.py --suite r6 --format json`。只运行 EURUSD H1 合成双向样例，退出码 0 仅表示这两条路径满足断言。断网 Docker 首次完整运行耗时 5771 ms，峰值 157976 KiB，JSON 5217 字节。进程墙钟 60 秒、CPU 55 秒、地址空间 1 GiB、临时文件单个 64 MiB、报告 2 MiB。关闭命令即停止使用，不注册真实账户或常驻服务。回退时移除模拟模块、脚本和镜像内合成适配器，恢复时钟及两处行情入口。无业务数据迁移。

- 真实调用顺序为 service.save_plan、workflow_actions.preview/start、management.tick、bridge.dispatch、MockTerminal.execute、bridge.receipt/sync、positions.settle_broker_exits、finish_flat。虚拟端提供合成行情、时间、账户心跳和券商。订单先参与下一笔行情撮合，后续快照由 OMS 自行核对。
- 2026-10-06 09:00 UTC 起两条路径各三票 0.01 手。多头 1.10200 → 1.10210，空头 1.09800 → 1.09790。换柱三次修改，触价三票成交，再各修改三票保本。止盈后各三次券商平仓核对和一次计划结束。假定固定点差 0.00010、零费、零延迟。结果不证明 MT4、真实授权及通知投递可用。
- `backend/tests/test_oms_lab.py` 覆盖快照不刷新报价、周末、时间倒退、重启幂等、双向挂单与止损、拒绝缺失隔离条件、重复执行和删除保护等反例。连同 test_trading_watch_r6.py 首轮 44 项通过，后补的两个重启用例单独通过。尚需完整重启、故障恢复、时间跳跃对照与容量测试。

## 开发实例只读抽查

2027-01-01 在 mw-dev 使用只读事务查询最新已发布历史版本。EURUSD、USDCAD 均为 ny17，版本声明范围 2020-12-31 22:00 至 2027-01-01 00:14 UTC。仅核验 2026-12-29 UTC 当日 M1 数据块，分别有 1438 和 1432 条，相对 1440 个自然分钟少 2 和 8 条，未把缺口视为休市。字段为 timestamp、OHLC、volume、complete。quotes 表按品种只留单点，未查到连续双边逐笔历史、历史点差及两个品种的账户最低收费配置。不能据此断言实际零费用。没有逐笔证据时同柱先后无法判定。

## 前端核查

离线预览提交 811b4bbf，按 web/tests/oms-preview/README.md 构建。开发模拟及历史复盘分别进入，使用固定样例，无真实写入。TradingPage 的账户和计划读取、TradingSession 与本地快照需按环境隔离。trading.ts、TradingPlanList、CompletedPlan、PlanHistoryPanel、LinkedOrderSheet、OrderChart、TrendLineEditor 等直接请求需改由会话注入。planBars 的 Date.now、定时拉取和翻页上界需使用虚拟游标。页面连接状态的现实计时须与业务时间分开。已验证 CandleSurface 合成供数，正式画线、指标与跨周期验收仍待完成。

## B2 交互测试

开发实例专用环境变量 `ALERTS_OMS_DEVELOPMENT_SIMULATION=true`，默认关闭。登录后从「更多 → 闭市模拟」或 `/m/simulation` 新建空白账户、做多或做空草稿。进入详情审阅后点「模拟启动」，展开模拟控制，选择目标票，两次下一柱，再依次推进入场、保本、止盈。关闭开关可退出试用，回退旧镜像保留 bk71 表，不降级删除证据。

- 共用源为 TradingPage，组件树通过 TradingEnvironment 获取交易客户端、报价和时间。虚拟入口有独立路由基址，交易会话无正式账户缓存。CI 执行 web/tests/oms-environment.cjs。正式 R6 浏览器回归和金额格式测试在本机 Docker 通过。
- 390 像素浏览器在内部网络使用独立 SQLite API 和合成登录，未连接 mw-dev。多空均完成 2 次换柱、三票成交、分票保本、全部止盈。第一次做多暴露结束详情未接历史，补上后做空计划显示余仓 0、余单 0、已实现 17.40 USD。样例批准使用虚拟时间，期间仅请求 session 和 simulations。截图保存在本地 artifacts/v215/out，未用作开发实例验收凭证。
- test_simulation_sessions.py 在同一会话跨进程恢复，每一动作复查原幂等键，检查真实业务表为空，结束后清空检查点。与隔离测试及原交易 MCP 测试合跑 29 项通过。仅凭这些测试尚不能判定所有 D 项通过。

## B3 快速验证阶段记录（尚未签收）

2027-01-01，本机 Docker，EURUSD H1 合成多空样例。路径为新建计划审阅 → 验证计划，或计划管理 → 验证计划。在计划页更多操作 → 计划验证记录重新打开。报告不提供下单入口。恢复旧镜像时保留 bk72 存储。

- 后端 `pytest backend/tests/test_validation.py backend/tests/test_oms_lab.py backend/tests/test_simulation_sessions.py backend/tests/test_trading_mcp.py` 首轮 33 项通过。独立审查后增加并发限制、来源检查、过期快照拒绝及字段白名单，单跑 test_validation.py 共 4 项通过。已覆盖当前挂单或持仓冻结、非样例行情标识、逐票保本及平仓核对、只读授权、原计划不变、重复提交、撤权拒读。使用真实隔离子进程运行合成输入。
- 前端 `npm run build:ui` 和 `MOBILE_WATCH_R6=1 node tests/mobile-trading.browser.cjs` 通过。合成接口验证从计划管理提交、轮询、展开场景和从记录重新读取。截图位于本机 artifacts/v215/out/check3/watch-validation.png。浏览器使用合成响应，尚不能证明开发实例接口联通。
- 尚待完成候选保护、账户多计划占用、图表、极端轨迹、留存和性能等专项。缺少可独立核对的 ATR 序列时不宣称改价正确。未触及真实账户交易或外发通知。

### B3 复核增量

- 审阅中的持仓保护候选只在隔离副本执行原有 preview 和 apply。合成三票止盈从 1.10800 调到 1.10900，副本在新价结束，原计划仍为 v1、原票 TP 保持不变，v2 未批准。当前票据之外另放一张模拟票，校验额度和票数保留且未复制该票号。
- 复用 CandleSurface 和页面时区显示逐事件轨迹，按票选择，报告时间轴可定位平仓。浏览器合成截图位于 artifacts/v215/out/check4/validation-chart.png。现况检查与模拟结论分列。
- 独立审查反馈已处理过期版本、来源选择、券商限制、冻结字段及并发闸门。临时目录同用户最多同时运行两个隔离子进程。仅在读取或操作时检查闲置，30 分钟暂停。运行输入保存 7 天、完整轨迹 30 天，过期后按提交触发限量回收，保留结论和原因。执行前后均复核源账户授权。
- 本机隔离回归 test_validation、test_oms_lab、test_simulation_sessions 合跑 13 项通过。新增过期回收和启动回执查询后，test_validation 与 test_simulation_sessions 复测 6 项通过。test_validation 与 test_trading_watch_r6 合跑 43 项通过。各轮有重叠，不累计作验收数。首次快速演练约 14 秒，复用首挂后账本快照后两次单测约 7.1、8.4 秒，仍超过预期，未作为开发实例 P95 签收。

### B4 故障演练阶段证据

2027-01-01，本机 Docker。通过报告二级操作选择「异常演练」，账户演练从计划验证记录进入。开发命令为 `python scripts/oms_validate.py --suite fault --side sell` 和 `python scripts/oms_validate.py --suite account`。默认不连接交易实例。回退前端和 API 即隐藏入口，保留验证表。

- 本机 PostgreSQL 14.24 独立临时数据库上 test_trading_postgres.py 共 45 项通过，有 9 条 Alembic 配置警告。测试包含 bk72 迁移、并发槽位及过期回收。报告图表和原 R6 交易页浏览器测试再次通过。
- 隔离多空样例覆盖 F02–F11、L06、L07 的主路径。F12 另用已持仓候选，审阅后外部平仓使候选失效。尚未逐项验证所有故障变体、运行性能和恢复通知。
- 同一虚拟账户五计划、两个品种。五份各 6 USD，账户上限 25 USD。初始 12 张票共 24 USD，换柱 24.90 USD，逐档成交仍为 24.90 USD。独立跳价分支让三张 0.01 手挂单从 1.10200 越价到 1.10210，风险达到 25.20 USD。账户 CLI 应返回 1 并保留该异常，不能据此认定真实券商保证最大损失。另测未决一笔时阻塞派发，回执恢复后逐票核实归属。自动测试 test_joint_competition_and_gap_are_separate 通过。
- 将五计划样例账户上限改为 400 USD，冻结已挂单状态，再恢复至另一份隔离账本。三项联合场景都可运行。证据在本机 artifacts/v215/restorejoint.log、levels.log、testjoint.log，尚未替代开发实例验收。

### B5 首轮历史证据（部分，未签收）

- 手机从计划管理或已结束详情进入「历史复查」，可选择近 7、30、90 天或自定区间。原始事实按观测时间读取，发生时间另列。指定版本推演绑定原行情版本，禁止用当前快照代替历史合约。Agent 使用 trading_replay_plan 和既有报告读取接口。
- 隔离 PostgreSQL 用例 test_history_review_freezes_only_observed_events_and_never_dispatches 验证截止边界、重复提交、异常载荷、零交易指令。test_oms_history.py 用合成连续双边报价验证三票成交、未触发、缺 Ask、截断未来前后持仓一致。事实诊断仅对原始拒绝和可识别的价格错误作确定判断。
- 现有发布行情只有分钟柱时，报告列覆盖范围、非连续区间与首末样本。双边执行器目前只有隔离测试输入，未接入可证明连续性的真实逐笔来源。尚无用户历史漏单结论，跨端比对、全部 H 项与性能仍待验。
- 回退使用前一应用版本，保留 bk72 和记录。无交易参数或原始订单变更。

### B6 首轮交互及独立审查回修（部分，未签收）

- 手机更多页和轻量图表工具进入同一历史复盘工作区。复用 TradingPage、CandleSurface、交易记录与同一个模拟客户端。当前只开放明确公共范围的 EURUSD、USDCAD 纽约收盘日历 Bid 分钟柱练习，默认 USD。历史客户端无手工改价、交易启动、真实桥接或通知出口。
- 隔离 API 和 Playwright，390×844 合成分钟柱。新建于 2026-10-06 17:00 UTC+8，单步 H1 至 18:00，四标签切换，暂停及结束后各重载一次，事后对照从 17:00 重建。截图保存在本地 artifacts/v215/out 下的 home6、chart6、moved6、paused6、ended6、results6、branch6。截图只证明合成交互。
- 只读独立审查后，已限制历史来源并在缓存读取和写回前复核，补上暂停及结束重开，按截止时版本和逐票归属核对，F12 复用外部平仓前的原始审阅申请。L04 五份中四份有初始挂单，第五份缺竞争或阻断证据，降为无法判断。L07 的跳价超额仍为失败，正式交易规则未改。
- 仍需验证真实历史、草稿与图表联动、不同币种、连续报价交易、更多播放模式、指标、绩效和分支对照。本批回退使用上一应用版本，保留会话表和原记录。
