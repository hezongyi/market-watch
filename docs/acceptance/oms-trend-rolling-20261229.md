# OMS 趋势线滚动挂单验收记录 · 2026-12-29 UTC

[实施方案](../plans/2026-12-29-oms-trend-pending.md)第七批尚未签收。基线 03d21bc7，最终执行代码及专项测试 2c023457。没有发布、部署、终端替换或交易操作。

## 验证范围

- 隔离源码 2c023457 的 backend/tests/test_trading*.py 三分片分别通过 587、578、48 项，共 1213 项。最后一组启用 OMS_MARKET_LOAD=1，使用隔离 PostgreSQL 14.24，9 条 Alembic path_separator 弃用警告。临时日志 /tmp/oms-2c023457-{0,1,2}.log。
- [滚动专项](../../backend/tests/test_trading_trend_pending.py)补测后 40 项通过，含双线程独立事务。与全量回归重叠。使用模拟行情、快照、命令与回执，部分用例替换行情和投影函数。复跑需设置 PYTHONPATH=backend:. 和指向独立 *_test 库的 TRADING_TEST_POSTGRES_URL。变更 Python 文件 Ruff 检查通过。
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
|T08|部分|rolling_supervision、rolling_workers_serialize 验证一次派发及改价|同价跨多柱零修改长测|
|T09|部分|fixed_roll_cancel_barrier、rolling_supervision 覆盖撤单屏障和成交接管|同柱极值换量与改价成交并发|
|T10|部分|PG 双事务仅生成一个命令，gateway_process 回归|断线乱序叠加瞬时平仓|
|T11|部分|management、workflow 回归|人工改单及暂停换版组合|
|T12|部分|原生期限变动阻断、时钟测试和宽点差回放|券商冻结区与跳空|
|T13|部分|rolling_supervision 的 missed 分支、首次越价无追入|静止报价跨柱等待恢复|
|T14|部分|independent_invalidation、touch_gap_is_sticky|失效撤单和成交同刻|
|T15|部分|320、375、412 px 深浅色及旧编辑器手势回归|真机返回恢复及重复提交|
|T16|部分|rolling_supervision 换票后只创建一次保护|手机历史、加仓与退出串联|
|T17|部分|current_generation_and_environment 同输入切换环境，PG 账户证据回归|双账户同时切换完整预算链路|
|T18|部分|stop_chase_evidence 覆盖边界、超窗、超限返回、换代、缺能力及断档|EA 末次报价变化动态联验|
|T19|未验|未取得本轮模拟交易授权，无测试票据|首挂、换价、撤单、自然到期和成交接管|
|T20|部分|entry_modes、capture、workflow、格式门禁回归|关准入后存量票全生命周期|
|T21|部分|四向目标 1.06690 / 1.06810、无偏移、独立 D1 失效|夏令时及双向 Limit 当前柱 SL|
|T22|部分|预算与撤换回归|临界额度抖动、每代费用与 TP 对照|
|T23|部分|rolling_supervision 过期未派发重算|A→B→A 叠加暂停换版|
|T24|部分|fixed_roll_cancel_barrier 宽点差、旧报价，refusal_recovery 验证休市、冻结与许可恢复|截止后真实拒撤及恢复|
|T25|部分|新票成交一次接管、PG 成交关联修复回归|截断历史及复用票号|
|T26|部分|confirmation_grace_uses_bar_boundary 验证 29/30/31 秒，追入断档阻断|断线跨柱并重启|
|T27|部分|旧端覆盖返回 409、连接序号清零阻断、MCP 回归|热重连时手机诊断刷新|
|T28|部分|下表只读快照、旧格式拒绝接管和 PG 迁移回退|混合二进制带票回退演练|

## 账户与投放

mw-dev 于 09:54–10:01 UTC 只读检查。API rules-73ec6fa7，交易值守和专用网关 rules-e757c155，Web rules-0e8ce542。数据库 14.24。两个终端均缺 EA 和 Agent 版本上报。Windows Demo 与 Live 共四个任务运行中。

|账户|票据、文件、挂单成交身份|两类到期及到期回执|逐笔代理|EURUSD 有界市价|运行风险|
|---|---|---|---|---|---|
|当前模拟|均有|均有|有|否|1 个 active 计划|
|实盘|均缺|均缺|缺|未证实可用|enabled 和 trading_allowed 均为真，5 笔订单，0 个 active 计划|

其余品种未逐一核实。许可不代表执行能力。保持实盘只读。共享服务变更可能影响已开启的实盘通道，未切换版本。真实模拟联验需当轮授权，限 Dukascopy 模拟 EURUSD 每次 0.01 手、预计单笔风险不超过 10 USD，仅清理本轮测试单。

1. 投放前重新核对在管计划、未决命令及实际版本，确认实盘隔离。先升级兼容读取、对账和执行服务，核对工作流 11 心跳、网关快照与终端能力，再验证旧计划。
2. ALERTS_OMS_TREND_PENDING_ACCOUNTS 默认为空，仅显式加入已验证模拟账户。改价需 pending_modify_expiry_v1 与 rolling-2，缺能力时走撤换。追入另需品种有界市价和连续逐笔证据。
3. 回退时关闭新增授权及新增风险，逐笔清点在途命令、挂单和持仓。保留格式 11 对账、撤单和保护，核实终态或移交后再评估程序回退。禁止降低数据库格式、清库或删除命令日志。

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
a13ef56fd6ce9a7e9fa3bb5805bd907c0b5fed31d5d538238d7504056508d52b  adapters/mt4/agent/agent.py
44e92a76bf0aa98030e3f4ed322534d47290e0fb092335437ac752c2e6defc1f  adapters/mt4/agent/diagnostics.py
36ff1b2431c1002b2a9a31d4b5a667e7300bed694738a630423b6358e6e31fe8  adapters/mt4/agent/files.py
be7bcaeec5e19f7e2ac59a9984789b01ee6396d533d26e9f073acaeb90e39e39  adapters/mt4/agent/journal.py
05f19ee93e17e217b5abce9ca42f001574ef26598c1c2bea1500ae4b77a46b77  adapters/mt4/agent/minutes.py
c250e296d81c40e9e4d27945ac4f7050b319d860e561ce84bc32facc15c2d010  adapters/mt4/agent/mock.py
adf6669377c5848c1578ebf2208ff35ca9917a0f51418249405066c93a8e4a58  adapters/mt4/agent/reconcile.py
d042ada9a7d00c74ba388c40306cc8f487d103549c172bc8541a9e0005451536  MW_DWX_Server_MT4.ex4
```
