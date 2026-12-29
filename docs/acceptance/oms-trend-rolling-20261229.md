# OMS 趋势线滚动挂单验收记录 · 2026-12-29 UTC

[实施方案](../plans/2026-12-29-oms-trend-pending.md)第七批尚未签收。基线 03d21bc7，初次联验 2c023457，补充测试 f461c2c2，故障修复 d4c5f798。本轮获准关闭共享实例实盘开关及进行限定模拟交易。已部署开发实例和 Demo 终端。未发布生产，未操作实盘订单。

## 验证范围

- 隔离源码 2c023457 的 backend/tests/test_trading*.py 三分片分别通过 587、578、48 项，共 1213 项。最后一组启用 OMS_MARKET_LOAD=1，使用隔离 PostgreSQL 14.24，9 条 Alembic path_separator 弃用警告。临时日志 /tmp/oms-2c023457-{0,1,2}.log。
- [滚动专项](../../backend/tests/test_trading_trend_pending.py)补充测试提交 f461c2c2 共 46 项通过，含双线程独立事务。与全量回归重叠。使用模拟行情、快照、命令与回执，部分用例替换行情和投影函数。复跑需设置 PYTHONPATH=backend:. 和指向独立 *_test 库的 TRADING_TEST_POSTGRES_URL。变更 Python 文件 Ruff 检查通过。
- npm run build:ui 和完整 npm run build 通过，有分块体积提示。[浏览器脚本](../../web/tests/mobile-entry-modes.browser.cjs)使用 MOBILE_TREND_EDITOR=1，分别打开及省略 MOBILE_ROLLING=1，覆盖新旧两条路径。[滚动界面截图](oms-trend-rolling-20261229.png)。未验物理手机和远端 CI。
- 重点回归另跑 359 项通过，与上述覆盖重叠。验收镜像 market-watch-api 和 market-watch-web 均为 oms-rolling-2c023457。断网容器导入 API、交易值守和网关，核实格式 11。Web 核实首页、图表资源清单及手机壳版本。两镜像均核实源码标识。首次 Web 构建缺少授权图表库，从本机主工作树复用后重建通过。已停止本轮隔离 PostgreSQL 容器。
- Windows 临时目录独立编译 EA 1.115，MetaEditor 0 错误、0 警告。Linux 以临时解包的 GCC 11 通过 adapters/mt4/ea/tests/expiry-clock.sh。编译未加载到终端。
- 规格与执行安全分轴独立静态审查三轮。整改涉及换票后首仓身份、风险抵扣、排队跨柱复核、末次报价、撤单重试、同票改价期限、错过终态和失效观察断档。随后两轮增量复核发现旧端误收改价和持续拒撤重试风险。2c023457 增加独立能力位、恢复条件与每票一次自动重试上限。两名审查者均确认对应 P1 解除。

## 逐项证据

表中“部分”表示列出的检查已通过，末列仍待验证。专项用例名省略 test_。旧功能回归位于 backend/tests/test_trading_*.py。

|编号|进度|证据|待验|
|---|---|---|---|
|T01|部分|新旧浏览器路径、rolling_template_and_independent_invalidation|历史草稿全流程回存|
|T02|部分|invalid_rolling_combinations、http_legacy_cannot_remove_rolling、MCP 回归|逐种非法组合跨接口重放|
|T03|部分|rolling_gate_and_rollback 验证格式 10 拒读 11、网关缺失阻断|混合进程交错启动|
|T04|部分|rolling_projection、closed_period_projection_and_binding 覆盖四向、斜率、停市间隔和向上取整|真实周末、ATR14/20 全组合|
|T05|部分|缺柱、修订高点拒绝，entry_signal 回归|稀疏 M1 来源更换与连续恢复|
|T06|部分|rolling_budget 复现 5.16/5.56 USD，rolling_preview_fixed|跨币种动态止损各 shift 对照|
|T07|部分|workflow_budget 和组风险回归|两个滚动计划争最后额度|
|T08|部分|rolling_supervision、rolling_workers_serialize 验证一次派发及改价，C 同票改价，G 水平线持续观测无重复开单|多周期组合|
|T09|部分|fixed_roll_cancel_barrier、rolling_supervision 覆盖撤单屏障和成交接管|同柱极值换量与改价成交并发|
|T10|部分|PG 双事务仅生成一个命令，gateway_process 回归|断线乱序叠加瞬时平仓|
|T11|部分|management、workflow 回归，模拟人工改价后停止自动操作|暂停换版组合|
|T12|部分|原生期限变动阻断、时钟测试和宽点差回放|券商冻结区与跳空|
|T13|部分|rolling_supervision 的 missed 分支、首次越价无追入|静止报价跨柱等待恢复|
|T14|部分|independent_invalidation、touch_gap_is_sticky|失效撤单和成交同刻|
|T15|部分|320、375、412 px 深浅色及旧编辑器手势回归|真机返回恢复及重复提交|
|T16|部分|rolling_supervision 换票后只创建一次保护，真实手机网页展示试算和挂单、时间线及 F 成交平仓|加仓与多次退出串联|
|T17|部分|current_generation_and_environment 同输入切换环境，PG 账户证据回归|双账户同时切换完整预算链路|
|T18|部分|stop_chase_evidence 覆盖边界、超窗、超限返回、换代、缺能力及断档|EA 末次报价变化动态联验|
|T19|部分|首挂、同票改价、主动撤单、截止撤单、自然成交及接管平仓均已核实，详见下方券商记录|券商独立自然到期，未关闭 OMS 保护来制造此情形|
|T20|部分|entry_modes、capture、workflow、格式门禁回归，移除准入后可撤票，遇成交继续保护|全部历史类型跨版本长测|
|T21|部分|四向目标 1.06690 / 1.06810、无偏移、独立 D1 失效|夏令时及双向 Limit 当前柱 SL|
|T22|部分|预算与撤换回归|临界额度抖动、每代费用与 TP 对照|
|T23|部分|rolling_supervision 过期未派发重算|A→B→A 叠加暂停换版|
|T24|部分|fixed_roll_cancel_barrier 宽点差、旧报价，refusal_recovery 验证休市、冻结与许可恢复，拒撤仅重试一次，未知回执不重试|截止后真实拒撤及恢复|
|T25|部分|新票成交一次接管、PG 成交关联修复回归|截断历史及复用票号|
|T26|部分|confirmation_grace_uses_bar_boundary 验证 29/30/31 秒，追入断档阻断|断线跨柱并重启|
|T27|部分|旧端覆盖返回 409、连接序号清零阻断、MCP 回归|热重连时手机诊断刷新|
|T28|部分|下表只读快照、新旧镜像带票回退和 PG 迁移回退|全品种权限差异复核|

## 账户与投放

mw-dev 于 09:54–10:01 UTC 只读检查。API rules-73ec6fa7，交易值守和专用网关 rules-e757c155，Web rules-0e8ce542。数据库 14.24。两个终端均缺 EA 和 Agent 版本上报。Windows Demo 与 Live 共四个任务运行中。

|账户|票据、文件、挂单成交身份|两类到期及到期回执|逐笔代理|EURUSD 有界市价|运行风险|
|---|---|---|---|---|---|
|当前模拟|均有|均有|有|否|1 个 active 计划|
|实盘|均缺|均缺|缺|未证实可用|enabled 和 trading_allowed 均为真，5 笔订单，0 个 active 计划|

其余品种未逐一核实。许可不代表执行能力。保持实盘只读。共享服务变更可能影响已开启的实盘通道，首次排查时暂缓切换，后续见下节。真实模拟联验已获当轮授权，限 Dukascopy 模拟 EURUSD 每次 0.01 手、预计单笔风险不超过 10 USD，仅清理本轮测试单。

1. 投放前重新核对在管计划、未决命令及实际版本，确认实盘隔离。先升级兼容读取、对账和执行服务，核对工作流 11 心跳、网关快照与终端能力，再验证旧计划。
2. ALERTS_OMS_TREND_PENDING_ACCOUNTS 默认为空，仅显式加入已验证模拟账户。改价需 pending_modify_expiry_v1 与 rolling-2，缺能力时走撤换。追入另需品种有界市价和连续逐笔证据。
3. 回退时关闭新增授权及新增风险，逐笔清点在途命令、挂单和持仓。保留格式 11 对账、撤单和保护，核实终态或移交后再评估程序回退。禁止降低数据库格式、清库或删除命令日志。

## 共享开发实例联验 · 13:04 UTC 起

- Ubuntu mw-dev，入口 https://192.168.7.232:18443/m/trading 。通过执行开关服务关闭唯一实盘账户，关闭前核实无在管计划和未决命令。后台 enabled=false，终端 trading_allowed=true，保留 5 笔 EURUSD 原持仓。未替换实盘 EA 和代理，未变动终端 AutoTrading。
- mw-dev status 核对 API、交易值守、专用网关、Web 都运行 oms-rolling-2c023457。先切换兼容版本，核对现有计划，再只准入当前 Dukascopy 模拟。网关与 API 快照格式均为 11。保留 PostgreSQL 14.24 与 bk70_oms_workflow。已比对重建前后环境变量和密码哈希值，无意外变动。
- Windows 仅更新 Demo 的 EA 1.115、头文件和代理 files.py。重启 Demo 任务后，旧代理子进程仍持锁，核实安装、父子 PID 和命令后只终止该残留代理，再启动 Demo 桥。新鲜快照上报 rolling-2 及 pending_modify_expiry_v1。EURUSD 有逐笔，bounded_market=false，未启用追入。
- 真实 TLS 登录后逐账户读取 overview、state、plans/summary、plans、positions、archive/orders、history/plans 以及归档聚合，均返回成功。375 px Chromium 读取真实计划 E 和 C，核对券商价、试算、票号、修改和撤销时间线，无横向溢出。未操作实体手机。
- 持久入口 mw-dev，启停单项服务用实际 Compose 配置定向 start / stop，更新用 up -d --no-build --no-deps，仅操作目标服务。私有回退记录位于开发目录 updates/oms-rolling-2c023457，含原配置、空准入配置和部署配置。Demo 备份在该安装的 Private/oms-rolling-prior-1229。格式已提升，禁止直接回退旧二进制。不要用备份覆盖后续配置或恢复实盘开关。

### T19 券商记录

通过开发 API 容器内应用服务保存、审阅、批准并启动独立计划，行情、值守、网关、文件代理、EA 与券商全部使用实际 Demo 链路。标题前缀 T19 · EURUSD · 1229-，每次 0.01 手，关闭通知与追入。时间均为 UTC，按计划标题可查命令日志。试算含 0.08 USD 手续费。原有 0.08 手仓位和旧 H4 计划不属于本轮。

|计划|时刻|事实|
|---|---|---|
|A|13:11:00–01|跨 M1 边界，短暂 unknown 后经日志确定 deadline expired，not_submitted=true，无券商票，无重发|
|B、D|13:11:39、13:14:38|MT4 error 3，未产生挂单。剩余期限分别约 5 和 7 分钟，未证实具体原因。保留拒绝记录，未降级为永久挂单|
|C|13:12:37|票 34742721，Sell Limit 1.07130，SL 1.07430，预计风险 3.08 USD，原生到期 13:28|
|C|13:13:31|新 M1 确认后同票改至 1.07132，手数、SL 及期限不变，回执与快照一致|
|C|13:13:58|通过 cancel_entry 撤销，券商回报 cancelled，计划 expired|
|E|13:15:19|票 34742723，H1 水平线 Sell Limit 1.07131，SL 1.07431，预计风险 3.08 USD，原生到期 13:27|
|E|13:23:24–36|快照一度超过 15 秒未更新，随后出现撤单确认，重挂被 MT4 error 3 拒绝。计划 stopped，未残留挂单。该轮不计自然到期|
|F|13:24:20|票 34742943，Sell Limit 1.06668，SL 1.06748，TP 1.06588，预计风险 0.88 USD，退出只绑定本计划首仓|
|F|13:24:53–59|券商记录自然成交 1.06668，13:24:57 按退出条件平仓 1.06669，13:24:59 回执成功。毛损 0.01、手续费 0.08、隔夜费 0，合计损失 0.09 USD。一个持仓记录、一个平仓命令，余量 0，计划 completed，页面显示已平仓|
|G|13:25:39|票 34742988，H1 水平线 Sell Limit 1.07172，SL 1.07472，预计风险 3.08 USD，原生到期 13:36|
|G|13:36:01–09|截止时曾出现 EXECUTION_NOT_READY 和快照超时。恢复后 13:36:06 登记 cancel，Windows 日志显示 13:36:07 发出 delete、13:36:08 已撤，13:36:09 收到券商确认，计划 expired。没有重挂。不能认定券商独立自动到期|

13:36 UTC 复查，本轮 7 个计划均终止，A、B、D、E 为 stopped，C、G 为 expired，F 为 completed。不存在本轮挂单、持仓及未决命令。Demo 保留原 0.08 手仓位、1 个 active 与 1 个 approved 计划，实盘保持执行关闭、原 5 笔持仓。认证手机页面复查 C 已撤单、F 已平仓。两次快照中断和短期限拒绝的根因尚未确定，不能推断固定的券商最短有效期。

### T20、T28 隔离带票回退

在独立内部网络及 PostgreSQL 14.24 空测试库，用三个先后启动的实际容器调用应用代码。行情与订单使用固定测试输入及 MockTerminal。2c023457 从格式 10 批准滚动计划升至 11，挂一票并保留数据库状态。rules-e757c155 的 check_execution_format 拒绝接管。再启 2c023457 且保持准入为空，重建模拟终端快照，对账并撤票，核对共一开一撤，无新派发，最低格式仍为 11。演练后已停止测试数据库和移除隔离网络。

## 12 月 29 日故障复查与修复 · d4c5f798

### 短期限拒绝

B、D 和 E 重挂时剩余期限均不足十分钟。[既往加仓联验](../plans/2026-12-22-oms-scale-in-acceptance.md)已记录同一券商模拟端拒绝短期限。滚动挂单漏用了这项检查。错误 3 本身只表示参数无效，不能单独证明券商规则。

本次沿用加仓的保守限制，仅对 Dukascopy Demo 滚动首挂和重挂生效。审阅、首次启动、目标计算与派发复核按整分钟对齐后的实际期限检查，须剩余超过 600 秒。命令执行截止同步收紧，避免排队后越界。过窗时终止新挂，不延长授权，不替换成市价。原票改价、撤单、成交接管及其他账户不套用该限制。

### 快照间断

原代理把文件操作异常和 WSS 中断归入同一重连路径。断开后桥接的 20 秒单执行者保护期超过了 15 秒快照时效。旧日志缺错误码，无法逐次确认 E、G 的具体诱因。

仅更新 Demo 的 agent.py，租约写入与快照读取遇到 Windows 5、32、33 时最多重试三次，累计退避 150 ms。命令文件写入、交易执行、身份核验、过期检查、执行者保护期均未放宽。重连日志增加 UTC 时间、阶段、异常类型及状态码，不记录凭据和载荷。

- 13:43:27 捕获实际 lease WinError 5，首次重试恢复。连接代次 896 自 13:42:59 至 14:23:19 仍连续，序号达到 2267。13:42:59–14:02:02 的 1623 次数据库采样中，最大快照年龄为 1.65 秒。
- 14:24:36 开始的重连由部署引起，日志记录 WS 1012、HTTP 502 及保护期内 403。14:25:44 复核 Demo 代次 897、序号 46，实盘和模拟快照均新鲜。

### 验证与部署

- 两路独立静态复核未发现 P0/P1。全部交易测试分片 587、598、48 项通过，共 1233 项，含隔离 PostgreSQL 14.24 和负载测试，9 条 Alembic 弃用警告。覆盖 599/600/601 秒、命令排队、原票改价、撤单后禁止重挂及文件占用耗尽重试。Ruff 检查通过。
- 在线下载依赖停顿后，核对 requirements.lock、pyproject.toml、Dockerfile、迁移及 Dukascopy 适配器未变，基于原 2c023457 API 镜像离线重装 Python 包。7 个变更模块与源码 SHA256 一致。Web 完整构建通过。
- mw-dev 的 API、交易值守、专用网关及 Web 均切至 oms-fix-d4c5f798。私有配置保存在开发目录 updates/oms-fix-d4c5f798。回退使用兼容格式 11 的上一版 2c023457，操作前先冻结新增风险并核对存量，避免恢复短期限漏洞。Windows 仅回退 Demo 代理时使用 Private/oms-rolling-prior-1229/agent.py。
- 真实账户应用审阅分别验证 5、7、10 分钟返回 TREND_WINDOW_SHORT，12 分钟无审阅问题。事务全部回滚，核实无残留草稿或交易命令。未再次尝试券商拒单。HTTPS 登录、计划、持仓、历史和归档聚合检查通过。实盘 enabled=false，保留 5 笔持仓。Demo 保留原来 1 笔仓位和原计划。未新增实盘或模拟交易。券商独立到期仍未证实。

## Windows 交付文件 SHA256

以下为编译输入、代理源码和临时产物，不能用来推断运行中终端版本。

```
5c8161089561797d513ac89f42890d24cc20309aa6a4902da93c1c249ba8c734  adapters/mt4/ea/BrokerSessions.mqh
572d3ff74dda78796f9bd65be9e93c50c2afb55e321eb2beec296797b3a28b58  adapters/mt4/ea/MinuteHistory.mqh
f42d5e5273a0193238ca4588adb94fc2eb41e5f987b52c850911327b97d528c6  adapters/mt4/ea/OpeningStream.mqh
23a8e2997c5a10ff62f6988242078001e7d043d30054377eabf8836fdc3cfff8  adapters/mt4/ea/OpeningTape.mqh
cf7c654ac18c3b4a95783fbb2b1d6ab33d9f172b62bc698aa4798f4e395515ed  adapters/mt4/ea/QuoteClock.mqh
5a82912b3ac02a948c037eda33a04691ccdff9564d198bc7c455f8d0553e9289  adapters/mt4/ea/MW_DWX_Server_MT4.mq4
6b61978ef3836a739b37ed8e80b4fa00167aca9b6bcf2b545c79a16202865260  adapters/mt4/ea/MW_Opening_Observer.mq4
04b1c63f76d2852d3f3a42c71adbe5aa7f8533105f1f8c7b01b1e416621908ea  adapters/mt4/agent/agent.py
44e92a76bf0aa98030e3f4ed322534d47290e0fb092335437ac752c2e6defc1f  adapters/mt4/agent/diagnostics.py
36ff1b2431c1002b2a9a31d4b5a667e7300bed694738a630423b6358e6e31fe8  adapters/mt4/agent/files.py
be7bcaeec5e19f7e2ac59a9984789b01ee6396d533d26e9f073acaeb90e39e39  adapters/mt4/agent/journal.py
05f19ee93e17e217b5abce9ca42f001574ef26598c1c2bea1500ae4b77a46b77  adapters/mt4/agent/minutes.py
c250e296d81c40e9e4d27945ac4f7050b319d860e561ce84bc32facc15c2d010  adapters/mt4/agent/mock.py
adf6669377c5848c1578ebf2208ff35ca9917a0f51418249405066c93a8e4a58  adapters/mt4/agent/reconcile.py
d042ada9a7d00c74ba388c40306cc8f487d103549c172bc8541a9e0005451536  MW_DWX_Server_MT4.ex4
```
