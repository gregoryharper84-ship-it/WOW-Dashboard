# WOW V17 Specialist Restoration — Blocker A: Historical NBA Source Archive (2026-12-19)

Mission: `WOW-V17-SPECIALIST-RESTORATION-001`
Lane: Freebuff — Blocker A (repository integration, migrations, archive implementation)
Branch: `freebuff/412857b513c408015a2d0da0` (based on `origin/main` `b9f97e446846796338dacbdce8071179ce1e7d11`)
Status: **PROPOSAL ONLY — NOT INTEGRATED, NO BUCKET PROVISIONED, NO REAL RECEIPT PRODUCED**

- `can_execute=false`
- `probability_publishable=false`
- `terminal_authority=V17_TERMINAL_REDUCER`
- Freebuff made no Supabase writes, applied no migrations, provisioned no bucket and uploaded no objects.
- Independent certification has not happened. Nothing in this packet is a certification receipt.

## 1. PR #3200 inspection (read-only)

- PR: #3200 (`chatgpt/nba-w3std-forward-parity-20261215`).
- Exact head SHA inspected: `ede83c26c9bfe3782c0d2e4d4cce8cf38d726dab`
  (`refs/remotes/origin/pr-3200`).
- Base SHA: `f50f0b455a4e3786d04afd10cc485fd296dea481`.
- `origin/main` at inspection: `b9f97e446846796338dacbdce8071179ce1e7d11`.
- State: draft, mergeable clean, 13 commits behind `main`, 34 ahead, 27 files changed (+5433/-306).
- Check runs at head: 31 total — 28 success, 2 skipped (`Hydrate basketball then fit NBA/WNBA challengers`, `WOW live deployed-SHA ancestry`), 1 neutral (`Mergify Merge Queue`), 0 failed.
- Ruleset `24907422` (`wow-v17-main-agent-separation`): strict required contexts (`WOW additional required regression`, `WOW governed probability backend`, `WOW required-three regression`, integration `15368`) all green at the old head; pull-request rule, 0 approvals, no bypass actors.
- Reviews: none.
- Independent QA / Release Authority: **absent**. The draft has no check runs from the required exact-head apps `WOW Independent QA exact-head` (app `5245832`) or `WOW Release Authority exact-head` (app `5245853`).
- Existing storage migration artifacts at PR head (SHA-256 of file bytes):
  - `artifacts/wow-engine/migrations/20261217_nba_raw_source_bucket.sql` — `877dc43ef9fc89820c5db5de361094f44fa8528e5edb38b54485d52f95bf61a9`
  - `artifacts/wow-engine/migrations/20261217_nba_raw_source_bucket_rollback.sql` — `62b43e3ca5223d5c0918b4cbfc2b9031dcd12872fdbc3726916c8d5a72db3894`
  - `artifacts/wow-engine/migrations/20261217_nba_raw_source_payload_storage.sql` — `eb78cf136195e003f7fea4e901e65a53d5aff715fb46457193ca99bb37915677`
  - `artifacts/wow-engine/migrations/20261217_nba_raw_source_payload_storage_rollback.sql` — `9e6ad1e7b0963d5596c7b7229ef45663175417e41338a285618d655de321c627`
  - Rollout checklist `docs/wow/evidence/NBA_RAW_SOURCE_STORAGE_ROLLOUT_CHECKLIST_20261217.md` — `4f244ab5812656624bae5109eb8508b356d71c91225eeda1ce8b6af6d7819453`
- Already on `main` (applied validation DB): `artifacts/wow-engine/migrations/20261217_nba_team_event_source_payload_archives.sql` — `0b6ee80e8f316b475c7be4e03ab95b9feef28b7039fcd8ea32d9d826df3cead9`.
- Storage contract in PR #3200 (mirrored by this backfill and checked at runtime by `verify_storage_contract()`):
  - Private bucket `wow-nba-raw` (`public=false`, 32 MiB limit, `text/csv`), service-role select/insert only.
  - Object key: `nba/sportsdataverse/schedules/{season}/{source_raw_sha256}.csv`.
  - URL: `https://github.com/sportsdataverse/sportsdataverse-data/releases/download/espn_nba_schedules/nba_schedule_{season}.csv`.
  - Tables `wow_nba_source_snapshots` (unique `provider,dataset,season,source_raw_sha256`) and `wow_nba_training_source_bindings` (`game_id` PK), insert-only grants to `service_role`.
  - Extractor `SPORTSDATAVERSE_CSV_V1`, provider `SPORTSDATAVERSE_ESPN`, dataset `SCHEDULES`, code SHA-256 `be2e1d2f27e0733ff605af0a6027e2fc8a88d144d4ff5e7b982d44fbf9452e73`.

## 2. Synchronization, protected acceptance, writer admission

Not performed by Freebuff. Freebuff cannot push to `chatgpt/nba-w3std-forward-parity-20261215`, merge #3200, or obtain writer admission for another lane's branch. The branch needs:

1. Its authorized writer to sync with current `main` (13 behind at inspection) and re-run the strict required contexts.
2. Independent QA and Release Authority exact-head checks on the new head.
3. Integration through the authorized writer under ruleset `24907422`.

Recorded blocker: `WRITER_ADMISSION_NOT_OBTAINED_FREEBUFF_READ_ONLY_PROPOSAL_ONLY`.

## 3. Validation database state (read-only query, project `iczfhsmjrrafhvcpmqhr`)

- Buckets: only `wow-nfl-raw` exists; `wow-nba-raw` is **absent**.
- Tables `wow_nba_source_snapshots` and `wow_nba_training_source_bindings`: **absent**.
- `wow_nba_team_event_source_payload_archives` (already on `main`): 15 rows, all season 2027 forward, no historical coverage.
- `wow_nba_training_games` seasons 2024/2025/2026: 1320 / 1324 / 1326 rows; tip times filled 1230 each = 3690.
- `wow_basketball_team_event_model_artifacts` latest NBA W3STD artifacts are all `promoted=false`, `active=false`, `certified_at=null`; holdout Brier `0.226287258889724`, log loss `0.643383876922904` (artifact values reported for context only; not a certification receipt).
- Calibrators are named `NBA_TEAM_EVENT_PLATT_V1_W3STD_2024_2026_<ts>`, none promoted/active.
- Target calibrator `NBA_PLATT_TIME_SPLIT_V1_63c698198401`: **not found** in repository, PR refs, commit search, or validation DB. AG lane owns creation/provenance of this calibrator.

## 4. Expected game count reconciliation (not assumed)

Raw SportsDataverse/ESPN schedule bytes were fetched from the pinned release URLs and verified against the hash-pinned event manifest `artifacts/wow-engine/data/nba_nonstandings_event_ids_2024_2026.json` and the fixed-window corpus manifest `artifacts/wow-engine/v17/datasets/nba_team_event_fixed_window_2024_2026_MANIFEST.json`.

| Season (ending year) | Raw SHA-256 | Bytes | Completed | W3STD standings | Excluded nonstandings |
| --- | --- | ---: | ---: | ---: | ---: |
| 2024 | `ae89a6e51dec1817b41e457d02ffc4cfc26d25b411d318906c1ec5f39a6c5527` | 1,813,321 | 1,320 | 1,230 | 90 |
| 2025 | `a7a5b6607a256c84a324f819e4461248bdff90a78b1ddb675a5a117a9a94e74f` | 2,216,279 | 1,324 | 1,230 | 94 |
| 2026 | `5a4a7473fce1c49d56382211c5955ad405f421d59869143b1d501e997e79223e` | 9,153,001 | 1,326 | 1,230 | 96 |
| **Total** | | **13,182,601** | **3,970** | **3,690** | **280** |

- Reconciliation: `3,970 completed = 3,690 W3STD standings + 280 manifest-excluded nonstandings`. Excluded IDs match the pinned manifest exactly.
- All 3,970 completed row hashes match the fixed-window corpus dataset `b4b104bf50fd65c11055bcd50be7066df2389f829e68b03247caa2c17f71899e` (corpus manifest SHA-256 `f4be186836bddd37705090ee03dae602a3a5add4e11b4cecef1516a6b1c2b44d`).
- Feature-table rows joined to these seasons total 3,951 distinct games; that count is not the archive target.
- The backfill binds all 3,970 completed rows for complete accounting and reports 3,690 as `expected_game_count` / `archived_game_count` (W3STD standings), plus completed/excluded counters.
- Historical backfill proves source-byte reproducibility only, not historical pregame availability.

## 5. Canonical historical source manifest (new, repository artifact)

- File: `artifacts/wow-engine/v17/datasets/nba_w3std_historical_source_manifest_2024_2026.json`
- File SHA-256: `44c9b4b62445ca9eb5241b44fef3aa59991808319e67fa89a0f9e1b3485e48fc`
- Generator: `artifacts/wow-engine/scripts/generate_nba_w3std_historical_source_manifest.py`
- Module: `artifacts/wow-engine/v17/nba_w3std_historical_source_manifest.py`
- Contents: pinned source URLs, raw SHA-256, byte counts, per-season completed/standings counts and row-pair digests, excluded event-ID digest, extractor pins, event/corpus manifest pins, `can_execute=false`, `probability_publishable=false`, `terminal_authority=V17_TERMINAL_REDUCER`.
- Regeneration command (from `artifacts/wow-engine`, operator supplies the three verified CSV files in `--data-dir`):
  `python scripts/generate_nba_w3std_historical_source_manifest.py --data-dir <csv_dir> --out v17/datasets/nba_w3std_historical_source_manifest_2024_2026.json`
- The generator recomputes counts and row digests from exact bytes and fails closed on any hash, count, duplicate-event or excluded-ID mismatch.
- Runtime pin: `build_plan` / the CLI accept only a manifest file whose file-byte SHA-256 equals `44c9b4b62445ca9eb5241b44fef3aa59991808319e67fa89a0f9e1b3485e48fc` (`NBA_HISTORICAL_ARCHIVE_SOURCE_MANIFEST_PIN_MISMATCH` otherwise). A self-consistent subset manifest cannot produce a COMPLETE receipt. Tests that build synthetic manifests pass an explicit pin override.

## 6. Idempotent backfill, verifier and receipt (new, not executed against Supabase)

- Module: `artifacts/wow-engine/v17/nba_w3std_historical_archive.py`
- CLI: `artifacts/wow-engine/scripts/backfill_nba_w3std_historical_archive.py`
- Default mode is verify-only; `--apply` performs writes only through the #3200 migration contract:
  - `verify_storage_contract()` fail-closed: imports `v17.nba_raw_source_extractor` and `v17.nba_raw_source_storage` (not present until #3200 merges) and checks bucket, table names, extractor version/code SHA, key/URL derivation and row-hash function. Missing modules → `NBA_HISTORICAL_ARCHIVE_STORAGE_CONTRACT_ABSENT`; drift → `..._INVALID`. No write occurs before this passes.
  - Verifies local CSV bytes against the canonical manifest before any call.
  - Objects: create-only upload (`upsert=false`), existing object accepted only if bytes, length and SHA match; then exact readback verification. No overwrite.
  - Snapshot row: look up by natural key `(provider,dataset,season,source_raw_sha256)`, verify all fields if present, else insert and read back. No update.
  - Bindings: pre-validation is read-only across all seasons before any write and checks existing objects, expected snapshots and all existing bindings for the 3,970 completed games. An existing binding must match the expected season snapshot ID, payload hash, extractor version and code SHA, and `can_execute=false`; any conflict raises `NBA_HISTORICAL_ARCHIVE_BINDING_CONFLICT` (or `..._SNAPSHOT_CONFLICT` / `..._OBJECT_CONFLICT`) with zero writes. Races after pre-validation still fail closed without overwrite/update/delete. Missing bindings are inserted in batches and read back.
  - Training rows are read and compared against canonical manifest rows (game id, season, date, teams, scores, home_win, status, source provider/endpoint/hash, settled).
  - Legacy endpoint compatibility: the 2026-09-24 ingest labelled October-December games with the prior calendar-year release URL (documented in `v17/nba_tipoff_backfill.py`). Validation DB rows contain 1,463 such completed rows (2024: 481, 2025: 485, 2026: 497). The verifier accepts that legacy URL only when the stored game date is in season-minus-one and the URL is exactly the prior-year release URL; the row hash and all other identity fields stay strict. Accepted legacy rows are counted in `legacy_calendar_year_endpoint_rows` (informational, not a blocker); any other endpoint, including a wrong year or a non-prior-year game date, fails.
- Verification (`verify_archive_completeness`) reads snapshots, bindings and training rows paginated, groups and validates duplicates and unaccounted rows, downloads each uploaded object, recomputes SHA-256 and derived per-season summaries, checks every completed game, and emits a receipt. Snapshots and training rows are scoped to the manifest seasons. Bindings whose snapshot belongs to another season (for example prospective 2027 forward capture after #3200) are outside this historical window; bindings with a historical or unknown snapshot that do not match an expected completed game still count as unaccounted (fail closed).
- Receipt schema `WOW_NBA_W3STD_HISTORICAL_ARCHIVE_COMPLETENESS_RECEIPT_V1` includes: `status` (COMPLETE only when every blocker and counter is zero), `expected_game_count`, `archived_game_count`, `missing_objects`, `sha256_mismatches`, `duplicate_or_unaccounted_records`, `bucket_uri` (`supabase://wow-nba-raw`), `source_manifest_sha256` (file bytes of the canonical source manifest), `historical_archive_manifest_sha256` (canonical JSON hash of the embedded archive manifest, which includes actual snapshot UUIDs and binding digests), `git_commit_sha`, plus completed/excluded, `legacy_calendar_year_endpoint_rows`, binding/training counters, season results, blocker counts, `can_execute=false`, `probability_publishable=false`, `terminal_authority=V17_TERMINAL_REDUCER`, `certification_effect=EVIDENCE_ONLY_NEVER_CERTIFIES`, and self-digest `receipt_sha256`.
- `write_immutable_receipt` creates the receipt file exclusively; identical re-write is a no-op; any drift raises `NBA_HISTORICAL_ARCHIVE_RECEIPT_CONFLICT`. The CLI writes `--receipt-out` only when the receipt is COMPLETE; an INCOMPLETE run prints the receipt JSON and a `RECEIPT_NOT_PERSISTED` diagnostic to stderr without touching the final receipt path, so a later COMPLETE run is not blocked. `--verified-at` pins the verification timestamp for a reproducible immutable receipt.
- Operator command after #3200 integration, migration approval/apply and bucket provisioning (exit 0 = COMPLETE, 2 = INCOMPLETE, 3 = typed failure):
  `SUPABASE_URL=... SUPABASE_SERVICE_ROLE_KEY=... python scripts/backfill_nba_w3std_historical_archive.py --source-dir <csv_dir> --git-commit-sha <40-hex-integration-commit> --verified-at <ISO-8601-UTC> --receipt-out <path> --apply`

## 7. Tests run

- Command (from `artifacts/wow-engine`):
  `python -m pytest -q --noconftest tests/test_nba_w3std_historical_archive.py tests/test_nba_team_event_source_payload_archive.py`
- Result: **48 passed** (25 new archive manifest/backfill/receipt tests + 23 existing payload-archive tests).
- `--noconftest` was used because the repository root `conftest.py` imports `celery` for an autouse session fixture and the minimal local virtualenv used for this lane does not install the full application dependency set. No repository test config was changed.
- New tests cover: committed manifest pins and counts; synthetic manifest determinism; tampered raw/count/excluded/duplicate rejection; runtime canonical manifest pin; local source verification; object key/URL contract; contract acceptance, absence and drift; fail-closed apply with no contract; incomplete pre-apply verification; idempotent apply (second run uploads/inserts zero); complete receipt fields and digests; tampered object bytes/missing object; tampered binding; tampered/missing training row; documented legacy calendar-year endpoint acceptance and wrong-year/non-prior-year rejection; out-of-scope forward-capture snapshot/binding/training rows; duplicate and unaccounted snapshot/binding/training rows; pre-write snapshot/binding/object conflicts; immutable receipt idempotency and conflict; CLI complete-only receipt persistence and pinned manifest.
- Real data check: `build_plan` against the committed manifest and the three verified raw CSVs yielded 3,690 / 3,970 / 280 and the three expected object keys; no upload occurred.
- Real DB read-only check: all 3,970 validation-DB `wow_nba_training_games` rows for seasons 2024-2026 were compared field-by-field against the canonical manifest expectation via per-season MD5 string aggregates (game id, season, date, status, team ids, scores, home_win, provider, endpoint with documented legacy label, payload SHA-256, settled). All three digests matched exactly (2024: `499c8c21ca9e5ac613e412a9a0e47a55` / 1,320; 2025: `e3fd6841d3a5f8aec571c4eae9f22d3f` / 1,324; 2026: `35bc97f7a24ac2ab33fc11161d3af700` / 1,326). This is a dry compatibility check, not an archive receipt or certification.

## 8. Outstanding blockers

1. **PR #3200 not integrated**: draft, behind `main`, missing Independent QA/Release exact-head checks, no authorized writer action by Freebuff.
2. **Writer admission not obtained** for Freebuff; #3200 sync/integration must be done by its authorized writer/owner.
3. **Migrations not approved/applied**: `wow-nba-raw` bucket and the two storage tables are absent in the validation project; owner approval required before any apply.
4. **No real archive receipt**: cannot upload objects or produce a real COMPLETE receipt until 1–3 are resolved. No receipt was fabricated.
5. **Target calibrator absent**: `NBA_PLATT_TIME_SPLIT_V1_63c698198401` does not exist in repo/PR refs/DB; AG lane owns it.

## 9. Next accountable owners

- **Owner / PR #3200 authorized writer**: sync #3200 with `main`, obtain Independent QA + Release Authority exact-head checks, integrate through the authorized writer.
- **Owner**: approve and apply the reviewed #3200 migrations and provision private `wow-nba-raw`.
- **Authorized archive operator**: fetch the three pinned raw CSVs (verify SHA-256 against the manifest), run the CLI with `--apply --git-commit-sha <integration commit> --receipt-out <immutable path>`, obtain COMPLETE receipt with all required counters at zero.
- **AG (Blocker B)**: two distinct hashes must be kept separate. The canonical historical source manifest SHA-256 is available now: `source_manifest_sha256 = 44c9b4b62445ca9eb5241b44fef3aa59991808319e67fa89a0f9e1b3485e48fc`. The final historical archive manifest hash is the receipt field `historical_archive_manifest_sha256`; it is computed only from a real backfill because it includes actual snapshot UUIDs and binding digests. AG must bind that receipt value once the authorized archive operator produces the immutable COMPLETE receipt; it does not exist yet and must not be reported as the source manifest hash. AG also owns calibrator provenance and the build-time Class C packet. Research metrics are not a certification receipt.
- **Independent Source Reviewer → SIRT → V17 certification authority**: independent acceptance receipts and timestamps; candidate stays `probability_publishable=false` until then.
- **Production Acceptance**: only after certification, protected release, Render web/worker SHA check, authenticated read-only canary and prediction receipt reconciliation.
