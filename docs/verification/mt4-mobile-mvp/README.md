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

The following continuation supersedes earlier unbound-account and Windows-pending status.

- CHF source regressions:56 passed. Clean source ee9f18c6 installed API (no PYTHONPATH
  source override), isolated PostgreSQL/migration/HTTP/MCP/WebSocket selection:59 passed.
- The real Windows EA is attached and the TLS WSS bridge is bound. One CHF Demo account
  remains **enabled=false**, EA **PermitDemoTrades=false**; backend and journal commands=0,
  broker orders=0. Generations and snapshot sequences advance; trading worker is idle,
  has fresh progress and no error. No live identity or original MT4 installation was modified.
- Actual terminal shutdown produced offline/stale status. On restarting the separate terminal,
  the same agent recovered automatically, retaining its journal. A real stale snapshot had
  exposed a fatal ValueError; it is now a retryable OSError. Temporary handshake403 also
  retries. Identity/protocol/ticket mismatches remain fatal. Regression first failed on the old
  exception, then passed; recovery/management/CHF selection:30 passed.
- PowerShell5.1 native stderr with ErrorActionPreference=Stop had killed the task wrapper on
  the first warning. The checked-in run.ps1 uses direct OS redirection and waits for Python.
  Stop-ScheduledTask left the old child alive; exact module/config/path-matched processes
  were stopped, without deleting locks, then the formal task was started successfully.
  One venv redirector/interpreter pair remains. See adapter README for the stop caveat.
- Native QuoteClock test script **compiled but was not executed**; there is no eight-case
  native runtime result. Actual cold-start/weekend snapshots retain observed_at=0, and
  real terminal outage/recovery was verified. These are narrower evidence.
- The old browser fixture missed a Tabs orientation error: four tabs were squeezed into a
  vertical strip. Earlier screenshots are not final visual acceptance. A scoped column layout
  and nonshrinking tablist fix the trading page. Added geometry assertions failed before the
  fix and pass after it at375/412px, light/dark and100%/150% font. New screenshots were
  visually checked; both independent reviewers report no P1/P2 for this patch.
- ee9f18c6 CI [run47656722217](https://github.com/hezongyi/market-watch/actions/runs/47656722217)
  completed successfully. The final recovery/layout follow-up CI is recorded in PR154.

Latest local evidence is under `/tmp/mw-mt4-mvp-20261206-evidence/`; `browser-chf-layout/`
contains corrected synthetic layouts. `browser-chf-installed/` and the old
`dev-chf-readonly-412.png` show the earlier bad layout and are diagnostic evidence only.
Final installed-Web and real authenticated screenshots are recorded after deployment below.

Actual broker-order round trips, protection, partial-close ticket behavior and live dynamic
source full warmup remain unverified. Market closure is not a passed execution check.
Android physical-device checks and a new full backup/restore drill remain deferred.
No real orders, production deployment, merge or formal tag. User assistance is currently
unnecessary; only an unavoidable interactive login/confirmation would need the user.


## Final CHF recovery/layout deployment (2026-12-06)

Clean source29033698 Web is installed at the development origin above, image
`sha256:d0bc9f5c116f0235c90904bc91fb960a76fa7ac06ef430c983d4a2b977a4ce67`.
API and trading-worker retain clean sourceee9f18c6 image
`sha256:3565e2e380356278df284657f9bb8fe6d9d91bd9cdb8001eead0cd0b774247ef`.
The Windows agent/run.ps1 files match source29033698 SHA256s exactly; its directory's older
58d67a63 suffix is only a retained installation path. No schema change in this follow-up.

- [Exact deployment and unchanged services](chf/chf-layout-development-deployment.json).
  Only Web was recreated for this patch; API/trading/data/notification/market/TLS/ntfy
  container IDs, image IDs and start times are unchanged from the CHF deployment.
- [Real CHF bridge snapshot and worker health](chf/chf-live-bridge-state.json),
  [manual Windows task and agent hashes](chf/windows-bridge-task-final.json).
- [Installed-Web fixture matrix](chf/proof.json): full browser regression passed after
  extracting the actual image's static files; screenshots inspected at normal and150% text.
- [Actual TLS/authenticated read-only proof](chf/dev-chf-layout-browser-proof.json) and
  [actual CHF page](chf/dev-chf-layout-readonly-412.png): no page errors, disabled trade
  controls, correct CHF/USD labels, no trading writes, full-width horizontal tabs.
  The temporary20-minute acceptance session was revoked and its private files removed.
- Final focused source recovery/CHF run:10 passed,1.66s; Ruff agent/recovery selection passed.
  Both independent follow-up reviews report no P1/P2. CI source29033698 is
  [run47660142034](https://github.com/hezongyi/market-watch/actions/runs/47660142034);
  its final status is tracked on Draft PR154, not inferred from the previous successful run.

Windows control (SSH win-think, existing interactive user):

```powershell
Start-ScheduledTask -TaskName 'MarketWatch-MT4-Demo-20261206'
Start-ScheduledTask -TaskName 'MarketWatch-MT4-Bridge-20261206'
Get-ScheduledTask -TaskName 'MarketWatch-MT4-Bridge-20261206'
```

Both tasks have no automatic trigger. For stopping, Stop-ScheduledTask alone is insufficient:
inspect Win32_Process; stop only the module/config-matched Python redirector/interpreter
under the separate installation, then confirm absence and backend offline status. Leave all
journals/locks intact. Close only the separate Demo terminal when stopping MT4.

For application rollback restore only the previous Web image reference from the private
run.before-layout.json and run Compose up --no-build --no-deps web. The previous image is
recorded in the deployment JSON; do not overwrite the whole config or alter the database.


## 开市前准备阶段更新

用户要求本阶段先完成开发和本地验证，延后PR/CI。最新运行候选、五项工作、
真实原生测试和连续模拟结果以 [开市前阶段记录](preopen/README.md) 为准；
这优先于上文旧版本、旧截图和QuoteClock“仅编译”的状态。
操作手册见 [Demo准备与验收](../../../adapters/mt4/ACCEPTANCE.md)。
本阶段改动仍未提交，不能用基础HEAD替代运行源码身份。

## 开市后真实 Demo 阶段更新

最新记录见 [2026-12-07 开市联验](open-20261207/README.md)，优先于上文“周末只读/未下单”的旧状态。
CHF Demo 已完成三品种基础往返、四类挂单，以及后台连续半平换 ticket 自动恢复、余仓全平和到期撤单。
12个计划归档、32条指令成功、0订单/0在途/0 unknown；账户和EA已恢复禁用。
104项本地回归通过；动态来源日历及真实完整条件计划仍有缺项。全部未提交，继续按用户要求延后PR/CI。

## 动态计划及断线恢复补充完成

最新状态见 [2026-12-07 补充验收](closure-20261207/README.md)，优先于上一节尚有缺项的状态。
三品种有限运行日历已复核，USDCAD白名单及日历已补齐；三品种当前修订的真实H4 ATR已预热。
一份真实黄金Demo计划已完成自建ATR条件穿越入场、实际成交价R保本、原份额两次各半退出、
远价挂单到期撤销及归档。独立隔离PG另完成真实券商丢回报、应用WebSocket断开与SSH执行进程重建，
unknown后同UUID恢复，禁止再次交付；不混称公网WSS丢包或API进程重启。
最终开发账本14计划归档/38指令成功，隔离故障库2指令成功；终端journal40、0未决、0订单。
账户和EA再次禁用，正常桥接在线，短期会话已撤销。120项本地回归通过，未提交、PR/CI仍暂缓。
Android真机、新全库恢复和原H4根部策略继续按原边界保留。

## 日历续期与集中提交

用户随后授权执行日历续期/提醒，以及本阶段统一提交、PR和CI；历史“暂缓PR/CI”说明不再限制本轮。
最新运行配置、提醒和验证见 [阶段收口](stage-close-20261207/README.md)。三品种审核窗续到
2026-12-14 SG08:00，提前24小时及到期各一次提醒；不自动续期、不启用交易。
