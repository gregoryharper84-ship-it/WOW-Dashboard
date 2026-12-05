# WOW-MTCE-001 — 72-hour sprint acceptance tracker

Authority: GitHub #433. Coordination: #487, #204, #2164, #1021, #501, #1610, #1349.
PR: https://github.com/gregoryharper84-ship-it/WOW-Dashboard/pull/3039 (work on this PR only; no duplicate).

```text
can_execute = false
terminal_authority = V17_TERMINAL_REDUCER
baseline_main_sha = 84c42ec170984d2365e15266468e11625a18f39f
branch = cursor/wow-mtce-001-universal-trainer-e77f
pr = 3039
working_head = 175b2a5a16b67929dbdad58f456c1c6ec320fe81
empirical_trainer_commit = e9db7e3e87a954251bdf5fb4956334730eacef08
critical_evidence = issue #433 comment 7444686798 (follow-up to 7444615544)
local_pytest = 20 passed (universal_inhouse_trainer + independent_certification_runner)
exact_head_ci_tip = 175b2a5a16b67929dbdad58f456c1c6ec320fe81
exact_head_ci = GREEN_NO_FAILURES (27 pass; 2 skipping; 0 fail) via gh pr checks 3039
console_origin_tip = 3711f63916a32cc04863e433e75b9149483db43a
console_republish = BLOCKED_WITH_EXACT_REASON PUBLISH_APP_TOOL_UNAVAILABLE_ON_SUBAGENT (GetDynamicTools/CallDynamicTool cursor-cloud publish-app not present; vite preview http://127.0.0.1:8765 ready)
```

| Deliverable | Owner | Status | Proof | Next action |
|---|---|---|---|---|
| Automation 404 / admission | AMRT | FIXED_AND_VERIFIED (admission) | `WOW_MTCE_001_ADMISSION_RECEIPT.md` — env id ≠ automation UUID; Cursor cloud agent admitted | Keep #1021 for unattended controller; do not block offline work |
| Capability inventory | AMRT | COMPLETE | `WOW_MTCE_001_FOUNDATION_INVENTORY.json` + `inventory_adapters()` | Refresh when new routes land |
| Unified in-house trainer | AMRT | IMPLEMENTED_RESEARCH+EMPIRICAL | `v17/universal_inhouse_trainer.py` empirical fixed-window + labeled RESEARCH_FIXTURE | Keep fixture path labeled SYNTHETIC only |
| Sport-specific adapters | AMRT | PARTIAL | NBA TEAM_EVENT empirical + fixture; NBA PROP research fixtures; NFL/MLB regression holds | Unlock evidence-gated sports when cohort pins admit |
| GitHub PR | AMRT | OPEN | PR #3039 on `cursor/wow-mtce-001-universal-trainer-e77f` | Continue on #3039 only |
| Historical replay engine | AMRT | REUSED | Native `basketball_team_event_specialist` + optional NBA replay modules | DB-backed certification replay still required for eligibility |
| Calibration engine | AMRT | REUSED / BLOCKED_FOR_ELIGIBILITY | Empirical receipt is raw-only; prior-only calibration not yet minted | Fit prior-only calibrator before any CERTIFICATION_ELIGIBLE |
| Independent certification runner | AMRT | IMPLEMENTED_GATED | `assess_certification_eligibility` requires hashes, leakage, replay, paired challenger, calibration, lower bounds | Do not auto-certify / auto-promote |
| Champion vs challenger | AMRT | PARTIAL | Home-rate baseline vs empirical challenger on 780 holdout via `challenger_evaluator` | Long-window frozen artifact paired comparison still open |
| Immutable receipts | AMRT | IMPLEMENTED | EMPIRICAL + RESEARCH_FIXTURE receipt JSON under `v17/receipts/` | Persist to governed store only under existing writers |
| NBA moneyline pilot | AMRT | EMPIRICAL_RESEARCH_NOT_CERTIFIED | Fixed-window 3101/780 metrics reproduced; see Objective A | Calibration + independent replay + prospective cohort |
| NBA player-prop pilot | AMRT | RESEARCH_CANDIDATE_ONLY + FORWARD_BLOCKED | POINTS fitted artifact present; zero snapshots/captures | Admissible authentic POINTS offers before production |
| NFL/MLB regression protection | AMRT | ENFORCED | Adapter returns `TRAINER_REGRESSION_PROTECTION_ONLY` | Keep fixtures untouched |
| Production registry / Action | AMRT | NOT_PERFORMED | Gates unchanged | Only after governed promotion evidence |
| Continuous learning (#2164) | AMRT | NOT_IN_THIS_DIFF | Out of scope for admission unblock | Separate governed path |
| Sprint console | AMRT | CODE_PUSHED_REPUBLISH_BLOCKED | Origin tip `3711f63` loads EMPIRICAL receipts; `publish-app` tool absent on this subagent | Parent/desktop must invoke `cursor-cloud publish-app` with preview `http://127.0.0.1:8765` |
| Exact-head CI (#3039) | AMRT | GREEN_NO_FAILURES | tip `175b2a5`; 27 pass incl. rapid regression, required-three, governed shards, CodeQL; 2 skipping | No MTCE CI fix required |

## Objective IDs (issue #433 comment 7444686798)

| Objective ID | Result | Evidence |
|---|---|---|
| OBJ-A Empirical fixed-window refit | REPRODUCED | Train 3101 (2023-11-03→2026-01-06), holdout 780 (2026-01-07→2026-06-13); Brier `0.2266404897909198`, log loss `0.6441182375768977`, accuracy `62.05128205128205%` within `1e-12` of comment reference |
| OBJ-B Evidence labeling | COMPLETE | `SYNTHETIC`/`RESEARCH_FIXTURE` vs `EMPIRICAL`/`HISTORICAL_FIXED_WINDOW`; prospective eligibility false |
| OBJ-C Certification gates | COMPLETE (fail-closed) | Eligibility blockers remain: independent replay, calibration, lower bounds (and empirical≠fixture) |
| OBJ-D NBA POINTS forward | BLOCKED_WITH_EXACT_REASON | `WOW_MTCE_001_NBA_PROP_POINTS_FORWARD_EVIDENCE_STATUS.json` |
| OBJ-E PR continuity | OPEN | PR #3039 only; no duplicate branch/PR |

## Artifact checksums / sample sizes

```text
dataset_path = artifacts/wow-engine/v17/datasets/nba_team_event_fixed_window_2024_2026_settled.json
dataset_sha256 = b4b104bf50fd65c11055bcd50be7066df2389f829e68b03247caa2c17f71899e
specialist_code_sha256 = 37cca9f78d88f7f8a84af09767af65823679ed5cbd2dfd182acb6f5b742d54eb
settled_window_games = 3970
franchise_games = 3962
non_franchise_games = 8
burn_in_exclusions = 81
modeled_rows = 3881
train_n = 3101
holdout_n = 780
artifact_checksum (LogisticArtifact) = 3cedab6f878d78f9529a2e45b825cbebf0b2fee83fb2296844b22ff5811a99a8
```

Receipts:

- `receipts/WOW_MTCE_001_NBA_TEAM_EVENT_EMPIRICAL_TRAINING_RECEIPT.json` — EMPIRICAL
- `receipts/WOW_MTCE_001_NBA_TEAM_EVENT_EMPIRICAL_INDEPENDENT_CERT_RECEIPT.json` — research pass, NOT eligible
- `receipts/WOW_MTCE_001_NBA_TEAM_EVENT_RESEARCH_TRAINING_RECEIPT.json` — SYNTHETIC / RESEARCH_FIXTURE
- `receipts/WOW_MTCE_001_NBA_TEAM_EVENT_INDEPENDENT_CERT_RECEIPT.json` — research fixture only
- `receipts/WOW_MTCE_001_NBA_PROP_POINTS_FORWARD_EVIDENCE_STATUS.json` — typed forward blockers

## Typed blockers (remaining)

```text
CERT_INDEPENDENT_REPLAY_REQUIRED
CERT_CALIBRATION_EVIDENCE_REQUIRED
CERT_LOWER_BOUND_EVIDENCE_REQUIRED
SCHEDULED_START_UTC_UNPOPULATED_IN_APPROVED_WINDOW
NBA_PROP_EVIDENCE_SNAPSHOTS_ABSENT
NBA_FORWARD_EVIDENCE_CAPTURES_ABSENT
NBA_SCALAR_FORWARD_COHORT_NOT_CERTIFIED
NBA_SCALAR_EXACT_LINE_CALIBRATION_MISSING
NBA_SCALAR_CANONICAL_ACTION_CANARY_MISSING
LONG_WINDOW_FROZEN_ARTIFACT_PAIRED_COMPARISON_PENDING
PUBLISH_APP_TOOL_UNAVAILABLE_ON_SUBAGENT
```

## Backend / capability / governance / editor (independent)

```text
BACKEND_RUNTIME = UNCHANGED_BY_THIS_DIFF
MODEL_CAPABILITY = RESEARCH_ADAPTER_ONLY_NO_PROMOTION
REPOSITORY_GOVERNANCE = BRANCH_PR_REQUIRED
LIVE_GPT_EDITOR_SYNC = NOT_ATTESTED
prospective_certification_eligible = false
automatic_certification = false
automatic_promotion = false
```

Green local pytest on the new modules is necessary but not COMPLETE for production acceptance.
A research certification pass is not statistical production certification and does not authorize promotion.
