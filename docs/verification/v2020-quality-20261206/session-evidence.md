# OANDA SG finite live-session review

Read on 2026-12-06 (UTC); source files retained locally in `/tmp/mw-quality-oanda-{hours,holidays}.html`.

- Regular hours: https://www.oanda.com/sg-en/trading/hours-of-operation/
- Holiday table: https://www.oanda.com/sg-en/trading/holiday-trading-hours/
- Existing private override explicitly records the user-confirmed SG account; preserve its exact opaque scope binding. Do not infer an account from display names.

The regular-hours page states forex Sun–Fri 17:05–16:59 New York, six-minute 16:59–17:05 daily break; NZD adds a six-minute pause from 06:59 Auckland. XAU/USD states Sun–Fri 18:05–16:59 New York. We retain fully closed minute interiors (New York 17:00–17:04 FX / 17:00–18:04 gold; Auckland 07:00–07:04 NZD), with adjacent minutes unknown. Auckland pauses become explicit UTC closures in each finite window, independently of New York DST.

Reviewed intended operational window: `[2026-12-06T00:00:00Z, 2026-12-13T00:00:00Z)`, no longer than seven days. The currently published 2026 holiday table's newest entry is 26 November Thanksgiving; no entry affects this window. This records the table as read, not holiday completeness for later weeks. Re-review by 2026-12-12T00:00:00Z (24h warning threshold), and expire at 2026-12-13T00:00:00Z.

Current read-only snapshot found nine actual desired dependencies: EUR_USD, GBP_USD, USD_CAD, USD_JPY, AUD_USD, AUD_JPY, GBP_JPY, NZD_USD, XAU_USD. The registered datasets individually have compatible realtime defaults off but are required as mapped dependency targets. Resident list is empty. Existing overrides for EUR_USD/XAU_USD end on 2026-10-18; the other seven have no effective finite profile.

No calendar identity, history, candle, rule, demand or trading-account record is changed by this review. Account-bound output stays private. Configuration application and candidate deployment require a verified integration preserving the active MT4 session; evidence below records whether that switch actually happened.

Raw page SHA-256: regular `82448716c60e722c1c9944b3997b7db3680ececa4e37e87e10668df8a3c15a97`, holidays `df01d29f7d9469cea5d65b85dae84edbf44d0388ec5ee97323537751be38b0da`.
