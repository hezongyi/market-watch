# Compact trigger-location header and marker toggle

2026-11-20 · baseline `0b23a058` · branch `fix/event-location-compact-20261120`.

F0: mobile UI and its existing native chart adapter only. No backend, schema, rule, notification or desktop settings changes.

- Header reduced from approximately 147px to **91px** at the actual development 412px viewport. Title, recorded time, original decision period and trigger price share the first row; evidence expansion and 44px icon actions share the second.
- The eye button hides/shows this event's vertical marker, threshold line and their labels together. It changes only these drawing entities' `visible` property. Viewport, resolution, alert rules and unrelated rule lines remain intact.
- Hidden state is retained during timeframe changes and re-location within this event view. Entering another event or returning afresh starts with visible markers. Drawings remain excluded from chart saves.

## Verification

- Production web build, native adapter unit scenarios and event identity mapping: passed.
- Licensed-widget browser scenarios: passed. Native drawing properties verified hidden/restored, viewport unchanged, hidden state retained across period switching, cross-period event mapping retained. Return paths and cold entry covered.
- Layout screenshots: 375/412px, light/dark, normal/150% root font; no horizontal overflow.
- Desktop/mobile settings and widget isolation: passed.
- Ubuntu persistent `mw-dev` actual XAUUSD event: visible → hidden → M5 while hidden → restored, all passed. Header measured 91px; no page errors and no ack/handled/lifecycle/retry requests. Browser mobile viewport evidence does not claim Android hardware acceptance.

Fixture evidence: [compact-light-375.png](compact-light-375.png), [compact-dark-412-large.png](compact-dark-412-large.png), [markers-hidden.png](markers-hidden.png), [browser-proof.json](browser-proof.json).

## Development deployment

Host: Ubuntu Docker · project `mw-dev` · <https://quant.kookvv.com:8443>.

Only web was recreated. API and all three background workers retained their container IDs and start times. Image: `sha256:75b21a67a980bea3196b3aec13151919bb215ae1686a937f1e60f588efec8fc4`.

Private run snapshot, before/after images and actual browser screenshots are in `~/.local/share/market-watch-dev/evidence/event-location-compact-20261120/`. Prior web image: `sha256:e715e7ee5d3880ec64309c4c266fdcaa5514e35688269967018a676932627e4d`.

```sh
docker compose -p mw-dev -f /home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json up -d --no-build --no-deps web
docker compose -p mw-dev -f /home/quant/.local/share/market-watch-dev/updates/mw-mobile-resume-20261117/run.json stop web
```

For rollback, restore only the web image reference in the current run config to the prior ID and execute the first command. Preserve later unrelated config changes. No production release or APK update is required for this web change.
