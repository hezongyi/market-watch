# MT4 bridge v1 (candidate)

Status: Windows EA compilation passed; full Demo broker execution acceptance remains incomplete.

Only a separately bound **demo / USD or CHF** terminal is accepted. Binding identity is the exact
broker, server, login, environment, currency and terminal installation ID. Browser responses
mask login; full identity stays in private bridge configuration and database. Never attach to
the user's live terminal. Binding and account grants are operator-only CLI operations.

Windows initiates WSS `/api/trading/bridge/{account_id}` with `X-Bridge-Token`. Backend
stores SHA256 only. Use normal verified TLS; do not disable certificate checks. Session
credentials, MCP tokens and bridge tokens are different authorities. The bridge needs no
Windows inbound listener. Nginx must pass Upgrade/Connection headers on this path.

The server sends `hello {protocol: "mw-mt4-v1", generation}`. A fresh existing executor
blocks connection replacement for 20 seconds. Reconnection increments a durable generation
and marks dispatched/executing calls unknown. Old generations cannot dispatch or update state.

Windows sends `snapshot {body: Snapshot}` and `receipt {body: Receipt}`; the exact schemas
live in `backend/alerts/trading/schemas.py`. Integers are UTC milliseconds only where named;
broker-native times remain strings. Money, lots, prices are finite decimal strings, tickets
strings. Snapshots have sequence, capture time, completeness/errors and explicit history
coverage/truncation. Missing tickets in a snapshot never prove closure.

Server sends `command {command_id, request_id, intent_hash, generation, identity, expires_at, max_account_risk_usd,
payload}` only **after** committing dispatched state. It sends `query_results {command_ids}`
for unknown results, never a new execution ID. No component retries an uncertain broker call.
Receipts distinguish executing/succeeded/rejected/unknown. Success requires broker facts;
late contradictory receipts append evidence without rewriting a final result. Acceptance
of a pending order is `pending`, never a claim of a fill.
Open receipts compare quantity/direction, exact initial SL/TP, permitted market deviation
(exact pending price), actual filled single-order and cumulative account risk. An out-of-scope
broker result is persisted as unknown and freezes the account; it is never silently resent.

Backend and Windows use persistent journals. EA must durably record executing before its
broker call and final result after it; it must not reset those records on EA/agent restart.
The terminal rechecks exact identity, current generation, deadline, permissions, quote,
contract, ticket preconditions, protection and limits immediately before execution. Omitted
SL/TP preserve values; explicit decimal `0` clears, null is rejected.
The local TSV candidate has27 fields, ending with approved cumulative USD risk and protection
policy. Agent takes an OS lifetime lock on its terminal directory; EA persists the highest
generation in `generation.txt`. Do not remove either journal or fencing evidence to retry.

Unknown freezes new module mutations for the whole account, including management. Existing
broker orders/SL/TP remain. Read-only sync continues; use MT4 to investigate. There is no
"ignore unknown" button or terminal failover. A changed partial-close ticket needs explicit
broker-confirmed linkage; comments or a vanished ticket are insufficient.

CHF extension (2026-12-06): `Snapshot.usd_chf_quote` is optional for backward-compatible USD
snapshots and supplies the exact broker USDCHF Bid/Ask/time for CHF accounts. Broker money
(balance/equity/free margin/P&L/tick value/margin per lot) stays in the bound account currency.
Risk fields ending `_usd`, including sizing, remain USD. USD risk = native CHF risk / USDCHF Bid;
the lower executable Bid conservatively funds CHF losses. Open/modify, dynamic sizing and
filled-risk verification require the conversion quote to be <=15s old and not future-dated.
Missing conversion on a fill records unknown, preserving the broker evidence. Close/cancel
do not need FX conversion. EA independently rechecks the same conversion. BoundCurrency is
exact USD/CHF, never a label inferred from the server name. No migration rewrites old plans.
Timer callbacks do not make quotes fresh: QuoteClock.mqh waits for a changed valid symbol tick
or actual chart OnTick. Cached startup/weekend prices retain unknown/stale observation times.
