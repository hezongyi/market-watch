# Trading MCP v1

v2.2 候选的 `trading_get_plan` 可返回批准版本的 `supervision`。生命周期仍看 `state`。最近检查、成功判断和输入分别使用 `last_checked_at`、`last_evaluated_at`、`input_at`，均为 UTC 毫秒，缺失返回 null。`status` 为 unknown、pending、interrupted、paused、waiting、watching 或 inactive。`reason` 和 `next_action` 用于解释。结果未知时只查询原 `command_id` 并核对券商事实，禁止重发。

All 19 tools are registered in `alerts.trading.capabilities`. Input schemas are generated
from `alerts.trading.schemas`; HTTP and MCP call the same transaction-only Interface.

For the configured development Agent, official HTTPS SDK client and phone approval workflow,
see [Agent connection runbook](../runbooks/trading-mcp-agent.md).

| Tool | Scope | Input model |
| --- | --- | --- |
| trading_list_accounts | trading:read | Empty |
| trading_list_templates | trading:read | TemplateQuery |
| trading_list_positions | trading:read | PositionQuery |
| trading_get_group | trading:read | GroupQuery |
| trading_archive_orders | trading:read | ArchiveQuery |
| trading_plan_history | trading:read | PlanHistoryQuery |
| trading_archive_detail | trading:read | ArchiveDetail |
| trading_monthly_pnl | trading:read | MonthlyQuery |
| trading_monthly_orders | trading:read | MonthlyOrdersQuery |
| trading_equity_history | trading:read | EquityHistoryQuery |
| trading_save_template | trading:write | SaveTemplate |
| trading_get_state | trading:read | StateQuery |
| trading_list_events | trading:read | EventQuery |
| trading_get_plan | trading:read | PlanQuery |
| trading_preview_entry_stop | trading:read | StopPreview |
| trading_preview_plan | trading:read | PlanQuery |
| trading_get_command | trading:read | CommandQuery |
| trading_save_plan | trading:write | SavePlan |
| trading_submit_command | trading:write | SubmitCommand |
| trading_control_plan | trading:write | ControlPlan |

Existing market/alert scopes grant no trading permissions. Operators must also grant the
agent ID access to an exact account (and write separately). Bridge tokens grant no MCP
permissions. Each demo or live binding has its own execution switch. Discovery returns masked identities and
the switch state for each granted account. All other tools require an explicit account ID.
A disabled account permits reading, saving and previewing drafts. Enabling execution is a
separate authenticated phone action and does not approve a revision or restart a stopped plan.

Save an immutable draft with `account_id`, `expected_version: 0`, `idempotency_key`, `spec`.
The spec includes expiry, cumulative account risk in USD and ordered, named steps. Every
step has an exact intent: symbol, contract version, action, quantity/protection and explicit
spread/deviation/loss limits. No risk defaults are inherited from historical plans.

Read `trading_preview_plan` with `{account_id, plan_id}`. The phone shows the entire current
revision and its digest; only a logged-in browser with CSRF may approve that version using
`POST /api/trading/approve`. **There is no assistant approval tool or approved=true flag.**

After mobile approval, submit `{account_id, plan_id, version, step_id, idempotency_key}`.
The approved step determines the intent; callers cannot expand it by passing new parameters.
Keep the same idempotency key after timeout and query `trading_get_command` with the returned
command ID. Accepted/dispatched/executing are not broker success. Pending acceptance is not
a fill. Repeated submission of the same approved step resolves to the original command.

Editing creates a new revision awaiting approval. Existing commands remain bound to the old
approved revision. Controls are explicit: activate, pause_entries, stop_management, archive. These do
not imply cancel or close; those require separately approved, ticket-specific intents.
Archive requires a fresh complete snapshot, no active/unknown command or live plan exposure,
and explicit broker closure history or verified close/cancel/remainder receipts. Missing tickets
alone never prove closure. Filled positions are preserved at expiry; failed expiry cancellation
stops management with unresolved-pending evidence.

`StateQuery` accepts `order_offset`, `history_offset`, `plan_offset` (nonnegative). Pages contain
at most 200 orders, 50 broker-history rows, 20 plans; `page.next_*_offset` identifies continuation.
`EventQuery` accepts optional plan/command filters and opaque `before`, limit 1–200 (default50).
The phone export labels account identity, export time and currently loaded scope; it is not a
complete broker statement. Account grants are rechecked even when a write-operation is replayed.

Versioned M3 conditions: `mt4_bid_v1`, `mt4_r_v1` (long Bid / short executable Ask), and
`composite_atr03_h4_v1`. Dynamic bindings pin composite/revision/history-version/mapping/calendar;
use the existing authenticated self-built live owner and shared full-origin H4 ATR14 engine,
observed valid bars, multiplier exactly0.3. Latest ended-H4 ATR stays frozen within the current
H4, including an input outage. Recovery and threshold/version/epoch changes reset the crossing
baseline; they cannot create a synthetic crossing. Plan condition evidence exposes availability.
The actual live full-origin warmup path still needs acceptance evidence.

Candidate `candle_capture_v1` is a separately approved, single-entry short plan. Its condition
uses `kind="candle_capture"`, `source="candle_capture_v1"`, and a pinned `capture` binding:

```json
{"kind":"candle_capture","source":"candle_capture_v1","capture":{
  "composite_id":"<composite>","revision_id":"<revision>",
  "calendar":"ny17","timeframe":"H4","period":14,
  "multiplier":"0.3","max_chase_atr":"0.1"}}
```

The associated opening intent must use `entry_policy="candle_capture_v1"`,
`order_type="sell_stop"`, and `sizing="risk_budget_usd_v1"`; fixed price and SL are omitted
from the draft because the approved reference candle supplies them. Supported periods are H4
and D1. The worker selects the latest confirmed closed candle, computes its shared ATR14, then
sets entry to low minus 0.3 ATR and initial SL to high plus 0.3 ATR. It requests enough bars to
warm the indicator; missing history/confirmation leaves the condition pending and creates no
order. Every new closed candle rolls an untriggered pending stop only after authoritative
order reconciliation. A quote crossing freezes one opportunity. If the old stop is still
pending, the worker confirms its cancellation before considering one market catch-up, bounded
by `max_chase_atr` and freshly sized against the approved risk budget. Before each pending
order action, the self-built source quote must remain within the approved `max_deviation` of
the MT4 Bid; a larger gap pauses the plan for source/broker mapping review.

After a confirmed fill, the next confirmed breakout candle can produce one protective SL at
its high plus 0.3 ATR. The target is frozen and can only tighten the short stop; a non-improving
target ends the protection step. Unknown/failed receipt or a conflicting broker snapshot moves
the plan to review. `ConditionState.evidence` exposes lifecycle states such as `waiting`,
`updating`, `cancel_before_market`, `market_catchup`, `entry_filled`, `managing`,
`protection_pending`, `needs_review`, and `expired`, plus the selected candle, prices, command
IDs and one-time protection result. Entry expiry/pause cancels pending entry work while an
already filled position continues its broker SL/protection reconciliation. This is a code
candidate; it has not been verified against a live MT4 terminal or authorized for live orders.

`root_policy=fixed_sl_v1` preserves the explicit approved SL. The optional
`submit_observed_h4_demo_v1` freezes the observed current H4 root at submission; this is an
explicit Demo candidate, not confirmation of the original strategy's root-freeze policy.
`sizing=risk_budget_usd_v1` floors to lot step, with supplied lots as a ceiling.
`sl_policy=entry_break_even_v1` uses actual original entry before fees. Original-position exit
fractions consume separate approved shares even if a partial close keeps the same ticket.

Omitting protection preserves the broker value. TP0 clears take-profit. Both environments
require a positive effective stop on opens and modifications. Legacy Demo clear requests
cannot execute. Closing and cancelling an unprotected ticket remain available.

`trading_get_state.equity_risk` estimates all positions and pending orders at their stops in
deposit currency. It compares this value with the observed calendar-year account equity peak
(UTC+8), scaling the reference for broker-reported balance and credit flows. Missing quotes,
stops or cash evidence leave the affected metric unavailable. At more than 15% drawdown an
account latch blocks new risk until an authenticated mobile user resumes after recovery.
Preview, submission and dispatch also test the proposed exposure. `trading_equity_history`
returns the four hourly values per account, with actual capture time, gaps and up to 167 hours
of moving-average warmup before the requested period. Hourly history begins on installation.

`spec.notify_ntfy` defaults false. Result/unknown/rejection/management-blocked events always
create a durable trading notification; only an approved explicit opt-in queues Outbox delivery.
Delivery obeys existing trading-alert `quiet_enabled` settings (not `system_quiet_enabled`) and
the global delivery switch. Notification acknowledgment only records receipt. The phone can
open the associated plan/command read-only; neither a notification click nor receipt executes.

Important error codes: FORBIDDEN, NOT_FOUND, VERSION_CONFLICT, IDEMPOTENCY_CONFLICT,
NOT_APPROVED, PLAN_EXPIRED, PREVIEW_BLOCKED, TICKET_CONFLICT, INSTRUMENT_CHANGED,
QUOTE_STALE, SPREAD_LIMIT, DEVIATION_LIMIT, LOT_STEP, LOT_REMAINDER, PROTECTION_DISTANCE,
RISK_LIMIT, ACCOUNT_RISK_LIMIT, RECONCILIATION_REQUIRED. Never change request ID to evade
an unknown or pending result. Events retain both occurrence (when known) and observation time;
history coverage and native broker times are explicit. Do not equate missing history with no trade.

Development evidence and actual capability limits: [verification](../verification/mt4-mobile-mvp/README.md).

USD/CHF accounts: account money uses `identity.currency`; all approved `_usd` budgets and
`risk_budget_usd_v1` retain USD semantics. CHF loss is converted using fresh broker USDCHF Bid
in `snapshot.usd_chf_quote`. Missing/stale FX stops opens/modifies/sizing, never silently treats
CHF as USD. FX lost during fill verification produces unknown. Existing USD plans are unchanged.

## Managing a single entry through reconciliation

A plan may set `entry_deadline` in UTC milliseconds. At this time new openings expire and a pre-approved `expiry` step cancels its still-pending target. Position management continues until `expires_at`. Omit the field to use the original single deadline. On a protected market entry, `dynamic.stop_buffer` is an absolute price distance outside the frozen H4 low (buy) or high (sell). Risk sizing and broker preflight use the resulting stop.

A managed close names its earlier same-symbol opening in `intent.position_step`. Use `original_fraction: "0.5"` to close half of the original quantity, or `close_remaining: true` for the verified remainder. For a fractional exit, `small_share_policy` defaults to `skip_entry`. The explicitly approved value `close_remaining` allows a full exit when the proposed fraction or leftover fails the broker lot rules. Both preview and submission check lot sizes, including the quantity actually resolved by dynamic sizing.

A two-anchor line exit uses one existing alert version, for example:

```json
{"kind":"drawing_cross","source":"chart_alert_v1","drawing":{"alert_id":"<alert-id>","version":1,"mode":"intrabar"}}
```

Use the mode defined by that version, either `intrabar` or `close`. Create and review the binding before approval. The worker consumes a matching post-fill signal while it is fresh. Simultaneous eligible exits are evaluated in approved step order and use the broker-confirmed remainder. A newly drawn or revised line requires a new review. An expired observation or ambiguous ticket relationship requires reconciliation.

`trading_get_plan` includes `broker_review` for the plan's tickets. It contains the snapshot time and completeness, active orders with current SL/TP, available history with optional `close_price`, history coverage, pending command IDs, unmatched quantities, protection conflicts and pending step IDs. Use `trading_get_state` for other account exposure and freshness blockers. Compare actual history to the plan before archiving. A missing close price or reason stays unknown. Broker-native timestamps and the UTC snapshot time are distinct.

The mobile risk detail can pin an observed reference year per account. The default follows
the UTC+8 calendar year. Changing the reference recalculates the limit and can latch a new
pause. Only a separate explicit resume clears a latched pause. Historical peaks retain the
original observed amount and timestamp plus the comparison value adjusted for later cash
transfers. If a balance/credit movement arrives before the matching cash or realized-trade
history, the reference and automatic latch wait for settlement. New risk remains blocked
until the evidence agrees. Chart period selection has no effect on the execution reference.


### 单票入场规则

新计划使用 `schema_version=2`。首仓是第一步，指定 `module=entry`、`action=open`、绝对毫秒截止 `entry_deadline` 和覆盖管理期的 `expires_at`。加仓另列。普通挂单选买卖方向与 stop 或 limit。分批退出由 OMS 管理。固定手数仍受单步和账户风险限制，`risk_budget_usd_v1` 下 lots 是上限。入场和成交必须有止损。

- 指定价格收盘、趋势线与均线使用 `condition.kind=price_signal`、`source=price_signal_v1` 和 `signal`。绑定当前账户返回的 composite_id、revision_id、calendar 和指定 timeframe。收盘市价单用 buy 或 sell，方向独立选 above 或 below。默认 5 分钟窗口，最大追入 0.3 ATR14。以首次满足的收盘为准。
- `basis=price` 指定 base，可选 multiplier。偏移盘中挂单只能 buy_stop 向上或 sell_stop 向下。由服务端冻结参考柱和目标价。等值不算收盘突破。
- `basis=trend` 提交按时间递增的两个 points，每点包含 start、field、price。按交易柱序号延长。`basis=sma20_v1` 仅使用账户状态 entry_indicators 中已验收的品种和周期。两者要求上根与本根分别对照各自线值形成穿越，禁止另配偏移。
- 回撤使用 `intent.entry_policy=candle_capture_v2`，方向为 buy_stop 或 sell_stop。沿用 candle_capture_v1 条件来源。capture.trigger 为 intrabar 或 close，protect_fill 明确授权成交柱收盘后仅收紧一次。输入绑定从 capture_sources 获取。M1 仅限模拟。
- 计划视图 entry_summary 和 approved_entry_summary 分别描述当前版本与已批准版本，未批准时后者为空。以 watch 和 conditions 核对下一步、冻结依据与时间。动态信号及回撤规则不得降级为普通挂单模板。MCP 仅保存草稿，审批与启动留在手机。

### 动态值守查询

账户状态的 `capture_sources` 只列出可唯一绑定的活跃自建行情。计划视图的 `watch` 给出已批准版本的入场参考、止损、手数、关联 ticket、成交标记、保护状态和需要核对的原因。具体字段随阶段出现。未启用的草稿可以为空对象。MCP 保存草稿后由用户在手机上批准。动态入场仅由后台执行，勿手动提交入场步骤。

`paused_entries` 由执行器确认撤单，暂停本身不代表已经撤完。已成交机会不重入。`completed` 表示已核实全部平仓。新 EA 可接收券商原生到期请求，`native_deadline` 表示请求的截止时间，券商实际结果仍需核对。旧 EA 依赖在线撤单。


### 持仓托管与到价规则

使用 `trading_save_plan` 保存草稿。已有仓位在 spec 指定 `attached: {ticket, symbol, expected_order_hash}`，值必须来自同一账户最新的持仓快照。步骤使用 `position_step: "holding"`。回撤捕捉计划不传 attached，改用原入场步骤 ID。每个步骤均需合约版本、点差、偏离、单步 USD 风险上限，计划需累计风险上限和截止时间。手机批准并启用后才执行。

- `at_or_above` / `at_or_below` 含等号。每次取新鲜报价判断，不要求前一次位于另一侧。用 `mt4_exit_v1` 比较多单 Bid、空单 Ask，或用 `mt4_r_v1` 比较盈利倍数。分母使用首次确认的入场至初始止损距离，已有仓位使用接管时的止损。已保本的接管仓位请用价格条件。
- 保本用 `modify` 和 `sl_policy: "entry_break_even_v1"`。部分平仓用 `close` 和 `original_fraction: "0.5"`，清余仓用 `close_remaining: true`。每条至多执行一次，多个条件同时满足时按列表顺序对账执行。规则相互独立，明确依赖用 after。
- 计划详情返回 timeline，watch.next 为下一待办提示，只有可确定时间的事项提供 next_at。规则到期后停止自动退出，券商已有止损保留。

## v2.3 单持仓换版

只配置保护或平仓时，可用同一个 `trading_save_plan` 保存待加入持仓的计划。设置 `spec.schema_version=2`、`steps=[]` 和 `management_rules={symbol, side, hours, rules}`。规则的 `unit` 为 `r`、`above` 或 `below`，`action` 为 `be`、`stop`、`part` 或 `all`。阈值 `value`、保护价 `stop` 和减仓百分比 `percent` 使用字符串。此版本可读取，审阅返回 `HOLDINGS_REQUIRED`。加入持仓时仍保存到原计划 ID，为选中的持仓设置 `positions` 或 `external`，并提交具体的保护或平仓步骤以及管理截止时间。沿用逐笔审阅和手机审批流程。

同一账户上，`trading_save_plan` 使用 `plan_id` 和最新 `expected_version` 保存候选修订。显式指定 `spec.schema_version=2` 及每步 `module`。原始成交步骤保持不变，`rule_id` 由服务分配。已存在的规则只有本计划可以引用。旧草稿仍使用原摘要和批准入口。

`trading_preview_plan` 返回候选 `digest`、生效版 `approved_version`、持仓结构与管理代次、`steps`、`removed`、`immediate`、`issues`。可复验时返回 `review_digest`。只允许在登录手机会话通过 CSRF 校验后调用 `POST /api/trading/plans/{plan_id}/apply`。请求携带相同的 `plan_id`、`account_id`、`version`、`approved_version`、`digest`、`review_digest` 和 `idempotency_key`。同一请求重试取回原结果。版本过期或持仓、管理关系、即时动作变更时重新预览并交由用户确认。

成交后可追加到价或 R 保护、减仓和退出。单仓换版要求唯一的原成交、可核实的初始保护和有效管理权。原始入场不会再次发送。捕捉计划仍沿用独立的成交柱保护逻辑。MCP 无批准工具。
值守模式下，模拟账户原有的单票已成交 V2 计划可在原规则末尾追加正 R 倍数触发的保本、按原仓比例减仓和全部余仓退出。可保留管理期限，或在保留入场截止时间的同时改为管理至全部平仓。保存和应用均核对原成交链和管理权。保本最多一条。未批准的修改不影响原版执行。

模拟账户已成交单仓的普通价格或 R 条件保护、平仓以及值守持仓的纯保本调整，在账户、持仓、合约等核验通过但交易报价暂不可用时，可以先批准规则。审阅返回 `deferred_levels` 列出等待行情的步骤，旧报价不产生即时动作。重新审阅时若执行影响变化，旧摘要失效。值守恢复时按当时可交易行情判断，可能立即触发，不补做休市期间的历史触价。直接修改券商止盈、市价操作和实盘不适用。模拟趋势挂单在确认休市且投影、预算、交易许可等均可核实时返回 `deferred_entry`，批准后开市重新核验再挂单。

### 市价组合计划

新建时使用 `expected_version=0` 和 `schema_version=2`。首步为立即执行、固定手数且自带止损的市价入场。明确入场和管理期限。后续保护、加仓、退出以该步或已声明的组成员为目标。手机确认时须带布尔值 `confirm_entry=true`，与审阅摘要及 `approved_version=0` 一起提交。批准和注册入场指令在同一事务内完成。批准返回命令后按 UUID 查回执，勿另调 `trading_submit_command`。网络响应丢失时在同一授权会话重试原审批请求，保持请求键和整个请求体不变。

同向加仓设置 `trigger`、`requires_break_even`、独立止损、加仓截止、组与账户限额和次数上限。整组退出用 `targets` 同时列出原仓和已批准的加仓步骤，触发后逐票核对。单笔按原仓比例减仓时，详情的 `rules[].close_lots` 是按快照和合约步长计算的预计量，执行前重新核实。缺少有效报价、手数不合法或组内存在未决回执时不得假定可执行。

`trading_get_plan` 的 `managed_positions` 给出当前有效管理关系的来源计划、持仓、票号、原始量和风险基准。时间线的 `current_sl` 和 `target_sl` 用于解释保留原止损的决定。历史事件缺字段时不得从现价倒推。

### 逻辑持仓与交易组

`trading_list_positions` 对应 `GET /api/trading/positions`。指定账户，可选计划、品种、方向、可托管状态和整数分页游标。每笔返回来源计划、现管理计划、管理代次、原始止损、基准手数、余量和历次分配。缺失的原始 R 保持为空。

`trading_get_group` 对应 `GET /api/trading/groups/{group_id}`。指定账户和组，按已关联的归档事实汇总一次，数量证据完整性与费用完整性分别判断。`trading_plan_history` 按计划展示开仓与参与管理，跨计划净额读取顶层汇总，禁止将各计划参与金额相加。无唯一证据的同号记录不纳入汇总。

### 批量托管与转交

- `trading_list_positions` 传 `available=true` 可选未托管的外部持仓和已解除托管的逻辑持仓。前者 `position_id=null`，后者沿用原持仓编号。按游标读完全部页。
- 新建管理计划时 `expected_version=0`。已有目标计划必须带上仍受托的全部目标及继续生效的规则。每个持仓使用不同的别名，最多 40 个字符。每条保护、退出规则的 `intent.position_step` 指向对应别名。同批限定同账户、品种及方向。
- `spec.external[别名]` 包含 `ticket`、`symbol`、`expected_order_hash`、`lots_basis="adoption"` 和 `risk_basis`。风险基准为 `adoption`（当前止损）、`specified`（同时填写 `original_sl`）或 `unknown`（只用价格）。计算基准与券商实际止损分别保留。
- 已有持仓传 `spec.positions[别名]=position_id`。来自其他计划时另传 `spec.takeover[别名]={plan_id,version,generation}`，与查询结果中当前管理计划、管理版本和代次对应。相同持仓和动作的原规则身份由服务核实并继承。已完成动作不能通过改名复活。
- 审阅 `holdings` 中的余量、SL、TP、基准和原规则处置，以及 `steps` 和 `immediate`。新目标在 `apply` 请求中用 `approved_version=0` 表示尚未批准。交接成功后按账户和计划重新读取持仓及时间线。遇到冲突重新预览。
- 登录手机会话通过 `POST /api/trading/plans/{plan_id}/release/preview` 审阅整份计划解除托管的影响。确认后 `POST /api/trading/plans/{plan_id}/release`，带账户、计划、版本、摘要、审阅摘要和请求键。保留券商持仓及 SL/TP，原管理版本终止。重新托管须以现有持仓编号另行审阅。MCP 没有解除或批准入口。

### 账户内规则模板

- `trading_list_templates` 对应 `GET /api/trading/templates`，指定 `account_id`，按 `next_cursor` 继续。默认只列最新未归档版本。按 `template_id` 和 `version` 可复查历史。
- `trading_save_template` 对应 `POST /api/trading/templates`，新建传 `expected_version=0`、名称、来源 `source_plan_id`、`source_version` 和幂等键。可传 `modules` 提取模块。更新传模板 ID 和现版本。归档只传账户、模板 ID、现版本、幂等键和 `archive=true`。
- 保存计划时传完整展开的 spec 和 `spec.template_source={template_id,version,instances}`。instances 的每个数组按模板顺序列出本批新步骤的 id，不是 rule_id。只有一批且覆盖全部步骤时可省略。每个占位符重新绑定，内部引用按新 id 重写，不能合并不同目标。来源已归档或更新时不能新套用，已保存计划保留完整独立修订。

### 托管持仓的单次操作

独立指定 ticket 修改或减仓时，预览会返回 manual_impacts 与 impact_digest。手机须展示当前管理计划、版本、票号和成交后停用的退出及加仓规则，并在会话批准请求中带回 impact_digest。原批准版本、管理代次、订单摘要或冲突范围改变时需重新审阅。提交与桥接派发再次核对，只有券商成功回执才消耗冲突规则。MCP 不提供批准操作。

### 多笔外部持仓的首次归组

`trading_save_plan` 的第二版计划可以显式设置 `spec.group_external=true`。仅对本稿 `external` 中至少两笔同账户、同品种、同方向的新接管持仓有效。缺省逐笔建组。已有 `positions` 保留原交易组，转交不会重写历史。预览返回 `group_external`，批准按同一摘要复核。归组不产生券商指令，组额度和执行规则仍须单独审阅。

`trading_plan_history` 每个计划的 `positions` 提供当前页已关联持仓的开仓来源、票号链、管理代次和已确认的保护调整。管理时间与回执为 UTC 毫秒，券商时间保留原值。筛选区间只限定平仓事实与净额。多个计划参与同一持仓时，使用顶层去重汇总。

### v2.3 平仓规则与历史分拆入场

- 平仓计划继续通过 `trading_save_plan` 写入，`schema_version=2`。用 `module="exit"` 配置退出，`module="protection"` 配置券商止盈或移动保护。每个条件、持仓范围和执行动作都必须落在同一份待审阅 spec 内，MCP 可保存及调用 `trading_preview_plan`，批准和派发仍由手机完成。
- 执行报价价位使用 `condition.kind="at_or_above"` 或 `"at_or_below"`，`source="mt4_exit_v1"` 表示多仓比较 Bid、空仓比较 Ask，含等号。R 价位使用 `source="mt4_r_v1"`，风险基准为最初确认的入场价与初始止损。平仓手数由 `intent.lots` 指定，原仓比例由 `intent.original_fraction` 指定，全部余仓由 `intent.close_remaining=true` 指定。服务端按真实合约步长预览实际执行量和余量。
- H4/D1 已收盘条件使用 `source="managed_exit_v1"`。`close_above`、`close_below` 和 `net_profit` 携带 `managed_exit.candle` 或整组净值条件；`at_time` 携带 UTC 毫秒 `execute_at`；`after_bars` 携带 `candle` 与 `after_bars`，可选 `below_r`。趋势线使用 `line_above` 或 `line_below`，在 `managed_exit.points` 提供两个已确认 K 线锚点。图表取价产生的固定阈值仍按 `mt4_exit_v1` 执行，不会把浏览器显示价格作为券商成交价。
- 逐笔退出将同一规则绑定到 `intent.position_step`。显式整组退出传 `trigger`、`targets` 和 `exit_scope="selected_positions"`。`targets` 是计划内获批的逻辑持仓别名，`target_lots` 可为各目标指定固定数量。触发后冻结获批名单及数量，逐笔派发、核对回执和换票后的余量。计划外持仓或新开的入场不会自动加入。
- 券商原生止盈不是持续观察的价格条件。以 `module="protection"`、`condition.kind="immediate"` 和仅含 `intent.tp` 的 `modify` 请求设置或清除 TP。它作用于整张票的当前余量，预览确认每张目标票并保留现有 SL，直到 MT4 回执与后续快照都核实后才显示生效。仅开启一个退出执行权，切换券商 TP 与 OMS 到价平仓时重新审阅。
- 仅用于解释历史记录。新草稿、换版和模板禁止拆票及多个首仓。旧拆分市价入场使用 `spec.split_entry="broker_tp_v1"`，需要两条连续的 `module="entry"` 即时入场步骤和共享 `entry_deadline`。两腿的账户、品种、方向、合约版本和市场参考价一致，数量与初始止损分别核算。第一腿设置独立券商 TP，第二腿的 TP 必须不同或省略。手机审批摘要显示两腿数量、总风险与保证金。服务端先派发第一腿，只有身份核对的成交事实确认后才派发第二腿；未知结果不会重复发送，第二腿被拒后第一腿仍由计划管理。挂单拆分需要当前 EA 提供 `split_pending_expiry_v1`。
- MCP 不提供计划批准或执行权限。测试与人工操作遵循同一审批摘要、版本、幂等和账户隔离检查。

### 手机入场规则兼容性

支持新规则的手机 Web 客户端在交易请求携带 `X-OMS-Entry: 2`。涉及 price_signal 或 candle_capture_v2 的保存、审批、应用版本及启动操作在缺少该标记时返回 CLIENT_UPDATE_REQUIRED。该标记仅表示客户端能力，账户授权、会话、CSRF、版本与摘要校验仍照常执行。保留读取、暂停、停止、归档与已完成请求的同键重放。MCP 不能代替手机批准。

动态入场模板只保存信号结构，重新套用时需绑定行情、风险、价格与锚点。编辑已保存的模板草稿会生成独立修订，保留原版本和模板记录。SMA20 限时模拟准入在保存、审批、启动与派发时核验，不撤销既有持仓的退出管理。

### Scale-in scenarios

`trading_estimate_scale` uses read scope and shares the calculator with
`POST /api/trading/scale/estimate`. Pass `account_id`, an add `step` with
`condition.scale.version = scale_v1`, `max_adds`, `max_account_risk_usd`,
`group_budget_usd`, and positive price `distance`. Supply either a live
`ticket` or hypothetical `entry`, `lots`, and `sl`. Optional `mode` selects
`once`, `daily`, or `repeat`. For daily scenarios `replay_days` ranges from
0 to 20. Missing confirmed market inputs may yield `source_issue`. A replay
row with `ORDER_UNKNOWN` cannot establish intrabar execution order.

Treat `allocation` as capacity under quantity and spacing limits. Execution
also depends on available sessions, confirmed prices, risk checks, and
broker evidence. Estimates never create orders, reserve capacity or confer
approval. Check approved plan condition evidence for actual fills and
outstanding reservations.

Pass optional `add_deadline` in UTC milliseconds for the daily opening
schedule. `daily_opens` includes eligible new sessions up to `max_adds`,
excluding the cutoff itself. Standalone daily estimates without an
outstanding reservation cap the projected ladder at those openings.
A replay may return a valid prefix and `missing_at` when the next candle
cannot be verified.

`ASSUMED_FILL_SL` means pinned minute data establishes an assumed entry
followed by a stop in the same session. It is replay evidence only.
For live partial fills, the confirmed quantity counts toward the original
opportunity. The unresolved remainder continues to reserve risk until
broker evidence establishes its disposition. A repeated receipt does not
consume another ladder step.

### v2.5 值守摘要与控制边界

- 挂单和持仓管理遇可自动恢复的行情、连接或检查中断时保持 watching。三分钟后进入 reconnecting 并按配置告警，单纯超时不转 processing。QUOTE_STALE 表示等待行情，只有明确的休市证据才显示 MARKET_CLOSED。休市可暂缓纯报价中断告警，恢复连接本身不证明规则已重新评估。
- 未知回执、持仓冲突、保护失败或需要人工核对的中断仍优先处理。展示分组不改变批准版本、执行许可、报价时效和交易规则。

- 使用 `trading_plan_summary` 按账户读取三组计数及计划摘要。续页原样传回 cursor，遇 CURSOR_CHANGED 从首屏重读。workflow 中的生效版、候选版、未决指令、余量和检查时间只用于解释，不构成授权。未知保护数量为 null。
- `trading_plan_history` 默认排除作废，传 include_voided=true 可查看。ended 表示计划生命周期结束，last_close_at 表示关联成交最近平仓时刻。多计划引用同一成交时使用顶层净额和 realized_count，不相加各卡片金额。
- 组合批准启动、动态入场启动及新增值守控制仅在手机操作。MCP 不接收手机审阅凭证。执行结果未知时通过原 command_id 查询，不补发开仓。旧控制请求不能重新激活已转交或已解除的计划。

### K 线止损试算

`trading_preview_entry_stop` 与手机端 `POST /api/trading/entry-stop` 共用计算。提交账户、品种、方向、绑定修订、initial_stop_v1 和可选 sizing。返回参考柱、止损、可用时的预算和预计风险。historical 仅供展示，不能用于派发或授权追入。budget_error 表示当前无法按输入试算。完整分批、开市和授权以实际计划审阅为准。此操作不保存、批准或派发计划。

### 触价入场与分票（执行格式 12）

账户能力 `touch_entry_v1` 表示已切换新版计划入口。新计划使用 `schema_version: 2`、`entry_policy: {"mode":"touch_v1","parts":3}`、`management_end: "until_flat"`，省略 `entry_deadline`，`expires_at` 为空。计划不接受市价、收盘确认、错过追入或自行指定券商到期。加仓份数按规则单独指定。旧批准版本继续按原授权执行，转换草稿须重新审阅。

计划默认三份，订单页即时市价仅在明确传入 `entry_policy: {"mode":"manual_v1","parts":3}` 时选择三份，省略时一份。份数为 1 至 10 的整数，受券商最小量和步长限制。多份市价共用一次报价、授权期限与连接代次，重复请求沿用原幂等键。拒绝或不确定时不得发起替代请求。

读取 `entry_progress` 时，`filled` 为累计成交量，`position` 为当前持仓量，`pending` 为券商挂单量，`active` 为在途量，`unknown` 为待核对量，`unsent` 为未发量。通过 `orders` 核对各份票号、手数和状态。首份已触发时其余挂单仍可能成交。仅撤余单使用 `cancel_entry`。多份市价需继续核对 `awaiting_snapshot` 和在途状态，首票成功不能代表整组成交。

长期挂单要求当前网关格式 12、票据归属证据及 `pending_gtc_v1`、`file_pending_gtc_v1` 同时成立。指令本身仍有短期派发截止时间。关闭 `ALERTS_OMS_TOUCH_ACCOUNTS` 对应准入只阻止新版新增，保留新执行器核对既有票据、撤单与保护。禁止降低已写入的执行格式下限。

### 格式 13 的增量要求

触价计划、拆票加仓及手动多票的新审批要求值守进程支持格式 13。网关 12、13 均可报告 GTC 能力。使用 `trend_pending.gtc` 和各品种 `gtc` 核实长期挂单，旧限时证据继续单独返回。执行格式下限提升后不可直接降级。

仅触价首仓的整组全平退出步骤可显式设置 `cancel_entry_remainder: true`，需要 `close_remaining`、`selected_positions` 及指向同一首仓的 trigger、targets 和 position_step。默认保留首仓余单。用户撤单和获批联动均须等券商核实，不能用请求已登记表示已撤。

`ALERTS_OMS_TICKET_TERMS` 是按账户 ID 索引的 JSON 对象。可设置 `order_limit`（委托及持仓总数）、`managed_limit`（管理容量）和 `minimum_fee`（按品种指定的每票最低往返佣金，账户币种）。依据券商条款在 API、网关与 worker 一致配置。未设置时仅按系统容量和可观测佣金核算，无法证明券商未公布的限额或最低费。明确拒单后应核实原票。

## 隔离开发模拟 · MW-v2.15.0 R4

只有显式打开 `ALERTS_OMS_DEVELOPMENT_SIMULATION` 的开发环境可用。手机沿用登录及 CSRF。Agent 需要 `trading:validate` 和 `ALERTS_OMS_SIMULATION_AGENTS` 中的明确授权。该范围不包含正式交易读写、外发或批准权。仅在拥有的会话或所有者明确共享的会话中操作。关闭开关或撤销权限后，历史请求重试也会被拒绝。

MCP `trading_simulation` 与 `POST /api/trading/simulations` 共用以下契约。创建示例为 `{"action":"create","version":0,"idempotency_key":"demo-one","params":{"sample":"sell"}}`。样例可选 empty、buy、sell。使用返回的 session_id、account_id、version 和新 idempotency_key 发起后续操作。账户号必须等于 sim- 加当前会话号，禁止带 MT4 信息。

- inspect 返回虚拟 UTC 毫秒时间、状态、版本、OMS 投影和可见 K 线。读取后按新版本操作，发生冲突时先重取，禁止盲重发。
- advance 的 unit 为 up、down、bar、day 或 week。quote 提供 EURUSD 的 bid、ask 小数字符串。target 提供当前 ticket 及 entry、protect、sl 或 tp。报价路径记录在 trace，实际指令在 actions。
- save、preview、activate、apply、control 使用现有 OMS 请求体去掉 account_id，在 params 内传递。模拟授权只对隔离副本有效。
- pause、resume、end 不带参数。share 的 agent 指定一个已授权 Agent 或 mobile，省略 agent 取消共享。结束后仅保留结果，重做另建会话。

现阶段不支持向虚拟账户导入真实指令或 MT4 凭据。客户端断线后先 inspect 检查版本，再按相同参数及原幂等键查询操作结果。
