# OMS 独立行情值守操作手册

适用开发环境，PostgreSQL 14.24，首批限 Dukascopy Demo EURUSD。现有实盘及未选中的模拟账户继续原路径。操作前阅读[接入指南](../../adapters/mt4/ACCOUNT-ONBOARDING.md)和[验收记录](../verification/2026-12-25-oms-market-data-v3.md)。

## 1. 先核对

记录部署来源、Git SHA、API 与所有 worker 镜像、迁移头、PostgreSQL 版本和连接余量。确认已发布 M1、H1/H4/D1 制品可由交易进程直接读取。确认实际 Agent 的 WSS 主机与证书签发链。区分主机时区、纽约交易日、服务器时钟与 UTC。检查各账户当前代次、票据、持仓数量、保护、挂单、在途命令、下一次值守时间和品质授权。不在共享入口试断实盘。

在仓库根目录使用项目 Python 环境。内部账户 UUID、日历证据与导出仅保存在私有目录。下列命令不包含桥接凭据。

```bash
export PYTHONPATH=backend
umask 077
python scripts/audit_oms_market_inputs.py --environment demo --account "$DEMO_ID" \
  --symbol EURUSD --frames H1,H4,D1 --bars 30 --as-of "$UTC_CUTOFF" \
  --candidate "$PRIVATE/candidate.json" --include-journal --output "$PRIVATE/inventory.json"
```

候选文件的 history、terminal 分别为 Calendar Profile。核对来源、通道、环境、账户范围、品种、Bid、审阅起止时间、休市依据及版本。截止时刻为带时区 UTC，使用已存在的绑定。只读脚本使用一致性快照、只允许 SELECT 并回滚。制品读取有共享行锁，避免在大批制品回收时执行。事件时钟近似可见时间。超过通用窗口且没有计划保留的修订不能据此证明当时可用。

## 2. 准备候选

以下操作默认执行校验后回滚。仅在核对通过并准备应用到对应 Demo 时为单个命令追加 --apply。历史版本由已有维护进程导入、发布并构建周期制品，先等待发布再配对。无官方依据的年度日历不能通过复用圣诞周样本补齐。

```bash
python scripts/oms_demo_market.py history --account "$DEMO_ID" --dataset "$ORIGINAL" --profile "$PRIVATE/history.json"
python scripts/oms_demo_market.py pair --account "$DEMO_ID" --dataset "$CANDIDATE" --profile "$PRIVATE/terminal.json"
python scripts/oms_demo_market.py select --account "$DEMO_ID" --symbol EURUSD --revision "$REVISION" --review "$REVIEW_ID"
```

配对保留旧修订。选择只针对后续新计划。旧计划继续使用审批所载版本。回退新建选择时，用同一 select 命令选回已核实且新鲜的旧修订。若旧版不再新鲜，先恢复同源输入。禁止猜测选择或修改原日历。日历到期前 30 天检查运行日志，经审核后另建版本。

## 3. 启用范围

变量使用私有 backend.env，集合均为 JSON 数组，默认空。计算开关需同步配置 API、trading-worker 和 notification-worker，才能同时得到详情页状态、计算与进程告警。

| 变量 | 作用 |
|---|---|
| ALERTS_OMS_DEMO_BASELINES | 每个品种一个已发布历史数据集 ID。收到匹配品种后自动准备新 Demo，不启用交易，不替换已有映射 |
| ALERTS_OMS_COMPUTE_PAIRS | 使用 `UUID:*` 按账户覆盖所有已绑定品种，也可用 `UUID:EURUSD` 限定品种。仅影响指标计算和相关记录，不改变交易授权。仅已启用 Demo 且存在同账户同来源实际需求时推进 H1/H4/D1 |
| ALERTS_OMS_GATEWAY_ACCOUNTS | 独立入口允许的 Demo UUID，由覆盖配置生成 |
| ALERTS_OMS_RECOVERY_PAIRS | 使用 `UUID:*` 按账户覆盖所有已绑定品种，也可用 `UUID:EURUSD` 限定品种。仅影响指标计算和相关记录，不改变交易授权。仅独立入口与支持协议的模拟终端协商补数 |

每次只变化一个范围。独立计算单并发，额外数据库连接上限 1，网关池 2 无溢出。还需预留迁移、监听及运维连接。普通市场计算与交易计算竞争同一租约，交易最多多用 4 个待算名额。只有失去需求且无有效消费租约的交易预留任务会暂停并保留检查点。回退前应排空专用任务，旧二进制不理解 standby。没有来源标记的旧 pending 交给兼容普通调度处理，禁止批量修改状态。

## 4. 入口切换

```bash
python deploy/ubuntu/oms_gateway.py --account "$DEMO_ID" --output "$STATE/gateway"
python scripts/oms_demo_market.py gateway --account "$DEMO_ID"
python scripts/oms_demo_market.py public --account "$DEMO_ID"
```

后两条分别预检切入与切回，不能连续实际应用。覆盖文件目录须为新目录。检查生成的精确路径和 Compose 合并结果。STATE/gateway-mode 标记存在时 mw_dev.py 加载 gateway/compose.json。旧 API 必须先具备同一所有权检查。没有无中断的账户隔离条件时，仅运行隔离演练。

1. 保持券商保护。停该 Demo 的新增风险，核对已派发和未知命令，确认无即将触发的计划。停该 Demo 的旧 Agent 连接，等待 20 秒有效期自然结束。
2. 启动独立 Gateway 并核对 /readyz、数据库及角色心跳。核验 Nginx 配置和证书，在入口可隔离时切入该 Demo 路由。应用 gateway 所有权后再恢复这个 Demo 的 Agent。禁止强制清除旧代次。
3. 新连接必须上报完整快照。按账户核对代次、票据、未决回执、手数、SL/TP、审批版本、分钟边界和运行日志。不得用 readyz 代替交易角色健康。先验证只读，再按已有批准范围验收。
4. 如需回退，停止新增风险并对账，停该 Demo 连接，确认新代次退出后应用 public，恢复原精确路径。逐票核对并确认无重复命令。保持兼容 API 和旧计划所需版本。停独立计算之前确认共享调度接管、专用任务已排空。禁止删除证据或自动降级交易条件。

## 5. 运行核对和复盘

数据管理 → 自建行情 → 具体品种 → 模拟计划行情，查看依赖周期、聚合等待、最早确认边界与日历。报价在线不代表分钟连续。终端 M1 最多回查 3 天，每页 240 分钟，间隔 30 秒，最多 3 次。周末前时钟偏移无法证明时保留缺口，空响应不代表休市。账户在途交易优先。仅对确定影响计划的持续等待、人工处理或恢复记录事件。外部通知遵从计划既有配置。

导出原始修订使用 --include-journal。导出趋势计划使用 --timeline-rule 并指定 --output，输入含 plan_id、version、step_id、symbol、完整批准 signal、started、deadline、stop、budget_usd、lot_cap、contract。时间以 UTC 毫秒表示。contract 提供 symbol、version、tick_size、tick_value、lot_min、lot_step。按实际审核版本核对参数，风险为历史合约的估算。只接受已结束观察窗口、有真实决策记录的版本。无可证的首柱、期间或决策只做静态盘点。

```bash
python scripts/audit_oms_market_inputs.py --environment demo --account "$DEMO_ID" \
  --symbol EURUSD --as-of "$UTC_CUTOFF" --timeline-rule "$PRIVATE/rule.json" --output "$PRIVATE/timeline.json"
python scripts/replay_oms_candle_quality.py --snapshot "$PRIVATE/timeline.json" --symbol EURUSD \
  --timeframe H4 --from "$START" --to "$END" --as-of "$UTC_CUTOFF" \
  --policy anchor_scope_v1 --output "$PRIVATE/replay.json"
```

核对订单时使用交易事件、命令和终端回执。输入回放只复核当时的判断，不推断实际成交。90 天为修订留存目标，超过目标只报告候选。没有独立可重建基线不得物理回收。

### 开发实例切换补充

- 生成配置后与正在运行的 TLS 配置比较证书路径。手机入口可能使用 /certs-mobile，保留现有证书。逐账户检查 Windows 实际连接目标和任务重启策略。
- 停止任务后连续检查快照与代次。若任务自动恢复，暂停切换，先安排单账户维护窗口，确认旧连接停止。网关健康先于账户重连，需等到新代次、完整快照和分钟推进再确认恢复。
- 检查实际 Compose 启动文件与覆盖文件均保留独立网关及兼容镜像，尤其留意并行开发任务替换 API。已切换的账户必须先回到公共入口并对账，才允许移除独立网关。公共 API 不可回退到不检查所有权的版本。

## 6. 核对已记录的决策

从本分支工作树使用只读工具。输入已批准模拟计划及其版本。

```bash
PYTHONPATH=backend python scripts/replay_oms_decisions.py --account "$DEMO_ID" --plan "$PLAN_ID" --version 1
```

工具核对已记录的收盘值与阈值，趋势线和均线同时核对前值穿越。match 表示与记录一致，mismatch 需复核批准版本和决策证据，unknown 表示证据不足。执行结果按命令核对版本。旧到期记录没有版本时仅在唯一已批准版本且事件发生于批准之后归属。缺少判断事件时不能把命令成功当作行情质量证明。逐分钟历史重建使用第 5 节工具。

Windows 任务停止后检查该模拟安装目录下 Python 进程的启动时间及父子关系。任务包装进程退出时子进程可能仍在运行。核对终端目录、账户与连接后，仅重启对应的模拟 Agent。查验 minutes.status、minutes.tsv、minutes.json 的时间与代次，避免把上一次结果当作本次成功。先更新 Gateway，再安装支持拒绝回执的 EA，避免旧网关拒收新字段。
