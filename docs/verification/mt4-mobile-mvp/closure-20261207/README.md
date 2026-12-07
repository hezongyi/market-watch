# 开市后动态来源及断线恢复补充验收（2026-12-07）

本轮仍只使用 Ubuntu 本机 Docker 开发实例 `mw-dev` 与 `win-think` 的独立 CHF Demo。
入口为 <https://quant.kookvv.com:8443/m/>。不提交 Git、不处理 PR/CI、不发布生产、不做真实账户交易。
实际候选仍为 dirty `f734097c` 基础；本轮没有修改 API/Web 镜像或数据库结构。

## 分析来源

重新获取 OANDA SG 常规时段、假日安排、支持页，三页 HTTP 200。获取时间、URL 和内容 SHA256
在 `sources.json`。USD_CAD 加入生成器的显式白名单，与 EUR_USD 使用普通 FX 时段；黄金仍使用
单独时段，NZD/TRY 不放通。新增测试覆盖闭市边界、审核窗到期及品种身份不匹配。

仅更新开发 launcher `ALERTS_OANDA_LIVE_SESSION_PROFILES` 中 EUR_USD、USD_CAD、XAU_USD 三项，
审核窗为 `[2026-12-07T00:00Z, 2026-12-08T00:00Z)`，修订为
`oanda-sg-live-hours-reviewed-2026-12-07`。假日页未列本窗口特殊项不代表未来假日完整。
不自动续期；到期必须重新查证。保留原有其他 profile、供源配置、凭据和所有规则。

定向重建 api、trading-worker、data-worker、market-runtime、notification-worker，使用原镜像，
不运行 migrate。Web/TLS/ntfy 未重建。私有 launcher 路径仍为
`/home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json`。
回退候选在 `/tmp/mw-mt4-closure-20261207-private/run.before-calendar.json`；只提取本轮三项 profile，
不可整份覆盖后续配置。

重建后实际观察到确认链路 recovering，随后自然恢复，无清错误/跳过确认/伪造价格。
三品种真实 `confirmed_tail_ready=true`、报价新鲜、H4 ATR14 初始化成功的同次采样保留在
`source-readiness-plan-start.json`。ATR使用当前各自 active revision 的完整来源共享指标，
按 H4 冻结；不是复用上一阶段旧修订的 ATR。某次就绪不保证以后每次报价均新鲜；
无新 tick、确认异常或审核窗到期仍阻断，并清除 crossing baseline。

## 丢回报与进程重建

使用既有隔离 project `mw-mt4-mvp-20261206` 的 PostgreSQL 14.24 `*_test` 数据库，新增随机
`trading_real_fault_*` schema，保留测试账本。未在 mw-dev 持久数据库进行故障注入。
正常桥接先停止且确认独占锁释放；临时 SSH RPC 使用原 FileTerminal、FULL SQLite Journal、EA
及同一真实 CHF Demo。身份与凭据只在私有配置中，EA代次/journal/结果文件不清空。

隔离后端使用真实 FastAPI 交易 HTTP 路由及登录/CSRF校验、ASGI WebSocket 路由。
真实券商 EURUSD 0.01 手带初始 SL/TP 成交后，故意扣留回报，关闭 WebSocket、释放后端连接池，
关闭并重新建立 SSH 执行进程。等待真实20秒 busy fence 到期，重连得到下一 generation。

后端先进入 unknown，HTTP 写入被冻结；仅 query_results 查询同 UUID，得到持久终端回报后恢复
succeeded。重复 Journal.receive 返回 false，没有再次 FileTerminal.execute。
同幂等键和新幂等键再次请求同批准步骤均返回原 command UUID。
随后批准计划中的 close 完成，显式历史仅新增一个 ticket，计划 archived、隔离账户禁用、0订单。
详细时间线及命令/券商事实见 `real-lost-receipt-trace.json` 和 `real-lost-receipt-result.json`。

本证据覆盖 ASGI WebSocket 断开和真实 SSH 执行进程重建，**不证明公网 WSS 丢包、API服务进程
崩溃或操作系统重启**。正常开发桥接随后恢复 WSS 在线。

## 本地检查

源挂载到实际依赖镜像，隔离 PostgreSQL，交易全套及运行会话回归 **120 passed / 27.15s**；
仅3项既有 Alembic 配置弃用提示。Ruff 和 `git diff --check` 通过。
本轮 Spec/Standards 独立定向复核均无新增 P1/P2。

## 动态计划（六步及归档完成）

首份黄金向上穿越计划在10分钟窗口内未触发，0指令，自然 expired 后 archived。
没有改其阈值或伪造价格来制造成交，保留 `dynamic-untriggered-result.json`。
第二份独立批准的向下穿越计划，固定 SL 版本，已在真实价格越过冻结阈值后入场。
MT4报价负责执行，自建价格不充当券商成交价。

已确认的五步：XAUUSD 0.02 sell（初始SL3773.225、TP3764.225），实际成交3769.985；
原始 R=3.24，0.1R阈值在真实采样0.2993827R时被穿越，SL改为实际成交价3769.985，TP保留；
按原始数量各平0.01。半平后的新ticket由明确券商记录自动恢复，再全平余量。
最后创建3820.225的0.01 sell_limit，初始SL3823.225、TP3814.225，在原定
2026-12-07T02:56:46.948Z到期后由后台撤销，02:56:50.610Z确认计划 archived、0订单。
验收端0次 commands POST、0次人工 reconcile。
`dynamic-plan-live-checked.json` 保存五步券商事实与真实条件证据；本阶段Spec复核无新增P1/P2。
六步完整回报与事件见 `dynamic-plan-final.json`；只读条件采样见
`dynamic-condition-observations.jsonl`。初始保护、实际成交保本、两次0.5原始份额、换ticket关联、
到期取消同一挂单及正面证据归档均已核对。

## 权限及资源收尾

正常开发账本最终 **14计划 archived、38指令 succeeded、0在途/unknown、0订单**。
隔离数据库另有2条成功指令，不混入开发计数；Windows持久journal共40条，awaiting_result=0，
EA40个 executing、40个 result 全保留。可见终端历史18行，EA诚实标记历史窗口可能截断；
本次归档依赖明确匹配的关闭/撤销事实，不依赖票号消失或全量历史假设。

已用运维CLI关闭开发账户，再通过精确独立终端图表恢复 `PermitDemoTrades=false`。
正常 agent/EA/broker 在线、快照新鲜完整；正式两任务 Running、0自动trigger，独立执行链1条。
本轮临时任务及SSH脚本已移除，不改原MT4，不删lock/journal/generation/unknown备份。
`final-account.json`、`final-windows.json`保存最终实测。

只撤销本轮短期验收登录会话，并用原cookie核验 HTTPS 401；其他用户会话及长期桥接token不动。
实际验证见 `session-revoked.json`。临时auth和binding副本随后删除，私有回退/来源配置仍保留。
本轮运行脚本与格式整理后的留档版本分别记录SHA256，留档说明在 `harness/README.md`。

到期前若需要继续运行动态分析，须按runbook重新查证日历；当前审核窗在新加坡时间
**2026-12-08 08:00**结束，不自动延长。应用启动/停止沿用上一级记录和
[操作手册](../../../../adapters/mt4/ACCEPTANCE.md)，只控制mw-dev及独立Demo任务。
Android 真机、新全库备份恢复和 H4 根部策略确认继续暂缓。
