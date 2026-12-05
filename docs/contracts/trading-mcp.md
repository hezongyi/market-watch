# Trading MCP v1 (demo candidate)

All eight tools are registered in `alerts.trading.capabilities`. Input schemas are generated
from `alerts.trading.schemas`; HTTP and MCP call the same transaction-only Interface.

| Tool | Scope | Input model |
| --- | --- | --- |
| trading_get_state | trading:read | AccountQuery |
| trading_list_events | trading:read | EventQuery |
| trading_get_plan | trading:read | PlanQuery |
| trading_preview_plan | trading:read | PlanQuery |
| trading_get_command | trading:read | CommandQuery |
| trading_save_plan | trading:write | SavePlan |
| trading_submit_command | trading:write | SubmitCommand |
| trading_control_plan | trading:write | ControlPlan |

Existing market/alert scopes grant no trading permissions. Operators must also grant the
agent ID access to an exact account (and write separately). Bridge tokens grant no MCP
permissions. All bindings are demo-only; no live capability exists in this candidate.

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
approved revision. Controls are explicit: activate, pause_entries, stop_management. These do
not imply cancel or close; those require separately approved, ticket-specific intents.

Important error codes: FORBIDDEN, NOT_FOUND, VERSION_CONFLICT, IDEMPOTENCY_CONFLICT,
NOT_APPROVED, PLAN_EXPIRED, PREVIEW_BLOCKED, TICKET_CONFLICT, INSTRUMENT_CHANGED,
QUOTE_STALE, SPREAD_LIMIT, DEVIATION_LIMIT, LOT_STEP, LOT_REMAINDER, PROTECTION_DISTANCE,
RISK_LIMIT, ACCOUNT_RISK_LIMIT, RECONCILIATION_REQUIRED. Never change request ID to evade
an unknown or pending result. Events retain both occurrence (when known) and observation time;
history coverage and native broker times are explicit. Do not equate missing history with no trade.

Development evidence and actual capability limits: [verification](../verification/mt4-mobile-mvp/README.md).
