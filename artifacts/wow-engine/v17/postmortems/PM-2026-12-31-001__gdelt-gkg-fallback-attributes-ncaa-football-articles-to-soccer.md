# PM-2026-12-31-001 — GDELT GKG fallback attributes NCAA football articles to soccer

- status: FIX_IN_PROGRESS
- severity: P2
- domain: V17 news research acquisition / GDELT GKG sport path filtering
- team_contract_version: "1.0"
- primary_subsystem: SLATE_IDENTITY
- secondary_subsystems: []
- workflow_stage: ENGINEERING
- current_owner: ENGINEERING_AGENT
- reported_by: operator
- reproduction_status: REPRODUCED
- root_cause_status: CONFIRMED
- risk_class: R1
- protected_contracts_touched: []
- created_utc: 2026-12-31T18:45:40Z
- updated_utc: 2026-12-31T18:45:50Z
- runtime_generation: V17_ACTIVE
- terminal_authority: V17_TERMINAL_REDUCER
- can_execute: false

## Expected Behavior

When the GDELT GKG fallback filter (`v17/gdelt_gkg_fallback.py::_row_matches_sport`)
classifies a row for a sport, an official NCAA football article from
`ncaa.com/news/football/...` must match only `americanfootball_ncaaf`. It must
not match `soccer`.

## Actual Behavior

`_row_matches_sport("soccer", ...)` returned `True` for the NCAA football URL
`https://www.ncaa.com/news/football/article/2026-12-17/everything-know-about-2026-fcs-semifinals`
with title `Everything to know about the 2026 FCS semifinals`.

## Impact

Soccer research news receipts can contain NCAA football articles. The defect is
limited to sport attribution in the evidence-only news discovery filter. It does
not affect probabilities, calibration, fitted models, terminal semantics or
execution. `can_execute=false`.

## Evidence

- Issue #2749; related public fix record PR #3437.
- Base main `0843d19972466e2567b16b9bace68f7b9b8f54ac`.
- Branch `fix/2749-gdelt-soccer-ncaa-football-path`, commit
  `2688e1019ea9981ac25222d960212f207f39bb05`.
- Reproduced before repair: `_row_matches_sport` returned `True` for soccer on
  the NCAA football URL above.
- After repair: `test_v17_gdelt_gkg_fallback.py`,
  `test_v17_news_feed_research_adapter.py` and
  `test_v17_news_active_slate.py` passed (105 passed).

## Reproduction

```bash
cd artifacts/wow-engine
python -c "from v17 import gdelt_gkg_fallback as g; print(g._row_matches_sport('soccer','https://www.ncaa.com/news/football/article/2026-12-17/everything-know-about-2026-fcs-semifinals','Everything to know about the 2026 FCS semifinals'))"
```

Pre-repair result: `True` (expected `False`).

## Root Cause

`_row_matches_sport` checked `SPORT_HOST_PATH_PREFIXES` for the requested sport,
then fell back to the generic `SPORT_PATH_RE` marker. `SPORT_PATH_RE["soccer"]`
contains the generic marker `/football`. That marker matched the
`ncaa.com/news/football/` path even though that host+path prefix is owned by
`americanfootball_ncaaf` in `SPORT_HOST_PATH_PREFIXES`. The article title had no
soccer keyword, so the match came only from the cross-sport path marker.

Root cause status: CONFIRMED, confidence HIGH.

## Acceptance Criteria

- NCAA football paths on `ncaa.com` and `data.ncaa.com` are rejected for soccer
  while still accepted for `americanfootball_ncaaf`.
- Generic `/football` paths on other hosts still match soccer.
- Existing NCAAF/NCAAB and neighboring news adapter tests still pass.

## Governance Classification

Class B / R1: evidence-only news discovery sport filter. No probability,
calibration, model artifact, threshold, terminal reducer, auth, secret or
database behavior change. `can_execute=false`; `V17_TERMINAL_REDUCER` remains
terminal authority. Match rules, HTTPS/timestamp/attribution and request limits
are unchanged.

## Learning

- Failure category: cross-sport path-marker collision.
- Preventive control: `_row_matches_sport` now rejects a row for another sport
  when the host+path matches a prefix owned by a sport in
  `SPORT_HOST_PATH_PREFIXES`, before the generic `SPORT_PATH_RE` fallback.
  New `ncaa.com` sport paths must be added with both host and path plus a
  cross-sport rejection test.
- Why existing tests missed it: NCAA.com tests covered NCAAB and NCAAF
  acceptance and lookalike rejection. Soccer was excluded from the
  cross-sport rejection list because its generic `/football` marker already
  accepted the URL; no test asserted rejection for soccer.

## Linked Engineering Fixes

- FIX-2026-12-31-001

## Closure Criteria

A new team-governed incident cannot be VERIFIED_CLOSED until root cause,
acceptance criteria, independent review, required System Architect review, QA,
release/production verification when applicable, and Reporter FIXED_VERIFIED
closure all pass. PR #3437 is open and not merged; this record stays FIX_IN_PROGRESS.
