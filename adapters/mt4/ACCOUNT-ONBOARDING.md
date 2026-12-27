# MT4 账户接入操作指南

本指南用于把一个新的 Dukascopy MT4 模拟或实盘账户接入 Market Watch。每个券商账户使用独立的 MT4 portable 安装、终端任务、EA 绑定、桥接令牌和执行 journal。模拟与实盘隔离。实盘查看连接可以先完成，交易许可保持关闭。

## 开发实例的 Windows 主机

从 Ubuntu 使用 `ssh win-think`。2026-12-24 核验的局域网地址为 `192.168.7.19`，操作前用 `ssh -G win-think` 核对当前地址，并核实任务可执行路径与账户绑定。

| 环境 | MT4 终端任务 | 桥接任务 |
| --- | --- | --- |
| 模拟 | MarketWatch-MT4-Demo-20261206 | MarketWatch-MT4-Bridge-20261206 |
| 实盘 | MarketWatch-MT4-Live | MarketWatch-MT4-Live-Bridge |

长期值守的终端与桥接任务都应核对 `Settings.ExecutionTimeLimit`，设为 `PT0S`（无限时）。默认 `PT72H` 可在运行三天后停止终端。若桥接反复握手但快照过期，先核对终端进程、任务上次启动时间和终端日志。确认身份、持仓和未决命令后，仅启动已停止且无对应进程的任务。用同一连接代次内持续递增的后端 sequence 和新鲜的 captured_at 验收。

## 接入顺序

### 1. 核对账户身份

从券商提供的信息确认环境、券商、服务器、完整登录号和账户币种。核对 MT4 登录后显示的账户与预期一致。账户密码只写入该账户的私有配置，不放在命令行、仓库、聊天记录或日志中。

同一券商账户不得重复绑定。新增账户应使用独立终端安装目录和独立配置，不要复用另一账户的 `bridge.json`、token 或执行 journal。

### 2. 建立后端绑定

在 API 容器中用私有 identity 文件建立绑定。命令仅引用文件路径，避免输出私密配置：

```bash
docker exec -it mw-dev-api-1 python -m alerts.trading.admin bind-demo \
  --identity-file /private/demo-identity.json \
  --token-output /private/demo-token.json
```

实盘只读接入使用 `bind-live`。绑定后端默认 `enabled=false`，实盘也保持关闭。新建绑定时记录返回的 account ID，并将对应 token 安全地写入该终端的私有桥接配置。

### 3. 配置并启动独立桥接

每个账户固定使用独立的 Python `3.13.17` runtime。不要把 Demo 和实盘指向同一个
`python.exe`、venv 或桥接目录。启动前在 Windows 私有终端核对：

```powershell
& 'C:\App\MarketWatch-MT4-Demo\Bridge\runtime-3.13.17\python.exe' -c 'import platform; print(platform.python_version())'
Get-ScheduledTask -TaskName 'MarketWatch-MT4-Bridge-<account>' | Select-Object State,Actions,Settings
```

版本输出必须是 `3.13.17`。任务 action 必须指向该账户的 `agent/run.ps1`、同一 runtime
和同一私有配置。任务失败后以一分钟间隔自动重启，保留高重试上限（例如 999），并
使用 `MultipleInstances=IgnoreNew`。启动包装器会再次拒绝错误的 Python 版本。

按 [README](README.md) 中的隔离安装说明配置 `BoundEnvironment`、`BoundBroker`、`BoundServer`、`BoundCurrency`、`TerminalId` 和对应登录号。EA 与 agent 必须指向同一 account ID 和绑定身份。

先保持 EA 的 `PermitDemoTrades` 或 `PermitLiveTrades` 为 `false`。启动该账户的 MT4 和桥接 agent 后，确认 EA 在线、券商在线、快照序号持续递增。不要通过删除 journal、重置 generation 或重复执行命令来恢复连接。

### 4. 验收账户数据

启用交易前核对：

- 后端绑定的 environment、broker、server、currency、登录号与当前 MT4 完全一致。
- 快照时间新鲜，sequence 前进，`complete=true`，错误列表为空。
- `ea_online=true` 且 `broker_online=true`。
- 余额、权益、保证金、订单与 MT4 当前账户相符。账户已有持仓时逐笔核对，不要求订单数必须为零。
- bridge agent 单实例持有该终端 lease，没有未决或 unknown 的券商命令。

最终健康判据是任务处于 `Running`、只有一个 bridge executor、快照 sequence 持续前进，且
`complete=true`、`broker_online=true`、`ea_online=true`、`errors=[]`。不要仅凭
Windows `LastTaskResult` 判断连接。`0x800710e0` 在任务已运行时可能只是重复启动被
`MultipleInstances=IgnoreNew` 忽略，需结合上述运行态判据判断。

任何身份不符、数据过期、快照不完整或命令结果未知时，保持后端交易许可关闭并先排查原因。

### 5. 核对三层交易许可

MT4 快照中的 `trading_allowed` 只有在下列条件都满足时才会为真：

1. MT4 工具栏的全局 AutoTrading 已开启。
2. 该图表 EA 属性允许实时自动交易，且对应环境参数 `PermitDemoTrades` 或 `PermitLiveTrades` 已开启。
3. 后端该账户的执行开关已启用。

这些开关互相独立。排查 `trading_allowed=false` 时逐项检查，不通过猜测或修改 MT4 二进制配置来试开。AutoTrading 是该终端的全局开关，因此先确认该安装中只运行预期账户的 EA。若 Windows 桌面处于断开会话且不能可靠确认按钮状态，不要盲按快捷键或反复切换开关。

模拟账户在用户授权启用后，可使用：

```bash
docker exec -it mw-dev-api-1 python -m alerts.trading.admin enable-demo \
  --account-id <demo-account-id>
```

实盘接入可以先维持只读连接。打开实盘 EA 和后端交易许可需要对应的明确授权。不要把连接成功或账户接入当作开仓授权。

启用后重新读取新鲜快照，并确认身份仍匹配、三个许可都有效、`trading_allowed=true`。这一步不提交订单。交易验收订单需另行授权并按 [ACCEPTANCE](ACCEPTANCE.md) 执行。

## 故障定位

| 现象 | 检查顺序 |
| --- | --- |
| MT4 在线但 `trading_allowed=false` | 全局 AutoTrading、图表“允许实时自动交易”、EA 对应环境参数。后端开关不能代替终端许可。 |
| 快照不更新 | 检查 MT4 EA 是否挂在目标图表、账户是否登录、bridge agent 是否在线及是否只有一个 writer。不要删 journal。 |
| broker/server/currency/login 不符 | 立即停止启用流程，核对终端登录与绑定 identity。禁止用另一个账户的 token 试连。 |
| Windows GUI 状态无法确认 | 保持后端执行许可关闭，恢复可交互的控制台会话后核验。不要盲目发送鼠标或键盘事件。 |
| 实盘只查看 | 维持 `PermitLiveTrades=false` 和后端执行关闭，只验收账户数据及桥接状态。 |
| 任务反复停止 | 查看 WER/Event Viewer 是否为 `python.exe` 或 `libssl-3.dll` 崩溃，核对任务 action 和 3.13.17 runtime，使用控制器 `Restart`；不要删除 journal 或启动第二个 agent。 |

## 收尾记录

记录 account ID、环境、脱敏后的账户尾号、币种、服务器、终端目录、bridge agent 状态、快照采样时间和三层许可状态。不要记录密码、完整 token、完整登录号或原始私有配置。

如果本次只做连接验收，确认没有下单，并记录后端执行许可最终状态。模拟交易权限启用与实际提交模拟订单是两项不同操作。

## 可选的独立 Demo 行情入口

已配置的开发实例可按[独立值守手册](../../docs/runbooks/oms-market-data-v3.md)准备 Demo 行情。先核对账户身份、当前路由和品种白名单。单独接入不改变交易授权。新旧入口互斥，旧连接需自然退出。普通账户仍使用原入口。安装支持历史补数的 EA 时同时核对 MinuteHistory.mqh、QuoteClock.mqh、Agent 的 minutes.py 和协议能力，先在独立模拟安装目录编译、验证，禁止覆盖实盘目录。历史补数失败时保留缺失记录，不可通过复制其他账户的分钟或放宽时效恢复值守。

### 首次开市策略（可选，默认关闭）

1. 核对账户、环境、券商合约和自建行情修订。日历需要经过核实的交易时段、节假日、提前收盘和夏令时范围。不得从最近一根 K 线推算开市时间。
2. 在隔离 Demo 目录将 EA 1.109 与同版本所有 mqh（含 OpeningTape.mqh）一起编译，匹配同版本文件代理。先部署支持 workflow 5 的 API、网关和值守端。未经验证保留两个输入为 false。
3. 仅当前图表品种可验证 OnTick。启用 EnableOpeningObservations 前确认原生到期及回执、服务器时钟、开市前连接和上一时段双边报价。在隔离环境查验 opening_agent_v2、epoch、sequence、128 条环形缓冲的断档检测和重连。不能把其他品种的轮询当逐笔记录。
4. VerifiedOpeningDeviation 还要求 INSTANT 执行模式和券商偏离上限实测。未验证禁止启用。先验证原价、撤单抢成交和过期，再逐项放开回踩和市价策略。
5. 回退时先停止新策略审批及新增入场，逐单核对已派未决和挂单。保留新版对账、撤单和持仓保护直到存量结束，再回退组件。不要直接用旧 worker 接管新策略。

### 自动读取 MT4 合约时段（EA 1.111）

- EA 编译目录需要 BrokerSessions.mqh。终端启动、检测到重连以及每小时调用 SymbolInfoSessionTrade 和 SymbolInfoSessionQuote，按券商墙钟写入 MWBridge/sessions.json。星期日编号 0。查询某天的下一段时服务器可返回 4051，按该天枚举结束处理。整周没有有效数据的品种不推断为全天开放。
- 一起更新代理 agent.py、files.py，使用专属控制器重启。代理核对完整账户身份，检查文件大小及时间，在快照信封中携带 sessions。旧版网关忽略该字段。检查数据库 trading_accounts.snapshot 的 broker_sessions.states 和 observed_at。已接入后缺表或表过期时，新挂单等待恢复；首次未接入的旧终端沿用原有核验。新交易商必须单独核实服务器时区。
- 当前识别 Dukascopy Bank SA 且服务器及账户环境相符的 Demo、Live。依据[券商 MT4 说明](https://www.dukascopy.com/swiss/english/forex/mt4-accounts/)，以纽约本地时间加七小时计算服务器时间。每个合约单独生成版本。周末缓存的 TimeCurrent 不用于推断时区。next_boundary 是常规时段边界，不保证节假日准时开市。
- 交易和值守进程分别使用行情状态和原有授权。新挂单要等报价和交易时段重合、两次不同时间戳的新报价及合约允许交易。报价倒退、失联、重新连接或时段变化会重新确认。开市策略冲突转核对。周表不能授予追入权限。
- 交易 worker 独立访问 Dukascopy Trading Breaks Calendar 的公开数据接口，沿用 market_proxy，查询未来 30 天并回看 7 天。只采纳可识别的精确合约与毫秒时段用于禁止新增入场。保留未结束窗口。成功、403 和 429 后至少间隔 24 小时，其他失败后至少 6 小时。检查 preferences 的 oms.sessions.dukascopy.breaks.v1 与运行日志 broker_calendar_unavailable。空表、非预期格式或网络失败均不证明已开市。
- 回退时先关闭新入场并核对在途命令。保留支持新格式的网关和 worker 负责存量保护。单独回退代理会导致已接入账户等待时段数据，须恢复同版的 EA、代理和有效的时段文件后再开新入场。整套回退到 e6d98be6 前，先核对所有带 session_revision 的已批准计划均已结束或已安全移交，旧代码不能执行尚有时段约束的新授权。不得清空交易流水或手动篡改快照恢复交易。

### 首次恢复交易时钟（EA 1.112，工作流 6）

1. 先更新 API、交易值守和网关，再更新模拟终端。新客户端发送 `X-OMS-Opening: 3`。旧版固定窗口保持原授权。审批 v3 前核实所有执行者均支持工作流 6。若已升高数据库最低格式，禁止手工调低或用旧执行者接管。
2. 将主 EA 与同版本全部 mqh 一起编译，保留账户、服务器、终端和交易权限绑定。主图表开启 EnableOpeningObservations 后记录本品种逐笔报价和品种交易许可。未证实最大市价偏离时保持 VerifiedOpeningDeviation 关闭。这里只认可当前已匹配的 Dukascopy 服务器时间。
3. 按需在同一终端的其他品种图表各挂一份 `MW_Opening_Observer.mq4`，只读观察无需授予交易权限。移除图表的观察 EA 即可停用该品种观察。不得在附加图表再挂主执行 EA。观察文件按账户、服务器、品种、代次和发布时间核对，超过两秒不用。每个品种须单独验证首次 Tick、连续游标、交易许可、报价时钟和断档，主图表通过不代表其他品种通过。
4. 查看 `broker_sessions.states`、`last_verified_quotes` 和 `opening_tapes`。检查 tradable 与 ticks 一一对应，时间戳为零的周末缓存不得覆盖收市报价。外部节假日接口不可用不阻止普通计划。缺收市双边证据时只做原价挂单与越价核对。MT4 明确返回 132 后仅拦截相关账户和品种的新增风险，须先看到停市或品种禁交易，再看到重新开放和有效报价，禁止手改快照清除。
5. 先做不派发的观察验证。检查审批冻结事件、首笔和第二笔时间、实际截止、回踩原生到期及账户风险。回退前停止新增授权和派发，先清点存量委托和保护。保留兼容值守与对账直到无未决任务。旧服务不识别逐笔交易许可字段，须先处理所有 v3 授权，再成套回退 EA 和兼容服务。

### 首次恢复交易与独立派发截止

支持提前截止或无预计开市时刻的审批前，先部署能读取工作流格式 7 的网关、API、值守端和配套 Web。普通 v3 仍可按格式 6 运行。新能力首次批准才会提升持久格式下限，升级不修改现有授权。提前截止约束新增派发和回踩到期，已提交的原挂单按原有效期管理。

回退时先停止新审批和新增派发，检查 oms.minimum_workflow_format、未决命令、活动回踩单、存量保护。下限 7 时保留兼容进程处理撤单、保护和对账，禁止降级到格式 6 或手工改低标记。仅在格式兼容且存量安全时才切换旧镜像。不要通过试下单确认开市或打开未经核实的 VerifiedOpeningDeviation。

### Demo 挂单到期换算（EA 1.113）

Demo 将最后报价的服务器时间与 UTC 的差值按 15 分钟网格换算，偏差超过 15 秒或时差超过 14 小时时拒绝新挂单，读取到期时间时返回未知。不得手动改快照绕过核对。实盘换算保持原样。用 Bash 运行 `bash adapters/mt4/ea/tests/expiry-clock.sh` 验证时差边界，需要支持 C++17 的 GCC。另须用 MetaEditor 编译并在 Demo 比对分钟对齐的挂单回执、后续快照及撤单记录。
