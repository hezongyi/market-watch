# v2.0.20 quality improvements — development evidence

Baseline: `586d811004cb99ef6d04cbeed032abafec5171ef` (`v2.0.20`).
[Scope and acceptance](../../plans/2026-12-06-v2.0.20-quality-improvements.md).

A: P0, CI/test entry only. B/C: F1, installed artifact identity and persistent runtime JSON compatibility / finite session scheduling. No schema migration planned. All verification uses Ubuntu Docker. No production, formal tags, merges or real orders authorized.

## Initial inventory

Persistent `mw-dev` has MT4 API/web/trading candidates and older market/data/notification images. Preserve all of them until an integration candidate is verified. Local resources: 7.8 GiB available RAM, 29 GiB disk. Reuse existing Python/browser/Android dependencies; use isolated PG14.24 for persistent compatibility tests. No Unraid development.

Branch protection read on 2026-12-06: strict checks backend/web/compose, GitHub Actions App 15368; enforce admins enabled; no rulesets returned. Android protection must wait until A is authorized and merged and main produces its context. No setting changed.

## Checks

Implementation in progress; results below are added only after execution.
