# WOW V17 Canonical Failure-Code Registry

This file is the repository source of truth for governed typed failure/status codes introduced or relied on by the V17 full-board stabilization work. New typed failure codes must be registered in the same change that introduces them.

`can_execute=false` remains invariant. Market/evidence failures never imply a sporting-model capability failure.

Historical/retired QA finding: `QA_TRUST_ROOT_OWNER_AUTHORED` remains preserved in pre-V3 receipts, but is no longer emitted by V3 QA. It is intentionally excluded from the active emitted-code equality table below.

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:ccbca8adf06a73cf62fa8e7d36d0f2cb1e256a02ddcaef152e5d2822fa78dee9 -->

<!-- coderabbit-ai-generated:v1 -->
<!-- coderabbit-ai-generated-section:v1:da02db52c5cd11cd3bd00224d82c11f5aebaa6cc445a4a7e54a61abc0af27e72 -->
<!-- coderabbit-ai-generated:v1 -->
<!-- coderabbit-ai-generated-section:v1:cf64259410f3769b67608b7c70ae5b7109c5ae0f2302439fa87ca05602b5abde -->
<!-- /coderabbit-ai-generated:v1 -->
<!-- /coderabbit-ai-generated:v1 -->

| Code | Owning lane/stage | Meaning | Rank eligible? |
|---|---|---|---:|
| `SOURCE_CAPTURE_PAYLOAD_INVALID` | NBA/NCAAB server-clock source capture attestation | Malformed feature serialization or audit mapping; recovery class: SOURCE_SNAPSHOT_RECONCILIATION. Reject before database access; clear stale attestation identifiers and keep all authority flags false. | No |
| `TARGETED_PR_SYNC_INELIGIBLE` | Engineering keep-current targeted path | Requested PR fails identity, same-repository/main, open state, eligibility or App auto-merge guard; a draft is eligible only on the explicit owner-authorized exact-head sync-only lane and must stay a draft. Stops without further mutation. | No |
| `BRANCH_SYNC_TIMEOUT` | Engineering keep-current targeted path | Accepted asynchronous update did not produce a changed head with verified current-main ancestry within the bounded polling window. No success or automatic retry claimed. | No |
| `BRANCH_SYNC_HTTP_ERROR` | Engineering keep-current targeted path | API or transport failure with stage and actual HTTP status when available; 409/422 alone do not prove a merge conflict. | No |
| `PR_UPDATE_CONFLICT` | Engineering keep-current | Confirmed dirty mergeability on the targeted PR; preserve the PR and stop. Legacy broad-sweep classification is outside this prerequisite repair. | No |
| `SCOUT_DEPLOY_RECEIPT_NOT_LIVE` | Protected live Scout workflow after required-checks deploy controller | Automatic production Scout admission refused because the authenticated upstream deployment receipt is missing, no-deploy/pending, forged/mismatched to the exact protected-main SHA, lacks live web+worker evidence, or has failed HTTP health/readback; recovery class: DEPLOY_EVIDENCE_RECONCILIATION. Never treat a green controller workflow as deployment proof; no Scout credentialed discovery or betting authority. | No |
| `NATIVE_SWARM_INPUT_INVALID` | Optional local WOW Native Swarm Scout handoff | Explicitly requested research-only run has missing/unsafe canonical event data, invalid timestamp, or malformed candidate evidence. Recovery class: RESEARCH_INPUT_CONTRACT_REPAIR; do not infer source rights, model capability, qualification, or execution. The existing Scout research path continues without a Swarm receipt. | No |
| `NATIVE_SWARM_LOCAL_RUNTIME_FAILED` | Optional local WOW Native Swarm Scout handoff | In-process local worker failed or returned a malformed/authority-claiming receipt, including prohibited provider/network/database/score assertions. Recovery class: LOCAL_RUNTIME_CONTRACT_REPAIR; fail closed and expose only bounded metadata, never secrets or source payloads. Not MODEL_UNAVAILABLE. | No |
| `NFL_INDEPENDENT_SPECIALIST_CERTIFICATION_UNPROVEN` | NFL fitted terminal reducer / independent specialist certification | CERTIFICATION_AUTHORITY_MISSING: absent, stale, mismatched or non-independently validated immutable specialist certificate; requires governed signed receipt plus exact model/calibrator evidence, never a probability or market fallback. Recovery: independent evidence/certification and new pregame replay | No |
| `NFLVERSE_PLAYER_GAME_STAT_DUPLICATE` | NFL independent nflverse player-stat historical outcome normalization (`nflverse_historical_adapter.py`) | Two source rows produce the same `(official game ID claimed, GSIS player ID, statistic)` settled outcome, whether identical, conflicting in value, or contradictory in team. Reject the entire normalization batch rather than silently overweight fitted labels. **Recovery class:** SOURCE_SNAPSHOT_RECONCILIATION; reconcile original player_stats snapshot and canonical schedule/identity, then replay the unchanged input. This is historical source quality, not permission to synthesize a fitted probability. | No |
| `NFL_EXACT_VERSION_EVIDENCE_CONSISTENT` | NFL independent read-only exact-version forward evidence observer | Validated 100+ exact-version model/artifact/grade rows have arithmetic and chronology consistent with the supplied health receipt. Informational evidence only: independent certification, publication, and production Action remain unproven. **Recovery class:** EVIDENCE_REPLAY_REPAIR; observer never certifies, ranks or publishes. | No |
| `NFL_EXACT_VERSION_COHORT_MISMATCH` | NFL independent read-only exact-version forward evidence observer | A verified-grade row has a different expected model version, model artifact ID, or artifact checksum. Recovery: obtain immutable exact-artifact verified rows; do not borrow another champion's health. **Recovery class:** EVIDENCE_REPLAY_REPAIR; observer never certifies, ranks or publishes. | No |
| `NFL_FORWARD_EVIDENCE_INSUFFICIENT` | NFL independent read-only exact-version forward evidence observer | Fewer than the existing 100 required verified grades, or fewer than the declared minimum. Recovery: acquire genuine additional settled prospective grades. **Recovery class:** EVIDENCE_REPLAY_REPAIR; observer never certifies, ranks or publishes. | No |
| `NFL_FORWARD_HEALTH_NOT_PASS` | NFL independent read-only exact-version forward evidence observer | The read-only calibration health snapshot is unavailable, nonpassing, or has nonempty blockers. Recovery: independently reproduce and diagnose the genuine cohort; do not retune thresholds. **Recovery class:** EVIDENCE_REPLAY_REPAIR; observer never certifies, ranks or publishes. | No |
| `NFL_FORWARD_HEALTH_COHORT_MISMATCH` | NFL independent read-only exact-version forward evidence observer | The health receipt count or minimum does not match the verified exact-version cohort. Recovery: run the health producer on the exact version and reconcile snapshots. **Recovery class:** EVIDENCE_REPLAY_REPAIR; observer never certifies, ranks or publishes. | No |
| `NFL_FORWARD_GRADE_INVALID` | NFL independent read-only exact-version forward evidence observer | Missing model identity, malformed/out-of-range probability, invalid bound, outcome, schema, or can_execute claim. Recovery: repair the immutable source evidence or responsible producer. **Recovery class:** EVIDENCE_REPLAY_REPAIR; observer never certifies, ranks or publishes. | No |
| `NFL_FORWARD_GRADE_IDENTITY_INVALID` | NFL independent read-only exact-version forward evidence observer | Missing/duplicate event or prediction ID or conflicting source-game identity. Recovery: independently resolve canonical event/prediction lineage. **Recovery class:** EVIDENCE_REPLAY_REPAIR; observer never certifies, ranks or publishes. | No |
| `NFL_FORWARD_CHRONOLOGY_INVALID` | NFL independent read-only exact-version forward evidence observer | A prediction was created at/after kickoff or one of its timestamps is not attested timezone-aware UTC. Recovery: acquire valid original pregame evidence. **Recovery class:** EVIDENCE_REPLAY_REPAIR; observer never certifies, ranks or publishes. | No |
| `NFL_FORWARD_GRADE_ARITHMETIC_MISMATCH` | NFL independent read-only exact-version forward evidence observer | Stored Brier/log-loss differs from independent replay on the same probability/outcome. Recovery: audit source grade and clipping contract before considering health. **Recovery class:** EVIDENCE_REPLAY_REPAIR; observer never certifies, ranks or publishes. | No |
| `NFL_FORWARD_METRIC_REPLAY_MISMATCH` | NFL independent read-only exact-version forward evidence observer | Recomputed exact-version Brier, log loss, ten-bin ECE, bias, or lower-bound reliability differs from supplied global health. Recovery: correct cohort scope/health producer and re-review without bypass. **Recovery class:** EVIDENCE_REPLAY_REPAIR; observer never certifies, ranks or publishes. | No |
| `RESEARCH_PAYOUT_TARGET_INVALID` | V17 slip research preflight | Requested gross payout target is not exactly one of the supported 2x, 3x or 5x research targets; no odds multiplication or payout inference. | No |
| `RESEARCH_PAYOUT_TARGET_UNVERIFIED` | V17 slip research preflight | Requested payout target has no supported exact whole-lineup platform receipt or the receipt does not bind to every exact leg; research HOLD only. | No |
| `RESEARCH_PAYOUT_TARGET_NOT_MET` | V17 slip research preflight | Authenticated-shape exact-lineup quoted gross payout is below the requested target; research HOLD only. | No |
| `NFL_OPPORTUNITY_DOWNSIDE_CONTEXT_MISSING` | NFL player-prop research preflight | No exact pregame QB/opportunity/downside evidence envelope is supplied for a receiving/rushing prop. Research HOLD; never infer from hit rates or narratives. | No |
| `NFL_OPPORTUNITY_DOWNSIDE_IDENTITY_OR_CHRONOLOGY_UNVERIFIED` | NFL player-prop research preflight | The supplied downside envelope does not match the exact NFL event/player/team/stat/side/line/period/settlement identity or its observation is not pregame and timezone-aware. | No |
| `NFL_OFFENSIVE_DOWNSIDE_SCENARIOS_UNVERIFIED` | NFL player-prop research preflight | Required possession, turnover, playing-time or offensive-protection scenario source evidence is missing. | No |
| `NFL_QB_CONDITIONED_RECEIVING_UNVERIFIED` | NFL player-prop research preflight | Starting-quarterback identity/availability or QB-conditioned target/catch distribution source evidence is missing. | No |
| `NFL_RECEIVING_YARD_TAIL_UNVERIFIED` | NFL player-prop research preflight | Receiving-yard candidate lacks source evidence for yards-per-catch distribution or explosive-play tail scenarios. | No |
| `NFL_RUSHING_ROLE_UNVERIFIED` | NFL player-prop research preflight | Rushing role or role source is missing, invalid, or inconsistent with the QB rushing market. | No |
| `NFL_QB_RUSHING_COMPONENTS_UNVERIFIED` | NFL player-prop research preflight | Quarterback rushing evidence lacks designed-run, scramble, pressure-to-scramble, kneel-down settlement or weather scenario sources. | No |
| `NFL_DOWNSIDE_CONTEXT_RESCENARIO_REQUIRED` | NFL player-prop research preflight | Material news was observed after the supplied downside scenario; new versioned pregame scenario evidence is required. | No |
| `D1_CANDIDATE_SOURCE_REVIEW_SELF_APPROVAL_FORBIDDEN` | D1 research candidate creation and team-state runner persistence | Model/runner-authored candidate payload attempted to assert independent source-review PASS. Persist REQUIRED/provenance-ready state and obtain governed source-rights acceptance separately; self-attested PASS is forbidden. | No |
| `SOURCE_REVIEW_REQUIRED` | D1 frozen-candidate source-rights acceptance | Technical source lineage or training-readiness evidence exists, but governed independent source-review state is not PASS. Frozen mathematical replay remains diagnostic, not a source approval. | No |
| `SOURCE_REVIEW_FAILED` | D1 frozen-candidate source-rights acceptance | Governed candidate source review explicitly failed; no certification or publication can follow from a replay receipt. | No |
| `MODEL_FACTORY_RECIPE_UNSUPPORTED` | V17 research-only model factory | Requested sport/market is not on the explicit research recipe allowlist; no cross-market or cross-sport model fallback. Recovery class: RECIPE_IMPLEMENTATION_REQUIRED. | No |
| `MODEL_FACTORY_INPUT_INVALID` | V17 research-only model factory | Research run lacks usable DB client, exact source SHA, or valid ordered season scope. Recovery class: INPUT_CONTRACT_REPAIR. | No |
| `MODEL_FACTORY_MAINTENANCE_EXCEPTION` | V17 research-only model factory | Sport-owned maintenance raised an unexpected exception; do not expose provider/credential details or claim research completion. Recovery class: DIAGNOSE_NATIVE_MAINTENANCE. | No |
| `MODEL_FACTORY_NATIVE_RESULT_INVALID` | V17 research-only model factory | Sport maintenance returned malformed or incomplete receipt structure. Recovery class: NATIVE_RECEIPT_CONTRACT_REPAIR. | No |
| `MODEL_FACTORY_NATIVE_INERTNESS_VIOLATION` | V17 research-only model factory | Any nested sport maintenance receipt claims authorization, publication, promotion or execution. Recovery class: FAIL_CLOSED_GOVERNANCE_REPAIR. | No |
| `MODEL_FACTORY_NATIVE_HOLD` | V17 research-only model factory | Sport-owned maintenance did not report successful research evidence and supplied no specific typed blocker. Recovery class: NATIVE_EVIDENCE_DIAGNOSIS. | No |
| `RESEARCH_SCREEN_FAILED` | NHL V17 research-only model factory / native research-screen preflight | A structurally valid NHL research candidate failed the sport-owned research screen; remain HOLD and preserve native diagnostics. Recovery: repair the underlying candidate/source inputs and rerun native preflight; never certify, rank or publish from the failed result. | No |
| `COLUMNAR_SCHEMA_INVALID` | Offline Parquet corpus preflight | Any frozen Parquet file omits a required point-in-time column or has unusable per-file schema. Recovery: repair/repin the original authorized source schema, not nullable cross-file union coercion; no fitting or publishing. | No |
| `COLUMNAR_MANIFEST_INVALID` | Offline Parquet corpus preflight | Manifest schema, immutable source file list, safe relative paths or explicitly false execution boundary is invalid. Recovery: correct frozen manifest; no fitting or publication. | No |
| `COLUMNAR_SOURCE_UNAVAILABLE` | Offline Parquet corpus preflight | Expected frozen source file missing, nonregular, traversing a symlink or inaccessible. Recovery: restore exact source under approved research root; no fallback corpus. | No |
| `COLUMNAR_SOURCE_HASH_MISMATCH` | Offline Parquet corpus preflight | Actual SHA-256 differs from manifest pin. Recovery: reconcile immutable source provenance, never silently repin. | No |
| `COLUMNAR_DUCKDB_UNAVAILABLE` | Offline Parquet corpus preflight | Optional research-only DuckDB dependency absent. Recovery: install only in approved research environment; never in production or lower qualification. | No |
| `COLUMNAR_SCAN_INVALID` | Offline Parquet corpus preflight | Parquet schema/query or integrity aggregate invalid; fail closed. Recovery: diagnose real DuckDB exception and corpus schema; never treat as empty or clean. | No |
| `COLUMNAR_EMPTY_CORPUS` | Offline Parquet corpus preflight | Frozen inputs have zero observations. Recovery: acquire authorized actual source records, not fabricated or market-derived observations. | No |
| `COLUMNAR_INTEGRITY_HOLD` | Offline Parquet corpus preflight | Missing/duplicate observation identity, wrong sport-season partition, invalid event time, future-available features or invalid/future quotes. Recovery: repair source lineage and pre-event timestamps; no fitting. | No |
| `GOLDEN_ACCEPTANCE_CONTRACT_TESTS_FAILED` | optional read-only golden product acceptance observer | Deterministic product-journey contract pytest step returned a non-success raw outcome. **Recovery class:** REPAIRABLE_CODE or EVIDENCE_PENDING only after reading pytest logs; record the failed outcome in the receipt/summary without falsely asserting product health or blocking protected main through this optional observer. This is not QA/Release/model certification. | No |
| `GOLDEN_ACCEPTANCE_HEALTH_READ_UNAVAILABLE` | optional golden product acceptance observer | Declared product-journey health command, JSON parse or status extraction failed. Preserve raw health-step failure and typed nonpublishable status; no substitution of a passing health state. **Recovery class:** EVIDENCE_PENDING or REPAIRABLE_CODE after source/receipt inspection. | No |
| `GOLDEN_ACCEPTANCE_CHECKOUT_SHA_UNVERIFIED` | optional golden product acceptance observer | Checked-out protected-main commit cannot be reliably resolved; recorded receipt SHA is explicit UNVERIFIED, never the workflow dispatch SHA. **Recovery class:** SOURCE_IDENTITY_UNVERIFIED; repair checkout/provenance before accepting this receipt. | No |
| `GOLDEN_ACCEPTANCE_BACKEND_LIVENESS_UNAVAILABLE` | optional golden product acceptance observer | GET /health/live did not complete with both successful curl exit and HTTP 200; health is not product acceptance. **Recovery class:** EVIDENCE_PENDING; investigate service/request logs, no automatic model failure inference. | No |
| `KALSHI_WEATHER_WAKE_PROBE_FAILED` | optional read-only Kalshi weather shadow wake observer | Isolated API/DB-read/collector-readiness probe could not prove prerequisites before bounded deadline; current error and can_execute=false must remain visible despite observer CI isolation. **Recovery class:** PROVIDER_CONFIGURATION_OR_READINESS; inspect actual readiness rather than retrying a known configuration failure. | No |
| `ACTION_ORIGIN_KEEPALIVE_UNREACHABLE` | optional read-only Action origin keepalive | HTTP liveness check failed due to curl transport failure or non-200 response, including incomplete response with 200 status. **Recovery class:** RUNTIME_HEALTH_UNVERIFIED; not proof of fitted scoring failure. | No |
| `NIGHTLY_SCAN_PRODUCTION_PROBE_UNAVAILABLE` | optional read-only nightly engineering scan | Production health/governance probe could not return usable read-only evidence; preserve typed observer result and no product PASS inference. **Recovery class:** RUNTIME_EVIDENCE_PENDING; inspect source logs and live service SHA before rechecking. | No |
| `RELEASE_WORKER_SHA_UNVERIFIED` | protected release / independent production readback | Public web health and governance report the protected-main SHA, but no fresh authenticated `wow-v17-lean-production-readback` receipt proves the LIVE worker on that same SHA. **Recovery class:** EVIDENCE_PENDING; read exact Render web/worker deployment IDs and SHAs, then independently verify; never publish PRODUCTION_VERIFIED from web-only evidence. | No |
| `INDEPENDENT_ACCEPTANCE_PENDING` | protected release / independent production readback | Web and worker are both LIVE on the exact protected-main SHA, proven by an authenticated readback receipt; the acceptance evidence could not be read, so nothing was decided. **Recovery class:** EVIDENCE_PENDING; the next run retries; never publish PRODUCTION_VERIFIED from deployment parity alone. | No |
| `OWNER_ACCEPTANCE_REQUIRED` | automatic Class A/B acceptance (`v17/release_acceptance.py`) | The merged PR is outside the automatic rule, or does not name one incident and one valid `Acceptance-Proof`; `acceptance_reasons` lists why. **Recovery class:** OWNER_OR_AUTHOR_ACTION; the PR body can be corrected, but the proof is fixed by the merged commits, so without a valid one the owner accepts. | No |
| `ACCEPTANCE_EVIDENCE_PENDING` | automatic Class A/B acceptance (`v17/release_acceptance.py`) | Independent QA, the first live observation, or enough passing production runs are not there yet. **Recovery class:** EVIDENCE_PENDING; the hourly run retries. | No |
| `ACCEPTANCE_PROOF_FAILED` | automatic Class A/B acceptance (`v17/release_acceptance.py`) | The newest production run of the named check did not print its passing receipt on the merged code. **Recovery class:** REPAIR; the incident stays open. | No |
| `PROP_LATEST_SNAPSHOT_AMBIGUOUS` | governed prop evidence latest-snapshot read | The two newest exact-identity observations have equal capture instants (including equivalent timezone offsets), or the maximum timestamp cannot be verified. Source UUID ordering is not evidence chronology. Reject any attempt to select an arbitrary clean snapshot, keep the row nonpublishable, and investigate authoritative source ordering/dedupe. **Recovery class:** SOURCE_AUTHORITY_CONFLICT, no retry without new official evidence or corrected immutable lineage. | No |
| `NFL_FORWARD_PAGINATION_INVALID` | NFL prospective forward grading and calibration health | PostgREST page reads lacked stable primary-key order or contained missing/duplicate prediction, settled-game or existing-grade identities. Fail the entire shadow-grading run before appending misleading calibration results; not a fitted-model capability error. | No |
| `WNBA_TEAM_PROVIDER_CROSSWALK_UNVERIFIED` | WNBA fitted forward-feature hydration / source identity | Official future WNBA event identity is ESPN-prefixed, but persisted settled-game history is BallDontLie, unknown-provider, or not ESPN-prefixed; no verified cross-provider mapping exists. Hold before feature assembly, never reinterpret mismatch as missing games or guess team IDs. Recovery: independently prove a one-to-one identity crosswalk or ingest matched ESPN-keyed history; research-only, no rank/publish/execute. | No |
| `NBA_CURRENT_SEASON_SETTLED_DATA_MISSING` | NBA default scheduled basketball maintenance / fresh-source hydration | For a current-season refresh in October–June, the persisted most-recent settled game is absent/invalid/future dated or predates the current October NBA season. October may replay prior history only before an aware opening instant from the acquired canonical SportsDataverse schedule; unknown/malformed/conflicting opening evidence does not waive the hold. Jul–Sep offseason and explicit season selection remain separate. Historical shadow replay cannot be claimed as a successful current-season refresh. Fail closed before replay; preserve native acquisition failures, recovery_class=SOURCE_COVERAGE_REPAIR, required_season_start, latest_persisted_game_date and ending-year reacquisition target. Never promote, publish, or execute. | No |
| `BASKETBALL_HISTORICAL_REPLAY_CUTOFF_UNSUPPORTED` | NBA/WNBA explicit-clock model maintenance / persisted replay | Hydration honors the requested clock but persisted provenance, freshness, feature replay and fitting reads do not yet share that cutoff. Preserve acquisition results and native source failures; do not replay, fit, promote or publish historical shadow evidence. Default live maintenance remains supported. Restore historical fitting only after every persisted read proves cutoff-aware evidence. | No |
| `BASKETBALL_MODEL_MAINTENANCE_FAILED` | NBA/WNBA maintenance HTTP boundary and per-sport maintenance row | An exception escaping the HTTP wrapper returns a fixed HTTP 500 body with `status=BLOCKED`, `stage=BASKETBALL_MODEL_MAINTENANCE`, `code`, and false automatic-certification, automatic-promotion, probability-publishable and can-execute flags; it contains no database, provider, or stack-trace detail. An exception caught inside per-sport processing instead appears in the returned `rows` entry with `sport`, `status=BLOCKED`, `code`, `model_development`, `promotion_attempted=false`, `probability_publishable=false`, `can_execute=false`, and optional `error_type`/`hydration_blocker`. Clients must inspect per-sport rows as well as the HTTP-level response; neither shape indicates model readiness or execution. | No |
| `BASKETBALL_CALIBRATION_HOLDOUT_OVERLAP` | NBA/WNBA shadow fitter | Candidate artifact training counts/date boundary fail to partition the raw feature corpus into disjoint calibration and untouched holdout sets. Reject the fit and retain nonpublishable state. | No |
| `BASKETBALL_CALIBRATED_HOLDOUT_INVALID` | NBA/WNBA shadow fitter | The reserved postcalibration holdout cannot produce valid finite numerical probabilities or binary outcomes. Preserve the scorer/data-integrity failure and do not certify. | No |
| `NCAAF_FEATURE_PAGINATION_INVALID` | NCAAF pregame training feature compiler | A stable primary-key-paginated training/evidence page contains a missing or duplicated source-row ID. Reject the entire partial compilation; do not fit on corrupted/incomplete evidence. This is an input-integrity failure, not `MODEL_UNAVAILABLE`. | No |
| `DISCOVERY_MAIN_SHA_INVALID_HOLD` | Engineering App source discovery | The caller supplied a malformed purported current protected-main SHA; reject before any GitHub source inventory or writer admission. | No |
| `SCOUT_DISCOVERY_ARTIFACT_UNOBTAINABLE` | Scout persistence / cancelled-writer source reconciliation | Non-expired discovery artifact is absent for a source referenced by a cancelled persistence writer. Allowed bounded context: numeric `source_run_id` and authenticated discovery-job status only, no payload bytes. **Recovery class:** `NOT_APPLICABLE` only when GitHub proves the unique discovery job was completed/skipped; continue oldest-first without falsely claiming a persisted receipt. Otherwise `EVIDENCE_PENDING`: fail closed and investigate source artifacts/jobs before any replay, never fabricate source evidence. **Next action:** verify the source run's immutable jobs and discovery artifact inventory; repair upstream collection if discovery actually ran. | No |
| `SEMANTIC_FINDINGS_INVALID` | independent semantic reviewer / response validation | Untrusted verdict has missing/wrong findings array or more than 12 items (`:NOT_LIST`, `:TOO_MANY`); a finding is not an object, has the wrong exact key set, invalid severity/category, or malformed file/detail/evidence (`:NOT_OBJECT`, `:FIELD_SET`, `:SEVERITY`, `:CATEGORY`, and `:TEXT_{FILE,DETAIL,EVIDENCE}_{TYPE,EMPTY,TOO_LONG}`). Historical pre-patch receipts may retain `:TEXT`. The nine new suffixes identify the field and condition without emitting untrusted text. The 500-character bound remains unchanged. All are allowlisted reasons with no provider body or secrets. **EVIDENCE_PENDING**; preserve authenticated attempt identity, publish HOLD, inspect source/schema/provider preflight and produce a new reviewed source head if repair is required. A malformed response is never an automatic Gemini failover, retry, PASS, or review approval. | No |
| `CLAUDE_REVIEW_TRUNCATED` | independent semantic reviewer / Claude response | A single Anthropic request with a 6144-token output budget returned explicit `max_tokens` without the required structured-tool verdict. No replay of the untrusted diff or same-head reviewer shopping is permitted. `EVIDENCE_PENDING`; QA App publishes HOLD, reviewer operations investigates output length/model health, never fails over, never self-approves or reattempts solely for a friendlier decision. | No |
| `CLAUDE_REVIEW_REFUSED` | independent semantic reviewer / Claude response | Provider returned an explicit `refusal` stop reason rather than a typed verdict. `EVIDENCE_PENDING` policy HOLD (not a substantive security REJECT): no retry, no fallback and no PASS; escalate genuine provider refusal to an authenticated independent Security/Architect. No response text logged. | No |
| `CLAUDE_REVIEW_INCOMPLETE` | independent semantic reviewer / Claude response | Provider ended without required authenticated tool output for a non-truncation stop reason (including `end_turn`, `stop_sequence`, `pause_turn`, unknown). `EVIDENCE_PENDING`; QA App HOLD and security owner investigates allowlisted stop-reason metadata. Do not retry or fallback on such ambiguity. | No |
| `CLAUDE_RESPONSE_INVALID` | independent semantic reviewer / Claude tool transport | Provider message or content is not a valid dict/list container for exact-one `submit_review` tool payload. `REPAIRABLE_CODE` only after source/transport diagnosis, never fallback or PASS. | No |
| `CLAUDE_TOOL_USE_MISSING_OR_DUPLICATE` | independent semantic reviewer / Claude tool contract | `tool_use` stop reason but not exactly one named `submit_review` result. `EVIDENCE_PENDING`; preserve HOLD and inspect the code-level tool schema, not the raw response. No retry or alternate reviewer shopping. | No |
| `SPREAD_NFLVERSE_CLOSE_PROXY_TEAM_IDENTITY_MISMATCH` | NFL historical spread close-proxy source binding | Canonical nflverse `game_id` away/home tokens disagree with row participants, or row lists the same team twice. **Recovery class:** SOURCE_IDENTITY_CONFLICT; reject that research evidence row, reduce exact-line coverage, reconcile against authoritative source before replay. Never substitute a line or infer a probability. | No |
| `SPREAD_EXACT_LINE_PREGAME_QUOTE_UNAVAILABLE` | spread exact-line historical evidence binding | No matching pregame source quote survives exact event, market and first-seen capture-time checks, including rejected legacy OPEN/CLOSE records. **Recovery class:** SOURCE_TIME_INTEGRITY; preserve missing-evidence HOLD, reconcile independently observed pregame timestamps, never substitute a synthetic line or sportsbook probability. | No |
| `PICKEM_AUDIT_REQUEST_INVALID` | NFL Pick'em read-only exact-week receipt audit | Invalid season, week or expected game count; reject request before reconciling. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_SCHEDULE_SOURCE_UNVERIFIED` | NFL Pick'em read-only exact-week receipt audit | Caller did not supply a usable immutable official schedule snapshot identifier; obtain independent source proof. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_SCHEDULE_EVENT_IDENTITY_INVALID` | NFL Pick'em read-only exact-week receipt audit | Schedule contains missing, malformed or inconsistent official IDs, teams or times; reconcile authoritative fixture. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_SCHEDULE_EVENT_WEEK_IDENTITY_MISMATCH` | NFL Pick'em read-only exact-week receipt audit | Canonical event belongs to another season/week; reject cross-week collision. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_DUPLICATE_CANONICAL_SCHEDULE_EVENT` | NFL Pick'em read-only exact-week receipt audit | Official event appears twice; deduplicate at authenticated source rather than inflate count. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_OFFICIAL_SLATE_COUNT_MISMATCH` | NFL Pick'em read-only exact-week receipt audit | Distinct valid official games differ from expected weekly denominator; reconcile full schedule. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_PREDICTION_ROW_INVALID` | NFL Pick'em read-only exact-week receipt audit | Prediction observation is not a mapping; repair source serialization. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_PREDICTION_IDENTITY_INVALID` | NFL Pick'em read-only exact-week receipt audit | Prediction lacks or contradicts a canonical official event ID; no implicit alias fallback. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_REUSED_IMMUTABLE_PREDICTION_ID` | NFL Pick'em read-only exact-week receipt audit | Same immutable prediction ID belongs to two distinct official games, even if one observation is postkickoff; reject all uses pending lineage repair. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_PREGAME_RECEIPT_ORDER_AMBIGUOUS` | NFL Pick'em read-only exact-week receipt audit | Latest pregame observations have the same trusted creation instant but distinct IDs or conflicting flags; never use UUID sorting to choose publication state. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_PREGAME_PREDICTION_MISSING` | NFL Pick'em read-only exact-week receipt audit | No unique eligible matching immutable pregame receipt remains for an official game; repair through authenticated scoring route. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_WEEKLY_RUN_NOT_OBSERVED` | NFL Pick'em read-only exact-week receipt audit | No asynchronous run bears the exact requested season/week identity; inspect existing authenticated Action submission ledger. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `PICKEM_WEEKLY_RUN_NOT_COMPLETED` | NFL Pick'em read-only exact-week receipt audit | Exact-week run exists but none has completed; diagnose worker/terminal run evidence. **Recovery class:** SOURCE_INTEGRITY_OR_EVIDENCE_PENDING; no inferred certification, publication or execution. | No |
| `MODEL_UNAVAILABLE` | model capability | Exact required fitted specialist/artifact/adapter is absent for the route. Never use for data, market, scorer, repository, or editor failures. | No |
| `MODEL_INPUTS_INSUFFICIENT` | model readiness | Fitted capability exists but required candidate-specific inputs are missing/insufficient. Includes a missing/invalid required calibration artifact for an otherwise available multisport scorer. | No |
| `TEAM_EVENT_EVIDENCE_PREFLIGHT_FAILED` | LLP team/event official publication evidence preflight | Opted-in backend scorer did not prove current two-participant/field identity, event-effective personnel, feature consumption, required module execution or pregame freshness; preserve the completed sporting probability for diagnosis, but prohibit official ranking. Nested audit blockers identify the specific evidence failure. This is not `MODEL_UNAVAILABLE`. | No |
| `MODEL_SCORER_FAILED` | model invocation | Selected model was invoked but threw, timed out, transport-failed, or returned no valid completion. | No |
| `PROP_MODEL_REGISTRY_UNAVAILABLE` | prop exact-route artifact registry | The `wow_prop_certified_model_artifact` registry RPC could not be called (transport/auth/service failure). Infrastructure HOLD (`terminal_label=REGISTRY_INFRASTRUCTURE_BLOCKED`, `terminal_cause=INFRASTRUCTURE`) on `/score-pick-request` and HTTP 503 on `/score-prop`; never rewritten to `MODEL_UNAVAILABLE`, since it proves nothing about capability absence. Regression: `tests/test_v17_prop_registry_infra_typed_failure.py`. | No |
| `PROP_MODEL_REGISTRY_INVALID_RESPONSE` | prop exact-route artifact registry | The registry RPC returned an unusable response shape. Same handling as `PROP_MODEL_REGISTRY_UNAVAILABLE`. | No |
| `MODEL_OUTPUT_INVALID` | model validation | Selected model returned malformed, non-numeric, schema-invalid, impossible, or non-normalized output. | No |
| `MODEL_RESOLUTION_FAILED` | cross-sport model registry lookup | Registry resolver raised before a controlling specialist could be selected. Retain the row as `OTHER_GOVERNED_HOLD`; absence of a fitted model is not established. | No |
| `DISCOVERED_ROW_SCORER_EXCEPTION` | cross-sport row scoring | Untyped exception escaped the selected row scorer; row terminates as `MODEL_SCORER_FAILED` without aborting remaining events. | No |
| `DISCOVERED_ROW_SCORER_NO_COMPLETION` | cross-sport row scoring | Selected row scorer returned `None` or an empty mapping; model-stage completion absent, recorded as `MODEL_SCORER_FAILED`. | No |
| `DISCOVERED_ROW_SCORER_RESPONSE_NOT_MAPPING` | cross-sport model output validation | Selected row scorer returned a non-mapping object, recorded as `MODEL_OUTPUT_INVALID`. | No |
| `DAILY_ROW_DETAIL_PERSISTED_SET_MISMATCH` | Daily full-row persistence readback | Supabase upsert returned without exception but readback indices did not exactly match every expected `(run_id,row_index)`; detail availability is held. | No |
| `PERSISTENCE_RECONCILIATION_FAILED` | Daily full-row persistence readback | Terminal state of the full-row detail persistence adapter when exact-index readback is incomplete, duplicated, or mismatched. | No |
| `EVENT_ALREADY_STARTED` | slate/final refresh | Pregame candidate has started or completed and cannot remain on a pregame leaderboard. | No |
| `MARKET_DATA_UNOBTAINABLE` | market/evidence | Required market evidence could not be acquired. Does not erase an already-completed sporting probability. | Sporting probability may remain eligible; market/value lane blocked |
| `AUTH_FAILED` | market acquisition | Provider rejected the configured credential (for example HTTP 401/403). Independent from `model_status`. | Does not decide sporting rank |
| `CREDENTIAL_UNCONFIGURED` | market acquisition | No credential is configured for a provider that requires one. | Does not decide sporting rank |
| `RATE_LIMITED` | market acquisition | Provider refused the request due to rate/quota limits. | Does not decide sporting rank |
| `IDENTITY_UNRESOLVED` | event identity | Official canonical event identity has not been resolved. Provider IDs remain aliases only. | No |
| `OFFICIAL_EVENT_ID_REQUIRED_FOR_CANONICALIZATION` | event identity | Canonical event key cannot be constructed because authoritative official event identity is absent. | No |
| `RUN_INVALID_EVIDENCE_BINDING` | producer→consumer evidence handoff | A required field is demonstrably populated in the controlling sporting package/canonical evidence but downstream governance reports that same field as missing/not called. The run is invalid rather than an ordinary no-pick; the completed sporting package is preserved for diagnosis but cannot rank/publish. | No |
| `DISCOVERED_ROW_MISSING_TERMINAL_DISPOSITION` | row reconciliation | A discovered candidate reached publication without exactly one terminal disposition. The row must remain visible and the run is incomplete. | No |
| `FULL_BOARD_DISCOVERY_ROW_MISSING_CANDIDATE_ID` | row reconciliation | Discovery emitted a row without a stable candidate identity. | No |
| `FULL_BOARD_FINAL_ROW_MISSING_CANDIDATE_ID` | row reconciliation | Final-stage output cannot be mapped back to a discovered candidate. | No |
| `PROBABILITY_PACKAGE_NOT_VALID` | publication chain | Governing numeric probability package validation has not passed. | No |
| `DYNAMIC_CALIBRATION_NOT_COMPLETE` | publication chain | Governed dynamic calibration has not completed. | No |
| `PROBABILITY_AUDIT_NOT_COMPLETE` | publication chain | Probability audit has not passed after model/calibration completion. | No |
| `EVENT_GOVERNOR_NOT_COMPLETE` | publication chain | Event-governance/mutex stage has not passed. | No |
| `CALIBRATED_PROBABILITY_OR_LOWER_BOUND_MISSING` | publication chain | Required governed calibrated probability/bound fields are absent. | No |
| `FINAL_REFRESH_NOT_COMPLETE` | publication chain | Final pre-publication status/freshness refresh has not passed. | No |
| `TERMINAL_AUTHORITY_OR_EXECUTION_INVARIANT_NOT_PROVEN` | terminal reduction | V17 terminal authority or `can_execute=false` invariant is not proven. | No |
| `RANK_ELIGIBLE_OR_PROBABILITY_PUBLISHABLE_NOT_PROVEN` | publication chain | All diagnostic stages may be present, but final governed rank/publication proof is absent. | No |
| `CALIBRATION_ARTIFACT_INVALID_OR_UNAVAILABLE` | multisport calibration | WNBA/NHL/soccer/tennis/MMA raw sporting model exists, but its required fitted calibration artifact is missing, malformed, unhealthy, uncertified, wrong-sport, or wrong-model. Surfaced as `MODEL_INPUTS_INSUFFICIENT`. | No |
| `CALIBRATION_HISTORY_NOT_PROVEN` | multisport terminal calibration | A raw/provisional model package reached terminal governance without proof of historical calibration. | No |
| `CALIBRATION_ARTIFACT_NOT_CERTIFIED` | multisport terminal calibration | Calibration artifact has not proven the required certification status. | No |
| `CALIBRATION_HEALTH_NOT_PASS` | multisport terminal calibration | Fitted calibrator health is not PASS. | No |
| `CALIBRATION_STATUS_NOT_PASS` | multisport terminal calibration | Candidate calibration stage did not complete successfully. | No |
| `CALIBRATION_HISTORY_SAMPLE_INSUFFICIENT` | multisport terminal calibration | Historical calibration sample is below the lane minimum required by the artifact contract. | No |
| `CALIBRATION_ARTIFACT_FINGERPRINT_INVALID` | multisport terminal calibration | Immutable calibration artifact fingerprint is missing or invalid. | No |
| `CALIBRATION_FIT_END_INVALID_OR_FUTURE_LEAKAGE` | multisport terminal calibration | Calibration fit cutoff is invalid or occurs after the immutable model timestamp. | No |
| `CALIBRATION_MODEL_FAMILY_MISMATCH` | multisport calibration | Calibration artifact targets a different model family than the controlling specialist package. Surfaced as `MODEL_INPUTS_INSUFFICIENT`. | No |
| `CALIBRATION_MODEL_VERSION_MISMATCH` | multisport calibration | Calibration artifact targets a different model version than the controlling specialist package. Surfaced as `MODEL_INPUTS_INSUFFICIENT`. | No |
| `TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED` | fitted team/event certification | No current immutable certification receipt proves the exact sport/league fitted artifact. A registered/importable bridge or caller-supplied calibrator is not sufficient. | No |
| `TEAM_EVENT_SPECIALIST_CERTIFICATION_REVOKED` | fitted team/event certification | The latest immutable certification receipt explicitly revokes the prior sport/league specialist certification. | No |
| `TEAM_EVENT_CERTIFICATION_REGISTRY_UNAVAILABLE` | fitted team/event certification registry | The service-role certification-registry RPC could not be read. Infrastructure/registry failure; never rewrite to `MODEL_UNAVAILABLE`. | No |
| `TEAM_EVENT_CERTIFICATION_REGISTRY_INVALID_RESPONSE` | fitted team/event certification registry | The certification registry returned an unusable response shape. | No |
| `TEAM_EVENT_INDEPENDENT_VERIFICATION_NOT_PASS` | fitted team/event independent verification | The exact fitted artifact/calibration pair has not passed the required independent numerical verification. | No |
| `TEAM_EVENT_SPECIALIST_NOT_CERTIFIED` | fitted team/event certification | A proof record exists, but its state is not `CERTIFIED`. | No |
| `TEAM_EVENT_PROBABILITY_PACKAGE_INVALID` | common fitted-specialist package | The common sport-specialist probability envelope is not an object. | No |
| `TEAM_EVENT_PROBABILITY_PACKAGE_NOT_VALID` | common fitted-specialist package | The controlling specialist did not mark its governed package valid after sport-specific validation. | No |
| `TEAM_EVENT_CERTIFICATION_SPORT_MISMATCH` | common fitted-specialist package | Package sport does not match the immutable certification receipt. | No |
| `TEAM_EVENT_CERTIFICATION_SPECIALIST_MISMATCH` | common fitted-specialist package | Package controlling-specialist identity does not match certification. | No |
| `TEAM_EVENT_CERTIFICATION_MODEL_VERSION_MISMATCH` | common fitted-specialist package | Package model version differs from the certified model version. | No |
| `TEAM_EVENT_CERTIFICATION_ARTIFACT_MISMATCH` | common fitted-specialist package | Package artifact identity differs from the certified artifact. | No |
| `TEAM_EVENT_CERTIFICATION_CALIBRATION_MISMATCH` | common fitted-specialist package | Package calibration method differs from the certified calibration contract. | No |
| `RAW_PROBABILITY_INVALID` | common fitted-specialist package | Raw probability is missing, non-numeric, non-finite, or outside `[0,1]`. | No |
| `CALIBRATED_PROBABILITY_INVALID` | common fitted-specialist package | Calibrated probability is missing, non-numeric, non-finite, or outside `[0,1]`. | No |
| `CALIBRATED_LOWER_BOUND_INVALID` | common fitted-specialist package | Governed lower bound is missing, non-numeric, non-finite, or outside `[0,1]`. | No |
| `CALIBRATED_UPPER_BOUND_INVALID` | common fitted-specialist package | Governed upper bound is missing, non-numeric, non-finite, or outside `[0,1]`. | No |
| `CALIBRATED_BOUNDS_ORDER_INVALID` | common fitted-specialist package | Bounds violate `lower_bound <= calibrated_probability <= upper_bound`. | No |
| `MODEL_TIMESTAMP_INVALID` | common fitted-specialist freshness | Model timestamp is missing, malformed, or timezone-naive. | No |
| `LATEST_MATERIAL_UPDATE_TIMESTAMP_INVALID` | common fitted-specialist freshness | Latest-material-update timestamp is missing, malformed, or timezone-naive. | No |
| `MODEL_STALE_AFTER_MATERIAL_UPDATE` | common fitted-specialist freshness | `model_timestamp < latest_material_update_timestamp`; exact rerun required before publication. | No |
| `CAN_EXECUTE_MUST_BE_FALSE` | global safety | Certification/package attempted to set `can_execute` to anything other than false. | No |
| `RUNDOWN_SPORT_ID_UNRESOLVED` | TheRundown acquisition | Catalog access succeeded but the target sport could not be resolved to the provider sport ID. | Does not decide sporting rank |
| `CATALOG_ACCESS_REQUIRED_FIRST` | TheRundown health | Strict provider health did not attempt event access because catalog authentication/access failed first. | Does not decide sporting rank |
| `DATE_MUST_BE_YYYY_MM_DD` | diagnostic API | Invalid date supplied to a bounded health/discovery diagnostic route. | N/A |
| `INVALID_PAGINATION` | diagnostic API | Page/page-size request is invalid. | N/A |



<!-- /coderabbit-ai-generated:v1 -->

## Multisport calibration artifact detail blockers

The following detail blockers remain underneath the registered `MODEL_INPUTS_INSUFFICIENT` / `CALIBRATION_ARTIFACT_INVALID_OR_UNAVAILABLE` class and must never be rewritten to `MODEL_UNAVAILABLE`: `CALIBRATION_ARTIFACT_MISSING`, `CALIBRATION_ARTIFACT_SPORT_MISMATCH`, `CALIBRATION_CERTIFICATION_NOT_PASS`, `CALIBRATION_TRAINING_N_INSUFFICIENT`, `CALIBRATION_METHOD_MISSING`, `CALIBRATION_VERSION_MISSING`, `CALIBRATION_SOURCE_DATA_HASH_INVALID`, `CALIBRATION_SPLIT_HASH_INVALID`, `CALIBRATION_FIT_END_INVALID`, `CALIBRATION_BRIER_INVALID`, `CALIBRATION_ERROR_INVALID`, `BINARY_CALIBRATION_ARTIFACT_TYPE_INVALID`, `MULTICLASS_CALIBRATION_ARTIFACT_TYPE_INVALID`, `PLATT_COEFFICIENTS_INVALID`, `CALIBRATION_RESIDUAL_QUANTILE_INVALID`, and the outcome-specific soccer calibration record/coefficient/residual blockers.

## Fitted team/event certification detail blockers

The following proof-validation details remain underneath `TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED`, `TEAM_EVENT_INDEPENDENT_VERIFICATION_NOT_PASS`, or the registered common package class and must not be rewritten to `MODEL_UNAVAILABLE`: `TEAM_EVENT_CERTIFICATION_INVALID`, `TEAM_EVENT_CERTIFICATION_FIELD_MISSING`, `TEAM_EVENT_CERTIFICATION_HASH_INVALID`, `TEAM_EVENT_CERTIFICATION_TIMESTAMP_INVALID`, `TEAM_EVENT_CERTIFICATION_CAN_EXECUTE_FORBIDDEN`, `TEAM_EVENT_CERTIFICATION_SPORT_UNSUPPORTED`.

## Existing provider/discovery statuses preserved by V17

The following existing statuses remain authoritative in their owning modules and are intentionally not collapsed into the generic codes above: `NO_CONFIGURED_DISCOVERY_FEED`, `PROVIDER_REQUEST_FAILED`, `PROVIDER_RATE_LIMITED`, `PROVIDER_SCHEMA_FAILURE`, `DISCOVERY_BUDGET_EXHAUSTED`, `EVENT_WRONG_DATE`, `EVENT_STARTED_OR_FINAL`, `EVENT_CANCELLED_OR_POSTPONED`, and `EVENT_IDENTITY_UNRESOLVED`.

## Engineering worker repair delivery codes (incidents #1021, #1527)

Emitted by the protected Claude engineering worker (`wow-v17-claude-engineering-worker.yml`, step *Enforce actionable repair delivery* and *Append incident delivery receipt*) only when the Lead chose `REPAIR`. Legitimate `NO_ACTION` and `VERIFY_RELEASE` never emit them. Every code fails the run (non-success), is persisted to the #1138 heartbeat, the dispatch receipt JSON and an append-only receipt comment on the incident issue, and is classified by `v17/engineering_provider_failover.py` from the emitted `##[error]` line. None affects sporting probability, rank or `can_execute=false`; none grants QA, merge or deploy authority.

| Code | Owning lane/stage | Exact condition | Disposition |
|---|---|---|---|
| `ACTIONABLE_REPAIR_POLICY_BOUNDARY` | engineering governance | Triage risk is `R2-repair-policy` or `R3`; implementation lease denied. Never a provider/implementation failure; never retried or failed over. Re-entry only by protected reviewer/owner authorization change. | `BLOCKED_WITH_EXACT_REASON` |
| `ACTIONABLE_REPAIR_TRIAGE_FAILED` | engineering triage | Triage normalization did not succeed. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE` | engineering triage | Triage returned `repairable` other than `true`. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_HYPOTHESIS_UNCONFIRMED` | engineering specialist | Specialist hypothesis is neither `CONFIRMED` nor `NARROWED`. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_RISK_UNRECOGNIZED` | engineering triage | Risk class is not `R0`, `R1` or `R2-restorative` and not a policy boundary. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_MUTATION_DENIED` | engineering lease | Mutation safety gate (lease fence, epoch, SAFE_HOLD) did not succeed. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_IMPLEMENTATION_FAILED` | engineering implementation | Implementation agent or its normalization did not succeed. A provider outage is preserved as `provider_signal`. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_NO_DELIVERABLE` | engineering implementation | Implementation ran cleanly but reported no change or no committed branch. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_HEAD_INVALID` | engineering delivery | Implementation head SHA missing or not 40 lowercase hex characters. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_BRANCH_INVALID` | engineering delivery | Implementation branch does not match `claude/engineering/<run>-<attempt>`. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_PR_LOOKUP_FAILED` | engineering delivery | GitHub PR lookup failed (API/outage); delivery could not be verified. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_PR_MISSING` | engineering delivery | No open PR to `main` exists for the implementation branch. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_PR_AMBIGUOUS` | engineering delivery | More than one open PR matches the implementation branch. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_PR_HEAD_MISMATCH` | engineering delivery | The PR head differs from the implementation head SHA. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_WRONG_PR` | engineering delivery | Bound same-branch repair resolved a different open PR number than the original Engine-App target. No substitute PR is authorized. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_DELIVERY_UNVERIFIED` | engineering persistence | `REPAIR` run whose delivery gate produced no code (cancelled/skipped); suffixed with the gate outcome. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_RECEIPT_INCIDENT_INVALID` | engineering persistence | Incident identity is not a numeric issue number; receipt not written. | `UNRESOLVED_TYPED_FAILURE` |
| `ACTIONABLE_REPAIR_RECEIPT_PERSIST_FAILED` | engineering persistence | Incident issue lookup or append-only receipt write failed. | `UNRESOLVED_TYPED_FAILURE` |

Delivery statuses (not failures): `PR_READY` (exact-head open PR, disposition `PR_CREATED`) and `DRAFT_PR_GATES_FAILED` (exact-head draft PR; pre-PR gates failed; disposition `PR_CREATED`, does not authorize merge or deploy).

Heartbeat lease states (not failures): `HELD` (run succeeded; claimed `lease_expires_at` kept) and `RELEASED_ON_FAILURE` (run ended with job status other than `success`; heartbeat reports `worker_mode: SAFE_HOLD`, `lease_expires_at` is set to the time the run ended, and the original claim is kept as `lease_claimed_expires_at` in the receipt).
## Agent identity and protection policy codes (incident #1550, parent #1540)

Emitted by `artifacts/wow-engine/v17/agent_identity_policy.py evaluate`, which joins an owner inventory, per-runtime AI principal evidence and owner-observed live allow/deny probes. Any finding makes the verdict `HOLD` with disposition `BLOCKED_WITH_EXACT_REASON`. `PASS` is configuration evidence only: no work-item closure, merge, release or probability authority. None affects sporting probability, rank or `can_execute=false`.

| Code | Owning lane/stage | Exact condition | Rank eligible? |
|---|---|---|---:|
| `IDENTITY_SNAPSHOT_INCOMPLETE` | engineering governance | An owner-inventory input could not be read or was malformed/truncated (e.g. `RULESETS_UNREADABLE:403`, `CODEOWNERS_UNREADABLE:<loc>:<status>`, `INSTALLATION_REPOSITORIES_TRUNCATED:<app>`, `CODEOWNERS_UNCONFIRMED`); suffixed with the input. Never treated as absent; the dependent finding is suppressed. | N/A |
| `IDENTITY_SNAPSHOT_NOT_OWNER_COLLECTED` | engineering governance | Owner inventory was collected by a login other than the repository owner. | N/A |
| `IDENTITY_APP_UNBOUND` | engineering governance | No App ID bound to the role (`WOW_<ROLE>_APP_ID` variable unset, variables readable); suffixed `:<role>`. | N/A |
| `IDENTITY_APP_NOT_INSTALLED` | engineering governance | Bound App ID has no installation visible to the owner (installations readable); suffixed `:<role>`. | N/A |
| `IDENTITY_APPS_NOT_DISTINCT` | engineering governance | Two roles are bound to the same App; QA/Release independence is impossible. | N/A |
| `IDENTITY_PERMISSION_FORBIDDEN` | engineering governance | An agent App holds a never-grantable permission (administration, secrets, environments, …); suffixed `:<role>:<perm>:<level>`. | N/A |
| `IDENTITY_PERMISSION_EXCESS` | engineering governance | An agent App holds a permission or level beyond its exact policy set; suffixed `:<role>:<perm>:<level>`. | N/A |
| `IDENTITY_PERMISSION_MISSING` | engineering governance | An agent App lacks a permission its role requires; suffixed `:<role>:<perm>:<level>`. | N/A |
| `IDENTITY_INSTALLATION_NOT_REPO_SCOPED` | engineering governance | App installed on all repositories instead of only selected ones; suffixed `:<role>`. | N/A |
| `IDENTITY_INSTALLATION_REPO_NOT_INCLUDED` | engineering governance | The App's selected-repository list does not contain this repository's ID; suffixed `:<role>`. | N/A |
| `IDENTITY_AI_PRINCIPAL_UNMEASURED` | engineering governance | No principal evidence collected from inside a required AI runtime; suffixed `:<runtime>`. | N/A |
| `IDENTITY_AI_PRINCIPAL_EVIDENCE_AMBIGUOUS` | engineering governance | More than one principal record for the same AI runtime; suffixed `:<runtime>`. | N/A |
| `IDENTITY_AI_PRINCIPAL_EVIDENCE_INVALID` | engineering governance | Principal record malformed (wrong kind, missing login or timestamps); suffixed `:<runtime>`. | N/A |
| `IDENTITY_AI_PRINCIPAL_NONCE_MISMATCH` | engineering governance | Principal record not bound to this owner inventory's nonce; suffixed `:<runtime>`. | N/A |
| `IDENTITY_AI_PRINCIPAL_REPO_MISMATCH` | engineering governance | Principal record measured a different repository ID; suffixed `:<runtime>`. | N/A |
| `IDENTITY_AI_PRINCIPAL_EVIDENCE_STALE` | engineering governance | Principal record expired, TTL above 24h, or collected in the future; suffixed `:<runtime>`. | N/A |
| `IDENTITY_AI_CREDENTIAL_IS_OWNER_USER` | engineering governance | The AI runtime, measured from inside it, still acts as the owner's user account; suffixed `:<runtime>`. | N/A |
| `IDENTITY_AI_CREDENTIAL_CAN_MERGE` | engineering governance | The AI runtime's bounded all-zero-SHA merge attempt reached GitHub's SHA guard (409 *Head branch was modified*), i.e. authorization was not denied; suffixed `:<runtime>`. | N/A |
| `IDENTITY_AI_MERGE_PROBE_INCONCLUSIVE` | engineering governance | The AI runtime's merge probe neither proved denial (403/404) nor reached the SHA guard (conflict, 405, 422, 5xx, skipped, absent); suffixed `:<runtime>`. | N/A |
| `PROTECTION_CODEOWNERS_MISSING` | engineering governance | CODEOWNERS confirmed absent: all three GitHub locations returned 404. | N/A |
| `PROTECTION_CODEOWNERS_UNCOVERED` | engineering governance | A trust-root path, or a NEW workflow/action/script probe, is not owned by the owner under last-match-wins semantics; suffixed `:<path>`. | N/A |
| `PROTECTION_RULESET_MISSING` | engineering governance | Rulesets readable, but none is an active branch ruleset targeting the default branch. | N/A |
| `PROTECTION_PULL_REQUEST_RULE_MISSING` | engineering governance | Active ruleset lacks a pull-request rule. | N/A |
| `PROTECTION_CODE_OWNER_REVIEW_NOT_REQUIRED` | engineering governance | Code-owner review not required, so trust-root changes need no owner approval. | N/A |
| `PROTECTION_LAST_PUSH_APPROVAL_NOT_REQUIRED` | engineering governance | Approval of the most recent push not required; a post-approval push could slip through. | N/A |
| `PROTECTION_STALE_REVIEWS_NOT_DISMISSED` | engineering governance | Approvals survive new pushes. | N/A |
| `PROTECTION_FORCE_PUSH_ALLOWED` | engineering governance | No non-fast-forward rule on the default branch. | N/A |
| `PROTECTION_DELETION_ALLOWED` | engineering governance | No deletion rule on the default branch. | N/A |
| `PROTECTION_CHECKS_NOT_STRICT` | engineering governance | Required checks are not strict (head need not be up to date with base). | N/A |
| `PROTECTION_CHECK_MISSING` | engineering governance | A required regression, QA or Release check is absent; suffixed `:<check>`. | N/A |
| `PROTECTION_CHECK_NOT_SOURCE_PINNED` | engineering governance | QA/Release check is not pinned to its own App's integration_id, so another principal could satisfy it; suffixed `:<check>`. | N/A |
| `PROTECTION_BYPASS_PRESENT` | engineering governance | Ruleset has any bypass actor; while AI acts as the owner user, a bypass is an AI bypass; suffixed `:<type>:<id>`. | N/A |
| `PROTECTION_LIVE_PROBE_MISSING` | engineering governance | A required owner-observed allow/deny probe against the enforced ruleset has no record; suffixed `:<probe>`. | N/A |
| `PROTECTION_LIVE_PROBE_FAILED` | engineering governance | A live probe observed the opposite of the required outcome (e.g. ordinary PR blocked, trust-root PR allowed); suffixed `:<probe>`. | N/A |
| `PROTECTION_LIVE_PROBE_INVALID` | engineering governance | A live probe record is malformed or unbound (expected outcome, PR number, 40-hex head SHA, timestamp, nonce); suffixed `:<probe>`. | N/A |

## Independent QA and Release Authority check codes (#1550 Phase C)

Emitted by `artifacts/wow-engine/v17/independent_release_checks.py` and the `wow-v17-independent-qa-check` / `wow-v17-release-authority-check` workflows. Any finding publishes a `failure` check (or no check, for credential/target/publish errors), which blocks merge once the ruleset requires the check. Release re-derives every QA condition and reports it prefixed `RELEASE_` (e.g. `RELEASE_QA_HEAD_STALE`). A `success` check is evidence for the ruleset only: never merge, deployment or probability authority. None affects sporting probability, rank or `can_execute=false`.

| Code | Owning lane/stage | Exact condition | Rank eligible? |
|---|---|---|---:|
| `QA_INPUT_HEAD_SHA_INVALID` | QA manual dispatch | Optional requested head SHA is malformed; no QA decision is published. | N/A |
| `QA_INPUT_HEAD_SHA_STALE` | QA manual dispatch | Requested head SHA does not equal the current PR head; dispatch aborts. | N/A |
| `QA_REVIEW_MODES_CONFLICT` | QA mode selection | Zero-credit and API-backed adversarial review flags are both true; neither mode is silently substituted. | N/A |
| `QA_ZERO_CREDIT_CANARY_CONFLICT` | QA mode selection | Zero-credit mode and independent-review canary were requested simultaneously. | N/A |
| `QA_ZERO_CREDIT_POLICY_INVALID` | QA and Release mode selection | The zero-credit activation variable has a value other than empty, false, or true. | N/A |
| `QA_ZERO_CREDIT_POLICY_NOT_ENABLED` | QA evidence | Zero-credit receipt is presented without the explicitly activated reduced-assurance policy. | N/A |
| `QA_ZERO_CREDIT_POLICY_CONFLICT` | QA evidence | Zero-credit receipt conflicts with active adversarial-review requirement or review-active evidence. | N/A |
| `QA_ZERO_CREDIT_SOURCE_REVIEW_UNEXPECTED` | QA evidence | Zero-credit procedure carries a purported independent source-review artifact; zero-credit cannot claim one. | N/A |
| `QA_ZERO_CREDIT_POLICY_TARGET_MISMATCH` | QA evidence | Zero-credit policy does not bind the canonical PR, exact head SHA and head ref. | N/A |
| `RELEASE_INPUT_HEAD_SHA_INVALID` | Release manual dispatch | Optional Release target head SHA is malformed. | N/A |
| `RELEASE_INPUT_HEAD_SHA_STALE` | Release manual dispatch | Release requested head SHA does not match authenticated producing QA receipt head. | N/A |
| `QA_CANONICAL_INCIDENT_MISSING_OR_AMBIGUOUS` | required independent QA and Release | Live PR description lacks exactly one standalone canonical `Incident: #positive-integer` field, or contains duplicate/conflicting fields. Required QA fails before merge; Release independently re-derives the prefixed finding. | N/A |
| `QA_APP_CREDENTIAL_MISSING` | independent QA | `WOW_QA_APP_ID` is not numeric or `WOW_QA_APP_PRIVATE_KEY` is absent; no QA check is published (the required check stays missing, so merges block). | N/A |
| `QA_REVIEW_PROVIDER_CREDENTIAL_MISSING` | independent QA | Independent-review activation is enabled but the separate `WOW_QA_REVIEW_OPENAI_API_KEY` is absent; no QA decision/check is published. | N/A |
| `QA_REVIEW_CANARY_NOT_AUTHORIZED_FOR_EXACT_HEAD` | independent QA canary | Dispatch requested a canary but its PR number and head SHA do not exactly match the owner-configured single-PR/SHA admission. | N/A |
| `QA_REVIEW_CANARY_REQUIRES_DISPATCH` | independent QA canary | Canary policy was requested from an event other than an explicit protected workflow dispatch. | N/A |
| `QA_TARGETS_UNRESOLVED` | independent QA | QA could not resolve any valid (PR, exact head) target; details in the annotation. | N/A |
| `QA_TARGET_COUNT_INVALID` | independent QA | A protected QA invocation resolved anything other than one exact (PR, head) target; no source review or check is published. | N/A |
| `QA_REVIEW_POLICY_INVALID` | independent QA / release | Independent-review activation is not one of the accepted empty, `false`, or `true` states; no decision/check is published. | N/A |
| `QA_REVIEW_POLICY_MODE_INVALID` | independent QA | The authenticated producing QA run has no supported immutable review mode. | N/A |
| `QA_REVIEW_POLICY_MODE_CONFLICT` | independent QA | The evidence mode and review requirement disagree. | N/A |
| `QA_REVIEW_POLICY_RUN_ID_INVALID` | independent QA | The authenticated QA policy receipt has no valid producing run identity. | N/A |
| `QA_REVIEW_POLICY_TARGET_MISMATCH` | independent QA | Policy receipt PR, head SHA, or head ref differs from the evidence target. | N/A |
| `QA_REVIEW_POLICY_LEGACY_AFTER_ACTIVATION` | independent QA / release | A legacy-mode QA receipt is presented after global independent-review activation; it cannot satisfy the active policy. | N/A |
| `QA_REVIEW_CANARY_SCOPE_MISMATCH` | independent QA canary | Canary receipt does not bind the exact admitted PR number and head SHA. | N/A |
| `QA_REVIEW_CANARY_OWNER_AUTHORED` | independent QA canary | Owner-authored PR is not eligible for the ordinary inert canary path. | N/A |
| `QA_REVIEW_CANARY_TRUST_ROOT` | independent QA canary | Trust-root changes are not eligible for the ordinary inert canary path. | N/A |
| `QA_DECISION_INVARIANT_VIOLATED` | independent QA | A QA decision file claimed merge/release or execution authority; nothing published. | N/A |
| `QA_CHECK_PUBLISH_FAILED` | independent QA | Creating the QA check run with the QA App token failed. | N/A |
| `QA_REVIEW_EXECUTION_FAILED` | independent QA | Review capture, provider, receipt, or decision execution failed after an exact target was resolved; the QA App publishes a failure and a run-scoped outcome artifact is retained. Suffixed with the failed step. | N/A |
| `QA_PROVIDER_ADVISORY_DECIDE_OUTPUT_MISSING` | independent QA | provider_advisory mode reached a successful Decide step but no decision file was produced; fail-closed because deterministic Decide is still mandatory when inference is advisory. | N/A |
| `QA_PROVIDER_ADVISORY_SOURCE_REVIEW_EVIDENCE_INCOMPLETE` | independent QA | provider_advisory produced a post-inference review result but Decide lacks a verified GitHub artifact id (local receipt without upload, or raw inference without a built receipt). Preserves REJECT/PASS evidence integrity — never collapses to advisory absence and never substitutes the workflow run id for an artifact id. | N/A |
| `QA_EVIDENCE_INCOMPLETE` | independent QA | An evidence input was unreadable, truncated, or malformed (repo, PR, files, check runs, reviews); suffixed with the input. For changed files, both rename destination and `previous_filename` (source) are evaluated; a missing/invalid rename origin emits `QA_EVIDENCE_INCOMPLETE:FILES_RENAME_ORIGIN_MISSING`, invalid names emit `...:FILES_PATH_INVALID`, and rename origins cannot mask `...:FILES_TRUNCATED`. | N/A |
| `QA_HEAD_INVALID` | independent QA | Expected or current head is not a 40-hex SHA. | N/A |
| `QA_HEAD_STALE` | independent QA | The PR head moved after the trigger; the check is published only on the superseded SHA. | N/A |
| `QA_INDEPENDENT_SOURCE_REVIEW_MISSING` | independent QA | No current, authenticated, exact-head source-review artifact is available; CI or a trusted-governance receipt cannot substitute. | N/A |
| `QA_INDEPENDENT_SOURCE_REVIEW_INVALID` | independent QA | The source-review artifact, workflow provenance, PR author, reviewed file inventory, or exact-head binding is invalid. Release prefixes the finding when independently re-deriving QA. | N/A |
| `QA_INDEPENDENT_SOURCE_REVIEW_REJECTED` | independent QA | The authenticated exact-head adversarial review explicitly rejected the source; Release independently preserves the rejection. | N/A |
| `QA_PR_NOT_OPEN` | independent QA | PR is closed or merged. | N/A |
| `QA_PR_DRAFT` | independent QA | PR is a draft. | N/A |
| `QA_PR_BASE_NOT_MAIN` | independent QA | PR does not target `main`. | N/A |
| `QA_PR_HEAD_REPOSITORY_MISMATCH` | independent QA | PR head is in another repository (fork). | N/A |
| `QA_FILES_EMPTY` | independent QA | No changed files could be listed. | N/A |
| `QA_EVIDENCE_MISSING` | independent QA | A required exact-head check from `github-actions` (App 15368) has no completed run at the head; same-named checks from other Apps are ignored. Suffixed `:<check>`. | N/A |
| `QA_EVIDENCE_FAILED` | independent QA | The latest exact-head run of a required check is not `success`; suffixed `:<check>`. | N/A |
| `QA_TRUST_ROOT_OWNER_APPROVAL_MISSING` | independent QA | The PR changes a trust root (`.github/`, `.agents/`, or a file a governance workflow executes or reads) and the owner's latest review is not APPROVED on this exact head. | N/A |
| `RELEASE_APP_CREDENTIAL_MISSING` | release authority | `WOW_RELEASE_APP_ID` is not numeric or `WOW_RELEASE_APP_PRIVATE_KEY` is absent; no Release check is published. | N/A |
| `RELEASE_PR_NUMBER_INVALID` | release authority | Manual Release re-entry did not provide a valid PR number to bind to its QA receipt. | N/A |
| `RELEASE_QA_RUN_IDENTITY_INVALID` | Release read-only admission | Producing QA run ID or attempt is missing or malformed before assigning a PR-scoped writer. | N/A |
| `RELEASE_QA_APPLICABILITY_INVALID` | Release read-only admission | Authenticated upstream QA classifier returned neither neutral nor applicable; no writer allocated. | N/A |
| `RELEASE_EVENT_NOT_SUPPORTED` | Release read-only admission | An event other than an authenticated QA completion or explicit authorized dispatch attempted Release admission. | N/A |
| `RELEASE_TARGET_PR_INVALID` | Release manual read-only admission | Requested PR is not a positive integer; no Release writer starts. | N/A |
| `RELEASE_POLICY_TARGET_INVALID` | Release read-only QA receipt | Authenticated QA policy resolved a missing, malformed or contradictory exact PR/SHA target. | N/A |
| `RELEASE_POLICY_TARGET_STALE` | Release manual read-only QA receipt | Requested exact SHA differs from the producing QA policy's bound head. | N/A |
| `RELEASE_QA_REVIEW_POLICY_MISSING` | release authority | Release has no authenticated policy receipt from the exact producing QA workflow run. | N/A |
| `RELEASE_QA_REVIEW_POLICY_INVALID` | release authority | The producing QA receipt has an unsupported review mode. | N/A |
| `RELEASE_DECISION_INVARIANT_VIOLATED` | release authority | A Release decision file claimed authority; nothing published. | N/A |
| `RELEASE_CHECK_PUBLISH_FAILED` | release authority | Creating the Release check run with the Release App token failed. | N/A |
| `RELEASE_APP_IDENTITY_UNBOUND` | release authority | QA or Release App ID is not configured as a number. | N/A |
| `RELEASE_IDENTITY_NOT_DISTINCT` | release authority | QA and Release are bound to the same App. | N/A |
| `RELEASE_QA_MISSING` | release authority | No completed `WOW Independent QA exact-head` run from the QA App at this head. | N/A |
| `RELEASE_QA_FAILED` | release authority | The latest QA App check at this head is not `success`. | N/A |
| `RELEASE_QA_FOREIGN_SOURCE` | release authority | A `WOW Independent QA exact-head` run exists at this head but from a principal other than the QA App (spoof or misconfiguration). | N/A |
| `RELEASE_QA_EVIDENCE_PENDING` | release authority | A required regression check is queued/running at this open PR head, proven either by its official check run or by the exact current PR's active `wow-verify` run and named required job (maximum pending age: two hours); no Release check is published, and workflow completion triggers fresh evaluation. | N/A |
| `RELEASE_READINESS_DISPOSITION_INVALID` | release authority | The release readiness classifier returned neither `pending` nor `ready`; no Release check is published. | N/A |
| `RELEASE_UPSTREAM_QA_APPLICABLE` | release authority | The authenticated upstream QA run completed and its `qa` job concluded `success` or `failure`. Policy resolution still runs; this is not a Release pass. | N/A |
| `RELEASE_UPSTREAM_QA_DISPOSITION_INVALID` | release authority | Upstream classification returned a disposition other than `neutral` or `applicable`. No Release check is published. | N/A |
| `RELEASE_UPSTREAM_QA_JOB_INCOMPLETE` | release authority | The upstream `qa` job is not a completed success, failure, or skip. No Release check is published. | N/A |
| `RELEASE_UPSTREAM_QA_NO_TARGET` | release authority | The upstream QA workflow completed but its `qa` job was skipped, so there is no exact-head target. Neutral: no policy lookup and no Release check. | N/A |
| `RELEASE_QA_DRAFT_TARGET_NOT_RELEASABLE` | release authority / workflow_run admission | Opt-in only (`--neutral-if-draft-target`). The authenticated policy resolves to a same-repository, main-based PR that is still an open draft at the exact policy head. GitHub cannot merge a draft, so no Release check is published and the unrelated protected-main commit is not failed. A non-draft, moved, closed, foreign or invalid target keeps the strict path. | No |
| `RELEASE_QA_SOURCE_PR_SUPERSEDED` | release authority / workflow_run admission | The complete authenticated QA run/policy identifies a same-repository, main-based source PR that was subsequently closed or advanced to a different valid head. **Neutral only for the automatic historical workflow_run**: no release check is published and no PASS is asserted. A current PR head, invalid/foreign identity, stale artifact, or manual release stays fail-closed. Prevention: superseded-policy negative tests and exact-source required checks. | No |
| `RELEASE_QA_POLICY_ARTIFACT_ABSENT` | release authority / workflow_run admission | Opt-in only (`--neutral-if-superseded` / `allow_superseded_target`). For an automatic main-scoped callback with zero matching `wow-v17-qa-policy-{run}-{attempt}` artifacts, authenticate the producer QA run (workflow/event/main SHA/repositories/completed status/conclusion) **before returning neutral**; forged/incomplete runs raise `QA_POLICY_RUN_PROVENANCE_MISMATCH` (resolver SourceReviewError; not a Phase-C `RELEASE_QA_*` registry row). Neutral publishes **no Release check or PASS** and does not add a red check to the unrelated protected-main tip (the Render `checksPass` auto-deploy that motivated this was retired 2026-11-25, and `wow-v17-required-checks-deploy` now gates only on the three ruleset-required checks). The artifact-present path instead validates GitHub artifact metadata and downloads the matching archive before `verify_qa_review_policy` authenticates the policy and its run provenance; it must not be described as a pre-download provenance check. Fail-closed distinctions: missing artifact in strict/manual mode or duplicates in any mode → `QA_POLICY_ARTIFACT_DUPLICATE_OR_MISSING`; expired GitHub artifact → `QA_POLICY_ARTIFACT_EXPIRED`; stale/future-dated GitHub artifact → `QA_POLICY_ARTIFACT_STALE_OR_FUTURE`; expired/future-dated policy payload → `QA_POLICY_EXPIRED_OR_FUTURE`. | No |
| `QA_SOURCE_PR_HEAD_SUPERSEDED` | independent QA / workflow_run admission | Authenticated upstream event refers to a single main-based same-repository PR whose verified live head has changed or whose PR has closed. The obsolete event exits neutral **before** QA policy/decision/check creation, leaving any real current-head QA gate untouched. Foreign/malformed/ambiguous targets still fail closed, and a moved-head dispatch request keeps the strict identity mismatch. | No |
| `QA_SOURCE_EXACT_HEAD_ALREADY_PASSED` | independent QA / duplicate workflow_run admission | A duplicate callback targets one same-repository PR head that already has a completed QA App PASS carrying the current versioned QA policy marker. The callback exits neutral without repeating live PR/source reads; legacy/unversioned checks and checks from other Apps never qualify. | No |
| `QA_SOURCE_PR_CLOSED` | independent QA / admission | The requested exact-head target is a single proved same-repository, main-based PR that is already `closed` (including merged). A merged or otherwise closed head can never pass, so both the automatic callback and an explicit dispatch resolve it neutral **before** QA policy/decision/check creation: no check is published, so absence still blocks any live head and no `PASS` is asserted. The same gate re-runs immediately before the publish POST (`publish-gate`), so a target whose PR merges or closes **during** the review window also publishes no check instead of a fail-closed HOLD on the merged commit. `QA_PR_NOT_OPEN` remains the decision-time finding when live state cannot be re-proved before publishing. Foreign, malformed, ambiguous or off-base identity is never neutralized. | No |
| `QA_SOURCE_PR_DRAFT` | independent QA / admission | The requested exact-head target is a single proved same-repository, main-based PR that is an open **draft** at that head. A draft cannot be merged, so both the automatic callback and an explicit dispatch exit neutral **before** QA policy/decision/check creation (mirrors Release `--neutral-if-draft-target`) and do not add a red check to the protected-main tip (the Render `checksPass` auto-deploy that motivated this was retired 2026-11-25). A moved-head draft keeps the strict identity mismatch; `QA_PR_DRAFT` remains the decision-time finding if the PR becomes a draft after resolution. Opt-in via `--neutral-superseded`. | No |
| `RELEASE_UPSTREAM_QA_SKIPPED` | release authority | The upstream QA workflow conclusion is `skipped`. Neutral: no policy lookup and no Release check. | N/A |
| `RELEASE_UPSTREAM_QA_UNREADABLE` | release authority | The upstream QA run or its job list could not be read as a complete inventory. No Release check is published. | N/A |
| `RELEASE_UPSTREAM_QA_UNTRUSTED` | release authority | The upstream run is not the protected-main QA workflow at the claimed attempt, or its repository, event, or job identity does not match. Cancelled runs are untrusted. No Release check is published. | N/A |
| `TARGET_HEAD_INVALID` | check targeting | A workflow_run pull request entry has no valid 40-hex head SHA; suffixed `:<pr>`. | N/A |
| `TARGET_PR_INVALID` | check targeting | Dispatched PR number is not numeric. | N/A |
| `TARGET_PR_UNREADABLE` | check targeting / independent QA admission | Current canonical PR could not be read or has no head SHA; never accept the event as a substitute. Suffixed with HTTP status, and for a known 403/429 failure a safe discriminator `SECONDARY_RATE_LIMIT`, `RATE_LIMIT`, `APP_PERMISSION_DENIED`, or `CREDENTIAL_REJECTED`. Unknown messages remain numeric and untrusted API messages are never printed. **Recovery:** identify the actual response class; only a proven transient rate limit permits one bounded identical retry, permission failures need installation/token repair. No QA or Release PASS on unreadable PR. | N/A |
| `TARGET_PR_IDENTITY_MISMATCH` | check targeting | The fresh canonical PR does not match the workflow_run PR number/head, canonical head repository, or main base repository/ref. | N/A |
| `TARGET_SWEEP_UNREADABLE` | check targeting | Open-PR sweep listing could not be read; suffixed with HTTP status. | N/A |

## Exact-target prior-producer discovery inventory codes (PR #3038)

Emitted by prior-producer discovery in `.github/scripts/independent_source_review_receipt.py` before inference. These are completeness/identity HOLDs over the authenticated QA workflow-run and attempt inventory; they are never treated as verified absence of a prior review or REJECT and have no effect on sporting probability, rank or `can_execute=false`.

| Code | Owning lane/stage | Exact condition | Rank eligible? |
|---|---|---|---:|
| `QA_WORKFLOW_INVENTORY_INCOMPLETE` | independent QA / prior-producer discovery | The authenticated QA workflow-run inventory on protected main could not be proven complete (reported total_count not reconciled, listing beyond the bounded scan, or a run with more attempts than the bounded traversal). Never treated as verified absence of a prior review or REJECT. | N/A |
| `SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID` | independent QA / prior-producer discovery | A workflow-run listing or attempt record was malformed (non-list inventory, missing/invalid total_count, non-mapping row, missing id/run_attempt, or an attempt record that does not match its run). Fail closed; never absent. | N/A |
| `SOURCE_REVIEW_PRIOR_RUN_INVENTORY_DUPLICATE` | independent QA / prior-producer discovery | The workflow-run inventory repeated a run id. Fail closed; never absent. | N/A |

## Exact-target bootstrap and Claude structured-output codes (PR #1531)

Engineering control plane only. None affects sporting probability, rank or `can_execute=false`, and none is a provider outage eligible for failover except where the provider classifier independently says so.

| Code | Owning lane/stage | Exact condition | Rank eligible? |
|---|---|---|---:|
| `CLAUDE_STRUCTURED_OUTPUT_MISSING` | Claude agent action (`.github/actions/wow-claude-agent`) | Neither the API-key nor the OAuth attempt returned structured output (a provider exit 0 without structured output is not success). The agent step fails; in the Claude worker this surfaces as the cause-specific `ACTIONABLE_REPAIR_*` code of the step that needed it. | N/A |
| `CLAUDE_STRUCTURED_OUTPUT_INVALID_JSON` | Claude agent action | Structured output was present but not a JSON object. The agent step fails; downstream role gates never read it. | N/A |
| `TARGET_INCIDENT_INVALID` | provider dispatcher | A targeted dispatch's incident identity is not a numeric issue number. Dispatch refused. | N/A |
| `P0_DOMAIN_LEASE_MISSING` | engineering worker target selection | An exact P0 RAPID target was dispatched without a non-GLOBAL domain lease group in the dispatch manifest. Suffixed `:<incident>`. | N/A |
| `STANDARD_TARGET_MUST_USE_GLOBAL_LEASE` | engineering worker target selection | An exact P1 STANDARD target was dispatched with a domain lease group instead of the GLOBAL writer lease. Suffixed `:<incident>`. | N/A |
| `TARGET_INCIDENT_NOT_SUPPORTED` | engineering worker target selection | Exact target is neither P0 RAPID nor P1 STANDARD. Suffixed `:<incident>:<severity>:<lane>`. | N/A |

## NFL governed final-refresh proof (October 2026)

These are evidence/freshness publication holds, **not** fitted-model unavailability. Each withholds rank eligibility without erasing completed sporting probabilities. Regression coverage: `tests/test_v17_nfl_final_refresh_proof.py`.

| Code | Owning lane/stage | Exact condition | Rank eligible? |
|---|---|---|---:|
| `FINAL_REFRESH_EVENT_NOT_PREGAME` | NFL team-event / final refresh | Event start is at or before the verification instant, or a valid timezone-aware kickoff is absent. | No |
| `FINAL_REFRESH_SCORED_SOURCE_PROVENANCE_MISSING` | NFL team-event / final refresh | Scored canonical schedule snapshot ID, content hash or capture timestamp is absent. | No |
| `FINAL_REFRESH_MODEL_TIMESTAMP_NOT_CURRENT` | NFL team-event / final refresh | Model timestamp is missing/invalid or precedes the scored material-update timestamp. | No |
| `FINAL_REFRESH_SOURCE_UNAVAILABLE` | NFL team-event / final refresh | Re-reading the latest canonical NFL schedule raises or cannot be completed. | No |
| `FINAL_REFRESH_CANONICAL_EVENT_UNRESOLVED` | NFL team-event / final refresh | The canonical source requery cannot resolve a single matching eligible event. | No |
| `FINAL_REFRESH_EVENT_IDENTITY_CHANGED` | NFL team-event / final refresh | Canonical event/team identity no longer matches the fitted-model event. | No |
| `FINAL_REFRESH_MATERIAL_SOURCE_CHANGED` | NFL team-event / final refresh | Canonical NFL schedule content hash differs from that used for the scored prediction; rerun required. | No |
| `FINAL_REFRESH_SOURCE_STALE_OR_INVALID` | NFL team-event / final refresh | Latest canonical schedule capture lacks a valid UTC timestamp, is future-dated, or exceeds the 24-hour publication freshness window. | No |

## NFL Pick'em pre-lock full-pool research and zero-point tie settlement (PR #1680)

All rows below are typed input gates for a research-only strategy diagnostic or postmortem settlement. None changes fitted sporting probability, can grant probability publication, or permits card execution. Each is covered by direct regression tests or by shared input-family validation paths in the proposed PR.

| Code | Owning lane/stage | Exact condition | Rank eligible? |
|---|---|---|---:|
| `PICKEM_EQUITY_AWAY_REQUIRED` | NFL Pick'em full-pool research preflight | Away participant ID absent or blank. | No |
| `PICKEM_EQUITY_BASELINE_MODEL_CONFLICT` | NFL Pick'em full-pool research preflight | Selected side differs from fitted higher-probability side or calibrated sides do not normalize. | No |
| `PICKEM_EQUITY_BASELINE_SIDE_REQUIRED` | NFL Pick'em full-pool research preflight | Baseline pool pick absent. | No |
| `PICKEM_EQUITY_BOUNDS_INVALID` | NFL Pick'em full-pool research preflight | Selected calibrated interval does not contain selected calibrated probability. | No |
| `PICKEM_EQUITY_BOUNDS_REQUIRED` | NFL Pick'em full-pool research preflight | Selected calibration lower/upper endpoint missing, nonnumeric, or outside [0,1]. | No |
| `PICKEM_EQUITY_DUPLICATE_EVENT` | NFL Pick'em full-pool research preflight | More than one scored row has the same canonical event ID. | No |
| `PICKEM_EQUITY_DUPLICATE_OPPONENT` | NFL Pick'em full-pool research preflight | Two frozen opponent entries have the same entry ID. | No |
| `PICKEM_EQUITY_DUPLICATE_OPPONENT_RECEIPT` | NFL Pick'em full-pool research preflight | Two opponent entries reuse one immutable receipt ID. | No |
| `PICKEM_EQUITY_DUPLICATE_PREDICTION` | NFL Pick'em full-pool research preflight | Two scored rows reuse one model prediction ID. | No |
| `PICKEM_EQUITY_EVENT_ID_REQUIRED` | NFL Pick'em full-pool research preflight | Governed scored row has no canonical official event ID. | No |
| `PICKEM_EQUITY_GAME_COUNT_INVALID` | NFL Pick'em full-pool research preflight | Slate missing, not a sequence, or exceeds 16 events. | No |
| `PICKEM_EQUITY_HOME_REQUIRED` | NFL Pick'em full-pool research preflight | Home participant ID absent or blank. | No |
| `PICKEM_EQUITY_KICKOFF_REQUIRED` | NFL Pick'em full-pool research preflight | Kickoff absent or invalid timestamp. | No |
| `PICKEM_EQUITY_LOCK_INVALID` | NFL Pick'em full-pool research preflight | Pool lock missing or not an offset-aware timestamp. | No |
| `PICKEM_EQUITY_MAX_FLIPS_INVALID` | NFL Pick'em full-pool research preflight | Research flip budget is not an integer from 0 to 16. | No |
| `PICKEM_EQUITY_MODEL_TIMESTAMP_INVALID` | NFL Pick'em full-pool research preflight | Pregame model receipt timestamp absent or invalid. | No |
| `PICKEM_EQUITY_OPPONENT_AUDIENCE_INVALID` | NFL Pick'em full-pool research preflight | Opponent entry not explicitly scoped to OPPONENT_ENTRIES. | No |
| `PICKEM_EQUITY_OPPONENT_AVAILABILITY_INVALID` | NFL Pick'em full-pool research preflight | Opponent-card available-to-user timestamp absent or invalid. | No |
| `PICKEM_EQUITY_OPPONENT_AVAILABILITY_SOURCE_REQUIRED` | NFL Pick'em full-pool research preflight | Opponent-card availability provenance absent. | No |
| `PICKEM_EQUITY_OPPONENT_EVENT_SET_MISMATCH` | NFL Pick'em full-pool research preflight | Opponent card event IDs do not exactly match the modeled slate. | No |
| `PICKEM_EQUITY_OPPONENT_ID_REQUIRED` | NFL Pick'em full-pool research preflight | Opponent entry identity absent. | No |
| `PICKEM_EQUITY_OPPONENT_INVALID` | NFL Pick'em full-pool research preflight | Opponent entry is not a mapping. | No |
| `PICKEM_EQUITY_OPPONENT_NOT_PRELOCK_AVAILABLE` | NFL Pick'em full-pool research preflight | Opponent card was either submitted or available to user after lock. | No |
| `PICKEM_EQUITY_OPPONENT_RECEIPT_REQUIRED` | NFL Pick'em full-pool research preflight | Opponent entry immutable receipt absent. | No |
| `PICKEM_EQUITY_OPPONENT_SIDE_INVALID` | NFL Pick'em full-pool research preflight | Opponent pick does not equal one of the modeled participant IDs. | No |
| `PICKEM_EQUITY_OPPONENT_SUBMISSION_INVALID` | NFL Pick'em full-pool research preflight | Opponent submission timestamp absent or invalid. | No |
| `PICKEM_EQUITY_POOL_SIZE_INVALID` | NFL Pick'em full-pool research preflight | Declared pool size is not an integer of at least two. | No |
| `PICKEM_EQUITY_POOL_SIZE_MISMATCH` | NFL Pick'em full-pool research preflight | Number of verified opponent cards differs from declared pool size minus one. | No |
| `PICKEM_EQUITY_PREDICTION_RECEIPT_REQUIRED` | NFL Pick'em full-pool research preflight | Immutable pregame prediction identity missing. | No |
| `PICKEM_EQUITY_PRELOCK_OPPONENTS_REQUIRED` | NFL Pick'em full-pool research preflight | Zero prelock opponent entries supplied. | No |
| `PICKEM_EQUITY_PROBABILITY_INVALID` | NFL Pick'em full-pool research preflight | Selected/home/away probability missing, nonnumeric, or not strictly between zero and one. | No |
| `PICKEM_EQUITY_SACRIFICE_LIMIT_INVALID` | NFL Pick'em full-pool research preflight | Research correct-pick sacrifice budget is negative or invalid. | No |
| `PICKEM_EQUITY_SIDE_IDENTITY_INVALID` | NFL Pick'em full-pool research preflight | Home and away IDs conflict or baseline side matches neither. | No |
| `PICKEM_EQUITY_SOURCE_NOT_READY` | NFL Pick'em full-pool research preflight | Fitted pregame row not PICKEM_READY or can_execute is not false. | No |
| `PICKEM_EQUITY_SOURCE_SNAPSHOT_REQUIRED` | NFL Pick'em full-pool research preflight | Immutable source evidence snapshot ID absent. | No |
| `PICKEM_EQUITY_SOURCE_TERMINAL_BLOCKED` | NFL Pick'em full-pool research preflight | Source terminal not an allowed probability-bearing V17 status. | No |
| `PICKEM_EQUITY_SPECIALIST_MISMATCH` | NFL Pick'em full-pool research preflight | Controlling specialist is not the certified NFL event win specialist. | No |
| `PICKEM_EQUITY_STALE_OR_POST_LOCK_MODEL` | NFL Pick'em full-pool research preflight | Model timestamp exceeds pool lock, reaches kickoff, or lock is after kickoff. | No |
| `PICKEM_POSTMORTEM_TIE_NOT_A_PICKABLE_SIDE` | NFL Pick'em settled-week postmortem | Participant attempted to submit TIE as a team selection. | No |
| `PICKEM_POSTMORTEM_TIE_POLICY_UNSUPPORTED` | NFL Pick'em settled-week postmortem | Explicit supplied tie scoring policy is not NO_POINT. | No |
| `PICKEM_POSTMORTEM_TIE_RULE_REQUIRED` | NFL Pick'em settled-week postmortem | Official tie is present but the pool NO_POINT policy was not explicitly supplied. | No |


## NFL Pick'em pre-lock ownership forecast validation (PR #1680)

Research-only ownership assumptions. These codes never authorize production strategy or change sporting probabilities.

| Code | Owning lane/stage | Exact condition | Rank eligible? |
|---|---|---|---:|
| `PICKEM_OWNERSHIP_FORECAST_REQUIRED` | Pick'em ownership research preflight | Forecast is not a mapping. | No |
| `PICKEM_OWNERSHIP_AUDIENCE_INVALID` | Pick'em ownership research preflight | Forecast audience is not OPPONENT_OWNERSHIP_RESEARCH. | No |
| `PICKEM_OWNERSHIP_SOURCE_REQUIRED` | Pick'em ownership research preflight | Source ID is missing or empty. | No |
| `PICKEM_OWNERSHIP_SNAPSHOT_REQUIRED` | Pick'em ownership research preflight | Immutable snapshot ID is missing or empty. | No |
| `PICKEM_OWNERSHIP_TIMESTAMP_INVALID` | Pick'em ownership research preflight | Source timestamp missing, malformed, or timezone-naive. | No |
| `PICKEM_OWNERSHIP_AVAILABILITY_INVALID` | Pick'em ownership research preflight | Available-to-user timestamp missing, malformed, or timezone-naive. | No |
| `PICKEM_OWNERSHIP_POST_LOCK_FORECAST` | Pick'em ownership research preflight | Source or availability time exceeds lock, or availability precedes source creation. | No |
| `PICKEM_OWNERSHIP_EVENT_ID_INVALID` | Pick'em ownership research preflight | Event ID is missing or duplicated, or an event row is invalid. | No |
| `PICKEM_OWNERSHIP_TEAM_ID_INVALID` | Pick'em ownership research preflight | Home/away team ID missing or blank. | No |
| `PICKEM_OWNERSHIP_EVENT_SET_MISMATCH` | Pick'em ownership research preflight | Ownership mapping does not exactly cover the governed event set. | No |
| `PICKEM_OWNERSHIP_FRACTION_INVALID` | Pick'em ownership research preflight | Opponent home-side selection fraction is nonnumeric, nonfinite or outside [0,1]. | No |


## Projected Pick'em research-scenario failure codes (PR #1680)

| Code | Owning lane/stage | Exact condition | Rank eligible? |
|---|---|---|---:|
| `PICKEM_PROJECTED_POOL_SIZE_INVALID` | Pick'em projected pool-equity research | Research scenario requires an integer pool size in the supported 2–1000 range. | No |
| `PICKEM_PROJECTED_DRAW_COUNT_INVALID` | Pick'em projected pool-equity research | Research scenario draw count must be 1000–20000. | No |
| `PICKEM_PROJECTED_SEED_INVALID` | Pick'em projected pool-equity research | Reproducible research seed must be a valid nonnegative 32-bit integer. | No |
| `PICKEM_PROJECTED_EVENT_IDENTITY_INVALID` | Pick'em projected pool-equity research | Projected scenario event identity is duplicated or the baseline side mismatches canonical home/away identities. | No |

| `PICKEM_PROJECTED_RESOURCE_BUDGET_EXCEEDED` | Pick'em projected pool-equity research | Requested draws × opponent count × game count exceeds the 8,000,000 work-unit safety limit. | No |


## NFL Pick'em time-of-availability replay integrity and tie grading (PR #1680)

| Code | Owning lane/stage | Exact condition | Rank eligible? |
|---|---|---|---:|
| `PICKEM_REPLAY_DUPLICATE_OPPONENT_RECEIPT` | NFL Pick'em research historical replay | Two distinct purported opponent entries reuse one immutable receipt. | No |
| `PICKEM_REPLAY_OPPONENT_AUDIENCE_INVALID` | NFL Pick'em research historical replay | Opponent entry snapshot does not explicitly declare OPPONENT_ENTRIES audience. | No |
| `PICKEM_REPLAY_OPPONENT_AVAILABILITY_BEFORE_SUBMISSION` | NFL Pick'em research historical replay | Opponent card claims to be visible before submission. | No |
| `PICKEM_REPLAY_OPPONENT_AVAILABILITY_INVALID` | NFL Pick'em research historical replay | Opponent card missing a valid timezone-aware visibility timestamp. | No |
| `PICKEM_REPLAY_OPPONENT_AVAILABILITY_SOURCE_REQUIRED` | NFL Pick'em research historical replay | Opponent card does not identify the source that establishes pre-lock visibility. | No |
| `PICKEM_REPLAY_OWNERSHIP_AVAILABILITY_BEFORE_OBSERVATION` | NFL Pick'em research historical replay | Ownership snapshot claims to be visible before its observation. | No |
| `PICKEM_REPLAY_OWNERSHIP_AVAILABILITY_INVALID` | NFL Pick'em research historical replay | Ownership snapshot missing a valid timezone-aware visibility timestamp. | No |
| `PICKEM_REPLAY_POST_LOCK_OPPONENT_AVAILABILITY` | NFL Pick'em research historical replay | Submitted opponent card became visible only after contest lock; replay must not use it. | No |
| `PICKEM_REPLAY_POST_LOCK_OWNERSHIP_AVAILABILITY` | NFL Pick'em research historical replay | Ownership estimate became visible only after contest lock. | No |
| `PICKEM_REPLAY_TIE_POLICY_UNSUPPORTED` | NFL Pick'em research historical replay | Unrecognized pool scoring contract for tied games. | No |
| `PICKEM_REPLAY_TIE_RULE_REQUIRED` | NFL Pick'em research historical replay | Official NFL tie requires explicit NO_POINT pool rule before retrospective grading. | No |

| `PICKEM_EQUITY_OPPONENT_AVAILABILITY_BEFORE_SUBMISSION` | NFL Pick'em full-pool research preflight | Opponent card asserts availability to the user before it was submitted; impossible provenance timeline, reject. | No |


## NFL Pick'em private visible-pool snapshot receipt codes (#1703, PR #1680)

| Code | Owning lane/stage | Condition | Rank eligible? |
|---|---|---|---:|
| `PICKEM_VISIBLE_AUDIENCE_INVALID` | NFL Pick'em pre-kickoff research evidence capture | Snapshot is not expressly all-visible-entries research evidence. | No |
| `PICKEM_VISIBLE_AVAILABILITY_INVALID` | NFL Pick'em pre-kickoff research evidence capture | Missing or invalid timezone-aware user-visible copy receipt timestamp. | No |
| `PICKEM_VISIBLE_COPY_ID_REQUIRED` | NFL Pick'em pre-kickoff research evidence capture | Private copied-source file identity is missing. | No |
| `PICKEM_VISIBLE_COPY_MODIFIED` | NFL Pick'em pre-kickoff research evidence capture | Drive copy modification time differs from frozen creation time. | No |
| `PICKEM_VISIBLE_COPY_NOT_INDEPENDENT` | NFL Pick'em pre-kickoff research evidence capture | Source sheet and retained copy have identical identities. | No |
| `PICKEM_VISIBLE_COPY_TIMESTAMP_INVALID` | NFL Pick'em pre-kickoff research evidence capture | Missing or invalid provider creation/modification timestamp. | No |
| `PICKEM_VISIBLE_CUTOFF_INVALID` | NFL Pick'em pre-kickoff research evidence capture | Missing or invalid earliest game kickoff cutoff. | No |
| `PICKEM_VISIBLE_EVENT_ID_INVALID` | NFL Pick'em pre-kickoff research evidence capture | Invalid or duplicate certified official event identifier. | No |
| `PICKEM_VISIBLE_EVENT_SET_INVALID` | NFL Pick'em pre-kickoff research evidence capture | Observed game set is empty, oversized, incomplete or mismatches certified events. | No |
| `PICKEM_VISIBLE_NOT_BEFORE_KICKOFF` | NFL Pick'em pre-kickoff research evidence capture | Capture was not provably visible before the first game kickoff. | No |
| `PICKEM_VISIBLE_PARTIAL_OR_DUPLICATE_VOTES` | NFL Pick'em pre-kickoff research evidence capture | One event's observed home and away votes do not equal the declared visible row count. | No |
| `PICKEM_VISIBLE_PRIVACY_UNVERIFIED` | NFL Pick'em pre-kickoff research evidence capture | Private owner-only copy access has not been verified. | No |
| `PICKEM_VISIBLE_ROW_COUNT_INVALID` | NFL Pick'em pre-kickoff research evidence capture | Visible participant-row count is missing, zero, noninteger or exceeds research cap. | No |
| `PICKEM_VISIBLE_SNAPSHOT_REQUIRED` | NFL Pick'em pre-kickoff research evidence capture | Snapshot evidence payload is missing or malformed. | No |
| `PICKEM_VISIBLE_SOURCE_ID_REQUIRED` | NFL Pick'em pre-kickoff research evidence capture | Original source sheet identity is missing. | No |
| `PICKEM_VISIBLE_SOURCE_KIND_INVALID` | NFL Pick'em pre-kickoff research evidence capture | Evidence is not a separately preserved Google Drive copy. | No |
| `PICKEM_VISIBLE_TEAM_COUNTS_INVALID` | NFL Pick'em pre-kickoff research evidence capture | Team-vote keys are wrong, counts nonintegers or unknown team choice. | No |
| `PICKEM_VISIBLE_TEAM_ID_INVALID` | NFL Pick'em pre-kickoff research evidence capture | Official home/away team identity missing. | No |

`PICKEM_VISIBLE_SAMPLE_RECORDED` is a **research evidence status**, not an approved pick, proven opponent-only forecast, verified full pool, or modeled first-place probability. Participant names and individual rows are not persisted in this aggregate contract. The digest detects aggregate changes but is not a provider signature.

## Registry rule

A new code requires, in the same change: code name, owning lane/stage, exact condition, whether it affects sporting probability/rank, and a regression test. Provider-specific detail codes may be preserved underneath a registered class; they must never be rewritten into `MODEL_UNAVAILABLE` unless the fitted model capability itself is truly absent.

## NCAAF result/form research forward-feature diagnostics (P0 #665)

These are **research feature preparation** failures, not certified model inference failures. The feature builder never produces a probability, ranking, value result, or wager, regardless of diagnostic success. Both `probability_publishable` and `can_execute` remain false.

| Code | Owning lane/stage | Exact condition | Rank eligible? |
|---|---|---|---:|
| `NCAAF_FORWARD_EVENT_TIME_INVALID` | NCAAF research forward feature builder | Current event or relevant settled-result timestamp missing, invalid or timezone-naive. | No |
| `NCAAF_FORWARD_CANONICAL_IDENTITY_NOT_PROVEN` | NCAAF research forward feature builder | Upstream CFBD canonical event identity has not been proven for this event. | No |
| `NCAAF_FORWARD_CANONICAL_PROOF_INVALID` | NCAAF research forward feature builder | Claimed CFBD event-resolution object is missing, does not match official event identity/participants, or contains contradictory provider/market/authority fields. | No |
| `NCAAF_FORWARD_CANONICAL_START_MISMATCH` | NCAAF research forward feature builder | Caller kickoff differs from CFBD resolver kickoff beyond the canonical identity tolerance. | No |
| `NCAAF_FORWARD_EVENT_IDENTITY_INVALID` | NCAAF research forward feature builder | Empty or contradictory canonical event ID/team participants. | No |
| `NCAAF_FORWARD_NEUTRAL_SITE_INVALID` | NCAAF research forward feature builder | Neutral-site indicator is not a concrete boolean. | No |
| `NCAAF_FORWARD_NEUTRAL_SITE_SOURCE_MISSING` | NCAAF research forward feature builder | CFBD canonical event resolution has no concrete boolean neutral-site observation. Do not impute home field. | No |
| `NCAAF_FORWARD_NEUTRAL_SITE_SOURCE_CONTRADICTION` | NCAAF research forward feature builder | Caller-provided neutral site disagrees with the CFBD event's neutral-site observation. | No |
| `NCAAF_FORWARD_TARGET_IN_HISTORY` | NCAAF research forward feature builder | Target event appears in the settled-results input, creating a potential target/outcome leakage path. | No |
| `NCAAF_FORWARD_PRIOR_EVENT_ID_MISSING` | NCAAF research forward feature builder | A relevant settled prior result lacks an immutable official event ID. | No |
| `NCAAF_FORWARD_PRIOR_EVENT_DUPLICATE` | NCAAF research forward feature builder | A relevant settled prior event identity occurs more than once in accepted evidence. | No |
| `NCAAF_FORWARD_PRIOR_RESULT_INVALID` | NCAAF research forward feature builder | Relevant prior-game score/status cannot be reconciled to a valid settled winner. | No |
| `NCAAF_FORWARD_PRIOR_RESULT_CONTRADICTION` | NCAAF research forward feature builder | Source home_won disagrees with settled score. | No |
| `NCAAF_FORWARD_PRIOR_EVIDENCE_TIME_CONTRADICTION` | NCAAF research forward feature builder | Settled-result acquisition timestamp is at or before its game's scheduled start, so outcome evidence could not yet exist. | No |
| `NCAAF_FORWARD_PRIOR_FORM_INSUFFICIENT` | NCAAF research forward feature builder | One or both teams lack the model's minimum three source-eligible settled prior games; no baseline imputation. | No |
| `NCAAF_FORWARD_FEATURE_SCHEMA_INVALID` | NCAAF research forward feature builder | Computed numeric features do not exactly match the candidate model schema or finite-number contract. | No |
| `NCAAF_FORWARD_FEATURE_NOT_PREGAME` | NCAAF research forward feature builder | Latest evidence acquisition timestamp is not strictly before the target event start. | No |

## NBA POINTS source-snapshot bridge diagnostics (P0 #1988)

The optional `v17/nba_points_snapshot_bridge.py` is a **read-only, source-supplied input validator**. It does not authenticate an upstream NBA feed, write a DB row, activate a route, score/calibrate/certify a model, rank or execute. It must be invoked only after source acquisition; `SOURCE_VALIDATED_SNAPSHOT_NOT_PERSISTED` is not a certified hydrated model prediction. Every failure below is a bridge-stage `NBAPointsSourceError`, never `MODEL_UNAVAILABLE`, scorer completion failure, or global terminal label.

| Code or family | Owning lane/stage | Exact condition | Affects sporting probability/rank? |
|---|---|---|---|
| `NBA_POINTS_*_MISSING`, `NBA_POINTS_*_INVALID`, `NBA_POINTS_*_NAIVE` | NBA POINTS pregame evidence bridge | A required explicit identifier/time/number is blank, malformed, nonfinite, or timezone-naive | No; no prediction made |
| `NBA_POINTS_EVENT_NOT_PREGAME`, `NBA_POINTS_CAPTURE_NOT_PREGAME`, `NBA_POINTS_ROSTER_TIMESTAMP_INVALID`, `NBA_POINTS_ROLE_TIMESTAMP_INVALID`, `NBA_POINTS_SOURCE_TIMESTAMP_INVALID`, `NBA_POINTS_LINE_TIMESTAMP_INVALID` | NBA POINTS point-in-time source gating | Event already started or capture/roster/role/game/source/line evidence occurs after allowed pregame cutoff | No; evidence rejected |
| `NBA_POINTS_TEAM_IDENTITY_CONFLICT`, `NBA_POINTS_CANONICAL_EVENT_UNRESOLVED`, `NBA_POINTS_CANONICAL_EVENT_UNVERIFIED`, `NBA_POINTS_CANONICAL_TEAM_MISMATCH`, `NBA_POINTS_ROSTER_PLAYER_MISMATCH` | NBA POINTS canonical event/player/roster identity | Schedule identity is absent, alias-only or contradicts exactly roster team/player or target event | No |
| `NBA_POINTS_ADJACENT_LINE_NOT_EXACT`, `NBA_POINTS_EXACT_LINE_MISMATCH`, `NBA_POINTS_LINE_UNSUPPORTED`, `NBA_POINTS_DIRECTION_INVALID`, `NBA_POINTS_PERIOD_UNSUPPORTED` | NBA POINTS exact stat-line/side identity | Source line is adjacent/contradictory, invalid line, unsupported period or non-MORE/LESS side | No |
| `NBA_POINTS_PLAYER_AVAILABILITY_HOLD`, `NBA_POINTS_ROLE_EVIDENCE_MISSING` | NBA POINTS source role check | Player not affirmatively listed available or missing role evidence | No |
| `NBA_POINTS_L10_EVIDENCE_INCOMPLETE`, `NBA_POINTS_PRIOR_GAME_INVALID`, `NBA_POINTS_PRIOR_GAME_DUPLICATE_OR_TARGET`, `NBA_POINTS_PRIOR_GAME_PLAYER_MISMATCH`, `NBA_POINTS_PRIOR_GAME_FUTURE_LEAKAGE`, `NBA_POINTS_GAME_BOX_SCORE_MISMATCH`, `NBA_POINTS_SOURCE_TIMESTAMPS_MISSING`, `NBA_POINTS_SOURCE_IDENTITY_INVALID` | NBA POINTS historical-game evidence | Fewer than 10 source stat rows; duplicate/wrong/future game or player; conflict between points and box-score observations; missing provenance | No |
| `NBA_POINTS_CANONICAL_EVIDENCE_REJECTED`, `NBA_POINTS_SNAPSHOT_IDENTITY_MISMATCH`, `NBA_POINTS_SNAPSHOT_LINE_MISMATCH` | NBA POINTS canonical V17 validator/snapshot handoff | Existing V17 scorer evidence normalizer fails or the immutable snapshot changed event/player/stat/exact line | No |

Regression: `artifacts/wow-engine/tests/test_v17_nba_points_snapshot_bridge.py`, including exact source-line and historical-identity counterexamples. Once a real provider path is integrated, its own source-authenticity/identity checks remain required. `can_execute=false`, `probability_publishable=false` throughout.

### NBA official history cross-source diagnostics (#1988)

`v17/nba_points_official_history.py` is read-only research acquisition. The NBA Stats gamelog and NBA CDN settled boxscore must agree on game ID, player ID, final status, game start and points. It does not claim active-role/roster verification, exact market line, calibrated probability, publication or certification.

| Code or family | Owning stage | Exact condition | Sporting probability/rank changed? |
|---|---|---|---|
| `NBA_HISTORY_PLAYER_ID_INVALID`, `NBA_HISTORY_SEASON_SCOPE_INVALID` | NBA POINTS source request | Player identifier is non-numeric/unsafe or season fanout exceeds two explicit seasons | No |
| `NBA_HISTORY_TIME_INVALID`, `NBA_HISTORY_TIME_NAIVE`, `NBA_HISTORY_EVENT_NOT_PREGAME`, `NBA_HISTORY_GAME_DATE_INVALID` | NBA POINTS temporal source check | Missing/invalid/naive timestamp or target has started | No |
| `NBA_HISTORY_SOURCE_HTTP_FAILURE`, `NBA_HISTORY_SOURCE_UNAVAILABLE`, `NBA_HISTORY_SOURCE_INVALID`, `NBA_HISTORY_GAMELOG_SCHEMA_INVALID` | NBA Stats/CDN HTTP+schema | Provider HTTP failure, invalid response or missing unique required result set/columns | No |
| `NBA_HISTORY_PLAYER_ID_MISMATCH`, `NBA_HISTORY_GAME_ID_INVALID`, `NBA_HISTORY_POINTS_INVALID`, `NBA_HISTORY_DUPLICATE_GAME_CONTRADICTION`, `NBA_HISTORY_L10_INSUFFICIENT` | NBA playergamelog history preparation | Historical row player/game/stat invalid, duplicated contradictorily, or fewer than ten eligible prior rows | No |
| `NBA_HISTORY_BOX_GAME_ID_MISMATCH`, `NBA_HISTORY_GAME_NOT_FINAL`, `NBA_HISTORY_BOX_TIME_CONTRADICTION`, `NBA_HISTORY_BOX_SCORE_SCHEMA_INVALID`, `NBA_HISTORY_BOX_PLAYER_ID_MISSING_OR_DUPLICATE`, `NBA_HISTORY_POINTS_DISAGREE_WITH_BOX` | NBA CDN settled-game reconciliation | Missing exact official game/player, non-final game, impossible kickoff/date, invalid boxscore or disagreed points | No |

Regression: `artifacts/wow-engine/tests/test_v17_nba_points_official_history.py`. MAX 10 CDN game calls plus 1-2 supplied NBA playergamelog seasons; no guessed timestamps, role status, board line, probabilities or wager functions. A successful history retrieval is **not** a complete pregame evidence snapshot.

### NBA POINTS exact quote/roster event binding (#1990)

A numerically matching prop quote is **not** authority for a different event, player, period, stat or direction. The bridge now requires a source-supplied, canonical event-ID-bound current roster and exact board quote; unknown or missing identifiers hold at evidence stage. This does not certify the board source's authenticity or produce a model probability.

| Code | Owning stage | Fail-closed condition |
|---|---|---|
| `NBA_POINTS_BOARD_EVENT_MISMATCH` | Exact quote identity | Board quote canonical event ID differs from target |
| `NBA_POINTS_BOARD_PLAYER_MISMATCH` | Exact quote identity | Quote canonical player ID differs from target |
| `NBA_POINTS_BOARD_STAT_MISMATCH` | Exact quote identity | Quote stat is not NBA POINTS |
| `NBA_POINTS_BOARD_DIRECTION_MISMATCH` | Exact quote identity | Quote MORE/LESS side differs from target |
| `NBA_POINTS_BOARD_PERIOD_MISMATCH` | Exact quote identity | Quote period is not FULL_GAME |
| `NBA_POINTS_BOARD_START_MISMATCH` | Exact quote identity | Quote event kickoff timestamp differs from target |
| `NBA_POINTS_ROSTER_EVENT_MISMATCH` | Current roster identity | Source roster event ID differs from the exact canonical target |
| `NBA_POINTS_*_MISSING` | Source structure | Missing quote/roster identity is held rather than inferred |

Both directions require their own correctly typed exact quote and preserve the already-observed market line. These checks are additional to event cutoff, official history, calibration and terminal governance; `can_execute=false`.

### Cursor Cloud Agent engineering handoff (#2008)

Codes below belong solely to the engineering GitHub-to-Cursor control plane. None grants model qualification, wager execution, merge, or deployment authority. A queued Cloud Agent is not production acceptance.

| Code | Owning stage | Trigger / fail-closed meaning |
|---|---|---|
| `CURSOR_HANDOFF_DISABLED` | provider-dispatcher feature gate | Owner opt-in variable is not true; no API call |
| `CURSOR_DISPATCH_INPUTS_MISSING` | provider-dispatcher admission | Required PR number, expected SHA, or scoped task is empty |
| `CURSOR_HANDOFF_COMMAND_INVALID` | PR-comment bridge | First line is not exactly `/wow-cursor` |
| `CURSOR_HANDOFF_TASK_INVALID`, `CURSOR_TASK_INVALID` | PR-comment bridge / adapter input | Task missing, empty or longer than bounded input contract |
| `CURSOR_PR_IDENTITY_NOT_ELIGIBLE` | PR-comment bridge | PR is not an open same-repository branch targeting main |
| `CURSOR_IDENTITY_INPUT_INVALID`, `CURSOR_PR_NUMBER_INVALID` | adapter admission | Malformed repository, exact SHA, or PR number |
| `CURSOR_PR_NOT_OPEN_OR_MISMATCH` | GitHub PR readback | Requested PR is not open or has changed identity |
| `CURSOR_STALE_PR_HEAD` | GitHub PR head lock | PR head no longer matches caller's immutable expected SHA |
| `CURSOR_PR_INCIDENT_MISMATCH`, `CURSOR_INCIDENT_ID_INVALID` | canonical PR/incident binding | PR body does not bind exactly one matching open incident, or incident ID is malformed |
| `CURSOR_INCIDENT_NOT_OPEN_OR_MISMATCH` | GitHub incident readback | Incident is closed, mismatched, or is not an issue in the target repository |
| `CURSOR_OWNER_NOT_AUTHORIZED` | adapter authorization | Dispatch actor is neither the repository owner nor an explicitly authorized GitHub automation identity |
| `CURSOR_SHARED_WRITER_LEASE_ACTIVE`, `CURSOR_SHARED_WRITER_LEASE_INVALID`, `CURSOR_SHARED_WRITER_LEASE_UNAVAILABLE` | shared #1138 writer lease | Existing remote/local writer, malformed reservation, or unavailable lease ledger; no Cursor create |
| `CURSOR_SHARED_WRITER_LEASE_INVENTORY_UNVERIFIED`, `CURSOR_SHARED_WRITER_LEASE_INVENTORY_TRUNCATED` | shared #1138 writer lease | Ledger pagination or response is incomplete; admission fails closed |
| `CURSOR_SHARED_WRITER_LEASE_RECEIPT_UNVERIFIED` | shared #1138 writer lease | Cursor run receipt could not be bound to the persisted hold; hold remains active |
| `CURSOR_FORK_HEAD_UNSUPPORTED` | GitHub PR head ownership | Head branch resides outside canonical repository |
| `CURSOR_UNSAFE_TARGET_BRANCH`, `CURSOR_UNEXPECTED_BASE_BRANCH` | PR branch / base guard | Attempt would write main/master/empty head or operate against non-main base |
| `CURSOR_GITHUB_AUTH_MISSING`, `CURSOR_GITHUB_PR_HTTP_<status>` | GitHub PR evidence | Missing GitHub credential or PR REST error; no authoritative head validation |
| `CURSOR_GITHUB_PR_RESPONSE_INVALID`, `CURSOR_GITHUB_INCIDENT_RESPONSE_INVALID`, `CURSOR_CURRENT_MAIN_UNVERIFIED` | GitHub identity evidence | Required same-repository PR, incident, or current-main response is malformed |
| `CURSOR_API_KEY_MISSING`, `CURSOR_AUTH_OR_ACCESS_DENIED` | Cursor credential gate | No Cursor API key or failed provider authentication/permissions |
| `CURSOR_CREDENTIAL_IDENTITY_UNVERIFIED` | Cursor credential preflight | Credential identity response does not establish user or service-account key type |
| `CURSOR_REPOSITORY_INVENTORY_UNVERIFIED` | Cursor credential preflight | Connected repository list is malformed or incomplete; no create or writer reservation |
| `CURSOR_REPOSITORY_NOT_ENTITLED` | Cursor credential preflight | Complete user-key repository inventory does not contain the exact target repository |
| `CURSOR_SERVICE_ACCOUNT_ENTITLEMENT_UNVERIFIED` | Cursor credential preflight | Service-account repository inventory cannot establish entitlement; absence is not a denial |
| `CURSOR_PREFLIGHT_LAUNCH_INPUTS_NOT_ALLOWED` | Cursor credential preflight | Launch arguments supplied to read-only entitlement mode; no provider call |
| `CURSOR_BILLING_OR_RATE_LIMIT_BLOCKED` | Cursor spending/rate control | Cursor rejects with HTTP 402/429; no claim of started agent |
| `CURSOR_AUTOMATIC_INCIDENT_ID_MISSING`, `CURSOR_AUTOMATIC_INCIDENT_NOT_OPEN` | trusted PR-label admission | No canonical linked incident or linked GitHub incident is not open |
| `CURSOR_GLOBAL_AGENT_INVENTORY_UNVERIFIED`, `CURSOR_GLOBAL_ACTIVE_AGENT_EXISTS` | account-wide cost/concurrency gate | Cursor account inventory is incomplete or another agent is active |
| `CURSOR_AGENT_INVENTORY_UNVERIFIED` | Cursor active-agent inspection | Missing, invalid or truncated PR-scoped agent list |
| `CURSOR_ACTIVE_PR_AGENT_EXISTS` | Cursor single-PR admission | An active Cloud Agent is already associated with that PR |
| `CURSOR_DUPLICATE_DISPATCH_SUPPRESSED` | Cursor idempotent create | Server reports `agent_id_conflict` on deterministic agent ID |
| `CURSOR_API_CONFLICT_UNRESOLVED`, `CURSOR_API_HTTP_<status>` | Cursor create / API | Unclassified 409 or other HTTP error; fail closed |
| `CURSOR_REQUEST_VALIDATION_FAILED` | Cursor API HTTP 400 | Provider returns documented structured validation error; correct the request before retry |
| `CURSOR_PROVIDER_REPOSITORY_ACCESS_DENIED` | Cursor API HTTP 400 | Provider returns documented structured repository-access error; verify repository entitlement/configuration |
| `CURSOR_BAD_REQUEST_OR_REPOSITORY_ACCESS` | Cursor API HTTP 400 | Provider error is missing, unknown, malformed or ambiguous; no definitive attribution and no automatic retry |
| `CURSOR_NETWORK_OR_RESPONSE_UNVERIFIED`, `CURSOR_API_RESPONSE_INVALID` | Remote evidence | Network, timeout, unparsable or non-object response |
| `CURSOR_DISPATCH_RECEIPT_UNVERIFIED` | Cursor enqueue confirmation | Create did not return matching agent ID and run ID |
| `CURSOR_CREATE_FAILED_NO_AGENT_PROVEN` | failed-launch reconciliation | Authenticated read-only probe (`GET /v1/agents/{id}` HTTP 404 plus complete archived global and PR inventories) proves no Cursor agent was created after a failed create attempt (catalog version `2026-10-31.2`; consumer parsers updated in lock-step in `engineering_remote_writer_release.py` and `cursor_terminal_status_receipt.py`) |
| `CURSOR_AGENT_STILL_ACTIVE`, `CURSOR_AGENT_EXISTS_REQUIRES_RUN_RECONCILIATION`, `CURSOR_AGENT_INVENTORY_CONTRADICTION` | failed-launch negative probe | Direct agent lookup or archived inventory shows the deterministic agent ID exists or is active; negative-launch release is refused and the writer hold remains active (catalog version `2026-10-31.2`) |
| `CURSOR_FAILED_LAUNCH_REQUIRES_NEGATIVE_PROOF_AND_RELEASE` | shared #1138 writer reconciliation | Held `CURSOR_LAUNCH_RESERVED` record without a `cursor_run_id` requires authenticated negative-launch proof and serialized release receipt before writer admission (catalog version `2026-10-31.2`; 0-second bypass tolerance; hold persists indefinitely until verified release, and resident supervisor recovery window is bounded to 900 seconds post-release) |

Positive research-only state: `CURSOR_AGENT_ENQUEUED` means Cursor accepted a create request and returned a valid agent/run receipt, **not** started code execution, merged changes, or independently verified production. Receipts keep `TASK_DISPATCHED`, `CURSOR_AGENT_STARTED`, `CODE_VERIFIED`, and `PRODUCTION_VERIFIED` as separate evidence states. These statuses do not override `V17_TERMINAL_REDUCER`. `can_execute=false` remains invariant.

Every Cursor create first persists a held reservation to the shared #1138 writer ledger while holding the existing implementation-single-writer Actions concurrency group. Provider workers recheck that ledger after acquiring the same group. The hold remains until remote termination and independent review are verified; ambiguous dispatches do not release it.

The owner-only `cursor_verification_pilot=entitlement` mode uses the same handoff key for read-only identity and repository inventory checks without running provider control, reserving a writer or starting a Cloud Agent. `CURSOR_REPOSITORY_ENTITLEMENT_VERIFIED` establishes that the exact repository appears in a complete user-key inventory, not that all create/write permissions, costs, or production readiness have been verified. A service-account inventory may legitimately be empty; require separately established repository access before any launch. #2008 prevention: do not infer repository denial from an unstructured HTTP 400 or retry it blindly; use the bounded typed evidence and retain reconciliation requirements for any attempted create.


### Universal Intelligence paired research replay statuses — research only (#2059)

These local codes belong to `v17/universal_intelligence_paired_replay.py`. They describe caller-supplied, **unattested** champion/challenger/settlement research and are not V17 terminal-reducer, sportsbook, fitted-scorer, or production publication codes. Even successful descriptive metrics are not proof of a fitted challenger advantage.

| Code | Owning lane/stage | Meaning | Rank eligible? |
|---|---|---|---|
| `PAIR_REPLAY_INPUT_INVALID` | Intelligence shadow replay | Trial input is not a bounded list/tuple | No |
| `PAIR_REPLAY_MINIMUM_N_INVALID` | Intelligence shadow replay | A caller tries to weaken the minimum descriptive sample | No |
| `REPLAY_RECORD_INVALID` | Intelligence shadow replay | Nonrecord trial cannot be reconciled | No |
| `REPLAY_EXACT_IDENTITY_MISMATCH` | Intelligence shadow replay | Sport, event, market, period, selection, exact line or direction differs | No |
| `REPLAY_DUPLICATE_THESIS` | Intelligence shadow replay | Same exact event/market thesis repeated in one replay | No |
| `REPLAY_TIME_LEAKAGE_OR_MISMATCH` | Intelligence shadow replay | Forecast/feature timing is post-start, settlement before start, or event start differs | No |
| `REPLAY_NOT_HOLDOUT` | Intelligence shadow replay | Any input is not labeled HOLDOUT; label itself is not independent proof | No |
| `REPLAY_MISSING_IMMUTABLE_RECEIPT` | Intelligence shadow replay | A forecast claims no preevent prediction ID | No |
| `REPLAY_FORECAST_RECEIPTS_NOT_INDEPENDENT` | Intelligence shadow replay | Champion and challenger use the same purported receipt | No |
| `REPLAY_MODEL_PROVENANCE_MISSING` | Intelligence shadow replay | Missing claimed model-artifact identity | No |
| `REPLAY_MODEL_ARTIFACT_NOT_DISTINCT` | Intelligence shadow replay | Champion and challenger claim the same artifact | No |
| `REPLAY_FITTED_CHECKSUM_MISSING_OR_INVALID` | Intelligence shadow replay | Either alleged fitted artifact lacks an exact 64-character lowercase SHA-256 payload checksum; registry labels alone cannot establish independent model bytes | No |
| `REPLAY_FITTED_ARTIFACT_BYTES_NOT_DISTINCT` | Intelligence shadow replay | Champion and challenger claim the same immutable fitted payload checksum despite distinct artifact IDs, model versions or training-source hashes | No |
| `REPLAY_TRAINING_CUTOFF_UNVERIFIED` | Intelligence shadow replay | Training cutoff is missing/invalid or later than the forecast timestamp; descriptive historical pairing cannot be accepted | No |
| `REPLAY_PROBABILITY_PACKAGE_INVALID` | Intelligence shadow replay | Invalid scalar probability/lower-bound ordering | No |
| `REPLAY_SETTLEMENT_INVALID` | Intelligence shadow replay | Settled result is not a binary WIN/LOSS for the exact thesis | No |
| `REPLAY_UNSETTLED_OR_VOID` | Intelligence shadow replay | Outcome not final or explicitly void/push | No |
| `REPLAY_CANDIDATE_UNVERIFIED` | Intelligence shadow replay | Matched descriptive trial, still unauthenticated input | No |
| `NOT_ENOUGH_EVIDENCE` | Intelligence shadow replay | Too few eligible descriptive pairs; no model-improvement conclusion | No |
| `DESCRIPTIVE_SHADOW_METRICS_NOT_ATTESTED` | Intelligence shadow replay | Brier/log loss can be described for supplied rows, not independently validated or promotable | No |

Global invariants remain `V17_TERMINAL_REDUCER` sole publisher, `probability_publishable=false`, `can_execute=false`; no source grant, model artifact, or immutable prediction authenticity can be inferred from synthetic inputs.

## PropsMadness authenticated NFL browser-view research statuses

These failures belong only to the offline `propsmadness_nfl_account_view_adapter`. They do not grant account-data extraction, persistence, model-training, market-data, or probability authority.

| Code | Owning lane | Trigger condition | Model unavailable? |
| --- | --- | --- | --- |
| `PM_ACCOUNT_VIEW_TIMESTAMP_INVALID` | NFL account-view research | Capture timestamp missing, malformed, or timezone-naive | No |
| `PM_ACCOUNT_VIEW_SOURCE_INVALID` | NFL account-view research | Non-PropsMadness NFL URL, credential-bearing, malformed or unexpected query fields/aliases | No |
| `PM_ACCOUNT_VIEW_MARKET_CONFLICT` | NFL account-view research | Unsupported stat or conflicting selected market | No |
| `PM_ACCOUNT_VIEW_OPERATOR_CONFIRMATION_MISSING` | NFL account-view research | Operator has not asserted that the visible page was a signed-in account view | No |
| `PM_ACCOUNT_VIEW_INPUT_INVALID` | NFL account-view research | Empty, non-text, or oversized rendered browser view | No |
| `PM_ACCOUNT_VIEW_IDENTITY_UNRESOLVED` | NFL account-view research | Selected player label absent or malformed | No |
| `PM_ACCOUNT_VIEW_SECTION_MISSING` | NFL account-view research | No selected NFL player breakdown section | No |
| `PM_ACCOUNT_VIEW_SELECTED_MARKET_UNRESOLVED` | NFL account-view research | The selected player's visible detail block does not show the declared NFL statistic | No |
| `PM_ACCOUNT_VIEW_HISTORY_TABLE_INVALID` | NFL account-view research | Missing, ambiguous, malformed or oversized dated outcome table | No |
| `PM_ACCOUNT_VIEW_ROW_INVALID` | NFL account-view research | Missing fields, invalid dates/results/threshold, mismatched display direction, or result dated after capture | No |
| `PM_ACCOUNT_VIEW_DUPLICATE_GAME` | NFL account-view research | Same observed date/opponent appears twice in one selected player history | No |

This family is research-only; each failure preserves `probability_publishable=false` and `can_execute=false`. The chart comparison threshold is never a historical closing-line authority.

## PropsMadness NBA, MLB, WNBA account-view research statuses

These typed failures are emitted only by `propsmadness_other_sports_account_view_adapter`, never by governed fitted scorers. The same account-view timestamp validation code `PM_ACCOUNT_VIEW_TIMESTAMP_INVALID` from the NFL parser is reused.

| Code | Owner | Exact cause | Model unavailable? |
| --- | --- | --- | --- |
| `PM_MULTISPORT_SPORT_UNSUPPORTED` | Account-view research | Sport is not NBA, MLB or WNBA | No |
| `PM_MULTISPORT_MARKET_CONFLICT` | Account-view research | Unsupported stat or market URL contradicts requested stat | No |
| `PM_MULTISPORT_OPERATOR_CONFIRMATION_MISSING` | Account-view research | User-controlled signed-in view confirmation absent | No |
| `PM_MULTISPORT_INPUT_INVALID` | Account-view research | Missing or oversized rendered-view text | No |
| `PM_MULTISPORT_PLAYER_UNRESOLVED` | Account-view research | Player label missing or cannot be found near selected chart | No |
| `PM_MULTISPORT_SOURCE_INVALID` | Account-view research | Unallowlisted URL, duplicate query key, credential component or nonnumeric provider aliases | No |
| `PM_MULTISPORT_SECTION_MISSING` | Account-view research | Exact selected-sport breakdown section absent | No |
| `PM_MULTISPORT_HISTORY_TABLE_INVALID` | Account-view research | Chart table missing, duplicate, wrong header, empty or over limit | No |
| `PM_MULTISPORT_SELECTED_MARKET_UNRESOLVED` | Account-view research | Declared statistic does not match player detail label | No |
| `PM_MULTISPORT_ROW_INVALID` | Account-view research | Bad date/opponent/value/line, future completed result, or displayed comparison-side mismatch | No |
| `PM_MULTISPORT_DUPLICATE_GAME` | Account-view research | Duplicate date/opponent row within one player's chart | No |

These are synthetic-layout research contracts until verified against distinct real authenticated NBA, MLB and WNBA pages; none permits storage, training, market claims, probability publication or execution.

## NHL official boxscore player-game history research

These typed errors belong to the offline `nhl_player_box_outcome_research` adapter. They do not imply model capability or replace governing specialist failures.

| Code | Exact research condition | Model unavailable? |
| --- | --- | --- |
| `NHL_PLAYER_BOX_SCHEMA_INVALID` | Required official boxscore/side/player array missing | No |
| `NHL_PLAYER_BOX_IDENTITY_MISMATCH` | Official event ID, team identity or supplied schedule start conflicts | No |
| `NHL_PLAYER_BOX_NOT_FINAL_REGULAR_SEASON` | No final regular-season game / incorrect NHL season | No |
| `NHL_PLAYER_BOX_TIMESTAMP_INVALID` | Missing, invalid or timezone-naive source/capture time | No |
| `NHL_PLAYER_BOX_NOT_POSTGAME` | Source capture precedes claimed game start | No |
| `NHL_PLAYER_BOX_PLAYER_ID_INVALID` | Official player ID missing or nonpositive | No |
| `NHL_PLAYER_BOX_DUPLICATE_PLAYER` | A player occurs in more than one boxscore position/side | No |
| `NHL_PLAYER_BOX_STAT_INVALID` | Missing, negative, non-integer or excessive stat count | No |
| `NHL_PLAYER_BOX_STAT_CONTRADICTION` | Points differ from goals plus assists or saves exceed shots against | No |
| `NHL_PLAYER_BOX_NO_PLAYERS` | Final boxscore has no typed players | No |

This new path is **research-only**; `NHL_PUBLIC_API` remains `LICENSE_REVIEW_REQUIRED` for governed historical training. `can_execute=false`; no sportsbook lines or model probabilities are generated.

## V17 candidate-only recalibration research input failures

These are typed research-input rejections from `v17/refit_scheduler.py`, never model capability or Action failures. All preserve `can_execute=false`, `probability_publishable=false`; no champion/production mutation follows. The retrospective diagnostic is **not** an independent promotion holdout.

| Code | Owning lane | Condition | Rank eligible? |
|---|---|---|---:|
| `REFIT_PROPOSAL_TYPE_UNSUPPORTED` | V17 advisory refit scheduler | Proposal is not an exact RECALIBRATION_CHALLENGER. | No |
| `REFIT_PROPOSAL_SAFETY_INVALID` | V17 advisory refit scheduler | Proposal lacks mandatory nonpromotion or nonexecution safety flags. | No |
| `REFIT_PROPOSAL_IDENTITY_REQUIRED` | V17 advisory refit scheduler | Proposal ID or exact cohort key is missing. | No |
| `REFIT_EVIDENCE_FLOOR_INVALID` | V17 advisory refit scheduler | Requested fit/diagnostic event floor is below the candidate-only evidence minimum. | No |
| `REFIT_EVENT_OR_PREDICTION_ID_MISSING` | V17 advisory refit scheduler | Immutable prediction ID or official event ID is missing. | No |
| `REFIT_DUPLICATE_PREDICTION` | V17 advisory refit scheduler | One prediction ID occurs multiple times in the hydrated cohort. | No |
| `REFIT_COHORT_MISMATCH` | V17 advisory refit scheduler | Source forecast does not match the exact proposal cohort. | No |
| `REFIT_NOT_CALIBRATED_FORECAST` | V17 advisory refit scheduler | Frozen input probability is not attributed to calibrated_probability. | No |
| `REFIT_BINARY_SETTLEMENT_REQUIRED` | V17 advisory refit scheduler | Exact officially settled outcome is not a nonboolean binary 0/1. | No |
| `REFIT_MODEL_TIME_REQUIRED` | V17 advisory refit scheduler | Pregame model timestamp is missing, invalid or timezone naive. | No |
| `REFIT_EVENT_TIME_REQUIRED` | V17 advisory refit scheduler | Official event timestamp is missing, invalid or timezone naive. | No |
| `REFIT_SETTLEMENT_TIME_REQUIRED` | V17 advisory refit scheduler | Official settlement timestamp is missing, invalid or timezone naive. | No |
| `REFIT_TEMPORAL_IDENTITY_INVALID` | V17 advisory refit scheduler | Model timestamp is not strictly pregame or settlement precedes event. | No |
| `REFIT_EVENT_TIME_CONFLICT` | V17 advisory refit scheduler | Same official event ID has inconsistent event-start timestamps. | No |
| `REFIT_PROBABILITY_INVALID` | V17 advisory refit scheduler | Frozen calibrated forecast probability is not a finite number strictly between 0 and 1. | No |
| `REFIT_EVENT_SAMPLE_INSUFFICIENT` | V17 advisory refit scheduler | Chronologically distinct events fall below candidate-only train plus diagnostic floor. | No |
| `REFIT_MATURED_SAMPLE_INSUFFICIENT` | V17 advisory refit scheduler | Enough fully settled pre-cutoff training events or diagnostic events are unavailable. | No |


## Reviewer provider compatibility — owner-only read-only preflight

These failure codes preserve the pre-existing protected semantic-review gate. A
preflight GET validates only provider compatibility; it produces no QA receipt,
independent security PASS, merger authorization, probability or market order.
Recover only through authenticated protected-main workflow execution.

| Code | Owner / stage | Recovery class | Bounded safe context | Next action |
| --- | --- | --- | --- | --- |
| `REVIEWER_PREFLIGHT_OWNER_MAIN_REQUIRED` | Owner / QA preflight admission | EXTERNAL_AUTHORIZATION | GitHub event type and trusted main identity only | Dispatch owner-only diagnostic from protected main |
| `GEMINI_MODEL_INVALID` | QA reviewer / model selection | CONFIGURATION | Expected allowlisted model ID, never secret | Remove explicit stale model variable or bind reviewed stable model |
| `REVIEWER_PREFLIGHT_CREDENTIAL_MISSING` | QA environment / preflight | PROVIDER_CREDENTIAL | Credential present/missing boolean only | Restore existing scoped QA provider credential |
| `REVIEWER_PREFLIGHT_MODEL_CAPABILITY_UNVERIFIED` | QA provider / metadata GET | PROVIDER_CONFIGURATION | Model identity and `generateContent` supported boolean only | Verify project entitlement and exact supported method |
| `PROVIDER_MODEL_UNAVAILABLE` | QA provider / review | PROVIDER_CONFIGURATION | Structured Google NOT_FOUND for API version/method; no response text or keys | Use owner-approved model selection and a fresh independent exact-head review |
| `HTTP_404` | QA provider / review or preflight | DIAGNOSE | Fixed allowlisted endpoint label and HTTP status only | Attribute endpoint/model/credential; do not infer model retirement or semantic REJECT |
| `REVIEWER_CLI_ARGUMENT_INVALID` | QA workflow / preflight entrypoint | CONFIGURATION | Argument shape only | Invoke `--preflight` or normal review through trusted workflow |

A structured model failure may allow the existing reviewer fallback mechanism,
but only a genuine independent semantic PASS on the exact source SHA qualifies as
security evidence. A prior signed REJECT remains binding at that SHA.


## Reviewer model discovery — bounded credential-scoped candidates

No new QA App check, merge gate, approval, spending limit, or probability output
is created by model discovery. The credential-scoped GET lists provider models;
only stable, exact, approved family IDs are eligible. The model-ID allowlist is
anchored (including end of string), and the reviewer logs selected/unavailable
model IDs only, never prompts, API keys, raw response data, or URLs. At most
three approved candidates are attempted, only after typed
`PROVIDER_MODEL_UNAVAILABLE`; a substantive REJECT/malformed answer is terminal.

| Typed code | Owner / stage | Recovery class | Bounded safe context | Required next action |
| --- | --- | --- | --- | --- |
| `REVIEW_MODEL_CATALOG_INVALID` | QA provider selection / GET models | FAIL_CLOSED | Provider label and invalid shape only | Repair provider response contract; do not guess from static models |
| `REVIEW_MODEL_CATALOG_PAGINATION_REQUIRED` | QA provider selection / GET models | FAIL_CLOSED | Provider label and nonempty next-page boolean only | Add governed bounded pagination before using incomplete catalog |
| `REVIEWER_PREFLIGHT_NO_AVAILABLE_MODEL` | QA owner-only preflight | PROVIDER_CONFIGURATION | Provider/model readiness labels only | Verify existing credential entitlement or approved model availability |
| `PROVIDER_MODEL_UNAVAILABLE` | QA provider model availability | PROVIDER_CONFIGURATION | Reviewed exact model ID only | Try next approved credential-listed model within same provider; after bounded exhaustion retain existing authenticated owner fallback |
| `GEMINI_MODEL_INVALID` / `CLAUDE_MODEL_UNAPPROVED` | QA reviewer / configured model | FAIL_CLOSED | Sanitized model pattern failure only | Correct explicitly unapproved variable via governed trust-root change |

The optional `WOW_QA_GEMINI_MODEL`/`WOW_QA_CLAUDE_MODEL` preference
is honored only when listed under the credential and approved family.
A failed transient model catalog GET may use a short *static approved*
candidate list for normal review; owner preflight has `strict=True` and
may report `PROVIDER_READY` only with real live catalog proof.
A valid empty catalog, malformed listing, authentication failure, or
partial paginated listing cannot be treated as approved availability.
Changing source invalidates prior owner review; no code may forge the
current-head approval or a signed independent semantic PASS.

## D1 certification replay split-metadata integrity (NHL #1349)

| Code | Owning lane/stage | Exact condition | Rank eligible? |
|---|---|---|---:|
| `CANDIDATE_PARTITION_METRICS_MISMATCH` | team/event certification replay (read-only) | Persisted fitted D1 train/calibration/test partitions disagree with candidate `validation_metrics.train_n/calibration_n/test_n`, or partial/malformed fitted split metrics are supplied. A historical source-review or replay receipt cannot override the discrepancy; retain the candidate as immutable, fail the replay and require a new verified candidate. | No |



## NCAAB current-event schedule identity (#2550)

Discovery-only failure codes; they do not authorize fitted probabilities or publication. An unresolved row stays `EVENT_IDENTITY_UNRESOLVED` and `can_execute=false`.

| Typed code | Owning lane | Recovery class | Rank eligible? |
| --- | --- | --- | --- |
| `NCAAB_EVENT_TIME_INVALID` | NCAAB identity | INPUT_INVALID | No |
| `NCAAB_PROVIDER_TEAM_ALIAS_INVALID` | NCAAB identity | INPUT_INVALID | No |
| `NCAAB_PROVIDER_TEAM_ALIAS_MISSING` | NCAAB handoff | SOURCE_INCOMPLETE | No |
| `NCAAB_CANONICAL_EVENT_NOT_FOUND` | NCAAB identity | SOURCE_MISMATCH | No |
| `NCAAB_CANONICAL_EVENT_AMBIGUOUS` | NCAAB identity | SOURCE_AMBIGUOUS | No |
| `NCAAB_CANONICAL_EVENT_ID_MISSING` | NCAAB handoff | SOURCE_MALFORMED | No |
| `NCAAB_CANONICAL_SERVER_HYDRATION_UNAVAILABLE` | NCAAB team-event bridge | SOURCE_UNAVAILABLE (no authoritative event/history producer) | No |
| `NCAAB_SCHEDULE_SOURCE_NOT_READY` | NCAAB source | SOURCE_NOT_READY | No |
| `NCAAB_SCHEDULE_SOURCE_UNAVAILABLE` | NCAAB source | SOURCE_UNAVAILABLE | No |
| `NCAAB_SCHEDULE_SOURCE_RATE_LIMITED` | NCAAB source | TRANSIENT | No |
| `NCAAB_SCHEDULE_SCHEMA_DRIFT` | NCAAB source | SOURCE_MALFORMED | No |

## Simple V1 deterministic delivery re-entry

These are read-only delivery **decisions**, not fitted-model failure substitutes,
approval checks, or new release gates. Only the trusted QA App on the exact SHA
can create independent review evidence. A prior signed semantic REJECT is binding
on that SHA even when a later attempt produces a provider HOLD.

| Decision / typed reason | Owner / stage | Recovery class | Safe context | Required next action |
| --- | --- | --- | --- | --- |
| `SEMANTIC_REJECT_SAME_SHA` | Independent QA / PR continuation | CODE_REPAIR | QA App ID, exact PR/SHA, signed check title | Repair findings on a new source SHA, then independent review |
| `REVIEWER_MODEL_REPAIR` | QA provider / preflight | PROVIDER_CONFIGURATION | Explicit typed model-unavailable reason, no response body | Verify supported model and authorized credential, then obtain a new signed review |
| `REVIEWER_PROVIDER_DIAGNOSIS` | QA provider / preflight | PROVIDER_CONFIGURATION | Ambiguous bare HTTP 404 only | Prove endpoint, model and credential scope with authorized preflight before any reviewer retry |
| `REVIEWER_AUTH_OR_QUOTA_REPAIR` | QA provider / preflight | PROVIDER_CONFIGURATION | Typed provider credit / 401, no credentials or billing data | Repair existing entitlement or credential without new vendor/spend |
| `REVIEWER_TRANSIENT_OUTAGE` | QA provider / review | TRANSIENT | Bounded 429/5xx/transport code only | One bounded retry after provider recovery, never on signed REJECT |
| `OWNER_REVIEW_REQUIRED` | Owner / protected release | EXTERNAL_AUTHORIZATION | Exact PR/SHA and established owner-fallback reason | Authenticated independent owner review where policy allows, then fresh exact-head QA |
| `INDEPENDENT_QA_NOT_ACCEPTED` | Independent QA / PR continuation | FAIL_CLOSED | Unknown/invalid/missing definitive review evidence | Diagnose signed QA receipt; no automatic override |
| `EVIDENCE_PENDING` | Engineering controller / PR continuation | RETRY_ON_NEW_EVIDENCE | Missing/pending exact-head QA check | Re-enter on signed QA App check or explicit authorized owner dispatch |

The existing controller performs no automatic protected merge, no semantic
self-approval, no live betting and no unbounded provider retry. Production DONE
requires authentic merged/live/verified SHA parity, healthy route and persisted
business result; a green workflow is not proof of production delivery.

## NBA season-boundary and fitted-calibrator RPC integrity (2026-11-04)

These pre-existing detail failures remain in the NBA hydration / calibrated-specialist lane. They cannot become a fitted probability, and do not grant any release authority.

| Canonical detail code | Owning lane/stage | Exact condition | Recovery class | Rank eligible? |
|---|---|---|---|---|
| `ESPN_RECENT_WINDOW_GAP_NOT_COVERED` | NBA current-season SportsDataverse/ESPN hydration | For the **current NBA ending-year season only**, the permitted 14-day ESPN supplement cannot cover the complete gap from the persisted canonical corpus. A completed preceding season must never trigger this code. | DATA_SOURCE_COVERAGE | No |
| `NBA_CERTIFIED_CALIBRATOR_INVALID` | NBA fitted specialist certified-calibrator RPC | RPC row missing nested mapping `artifact_payload` or containing a legacy flat outer `artifact_type` that would bypass digest verification; reject even if declared digest/ID appear to match certification. | CODE_REPAIR | No |

## Offline MLflow/Evidently research-receipt preflight (incident #2536)

Read-only research diagnostics only: the codes below have **no probability rank eligibility**, no model-certification significance, and never substitute for a scorer error. Only research manifest validation and local reporting emit them. A reported hold cannot be repaired with an odds-derived or heuristic prediction; preserve original candidate artifacts and source bytes.

| Code | Owning lane/stage | Condition and recovery class | Rank eligible? |
|---|---|---|---:|
| `RESEARCH_MANIFEST_UNREADABLE` | V17 research telemetry / local receipt preflight | Manifest missing or not valid JSON. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_MANIFEST_INVALID` | V17 research telemetry / local receipt preflight | Missing model-family or sport identity. Recovery: `CODE_REPAIR`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_FILE_MANIFEST_INVALID` | V17 research telemetry / local receipt preflight | Relative path or SHA256 declaration is invalid. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_FILE_OUTSIDE_ROOT` | V17 research telemetry / local receipt preflight | Referenced source escapes research workspace. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_FILE_UNREADABLE` | V17 research telemetry / local receipt preflight | Source or artifact bytes cannot be read. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_FILE_SHA256_MISMATCH` | V17 research telemetry / local receipt preflight | Actual file bytes differ from pinned expected hash. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_SOURCE_SNAPSHOTS_MISSING` | V17 research telemetry / local receipt preflight | No source archive files are provided. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_SOURCE_SNAPSHOT_DUPLICATE` | V17 research telemetry / local receipt preflight | Duplicate source archive path in manifest. Recovery: `CODE_REPAIR`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_PREDICTIONS_UNREADABLE` | V17 research telemetry / local receipt preflight | Predictions CSV cannot be read. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_PREDICTION_SCHEMA_INVALID` | V17 research telemetry / local receipt preflight | Required per-event columns missing. Recovery: `CODE_REPAIR`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_COHORT_EMPTY` | V17 research telemetry / local receipt preflight | No original fitted predictions available. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_EVENT_IDENTITY_MISSING_OR_DUPLICATE` | V17 research telemetry / local receipt preflight | Missing or repeated official event identity. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_SPLIT_UNKNOWN` | V17 research telemetry / local receipt preflight | Unexpected HOLDOUT or FORWARD partition value. Recovery: `CODE_REPAIR`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_SPLIT_MISSING` | V17 research telemetry / local receipt preflight | Either HOLDOUT or FORWARD split missing. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_PREDICTION_OR_LABEL_INVALID` | V17 research telemetry / local receipt preflight | Nonfinite/out-of-range probability or nonbinary settlement. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_TIMESTAMP_INVALID` | V17 research telemetry / local receipt preflight | Invalid, naive, or overflowing timestamp. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_CUTOFF_OR_SETTLEMENT_INVALID` | V17 research telemetry / local receipt preflight | Forecast not strictly pre-start or label before start. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_SPLIT_CHRONOLOGY_OVERLAP` | V17 research telemetry / local receipt preflight | Holdout event chronology overlaps forward cohort. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_LABEL_LEAKAGE` | V17 research telemetry / local receipt preflight | Holdout labels available after first forward forecast. Recovery: `EVIDENCE_PENDING`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_OUTPUT_ROOT_INVALID` | V17 research telemetry / local receipt preflight | Reports target input-root or tracking-root. Recovery: `CODE_REPAIR`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_OUTPUT_OVERLAPS_INPUT` | V17 research telemetry / local receipt preflight | Reports would overwrite pinned source, predictions, manifest, or artifact. Recovery: `CODE_REPAIR`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_TRACKING_OVERLAPS_OUTPUT` | V17 research telemetry / local receipt preflight | Local tracking and report trees nest recursively. Recovery: `CODE_REPAIR`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_OUTPUT_ROOT_NOT_EMPTY` | V17 research telemetry / local receipt preflight | Report destination contains previous or unrelated files. Recovery: `CODE_REPAIR`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `RESEARCH_MLFLOW_OR_EVIDENTLY_NOT_INSTALLED` | V17 research telemetry / local receipt preflight | Optional reporting dependency unavailable; no receipt generated. Recovery: `PROVIDER_CONFIGURATION`; investigate the exact files/environment, then use a new distinct output directory. | No |
| `NHL_STARTER_RECEIPTS_INCOMPLETE` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | Provider receipts are not exactly two, or a receipt lacks identity, snapshot id, 64-hex payload hash, timezone-aware times or required fields. Recovery: `SOURCE_AUTHORITY_CONFLICT`; re-acquire both official receipts server-side. Not a fitted-model capability error. | No |
| `NHL_STARTER_SOURCE_NOT_OFFICIAL` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | A starting-goalie receipt does not carry official source authority. Aggregators and caller-supplied strings cannot confirm a starter. Recovery: `SOURCE_AUTHORITY_CONFLICT`. Not a fitted-model capability error. | No |
| `NHL_STARTER_PROVIDERS_NOT_INDEPENDENT` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | The two receipts share a source id, provider family, snapshot id or payload hash; syndicated or duplicated evidence is one provider. Recovery: `SOURCE_AUTHORITY_CONFLICT`; obtain a genuinely independent official provider. Not a fitted-model capability error. | No |
| `NHL_STARTER_EVENT_IDENTITY_MISMATCH` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | Official event id, home team or away team differs between the two receipts. No neighboring-event substitution. Recovery: `SOURCE_AUTHORITY_CONFLICT`. Not a fitted-model capability error. | No |
| `NHL_STARTER_START_TIME_DISAGREEMENT` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | Scheduled start times differ by more than 60 seconds. Recovery: `SOURCE_AUTHORITY_CONFLICT`; re-read the official schedule. Not a fitted-model capability error. | No |
| `NHL_STARTER_VERIFICATION_WINDOW` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | Evidence is not strictly before scheduled start, is older than 90 minutes before start, or evaluation is at or after start. Recovery: `WAIT_FOR_EVIDENCE`; re-collect inside the pregame window. Not a fitted-model capability error. | No |
| `NHL_STARTER_EVIDENCE_STALE` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | Evidence is older than 24 hours at evaluation time or timestamped in the future. Recovery: `WAIT_FOR_EVIDENCE`. Not a fitted-model capability error. | No |
| `NHL_STARTER_GOALIE_CONFLICT` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | The two official providers name different goalie identities for the same side. HOLD; never choose a provider to resolve. Recovery: `SOURCE_AUTHORITY_CONFLICT`. Not a fitted-model capability error. | No |
| `NHL_STARTER_GOALIE_MISSING` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | A receipt lacks a goalie identity for home or away. Recovery: `WAIT_FOR_EVIDENCE`. Not a fitted-model capability error. | No |
| `NHL_STARTING_GOALIE_NOT_CONFIRMED` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | A provider reports the goalie as projected, expected, participating, or otherwise not a confirmed starter. Gamecenter participation is not starting confirmation. Recovery: `WAIT_FOR_EVIDENCE`. Not a fitted-model capability error. | No |
| `NHL_STARTER_SOURCE_NOT_TRUSTED` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | The receipt's provider is absent from the server-owned trusted-provider registry, is not registered as OFFICIAL, or the receipt's declared provider family disagrees with the registry. Authority is never read from receipt fields. Recovery: `WAIT_FOR_EVIDENCE` / source-rights decision. Not a fitted-model capability error. | No |
| `NHL_STARTER_ATTESTATION_INVALID` | NHL starting-goalie two-provider confirmation (`v17/nhl_starter_goalie_confirmation.py`) | The receipt lacks a valid server attestation (HMAC-SHA256 under the server-held key), was edited after signing, or the attestation key is unavailable. Recovery: `WAIT_FOR_EVIDENCE` through the server-owned acquisition path. Not a fitted-model capability error. | No |
| `NHL_SOURCE_RIGHTS_HOLD` | NHL append-only source re-ingest (`v17/nhl_source_reingest.py`) | Live persistence of NHL schedule/result rows is held until an explicit source-rights approval (`WOW_NHL_SOURCE_RIGHTS_APPROVED` or authorized `rights_approved=True`). API reachability is not commercial training permission. Dry-run remains available. Recovery: `SOURCE_RIGHTS` decision by an independent rights owner; never scrape or invent rights. Not a fitted-model capability error. | No |
| `NHL_SOURCE_REINGEST_IN_PROGRESS` | NHL append-only source re-ingest lease (`wow_nhl_source_reingest_leases`) | Another season-scoped writer holds the re-ingest lease. Fail closed rather than racing append-only identities. Recovery: retry after the active lease expires or is released. Not a fitted-model capability error. | No |
| `NHL_SOURCE_TIMELINE_INCOMPLETE` / `SOURCE_TIMELINE_SCHEDULE_COVERAGE_INCOMPLETE` | NHL fitted timeline receipt (`v17/nhl_fitted_specialist.py`) | Settled V2 rows do not exactly match the independently sourced schedule settled-ID set, or schedule digest/scheduled-events coverage is missing. A partial settled subset cannot self-attest `FULL_SEASON`. Recovery: re-acquire official schedule coverage including scheduled/unsettled games, then re-ingest. Not permission to fabricate history. | No |


## Offline prop source provenance (2026-11-30)

This is a model-training and V17 enrollment hold, not a scorer fallback. Artifact-authored VERIFIED / AUTHORIZED strings and fixture IDs are not source evidence. Only a trusted server-side verifier may bind the original feeder receipt, source-capture attestation, approved training/production rights, exact offer/settlement manifest, Parquet and feature hashes, and pregame timestamps. Missing verifier or any mismatch keeps the producer non-enrolled and non-rank-eligible.

| Code | Owning lane/stage | Condition and recovery class | Rank eligible? |
|---|---|---|---:|
| OFFLINE_PROP_SOURCE_PROVENANCE_UNVERIFIED | V17 offline prop trainer / enrollment | Feeder receipt lacks source provenance, or a trusted server-side verifier cannot independently authenticate source capture, model-training and production-use rights, no unresolved upstream rights, exact offer/settlement manifest and event/player/market/line binding, Parquet/feature hashes, and strictly pre-event capture timestamps. Recovery class: SOURCE_PROVENANCE_REVIEW; recover original source bytes and rights approval, then verify a new receipt before training or enrollment. | No |


## Frozen forward forecast serving (#1644 NCAAB, #1951 NCAAF)

Reported as `forward_capture_status` beside the bridge's own failure, which is unchanged (`NCAAB_CANONICAL_SERVER_HYDRATION_UNAVAILABLE` or `NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND`). Each code withholds the stored forecast. A served forecast is `MODEL_RESEARCH_ONLY_HOLD` / `MODELED_HELD`: uncertified, unpublished, unranked, `can_execute=false`.

| Typed code | Condition | Recovery class | Rank eligible? |
| --- | --- | --- | --- |
| `FORWARD_CAPTURE_SERVING_UNAVAILABLE` | The read-only serving module cannot be imported. | TOOLING | No |
| `FORWARD_CAPTURE_SERVING_FAILED` | Unexpected read-path exception; error type logged, no driver text returned. | TOOLING | No |
| `FORWARD_CAPTURE_STORE_UNAVAILABLE` | Forward-evidence store client or read failed. | TRANSIENT | No |
| `FORWARD_CAPTURE_REGISTRATION_UNAVAILABLE` | No single frozen EVALUATION registration of the expected model family. | SOURCE_PROVENANCE_REVIEW | No |
| `FORWARD_CAPTURE_NOT_FOUND` | The frozen candidate has no stored forecast for this event (for example a non-D1 opponent). | AWAIT_NEXT_CAPTURE | No |
| `FORWARD_CAPTURE_ARTIFACT_MISMATCH` | Stored sport, model version or checksum differs from the frozen registration. | SOURCE_PROVENANCE_REVIEW | No |
| `FORWARD_CAPTURE_AUTHORITY_INVALID` | A publication, ranking or execution flag on the stored row is not explicitly false. | SOURCE_PROVENANCE_REVIEW | No |
| `FORWARD_CAPTURE_EVENT_TIME_INVALID` | Request start time missing, malformed or timezone-naive. | INPUT_INVALID | No |
| `FORWARD_CAPTURE_EVENT_NOT_PREGAME` | The event has started; a pregame forecast is never reused live. | TERMINAL | No |
| `FORWARD_CAPTURE_START_MISMATCH` | Request, capture and schedule start times differ by more than 30 minutes. | AWAIT_NEXT_CAPTURE | No |
| `FORWARD_CAPTURE_CHRONOLOGY_INVALID` | Capture time is missing, in the future, or not before the event start. | SOURCE_PROVENANCE_REVIEW | No |
| `FORWARD_CAPTURE_IDENTITY_SOURCE_UNAVAILABLE` | The NCAAB schedule that links team names to captured team ids could not be read. | TRANSIENT | No |
| `FORWARD_CAPTURE_TEAM_IDENTITY_MISMATCH` | Ordered home/away teams cannot be proven, including a home/away swap after capture. | SOURCE_MISMATCH | No |
| `FORWARD_CAPTURE_HISTORY_STALE` | Either team has played since the capture, so its features are out of date. | AWAIT_NEXT_CAPTURE | No |
| `FORWARD_CAPTURE_PROBABILITIES_INVALID` | Stored probabilities are missing, out of domain or not normalized. | SOURCE_PROVENANCE_REVIEW | No |
| `FORWARD_CAPTURE_BOUND_UNAVAILABLE` | The reviewed lower-bound calibrator is not ACTIVE or the capture carries no bound. | AWAIT_NEXT_CAPTURE | No |
| `FORWARD_CAPTURE_BOUND_EXCEEDS_PROBABILITY` | The frozen bin bound is above the forecast's own probability. The probability stays visible; only the bound is withheld (`lower_bound_status=WITHHELD_EXCEEDS_PROBABILITY`). | CALIBRATION_REVIEW | No |
| `FORWARD_CAPTURE_BOUND_MISMATCH` | Stored selected side or lower bound does not reproduce from the reviewed bins. | SOURCE_PROVENANCE_REVIEW | No |

## NCAAB certificate reader (#433)

Reported as `certificate_status` on every served NCAAB forecast, and added to `blockers` unless the answer is simply that no certificate exists. None of these codes hides, changes or publishes the stored forecast. Every row keeps `probability_publishable=false`, `rank_eligible=false` and `can_execute=false`.

| Typed code | Condition | Recovery class | Rank eligible? |
| --- | --- | --- | --- |
| `TEAM_EVENT_SPECIALIST_CERTIFICATION_READY` | The certificate matches this exact artifact, calibrator and input contract. Sets `model_probability_publishable`; the row is `MODEL_QUALIFIED_HOLD` until the final gates run. | FINAL_GATES | No |
| `TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED` | No active, publishable certificate. The normal state today. | INDEPENDENT_CERTIFICATION | No |
| `TEAM_EVENT_SPECIALIST_CERTIFICATION_REVOKED` | The newest certificate is revoked. Applies at once; only the no-certificate answer is cached. | INDEPENDENT_CERTIFICATION | No |
| `NCAAB_CERTIFICATE_IDENTITY_MISMATCH` | The certificate names another scope, specialist, model, artifact, feature schema, input contract or calibrator. See `certificate_mismatched_fields`. | SOURCE_PROVENANCE_REVIEW | No |
| `NCAAB_CERTIFICATE_NOT_YET_EFFECTIVE` | `certified_at` is in the future. | SOURCE_PROVENANCE_REVIEW | No |
| `NCAAB_CERTIFIED_PACKAGE_INVALID` | The certificate is valid but this game's package fails the shared rules. `CALIBRATED_PROBABILITY_BOUNDS_INVALID` means the probability is outside its reviewed range; the range is never widened to fit. | AWAIT_NEXT_CAPTURE, or Class C calibration review | No |
| `NCAAB_CERTIFICATE_READ_FAILED` | Unexpected reader exception; error type logged only. | TOOLING | No |

Codes from the shared certificate contract (`TEAM_EVENT_CERTIFICATION_*`, `TEAM_EVENT_INDEPENDENT_VERIFICATION_NOT_PASS`, `TEAM_EVENT_SPECIALIST_NOT_CERTIFIED`) and the frozen candidate read (`FORWARD_EVIDENCE_FROZEN_CANDIDATE_*`) pass through unchanged.

## Forward grade chronology audit (#3103, proposed)

These typed audit dispositions preserve all original selected grades in the restricted companion view; only PASS is included in the qualified grade projection. Do not reselect an older forecast or change raw timestamps.

| Code | Owning lane/stage | Condition and recovery class | Rank eligible? |
|---|---|---|---:|
| `START_TIME_CONFLICT` | V17 forward grade chronology audit | Capture and settlement disagree on event start; retain selected immutable row for audit. Recovery: SOURCE_PROVENANCE_REVIEW; reconcile official evidence and retain immutable original. | No |
| `IDENTITY_CONFLICT` | V17 forward grade chronology audit | Selected capture sport, league or model artifact version disagrees with frozen registration. Recovery: SOURCE_PROVENANCE_REVIEW; reconcile official evidence and retain immutable original. | No |
| `CHRONOLOGY_CONFLICT` | V17 forward grade chronology audit | Missing or contradictory source or record times; capture is not strictly before settlement start or settlement/retrieval precedes start. Recovery: SOURCE_PROVENANCE_REVIEW; reconcile official evidence and retain immutable original. | No |
| `AUTHORITY_CONFLICT` | V17 forward grade chronology audit | A required execution, publication or ranking flag is not explicitly false. Recovery: SOURCE_PROVENANCE_REVIEW; reconcile official evidence and retain immutable original. | No |

## NHL independent holdout acceptance (#3100, proposed)

| Code | Owning lane/stage | Condition and recovery class | Rank eligible? |
|---|---|---|---:|
| `NHL_HOLDOUT_REPLAY_PROOF_UNAVAILABLE` | NHL forward evidence scorecard / independent holdout | Configured NHL replay is absent, inactive, or the resolver rejected it; preserve native resolver reason. Recovery: SOURCE_PROVENANCE_REVIEW; no publication or certification. | No |
| `NHL_HOLDOUT_REPLAY_BOUND_UNAVAILABLE` | NHL forward evidence scorecard / independent holdout | The frozen bound calibrator or bins required for independent replay evaluation are absent. Recovery: SOURCE_PROVENANCE_REVIEW; no publication or certification. | No |
| `NHL_HOLDOUT_REPLAY_COMPLETE_COHORT_REQUIRED` | NHL forward evidence scorecard / independent holdout | The pinned original 1,226-game cohort is missing, incomplete, or contains duplicate event IDs. Recovery: SOURCE_PROVENANCE_REVIEW; no publication or certification. | No |
| `NHL_HOLDOUT_REPLAY_CHECK_FAILED` | NHL forward evidence scorecard / independent holdout | Independent full held-out cohort is not PASS, regardless of aggregate result or overlap. Recovery: SOURCE_PROVENANCE_REVIEW; no publication or certification. | No |
| `FORWARD_HOLDOUT_REPLAY_ROW_INVALID` | NHL forward evidence scorecard / independent holdout | Replay row shape or numerical outcome data are invalid. Recovery: SOURCE_PROVENANCE_REVIEW; no publication or certification. | No |

## NBA candidate link to its training data (#1950)

Reported by `nba_candidate_binding_producer` and, for the first code, by the certification replay. A written link is permanent, so each of these writes nothing.

| Code | Meaning | Recovery | Publication |
|---|---|---|---|
| `CANDIDATE_TRAINING_DATASET_HASH_MISMATCH` | The fit's `training_dataset_hash` cannot be rebuilt from the stored games: a score, source or feature value changed after the fit. | SOURCE_PROVENANCE_REVIEW, or refit | No |
| `CANDIDATE_CORPUS_EVENT_START_MISSING` | A training game has no tip time. The link covers tip times, so it waits until they are filled. | BACKFILL_SCHEDULED_START | No |
| `CANDIDATE_CORPUS_FEATURE_METADATA_MISSING` | A fitted game has no stored feature row to supply `as_of`. | RERUN_FEATURE_REPLAY | No |
| `CANDIDATE_CORPUS_GAME_ROW_INVALID` | A stored training game has a missing, malformed or contradictory field. | SOURCE_PROVENANCE_REVIEW | No |
