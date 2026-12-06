# MT4/mobile MVP development evidence

Date: 2026-12-05. **In development; not a completed M1/M2/M3 terminal acceptance.**
Approved scope remains [the full plan](../../plans/2026-12-05-mt4-mobile-mvp.md).

Implemented candidate: additive demo-account/grant/immutable plan/command/event tables;
shared browser/MCP transaction-only Interface; session+CSRF mobile approval (no assistant
approval tool); fixed approved steps; account-level serialization; durable dispatch, expiry,
unknown freeze and generation fencing; WSS bridge; Windows local SQLite journal and sampled
EA file protocol; synthetic persistent broker adapter; mobile overview/plans/orders/records;
basic fixed-Bid conditional management and original-position fraction resolution.

Verified on Ubuntu Docker using existing `market-watch-api:yahoo-stream-metadata-20261204`
as the dependency environment with read-only source mounts, no network or broker connection:

- 10 initial trading Interface tests passed.
- Trading + existing native MCP regression: 46 passed (latest run; the 25 existing MCP checks
  plus 21 trading checks).
- Expanded trading + persistent synthetic broker suite: 21 passed (2.30s), including all six
  order types, broker/agent restart with lost receipt, original half A/B exits and ticket changes,
  no fake crossing on ATR threshold version shift, future root evidence rejected.
- Import and SQLite bootstrap passed. `git diff --check` passed at the recorded checkpoint.

The final source test run was 46 passed in the combined trading/native-MCP selection. These are
source tests, not installed-wheel acceptance. HTTP mobile routes now require the explicit
`mobile-session` account Grant; all mutation paths reject an account with an unknown command
result before plan save, approval or control.

The frontend `npm run build:ui` completed successfully in an isolated Node 22 container
(TypeScript, Vite and data-center bundle); the mobile chunk is ~674 kB before gzip. Browser
screenshots and interaction matrix remain outstanding.

`alembic upgrade head` succeeded against an isolated SQLite database and reports `bg60_trading`
as the sole head. The additive migration keeps trading evidence tables on application rollback.

Outstanding checks and scope (do not silently drop):

- Windows connection/config, isolated demo account/terminal, EA compile and all actual broker
  round trips, initial protection and restart/partial-close ticket behavior.
- Isolated PostgreSQL concurrency and predecessor migration compatibility; installed-package
  build, Ubuntu R1, WSS through actual Nginx and current mw-dev configuration.
- Browser matrix/interaction screenshots and current frontend build result; Android device,
  keyboard and received notifications remain separate (device checklist deferred by user).
- Dynamic 0.3 ATR/self-built live input mapping, frozen H4 ATR and root policy: currently pure
  simulation helpers only, not connected to the management worker. No claim that fixed MT4 Bid
  conditions implement the original dynamic method. Root freeze semantics still require explicit
  strategy confirmation before that branch is enabled.
- Complete protection/R rules, expiry race/archival behavior, manual edits reconciliation,
  event center/Outbox trade notification integration, bounded history/event UI and export review.
- Independent Standards/Spec review and PR CI.

Resource checkpoint: Ubuntu root filesystem ~22 GiB free before dependency installation,
below the repository 23 GiB new preview threshold; ~8.5 GiB available RAM. Existing mw-dev has
different API/worker task images. No preview/PG instance was started, no mw-dev service was
updated, and no other task's resources were removed. One-shot offline test/build containers
are task-labeled and limited to 1 CPU and 1–1.5 GiB RAM.

No real order, production deployment, merge or formal tag was performed. The Windows EA
defaults `PermitDemoTrades=false` and refuses live identities. Mock success is not MT4 evidence.
