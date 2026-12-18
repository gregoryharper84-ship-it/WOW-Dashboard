# WOW-V17-ARCH-001 — Package A: Backend Independence (Batch 1)

Status: `SOURCE_PROPOSAL_DRAFT` — dependency audit, minimal source repairs, and deterministic tests are complete. Writer admission, protected release, live authorized scoring acceptance, and Independent Verification are pending.

- Repository: `gregoryharper84-ship-it/WOW-Dashboard`
- Board: `#1128` (handoff comment `7841689307`)
- AMRT: `#2078`
- Related lanes preserved without modification: `#718`, `#2817`, `#1021`, `#3242`, `#3244`, `#3245`
- Base commit (`main`): `d52d1893e90316ad176cf14108e4716c68c0b064`
- Proposal branch: `freebuff/wow-v17-arch-001-package-a-backend-independence-20261218`
- Safety invariants: `can_execute=false`, `DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true`, `V17_TERMINAL_REDUCER` is the sole terminal authority.

## 1. Preflight and ownership reconciliation

- `main` HEAD is `d52d1893e90316ad176cf14108e4716c68c0b064` (Merge #3178). Public read-only production evidence captured on 2026-12-18 shows the same `deployed_sha` on `GET https://wow-governed-probability-engine.onrender.com/health` and `/governance` (HTTP 200): `runtime_generation=V17_ACTIVE`, `can_execute=false`, `global_terminal_authority=V17_TERMINAL_REDUCER`, `governed_probability_capability=AVAILABLE`, 11/11 deployment gates PASS, `PROP_PROBABILITY` and `MLB_EVENT_PROBABILITY` lanes `AVAILABLE`.
- Open PR overlap was checked before edits. `#3244` and `#3245` own `artifacts/mcp-server/**` and MCP SQL. `#3242` owns engineering autonomy workflows. `#3243` owns scout handoff. None of those files are touched in this batch. This batch changes only engine runtime wrappers, the state ledger helper, observability logging, test files, and this document.
- Writer admission: per `AGENTS.md` and `docs/WOW_GOVERNANCE_V3_SINGLE_OWNER.md`, Freebuff cannot obtain a source writer lease; leases are granted only through the existing Engineering workflow to GitHub Actions workers. No authenticated Supabase, Render, or GitHub Actions write credential is available in this environment, so active `wow_writer_leases` rows and engineering incident state could not be read directly. The branch is an owner source-proposal from verified `main`; it is not merged or deployed. Exact native blocker: `WRITER_ADMISSION_NOT_OBTAINED_FREEBUFF_READ_ONLY_PROPOSAL_ONLY`.
- No production configuration, secrets, Render settings, Supabase policies, model promotions, or workflow files were changed. No new endpoint, worker, scheduler, controller, probability engine, or publication authority was created.

## 2. Root causes found and repaired (Batch 1)

### 2.1 Parallel COMPACT scoring lost the durable state context

- Root cause: startup hook order installs the durable state wrapper outside the bounded parallel row wrapper (`artifacts/wow-engine/v17/interactive_pick_parallel.py`). The state wrapper stores its active `RunContext` in a `ContextVar` (`v17/pick_request_state_runtime.py`). For `COMPACT` batches with more than one row and `WOW_INTERACTIVE_PROP_SCORE_WORKERS > 1`, the parallel wrapper submitted single-row scoring calls to a `ThreadPoolExecutor` without copying the caller context. Python does not propagate `ContextVar` values to new threads. Inside worker threads the installed state hooks (`v17/pick_request_state_hooks.py`) therefore saw `current_context() == None` and silently skipped `record_inputs_ready`, `record_model_outcome`, and `record_terminal_outcome`.
- Impact: on the primary multi-row COMPACT client path (Dashboard, MCP, OIDC auto-advance), durable rows lost explicit identity/hydration readiness evidence (`identity_verified_explicit=false`, `model_inputs_ready_explicit=false`) and downstream transitions were persisted as synthetic gap-fill instead of explicit evidence. A `PickRequestStatePersistenceError` raised inside a worker row was also caught by the parallel wrapper and converted into a HELD `ROW_SCORING_UNAVAILABLE` row (HTTP 200) instead of the typed `503 RECEIPT_SERVICE_UNREACHABLE` failure used by the serial path. No sporting probability, calibration, or terminal reducer semantics were changed.
- Repair:
  - `artifacts/wow-engine/v17/interactive_pick_parallel.py`: submit each row with `copy_context().run(...)`, and re-raise `PickRequestStatePersistenceError` instead of converting it to a row-level HELD outcome.
  - `artifacts/wow-engine/v17/pick_request_state_hooks.py`: attach a per-run-context `RLock` to the active `RunContext` and hold it around state-hook persistence. Parallel rows in one run serialize access to the shared run ledger and DB client without blocking unrelated requests.
- Regression proof: the two new integration tests below failed on unmodified source (worker rows saw `False` context and typed failure returned HTTP 200), then passed after the repair. Focused tests also cover copied context in the parallel wrapper, direct typed re-raise, shared-run persistence serialization, and the observability failure log. Explicit readiness flags and transitions are now recorded for parallel COMPACT rows, and a real database persistence failure returns HTTP 503 with `code=RECEIPT_SERVICE_UNREACHABLE`.

### 2.2 Critical route-hook installation failures were silently hidden

- Root cause: `artifacts/wow-engine/v17_observability.py` wrapped the whole critical hook-install block (hydration, parallel scoring, NFL identity boundary, durable state, run control, durable job queue, scout handoff queue) in `except Exception: pass`. One failing installer could silently disable all later backend-independence hooks with no log line.
- Repair: preserve historical fail-open startup behavior, but emit `WOW_V17_OBSERVABILITY_HOOK_INSTALL_FAILED can_execute=false` with the exception traceback through the module logger. A deterministic test injects a hook-install failure, checks the log record and traceback, and confirms the observability return contract is unchanged.

## 3. Workstream A — Dependency audit and classification

| Dependency | Classification | Evidence |
| --- | --- | --- |
| Custom GPT session and Action transport | Already independent for scoring; necessary only for the optional GPT client | `/score-pick-request`, `/score-team-event-request`, `/score-team-event`, `/score-prop`, daily snapshot and run-control routes execute in `api_ncaaf_acceptance:app` with backend bearer/OIDC auth. No route reads a ChatGPT session. New frozen-input test scores the same batch through Action-key, MCP-acceptance, and OIDC credentials and compares the exact JSON body. |
| Interactive OAuth authentication | Already independent for backend jobs; necessary only for interactive MCP user access | Backend auth chain is `WOW_ACTION_API_KEY` bearer, opt-in scoped MCP acceptance bearer, or allowlisted GitHub Actions OIDC (`github_actions_oidc.py`, `mcp_acceptance_auth.py`). Tests show expired interactive cookies/user JWTs are rejected and valid machine credentials still work with expired cookies present. MCP OAuth health-only constraints and `#2817` work are preserved; MCP files are untouched. |
| ChatGPT-specific request formats | Already independent in the critical scoring path; compatibility layer retained | `pick_request_runtime_core.py`, `pick_request_runtime.py`, state/queue modules, and team-event runtime use the canonical governed request schema. `v17/full_model_card_admission.py` keeps legacy `LIVE_GPT_ACTION_INVOCATION_BLOCKED` labels, but it has no production callers and is not on the scoring path. `preflight_full_model_prop_action_surface` in `v17/host_routing.py` is likewise not called by the scoring route. |
| AI-provider availability | Already independent | Scoring uses fitted statistical models, calibration publication, and `V17_TERMINAL_REDUCER`; Scout/Research handlers (`agent_runtime/scout_research.py`, `runner_scout_research.py`) are deterministic evidence summarizers. New AST test asserts 11 critical scoring/runtime modules import no OpenAI/Anthropic/Gemini/LiteLLM/Cohere/Ollama/Mistral SDK and contain no provider API host. Scoring tests run with provider API key env vars removed. |
| Manual scoring triggers | Removable for scheduled paths; already independent | Existing schedules cover daily snapshot (GitHub OIDC, 4x/day), nightly Multi-Scout (OIDC with token refresh), continuous intelligence (existing Action-key secret), post-slate grading (offline workflow), plus DB-leased backend workers. `workflow_dispatch` remains optional. Static-secret use in `wow-v17-continuous-intelligence.yml` and the manual `llp-action-gateway-production-canary.yml` is an existing credential choice, not a ChatGPT dependency; no workflow was changed. |
| Ephemeral execution state | Repaired where it affected durable evidence; durable stores reused | Durable Supabase state/queue modules exist (`wow_pick_request_runs`, `wow_pick_request_row_states`, `wow_pick_request_row_transitions`, `wow_pick_request_jobs`, daily async runs). Defect 2.1 lost state-hook context on parallel COMPACT scoring; fixed in this batch. GitHub Actions runners stay stateless. |
| Provider quotas and session expiration | Necessary external constraint; handled fail-closed | Sports-data provider failures become typed HELD/REJECTED outcomes without fabricated probabilities. Nightly OIDC wrapper refreshes tokens on 401 and bounds transient retries. OIDC credential expiry fails closed (tested). Provider quotas remain externally blocked. |

## 4. Workstream B — Independent scoring API status

The canonical backend service remains `artifacts/wow-engine/api_ncaaf_acceptance.py` (`uvicorn api_ncaaf_acceptance:app`); no competing engine, endpoint, or publication authority was added.

- Machine authentication: existing Action bearer (`WOW_ACTION_API_KEY`); opt-in scoped MCP acceptance credential (`WOW_MCP_ACCEPTANCE_AUTH_ENABLED=1`, `WOW_MCP_ACCEPTANCE_API_KEY`, exact path allowlist, required `X-WOW-MCP-Acceptance: V17_MCP_ACCEPTANCE_ONLY` marker); allowlisted GitHub Actions OIDC on `/score-pick-request`, `/score-team-event-request`, `/v17/prediction-receipts/lookup`, and daily snapshot routes. Unauthorized requests fail closed with 401/403.
- Exact identity: canonical event/player/stat/line/direction fields are validated by `_validate_evidence` and NFL identity boundary; conflicts fail closed.
- Idempotency and correlation: deterministic `request_id`/row-key durable state, receipt reuse, and DB-leased resumable run control remain authoritative.
- Artifact and calibration resolution: existing fitted specialist and artifact route lookup; missing/uncertified artifacts terminate as typed `MODEL_UNAVAILABLE` HELD rows with no probability (tested).
- Freshness: `_validate_evidence` rejects started events, non-pregame captures, future captures, and non-pregame source timestamps before scoring (tested with stale event input).
- Typed failure preservation: persistence failures return `503 RECEIPT_SERVICE_UNREACHABLE`; scorer failures keep typed terminal codes (regression tests pass).
- Immutable forecast/receipt persistence and terminal disposition: existing `wow_predictions` ledger and `V17_TERMINAL_REDUCER` remain unchanged and authoritative.
- Not yet proven live: a real authorized backend scoring request with real fitted specialist output, receipt reconciliation, and Independent Verification requires authorized credentials and writer/release admission that this environment lacks.

## 5. Workstream C — Specialist capability matrix

Observed from public read-only `/health` and `/governance` at deployed SHA `d52d1893e90316ad176cf14108e4716c68c0b064` on 2026-12-18. Values are reported as observed; nothing was promoted or manufactured.

| Sport | Team-event bridge | Certification status | Artifact present | Scorer resolvable | Calibration mode | Readiness | Blockers (observed) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| MLB | `V17_MLB_TEAM_EVENT_BRIDGE` | `CERTIFIED` (`CERTIFIED_OPERATIONAL`) | yes | yes | `BRIDGE_OWNED` | `READY` / `request_scoring_path_ready=true` | none |
| NFL | `V17_NFL_TEAM_EVENT_BRIDGE` | `CANDIDATE_REGISTERED_UNCERTIFIED` (runtime champion `PASS` / `NFL_ACTIVE_PROMOTED_CHAMPION_PROVEN`) | yes | yes | `BRIDGE_OWNED_CHAMPION` | `READY` / `request_scoring_path_ready=true` | none |
| NBA | `V17_NBA_TEAM_EVENT_BRIDGE` | `CANDIDATE_REGISTERED_UNCERTIFIED` | yes | yes | `UNAVAILABLE` | `REGISTERED_NOT_READY` | `NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` |
| WNBA | `V17_WNBA_TEAM_EVENT_BRIDGE` | `CANDIDATE_REGISTERED_UNCERTIFIED` | no | yes | `REQUEST_SUPPLIED_CERTIFIED_ARTIFACT` | `REGISTERED_NOT_READY` | `TEAM_EVENT_MODEL_ARTIFACT_NOT_RESOLVABLE`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` |
| NCAAF | `V17_NCAAF_TEAM_EVENT_BRIDGE` | `CANDIDATE_REGISTERED_UNCERTIFIED` | no | yes | `UNAVAILABLE` | `REGISTERED_NOT_READY` | `TEAM_EVENT_MODEL_ARTIFACT_NOT_RESOLVABLE`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` |
| NCAAB | `V17_NCAAB_TEAM_EVENT_BRIDGE` | `CANDIDATE_REGISTERED_UNCERTIFIED` | no | yes | `UNAVAILABLE` | `REGISTERED_NOT_READY` | `TEAM_EVENT_MODEL_ARTIFACT_NOT_RESOLVABLE`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` |
| NHL | `V17_NHL_TEAM_EVENT_BRIDGE` | `CANDIDATE_REGISTERED_UNCERTIFIED` | no | yes | `REQUEST_SUPPLIED_CERTIFIED_ARTIFACT` | `REGISTERED_NOT_READY` | `TEAM_EVENT_MODEL_ARTIFACT_NOT_RESOLVABLE`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` |
| SOCCER | `V17_SOCCER_TEAM_EVENT_BRIDGE` | `CANDIDATE_REGISTERED_UNCERTIFIED` | no | yes | `REQUEST_SUPPLIED_CERTIFIED_ARTIFACT` | `REGISTERED_NOT_READY` | `TEAM_EVENT_MODEL_ARTIFACT_NOT_RESOLVABLE`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` |
| TENNIS | `V17_TENNIS_TEAM_EVENT_BRIDGE` | `CANDIDATE_REGISTERED_UNCERTIFIED` | no | yes | `REQUEST_SUPPLIED_CERTIFIED_ARTIFACT` | `REGISTERED_NOT_READY` | `TEAM_EVENT_MODEL_ARTIFACT_NOT_RESOLVABLE`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` |
| MMA | `V17_MMA_TEAM_EVENT_BRIDGE` | `CANDIDATE_REGISTERED_UNCERTIFIED` | no | yes | `REQUEST_SUPPLIED_CERTIFIED_ARTIFACT` | `REGISTERED_NOT_READY` | `TEAM_EVENT_MODEL_ARTIFACT_NOT_RESOLVABLE`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` |
| PGA | not registered | `NOT_CERTIFIED` | no | no | `UNAVAILABLE` | `UNAVAILABLE` | `TEAM_EVENT_BRIDGE_NOT_REGISTERED`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` |
| BOXING | not registered | `NOT_CERTIFIED` | no | no | `UNAVAILABLE` | `UNAVAILABLE` | `TEAM_EVENT_BRIDGE_NOT_REGISTERED`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` |
| CRICKET | not registered | `NOT_CERTIFIED` | no | no | `UNAVAILABLE` | `UNAVAILABLE` | `TEAM_EVENT_BRIDGE_NOT_REGISTERED`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` |

Prop lane: `/governance` reports `PROP_PROBABILITY` `AVAILABLE`, 17 declared lanes, 13 cataloged sports, and `row_publication_requires_terminal_reducer=true`. Per-sport prop artifact, hydration, calibration, and terminal disposition detail is intentionally omitted from the public payload (`transport_contract.full_diagnostics_path=/v17/governance-detail` is protected). Without an authorized credential, those per-sport prop details were not read and remain unverified here. No training data, probabilities, calibration evidence, source permissions, or promotions were created.

## 6. Workstream D — Client interoperability

- WOW Dashboard proxy (`artifacts/api-server/src/routes/v17-proxy.ts`) keeps a separate dashboard access key (`X-Dashboard-Key` / `WOW_DASHBOARD_API_KEY`) and a server-held backend Action credential (`WOW_V17_BACKEND_API_KEY`); it forwards only `/host-contract`, `/capabilities`, `/score-pick-request`, and `/prediction-receipts/lookup` to the same backend. Not modified.
- MCP server and consent code (`artifacts/mcp-server/**`) are owned by active PRs `#3244`/`#3245` and were not modified. Existing `#2817` separation remains: interactive MCP/OAuth client access is distinct from the backend service credential and publication authority.
- GPT Action, MCP, and Dashboard consume the same canonical backend route. New deterministic test `test_identical_frozen_inputs_return_identical_results_across_machine_clients` proves Action-key, MCP-acceptance, and OIDC requests produce byte-identical JSON results on the same frozen input using a deterministic test specialist. Live comparison using a real fitted specialist is still required.

## 7. Workstream E — Autonomous backend operations

Existing infrastructure only; no new controller, worker service, scheduler, or paid resource:

- Existing scheduled workflows: daily snapshot OIDC (4 cron slots/day), nightly Multi-Scout OIDC with refresh/retry, continuous intelligence cycle, offline post-slate grading.
- Existing durable pick-request queue: `wow_pick_request_jobs`, atomic `wow_claim_pick_request_job` using `FOR UPDATE OF j SKIP LOCKED` and lease-expiry reclaim, 3600-second lease floor, maximum 5 consecutive failures with 15/30/60/120-second backoff, terminal stop that closes the run with typed reason.
- Existing daily async worker: DB-leased claims and completion/failure RPCs with lease recovery.
- Existing scout handoff queue remains feature-gated behind `WOW_SCOUT_ASYNC_HANDOFF_ENABLED`.
- Batch repair: hook-install failures are now logged instead of silently swallowed; parallel state context loss is fixed.

## 8. Workstream F — Resilience and acceptance coverage

| Required scenario | Coverage | Result |
| --- | --- | --- |
| GPT disconnected | New tests run the scoring route with no GPT/session environment; frozen-input test; AST check critical modules for AI SDK imports/hosts | PASS (deterministic) |
| Interactive OAuth session expired | `test_machine_credentials_do_not_depend_on_interactive_session`: expired cookie and expired user JWT rejected (401); valid Action/MCP credentials accepted with expired cookie present | PASS |
| AI provider unavailable | `frozen_scoring_app` removes OpenAI/Anthropic/Gemini/Google/Claude/LiteLLM keys; AST provider-import/host test | PASS |
| Invalid or expired machine credentials | `test_oidc_valid_invalid_and_expired_machine_credentials_fail_closed`; wrong Action/acceptance keys | PASS |
| Unauthorized scoring request | Same auth tests assert 401/403 and non-allowlisted path denial | PASS |
| Duplicate job delivery | SQL `SKIP LOCKED`, unique `request_id`, single RUNNING lease; retry/claim test; existing queue migration test | PASS (DB contract) |
| Worker restart | SQL reclaims expired RUNNING lease; existing daily async lease-recovery tests | PASS (deterministic contract; live Render restart not run) |
| Missing fitted artifact | New `test_missing_or_uncertified_fitted_artifact_holds_without_probability`; existing `test_missing_artifact_is_capability_blocked_not_pick_rejected` | PASS |
| Invalid model output | Existing `test_v17_pick_request_scorer_failure_semantics.py` and `test_prop_terminal_reducer_v2.py` malformed-package test | PASS |
| Stale inputs | New `test_stale_input_is_rejected_before_scoring_without_probability`; existing stale-slate reducer test | PASS |
| Failed certification | New missing/uncertified artifact HTTP test; production bridge blockers show `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` for uncertified sports | PASS (no bypass) |
| Terminal reducer HOLD | Existing `test_prop_terminal_reducer_v2.py` HOLD/market-hold/final-refresh tests | PASS |
| Database persistence failure | New `test_parallel_compact_scoring_preserves_typed_persistence_failure` forces a real `ROW_TABLE` upsert failure inside a parallel worker (HTTP 503 `RECEIPT_SERVICE_UNREACHABLE`); `test_parallel_row_persistence_failure_is_re_raised`; existing state-ledger typed failure test | PASS |
| Hook-install failure visibility and hook persistence serialization | New `test_observability_logs_hook_install_failure_and_keeps_fail_open_contract` and `test_persist_serializes_calls_for_shared_run_context` | PASS |
| Identical frozen inputs across supported clients | New frozen-input test comparing Action-key (GPT Action), MCP-acceptance, and OIDC bodies | PASS (deterministic test specialist; live fitted-specialist proof pending) |
| Existing certified model regression | Existing focused regression suite (see below) | PASS |

Commands executed from `artifacts/wow-engine` with the workspace venv:

- Pre-fix new tests: two parallel-state tests failed as expected (context `[False, False]`; typed persistence failure returned HTTP 200 with HELD rows).
- Post-fix new test file: `16 passed`.
- Focused regression suite (new tests plus `v17/test_interactive_pick_parallel.py`, `v17/test_pick_request_state_hooks.py`, `test_v17_github_oidc.py`, `test_mcp_acceptance_auth.py`, `test_pick_request_runtime.py`, `test_v17_pick_request_scorer_failure_semantics.py`, `test_prop_terminal_reducer_v2.py`, `v17/test_pick_request_state_runtime.py`, `v17/test_pick_request_run_control.py`, `v17/test_pick_request_durable_job_queue.py`, `v17/test_pick_request_durable_job_queue_installer.py`, `v17/test_pick_request_durable_job_queue_hardening.py`, `v17/test_pick_request_state_reliability_patch.py`, `v17/test_pick_request_run_control_hardening.py`, `tests/test_v17_daily_snapshot_oidc_bridge.py`, `tests/test_v17_daily_async_runner.py`, `test_v17_interactive_latency_telemetry.py`, `test_v17_mcp_oidc_auth_composition.py`): `169 passed`.
- `py_compile` passed on all changed Python files.

## 9. Changed files (this batch)

- `artifacts/wow-engine/v17/interactive_pick_parallel.py`
- `artifacts/wow-engine/v17/pick_request_state_hooks.py`
- `artifacts/wow-engine/v17_observability.py`
- `artifacts/wow-engine/tests/test_v17_backend_independence.py`
- `artifacts/wow-engine/v17/test_interactive_pick_parallel.py`
- `artifacts/wow-engine/v17/test_pick_request_state_hooks.py`
- `docs/wow/architecture/WOW_V17_ARCH_001_BACKEND_INDEPENDENCE_PACKAGE_A.md`

## 10. Remaining blockers and independent acceptance requirements

Exact native blockers in this environment:

- `WRITER_ADMISSION_NOT_OBTAINED_FREEBUFF_READ_ONLY_PROPOSAL_ONLY`: no writer lease or Engineering admission; `wow_writer_leases` / incident state not readable without Supabase/GitHub Actions credentials.
- `PROTECTED_RELEASE_NOT_AUTHORIZED`: no Render deploy or workflow execution was performed; deployed SHA remains `d52d1893e90316ad176cf14108e4716c68c0b064` and does not contain this batch.
- `LIVE_AUTHORIZED_SCORING_NOT_EXECUTED`: no real `WOW_ACTION_API_KEY`, MCP acceptance key, or authenticated `/v17/governance-detail` access in this environment; no live authorized scoring request, fitted-specialist probability, or receipt reconciliation was observed.
- `INDEPENDENT_VERIFICATION_PENDING`.

Independent acceptance requirements after authorized writer admission and protected release:

1. A real authorized backend scoring request succeeds without an interactive GPT session.
2. A fitted specialist produces authentic calibrated probability and calibrated lower bound.
3. Forecast, model, calibration, and terminal receipts reconcile in Supabase for the same request/row identity.
4. GPT Action and direct API produce matching results on identical frozen inputs with a real specialist (not only the deterministic test specialist).
5. Backend scheduled/durable jobs continue when GPT is unavailable.
6. Existing security, certification, publication gates, 11/11 governance gates, `can_execute=false`, and `V17_TERMINAL_REDUCER` terminal authority remain intact.
7. Independent Verification confirms the production result.
