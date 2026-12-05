# WOW-MTCE-001 — 72-hour sprint acceptance tracker

Authority: GitHub #433. Coordination: #487, #204, #2164, #1021, #501.

```text
can_execute = false
terminal_authority = V17_TERMINAL_REDUCER
baseline_main_sha = 84c42ec170984d2365e15266468e11625a18f39f
```

| Deliverable | Owner | Status | Proof | Next action |
|---|---|---|---|---|
| Automation 404 / admission | AMRT | FIXED_AND_VERIFIED (admission) | `WOW_MTCE_001_ADMISSION_RECEIPT.md` — env id ≠ automation UUID; Cursor cloud agent admitted | Keep #1021 for unattended controller; do not block offline work |
| Capability inventory | AMRT | COMPLETE | `universal_inhouse_trainer.inventory_adapters()` + existing modules on main | Refresh when new routes land |
| Unified in-house trainer | AMRT | IMPLEMENTED_RESEARCH | `v17/universal_inhouse_trainer.py` + `test_v17_universal_inhouse_trainer.py` | PR → protected CI |
| Sport-specific adapters | AMRT | PARTIAL | NBA TEAM_EVENT offline/native; NBA PROP POINTS evidence-gated; NFL/MLB regression holds; NHL factory delegate | Extend NCAAF/NCAAB/WNBA when evidence admits |
| Historical replay engine | AMRT | REUSED | Existing `nba_team_event_certification_replay` / basketball / team_event replay modules wired optionally | DB-backed NBA replay under existing gates |
| Calibration engine | AMRT | REUSED | `binary_candidate_lifecycle` + prop calibrator modules | No new calibrator authority |
| Independent certification runner | AMRT | IMPLEMENTED_RESEARCH | `v17/independent_certification_runner.py` + tests | PR → protected CI |
| Champion vs challenger | AMRT | REUSED | `challenger_evaluator.evaluate` via independent runner | Supply production paired rows when available |
| Immutable receipts | AMRT | IMPLEMENTED | `receipt_sha256` / `certification_receipt_sha256` | Persist to governed store only under existing writers |
| NBA moneyline pilot | AMRT | RESEARCH_CANDIDATE_ONLY | Offline fixture train via universal trainer (not pregame) | Native factory + DB when quota/credentials allow |
| NBA player-prop pilot | AMRT | HOLD | `TRAINER_PROP_OBSERVATIONS_REQUIRED` — no invented lines | Admissible observations / hydration |
| NFL/MLB regression protection | AMRT | ENFORCED | Adapter returns `TRAINER_REGRESSION_PROTECTION_ONLY` | Keep fixtures untouched |
| Production registry / Action | AMRT | NOT_PERFORMED | Gates unchanged | Only after governed promotion evidence |
| Continuous learning (#2164) | AMRT | NOT_IN_THIS_DIFF | Out of scope for admission unblock | Separate governed path |

## Backend / capability / governance / editor (independent)

```text
BACKEND_RUNTIME = UNCHANGED_BY_THIS_DIFF
MODEL_CAPABILITY = RESEARCH_ADAPTER_ONLY_NO_PROMOTION
REPOSITORY_GOVERNANCE = BRANCH_PR_REQUIRED
LIVE_GPT_EDITOR_SYNC = NOT_ATTESTED
```

Green local pytest on the new modules is necessary but not COMPLETE for production acceptance.
