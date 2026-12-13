# FIX-2026-12-13-002 — App keep-current stale QA/Release SUCCESS WIP-cap deadlock

- **Objective:** `WOW-V17-E2E-RESTORATION-FINAL` Workstream A (writer admission / App adoption)
- **Incidents:** `#2136`, `#1021` (delivery), coordination `#1562` / Chunk 1 `#3153`
- **Base SHA:** `620196b79bd180870dbd3d41e92565fa1174bffb`
- **Governance:** `can_execute=false`, `DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true`, `terminal_authority=V17_TERMINAL_REDUCER`

## Reproduced failure mechanism

1. Engineering App adoption refuses new sources when `pending >= 3` open `wow-engineering/exact-replay-*` PRs (`APP_REVIEW_WIP_CAP` / `TARGET_APP_WIP_CAP_HOLD`).
2. Live occupants were `#3042` (CLEAN), `#3120` (BEHIND + QA/Release FAIL), `#2941` (DIRTY + QA/Release FAIL).
3. `wow-v17-engineering-auto-repair` delegated App keep-current only when the **stale behind head** already had five-check SUCCESS including Independent QA + Release Authority.
4. Behind App heads typically fail those checks *because* they are behind, so keep-current never ran → slots never freed → P0 exact-source adoption stalled indefinitely.
5. Dirty App integrations are never selected by keep-current and also permanently occupy WIP until closed.
6. Cursor cloud integration cannot Actions-dispatch (`HTTP 403`) and exact-source rescue requires actor `gregoryharper84-ship-it`.

## Permanent lesson

- App exact-replay keep-current must match `wow-v17-engineering-pr-keep-current` App-targeted policy: sync first, then require fresh CI/QA/Release on the new head.
- Preserve the five-check SUCCESS gate only for ordinary sync-only (`expected_head_sha`) when the Actions bot substitutes for owner authorization.
- Unrecoverable DIRTY App exact-replay PRs must be closed (source remains for clean re-adoption) or they permanently exhaust the WIP cap.
- Non-trust-root owner sources (e.g. `#3153`) never enter automatic discovery; owner exact-source dispatch remains mandatory.

## Corrective work

- Source: remove App-path stale five-check gate in `.github/workflows/wow-v17-engineering-auto-repair.yml`; update `test_v17_engineering_pr_keep_current_targeted.py`.
- Ops: closed `#2941` (WIP 3→2); requested owner merge of `#3042`; documented owner dispatch for `#3153`.

## Remaining owner actions

1. Queue/merge `#3042` with write-permission Mergify or existing protected merge path.
2. After this FIX merges, allow keep-current to sync `#3120`.
3. Dispatch `#3153` adoption at `c10b524a69c23bd76d7327a3bd0db9691e6d5860`.
4. Issue attributable SIRT disposition on `#1563` for that exact head (handoff `#7664225244`).
