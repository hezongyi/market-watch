# Alert interruptions and cross-period event location

2026-11-20. Worktree `fix/alert-interruption-notices-20261120`, based on `45f2aee9`.

Risk class F1: the changes affect background alert incident delivery. Existing rule/config storage remains compatible and no schema changes are required. Independent Standards and Spec review findings were addressed, including late HTTP acceptance, multiple gaps in one replay, and historical wording. Both reviews passed their final targeted checks.

## Behavior

- Sample gaps remain audit evidence and still require a fresh baseline. Brief sample gaps no longer bypass the 60-second phone delay because they are marked unrecoverable.
- After a recovered gap, an unsent stale failure notice is cancelled. A material missed interval gets one historical `:gap` notice; its wording does not claim the rule is currently healthy. A failure notice is followed by recovery only after actual delivery acceptance. A late acceptance from an in-flight HTTP request is reconciled by the notification patrol.
- Within one replay batch, the longest material single gap is retained for the factual notice. Separate intervals are not added across healthy periods. Retention loss takes precedence.
- Event location now reprojects the recorded event time onto each selected timeframe. It keeps the original alert evidence, waits for the corresponding native bar to load, and never writes the temporary marker to the chart layout. The compact summary shows the original decision period and trigger price; detailed threshold/observation evidence is collapsible.
- A late startup preference read can no longer clear an explicitly selected event symbol. This was reproduced on the real development instance with a cold browser and then covered by the browser event flow.

## Checks

- Backend alerts, inputs, execution, settlement, close and notification tests: 136 passed, 1 skipped (no PostgreSQL URL for that test).
- Isolated PostgreSQL alert contracts: 13 passed, 74 deselected.
- Real licensed-widget browser event flow: passed; includes a cold event deep link, M5/H1/D1 switching, NY17 D1-to-M5 mapping, latest and re-locate, marker persistence exclusion, record return, both themes, 375/412 widths, and 150% text.
- Desktop/mobile chart isolation browser flow: passed.
- Web production build and `ruff`: passed. `git diff --check`: passed.

## Development deployment

- Persistent Ubuntu Docker project: `mw-dev`, `https://quant.kookvv.com:8443`.
- Updated API, market-runtime, notification-worker and web only. Data-worker, database, TLS gateway and ntfy remained running. No schema migration.
- Deployed API image ID `sha256:58287792e73ce88d0f691957f188eb6bc2d9b73c2d0ad8d55a7b3942b992290d`; web image ID `sha256:e715e7ee5d3880ec64309c4c266fdcaa5514e35688269967018a676932627e4d`.
- All 11 existing alert identities, versions, runs, counts and config hashes were unchanged. Private before/after probes and run config are in `~/.local/share/market-watch-dev/evidence/alert-interruptions-20261120/`.
- Post-deploy readiness, mobile shell, authenticated health/status/rules APIs succeeded.
- Real development XAUUSD trigger record: cold entry, native M5/H1 controls, latest and re-locate all succeeded, with zero page errors and no acknowledge/handled/lifecycle/retry business writes. Actual screenshots and the read-only browser probe remain in the private evidence directory. Browser mobile viewport acceptance does not replace Android hardware touch/notification acceptance.

Targeted service commands (Ubuntu host only):

```sh
docker compose -p mw-dev -f /home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json up -d --no-build --no-deps api market-runtime notification-worker web
docker compose -p mw-dev -f /home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json stop api market-runtime notification-worker web
```

Rollback evidence retains the original image IDs in private `deployment.json` and `run-before.json`. Restore only these four image references in the current run config, preserving any later unrelated changes, then recreate those services with the first command. Do not replace the whole current config or touch the persistent data volume.

## Remaining live condition

The OANDA connection was still failing after deployment at `phase=tls route=proxy_tls type=ConnectError`, with no HTTP status. This is a real upstream/proxy transport interruption, not an authentication 401. Its cause was not changed by this task; short jitter is quieter, while sustained gaps and genuine missed intervals remain visible. Current active XAUUSD and EURUSD rules reported a waiting-for-recovery state during the post-deploy probe. Do not describe the OANDA feed as recovered based on the UI/notification change.

Screenshot evidence: [event-light-375.png](event-light-375.png), [event-dark-412-large.png](event-dark-412-large.png). Machine browser checks: [browser-proof.json](browser-proof.json).
