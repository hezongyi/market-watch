# MT4/mobile MVP development evidence

Date: 2026-12-06. **In development; Windows/MT4 terminal acceptance remains incomplete.**
Scope: [approved plan](../../plans/2026-12-05-mt4-mobile-mvp.md), [Issue153](https://github.com/hezongyi/market-watch/issues/153).
Classification **F1**: additive persistent schema, shared HTTP/MCP commands, approvals,
background management and durable external execution. No real order or production operation.

## Candidate behavior

M1 implements exact demo/USD binding, account-specific grants, account/rules/Bid/Ask/orders/history
and outbound WSS. M2 implements six order types, modify/cancel/full/partial close, session+CSRF
mobile version approval, transaction-only shared HTTP/MCP, durable UUID execution and unknown
account freeze. M3 adds background deterministic conditions, original-position exit shares,
break-even, expiry cancellation and positive-proof archival; trading events/optional Outbox are
independent of execution. See [MCP contract](../../contracts/trading-mcp.md) and
[bridge contract](../../contracts/mt4-bridge-v1.md) for exact versions and limits.

Dynamic0.3 H4 ATR14 reads existing self-built live owner/session/auth/freshness gates and shared
full-origin observed-bars engine. ATR stays frozen within an H4 across outages; threshold/source
changes reset the crossing baseline. Original root semantics remain unconfirmed: the observed-H4
submission policy is an explicit Demo candidate. Full live source warmup is still unverified.

## Completed Ubuntu Docker checks

Source tests use read-only worktree mounts and an installed image as dependency environment;
they do not establish that the installed wheel contains those changes.

- Earlier combined trading/native MCP/notification/history-retention run:107 passed.
- HTTP session/CSRF, MCP grant revocation/replay and actual TestClient WebSocket dispatch tested.
- Final expanded trading and runtime-health source selection:52 passed,10.69s. Covers actual
  protection/price/cumulative risk rejection, pending-price risk, partial-close same/new tickets,
  failed expiry cancellation, positive broker history archival and frozen ATR outage recovery.
- Relevant Ruff checks passed. Frontend TypeScript/Vite UI builds passed (mobile ~683kB raw).
- Built-page browser fixture matrix passed at375/412px, light/dark,100%/150% font; nested back,
  original-share summary, dirty-form preservation, short viewport, same-key retry, approval once,
  accepted distinct from filled, unknown freeze and offline/export. Updated navigation/touch
  evidence is being collected against the final frontend.
- Genuine isolated **PostgreSQL14.24** concurrency, predecessor bf59→bg60 additive migration,
  repeatability and installed HTTP/MCP routes passed (initial11 / later12 tests). Final installed
  candidate will be checked separately after the stable source commit.

The prior SQLite migration claim was invalid: that command supplied the wrong environment
variable prefix. It is withdrawn. Rely on the genuine isolated PostgreSQL migration evidence.
Tests use explicit *_test database plus UUID schemas; no fault/migration tests write mw-dev.

## Review fixes

Independent Standards and Spec reviews found and corrected: account-risk checks on modify and
pending repricing; short-position R using executable Ask; failed expiry cancellations falsely
finishing; archival of broker/SL/TP-closed and partial remainder tickets; frozen ATR lost on
outage; opening receipt protection/slippage/cumulative risk; mobile paging cancellation, dedup
and offline retention. Notification context links now open related plans/commands read-only.
A targeted plan refresh follows mutations even beyond the first20 listed plans.

## Environment / artifacts

All development checks run on **Ubuntu Docker**, task `mw-mt4-mobile-mvp-20261205`.
Private test configuration and isolated PostgreSQL volume remain retained; credentials are not
part of this document or Git. Local evidence: `/tmp/mw-mt4-mvp-20261206-evidence/`, browser
screenshots/proof in its `browser/` subdirectory. The selected final evidence is recorded below.

Persistent development target is `https://quant.kookvv.com:8443/m/`, launcher `mw-dev`, private
expanded config under `~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/`.
Before update, API/worker source was compared with running images: the deployed dirty
market_stream_api.py is preserved exactly; notification worker has no additional dirty Python.
Main remains586d811. Preserve all source/proxy/credentials/APK mounts and unrelated workers.
The final deployment version, read-only checks and rollback manifest are recorded separately.

## Remaining acceptance boundaries

- Windows SSH/config, **separate demo terminal**, EA compilation and actual broker round trips,
  initial protection, agent/EA recovery and partial-close ticket behavior remain unverified.
- Mock broker acceptance cannot establish M1/M2/M3 terminal completion. EA defaults
  PermitDemoTrades=false and refuses live identities. No account is automatically bound/enabled.
- Actual dynamic source full warmup/root policy acceptance remains outstanding.
- Android physical-device keyboard, notification receipt and gesture checks remain unverified;
  the user deferred that checklist and a new full backup/restore drill.
- No real orders, production deployment, merge or formal tag. Do not remove journals or retry
  uncertain broker operations to make tests pass. Daily trading assistant is a separate task.
