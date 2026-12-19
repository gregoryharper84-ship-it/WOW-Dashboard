# WOW V17 - Reconciled Restoration Ledger

**As of:** `2026-12-19T15:37:57Z`
**Ledger status:** `WORKING_NOT_COMPLETE`
**Completion metric:** `EQUAL_WEIGHT_MILESTONE_GATE_COMPLETION`
**Milestone gate completion:** `30.8%` (10/27 gates verified; 13 in progress; 4 blocked)
**Frozen scorecard engineering progress:** `3.97%`
**Independently verified production coverage:** `0.0%` (0/132 routes)
**Publication readback:** `probability_publishable=false`
**Terminal authority:** `V17_TERMINAL_REDUCER`
**can_execute:** `false`
**Ledger digest:** `49f05b5d22a4baff3aee9e56d6cac3811850fce9f261ba1b0515b91612613c1e`

The reported `69%` owner estimate is **unreconciled** and is not used in the milestone gate completion percentage; it is `38.2` percentage points above it. Gate statuses are derived from observations or explicit evidence rules. Only `VERIFIED` gates earn credit, and a `VERIFIED` gate needs independent evidence. Owner-reported facts alone, and open, draft or merged engineering work, never earn model-restoration credit.

The frozen scorecard is a separate route-weighted measurement frame: `3.97%` engineering progress and `0.0%` verified production coverage across 132 routes. It is not replaced by the equal-weight milestone gate metric.

## Milestones

| Milestone | Owner | Completion | Verified gates | Status |
| --- | --- | ---: | ---: | --- |
| `BACKEND` - Stable V17 runtime and authenticated connectivity | `RELEASE_VERIFICATION` | 50.0% | 2/4 | `IN_PROGRESS` |
| `DATA` - Verified official inputs, provenance and settlement | `ENGINEERING` | 33.3% | 1/3 | `IN_PROGRESS` |
| `SPECIALISTS` - Fitted artifacts and valid calibration | `MODEL_EXCELLENCE` | 50.0% | 2/4 | `IN_PROGRESS` |
| `SCORING` - Authentic end-to-end scoring receipts | `ENGINEERING` | 0.0% | 0/3 | `IN_PROGRESS` |
| `CERTIFICATION` - Independent replay, holdout and calibration acceptance | `INDEPENDENT_QA` | 33.3% | 1/3 | `IN_PROGRESS` |
| `PUBLICATION` - Valid lower bounds and terminal eligibility | `RELEASE_VERIFICATION` | 0.0% | 0/2 | `IN_PROGRESS` |
| `GPT_INTEGRATION` - Actual user-facing scoring and receipt retrieval | `PLATFORM_INTEGRATION` | 0.0% | 0/3 | `IN_PROGRESS` |
| `RELIABILITY` - Verified unattended execution and recovery | `ENGINEERING` | 80.0% | 4/5 | `IN_PROGRESS` |

## Milestone detail

### `BACKEND` - Stable V17 runtime and authenticated connectivity

- **Owner:** `RELEASE_VERIFICATION`
- **Completion:** `50.0%` (2/4 gates verified)
- **Status:** `IN_PROGRESS`
- **Acceptance evidence:** `github_snapshot_20261219`, `render_governance_20261219`, `render_health_20261219`
- **Blockers:** `AUTHENTICATED_GPT_SCORING_NOT_VERIFIED`, `MCP_CANDIDATE_REVISION_BEHIND_PRODUCTION`, `WORKER_LIVENESS_OWNER_REPORTED_ONLY_NOT_INDEPENDENTLY_VERIFIED`
- **PR/SHA references:** #3245 merged `f50f0b455a4e3786d04afd10cc485fd296dea481`; #3259 merged `9f05417d996e5a476933dd771c5680e2d6b4aa24`

- **`BACKEND_V17_RUNTIME_LIVE`** - `VERIFIED`
  - Requirement: The governed V17 backend responds with runtime_generation=V17_ACTIVE and can_execute=false.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.runtime_v17_live` (condition_met=true)
  - PR/SHA: `deploy:render-backend-20261219` deployed `9f05417d996e5a476933dd771c5680e2d6b4aa24` (source #3259)
  - Evidence: `render_health_20261219`, `render_governance_20261219`
  - Blocker: none
- **`BACKEND_RENDER_REVISION_MATCHES_MAIN`** - `VERIFIED`
  - Requirement: The deployed Render backend revision equals protected main 9f05417d996e5a476933dd771c5680e2d6b4aa24.
  - Derived status: `SHA_MATCH` from `render_health.deployed_sha == github_snapshot.main_sha` (condition_met=true)
  - PR/SHA: `deploy:render-backend-20261219` deployed `9f05417d996e5a476933dd771c5680e2d6b4aa24` (source #3259); #3259 merged, head `e92f63818ab760d974a940c412c9ec32f84207de`, merge `9f05417d996e5a476933dd771c5680e2d6b4aa24`
  - Evidence: `render_health_20261219`, `github_snapshot_20261219`
  - Blocker: none
- **`BACKEND_WORKER_LIVE_AT_DEPLOYED_SHA`** - `IN_PROGRESS`
  - Requirement: The production worker is live on the latest deployed SHA 9f05417d996e5a476933dd771c5680e2d6b4aa24.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.worker_live_at_deployed_sha` (condition_met=true)
  - PR/SHA: `deploy:render-backend-20261219` deployed `9f05417d996e5a476933dd771c5680e2d6b4aa24` (source #3259)
  - Evidence: `owner_status_report_20261219`
  - Blocker: `WORKER_LIVENESS_OWNER_REPORTED_ONLY_NOT_INDEPENDENTLY_VERIFIED`
- **`BACKEND_AUTHENTICATED_CONNECTIVITY_END_TO_END`** - `BLOCKED`
  - Requirement: Authenticated client scoring and receipt retrieval work end to end.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.authenticated_connectivity_end_to_end` (condition_met=false)
  - PR/SHA: `deploy:mcp-candidate-20261219` deployed `f50f0b455a4e3786d04afd10cc485fd296dea481` (source #3245); #3245 merged, head `f5ed58b705d9b99b54298800255b876860ba1e9f`, merge `f50f0b455a4e3786d04afd10cc485fd296dea481`
  - Evidence: `owner_status_report_20261219`
  - Blocker: `AUTHENTICATED_GPT_SCORING_NOT_VERIFIED`, `MCP_CANDIDATE_REVISION_BEHIND_PRODUCTION`

### `DATA` - Verified official inputs, provenance and settlement

- **Owner:** `ENGINEERING`
- **Completion:** `33.3%` (1/3 gates verified)
- **Status:** `IN_PROGRESS`
- **Acceptance evidence:** `render_health_20261219`
- **Blockers:** `CROSS_SPORT_PROVENANCE_AND_SETTLEMENT_NOT_ACCEPTED`, `CURRENT_DATA_AND_SETTLEMENT_NOT_CERTIFIED`, `NBA_HISTORICAL_RAW_PREIMAGES_MISSING`, `NBA_TRAINING_ATTESTATION_RECEIPTS_MISSING`, `SOURCE_PROVENANCE_NOT_CERTIFIED`
- **PR/SHA references:** #3200 open `fe5c63f2fe9c03d8c478b211eba0f035d3bc42fd`; #3253 open `645b7eaf6f35d8c67db3b0206137176b69b4c196`; #3258 open `20b9f1446c1641e8977784f2d0038dd02d4f03c8`; #3261 open `c104b7e5be5df7453138a4e9f9600211f0c7cf16`; #3262 open `f698471101e101ea236afff828e1abbd1a57bca4`; #3265 open `311f381932a52939261483e86a0a81d582e1e2a6`

- **`DATA_CERTIFIED_BASELINE_INPUTS_VERIFIED`** - `VERIFIED`
  - Requirement: The certified MLB and ready NFL bridges report operational readiness with no readiness blockers.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.baseline_mlb_nfl_inputs_verified` (condition_met=true)
  - PR/SHA: `deploy:render-backend-20261219` deployed `9f05417d996e5a476933dd771c5680e2d6b4aa24` (source #3259)
  - Evidence: `render_health_20261219`
  - Blocker: none
- **`DATA_NBA_W3STD_HISTORICAL_PROVENANCE_VERIFIED`** - `IN_PROGRESS`
  - Requirement: The NBA W3STD historical corpus has immutable raw preimages, independent hash recomputation, and tipoff and settlement attestations.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.nba_w3std_historical_provenance_verified` (condition_met=false)
  - PR/SHA: #3200 open, draft=true, head `fe5c63f2fe9c03d8c478b211eba0f035d3bc42fd`; #3261 open, draft=true, head `c104b7e5be5df7453138a4e9f9600211f0c7cf16`
  - Evidence: `nba_w3std_provenance_doc_20261217`, `owner_status_report_20261219`
  - Blocker: `SOURCE_PROVENANCE_NOT_CERTIFIED`, `NBA_HISTORICAL_RAW_PREIMAGES_MISSING`, `NBA_TRAINING_ATTESTATION_RECEIPTS_MISSING`
- **`DATA_CROSS_SPORT_AND_PROP_PROVENANCE_ACCEPTED`** - `IN_PROGRESS`
  - Requirement: Official inputs, provenance and settlement are accepted for the remaining declared sports and exact prop routes.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.cross_sport_and_prop_provenance_accepted` (condition_met=false)
  - PR/SHA: #3253 open, draft=true, head `645b7eaf6f35d8c67db3b0206137176b69b4c196`; #3258 open, draft=true, head `20b9f1446c1641e8977784f2d0038dd02d4f03c8`; #3262 open, draft=false, head `f698471101e101ea236afff828e1abbd1a57bca4`; #3265 open, draft=false, head `311f381932a52939261483e86a0a81d582e1e2a6`
  - Evidence: `frozen_scorecard_20261219`, `owner_status_report_20261219`
  - Blocker: `CURRENT_DATA_AND_SETTLEMENT_NOT_CERTIFIED`, `CROSS_SPORT_PROVENANCE_AND_SETTLEMENT_NOT_ACCEPTED`

### `SPECIALISTS` - Fitted artifacts and valid calibration

- **Owner:** `MODEL_EXCELLENCE`
- **Completion:** `50.0%` (2/4 gates verified)
- **Status:** `IN_PROGRESS`
- **Acceptance evidence:** `render_health_20261219`
- **Blockers:** `NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED`, `NBA_EXACT_TRAINING_DATA_INTEGRATION_PENDING`, `NBA_FITTED_MODEL_RESTORATION_NOT_ACCEPTED`, `REMAINING_SPORT_SPECIALISTS_NOT_CERTIFIED`, `SHARED_FRAMEWORK_IS_NOT_FITTED_MODEL_CERTIFICATION`, `THREE_SPORT_BRIDGES_NOT_REGISTERED`
- **PR/SHA references:** #3200 open `fe5c63f2fe9c03d8c478b211eba0f035d3bc42fd`; #3234 open `57f7f14bed2e66cb7c84d9729bf87ff02f32e001`; #3253 open `645b7eaf6f35d8c67db3b0206137176b69b4c196`; #3257 open `708d119aaee58bad93a6be9e8c8c88280c51b194`; #3258 open `20b9f1446c1641e8977784f2d0038dd02d4f03c8`; #3261 open `c104b7e5be5df7453138a4e9f9600211f0c7cf16`

- **`SPECIALISTS_MLB_READY`** - `VERIFIED`
  - Requirement: The MLB controlling specialist is operationally ready and certified.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.mlb_specialist_ready` (condition_met=true)
  - PR/SHA: `deploy:render-backend-20261219` deployed `9f05417d996e5a476933dd771c5680e2d6b4aa24` (source #3259)
  - Evidence: `render_health_20261219`
  - Blocker: none
- **`SPECIALISTS_NFL_ARTIFACT_AND_CALIBRATOR_PROVEN`** - `VERIFIED`
  - Requirement: The NFL fitted artifact NFL_EVENT_LOGREG_PLATT_V1_5d603a873fbb and Platt calibrator NFL_PLATT_TIME_SPLIT_V1_5d603a873fbb are proven by the runtime with 285 calibration observations.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.nfl_artifact_and_calibrator_proven` (condition_met=true)
  - PR/SHA: `deploy:render-backend-20261219` deployed `9f05417d996e5a476933dd771c5680e2d6b4aa24` (source #3259)
  - Evidence: `render_health_20261219`
  - Blocker: none
- **`SPECIALISTS_NBA_CERTIFIED_ARTIFACT_AND_CALIBRATOR`** - `IN_PROGRESS`
  - Requirement: The NBA fitted candidate has exact training-data integration, a certified artifact and a validated calibrator.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.nba_certified_artifact_and_calibrator` (condition_met=false)
  - PR/SHA: #3200 open, draft=true, head `fe5c63f2fe9c03d8c478b211eba0f035d3bc42fd`; #3261 open, draft=true, head `c104b7e5be5df7453138a4e9f9600211f0c7cf16`; #3258 open, draft=true, head `20b9f1446c1641e8977784f2d0038dd02d4f03c8`
  - Evidence: `owner_status_report_20261219`, `nba_w3std_provenance_doc_20261217`
  - Blocker: `NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED`, `NBA_EXACT_TRAINING_DATA_INTEGRATION_PENDING`, `NBA_FITTED_MODEL_RESTORATION_NOT_ACCEPTED`
- **`SPECIALISTS_REMAINING_SPORTS_CERTIFIED`** - `IN_PROGRESS`
  - Requirement: WNBA, NCAAF, NCAAB, NHL, Soccer, Tennis and MMA have certified fitted artifacts and valid calibrators, and PGA, Boxing and Cricket have registered bridges.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.remaining_sports_certified` (condition_met=false)
  - PR/SHA: #3253 open, draft=true, head `645b7eaf6f35d8c67db3b0206137176b69b4c196`; #3258 open, draft=true, head `20b9f1446c1641e8977784f2d0038dd02d4f03c8`; #3234 open, draft=false, head `57f7f14bed2e66cb7c84d9729bf87ff02f32e001`; #3257 open, draft=true, head `708d119aaee58bad93a6be9e8c8c88280c51b194`
  - Evidence: `render_health_20261219`, `owner_status_report_20261219`
  - Blocker: `REMAINING_SPORT_SPECIALISTS_NOT_CERTIFIED`, `THREE_SPORT_BRIDGES_NOT_REGISTERED`, `SHARED_FRAMEWORK_IS_NOT_FITTED_MODEL_CERTIFICATION`

### `SCORING` - Authentic end-to-end scoring receipts

- **Owner:** `ENGINEERING`
- **Completion:** `0.0%` (0/3 gates verified)
- **Status:** `IN_PROGRESS`
- **Blockers:** `AUTHENTIC_END_TO_END_SCORING_RECEIPT_NOT_PROVEN`, `EXACT_LINE_SCORING_NOT_ACCEPTED`, `LIVE_AUTHORIZED_SCORING_NOT_EXECUTED`, `OFFICIAL_SETTLEMENT_SOURCE_NOT_ACCEPTED`, `PRODUCTION_IMMUTABLE_PROP_RECEIPT_NOT_PROVEN`, `PROP_RECEIPT_PERSISTENCE_REPAIR_NOT_DEPLOYED`
- **PR/SHA references:** #3200 open `fe5c63f2fe9c03d8c478b211eba0f035d3bc42fd`; #3257 open `708d119aaee58bad93a6be9e8c8c88280c51b194`; #3260 open `2b72880563371efd0222088d66f3be107fd1b52d`; #3262 open `f698471101e101ea236afff828e1abbd1a57bca4`

- **`SCORING_TEAM_EVENT_RECEIPT_VERIFIED`** - `IN_PROGRESS`
  - Requirement: A current pregame event traverses the fitted scorer, calibration, terminal reducer and immutable receipt.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.team_event_scoring_receipt_verified` (condition_met=false)
  - PR/SHA: #3200 open, draft=true, head `fe5c63f2fe9c03d8c478b211eba0f035d3bc42fd`
  - Evidence: `owner_status_report_20261219`, `frozen_scorecard_20261219`
  - Blocker: `AUTHENTIC_END_TO_END_SCORING_RECEIPT_NOT_PROVEN`, `LIVE_AUTHORIZED_SCORING_NOT_EXECUTED`
- **`SCORING_PLAYER_PROP_IMMUTABLE_RECEIPT_VERIFIED`** - `IN_PROGRESS`
  - Requirement: The latest pregame prop snapshot is scored and an immutable prediction receipt is retrieved.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.player_prop_immutable_receipt_verified` (condition_met=false)
  - PR/SHA: #3260 open, draft=false, head `2b72880563371efd0222088d66f3be107fd1b52d`; #3257 open, draft=true, head `708d119aaee58bad93a6be9e8c8c88280c51b194`; #3262 open, draft=false, head `f698471101e101ea236afff828e1abbd1a57bca4`
  - Evidence: `owner_status_report_20261219`, `github_snapshot_20261219`
  - Blocker: `PRODUCTION_IMMUTABLE_PROP_RECEIPT_NOT_PROVEN`, `PROP_RECEIPT_PERSISTENCE_REPAIR_NOT_DEPLOYED`
- **`SCORING_EXACT_LINE_AND_OFFICIAL_SETTLEMENT_ACCEPTED`** - `IN_PROGRESS`
  - Requirement: Exact-line scoring and official settlement-source acceptance are proven for the restored prop routes.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.exact_line_and_official_settlement_accepted` (condition_met=false)
  - PR/SHA: #3262 open, draft=false, head `f698471101e101ea236afff828e1abbd1a57bca4`; #3257 open, draft=true, head `708d119aaee58bad93a6be9e8c8c88280c51b194`
  - Evidence: `owner_status_report_20261219`
  - Blocker: `EXACT_LINE_SCORING_NOT_ACCEPTED`, `OFFICIAL_SETTLEMENT_SOURCE_NOT_ACCEPTED`

### `CERTIFICATION` - Independent replay, holdout and calibration acceptance

- **Owner:** `INDEPENDENT_QA`
- **Completion:** `33.3%` (1/3 gates verified)
- **Status:** `IN_PROGRESS`
- **Acceptance evidence:** `frozen_scorecard_20261219`, `render_health_20261219`
- **Blockers:** `NBA_CERTIFICATION_AND_AUTHENTIC_PRODUCTION_SCORING_PENDING`, `NBA_INDEPENDENT_HOLDOUT_VALIDATION_NOT_ACCEPTED`, `SIX_SPORT_INDEPENDENT_CERTIFICATION_NOT_ACCEPTED`, `SPORT_SPECIFIC_REPLAY_AND_RECEIPTS_MISSING`
- **PR/SHA references:** #3200 open `fe5c63f2fe9c03d8c478b211eba0f035d3bc42fd`; #3234 open `57f7f14bed2e66cb7c84d9729bf87ff02f32e001`; #3253 open `645b7eaf6f35d8c67db3b0206137176b69b4c196`; #3258 open `20b9f1446c1641e8977784f2d0038dd02d4f03c8`; #3261 open `c104b7e5be5df7453138a4e9f9600211f0c7cf16`

- **`CERTIFICATION_MLB_BASELINE_ACCEPTED`** - `VERIFIED`
  - Requirement: The existing certified MLB chain remains independently accepted.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.mlb_baseline_certification_accepted` (condition_met=true)
  - PR/SHA: `deploy:render-backend-20261219` deployed `9f05417d996e5a476933dd771c5680e2d6b4aa24` (source #3259)
  - Evidence: `render_health_20261219`, `frozen_scorecard_20261219`
  - Blocker: none
- **`CERTIFICATION_NBA_INDEPENDENT_ACCEPTED`** - `IN_PROGRESS`
  - Requirement: NBA chronological holdout, Brier score, calibration bias and lower-bound reliability are independently accepted.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.nba_independent_certification_accepted` (condition_met=false)
  - PR/SHA: #3200 open, draft=true, head `fe5c63f2fe9c03d8c478b211eba0f035d3bc42fd`; #3261 open, draft=true, head `c104b7e5be5df7453138a4e9f9600211f0c7cf16`
  - Evidence: `owner_status_report_20261219`
  - Blocker: `NBA_INDEPENDENT_HOLDOUT_VALIDATION_NOT_ACCEPTED`, `NBA_CERTIFICATION_AND_AUTHENTIC_PRODUCTION_SCORING_PENDING`
- **`CERTIFICATION_SIX_SPORT_INDEPENDENT_ACCEPTED`** - `IN_PROGRESS`
  - Requirement: The six-sport framework passes exact-head review, replay, counterexamples and certification, and each sport has its own fitted artifact, replay and production receipts.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.six_sport_independent_certification_accepted` (condition_met=false)
  - PR/SHA: #3253 open, draft=true, head `645b7eaf6f35d8c67db3b0206137176b69b4c196`; #3258 open, draft=true, head `20b9f1446c1641e8977784f2d0038dd02d4f03c8`; #3234 open, draft=false, head `57f7f14bed2e66cb7c84d9729bf87ff02f32e001`
  - Evidence: `owner_status_report_20261219`, `frozen_scorecard_20261219`
  - Blocker: `SIX_SPORT_INDEPENDENT_CERTIFICATION_NOT_ACCEPTED`, `SPORT_SPECIFIC_REPLAY_AND_RECEIPTS_MISSING`

### `PUBLICATION` - Valid lower bounds and terminal eligibility

- **Owner:** `RELEASE_VERIFICATION`
- **Completion:** `0.0%` (0/2 gates verified)
- **Status:** `IN_PROGRESS`
- **Blockers:** `PROP_PUBLICATION_NOT_RESTORED`, `VALID_LOWER_BOUNDS_NOT_CERTIFIED`, `ZERO_INDEPENDENTLY_VERIFIED_PRODUCTION_ROUTES`, `ZERO_PRODUCTION_REGISTERED_PROP_ROUTES`
- **PR/SHA references:** #3254 open `9fcf689f4b69de232c0671e3162e526d6814d9bf`; #3255 open `f64815244ac24513c7f2a56e86679abc382c6d0b`; #3257 open `708d119aaee58bad93a6be9e8c8c88280c51b194`; #3258 open `20b9f1446c1641e8977784f2d0038dd02d4f03c8`; #3260 open `2b72880563371efd0222088d66f3be107fd1b52d`; #3262 open `f698471101e101ea236afff828e1abbd1a57bca4`

- **`PUBLICATION_LOWER_BOUNDS_AND_TERMINAL_ELIGIBILITY`** - `IN_PROGRESS`
  - Requirement: Publishable specialists produce valid calibrated lower bounds and terminal eligibility.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.lower_bounds_and_terminal_eligibility_verified` (condition_met=false)
  - PR/SHA: #3258 open, draft=true, head `20b9f1446c1641e8977784f2d0038dd02d4f03c8`; #3260 open, draft=false, head `2b72880563371efd0222088d66f3be107fd1b52d`; #3262 open, draft=false, head `f698471101e101ea236afff828e1abbd1a57bca4`
  - Evidence: `frozen_scorecard_20261219`, `render_governance_20261219`, `owner_status_report_20261219`
  - Blocker: `VALID_LOWER_BOUNDS_NOT_CERTIFIED`, `ZERO_INDEPENDENTLY_VERIFIED_PRODUCTION_ROUTES`
- **`PUBLICATION_PLAYER_PROP_OUTPUT_RESTORED`** - `IN_PROGRESS`
  - Requirement: Player-prop output is publishable and rank-eligible across the governed route set.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.player_prop_publication_restored` (condition_met=false)
  - PR/SHA: #3254 open, draft=false, head `9fcf689f4b69de232c0671e3162e526d6814d9bf`; #3255 open, draft=false, head `f64815244ac24513c7f2a56e86679abc382c6d0b`; #3257 open, draft=true, head `708d119aaee58bad93a6be9e8c8c88280c51b194`; #3260 open, draft=false, head `2b72880563371efd0222088d66f3be107fd1b52d`; #3262 open, draft=false, head `f698471101e101ea236afff828e1abbd1a57bca4`
  - Evidence: `frozen_scorecard_20261219`, `render_governance_20261219`, `owner_status_report_20261219`
  - Blocker: `PROP_PUBLICATION_NOT_RESTORED`, `ZERO_PRODUCTION_REGISTERED_PROP_ROUTES`

### `GPT_INTEGRATION` - Actual user-facing scoring and receipt retrieval

- **Owner:** `PLATFORM_INTEGRATION`
- **Completion:** `0.0%` (0/3 gates verified)
- **Status:** `IN_PROGRESS`
- **Blockers:** `AUTHENTICATED_GPT_SCORING_NOT_VERIFIED`, `IMMUTABLE_RECEIPT_RETRIEVAL_NOT_PROVEN`, `MCP_CANDIDATE_LIVENESS_OWNER_REPORTED_ONLY_NOT_INDEPENDENTLY_VERIFIED`, `MCP_CANDIDATE_REVISION_BEHIND_PRODUCTION`
- **PR/SHA references:** #3245 merged `f50f0b455a4e3786d04afd10cc485fd296dea481`

- **`GPT_MCP_CANDIDATE_SERVICE_LIVE`** - `IN_PROGRESS`
  - Requirement: The Render candidate MCP service is live on its recorded revision.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.mcp_candidate_service_live` (condition_met=true)
  - PR/SHA: `deploy:mcp-candidate-20261219` deployed `f50f0b455a4e3786d04afd10cc485fd296dea481` (source #3245); #3245 merged, head `f5ed58b705d9b99b54298800255b876860ba1e9f`, merge `f50f0b455a4e3786d04afd10cc485fd296dea481`
  - Evidence: `owner_status_report_20261219`
  - Blocker: `MCP_CANDIDATE_LIVENESS_OWNER_REPORTED_ONLY_NOT_INDEPENDENTLY_VERIFIED`
- **`GPT_REVISION_PARITY_WITH_PRODUCTION`** - `BLOCKED`
  - Requirement: The MCP service runs the same revision as the production backend.
  - Derived status: `SHA_MATCH` from `mcp_candidate.deployed_sha == render_health.deployed_sha` (condition_met=false)
  - PR/SHA: `deploy:mcp-candidate-20261219` deployed `f50f0b455a4e3786d04afd10cc485fd296dea481` (source #3245); `deploy:render-backend-20261219` deployed `9f05417d996e5a476933dd771c5680e2d6b4aa24` (source #3259)
  - Evidence: `owner_status_report_20261219`, `render_health_20261219`
  - Blocker: `MCP_CANDIDATE_REVISION_BEHIND_PRODUCTION`
- **`GPT_AUTHENTICATED_SCORING_AND_RECEIPT_RETRIEVAL`** - `BLOCKED`
  - Requirement: OAuth or owner-only access, actual scoring invocation and immutable receipt retrieval work end to end for a real user request.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.authenticated_gpt_scoring_and_receipt_retrieval` (condition_met=false)
  - PR/SHA: #3245 merged, head `f5ed58b705d9b99b54298800255b876860ba1e9f`, merge `f50f0b455a4e3786d04afd10cc485fd296dea481`
  - Evidence: `owner_status_report_20261219`
  - Blocker: `AUTHENTICATED_GPT_SCORING_NOT_VERIFIED`, `IMMUTABLE_RECEIPT_RETRIEVAL_NOT_PROVEN`

### `RELIABILITY` - Verified unattended execution and recovery

- **Owner:** `ENGINEERING`
- **Completion:** `80.0%` (4/5 gates verified)
- **Status:** `IN_PROGRESS`
- **Acceptance evidence:** `github_snapshot_20261219`, `owner_status_report_20261219`, `render_health_20261219`
- **Blockers:** `UNATTENDED_EXECUTION_AND_RECOVERY_NOT_INDEPENDENTLY_VERIFIED`
- **PR/SHA references:** #3250 merged `35099fa8f1f397dddac98d2d2074e35272d6317b`; #3251 merged `ddf5b9c69a2f10b99c64a8094440bd689b2253f6`; #3252 merged `b9f97e446846796338dacbdce8071179ce1e7d11`; #3259 merged `9f05417d996e5a476933dd771c5680e2d6b4aa24`

- **`RELIABILITY_CROSS_SPORT_PUBLICATION_GUARD_REPAIRED`** - `VERIFIED`
  - Requirement: The cross-sport publication guard repair is merged.
  - Derived status: `MERGED_WORK` from `work[pr:3250].state` (condition_met=true)
  - PR/SHA: #3250 merged, head `9878f77a6d393e721c317d9581160eaf559f4d67`, merge `35099fa8f1f397dddac98d2d2074e35272d6317b`
  - Evidence: `github_snapshot_20261219`, `owner_status_report_20261219`
  - Blocker: none
- **`RELIABILITY_PROVIDER_ADMISSION_AND_QUOTA_REPAIRED`** - `VERIFIED`
  - Requirement: The provider admission and quota accounting repair is merged.
  - Derived status: `MERGED_WORK` from `work[pr:3251].state` (condition_met=true)
  - PR/SHA: #3251 merged, head `43c213a7c532435f6aa171000b3677875fabc997`, merge `ddf5b9c69a2f10b99c64a8094440bd689b2253f6`
  - Evidence: `github_snapshot_20261219`, `owner_status_report_20261219`
  - Blocker: none
- **`RELIABILITY_TRIAGE_OUTPUT_REPAIRED`** - `VERIFIED`
  - Requirement: The engineering worker triage-output repair is merged.
  - Derived status: `MERGED_WORK` from `work[pr:3252].state` (condition_met=true)
  - PR/SHA: #3252 merged, head `80d9b9a34eb5d5b7328f1120374a79fa8d884b41`, merge `b9f97e446846796338dacbdce8071179ce1e7d11`
  - Evidence: `github_snapshot_20261219`, `owner_status_report_20261219`
  - Blocker: none
- **`RELIABILITY_SECONDARY_PROVIDER_EVIDENCE_AND_24X7_RECONCILED`** - `VERIFIED`
  - Requirement: Exact-run secondary provider evidence and 24x7 reconciliation are deployed on the production revision.
  - Derived status: `DEPLOYED_REVISION` from `work[deploy:render-backend-20261219].deployed_sha` (condition_met=true)
  - PR/SHA: #3259 merged, head `e92f63818ab760d974a940c412c9ec32f84207de`, merge `9f05417d996e5a476933dd771c5680e2d6b4aa24`; `deploy:render-backend-20261219` deployed `9f05417d996e5a476933dd771c5680e2d6b4aa24` (source #3259)
  - Evidence: `github_snapshot_20261219`, `render_health_20261219`, `owner_status_report_20261219`
  - Blocker: none
- **`RELIABILITY_UNATTENDED_EXECUTION_AND_RECOVERY_VERIFIED`** - `BLOCKED`
  - Requirement: Unattended execution and recovery are independently verified in production.
  - Derived status: `OBSERVATION_TRUE` from `acceptance_facts.unattended_execution_and_recovery_verified` (condition_met=false)
  - PR/SHA: none
  - Evidence: `owner_status_report_20261219`
  - Blocker: `UNATTENDED_EXECUTION_AND_RECOVERY_NOT_INDEPENDENTLY_VERIFIED`

## Overall blockers

- `AUTHENTICATED_GPT_SCORING_NOT_VERIFIED`
- `AUTHENTIC_END_TO_END_SCORING_RECEIPT_NOT_PROVEN`
- `CROSS_SPORT_PROVENANCE_AND_SETTLEMENT_NOT_ACCEPTED`
- `CURRENT_DATA_AND_SETTLEMENT_NOT_CERTIFIED`
- `EXACT_LINE_SCORING_NOT_ACCEPTED`
- `FROZEN_SCORECARD_PRODUCTION_COVERAGE_INCOMPLETE`
- `IMMUTABLE_RECEIPT_RETRIEVAL_NOT_PROVEN`
- `LIVE_AUTHORIZED_SCORING_NOT_EXECUTED`
- `MCP_CANDIDATE_LIVENESS_OWNER_REPORTED_ONLY_NOT_INDEPENDENTLY_VERIFIED`
- `MCP_CANDIDATE_REVISION_BEHIND_PRODUCTION`
- `NBA_CERTIFICATION_AND_AUTHENTIC_PRODUCTION_SCORING_PENDING`
- `NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED`
- `NBA_EXACT_TRAINING_DATA_INTEGRATION_PENDING`
- `NBA_FITTED_MODEL_RESTORATION_NOT_ACCEPTED`
- `NBA_HISTORICAL_RAW_PREIMAGES_MISSING`
- `NBA_INDEPENDENT_HOLDOUT_VALIDATION_NOT_ACCEPTED`
- `NBA_TRAINING_ATTESTATION_RECEIPTS_MISSING`
- `OFFICIAL_SETTLEMENT_SOURCE_NOT_ACCEPTED`
- `PRODUCTION_IMMUTABLE_PROP_RECEIPT_NOT_PROVEN`
- `PRODUCTION_PUBLICATION_READBACK_INCOMPLETE`
- `PROP_PUBLICATION_NOT_RESTORED`
- `PROP_RECEIPT_PERSISTENCE_REPAIR_NOT_DEPLOYED`
- `REMAINING_SPORT_SPECIALISTS_NOT_CERTIFIED`
- `SHARED_FRAMEWORK_IS_NOT_FITTED_MODEL_CERTIFICATION`
- `SIX_SPORT_INDEPENDENT_CERTIFICATION_NOT_ACCEPTED`
- `SOURCE_PROVENANCE_NOT_CERTIFIED`
- `SPORT_SPECIFIC_REPLAY_AND_RECEIPTS_MISSING`
- `THREE_SPORT_BRIDGES_NOT_REGISTERED`
- `UNATTENDED_EXECUTION_AND_RECOVERY_NOT_INDEPENDENTLY_VERIFIED`
- `UNCOVERED_TARGET_SCOPE`
- `UNVERIFIED_PRODUCTION_ROUTES`
- `UNVERIFIED_RESTORATION_GATES`
- `VALID_LOWER_BOUNDS_NOT_CERTIFIED`
- `WORKER_LIVENESS_OWNER_REPORTED_ONLY_NOT_INDEPENDENTLY_VERIFIED`
- `ZERO_INDEPENDENTLY_VERIFIED_PRODUCTION_ROUTES`
- `ZERO_PRODUCTION_REGISTERED_PROP_ROUTES`

## Work item register

| Ref | Kind | Owner | State | SHA | Notes |
| --- | --- | --- | --- | --- | --- |
| `deploy:mcp-candidate-20261219` | deployment | `PLATFORM_INTEGRATION` | deployed | `f50f0b455a4e3786d04afd10cc485fd296dea481` | source #3245; evidence `owner_status_report_20261219` |
| `deploy:render-backend-20261219` | deployment | `RELEASE_VERIFICATION` | deployed | `9f05417d996e5a476933dd771c5680e2d6b4aa24` | source #3259; evidence `render_health_20261219` |
| `pr:3200` | pull_request | `gregoryharper84-ship-it` | open, draft=true | head `fe5c63f2fe9c03d8c478b211eba0f035d3bc42fd` | NBA W3STD candidate binding, windowed corpus reader and fail-closed provenance gate. |
| `pr:3234` | pull_request | `gregoryharper84-ship-it` | open, draft=false | head `57f7f14bed2e66cb7c84d9729bf87ff02f32e001` | NHL Action assembler wiring and candidate preference. |
| `pr:3245` | pull_request | `gregoryharper84-ship-it` | merged, draft=false | head `f5ed58b705d9b99b54298800255b876860ba1e9f`, merge `f50f0b455a4e3786d04afd10cc485fd296dea481` | Scoped owner-only MCP scoring surface, Stage 3 boundary and SQL candidate. |
| `pr:3250` | pull_request | `wow-engineering[bot]` | merged, draft=false | head `9878f77a6d393e721c317d9581160eaf559f4d67`, merge `35099fa8f1f397dddac98d2d2074e35272d6317b` | Cross-sport publication guard repair. |
| `pr:3251` | pull_request | `gregoryharper84-ship-it` | merged, draft=false | head `43c213a7c532435f6aa171000b3677875fabc997`, merge `ddf5b9c69a2f10b99c64a8094440bd689b2253f6` | Provider admission and quota accounting repair. |
| `pr:3252` | pull_request | `gregoryharper84-ship-it` | merged, draft=false | head `80d9b9a34eb5d5b7328f1120374a79fa8d884b41`, merge `b9f97e446846796338dacbdce8071179ce1e7d11` | Engineering worker triage-output repair. |
| `pr:3253` | pull_request | `gregoryharper84-ship-it` | open, draft=true | head `645b7eaf6f35d8c67db3b0206137176b69b4c196` | Common specialist restoration framework and six sport adapters; NFL parity tests are not proof that six sports are restored. |
| `pr:3254` | pull_request | `gregoryharper84-ship-it` | open, draft=false | head `9fcf689f4b69de232c0671e3162e526d6814d9bf` | Inventory of 93 declared prop routes across 13 sports; zero production-registered routes in the inventory. |
| `pr:3255` | pull_request | `gregoryharper84-ship-it` | open, draft=false | head `f64815244ac24513c7f2a56e86679abc382c6d0b` | Report the 93 declared prop routes instead of the 17 top-level manifest fields; stacked on PR #3254. |
| `pr:3257` | pull_request | `gregoryharper84-ship-it` | open, draft=true | head `708d119aaee58bad93a6be9e8c8c88280c51b194` | WNBA official web hydration fallback and MLB 1IP prediction persistence receipts. |
| `pr:3258` | pull_request | `gregoryharper84-ship-it` | open, draft=true | head `20b9f1446c1641e8977784f2d0038dd02d4f03c8` | Class C calibration, clock, lower-bound and replay repairs for six sports; no promotion or certification claim. |
| `pr:3259` | pull_request | `gregoryharper84-ship-it` | merged, draft=false | head `e92f63818ab760d974a940c412c9ec32f84207de`, merge `9f05417d996e5a476933dd771c5680e2d6b4aa24` | Exact-run secondary provider evidence and 24x7 provider reconciliation; latest worker deployment. |
| `pr:3260` | pull_request | `gregoryharper84-ship-it` | open, draft=false | head `2b72880563371efd0222088d66f3be107fd1b52d` | Select the latest unique pregame prop snapshot so immutable receipts can persist; open, not deployed. |
| `pr:3261` | pull_request | `gregoryharper84-ship-it` | open, draft=true | head `c104b7e5be5df7453138a4e9f9600211f0c7cf16` | NBA historical W3STD source manifest and archive backfill proposal; migration, bucket upload and archive receipt are not done. |
| `pr:3262` | pull_request | `gregoryharper84-ship-it` | open, draft=false | head `f698471101e101ea236afff828e1abbd1a57bca4` | Fail-closed player-prop acceptance harness; open, not merged or deployed. |
| `pr:3265` | pull_request | `gregoryharper84-ship-it` | open, draft=false | head `311f381932a52939261483e86a0a81d582e1e2a6` | Fail-closed cross-sport evidence inventory; evidence only, no serving or publication authority. |

## Evidence sources

| Evidence | Kind | Independently verified | Reference |
| --- | --- | --- | --- |
| `render_health_20261219` | RUNTIME_HEALTH | true | GET https://wow-governed-probability-engine.onrender.com/health |
| `render_governance_20261219` | GOVERNANCE_READBACK | true | GET https://wow-governed-probability-engine.onrender.com/governance and /v17/governance-detail |
| `frozen_scorecard_20261219` | FROZEN_SCORECARD | true | python -m v17.full_restoration_scorecard on protected main 9f05417d996e5a476933dd771c5680e2d6b4aa24 |
| `github_snapshot_20261219` | GITHUB_SNAPSHOT | true | GitHub pull-request metadata plus git ls-remote origin refs/pull/<n>/head at 2026-12-19T15:37:57Z |
| `owner_status_report_20261219` | OWNER_STATUS_REPORT | false | Owner-supplied WOW V17 - Model Restoration Status, December 19, 2026 |
| `nba_w3std_provenance_doc_20261217` | REPOSITORY_DOCUMENT | false | docs/wow/evidence/NBA_W3STD_SOURCE_PROVENANCE_INVENTORY_20261217.md |

## Measurement rules

- **`milestone_weighting`:** EQUAL_WEIGHT_ACROSS_THE_EIGHT_DECLARED_MILESTONES
- **`gate_status`:** Derived from observations or an explicit evidence rule; gates cannot declare their own status.
- **`gate_credit`:** Only a VERIFIED gate earns completion credit. IN_PROGRESS and BLOCKED gates earn zero.
- **`independent_evidence_rule`:** A VERIFIED gate requires at least one independently verified evidence source and only merged or deployed work item references. Owner-reported facts alone cannot earn verified credit.
- **`engineering_work_credit`:** An open, draft or merged PR never earns verified-gate credit. Merged and deployed repairs count only for the exact repair gate they evidence.
- **`blocker_rule`:** Every non-VERIFIED gate must name at least one blocker. A VERIFIED gate must name none.
- **`restored_rule`:** 100% requires every gate to be VERIFIED, the frozen scorecard to prove 100% independently verified production coverage, and the governance readback to report probability publication enabled.
- **`scorecard_relationship`:** The equal-weight milestone-gate percentage and the frozen route-weighted scorecard are separate measurement frames. Both are shown and neither substitutes for independent production acceptance.
- **`provenance`:** Evidence is dated and frozen by ledger digest. It is not a substitute for independent production acceptance or model certification.
