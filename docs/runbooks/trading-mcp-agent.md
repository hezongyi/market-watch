# Agent 接入 MT4 双账户交易

开发实例 `mw-dev` 提供 HTTPS MCP 入口 `https://quant.kookvv.com:8443/mcp`。
私有配置 `~/.config/market-watch/mcp/mw-dev-trading.json` 指向独立交易凭据和开发 CA。
凭据期限见配置中的 `credential_expires_at`。续签使用同一 Agent 和既有交易 scopes。

单账户配置沿用 `account_id`。多账户可增设 `account_ids` 数组，列出允许客户端操作的账户；
服务端逐账户检查 grant。用 `trading_list_accounts({})` 取得已授权账户的环境、脱敏身份、
币种和交易开关。选择账户后，每次读取、保存草稿、查询计划和提交步骤都显式传该 ID。
手机左上角可切换账户，实盘初始关闭，仍可查资金、持仓、历史及准备草稿。开启交易和批准计划均在手机完成。
交易连接使用 `trading:read` 和 `trading:write`，行情研究继续使用原有行情连接。

## BTCUSD 周末验证

使用 Dukascopy Demo 的 `trading_get_state` 核对 BTCUSD 合约、报价与 `capture_sources.BTCUSD`。
动态捕捉原样传入该绑定，并指定 H4 或 D1 和最大追入距离。历史版本在保存时锁定，日界线为 UTC 00:00。
历史使用自建 Dukascopy BTC/USD Bid，最新分钟线来自同一账户 MT4 的已收盘 M1。
每次最多取 2880 根，后台保留七天。长时间断线造成数据缺口时等待回补。
自建历史版本不被覆盖，交易绑定仅供 OMS 使用，不能当作通用组合 ID 传给行情工具。

验收预检命令 `python -m alerts.trading.acceptance` 增加可选的 `--btc-only`。
它检查空仓模拟账户、合约与该账户的行情绑定，保留执行权限和报价时效检查。
美元线性合约按每手 BTC 数量、手数和价格距离计算止损风险。CHF 账户同时存在其他品种敞口时，
仍需有效换汇报价。账户权益继续按券商的账户币种展示。预检通过后仍须按以下批准流程核对券商回执。

## 新 Agent 会话

本机已安装包装入口：

```bash
mw-trading-agent
```

它调用 `mw-mcp-use` 的连接启动器，为新 Codex 会话加载交易连接、私有令牌环境变量及开发CA，
不把令牌写入命令参数或全局TOML。包装器仅存在于本机，未提交私人配置。
已开始的会话不会自动增加原生工具；这次实际验收使用官方SDK直接连接同一HTTPS MCP。

只检查配置解析、不启动模型：

```bash
mw-trading-agent mcp get mw-dev --json
```

实际网络验证必须调用工具，不能用配置解析成功代替。

## 当前会话的实际 HTTPS 调用

仓库根目录执行，Python环境使用 `requirements.lock` 中的官方MCP SDK依赖：

```bash
python scripts/trading_mcp.py \
  --config ~/.config/market-watch/mcp/mw-dev-trading.json \
  --output /private/task/tools.json

python scripts/trading_mcp.py \
  --config ~/.config/market-watch/mcp/mw-dev-trading.json \
  --tool trading_get_state --args-file /private/task/state-query.json \
  --output /private/task/state-result.json
```

参数文件为JSON对象；`account_id` 从已授权列表选择，并与该次计划所属账户精确一致。输出使用新文件名，
保留实例、endpoint、时间、初始化结果及完整工具返回，文件0600。报价、订单及券商事实也按私有资料保管。
客户端校验TLS、拒绝重定向、不自动重试写操作，只使用当前凭据发现且在客户端允许列表内的交易工具。

## 一次计划的操作顺序

1. `trading_get_state`：核对所选账户的身份和环境、完整且新鲜的快照、合约版本、报价、USDCHF换算报价、在途/unknown及当前敞口。
2. `trading_save_plan`：保存固定参数的版本草稿。新计划 `expected_version=0`；修改带 `plan_id` 和当前版本。
   保存请求及 `idempotency_key` 后再发送，不从历史计划继承风险默认值。
3. `trading_preview_plan`：预检；后续引用入场步骤的改单/平仓在成交后再次校验。预检成功不保证成交。
4. 用户在登录页面查看版本和digest，点击“批准当前版本”。用户明确委托Agent批准该次模拟验收时，
   可以通过临时登录会话及CSRF批准，记录委托来源并在验收后撤销该会话；不得记作用户手机点击。
   MCP无批准工具，不能据一次委托开放未来任意计划的自动批准。
5. 选择明确执行方式：逐步 `trading_submit_command`，或用 `trading_control_plan` 激活既有条件计划由后台执行。
   手动MCP验收时只批准，暂不激活，避免将后台提交误记为MCP提交。
6. `trading_get_command` 回查同一UUID直至券商结果。`accepted` / `dispatched` / `executing`不算成交。
   每步确认后等待完整快照同步，再执行依赖步骤。
7. `trading_list_events` 核对事件；全部平仓/撤单、无在途/unknown，并有正面券商关闭证据后，再用
   `trading_control_plan(control="archive")` 归档。

手机计划直达链接：`https://quant.kookvv.com:8443/m/trading?account=<account_id>&plan=<plan_id>`。
链接不含登录会话；用户使用自己的登录状态。批准和激活是两个不同操作。

执行步骤请求形状：

```json
{
  "account_id": "<exact-granted-account>",
  "plan_id": "<saved-plan>",
  "version": 1,
  "step_id": "<approved-step>",
  "idempotency_key": "<persist-before-first-send>"
}
```

读取结果在输出 `result.structuredContent`；先检查 `result.isError`，不能把HTTP200视为业务成功。
写操作超时后先查询原计划/指令；如需要重放，只使用原请求和原key。不能改key或价格逃避unknown。
计划修改产生新版本，需要重新批准，旧批准不覆盖修改内容。

## 连续调用与限流

单次CLI会执行initialize、initialized通知、发现工具和业务调用，每步都占用服务端HTTP请求额度。
默认每凭据60次/分钟。不要在高频循环中反复启动单次CLI或重复initialize；连续查询复用连接：

```python
import asyncio
from scripts.trading_mcp import open_client

async def read_back(config, account_id, plan_id):
    async with open_client(config, "mw-dev") as client:
        state = await client.call("trading_get_state", {"account_id": account_id})
        plan = await client.call("trading_get_plan", {
            "account_id": account_id, "plan_id": plan_id,
        })
        return state, plan
```

复用客户端串行处理调用并间隔至少1.3秒，为默认额度留余量；同凭据其他进程或更低配置额度仍可能触发429。
不会修改额度、创建新凭据绕限流或自动重试写入。429/传输错误后先查原UUID/计划，不换key重开仓。
2026-12-07真实验收遇到的限流在首笔成交后停止后续提交，原持仓有SL/TP；核对原UUID和持仓后，
使用原批准计划及原key继续改单和平仓，最终全部成功、无重复开仓。验收证据见下方记录。

## 运维与结束条件

Agent授权、后端账户enabled、EA `PermitDemoTrades` 是三个不同层次。MCP不提供启用账户或开启EA的工具。
只在已授权的独立Demo验收临时启用后两项；完成时先核对0订单、0在途/unknown，再禁用后端及EA。
禁用不是平仓；不得通过改数据库终态、删除journal/代次/锁或重发订单解决不确定结果。

遇到结果unknown、快照不完整、身份/规则不匹配、报价或CHF换算过期、审批版本变化，立即停止新增操作，
保留原UUID及证据。客户端不会签发/续签凭据，也不会切换到生产或其他账户。

协议和全部字段见 [Trading MCP契约](../contracts/trading-mcp.md)；
Windows及开发实例操作见 [MT4验收手册](../../adapters/mt4/ACCEPTANCE.md)。

本次实际联调结果见 [MCP交易闭环验收](../verification/mt4-mobile-mvp/mcp-20261207/README.md)。

## 单笔计划的次晨对账

1. 调用 `trading_get_state` 核对 UTC 快照时间、账户币种、桥接和券商状态。按返回的分页游标取完持仓。单独标出未归属本计划的活动订单。
2. 对上一日的批准计划调用 `trading_get_plan`。按 `broker_review.orders` 记录票号、实际手数、有效 SL/TP。用 `history` 核对退出手数和券商平仓价；字段缺失时填“未提供”。
3. 下一动作取 `broker_review.next_steps`，结合批准版本的条件、`entry_deadline`、`expires_at` 和计划状态说明是等待、需要激活还是管理已截止。用 `trading_list_events` 核对触发依据及券商回执。待核对的原命令按 UUID 查询。
4. 摘要写明“实仓及保护、下一动作、异常”。列出历史截断、`quantity_difference`、`protection_conflicts`、`unresolved_commands`。在手机「交易 → 计划」点开同一版本可逐项对账。晨检的运行时间由使用者选定。

已安装的告警观察入口也可以单次输出 Markdown 晨检。使用观察凭据和要核对的计划 ID，输出可交给日常助手或另存为 Obsidian 笔记。该模式只读取交易 MCP，按账户分页收集活动订单，不启动模型，也不改变告警定时器。将 `oms_morning.py` 与 `alert_observer.py`、`mcp_connection.py` 一起安装。

```bash
python ~/.local/share/market-watch-observer/bin/alert_observer.py \
  --instance mw-dev --config ~/.config/market-watch/mcp/mw-dev-observer.json \
  --morning-plan "$plan_id"
```

### 2026-12-08 开发实例验收（UTC+8）

- 上一根已收 EURUSD H4 低点减 0.3×ATR14 的模拟计划在入场窗口内没有触发，零指令归档。随后用固定的联通性测试位触发同一 H4 计算链，实际下穿样本为 1.08705。按当时可见高点 1.08718 加 0.00080 得到止损 1.08798。
- 独立 CHF Demo 卖出 0.02 手，成交价 1.08709。按已批准的执行依赖平掉 0.01 手，券商换票后按原指令查询确认余票，再平余下 0.01 手。券商历史平仓价为 1.08716、1.08719。计划归档，持仓、挂单、在途和未知命令全部为零。
- 临时登录会话注销后返回 401。后端账户和 EA 权限恢复关闭。观察消费者使用独立凭据，交易 worker 在独立容器中执行这些规则。画线退出与两个条件同时触发在隔离用例中验收。
- 开发主机使用 Ubuntu 本机 Docker 的 `mw-dev`。已登录的用户可打开 `https://192.168.7.232:18443/m/trading`。本轮沿用私有启动清单，服务级启停如下。日常使用保持开发实例运行。

```bash
launcher="$HOME/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json"
docker compose -p mw-dev -f "$launcher" up -d --no-build --no-deps api trading-worker web
# 维护窗口中，核对未决指令和余仓保护后执行
docker compose -p mw-dev -f "$launcher" stop trading-worker api web
```

部署前后清单保存在开发主机 `~/.local/share/market-watch-dev/updates/oms-lifecycle*-20261207/`。回退时先暂停新增入场、核对余仓和未决指令；只从对应前置清单恢复本轮变更的这三个服务镜像。Windows Demo 的前版 EA 源码和编译文件存放于安装目录 `Private\oms-lifecycle-candidate\previous`。

## 已成交计划追加管理

先在指定账户用 `trading_get_plan` 核对生效版、最新草稿和余仓。保留成交入场及其 ID，把版本化保护、平仓条件和期限写到同一计划的草稿。调用 `trading_preview_plan`，说明持仓、报价侧、阈值、预计数量、立即动作和阻断项。用户在手机审阅并批准应用后，重新取得生效版、`watch.next`、`rules` 和原指令，核对执行状态。切勿通过再次提交入场来启动管理。已有草稿期间旧批准版继续按原有状态运行。

### 接管和转交已有持仓

先用 `trading_list_positions` 查看账户内的管理者、代次和余量，移动端看到的票号可能只是部分平仓后的余票。按[托管契约](../contracts/trading-mcp.md#批量托管与转交)准备目标草稿。用 `trading_preview_plan` 对照每笔的基准来源、继续或停用的规则和立即会执行的动作。将结果交给用户在手机上确认。原计划在确认前继续有效。用户确认后重新读取目标计划和来源计划的事件，以交接 ID 和持仓代次核对归属。超时先查原请求，不能用新草稿重复执行。不要用停用原计划和另建即时单代替交接。

### 复用规则

使用 trading_list_templates 在当前账户读取目标版本。核对 body.required，逐项补齐本次目标、合约、行情、止损、手数、风险上限与期限。每笔引用独立的步骤 ID，清除历史规则编号。缺前置动作、画线失效或券商快照不完整时先报告缺项。将展开结果及 template_source 一并保存为草稿，预检后请用户在手机审阅。trading_save_template 仅写模板修订，不能批准或发单。更新或归档模板不会修改已批准计划。


## v2.3 组合计划的拟定与复核

1. 读取账户与持仓，确认目标账户、入场方向、管理时限、保护和风险授权。按[组合规则契约](../contracts/trading-mcp.md#市价组合计划)拟定草稿并预览。报告本次会立即触发什么，哪些规则将保留、停用或等待核对。转交整组前核对全部管理者及代次。
2. 由用户在手机核准版本。首次组合入场在批准时已登记命令，助手无需再次发单。独立手工操作也要审阅对原管理计划的影响。
3. 通过 `trading_get_plan` 核对版本、规则、当前持仓和时间线。按命令 UUID 区分受理、派发、成交、未知和对账。预估平仓量与真实平仓量分开报告。转交后通过 `trading_list_positions` 重新读取管理者。
4. 复盘按交易组读取 `trading_get_group`，核对 `quantity_complete`、`net_complete`、`realized_count` 和 `net`。金额使用账户币种。跨计划只累计去重后的成交事实。
