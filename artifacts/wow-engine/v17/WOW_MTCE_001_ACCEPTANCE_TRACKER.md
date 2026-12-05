# WOW-MTCE-001 — 72-hour sprint acceptance tracker

Authority: GitHub #433. Coordination: #487, #204, #2164, #1021, #501, #1610, #1349.

```text
can_execute = false
terminal_authority = V17_TERMINAL_REDUCER
baseline_main_sha = 84c42ec170984d2365e15266468e11625a18f39f
```

| Deliverable | Owner | Status | Proof | Next action |
|---|---|---|---|---|
| Automation 404 / admission | AMRT | FIXED_AND_VERIFIED (admission) | `WOW_MTCE_001_ADMISSION_RECEIPT.md` — env id ≠ automation UUID; Cursor cloud agent admitted | Keep #1021 for unattended controller; do not block offline work |
| Capability inventory | AMRT | COMPLETE | `WOW_MTCE_001_FOUNDATION_INVENTORY.json` + `inventory_adapters()` | Refresh when new routes land |
| Unified in-house trainer | AMRT | IMPLEMENTED_RESEARCH | `v17/universal_inhouse_trainer.py` + tests @ `9429313678720393ae1b0906b51026d637815eb8` | Owner open PR (token lacks createPullRequest) |
| Sport-specific adapters | AMRT | PARTIAL | NBA TEAM_EVENT + NBA PROP (POINTS/REBOUNDS/ASSISTS/THREE_POINTERS/PRA) research; NFL/MLB regression holds; NHL factory; NCAAF/NCAAB/WNBA evidence-gated | Unlock evidence-gated sports when cohort pins admit |
| GitHub PR | AMRT | BLOCKED_WITH_EXACT_REASON | Branch pushed; `gh`/API return `Resource not accessible by integration` on createPullRequest | Owner opens PR from compare URL |
| Historical replay engine | AMRT | REUSED | Existing NBA/basketball/team_event replay modules wired optionally | DB-backed NBA replay under existing gates |
| Calibration engine | AMRT | REUSED | `binary_candidate_lifecycle` + prop calibrator modules | No new calibrator authority |
| Independent certification runner | AMRT | IMPLEMENTED_RESEARCH | `v17/independent_certification_runner.py` + prop identity/metrics checks | Protected CI on PR |
| Champion vs challenger | AMRT | REUSED | `challenger_evaluator.evaluate` via independent runner | Supply production paired rows when available |
| Immutable receipts | AMRT | IMPLEMENTED | `receipt_sha256` / `certification_receipt_sha256` + MTCE receipt JSON | Persist to governed store only under existing writers |
| NBA moneyline pilot | AMRT | RESEARCH_CANDIDATE_ONLY | `WOW_MTCE_001_NBA_TEAM_EVENT_RESEARCH_TRAINING_RECEIPT.json` | Native factory + DB when quota/credentials allow |
| NBA player-prop pilot | AMRT | RESEARCH_CANDIDATE_ONLY | Prop research fixtures for POINTS/REBOUNDS/ASSISTS/THREE_POINTERS/PRA + cert receipts | Admissible authentic offers before production |
| NFL/MLB regression protection | AMRT | ENFORCED | Adapter returns `TRAINER_REGRESSION_PROTECTION_ONLY` | Keep fixtures untouched |
| Production registry / Action | AMRT | NOT_PERFORMED | Gates unchanged | Only after governed promotion evidence |
| Continuous learning (#2164) | AMRT | NOT_IN_THIS_DIFF | Out of scope for admission unblock | Separate governed path |
| Sprint console | AMRT | VIEW_ONLY_EXTERNAL | `wow-mtce-console` Private Grok app; GitHub/Render/Supabase remain authoritative | No credentials/proprietary artifacts pushed |

## Backend / capability / governance / editor (independent)

```text
BACKEND_RUNTIME = UNCHANGED_BY_THIS_DIFF
MODEL_CAPABILITY = RESEARCH_ADAPTER_ONLY_NO_PROMOTION
REPOSITORY_GOVERNANCE = BRANCH_PR_REQUIRED
LIVE_GPT_EDITOR_SYNC = NOT_ATTESTED
```

Green local pytest on the new modules is necessary but not COMPLETE for production acceptance.
A research certification pass is not statistical production certification and does not authorize promotion.
