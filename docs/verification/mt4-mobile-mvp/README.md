# MT4/mobile MVP development evidence

Date: 2026-12-06. **In development; Windows/MT4 terminal acceptance remains incomplete.**
Scope: [approved plan](../../plans/2026-12-05-mt4-mobile-mvp.md), [Issue153](https://github.com/hezongyi/market-watch/issues/153).
Classification **F1**: additive persistent schema, shared HTTP/MCP commands, approvals,
background management and durable external execution. No real order or production operation.

## Candidate behavior

M1 implements exact demo/USD-or-CHF binding, account-specific grants, account/rules/Bid/Ask/orders/history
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
  accepted distinct from filled, unknown freeze and offline/export. Native touch before release, offline event retention and read-only related-plan navigation
  also passed on the final installed Web. A plan outside the first page refreshes after approval.
- Genuine isolated **PostgreSQL14.24** concurrency, predecessor bf59→bg60 additive migration,
  repeatability and installed HTTP/MCP routes passed (initial11 / later12 tests). The final installed API at source58d67a63 passed38 tests (32.18s), including PostgreSQL,
  migration, HTTP/MCP/WebSocket, commands, notification and runtime-health selections.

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
The deployed source is58d67a63, clean at build. [Exact images and prior versions](development-deployment.json),
[read-only HTTPS smoke](dev-readonly-smoke.json), [browser proof](browser/proof.json).

The additive bf59→bg60 migration completed on the existing remote development PostgreSQL14.24.
API/Web/notification/data workers were replaced; trading-worker was added (512MiB,0.5CPU,pool2).
Ready, session-authenticated account empty-state, existing market directory, mobile shell and APK
manifest returned200. WSS with verified TLS rejected an unbound executor403; a full real account
WSS session remains untested. The trading loop reports idle/progress with no error and zero accounts.
Actual installed Web, verified TLS/session and unbound trading drawer were checked in Chromium
with no page errors or blocked writes: [runtime browser proof](dev-browser-proof.json),
[development screenshot](dev-unbound-412.png). The helper initially lacked NSS dlopen modules;
read-only copied modules fixed that test-container problem without changing the application.
The data worker was subsequently updated for trading-plan history reference retention, after
verifying all deployed Python files against the candidate. Market/TLS/ntfy containers retained exact IDs/start times; APK manifest is unchanged.

To start/stop only this background service with the actual persistent config:

```bash
docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json up -d --no-build --no-deps trading-worker
docker compose -p mw-dev -f ~/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json stop trading-worker
```

Application rollback: stop trading-worker; restore only the prior API/Web/notification/data image
references and original trading-monitor flags from the private saved config, then recreate those
four services with --no-build --no-deps. Retain the additive trading tables/evidence; do not downgrade
the schema or restore a full old config over later unrelated edits. Exact previous images are above.
The repository launcher now recognizes trading-worker; the existing installed launcher still imports
the other main worktree, so the explicit Compose command above is the service-specific control.

Screenshots are synthetic fixtures, except any separately identified actual-development screenshot.
Example [plan at150% text](browser/plan-light-375-21.png), [touch before release](browser/swipe-before-release.png).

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

Additional deployment/notification regression:34 passed,62 subtests. The first tooling run
lacked Docker CLI inside the test container; rerun with read-only Docker/Compose binaries
passed, without Docker socket or daemon operations. CI now runs the browser trading regression
and PostgreSQL trading concurrency/migration tests in a dedicated trading_test database.

CI follow-up: the full legacy migration rollback test now expects the newest trading evidence
fence; the notice-index downgrade test pins bd57 so unrelated later fences do not mask its
own round trip. Targeted SQLite4 and PostgreSQL2 migration regressions passed. The older
price-v2 downgrade guard remains covered by its dedicated migration tests. Deferred-router
lint annotations follow the existing API convention and have no runtime effect.

The configured Windows SSH alias win-309 was checked on2026-12-06; SSH banner exchange timed
out. A reachable SSH alias and isolated Demo terminal directory were requested. No Windows
terminal, login or trade permission was changed.


## CHF continuation (2026-12-06)

The user explicitly approved CHF support after the isolated Demo account proved CHF,
connected and Demo. Windows win-think has a separate portable MT4 at
`C:\App\MarketWatch-MT4-Demo`; the original terminal remains unchanged. EA compilation
passes with one version-format warning. EA is attached using an exact private binding,
PermitDemoTrades=false; actual snapshots show EA/broker online, complete traversal, zero
orders and Friday quotes with observed_at=0. No binding was inferred from a server name.

Account money remains CHF. Plans keep their immutable USD risk budgets; backend entry/modify,
sizing and receipt checks plus EA checks convert CHF loss using fresh broker USDCHF Bid.
Missing/stale/future FX blocks additional risk; missing FX on a fill produces unknown.
Margin compares native required margin with native free margin. Phone labels native account
money and USD budgets separately. The real terminal exposed the previous tick-size Point
multiplier error; price increment now uses SYMBOL_TRADE_TICK_SIZE directly. QuoteClock.mqh
waits for a newly observed tick and expires prices independently of frozen TimeCurrent.

Trading source regressions, native MQL clock checks, installed-image WSS acceptance and
updated development deployment evidence will be recorded below once completed. Prior
Windows/Demo pending statements above describe the earlier candidate; actual broker-order
round trips, live source warmup and deferred Android physical checks remain outstanding.
