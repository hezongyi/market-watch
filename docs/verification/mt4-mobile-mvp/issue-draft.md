# MT4 / mobile trading MVP

Classification: **F1**. New durable schema, approvals, broker command and background lifecycle.
Approved scope: [implementation plan](../../plans/2026-12-05-mt4-mobile-mvp.md).

M1: account/rules/quotes/orders/history, fixed bridge identity and read-only phone/MCP.
M2: six order types, edits, protection, cancel/full/partial close, mobile version approval,
request durability and unknown reconciliation. M3: approved conditional management, original
position shares, protection, expiration, restart and notification independence.

Minimum checks: domain/MCP/HTTP and agent fault tests; additive migration and isolated PG
concurrency; Ubuntu Docker build and mw-dev smoke after resource/config checks; mobile 375/412,
themes/large text/offline/back/repeated clicks; independent Standards and Spec review.
Windows compile and isolated demo terminal evidence are separate from mock evidence.

No live orders, production deployment, main merge, formal tag, private notes/credentials in
artifacts. Daily trading-assistant work belongs to another Agent.
