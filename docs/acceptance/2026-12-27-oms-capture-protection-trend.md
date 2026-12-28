# OMS 回撤捕捉、成交柱保护与趋势线编辑验收记录

2026-12-27，分支 `feat/oms-entry-chart-interaction`。对应[实施方案与原始验收条件](../plans/2026-12-27-oms-capture-protection-trend.md)及[交互原型](../prototypes/mobile-oms-rule-editor-20261227/README.md)。

三个批次均已实现。按高风险变更验收，涉及新增风险的计算、批准格式、券商止损和命令恢复。以下分开记录隔离测试、开发实例只读联验和仍需外部条件的验收，模拟终端结果不能证明真实 MT4 已成交。

## 本次交付

| 内容 | 版本或证据 |
| --- | --- |
| 设计和开发 | 设计基线 `25cff9cf`，方案 `e3edc59e`，后端 `40577b3a`，前端与 CI 专项 `307c2039`，缺柱时保留锚点 `6e26c27e`。后续 `0741ec0a` 只增加测试。 |
| 开发环境 | Ubuntu 本机 Docker，`mw-dev`。原 Web `entry-chart-14b379de`，原交易后端 `cst-2de2f138`。API、trading-worker、oms-gateway 使用 `market-watch-api:rules-307c2039`，Web 使用 `market-watch-web:rules-6e26c27e`，移动壳 `ef7294d9b6fd4439`。 |
| 后端 | 只读挂载源码，用发布镜像运行 `backend/tests/test_trading*.py`。主套件 1,116 项通过，跳过的 48 项在隔离 PostgreSQL 环境全部通过，合计 1,164 项。Ruff 和 Git 空白检查通过。 |
| 前端 | TypeScript、Vite 构建、移动壳资源检查和 `trade-chart-data.cjs` 通过。默认入场、交易主流程、开市、冷启动离线、模板恢复、激活丢回执、续管、保护、平仓、长历史和取价回归通过。运行容器提取的最终 dist 复跑三组新增专项及 420 屏矩阵。 |
| 范围 | 未改 PostgreSQL 14.24 或数据库迁移，未向实盘或真实模拟终端发单，未改交易开关。未在远端运行 CI，未发布生产。 |

## 逐项核对

表内函数均来自 [backend/tests](../../backend/tests)，浏览器开关来自 [web/tests](../../web/tests)。用例标识省略函数前缀 `test_`。输入中的价格、手数和成交回放均为隔离夹具。

### A · 回撤捕捉

| 编号 | 输入与预期 | 实测及证据 |
| --- | --- | --- |
| A01 | 旧 v1/v2，省略或明写 14 和 0.3，既有签名和重放应兼容 | 通过。用 `e3edc59e` 的序列化结果冻结四组签名及摘要，旧模型不产生新字段。核对旧模板、已挂单与原成交保护。见 `test_trading_capture_contract.py`、`v2_capture_order`。 |
| A02 | 买卖 × 盘中或收盘 × 无偏移、默认、自定义，方向正确且收盘相等不触发 | 12 组命令与证据通过。界面夹具中空头参考低点 1.09600，默认门槛 1.09540，ATR20 × 0.5 为 1.09500，关闭后恢复 1.09600。见 `offset_command_and_evidence`、`strict_levels_and_relative_cross`、`capture_entry_buffer_independent_of_legacy_stop`。 |
| A03 | 检验周期、倍数、来源及草稿能力 | 周期 2、200 可用，拒绝 1、201、小数、字符串周期及非正、非有限和超精度倍数。M1 仅模拟且 ATR 周期为 14。特殊源保留旧值，切换后须显式恢复。见 `capture_offset_source_capabilities`、`capture_rejects_invalid_offsets_instead_of_neutralizing_them`、`MOBILE_CAPTURE_GUARD`。 |
| A04 | 独立调整入场、固定或 K 线止损、最大追入、成交后保护 | 通过。入场 ATR20 × 0.5、初始止损 ATR14、最大追入 ATR14 与 H1 保护独立。预算和手数按试算重新计算，执行前复核。见 `independent_stop`、`deadlines_and_chase`、`MOBILE_ENTRY_PREVIEW` 及 X01。 |
| A05 | 换柱、开市跳空、撤改竞态、脱机及恢复，不追已成交订单 | 通过隔离回放。保留首次穿越证据，改撤途中成交不重复开仓。见 `roll_aborted_by_breakout_cancels_original_ticket`、`cancel_race_never_chases_after_fill`、`deferred_capture_freezes_first_source_signal_during_terminal_outage` 和 `MOBILE_OPENING_ONLY`。无真实跳空交易。 |
| A06 | 指标预热、同柱修订、乱序返回、断线或回执未知 | 通过。改动已确认柱或指标依据，派单前阻断。较早的 ATR7 响应不能覆盖 ATR20。开发实例缺数据时清空可执行手数，仍可编辑。见 `capture_ref_revision_blocks_dispatch`、`capture_evidence_allows_later_run_but_not_same_bar_revision` 及 B05。 |
| A07 | 草稿恢复、模板重绑、签名变化、MCP 与手机端互通 | 通过。模板保留规则并剥离旧行情绑定，改变执行依据需重审，旧客户端覆盖写入返回 `CLIENT_UPDATE_REQUIRED`。未触发时也显示入场偏移。见 `offset_contract_and_recipe`、`mcp_capture_draft_roundtrip_and_old_mobile_rewrite`、`untriggered_capture_projects_only_the_entry_buffer`。 |

### B · 成交柱保护

| 编号 | 输入与预期 | 实测及证据 |
| --- | --- | --- |
| B01 | 指定价格、回撤、趋势线分别添加、删除、重加 | 通过。保护默认关闭，选用后仅一条。第 2 次显示「K 线一次保护」，改回 1 显示「成交柱保护」。入场 H1 改 H4 后保护仍为 H1，初始止损保留。见 `MOBILE_CAPTURE_GUARD`、开发实例编辑检查。 |
| B02 | 按实际成交定位有效收盘，核对时区和交易日历 | 通过。NY17 冬令时，以 UTC 表示，09:59:59 成交取 10:00，10:00:00 和 10:00:03 均取 14:00，第 2 次为 18:00。整段维护跳过。时区未知、重复或不存在的本地时间、时间冲突均阻断。见 `guard_uses_actual_fill_and_only_scheduled_closes`、`ambiguous_or_conflicting_fill_times_block_once`。 |
| B03 | 多空、相等或更宽止损、已过目标柱 | 通过。短周期延迟两根仍取原目标。只收紧一次，不改善时保留原价，超过 30 分钟转核对且不顺延，不停掉其他保护。见 `once_uses_original_m1_after_two_new_closes`、`guard_settlement_survives_handoff_and_restart`。 |
| B04 | 原标志与手工规则、继承规则、不同周期同票竞争 | 通过。等价保护拒绝重复，周期和缓冲不同可保留。同票只派发当前合法且更紧的目标，等待快照后再判定其余目标，TP 原样保留。见 `short_frame_scoped_to_once_only`、`workflow_capture_handoff`、`both_ready` 和 `only_wider` 分支。 |
| B05 | 多持仓、部分平仓换票、转交、改名、重启及延迟回执 | 隔离回放通过。按逻辑持仓保存冻结价和消费状态，拒绝、超窗和未知分开处理。仅有成功回执或旧快照时先对账。见 `workflow_capture_handoff` 的 8 组、`guard_settlement_survives_handoff_and_restart` 的 13 组、`reordered_rules_inherit_protection_and_original_r` 和 `handoff_then_partial_exit`。 |
| B06 | H1/H4/D1、模拟 M1，旧计划兼容及中断 | 通过。短周期准入仅扩至一次保护。旧 `protect_fill` 原路径执行，详情只读投影，手工转换提醒 30 分钟窗口并要求重审。距离暂不合法时保留原窗口。见 B02、`protection_not_dispatched_reuses_frozen_target`、`MOBILE_GUARD_PROJECTION`。 |

### C · 共用趋势线编辑器与联合验收

| 编号 | 输入与预期 | 实测及证据 |
| --- | --- | --- |
| C01 | 四类规则选点、重选、取消、回填与原单价取价 | 通过。确认 A、B 后仍须应用。只回填当前模块的周期与两点，加仓手数不变。普通放大图转入编辑仅有一层页面。见 `MOBILE_TREND_EDITOR`、`MOBILE_MANAGED_EXIT_ONLY` 及入场取价回归。 |
| C02 | 十字线重抓、长按、平移、双指和纵轴缩放、横屏与历史 | Chromium 触摸与历史夹具通过。平移不改选点，松开停止连移，520 根长线及跨周末投影按交易柱索引。见 `MOBILE_LONG_LINE_ONLY`、`long_trend_uses_trading_bar_indices_across_weekend` 和编辑器专项。 |
| C03 | 重合或倒序，手填精度错误，区间不全，OHLC 变更 | 通过。拒绝不合法点与非正投影。复现并修复缺柱时已确认标记消失，保留可核验锚点，区间不可靠时不显示本地投影线。接口还会检查交易日历，失败时不能应用。见 `trade-chart-data.cjs`、`trend_preview_checks_account_contract_bars_and_calendar`、`trend_preview_http_is_read_only_and_checks_both_anchors`。 |
| C04 | 跨周期草稿、普通看图、旧回包、离线、账户与版本隔离 | 通过浏览器和接口检查。H4 → D1 → H4 保留原值，延迟 900 ms 的旧结果无效，离线保留图并锁定应用。不同模块独立，撤销账户授权后预览返回 403。未在真机切账户过程中注入系统中断。 |
| C05 | 深浅色、320/375/412、横屏、100%/150%、输入与返回 | 浏览器布局和交互通过。12 种宽度、主题、字号组合，另测 812×375 横屏及 375×430 键盘缩短视窗。使用应用返回事件验证放弃确认。Android 系统返回、真实软键盘、前后台及触摸中断仍需真机验收。 |
| X01 | 回撤、头寸、一次保护、暂停新增、重启和旧执行端 | 隔离 MockTerminal 多空各回放一次。收盘入场 ATR20 × 0.5，H1 保护 ATR14 × 0.3。暂停新增后仍分别收紧至 1.10131、1.09869。每个计划只有一笔入场及一次保护修改，快照核对后重评无新命令。格式 8 读者拒绝已升至 9 的数据。见 `custom_close_capture_with_independent_fill_guard`。未对开发实例实际降级。 |

## 视觉核对

[查看原型与实装并排截图](2026-12-27-oms-capture-protection-trend.png)。左侧为 12 月 27 日原型，右侧使用从开发 Web 容器提取的最终构建和合成数据。实装保留账户页头、完整规则参数、原草稿与审阅流程。保护预设进入同页保护模块，趋势线编辑独立整页。

另用 `mobile-oms-matrix.cjs` 跑完 420 屏并核对文件清单。固定时间和账户夹具后，将本轮改造前 Web `14b379de` 与 `6e26c27e` 的同尺寸画面逐像素对照。固定时钟时仅允许快照时间单调递增，避免持续停在连接中。

- 304 屏 RGBA 完全相同。116 屏有差异，其中 12 屏为缺少历史依据时的取价文案，2 屏可见新增保护预设，12 屏为历史行情图画布的水平位置变化。
- 另外 90 屏中，一处抽屉背景相差 799 像素，其余每屏最多相差 134 像素。抽查未见操作被遮挡。旧版 v2.3 画面仅用于枚举场景，跨版本结果不能解释为零像素差异。

## 开发实例和复验

1. 部署前后逐项核对配置摘要、PostgreSQL 版本、迁移版本和在途命令。先更新交易 worker 和网关，待 `trading_management` 上报格式 9 且网关健康后更新 API，最后切换 Web。最终锚点修复只更新 Web。数据库迁移仍为 `bk70_oms_workflow`，检查时最低执行格式为 1。
2. 经 TLS 入口复核 `/readyz`、`/m/trading`、`/build-info.json`、`/m/shell-manifest.json`。入口和容器内版本一致。交易管理、自建行情接续、OMS 计算心跳正常。实盘执行保持关闭。切换及只读操作前后共 109 个计划、195 条指令，无待派发、执行中或未知指令。
3. 用当前 Dukascopy 模拟账户只读查看概览、计划、订单、历史及聚合归档，拦截交易写请求。EURUSD 回撤自定义、开关恢复、独立初始止损及 H1 保护通过。未提交或修改任何账户计划。
4. 周末最新 H4 数据有未确认柱，M1 截止 12 月 25 日 07:58 UTC 后，日历预期的交易分钟在自建数据中缺失。H4 保留 A 点并阻止错误投影，M1 两点确认后 `/api/trading/trend-preview` 返回 409 `ANALYSIS_INPUT_PENDING`，禁用应用。切回 H4 保留草稿，返回并放弃后父表单无改动。未放宽交易日历和行情质量要求。
5. 在已部署 API 容器，用独立只读会话回放同一自建 EURUSD 数据。H4 截止 12 月 24 日 18:00 UTC，覆盖四模块。M1 截止 12 月 25 日 07:58 UTC，覆盖入场。取连续四根的第 1 和第 3 根为锚点，第 4 根线值均与独立 Decimal 计算一致。错误柱数、错误 tick 被拒绝。回放结束回滚会话。

### 开市后的开发实例实测

北京时间 12 月 28 日，使用当前 Dukascopy 模拟账户的 EURUSD 自建接续行情和开发实例实际页面。[查看开市联验截图](2026-12-27-oms-open-market.png)。测试只编辑本地表单，未保存、批准、启动或发出任何测试交易。

- 趋势线选取 06:08 至 06:12 的五根连续 M1 柱。A 为 06:08 的 1.06926，B 为 06:11 的 1.06928。第 5 根按有效柱索引外推得到 1.06928666…，显示 1.06929。确认两点、点击应用、重开编辑器三次复核均返回 HTTP 200。回填的周期、原始时间、取价字段和价格一致。
- 回撤捕捉以 06:14 收盘柱低点 1.06930 为基准。使用 16 根自建 M1 柱独立计算 ATR14 及向下取整的门槛。0.3 倍为 1.06924，0.5 倍为 1.06920，关闭偏移为 1.06930。页面试算和部署的后端同柱重算全部相符。切至收盘确认仍是同一门槛。添加 M1 保护后缓冲独立保留 0.3 倍，切换入场到 H4 时保护仍为 M1。
- 区分值守动作与测试动作。等待开市期间，12 月 26 日已批准的原模拟计划自动发出一条 EURUSD Sell Stop 指令。06:00:47 收到 EA 预检拒绝 `quote/limits invalid`，该计划停止，未成交。该回执同时覆盖报价、新鲜度及限额检查，不能据此断言点差超限。未修改或重试原单。开市后浏览器联验前后均为 109 个计划、196 条指令，实盘执行仍关闭。

### 复测入口

- 后端只读挂载本分支，在 Ubuntu 本机 Docker 运行 `pytest -q -rs backend/tests/test_trading*.py`。需要隔离服务的 48 项在独立内部网络和临时 PostgreSQL 14.24 上复测，开启 `OMS_MARKET_LOAD=1`，覆盖 `test_trading_postgres.py`、`test_trading_gateway_process.py`、`test_trading_workflow_budget.py`、`test_trading_market_load.py`，48 项通过，9 条 Alembic 既有弃用警告。严禁指向开发库。
- 前端在 web 目录，指定 `MOBILE_TRADING_DIST` 为构建目录。分别用 `MOBILE_CAPTURE_GUARD=1` 和 `MOBILE_TREND_EDITOR=1` 运行 `node tests/mobile-entry-modes.browser.cjs`，用 `MOBILE_TRANSFER_ONLY=1 MOBILE_OVERVIEW_ONLY=1 MOBILE_GUARD_PROJECTION=1` 运行 `node tests/mobile-trading.browser.cjs`。三组均已加入 [CI 工作流](../../.github/workflows/ci.yml)。
- 本机辅助证据位于 `/tmp/mw-chart-prod/rules27/`。后端见 `backend-all-final.log` 和 `pg-final.log`，最终前端见 `deployed-editor/`、`deployed-guard/`、`deployed-projection/` 和 `released-matrix.log`，像素清单见 `final-comparison.json`。实例校验见 `deploy/final-edit.log`、`deploy/final-tabs.log`、`deploy/replay.log` 及 `deploy/safe/`。不归档登录状态、私有配置及许可资源。

### 回退与剩余验证

- 回退先停新规则写入并退 Web，保留识别格式 9 的 API、网关和交易进程。已批准、在途或有存量保护时不得把执行端降到不能理解其版本的镜像，不得手工下调格式水位。异常时暂停对应的新增风险，保持存量保护及对账。
- 真实 MT4 成交、修改止损及回执需要单独联验。开发实例验证了开市后的实际行情与表单，保护执行以隔离模拟终端为证。Android 真机由用户复核。

### 12 月 28 日开市首小时补验（北京时间 06:00–07:00）

模拟 EURUSD 只读核对。MT4 上报和自建发布均为 52 根 M1，时间集合相同。另 8 分钟未上报，无法断定当时没有报价。按实际分钟独立重算 H1 开高低收为 1.06906、1.06999、1.06906、1.06939，与后端一致。以最近 512 根 H1 回放，ATR20 为 0.0009239273，与独立 Decimal 递推一致。0.5 × ATR20 卖出示例入场 1.06859，止损 1.07028，0.01 手价差风险 1.69 USD，未计费用及滑点。最小手数风险 10.01 USD 的对照被 10 USD 上限拦截。无发单。

试算允许 H1/H4/D1 使用有实际分钟、来源确认、无日历冲突的已收柱，注明参考柱收盘时间和稀疏时的有效分钟数。正式指标仍走共享全历史计算。未修改审批、执行或存量持仓规则。上述行情来自开发实例，补丁在本地 Docker 验证。
