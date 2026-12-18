# WOW-V17-ARCH-001-F — Specialist Model Restoration (Chunks F1/F2)

Status: **PROPOSAL ONLY — DRAFT PR, NOT MERGED, NOT DEPLOYED**
Date: 2026-12-18
Authority: `can_execute=false`; `V17_TERMINAL_REDUCER` remains the sole terminal authority.

## 1. Scope and coordination

- Preserves PR #3246 unchanged for protected release and independent acceptance.
- Reuses existing restoration capabilities and does not duplicate open work:
  - #3233: research evidence, trainer canary, postmortem.
  - #3147/#3226: research-only PRA and exact-line calibration.
  - #3200: NBA W3STD binding/storage.
  - #3234: NHL fitted specialist, pregame evidence assembler, parity.
- No production settings, credentials, leases, artifacts, probabilities, or receipts were written.
- Writer admission was not obtained, so implementation is proposal-only.

## 2. Chunk F1 — routing, artifact resolution, hydration, regression repairs

### NBA

- `v17/nba_server_hydration_install.py`
  - Records the real install state instead of relying on a static environment guess.
  - Adds `nba_hydration_producer_status()` and `record_nba_hydration_install_failure()`.
  - Producer availability requires both the exact owner grant and a bound producer; revoking the grant fails closed again.
- `v17/team_event_bridge_runtime.py`
  - `team_event_bridge_health()` now clears `NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE` only when the authorized producer is actually live.
  - Exposes `nba_hydration_producer` diagnostic state.
- `team_event_request_runtime.py`
  - Startup install failures are recorded so `/health` reports `NBA_HYDRATION_INSTALL_FAILED` instead of hiding the cause.
- `v17/nba_current_pregame_scorer.py`
  - Preserves native producer failure codes (for example `NBA_SCOREBOARD_HTTP_403`) instead of collapsing every hydration exception into `NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE`.
  - Caller-supplied features remain rejected.

### NCAAF

- `v17/team_event_bridge_runtime.py`
  - `score_ncaaf_team_event_request` no longer scores caller-supplied `features`.
  - It resolves the governed fitted artifact first, then scores only the server-owned snapshot via `ncaaf_event_feature_handoff.score_current_event_snapshot`.
  - The snapshot path verifies event identity, temporal leakage, immutable manifest digest, and post-snapshot current-context refresh.
  - It applies the active governed static calibrator and reports `calibrated_lower_bound=None` with `NCAAF_CERTIFIED_DYNAMIC_BOUND_NOT_AVAILABLE` until certified dynamic bounds exist.
  - Native artifact and calibrator failures stay typed (`MODEL_UNAVAILABLE`, `MODEL_SCORER_FAILED`, `MODEL_OUTPUT_INVALID`, `MODEL_INPUTS_INSUFFICIENT`) instead of collapsing to artifact-not-found.
  - Preserves the frozen forward forecast fallback only when the registry explicitly returns `NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND`.
- `ncaaf_fitted_provider.py`
  - Verifies `artifact_checksum` against the canonical SHA-256 of `artifact_payload`; mismatch raises `NCAAF_MODEL_ARTIFACT_CHECKSUM_MISMATCH`.
- `ncaaf_static_calibrator.py`
  - Requires a non-empty `calibrator_version`.
- `ncaaf_event_feature_handoff.py`
  - Preserves typed failure detail and returns calibrator metadata in the scored result.

### Readiness separation

- `v17/team_event_model_registry_audit.py`
  - Declares NCAAF and NHL fitted implementations and loaders without advertising module presence as artifact presence.
  - Adds `artifact_presence_policy` (`RUNTIME_PROBE_REQUIRED` for NCAAF/NHL).
- `v17/all_sport_capability_readiness.py`
  - NCAAF runtime probe requires both a prospectively certified publishable artifact and an active PASS static calibrator.
  - NHL runtime probe separates research-candidate availability from a certified serving artifact and matching receipt.
  - Base health keeps `model_artifact_present=false` until a runtime probe proves it; `fitted_implementation_present` is reported separately.
  - NCAAF hydration/calibration modes now reflect the server snapshot handoff and static calibrator with dynamic bounds pending.

## 3. Chunk F2 — training readiness, calibration evidence, acceptance prep

- `ncaaf_three_way_trainer.py`
  - Chronological 60/20/20 partitions remain disjoint.
  - Adds test metrics: raw/calibrated calibration bias, calibrated lower-bound mean, lower-bound reliability gap, and lower-bound ordering violations.
  - Rejects duplicate `official_event_id` rows with `NCAAF_TRAINING_EVENT_OVERLAP_DETECTED`.
  - Dataset hash binds `official_event_id`.
- `ncaaf_trainer.py`
  - `TrainingRow` accepts optional `official_event_id`, `label_settled_at`, `feature_row_id`, and `feature_source_manifest_sha256`.
  - Candidate training rejects duplicate event overlap and binds event identity plus snapshot/label provenance into the dataset hash.
- `ncaaf_candidate_training_runner.py`
  - Passes official event identity, settled-label timestamp, and feature snapshot identity into `TrainingRow`; persists the new validation metrics in research-only candidate rows.
- No artifact was promoted, no calibrator marked PASS, no probability made publishable.

## 4. Mandatory acceptance matrix

| Sport | Exact market family | Fitted artifact / calibrator | Sample sizes | Measured validation metrics | Evidence / status | Remaining typed blockers |
|---|---|---|---|---|---|---|
| MLB | Outright winner | Existing certified chain, unchanged | Pre-existing | Pre-existing | No change in this PR | None introduced |
| NFL | Full-game outright winner | Preflight recorded runtime `NFL_EVENT_LOGREG_PLATT_V1_5d603a873fbb`, calibration `NFL_PLATT_TIME_SPLIT_V1_5d603a873fbb` | Preflight `training_n=285` | Pre-existing | No regression; runtime probe preserved | `LIVE_GOVERNANCE_ACCEPTANCE` (unchanged) |
| NBA | Full-game winner | No promoted certified artifact in this proposal | Not trained | Not measured | Health/typed failure repair only | `NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE`, `NBA_DYNAMIC_BOUNDS_POLICY_NOT_APPROVED`; producer requires owner grant and capture evidence |
| NCAAF | Full-game outright winner | Artifact resolved only from governed registry; static calibrator required | Training/holdout metrics emitted by three-way trainer | Brier, log loss, baseline comparison, calibration bias, lower-bound reliability gap/ordering | Server snapshot scoring and typed failure path tested; no production artifact or live scoring executed | `NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND`, `NCAAF_CERTIFIED_CALIBRATOR_NOT_FOUND`, `NCAAF_CERTIFIED_DYNAMIC_BOUND_NOT_AVAILABLE`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE`; independent verification pending |
| NHL | Full-game moneyline including OT/SO | Research candidate separate from certified serving artifact | Pre-existing candidate lifecycle; no new fit | Pre-existing | Readiness separation only; scoring wiring owned by #3234 | `NHL_CERTIFIED_ARTIFACT_NOT_PROVEN`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE`; #3234 held on merge queue/ruleset |

## 5. Regression evidence

Local commands from `artifacts/wow-engine`:

```bash
/workspace/chats/a6ab09d116d145164f6af326/.venv/bin/python -m pytest -q \
  test_ncaaf_three_way_trainer.py test_ncaaf_trainer.py test_ncaaf_candidate_training_runner.py \
  tests/test_ncaaf_server_snapshot_bridge.py tests/test_v17_all_sport_capability_readiness.py \
  tests/test_nba_server_hydration_install.py test_ncaaf_fitted_provider.py \
  tests/test_v17_team_event_bridge_runtime.py test_ncaaf_event_feature_handoff.py \
  test_ncaaf_static_calibrator.py tests/test_v17_forward_capture_serving.py \
  tests/test_v17_ncaab_certificate_reader.py tests/test_v17_cross_lane_sirt_acceptance.py \
  tests/test_v17_scoring_stage_authority_regressions.py tests/test_v17_nba_current_pregame_scorer.py
# Result: 413 passed (includes the 396-test focused suite plus new regressions)
```

Exact hosted Ruff selectors passed on all changed Python files:
`ruff check --select E9,F63,F7,F82` → `All checks passed!`.
`python -m compileall` passed on all changed Python files.
The branch also includes merged `main` `58bae1abe971cccd80e24ed9a881e473bfff3afc` (PR #3246).

Additional focused suites also passed: `tests/test_nba_personnel_hydration.py`,
`tests/test_v17_multisport_team_event_bridges.py`, `tests/test_v17_all_sport_ml_discovery_parity.py`,
`tests/test_v17_sport_model_production_readiness.py`, `test_ncaaf_logistic_adapter.py`,
`test_ncaaf_static_calibrator.py`, `tests/test_v17_cross_sport_parity_repair.py`.

`py_compile` passed for every modified Python module.

## 6. Owner review resolution

- NCAAF chronological split now proves as-of label settlement:
  - `TrainingRow` carries `label_settled_at`, `feature_row_id`, and `feature_source_manifest_sha256`.
  - `ncaaf_candidate_training_runner.py` maps the governed game `result_source_timestamp` to `label_settled_at` and hashes the feature source manifest into `feature_source_manifest_sha256`.
  - `ncaaf_three_way_trainer.py` rejects missing/invalid label timestamps, labels not after kickoff, train labels settled at/after the first calibration event start, calibration labels settled at/after the first untouched-test event start, missing snapshot identity, and duplicate or missing `official_event_id`.
  - One event row carries both directions from its single label, so both directions stay in one partition; a duplicate event straddling a boundary is rejected.
  - Dataset hashes bind `official_event_id`, `feature_row_id`, `feature_source_manifest_sha256`, and `label_settled_at`.
  - Regression tests cover late-final labels, corrected labels, cutoff violations, duplicate/straddling events, missing snapshot identity, and hash sensitivity.
- NBA hydration review:
  - `tests/test_nba_server_hydration_install.py` isolates its raw bridge health test from the global readiness overlay installed by other test imports.
  - A new integration test installs the real producer, replays one actual eligible pregame capture, verifies `RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS`, `timestamp_attestation=VERIFIED`, and `source_snapshot_id`, then scores through the registered bridge and asserts the exact typed hold `NBA_INJURY_REPORT_NOT_CURRENT` (HTTP 422, `MODEL_INPUTS_INSUFFICIENT`, `model_invoked=false`, `can_execute=false`).
  - `tests/test_v17_all_sport_capability_readiness.py` proves an authorized producer never clears `request_scoring_path_ready` while `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE` remains.

## 7. Exact remaining blockers

- `WRITER_ADMISSION_NOT_OBTAINED_FREEBUFF_READ_ONLY_PROPOSAL_ONLY`
- `PROTECTED_RELEASE_NOT_AUTHORIZED`
- `LIVE_AUTHORIZED_SCORING_NOT_EXECUTED`
- `INDEPENDENT_VERIFICATION_PENDING`
- Per-sport blockers listed in the acceptance matrix.
- No fabricated probabilities, receipts, or certification evidence were produced.
