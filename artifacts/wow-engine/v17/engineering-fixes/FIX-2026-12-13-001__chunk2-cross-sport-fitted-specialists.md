# FIX-2026-12-13-001 — Chunk 2 Cross-Sport Fitted-Model Specialists & 13-Sport Calibration Audit

- **Objective:** `WOW-V17-E2E-RESTORATION-002` (Coordination: `#1562`, `#2020`)
- **Base SHA:** `620196b79bd180870dbd3d41e92565fa1174bffb`
- **Governance:** `can_execute=false`, `DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true`, `terminal_authority=V17_TERMINAL_REDUCER`, `probability_publishable=false` (non-serving research/challenger build; zero ChatGPT PR overlap).

## Reproduced Failure Mechanisms & Permanent Lessons
1. **NBA Scalar Calibration & Missing 3PM Route:** All 7 existing NBA scalar routes (`v17/nba_scalar_fitted_candidate.py`) were hard-blocked on `UNAVAILABLE_CANDIDATE_ONLY`, while `THREE_POINTERS_MADE` was absent across hydration, candidate, settlement, and registry layers. *Lesson:* Model all 9 markets via one physically coherent 7-component joint distribution (`OTHER_PTS + 3*3PM == PTS`) with strictly unpooled `(market, direction)` Platt calibrators and blowout-rest minutes filtering.
2. **NBA Partial-Game Non-Substitution:** Zero dedicated `1Q`/`1H` specialists existed on `main`. *Lesson:* Enforce an explicit `assert_period_isolated()` barrier (`PARTIAL_GAME_FULL_GAME_SUBSTITUTION_FORBIDDEN`) preventing full-game or cross-period probability substitution.
3. **NCAAF/NCAAB/NHL Material-State & Source-Rights Guards:** Real on-disk holdout replays (`ncaaf_holdout_replay_v1.json`, `nhl_holdout_replay_v1.json`) use `IDENTITY_RAW_PROBABILITY_V1`, and commercial-restricted feeds (e.g., MoneyPuck free tier) cannot enter production training. *Lesson:* Bind QB/goalie state into `material_state_digest`, enforce `GOALS <= SHOTS_ON_GOAL` and `GOALS + ASSISTS == POINTS`, and fail closed on unconfirmed starters/lineups or noncommercial data sources.
4. **Registry Publishability Gap Across 13 Sports:** Production registry snapshot (`2026-12-10`) records 31 prop routes across 4 sports with `0` publishable rows and `0` rows in `wow_team_event_specialist_certifications`. Code-only fitting never substitutes for rights-cleared real corpora, non-author SIRT acceptance (`#1563`/`#207`), or independent QA/Release promotion.
