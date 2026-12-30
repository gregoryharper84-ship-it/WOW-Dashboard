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
- Exact head SHA reviewed: `efc7f4e6073dc511570a0826eb3550ca042169da`
  (`chatgpt/nba-w3std-forward-parity-20261215`; includes sync merge `fe5c63f2fe9c03d8c478b211eba0f035d3bc42fd`).
- Base SHA (merge base with `main`): `9f05417d996e5a476933dd771c5680e2d6b4aa24`.
- `origin/main` at inspection (2026-12-20 UTC): `52c9b8ffe743d51e1fd5d971ee1f73988b9af8a9`.
- State: draft, 3 commits behind `main`, 36 ahead, 27 files changed (+5682/-306), `mergeable_state=behind` (`mergeable=true`).
- Check runs at head: 31 total — 28 success, 2 skipped (`Hydrate basketball then fit NBA/WNBA challengers`, `WOW live deployed-SHA ancestry`), 1 neutral (`Mergify Merge Queue`), 0 failed.
- Ruleset `24907422` (`wow-v17-main-agent-separation`): strict required contexts (`WOW additional required regression`, `WOW governed probability backend`, `WOW required-three regression`, integration `15368`) all green at `efc7f4e6073dc511570a0826eb3550ca042169da`; pull-request rule, 0 approvals, no bypass actors.
- Reviews: none.
- Independent QA / Release Authority: **absent**. The draft has no check runs from the required exact-head apps `WOW Independent QA exact-head` (app `5245832`) or `WOW Release Authority exact-head` (app `5245853`).
- Existing storage migration artifacts at PR head (SHA-256 of file bytes):
  - `artifacts/wow-engine/migrations/20261217_nba_raw_source_bucket.sql` — `877dc43ef9fc89820c5db5de361094f44fa8528e5edb38b54485d52f95bf61a9`
  - `artifacts/wow-engine/migrations/20261217_nba_raw_source_bucket_rollback.sql` — `62b43e3ca5223d5c0918b4cbfc2b9031dcd12872fdbc3726916c8d5a72db3894`
  - `artifacts/wow-engine/migrations/20261217_nba_raw_source_payload_storage.sql` — `eb78cf136195e003f7fea4e901e65a53d5aff715fb46457193ca99bb37915677`
  - `artifacts/wow-engine/migrations/20261217_nba_raw_source_payload_storage_rollback.sql` — `9e6ad1e7b0963d5596c7b7229ef45663175417e41338a285618d655de321c627`
  - Rollout checklist `docs/wow/evidence/NBA_RAW_SOURCE_STORAGE_ROLLOUT_CHECKLIST_20261217.md` — `ce214899bda971026158a87cee3cb144214549f939e46b98998e5d8da0915c75`
- Already on `main` (applied validation DB): `artifacts/wow-engine/migrations/20261217_nba_team_event_source_payload_archives.sql` — `0b6ee80e8f316b475c7be4e03ab95b9feef28b7039fcd8ea32d9d826df3cead9`.
- Storage contract in PR #3200 (mirrored by this backfill and checked at runtime by `verify_storage_contract()`):
  - Private bucket `wow-nba-raw` (`public=false`, 32 MiB limit, `text/csv`), service-role select/insert only.
  - Object key: `nba/sportsdataverse/schedules/{season}/{source_raw_sha256}.csv`.
  - URL: `https://github.com/sportsdataverse/sportsdataverse-data/releases/download/espn_nba_schedules/nba_schedule_{season}.csv`.
  - Tables `wow_nba_source_snapshots` (unique `provider,dataset,season,source_raw_sha256`) and `wow_nba_training_source_bindings` (`game_id` PK), insert-only grants to `service_role`.
  - Extractor `SPORTSDATAVERSE_CSV_V1`, provider `SPORTSDATAVERSE_ESPN`, dataset `SCHEDULES`, code SHA-256 `be2e1d2f27e0733ff605af0a6027e2fc8a88d144d4ff5e7b982d44fbf9452e73`.
- Raw-source replay cutover at this head: `artifacts/wow-engine/v17/nba_team_event_certification_replay.py` sets `RAW_SOURCE_REPLAY_CUTOVER_SEASON = 2027` and scopes raw-source verification to games with `season >= 2027` (malformed seasons fail closed). Seasons 2024–2026 stay in the full replay corpus but are excluded from the two raw-source flags. `pregame_corpus_ready` also requires persisted and independently attested `event_start` data and a persisted `official_settlement_attestation`.

## 2. Owner-approval review: PR #3200 storage migrations (read-only)

Scope: static review of the four unapplied storage migration files at PR #3200 head `efc7f4e6073dc511570a0826eb3550ca042169da`. Rechecked on 2026-12-20: PR #3200 is open and draft at that head, 3 commits behind `main` (`52c9b8ffe743d51e1fd5d971ee1f73988b9af8a9`) and `mergeable_state=behind`; the head includes sync merge `fe5c63f2fe9c03d8c478b211eba0f035d3bc42fd` (merge base `9f05417d996e5a476933dd771c5680e2d6b4aa24`). The four migration files have the same SHA-256 at this head as in Section 2.1 and return HTTP 404 on current remote `main` (`52c9b8ffe743d51e1fd5d971ee1f73988b9af8a9`). Freebuff did not modify or apply any migration, bucket, policy or table, and made no Supabase writes. This section is a review for the owner. It is **not** owner approval and does not authorize apply.

### 2.1 Pinned files reviewed

| Purpose | Path at PR #3200 head | SHA-256 |
| --- | --- | --- |
| Bucket and object policies | `artifacts/wow-engine/migrations/20261217_nba_raw_source_bucket.sql` | `877dc43ef9fc89820c5db5de361094f44fa8528e5edb38b54485d52f95bf61a9` |
| Bucket rollback | `artifacts/wow-engine/migrations/20261217_nba_raw_source_bucket_rollback.sql` | `62b43e3ca5223d5c0918b4cbfc2b9031dcd12872fdbc3726916c8d5a72db3894` |
| Table DDL, triggers, RLS and grants | `artifacts/wow-engine/migrations/20261217_nba_raw_source_payload_storage.sql` | `eb78cf136195e003f7fea4e901e65a53d5aff715fb46457193ca99bb37915677` |
| Table rollback | `artifacts/wow-engine/migrations/20261217_nba_raw_source_payload_storage_rollback.sql` | `9e6ad1e7b0963d5596c7b7229ef45663175417e41338a285618d655de321c627` |
| Rollout checklist | `docs/wow/evidence/NBA_RAW_SOURCE_STORAGE_ROLLOUT_CHECKLIST_20261217.md` | `ce214899bda971026158a87cee3cb144214549f939e46b98998e5d8da0915c75` |
| Trigger function dependency (file on PR ref) | `artifacts/wow-engine/migrations/20260915_harden_immutable_mutation_trigger_search_path.sql` | `eb99e2e5c555882773e25cd0c64cb556aec0c3e264c8c2faadf43f6ca5e7323f` |
| Runtime storage reference (not applied by DDL) | `artifacts/wow-engine/v17/nba_raw_source_storage.py` | `f12f513a4dd8e67a79b08631da6d0b391a42d6e20638456b065f86402115dae5` |
| Runtime extractor reference (not applied by DDL) | `artifacts/wow-engine/v17/nba_raw_source_extractor.py` | `be2e1d2f27e0733ff605af0a6027e2fc8a88d144d4ff5e7b982d44fbf9452e73` |

The validation project (`iczfhsmjrrafhvcpmqhr`) was read-only checked again for this review. Bucket `wow-nba-raw` is absent. Tables `wow_nba_source_snapshots` and `wow_nba_training_source_bindings` are absent. `storage.objects` has zero policies. Role flags: `anon` and `authenticated` have `rolbypassrls=false`; `service_role` and `postgres` have `rolbypassrls=true`. `storage.objects` and `storage.buckets` both have RLS enabled (`relrowsecurity=true`) and are owned by `supabase_storage_admin`. Effective table privileges on both storage tables: `service_role` has `SELECT`, `INSERT`, `UPDATE` and `DELETE`; `anon` and `authenticated` have `SELECT` (subject to RLS default deny while no policy matches). Function `public.wow_reject_immutable_mutation()` exists with `SET search_path TO ''` and unconditionally raises `immutable ledger row cannot be updated or deleted`.

### 2.2 Bucket DDL and policies (`877dc43e…`)

- The artifact is one transaction (`begin;` … `commit;`). It contains no table, trigger, function, grant or revoke statements. It does not create or alter tables.
- Bucket provisioning uses a `do $$` block that locks any existing `storage.buckets` row with `id = 'wow-nba-raw'` using `select … for update`.
  - If the row is absent, it inserts `(id='wow-nba-raw', name='wow-nba-raw', public=false, file_size_limit=33554432, allowed_mime_types=array['text/csv']::text[])`. `33554432` bytes equals 32 MiB and matches `MAX_RAW_SOURCE_BYTES` in the frozen extractor.
  - If the row exists, it fails closed with `NBA_RAW_SOURCE_BUCKET_CONFIG_CONFLICT` unless `name`, `public`, `file_size_limit` and `allowed_mime_types` all match exactly. `IS DISTINCT FROM` treats a `NULL` MIME allowlist or different limit as a mismatch. The exception aborts the transaction; the script does not alter an existing mismatched bucket.
  - Locking the bucket row requires the migration role to have the needed privilege on `storage.buckets`; running as an under-privileged role fails the apply.
- The artifact drops and recreates two policies on `storage.objects`, both restricted to role `service_role`:
  - `wow_nba_raw_service_role_select`: `FOR SELECT TO service_role USING (bucket_id = 'wow-nba-raw' AND name ~ '^nba/sportsdataverse/schedules/[1-9][0-9]*/[0-9a-f]{64}[.]csv$')`.
  - `wow_nba_raw_service_role_insert`: `FOR INSERT TO service_role WITH CHECK (bucket_id = 'wow-nba-raw' AND name ~ '^nba/sportsdataverse/schedules/[1-9][0-9]*/[0-9a-f]{64}[.]csv$')`.
- The regex allows only the derived path shape: prefix `nba/sportsdataverse/schedules/`, a positive integer season with no leading zero (`[1-9][0-9]*`), a lowercase 64-hex SHA-256, and `.csv`. It matches `object_key(season, source_raw_sha256)` in the storage reference. It does not limit the season range and does not verify that the filename digest equals the uploaded bytes.
- No policy is created for `anon`, `authenticated` or `public`. No `UPDATE`, `DELETE` or `ALL` policy is created. No bucket-level policy is created. The two names are dropped before creation, so re-running the artifact replaces only these two policy definitions.
- Bucket settings (`file_size_limit` and `allowed_mime_types`) are read by the Storage API to accept or reject uploads. They are not SQL constraints on `storage.objects`. A direct SQL write by a role with table privileges does not go through the Storage API size or MIME checks.
- The artifact creates policies on `storage.objects` but does not run `alter table storage.objects enable row level security`. Policy behavior depends on the platform keeping RLS enabled on `storage.objects`; the validation project currently has it enabled. Verify `pg_class.relrowsecurity` after apply.
- Apply permissions: in the validation project `storage.buckets` and `storage.objects` are owned by `supabase_storage_admin`, and `service_role` currently has effective `SELECT`, `INSERT`, `UPDATE` and `DELETE` on both. The apply role must be allowed to lock/read `storage.buckets` (`FOR UPDATE` needs update privilege) and create/drop policies on `storage.objects` (for example the approved Supabase migration/owner role).
- Current state note: because the validation project has zero policies on `storage.objects` today, this artifact would be the only source of `storage.objects` policies after apply unless another migration adds policies later. The checklist still requires a post-apply check for any broad policy that references `wow-nba-raw` or uses a wildcard bucket predicate.

### 2.3 Table DDL, triggers, RLS and grants (`eb78cf13…`)

- The artifact is one transaction (`begin;` … `commit;`). It contains no storage or bucket SQL. It creates two tables with `create table if not exists`.
- `public.wow_nba_source_snapshots`:
  - Columns: `snapshot_id uuid primary key default gen_random_uuid()`, `provider text not null`, `dataset text not null`, `season integer not null`, `source_url text not null`, `source_raw_sha256 text not null`, `raw_byte_count bigint not null`, `can_execute boolean not null default false check (can_execute = false)`.
  - Named checks: `provider = 'SPORTSDATAVERSE_ESPN'`; `dataset = 'SCHEDULES'`; `season > 0`; `source_url = 'https://github.com/sportsdataverse/sportsdataverse-data/releases/download/espn_nba_schedules/nba_schedule_' || season::text || '.csv'`; `source_raw_sha256 ~ '^[0-9a-f]{64}$'`; `raw_byte_count between 1 and 33554432`.
  - Unique constraint on `(provider, dataset, season, source_raw_sha256)`. This is the natural identity key. There is no timestamp column and no object-URI column; the object key is derived from snapshot fields.
- `public.wow_nba_training_source_bindings`:
  - Columns: `game_id text primary key`, `snapshot_id uuid not null references public.wow_nba_source_snapshots(snapshot_id)`, `source_payload_sha256 text not null`, `extractor_version text not null`, `extractor_code_sha256 text not null`, `can_execute boolean not null default false check (can_execute = false)`.
  - The foreign key has no `ON DELETE` or `ON UPDATE` clause, so the default `NO ACTION` behavior restricts changing or removing a referenced snapshot.
  - Named checks: `length(btrim(game_id)) between 1 and 128`; `source_payload_sha256 ~ '^[0-9a-f]{64}$'`; `extractor_version = 'SPORTSDATAVERSE_CSV_V1'`; `extractor_code_sha256 ~ '^[0-9a-f]{64}$'`.
  - The database checks the shape of `extractor_code_sha256`, not its exact pinned value. It also does not require `game_id = btrim(game_id)` or an `espn-` prefix. Application and verifier checks remain required.
- Immutability triggers: `trg_wow_nba_source_snapshots_immutable` and `trg_wow_nba_training_source_bindings_immutable` are `BEFORE UPDATE OR DELETE … FOR EACH ROW` triggers that call the existing `public.wow_reject_immutable_mutation()`. The function is present in the validation DB with a fixed empty `search_path` and always raises. Any row `UPDATE` or `DELETE` that fires the trigger fails, including for `service_role`. Row-level triggers are not fired by `TRUNCATE`. The migration does not create the function; if `public.wow_reject_immutable_mutation()` is absent, `CREATE TRIGGER` fails and the transaction rolls back.
- RLS and grants: both tables have `alter table … enable row level security`. Both tables are revoked from `public`, `anon`, `authenticated` and `service_role`, then granted only `select, insert` to `service_role`. No table-level RLS policies are created. `anon` and `authenticated` have no table privileges. This migration grants `service_role` only `SELECT` and `INSERT` (no `UPDATE`, `DELETE` or `TRUNCATE`); verify effective catalog grants and role memberships after apply. The migration/table owner (typically `postgres` in the Supabase migration lane; verify after apply) keeps owner privileges and bypasses RLS. There are no sequence objects to grant.
- `IF NOT EXISTS` risk: if either table already exists with an older or drifted schema, the create is skipped and this file does not add missing constraints, unique keys or columns. Triggers are still dropped and recreated. The validation DB currently has neither table, so a fresh create is expected; the owner should verify the actual catalog after apply and should not apply over a drifted pre-existing table.
- Dependency check: the trigger function is created by an earlier migration, not by this file. `eb99e2e5…` contains the hardened `create or replace function … set search_path=''` definition; the validation DB function matches it.

### 2.4 Rollback behavior

| Rollback file | SHA-256 | SQL effect | What it keeps | Gaps and limits |
| --- | --- | --- | --- | --- |
| `20261217_nba_raw_source_payload_storage_rollback.sql` | `9e6ad1e7…` | One transaction: `revoke insert` on `wow_nba_training_source_bindings` and `wow_nba_source_snapshots` from `service_role` | Tables, rows, `SELECT` grants, triggers, RLS, constraints, indexes and all stored evidence | Does not revoke `service_role` `SELECT`; does not remove migration/table owner privileges; does not touch bucket or policies; fails if tables do not exist (run only after apply); `REVOKE` is repeatable once tables exist |
| `20261217_nba_raw_source_bucket_rollback.sql` | `62b43e3c…` | One transaction: `drop policy if exists` for `wow_nba_raw_service_role_insert` and `wow_nba_raw_service_role_select` on `storage.objects` | Private bucket `wow-nba-raw`, size and MIME settings, all objects, all other policies | Drops only the two named policies; does not drop the bucket or objects; leaves `file_size_limit` and `allowed_mime_types` active; does not stop `service_role`, storage owner or migration/table owner from using the Storage API or SQL; safe to re-run while `storage.objects` exists |

- Neither rollback deletes raw objects or metadata rows. Both preserve evidence on purpose. Destructive removal of the bucket, objects, tables, triggers or rows is not scripted and needs separate owner approval and a retention review.
- Because `service_role` has `rolbypassrls=true`, dropping the bucket policies is not an access cutoff for a service-role credential. The effective write stop in the checklist is: stop application writes first (clear `WOW_NBA_RAW_SOURCE_STORAGE_ENABLED` or roll back code that reads it), then revoke table `INSERT` with the table rollback, then drop bucket policies. Even after all three steps, `postgres`/table owner retains writes, and any holder of the service-role key can call the Storage API directly. If a full storage write cutoff is required, the owner must additionally rotate or withdraw the service-role credential or apply a separate access control outside these files.
- Rollback ordering assumes the matching forward migration ran. The table rollback references the tables directly, so it errors if they are absent. The bucket rollback is tolerant of absent policies because it uses `drop policy if exists`.
- The rollback scripts do not revoke `service_role` `SELECT`, so read-only replay/diagnostics stay possible after rollback. The table triggers remain in place and continue to reject row updates and deletes.

### 2.5 Tests and evidence checked for this review

- `artifacts/wow-engine/tests/test_nba_raw_source_bucket_policy.py` (SHA-256 `ce5e1dba43303529327b67e413df8c281839c97b7f7e60c6d9b4fb8ab73cbd5b`) and `artifacts/wow-engine/tests/test_nba_raw_source_payload_storage.py` (SHA-256 `8e429a653b655671ad08ad03c44d5e0d65f336f4304dee41e418082a9eb5e40b`) are static SQL contract tests: they check file text for private bucket settings, conflict handling, policy scope, separation between bucket and table artifacts, least-privilege strings and rollback shapes. They do not execute the SQL against Postgres. The storage runtime tests use an in-memory client.
- Therefore apply-time syntax, role privileges, locking and trigger behavior are not proven until an owner-approved apply or disposable validation run. The rollout checklist includes the needed catalog readback queries and role checks. The checklist is consistent with the SQL; it also records the `service_role` RLS bypass caveat.
- Validation DB read-only checks for this review confirmed the preconditions: bucket absent, both tables absent, zero policies on `storage.objects`, trigger function present and hardened, and the role bypass flags listed in 2.1.

### 2.6 Residual risks and owner decision points

1. **Service-role and owner bypass RLS.** `service_role` and `postgres` have `rolbypassrls=true` in the validation project. On the storage tables, `service_role` also has effective `SELECT`, `INSERT`, `UPDATE` and `DELETE`, and `storage.objects`/`storage.buckets` are owned by `supabase_storage_admin`. The bucket policies and table RLS do not constrain these roles. Protect and limit the service-role key and owner/dashboard access. Treat the policies as scope documentation plus protection for non-bypass roles, not as a technical barrier against a leaked or misused service-role key.
2. **No storage-layer immutability; bucket limits are Storage API settings.** Create-only is a request flag (`upsert=false`) plus application and verifier readback checks, not a durable bucket-level no-overwrite or no-delete control. `file_size_limit` and `allowed_mime_types` are enforced by the Storage API from `storage.buckets`, not by SQL constraints on `storage.objects`; direct SQL writes by an authorized role skip those checks. There is no object lock, versioning or WORM setting in this migration. A service-role or storage owner can overwrite or delete objects. Missing `UPDATE`/`DELETE` policies do not block that. Evidence retention and backups are owner decisions outside these files.
3. **Policy regex is shape-only.** The policy allows any positive season and any lowercase 64-hex filename under the prefix. It does not bind the path digest to the bytes, restrict seasons to approved windows, or enforce the manifest. Application checks and the archive verifier remain the real content gate. Policy behavior also depends on the platform keeping RLS enabled on `storage.objects`; this artifact does not enable it. The validation project currently has RLS enabled. Before and after apply, verify `pg_class.relrowsecurity` and verify there is no other broad policy on `storage.objects` that names `wow-nba-raw` or uses a wildcard bucket predicate; today there are zero policies on that table in the validation DB.
4. **Database constraints are partial provenance checks.** `extractor_code_sha256` only has a hex-shape check, `game_id` only has a trimmed length check, and the database cannot tie a snapshot hash to object bytes. Direct `service_role` inserts can write well-formed but false metadata. The approved operator procedure and the manifest-based verifier are required to close this gap. Keep the `INSERT` grants limited to `service_role` and protect that credential.
5. **Apply-time privileges, locks and first execution.** The bucket file locks `storage.buckets` rows `FOR UPDATE`, creates policies on shared `storage.objects`, and needs migration-role privileges on the storage schema (current owner `supabase_storage_admin`). Table creation, triggers and revokes need table creation rights in `public`. Apply also fails at `CREATE TRIGGER` if `public.wow_reject_immutable_mutation()` is absent, because the table artifact depends on the earlier function migration. Use the approved migration lane in a low-traffic window. A mismatched pre-existing bucket aborts the transaction by design; resolve it separately, never pre-create a mismatched bucket. Post-apply readback queries from the checklist are the first real proof of the catalog state.
6. **Existing-bucket and existing-table drift.** `create table if not exists` will not repair an older table; an existing mismatched bucket fails closed. The validation project is clean today, but re-check immediately before apply because state can change. Verify constraints, unique keys, triggers, grants and bucket settings after apply.
7. **Trigger limits beyond row UPDATE/DELETE.** The immutable triggers are row-level and do not block `TRUNCATE`. The table owner can disable or drop triggers, and owner-level maintenance or restore operations sit outside the trigger path. `service_role` is not granted `TRUNCATE` by this migration, but the migration/table owner has owner privileges. Protect owner/dashboard access.
8. **Rollback is a write-slowdown, not a hard access cutoff or cleanup.** Table rollback only revokes `service_role` `INSERT`; the migration/table owner can still write, and `service_role` keeps `SELECT`. Bucket rollback only drops two policies; bucket, objects, size/MIME settings and bypass-role access remain. No rollback script deletes evidence. Any need for full cutoff, credential rotation, object deletion or table drop needs separate owner approval and an explicit retention decision.
9. **Privileges become active at apply even while the application flag is off.** `WOW_NBA_RAW_SOURCE_STORAGE_ENABLED` gates application capture only; it is not a database or storage permission. Once migrations apply, a service-role holder can insert metadata and upload matching objects. Keep the bucket private, keep the flag unset until all verification and activation approvals pass, and limit who can run the historical archive operator command. The historical archive backfill is an owner-approved operator action and is not authorized by these migrations alone.
10. **Evidence and timing gaps.** There are no `created_at`/`updated_at` or object-URI columns. Insert timing relies on immutable receipts, logs and the external archive manifest, not on these tables. The foreign key on `bindings.snapshot_id` has no supporting index; this is only a performance concern at 3,970 rows but should be reviewed if forward volumes grow. Historical backfill proves byte reproducibility, not historical pregame availability. These migrations do not certify the model, do not approve publication and do not resolve the missing target calibrator.

### 2.7 Recommended owner disposition

Static review result: the four files implement the intended least-privilege, insert-only, evidence-preserving design, and the SQL matches the PR #3200 storage/extractor contract. Recommended disposition: **conditional approval to proceed to owner-approved apply** only after all of the following:

1. PR #3200 is synced and integrated through its authorized writer, with Independent QA and Release Authority exact-head acceptance.
2. The owner explicitly approves the private bucket settings (32 MiB, `text/csv`, no public access), the credential custody model for `service_role`/owner roles, and the evidence retention rule (no deletion without separate approval).
3. The owner approves the table artifact and bucket artifact as **separate** transactions in the approved migration lane, after re-confirming bucket and tables are still absent.
4. Apply keeps `WOW_NBA_RAW_SOURCE_STORAGE_ENABLED` unset. The post-apply readback checks pass: bucket settings via Storage API confirm private bucket, size and MIME allowlist (and, on an approved test path where feasible, reject an oversize or wrong-MIME upload); `pg_class.relrowsecurity` is true for `storage.objects` and `storage.buckets`; only the two named `service_role` policies exist and no `anon`/`authenticated`/`public` policy exists; trigger function and triggers are present; both `can_execute=false` checks are present; table RLS is enabled; the migration catalog shows `service_role` granted only `SELECT`/`INSERT` and client roles no table privileges (verify effective grants, role memberships and table owner); role bypass flags match.
5. Only after activation approval is recorded is any application flag enabled. Only after the authorized operator run and independent acceptance is the historical archive receipt treated as real evidence.

No migration was applied or modified by Freebuff for this review.

### 2.8 Owner approval request

Status: **PENDING — no owner approval recorded.**

Decision requested: approve three separate steps.

1. **Integrate PR #3200** through its authorized writer. The PR must first be synced with `main`, the strict required checks must pass, and the Independent QA and Release Authority exact-head checks must pass on the new head. Current read-only check (2026-12-20): PR #3200 is open and draft at head `efc7f4e6073dc511570a0826eb3550ca042169da`, 3 commits behind `main` (`52c9b8ffe743d51e1fd5d971ee1f73988b9af8a9`) and 36 ahead, with `mergeable_state=behind`; merge base `9f05417d996e5a476933dd771c5680e2d6b4aa24`. The four migration files are not on `main` (HTTP 404). Freebuff cannot merge or push to PR #3200.
2. **Apply the table migration** `artifacts/wow-engine/migrations/20261217_nba_raw_source_payload_storage.sql` (SHA-256 `eb78cf136195e003f7fea4e901e65a53d5aff715fb46457193ca99bb37915677`) in its own approved migration transaction.
3. **Apply the bucket migration** `artifacts/wow-engine/migrations/20261217_nba_raw_source_bucket.sql` (SHA-256 `877dc43ef9fc89820c5db5de361094f44fa8528e5edb38b54485d52f95bf61a9`) in a separate approved transaction. It provisions private bucket `wow-nba-raw` (32 MiB limit, `text/csv` only) and two `service_role` policies.

Rollback companions: table rollback `artifacts/wow-engine/migrations/20261217_nba_raw_source_payload_storage_rollback.sql` (SHA-256 `9e6ad1e7b0963d5596c7b7229ef45663175417e41338a285618d655de321c627`); bucket rollback `artifacts/wow-engine/migrations/20261217_nba_raw_source_bucket_rollback.sql` (SHA-256 `62b43e3ca5223d5c0918b4cbfc2b9031dcd12872fdbc3726916c8d5a72db3894`). Both keep tables, bucket and raw objects. Destructive cleanup needs separate approval.

Basis: Section 2 of this packet and rollout checklist `docs/wow/evidence/NBA_RAW_SOURCE_STORAGE_ROLLOUT_CHECKLIST_20261217.md` (SHA-256 `ce214899bda971026158a87cee3cb144214549f939e46b98998e5d8da0915c75`).

Conditions for approval and apply:

- Keep `WOW_NBA_RAW_SOURCE_STORAGE_ENABLED` unset during apply and verification. Application activation needs separate owner approval.
- Confirm immediately before apply that `wow-nba-raw` and both metadata tables are still absent and `storage.objects` still has no policies. Current read-only validation state: bucket absent, both tables absent, zero policies on `storage.objects`.
- Approve evidence retention and credential custody. `service_role` and owner roles bypass RLS, and bucket policies do not limit them. Do not delete evidence without separate owner approval.
- Keep `can_execute=false`, `probability_publishable=false`, `terminal_authority=V17_TERMINAL_REDUCER`. These migrations do not certify the model or allow publication. No live trading or orders.

### 2.9 Required post-apply readback checks

Record the command, result and timestamp for each check in the owner/operator evidence record. If any check fails, stop. Keep `WOW_NBA_RAW_SOURCE_STORAGE_ENABLED` unset. Confirm application writes are off first. Run a rollback companion only for a forward migration that committed; a failed transaction has already rolled back. Rollback does not remove owner or service-role storage access (Section 2.4).

- [ ] **Bucket settings:** via Storage API, confirm bucket `wow-nba-raw` exists, `public=false`, `file_size_limit=33554432`, and `allowed_mime_types` is only `text/csv`. Confirm no public URL is used.
- [ ] **RLS state:** `pg_class.relrowsecurity` is true for `storage.objects` and `storage.buckets`.
- [ ] **Bucket policies:** `pg_policies` for `storage.objects` shows exactly two policies named `wow_nba_raw_%`: `wow_nba_raw_service_role_select` (SELECT, role `service_role`, bucket `wow-nba-raw`, regex `^nba/sportsdataverse/schedules/[1-9][0-9]*/[0-9a-f]{64}[.]csv$`) and `wow_nba_raw_service_role_insert` (INSERT, role `service_role`, same bucket and regex). No `anon`, `authenticated` or `public` policy exists. No `UPDATE`, `DELETE` or `ALL` policy exists. No other policy references `wow-nba-raw` or uses a wildcard bucket predicate.
- [ ] **Role flags:** `anon` and `authenticated` have `rolbypassrls=false`; `service_role` has `rolbypassrls=true`.
- [ ] **Tables and constraints:** both `public.wow_nba_source_snapshots` and `public.wow_nba_training_source_bindings` exist. Both have the `check (can_execute = false)` constraint. Snapshot checks cover provider `SPORTSDATAVERSE_ESPN`, dataset `SCHEDULES`, `season > 0`, canonical source URL, lowercase 64-hex SHA-256, `raw_byte_count` from 1 to 33554432, and unique `(provider, dataset, season, source_raw_sha256)`. Binding checks cover `game_id` trimmed length 1–128, payload SHA-256 shape, extractor version `SPORTSDATAVERSE_CSV_V1`, extractor code SHA-256 shape, and foreign key `snapshot_id` to `wow_nba_source_snapshots(snapshot_id)`.
- [ ] **Immutability triggers:** `trg_wow_nba_source_snapshots_immutable` and `trg_wow_nba_training_source_bindings_immutable` exist and are enabled as `BEFORE UPDATE OR DELETE` row triggers. Function `public.wow_reject_immutable_mutation()` exists with empty `search_path` and raises on call.
- [ ] **Table RLS and grants:** RLS is enabled on both metadata tables. This migration grants `service_role` only `SELECT` and `INSERT`; `anon`, `authenticated` and `public` have no table privileges. Verify effective catalog grants, role memberships and the actual table owner (expected migration/table owner, typically `postgres`; storage tables are owned by `supabase_storage_admin`).
- [ ] **Flag state:** `WOW_NBA_RAW_SOURCE_STORAGE_ENABLED` is unset or off, and `raw_source_storage_enabled()` is false. Only exact lowercase `true` returns true.
### 2.10 Additional verification (separate from catalog readback)

- [ ] **Storage API negative upload test:** on an approved test path, confirm the Storage API rejects an oversize upload and a wrong-MIME upload to `wow-nba-raw`.
- [ ] **Conflict fail-closed check:** only on an approved disposable database, confirm a mismatched existing bucket raises `NBA_RAW_SOURCE_BUCKET_CONFIG_CONFLICT` and rolls back.
- [ ] **Focused tests (PR #3200 paths):** from the repository root, run:
  - `artifacts/wow-engine/tests/test_nba_raw_source_bucket_policy.py`
  - `artifacts/wow-engine/tests/test_nba_raw_source_payload_storage.py`
  - `artifacts/wow-engine/tests/test_v17_nba_raw_source_storage.py`
  - `artifacts/wow-engine/tests/test_nba_team_event_source_payload_archive.py`
  - `artifacts/wow-engine/test_v17_nba_team_event_certification_replay.py`

### 2.11 Owner approval record

- Owner name: ____________________
- Decision (approve / reject / defer): ____________________
- Approval date (UTC): ____________________
- Approved scope (check each): [ ] PR #3200 integration  [ ] table migration apply  [ ] bucket migration apply
- Approved PR #3200 head SHA reviewed: ____________________ (packet reviewed `efc7f4e6073dc511570a0826eb3550ca042169da`)
- Approved PR #3200 integrated head SHA after sync and checks: ____________________
- Approved table migration SHA-256: `eb78cf136195e003f7fea4e901e65a53d5aff715fb46457193ca99bb37915677`
- Approved bucket migration SHA-256: `877dc43ef9fc89820c5db5de361094f44fa8528e5edb38b54485d52f95bf61a9`
- Approved table rollback SHA-256: `9e6ad1e7b0963d5596c7b7229ef45663175417e41338a285618d655de321c627`
- Approved bucket rollback SHA-256: `62b43e3ca5223d5c0918b4cbfc2b9031dcd12872fdbc3726916c8d5a72db3894`
- Evidence packet commit SHA reviewed: ____________________
- Conditions or exceptions: ____________________
- Approval receipt link or message ID: ____________________

This record is blank. No owner approval has been recorded.

## 3. Synchronization, protected acceptance, writer admission

Not performed by Freebuff. Freebuff cannot push to `chatgpt/nba-w3std-forward-parity-20261215`, merge #3200, or obtain writer admission for another lane's branch. The branch needs:

1. Its authorized writer to sync with current `main` (3 commits behind at 2026-12-20 inspection) and re-run the strict required contexts.
2. Independent QA and Release Authority exact-head checks on the new head.
3. Integration through the authorized writer under ruleset `24907422`.

Recorded blocker: `WRITER_ADMISSION_NOT_OBTAINED_FREEBUFF_READ_ONLY_PROPOSAL_ONLY`.

## 4. Validation database state (read-only query, project `iczfhsmjrrafhvcpmqhr`)

- Buckets: only `wow-nfl-raw` exists; `wow-nba-raw` is **absent**.
- Tables `wow_nba_source_snapshots` and `wow_nba_training_source_bindings`: **absent**.
- `wow_nba_team_event_source_payload_archives` (already on `main`): 15 rows, all season 2027 forward, no historical coverage.
- `wow_nba_training_games` seasons 2024/2025/2026: 1320 / 1324 / 1326 rows; tip times filled 1230 each = 3690.
- `wow_basketball_team_event_model_artifacts` latest NBA W3STD artifacts are all `promoted=false`, `active=false`, `certified_at=null`; holdout Brier `0.226287258889724`, log loss `0.643383876922904` (artifact values reported for context only; not a certification receipt).
- Calibrators are named `NBA_TEAM_EVENT_PLATT_V1_W3STD_2024_2026_<ts>`, none promoted/active.
- Target calibrator `NBA_PLATT_TIME_SPLIT_V1_63c698198401`: **not found** in repository, PR refs, commit search, or validation DB. AG lane owns creation/provenance of this calibrator.

## 5. Expected game count reconciliation (not assumed)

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
- **Cutover scope limit:** this backfill covers only seasons 2024–2026. PR #3200's raw-source gate starts at season 2027 under a fixed cutover (`RAW_SOURCE_REPLAY_CUTOVER_SEASON = 2027`). A COMPLETE #3261 archive receipt is historical evidence only (`certification_effect=EVIDENCE_ONLY_NEVER_CERTIFIES`). **It does not clear the 2027+ cutover gate and does not clear the raw-source provenance condition for the existing `W3STD_2024_2026` artifact.** Using this backfill to clear that condition would require a separate owner-approved Class C scope change; this packet does not request or assume one.

## 6. Canonical historical source manifest (new, repository artifact)

- File: `artifacts/wow-engine/v17/datasets/nba_w3std_historical_source_manifest_2024_2026.json`
- File SHA-256: `44c9b4b62445ca9eb5241b44fef3aa59991808319e67fa89a0f9e1b3485e48fc`
- Generator: `artifacts/wow-engine/scripts/generate_nba_w3std_historical_source_manifest.py`
- Module: `artifacts/wow-engine/v17/nba_w3std_historical_source_manifest.py`
- Contents: pinned source URLs, raw SHA-256, byte counts, per-season completed/standings counts and row-pair digests, excluded event-ID digest, extractor pins, event/corpus manifest pins, `can_execute=false`, `probability_publishable=false`, `terminal_authority=V17_TERMINAL_REDUCER`.
- Regeneration command (from `artifacts/wow-engine`, operator supplies the three verified CSV files in `--data-dir`):
  `python scripts/generate_nba_w3std_historical_source_manifest.py --data-dir <csv_dir> --out v17/datasets/nba_w3std_historical_source_manifest_2024_2026.json`
- The generator recomputes counts and row digests from exact bytes and fails closed on any hash, count, duplicate-event or excluded-ID mismatch.
- Runtime pin: `build_plan` / the CLI accept only a manifest file whose file-byte SHA-256 equals `44c9b4b62445ca9eb5241b44fef3aa59991808319e67fa89a0f9e1b3485e48fc` (`NBA_HISTORICAL_ARCHIVE_SOURCE_MANIFEST_PIN_MISMATCH` otherwise). A self-consistent subset manifest cannot produce a COMPLETE receipt. Tests that build synthetic manifests pass an explicit pin override.

## 7. Idempotent backfill, verifier and receipt (new, not executed against Supabase)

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

## 8. Tests run

- Command (from `artifacts/wow-engine`):
  `python -m pytest -q --noconftest tests/test_nba_w3std_historical_archive.py tests/test_nba_team_event_source_payload_archive.py`
- Result: **48 passed** (25 new archive manifest/backfill/receipt tests + 23 existing payload-archive tests).
- `--noconftest` was used because the repository root `conftest.py` imports `celery` for an autouse session fixture and the minimal local virtualenv used for this lane does not install the full application dependency set. No repository test config was changed.
- New tests cover: committed manifest pins and counts; synthetic manifest determinism; tampered raw/count/excluded/duplicate rejection; runtime canonical manifest pin; local source verification; object key/URL contract; contract acceptance, absence and drift; fail-closed apply with no contract; incomplete pre-apply verification; idempotent apply (second run uploads/inserts zero); complete receipt fields and digests; tampered object bytes/missing object; tampered binding; tampered/missing training row; documented legacy calendar-year endpoint acceptance and wrong-year/non-prior-year rejection; out-of-scope forward-capture snapshot/binding/training rows; duplicate and unaccounted snapshot/binding/training rows; pre-write snapshot/binding/object conflicts; immutable receipt idempotency and conflict; CLI complete-only receipt persistence and pinned manifest.
- Real data check: `build_plan` against the committed manifest and the three verified raw CSVs yielded 3,690 / 3,970 / 280 and the three expected object keys; no upload occurred.
- Real DB read-only check: all 3,970 validation-DB `wow_nba_training_games` rows for seasons 2024-2026 were compared field-by-field against the canonical manifest expectation via per-season MD5 string aggregates (game id, season, date, status, team ids, scores, home_win, provider, endpoint with documented legacy label, payload SHA-256, settled). All three digests matched exactly (2024: `499c8c21ca9e5ac613e412a9a0e47a55` / 1,320; 2025: `e3fd6841d3a5f8aec571c4eae9f22d3f` / 1,324; 2026: `35bc97f7a24ac2ab33fc11161d3af700` / 1,326). This is a dry compatibility check, not an archive receipt or certification.

## 9. Outstanding blockers

1. **PR #3200 not integrated**: draft at `efc7f4e6073dc511570a0826eb3550ca042169da`, 3 commits behind `main` at 2026-12-20 inspection, missing Independent QA/Release exact-head checks, no authorized writer action by Freebuff.
2. **Writer admission not obtained** for Freebuff; #3200 sync/integration must be done by its authorized writer/owner.
3. **Migrations not approved/applied**: `wow-nba-raw` bucket and the two storage tables are absent in the validation project; owner approval required before any apply.
4. **No real archive receipt**: cannot upload objects or produce a real COMPLETE receipt until 1–3 are resolved. No receipt was fabricated.
5. **Cutover scope gap:** #3261 archives seasons 2024–2026 only, while #3200's fixed raw-source replay cutover starts at season 2027 (`RAW_SOURCE_REPLAY_CUTOVER_SEASON = 2027`). A COMPLETE #3261 receipt does not clear the 2027+ cutover gate or the existing `W3STD_2024_2026` artifact's raw-source provenance condition, and it is not certification.
6. **Target calibrator absent**: `NBA_PLATT_TIME_SPLIT_V1_63c698198401` does not exist in repo/PR refs/DB; AG lane owns it.

## 10. Next accountable owners

- **Owner / PR #3200 authorized writer**: sync #3200 with `main`, obtain Independent QA + Release Authority exact-head checks, integrate through the authorized writer.
- **Owner**: review the approval request in Section 2.8, record the decision in Section 2.11, then approve and apply the reviewed #3200 migrations and provision private `wow-nba-raw`.
- **Owner (scope decision)**: keep the 2027 raw-source cutover fixed, or approve a separate Class C scope change before anyone treats 2024–2026 backfill evidence as clearing the gate. A #3261 COMPLETE receipt is historical evidence only, not certification.
- **Authorized archive operator**: fetch the three pinned raw CSVs (verify SHA-256 against the manifest), run the CLI with `--apply --git-commit-sha <integration commit> --receipt-out <immutable path>`, obtain COMPLETE receipt with all required counters at zero.
- **AG (Blocker B)**: two distinct hashes must be kept separate. The canonical historical source manifest SHA-256 is available now: `source_manifest_sha256 = 44c9b4b62445ca9eb5241b44fef3aa59991808319e67fa89a0f9e1b3485e48fc`. The final historical archive manifest hash is the receipt field `historical_archive_manifest_sha256`; it is computed only from a real backfill because it includes actual snapshot UUIDs and binding digests. AG must bind that receipt value once the authorized archive operator produces the immutable COMPLETE receipt; it does not exist yet and must not be reported as the source manifest hash. AG also owns calibrator provenance and the build-time Class C packet. Research metrics are not a certification receipt.
- **Independent Source Reviewer → SIRT → V17 certification authority**: independent acceptance receipts and timestamps; candidate stays `probability_publishable=false` until then.
- **Production Acceptance**: only after certification, protected release, Render web/worker SHA check, authenticated read-only canary and prediction receipt reconciliation.
