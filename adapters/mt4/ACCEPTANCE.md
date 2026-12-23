# MT4 Demo：开市前准备与开市验收

本流程仅用于独立 Demo 安装和开发实例。不用于真实账户，不发布生产。
所有受理、执行、成交和归档状态分别记录；网络超时不重新创建指令。

## 1. Windows 桥接控制

在独立安装的 PowerShell 中设置路径（私有配置不要打印）：

```powershell
$root='C:\App\MarketWatch-MT4-Demo'
$control="$root\Bridge\market-watch-mt4-demo-58d67a63\adapters\mt4\agent\control.ps1"
$bridgeArgs=@{
  Python="$root\Bridge\venv\Scripts\python.exe"
  Config="$root\Private\bridge.json"
  InstallationRoot=$root
  TaskName='MarketWatch-MT4-Bridge-20261206'
}
& $control -Action Status @bridgeArgs
& $control -Action Diagnose @bridgeArgs
& $control -Action Stop @bridgeArgs
& $control -Action Start @bridgeArgs
& $control -Action Restart @bridgeArgs
```

`$bridgeArgs.Python` 必须是该账户独立目录中的 Python `3.13.17`。先确认：

```powershell
& $bridgeArgs.Python -c 'import platform; print(platform.python_version())'
```

输出不是 `3.13.17` 时停止验收并修复任务 action。`run.ps1` 也会在启动前执行同一门禁。
Windows 任务应配置失败后一分钟重启并保留高重试上限（例如 999），同时保持
`MultipleInstances=IgnoreNew`。任务已运行时 watchdog 的重复启动可能留下
`0x800710e0`，这不等于桥接断开。

控制器核对任务 action 的 launcher/config，再限定独立安装下的 Python、精确模块和配置参数。
Stop 同时停止任务和对应的 venv redirector/interpreter；重复 Start 不增加执行者。
诊断不输出 token、登录全号、命令行、路径或原始回报；区分文件心跳与真实报价新鲜度。
验收健康状态须同时满足任务 `Running`、单一 executor、快照 sequence 前进、
`complete=true`、`broker_online=true`、`ea_online=true` 和 `errors=[]`。不要使用
`LastTaskResult` 单项替代这些检查。
未完成 journal 包括无结果、executing 和 unknown。两个 Python 进程可属于一个执行链。
不要删除 agent.lock、agent-journal.sqlite、generation.txt、executing 或 result 文件。

本机任务无自动启动触发器；本阶段不增加自动开机交易。账户和 EA 默认禁用交易。
原 MT4、券商登录、其他 Python 和计划任务不属于控制器操作范围。

## 2. 不依赖开市的 EA 原生报价测试

源码 `ea/tests/QuoteClockTest.mq4` 是只执行 OnInit 的测试 EA，不调用交易函数。
将 tests 目录放在独立终端 `MQL4/Experts/MarketWatch/tests` 下，父目录保留 QuoteClock.mqh。
用该终端 MetaEditor 编译，在**额外测试图表**挂载；不覆盖桥接图表。
无需开启自动交易或等待 tick。查看 `MQL4/Files/MWBridge/quote-clock-test.json`：

- suite=quote-clock-v1，checks=14，failed=0，执行时间须属于本轮。
- 覆盖冷启动缓存、有效新 tick、15秒边界、周末冻结、墙钟回退、延迟加载缓存、
  同价 OnTick、单调计时器回绕与超时、无效 Bid/Ask 撤销新鲜度、恢复后的新 tick、未知品种。

测试结束移除这个测试图表，保留报告。若改 QuoteClock，重新编译并重载桥接 EA；
编译成功不等于测试已经执行。本轮从真实 12项/1失败修复为14项/0失败，证据见验证目录。

## 3. Ubuntu 完整计划模拟

在 Ubuntu Docker 中使用隔离配置、工作树只读挂载和持久临时文件；不得把开发数据库地址用来故障测试。
执行 `backend/tests/test_trading_plan_lifecycle.py`；设置 `TRADING_SCENARIO_OUTPUT` 可输出脱敏轨迹。
四种组合为 USD/CHF 与原 ticket/换 ticket。一个批准版本依次执行：

1. 报价穿越触发入场，broker 已持久执行但丢失回报。
2. 关闭重建 backend、agent journal、mock broker 连接；unknown 冻结后台，不重发 execute。
3. 从持久 broker 结果查询恢复，再按 R 穿越移动保本保护。
4. 按原始仓位份额平半仓、平剩余半仓；显式跟踪原 ticket 或新 ticket。
5. 创建挂单，到期撤销，经正面关闭/撤单证据归档。

预期6个且仅6个券商执行记录、一个批准修订、最终0订单、计划archived。
这只证明确定性模拟流程，不能代替真实券商 ticket、成交和保护行为。
动态自建来源的完整预热仍待验证；H4根部政策仍是显式 Demo 候选，不擅自确定原策略。

## 4. 只读预检及证据模板

Windows 先用 Diagnose 输出新鲜 JSON，私下传到 Ubuntu（必须15秒内采样；过期重新生成）。
本地全登录绑定由诊断核对；HTTPS 侧精确核对账户 UUID、其余身份字段和脱敏登录尾号。
使用现有安全登录会话；只传 session 文件路径，不将 cookie 放在命令行或日志。

```bash
python -m alerts.trading.acceptance \
  --origin https://quant.kookvv.com:8443 \
  --account-id "$DEMO_ACCOUNT_ID" \
  --binding-file /private/bridge.json \
  --session-file /private/session.json \
  --local-report /evidence/windows-diagnose.json \
  --mode preparation \
  --output /evidence/preparation.json
```

在实际依赖镜像中运行，挂载本次 backend 源码；此工具当前未安装到开发 API 镜像。
私有 binding-file 为 Windows agent 配置副本（含 identity）；session-file 为含 cookie 字段的 JSON。
默认使用系统受信任 CA；仅访问真正使用私有 CA 的入口时提供 --ca-file，不能关闭 TLS 验证。
只发送 GET `/api/trading/state`，不跟随重定向，不批准、不启用、不下单。

preparation 检查 Demo/精确身份、本地新鲜快照、已存在且无未决结果的 journal、三品种合约、
桥接/EA/券商/完整遍历及0订单；还会读取全部计划分页，排除后端排队/在途指令和仍运行的计划。可以在周末和交易禁用时通过。
`--mode market-open` 还要求全部执行报价、CHF汇率新鲜和无任何账户 blocker；
周末或交易关闭必须返回3，不能当成验收失败后放松门槛。
退出码：0所选检查通过；3条件未满足；2读取/TLS/认证/格式错误。
报告自带各步骤 not_run 模板；通过预检不会自动执行其中任何步骤。

## 5. 开市后的 Demo 券商验证顺序

先确认真实新 tick 和 USDCHF 报价新鲜、合约版本未变、确为独立 Demo。仅为本轮 Demo
验证设置终端/账户交易许可，明确填写风险、点差和偏离，不从历史默认值猜测。
手机会话审阅批准固定版本；助手凭据没有批准权限。

1. 最小合法手数受保护市价买/卖：核对实际成交量、价、SL/TP、CHF原币及USD风险。
2. 四种挂单分别受理、修改、撤销；修改未填写的保护字段必须保留。
3. 部分平仓：记录原始量、实际关闭量、余量和 ticket 是否变化；新 ticket 只有明确
   券商关系可继续管理，不凭 comment 猜测。无法证明时保留 unknown、停止后续动作。
4. 全平、回报、终端历史对照。一个请求重复查询必须对应同一command UUID；
   不为了验证防重故意提交第二个新订单。
5. 先验证无在途指令的断线/恢复，再按受控 Demo 场景验证丢回报查询恢复；
   broker 结果未知时不重发。不要删除 journal 或直接修改数据库终态。
6. 一份批准计划完成条件入场、保护、分批、到期及归档；手机关闭仍由后台执行。

每步将预检报告 execution_log 的 status 改成 passed/failed/blocked，并填 request_id、
command_id、ticket、采样时刻、预期与实测摘要。完整原始账户资料和截图留在私有目录，
仓库证据仅保存脱敏内容。结果未知、身份变化、保护失败或数量关系不符立即停止对应流程。

结束确认所有本轮 Demo 暴露已正面关闭/撤销并归档，账户/EA恢复禁用，保留全部执行证据。
Android 真机键盘、返回与通知和新全库恢复演练继续按用户要求暂缓，不写成已通过。

## 6. 本轮实际券商的换 ticket 恢复

Dukascopy Demo 的部分平仓会生成新 ticket。EA 保持 unknown，后台冻结该账户；
不能提交另一条 close 以“补做”部分平仓，也不能用相似价格或订单 comment 猜余仓。
本轮已用终端原生 broker journal 中明确的
`remainder of order #<old> was opened : #<new> ...` 记录完成同 UUID 恢复。

在独立安装内运行（先只读核对，再应用）：

```powershell
Push-Location "$root\Bridge\market-watch-mt4-demo-58d67a63"
& "$root\Bridge\venv\Scripts\python.exe" -m adapters.mt4.agent.reconcile `
  --config "$root\Private\bridge.json" --installation-root $root --command-id $commandId
& "$root\Bridge\venv\Scripts\python.exe" -m adapters.mt4.agent.reconcile `
  --config "$root\Private\bridge.json" --installation-root $root --command-id $commandId --apply
Pop-Location
```

工具要求精确 Demo 身份、持久指令及 EA 执行 hash、指令时间窗口内绑定账号的唯一
明确券商关联记录、新鲜完整快照、旧 ticket 的已平份额历史、新 ticket 的余量及
价/SL/TP 一致，并重建原始订单 hash。缺失、歧义、手工改变保护或数量均继续 unknown。
只升级相同 UUID 的结果文件，原 unknown 另存备份；不调用交易、不删 journal、
不直接修改后端终态。agent 查询后先持久保存纠正回报，再送后端。

agent 收到后端 unknown 查询时也会运行相同核对，证据充分才自动恢复同 UUID；
CLI 保留为只读检查与显式运维入口。没有明确券商关联记录的其他账户/券商仍需保持冻结。
恢复只在余仓仍活动且保护未改时适用；不声称覆盖部分平仓后余仓已被 SL/TP 关闭的情况。

撤单则可由 EA 自动读取同 ticket 的完整取消历史恢复；正常执行先最多刷新事实 5 秒，
仅调用一次交易函数。native `CancellationHistoryTest.mq4` 只读真实取消历史、检查 6 项，
需独立额外图表且 `PermitDemoTrades=false`，不能当作迟到回报故障注入已完成。

## 7. Demo 权限收尾

MT4 的全局自动交易、桥接图表 F7 → 常用 → 允许实时自动交易，以及
`PermitDemoTrades` 是不同开关。只对精确独立 Demo 终端临时设置，不猜 `flags` 或改二进制配置。
后端用运维命令 `python -m alerts.trading.admin enable-demo --account-id "$DEMO_ACCOUNT_ID"` 启用；
结束后确认本轮订单全部关闭/撤销、无在途及 unknown，再运行
`python -m alerts.trading.admin disable-demo --account-id "$DEMO_ACCOUNT_ID"`，恢复 EA 参数为 false。
CLI 只切换 Demo 执行许可，不清订单/回报/执行代次；禁用不是平仓。

本轮 HTTP 登录/CSRF 由验收驱动使用，未宣称 Android 真机点击批准通过。
动态来源要求现有会话契约 `scheduled_open` 且 `calendar_verified=true`；
日历缺失/超审阅窗口仍阻断，不能以 MT4 开市或心跳替代自建分析源证明。

## 8. 动态全链路及隔离故障复现

2026-12-07已完成真实自建ATR穿越→保护入场→按实际成交价R保本→两次原始各半退出→
挂单到期撤销→正面证据归档，后台执行无需手机保持前台。使用 `fixed_sl_v1`，不代替尚未确认的H4根部语义。
首份未触发计划自然到期归档并保留0成交事实，第二份独立批准版本完成，不改旧阈值来制造穿越。
详见 [补充验收及留档驱动](../../docs/verification/mt4-mobile-mvp/closure-20261207/README.md)。

分析源与券商是独立链路。OANDA SG运行日历按[复核手册](../../docs/runbooks/oanda-live-session-review.md)
有限期更新；本次三品种审核窗到2026-12-08T00:00Z（SG08:00）结束，不自动续期。
先确认当前修订的H4 ATR/确认K线和新鲜采样就绪，再冻结条件；旧修订的预热不替代当前绑定。

丢回报演练必须使用隔离PostgreSQL `*_test` 和独立schema，不能在mw-dev持久库制造故障。
真实broker成交后扣留回报，断开应用WebSocket、重建SSH执行进程，等待busy fence自然到期；
unknown时仅query同UUID。持久journal拒绝重复handoff，恢复后正面核对唯一券商票号并关闭归档。
本次为ASGI WebSocket和真实SSH进程重建，不声称公网WSS丢包或API进程崩溃通过。
不要盲目重跑失败驱动，先核对原UUID和broker事实；所有journal/结果/generation保留。


## 2026-12-09 Archive timestamps

Closed order payloads include the broker-native `open_time` and `close_time`. Legacy `broker_time` remains unchanged for protocol compatibility. The backend preserves the native strings and does not infer UTC without a verified account timezone.
