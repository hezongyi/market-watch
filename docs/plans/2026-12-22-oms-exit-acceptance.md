# OMS 平仓规则验收记录

2026-12-22 · [方案](2026-12-22-oms-exit-rules-followup.md) `b189811f` · 基线 `07d8e08d` · 功能提交 `34935013`

## 验收范围

本轮按高风险交易执行变更验收。执行、行情、移动端分别独立审查。修订覆盖执行截止、审批竞争、重新派发、部分成交核对、跨版本记录、行情生效边界、草稿恢复及重分入口。开发集成版额外保留原有交易菜单改动 `b1f86e1d`。无数据库升级，无生产操作。

| 批次 | 检查内容 | 证据与边界 |
| --- | --- | --- |
| E1 | 空计划、先后加入和一次加入两票、反弹继续处理、旧规则命中时阻止扩围 | `test_join_then_exit_once_on_rebound` 和 `test_group_approval_races_latched_order`。参考仓按逻辑持仓绑定。新建、调整、托管共用规则编辑器，保留逐笔和券商 TP 路径 |
| E1 | 三类条件、数量、执行窗口、模板、返回 | `mobile-entry-modes.browser.cjs` 覆盖价格、回撤、时间、ATR、独立窗口、趋势线草稿、原仓三分之一和共享分批。模板重新绑定，旧客户端不支持新语义时拒绝改写 |
| E2 | 持续观察、重启后按首次证据处理、全平抢先、保留保护 | `test_latched_drawdown_during_outage`、`test_full_exit_preempts_second_portion_ticket`、`test_expired_reservation_keeps_independent_protection`。在途指令继续核对，禁止用后续报价延长窗口 |
| E2 | A 成交、B 拒绝或未发，单独重审、审批并发、价格偏离、外部平仓 | `test_retry_only_failed_leg` 和 `test_concurrent_portion_reapproval`。拒绝后只补失败票，合计 0.23 手，余 0.47 手。外部清仓中断该份。已核实余量才能重审，无法确认来源或保护时继续阻止 |
| E2 | 按余仓重分、部分交接冲突、管理权转移 | `test_approved_reallocation`、`test_competing_position_transfers`。手机调整时勾选「按余仓重分，替换原分批条件」并添加新条件，批准前保持原版。后端处理已用条件和分配代次 |
| E3 | ATR 双向对齐、确认柱缺口、首个命中、第 5 根收盘附加 R、趋势线 | `test_freeze_atr_once`、`test_close_replay_waits_for_gap_then_uses_first_match`、`test_confirm_fifth_bar_only`。0.49R 触发，0.50R 结束且不占份。浏览器检查 520 根历史柱及周末缺口。SMA9 沿用逐组合准入，未新增授权 |
| E4 | 2.9R 未启动、峰值 3.6R、回落至 2.6R、反弹、超窗 | `test_latched_drawdown_during_outage` 覆盖全平、固定手数、比例、整组及分批。保护与盈利回撤各自保存状态。详情读取自建行情侧的观测值 |
| E5 | 手机、HTTP、MCP、PostgreSQL 并发与恢复 | `test_trading_mcp.py`、`test_all_first_three_permutations` 的 60 个顺序、`test_two_workers_compete_for_last_portion`、`test_shared_portion_restart_and_journal_recovery`、`test_v23_upgrade_and_application_rollback_preserve_legacy_evidence`。两票分三份依次平 0.23、0.23、0.24 手 |

## 两轮开发实例 Demo

实际 MT4 联验版本为 `27c83d29`。仅使用新建 USDCAD 模拟订单，每轮两笔各 0.03 手，带券商 SL 和 TP。五条条件共用三份，每份两条指令。下表时间单位为秒，自信号时间起算。成功时间取 command_succeeded 事件。

| 授权 | 同轮预留 | 逐条派发 | 逐条成功 | 核对结果 |
| --- | --- | --- | --- | --- |
| 30 秒 | 2.357 | 2.631、11.604、19.145、28.091 | 9.474、18.108、26.343、36.954 | 2/3 份。第 4 条超窗后完成核对，未派发第 5、6 条。剩余 0.02 手另经授权处理 |
| 90 秒 | 2.841 | 3.342、11.739、20.607、29.719、37.775、41.002 | 10.325、18.900、27.745、36.376、39.377、42.605 | 3/3 份。六次派发，已平 0.06 手，零余仓、零待核对 |

第一轮计划 `4be99e18-d3a8-4cb1-8a0c-a007bc316eb9`，余仓处理 `6c31162b-9775-4e4a-9331-85fdf56a679a`。第二轮计划 `40ffbfd6-a9fd-4221-b23d-68d71cc12c65`。未操作原有 EURUSD 模拟持仓或实盘持仓。样本只说明六条指令可能超过 30 秒。90 秒供审阅参考，实际授权不会自动延长。

两轮登记时间分别为 2.575、11.434、19.115、28.036 秒和 2.954、11.642、20.564、29.699、37.576、40.898 秒。第一轮第 4 条命令更新于 36.925 秒。原计划在增加交接快照功能前已转交，交接前的汇总取当时只读记录。旧计划不回填推算快照。新增历史快照断言后单跑 `test_approved_reallocation` 四例均通过。

## 部署核验及未验项

Ubuntu quant-server 上的 mw-dev 已更新至集成提交 `49973a43`，用 `mw-dev status`、`mw-dev up`、`mw-dev stop` 管理。开发入口 https://192.168.7.232:18443/m/trading 使用本机开发 CA 验证返回 200。API 和 Web 构建标识一致，readyz、移动清单返回 200，交易 worker 启动后无错误日志。数据库版本 140024。两账户 EA 与券商在线，无未决命令，实盘执行仍关闭。

最终版本只读复查了前述指令、余票和汇总，未重复开仓。第一轮四次成交，接手版本两次成交。第二轮完成三份，核实余量为零。并行浏览器运行中模拟报价曾过期，主流程独立复跑通过。未放宽新鲜度校验。

开发阶段技术验收通过。Android 实机由用户手工确认，当前没有新版本实机证据。单票补执行并发、抢先平仓和断网恢复使用隔离测试，未在真实 MT4 上主动制造故障。尚无所有中断与换票组合的逐一实机复现。未运行远程 CI。

## 回归与回退

- 隔离 Docker PostgreSQL 14.24，显式提供 `TRADING_TEST_POSTGRES_URL`。运行 `python -m pytest -q backend/tests/test_trading*.py`，494 项通过，9 条弃用警告，无跳过。截止专项覆盖第 29 秒派发、31 秒核对和第 30 秒拒绝新派发。
- Web 使用 Node 22 全量构建，触屏 Chromium 按 320、375、412 px 检查深浅主题、大字、系统返回和表单恢复。不同场景分开覆盖，未逐一穷举所有宽度和主题组合。
- 回退先关闭新规则的创建和审批入口，保留兼容 API 和执行器。按账户检查活动版本、分批预留、回撤峰值、命令日志、余票及 SL/TP。先核实未知结果，再交接或结束管理。只在确认无新语义依赖后回退执行器。保留数据库与卷，禁止重放已成交指令。
