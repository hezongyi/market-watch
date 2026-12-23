# OMS v2.5 值守流程验收记录

对应 [五阶段实施方案](../plans/2026-12-23-oms-v25-workflow.md)。本记录区分实测路径与尚缺的组合证据。单项用例通过仅证明该用例的条件。

## 开发实例与独立复审

从 v2.4.1 开始，B01–02 的摘要投影和分页见 93f57083，B03 组合启动和幂等收据见 0d17a4b6，B04–B10 的接管、控制、协调、监督、调度和复盘见 2ff3c33d。bbf57500 优化投影，6eecc12b 补齐无成交历史、交接数量和可核对的风险。隔离 PostgreSQL 14.24 和开发库均未升级大版本。开发实例从 bk69 迁移到 bk70_oms_workflow，停止旧执行器后才启动新执行器。验收构建 a525efd4 包含并行更多页改动。

独立只读审查先后检查了审阅版本绑定、旧拆票控制、撤单被拒后抢先成交、执行器能力。四条原复现路径复审无阻断受限模拟联验的问题。心跳不能证明不存在旧进程。回退时应首先停止新授权、核对在途及持续管理计划，保留兼容的唯一执行器，不降级或删除证据表。

## 开发实例模拟终端

限当前 Dukascopy Demo、EURUSD、每次 0.01 手。首笔短期限挂单被拒，未生成票。30 分钟挂单 34715422 开立及撤销均获券商确认，短暂结果未知时以原命令核对。市价多单 34715424 成交 1.06836，初始 SL 1.06636，预算 3 USD。接管期间自建分钟数据延迟，恢复后 SL 收紧至 1.06686，随后自动平仓，修改与平仓均有 broker_verified 证据。两票无剩余，原 0.08 手未变。测试计划作废归档，三组恢复为 2、1、17。未操作实盘，未向生产发布。

## 验收矩阵

下列测试文件均位于 backend/tests，省略 test_trading_ 前缀。浏览器脚本在 web/tests。表中“待补”项目尚不能签署完整验收。

|编号|可复查证据与范围|
|---|---|
|A01|workflow 的 summary_paging 检查三组、游标、快照变化、排除直开和归档|
|A02|workflow 与 planPresentation 验证状态优先级，待补独立 R 价及多票进度的全端逐字段比对|
|A03|mobile-trading.browser 和 mobile-entry-modes.browser 覆盖断线、账户切换、下单及历史。应用内切换通过，整页重载延迟超标，见下文|
|A04|workflow 的 combined_activation_and_recovery 对组合启动注入失败，entry_modes 测独立批准与延后启动|
|A05|组合启动重放、暂停前凭证失效，postgres 并发提交。浏览器模拟响应丢失后重载，从 IndexedDB 取原请求，核对一次且仅启动一次。未模拟 Android 强杀|
|A06|entry_modes 离线启动、过期、禁止补发，candle_capture 断线冻结参考信号|
|A07|handoff 手工接管及余票、模拟终端保护修改和清余|
|A08|candle_capture 双向成交后修订与撤单抢成交分项验证，workflow 的 fill_wins_against_reviewed_replacement 验证审阅后抢先成交令替换失效|
|A09|handoff 的 remainder_transfer、postgres 的 concurrent_portion_reapproval 覆盖已用份数与修订竞争|
|A10|entry_modes 的 cancel_rejection_before_fill_snapshot 经桥接重复送入两次拒绝，再同步成交快照，只开一票|
|A11|workflow 的 until_flat 和 entry_modes 到期回查，补测三类截止 T−1、T、T+1 毫秒，九项通过|
|A12|暂停和保留原截止、解除、候选撤回，expired_holdings_renewal_rejects_old_page 验证原持仓续管后拒绝旧页，浏览器单独验证到期续管|
|A13|postgres 的 competing_position_transfers 及 handoff 的 atomic_external_batch|
|A14|group_execution 的 group_partial_waits_for_tighter_protection、postgres 的 two_workers_compete_for_last_portion|
|A15|postgres 的 result_lost_and_process_restart_never_dispatch_again、shared_portion_restart_and_journal_recovery|
|A16|workflow 的 issue_thresholds_and_recurrence 实测 59/60 秒、119/120 秒、恢复和复发。未向外部发送测试提醒|
|A17|postgres 的升级及回读、workflow 的 worker_capability_fence，未对开发库执行逆迁移|
|A18|workflow 的 five_second_stall_and_lost_wakeup 真实阻塞 5 秒且禁用唤醒，正常账户连续扫描间隔低于 2 秒。提交到评估的实测见下文，candle_capture 的 workflow_same_h4_input_reuses_confirmed_atr_for_sixty_seconds 覆盖同输入 61 次检查，长时间实际行情负载未测|
|A19|order_links 的 cancelled_pending_reference_is_not_a_fill，撤单和已平仓计划分别核对|
|A20|candle_capture 的 workflow_capture_handoff 多空镜像，MockTerminal 配合时钟和行情替身，0.10 手首仓、一次保护、修订、0.05 手加仓、清余与归档。两次清余之间重开持久模拟终端并用只读 MCP 核对摘要、详情和历史。服务进程重启由 A15 分测，未串联手机全程|

## 性能与回归

隔离库 workflow_budget 每种规模三轮各 100 次，20 笔数据库投影 p95 分别为 13.10、17.32、19.99 ms，500 笔为 185.01、169.70、188.06 ms。均为 8 条 SQL。上述数值不包含网络和客户端渲染。

交易测试和 publication_wakeup 共 624 项通过，9 条 Alembic 配置弃用告警。覆盖补充的风险计算、真实回执入口与阻塞测试。移动端 420 帧矩阵生成成功，12 月 18 日视觉基线与当前页面存在版本差异，不能据此认定逐像素一致。

## 第二次部署复核

开发构建 dc95b401 在 ab3e4c85 的更多页功能上叠加 6eecc12b，四项服务的环境变量逐项检查无变化。先停交易执行器，更新 API、交易执行器、通知执行器和 Web，刷新 nginx。重启后首次读到桥接离线和快照过期，随后模拟账户自主恢复，实盘保留 ACCOUNT_DISABLED。没有再次发单。只读回查挂撤、被拒及接管清余计划均能按作废记录查到，前两者无成交。默认排除作废，对照查询已实现订单数均为 24，直开来源记录仍可追溯。

本机经开发 HTTPS 地址认证，按模拟账户串行读取 plans/summary，每轮 100 次，间隔 150 ms。20 条可见计划，含应用响应、网络与客户端解码。p50 / p95 / 最大值如下，单位毫秒。

|轮次|p50|p95|最大值|
|---|---:|---:|---:|
|1|61.67|117.82|377.44|
|2|78.64|207.98|456.33|
|3|82.71|150.28|284.21|

移动端构建、mobile-trading-format、mobile-plan-presentation、mobile-entry-modes.browser、mobile-trading.browser 均通过。最后一项曾因刷新手势未加载新增 SILVER 失败，改用等待页面稳定后触发账户读取，仍断言缺价、持仓估值、实时报价三个状态。浏览器回查可用 MOBILE_REOPEN_ENTRY_ONLY=1 MOBILE_START_RECOVERY=1 复测。

## 增补验证

- 2d613b37 复用修订页的 1R 算法。多空参考价与未知风险基准有独立测试。旧持仓只读核对显示 EURUSD 空单 0.08 手，开仓 1.06953，SL 1.07500，原始风险 43.76 USD。原计划上限 10 USD 不会平掉已有仓位，严格收紧仍允许。该仓位不属于本轮测试。
- ccaa1602 针对未发首仓、加仓、到期持仓分别跑三个毫秒边界，9 项通过。模拟时钟同步推进报价、快照与运行心跳。39aba955 多空两项联动测试通过。上述补测单独运行，不累加到 624 项。
- 1c6ce159 在独立 PG14.24 提交合成有效快照，真实 LISTEN 和工作循环处理。三轮各 100 次，计时从提交前开始，到 tick 入口为止。p95 为 62.21、64.28、60.88 ms。每轮第 51 次省略通知，三轮最大值为 993.60、999.36、976.63 ms。该测试覆盖调度开销，不含指标计算及 MT4 回执。
- 浏览器使用 375×812 合成账户，先加载一次，再令交易 API 不可用。从触发导航到缓存账号可见后一帧，三轮各 100 次。MOBILE_WORKFLOW_CACHE=100 与 MOBILE_CACHE_SWITCH=1 应用内切回交易页 p95 为 134、122.3、122.7 ms，达到 300 ms 目标。仅指定 MOBILE_WORKFLOW_CACHE=100 的整页重载 p95 为 426.7、641.1、639.6 ms，未达标。后两轮和切换测试有并发。更早禁用静态资源缓存的重载 p95 为 786.7、607.1、606.7 ms。未以模拟浏览器数据替代 Android 真机测量。

## 变基前部署与当时未签项

开发镜像 workflow-2d61，构建树 3f586aa0，业务代码对应 2d613b37，保留并行更多页改动。更新时无在途及挂单。更新后 API 健康，Web、交易与通知服务运行，模拟账户无阻断。摘要和详情一致返回原空仓 1R 保本触发价 1.06406，快照新鲜，止损覆盖 1/1。实盘仍关闭交易。本轮两张测试票均无残留。

尚不签署全量验收。整页重新加载超时；候选替换与抢成交的同刻竞争、续管与旧页的组合、持续 H4 指标重复计算、故障通知全链路、完整手机与服务进程联合重启仍缺专项证据。未运行远端 CI，未做生产部署、合并或版本标记。


## 更多页基线合入与独立复审

原 19d7dc98..5ab6a647 的 14 笔提交变基到 ui/more-page-optimization 的 86fc2196 上。git range-diff 对照 86fc2196..74bd24f2，全部为等价补丁。上文的旧哈希仍指当次验收构建。

- 74bd24f2 增补了 A08、A12、A16、A18。通知测试覆盖短窗口、模拟 HTTP 503、恢复关闭过期重试、独立检测全部交易角色停机与恢复。没有向外部渠道发送消息。
- 5dfb8f36 在交接和解除审阅中包含来源控制状态。两仓转出一仓时，来源停止加仓后旧预览失效，两仓仍在原计划。刷新审阅后才允许转出，另一仓的规则仍能执行。暂停新增不关闭在管保护，并保留独立的恢复动作。MCP 读写响应均过滤手机专属操作，未修改原幂等结果。
- 隔离测试 test_pause_cancels_resting_entry_before_deadline 10 个参数通过。包含旧版行为、新版重审、重连、到期、V1 已撤后 V2 取消、撤单回执缺量、仅历史缺量、已确认后发现缺量，以及两种撤单后迟到成交。两种迟到成交均验证实际派发 modify。无外部交易。未将已排队但未送出的撤单过期视作撤成。
- 4e9e49a7 启动和恢复按钮使用服务端可用性。持续授权模板须重新选择管理期限，浏览器验证留空时没有保存请求，选择 7 天后没有沿用持续授权。移动端构建、格式、计划文案、入场流程、丢失启动响应后原键恢复、到期原持仓续管均通过。
- 第一轮变基对照以 86fc2196 和中间验收树分别生成 420 张 PNG。RGBA 完全一致 211 张，209 张存在差异。按场景检查最大差异，主要布局变化为历史计划的作废筛选和接管时的持续授权，另有动态图表和时间文字。没有替换已批准的基准图。最终构建需另外核验。
- 本轮首次完整后端回归 675 项通过，9 条 Alembic 弃用警告。迟到成交及历史数量补丁后已另行启动完整回归。开发实例仍停留在上一轮已验收构建，未用新修改操作任何账户。
