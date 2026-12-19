# Raw NBA source payload storage rollout checklist — 2026-12-17

Status: **UNAPPLIED CANDIDATE.** Owner approval is required before any bucket,
policy or table operation. `can_execute=false`. No production writes.

This checklist covers the separate `wow-nba-raw` bucket artifact and its
relationship to the raw source table artifacts. It does not authorize
certification, probabilities, publication, ranking or execution.

## Artifacts and separation

| Artifact | Path | Applies |
|---|---|---|
| Raw source tables | `artifacts/wow-engine/migrations/20261217_nba_raw_source_payload_storage.sql` | `wow_nba_source_snapshots`, `wow_nba_training_source_bindings`, RLS, grants, immutable triggers |
| Table rollback | `artifacts/wow-engine/migrations/20261217_nba_raw_source_payload_storage_rollback.sql` | Revokes `INSERT` on both metadata tables; keeps tables and rows |
| Bucket and policies | `artifacts/wow-engine/migrations/20261217_nba_raw_source_bucket.sql` | Private bucket `wow-nba-raw`, size/MIME limits, two `storage.objects` policies |
| Bucket rollback | `artifacts/wow-engine/migrations/20261217_nba_raw_source_bucket_rollback.sql` | Drops only the two bucket policies; keeps bucket and objects |

The bucket artifact is **separate** from the table migrations. It creates no
tables or triggers, and the table migrations create no bucket or storage
policy. No runtime or automated test applies any of these files. Keep
`WOW_NBA_RAW_SOURCE_STORAGE_ENABLED` unset until every verification below is
complete; only the exact lowercase value `true` enables capture.

## Service-role RLS caveat

Supabase `service_role` has `BYPASSRLS` (`rolbypassrls=true`). The
`storage.objects` policies in the bucket artifact record the intended bucket
and object-key scope, but they **do not restrict service-role or storage-service
operations**. Do not treat them as a technical barrier against a compromised or
misused service-role credential.

- The bucket is private (`public=false`) and no `anon`, `authenticated` or
  `public` policy is created, so client roles get no bucket path.
- Create-only behavior, derived key format, 32 MiB cap, `text/csv` content type,
  readback digest verification and no-overwrite checks remain enforced in
  application code (`v17/nba_raw_source_storage.py`).
- The table RLS flags are also bypassed by `service_role`. Table protection
  relies on least-privilege grants, immutability triggers, constraints and the
  application path; table and bucket owners can still mutate evidence.
- Do not widen policies to `anon`, `authenticated` or `public`, and do not treat
  policy removal as an access cutoff for service-role credentials.

## Apply steps (owner-approved, separate transactions)

- [ ] Record owner approval for the private bucket, size/MIME limits, retention
      and the unapplied table and bucket artifacts. Confirm `can_execute=false`
      and leave `WOW_NBA_RAW_SOURCE_STORAGE_ENABLED` unset/off.
- [ ] Apply the **table** artifact separately in the approved migration lane:
      `20261217_nba_raw_source_payload_storage.sql`. Do not combine it with the
      bucket artifact.
- [ ] Apply the **bucket** artifact separately:
      `20261217_nba_raw_source_bucket.sql`. It is transactional and provisions
      `wow-nba-raw` with `public=false`, `file_size_limit=33554432` (32 MiB) and
      `allowed_mime_types=array['text/csv']::text[]`, then creates only
      `wow_nba_raw_service_role_select` and `wow_nba_raw_service_role_insert`
      scoped to
      `^nba/sportsdataverse/schedules/[1-9][0-9]*/[0-9a-f]{64}[.]csv$`.
- [ ] Stop if the bucket artifact raises `NBA_RAW_SOURCE_BUCKET_CONFIG_CONFLICT`.
      That means an existing `wow-nba-raw` bucket has a different name, public
      setting, size limit or MIME allowlist. Inspect and resolve the conflict
      separately; do not pre-create a mismatched bucket or edit around the
      check.
- [ ] Do not enable the flag during apply. Enable it only after the verification
      checks below pass and the owner approves activation. Set the environment
      value to exactly `true` in the server environment only.

## Verification steps

- [ ] **Storage API readback:** list/get bucket `wow-nba-raw` and confirm
      `public=false`, `file_size_limit=33554432`, and `allowed_mime_types`
      contains only `text/csv`. Confirm no public URL is used.
- [ ] **Policy catalog:** query `pg_policies` for `storage.objects` policies
      named `wow_nba_raw_%`; confirm exactly two rows, both with role
      `{service_role}`:
      - `wow_nba_raw_service_role_select`, command `SELECT`, using bucket
        `wow-nba-raw` and the object-key regex above.
      - `wow_nba_raw_service_role_insert`, command `INSERT`, with check bucket
        `wow-nba-raw` and the same object-key regex.
      Confirm no policy grants this bucket to `anon`, `authenticated` or
      `public`, and no `UPDATE`/`DELETE` or `ALL` policy exists.
- [ ] **Role caveat readback:** query `pg_roles` for `anon`, `authenticated` and
      `service_role`; confirm the client roles have `rolbypassrls=false` and
      `service_role` has `rolbypassrls=true`. Record that the storage policies
      do not constrain service-role access.
- [ ] **Conflict fail-closed check:** only on an approved disposable branch,
      attempt the bucket artifact against a mismatched existing bucket and
      confirm it raises `NBA_RAW_SOURCE_BUCKET_CONFIG_CONFLICT` and rolls back;
      then restore the matching configuration and rerun. Never run mismatch
      tests against production.
- [ ] **Table readback:** confirm both metadata tables exist, RLS is enabled,
      immutability triggers `trg_wow_nba_source_snapshots_immutable` and
      `trg_wow_nba_training_source_bindings_immutable` are enabled, both
      `can_execute` checks require `false`, `service_role` has only `SELECT` and
      `INSERT`, and client roles have no table privileges.
- [ ] **Flag readback:** with the flag unset, `raw_source_storage_enabled()` is
      false. Check that only exact lowercase `true` returns true (`TRUE`, `1`,
      `yes` and unset stay false). Leave the flag off through verification.
- [ ] **Replay and bucket contract tests:** from `artifacts/wow-engine`, run the
      focused suite covering
      `tests/test_nba_raw_source_bucket_policy.py`,
      `tests/test_nba_raw_source_payload_storage.py`,
      `tests/test_v17_nba_raw_source_storage.py`,
      `tests/test_nba_team_event_source_payload_archive.py` and
      `test_v17_nba_team_event_certification_replay.py`. Confirm the bucket
      artifact remains separate from table migrations and its rollback is
      non-destructive.
- [ ] **Replay flag rules:** confirm only the raw-byte store can set
      `source_payload_raw_bytes_persisted` and
      `source_payload_hash_independently_recomputable`, and only for a
      non-empty evaluated corpus where every evaluated row passes raw readback,
      snapshot/binding checks, extractor hash and digest/row comparison. Archive
      rows are diagnostic inventory only and cannot set either flag.
- [ ] **Cutover scope and evidence binding:** confirm
      `RAW_SOURCE_REPLAY_CUTOVER_SEASON = 2027` is explicit and owner-set. Every
      settled row from release season 2027 forward must pass; earlier unbound
      seasons stay in the corpus but do not block the flags. Confirm
      `raw_source_evaluated_game_rows + raw_source_excluded_game_rows ==
      raw_source_full_corpus_game_rows` and
      `raw_source_cohort_reconciliation_valid` is true. Confirm
      `raw_source_release_evidence` and `raw_source_release_evidence_sha256` bind
      the cutover, exact evaluated/excluded cohorts, and sorted verified game
      row digests, raw snapshot hashes and extractor version/code hashes to the
      artifact and corpus evidence. The V2 evidence contains the verified
      commitment count and a digest of those sorted commitments; the
      release-evidence digest is included in
      `replay_evidence_sha256`. Extra or malformed snapshot rows cannot move the
      scope, and an unbound or malformed settled row inside scope keeps both
      flags false. For an approved `W3STD_2024_2026` candidate, raw verification
      still uses the unfiltered full corpus under the fixed 2027 cutover, while
      the 2024-2026 fit-window filter applies only to model replay. Historical
      unbound rows stay excluded and do not block the flags; forward-only 2027
      rows must pass. A candidate with no in-scope 2027 rows keeps both flags
      false.
- [ ] **Partial-write retry:** confirm retained bindings are checked against
      their original snapshot, object and extracted row before reuse, even when
      a later response contains different CSV bytes. Conflicting or unreadable
      retained evidence must stop admission without replacing the binding.
- [ ] **Proof kind:** require `raw_source_proof_kind =
      PROSPECTIVE_COHORT_PROOF` when excluded rows exist; that proves only the
      evaluated prospective cohort, not the historical corpus. Report
      `raw_source_historical_corpus_proven = true` only when every row in the
      full corpus was evaluated and passed, with zero excluded rows.
- [ ] **Activation approval:** after all checks pass, record owner approval,
      then set `WOW_NBA_RAW_SOURCE_STORAGE_ENABLED=true` only in the server
      environment. Confirm the first controlled canary writes the derived object
      key, snapshot and bindings, reads back the exact bytes/digest, and that
      replay sets both flags only for a non-empty passing corpus. Never enable
      the flag to compensate for a failed bucket or table check.

## Rollback steps

Trigger rollback on a failed apply/verification, a config conflict, an
unintended write path, or owner request. Keep `can_execute=false` and do not
delete retained evidence.

- [ ] **Stop application writes and roll back code first:** unset
      `WOW_NBA_RAW_SOURCE_STORAGE_ENABLED` (or roll back the application code
      that reads it) and confirm `raw_source_storage_enabled()` is false before
      any database or storage rollback.
- [ ] **Revoke table inserts:** run
      `artifacts/wow-engine/migrations/20261217_nba_raw_source_payload_storage_rollback.sql`.
      It revokes `INSERT` on `wow_nba_training_source_bindings` and
      `wow_nba_source_snapshots` from `service_role`; tables, triggers and rows
      remain in place. This is the metadata write cutoff.
- [ ] **Remove bucket policies:** run
      `artifacts/wow-engine/migrations/20261217_nba_raw_source_bucket_rollback.sql`.
      It drops only `wow_nba_raw_service_role_select` and
      `wow_nba_raw_service_role_insert`. The private `wow-nba-raw` bucket and
      all stored objects remain.
- [ ] **Verify rollback:** confirm the flag is off, `pg_policies` has no
      `wow_nba_raw_%` policies, table `INSERT` grants are revoked, and the bucket
      still exists with its objects and retention settings intact. Remember
      `service_role` bypasses RLS: dropping these policies does not itself stop
      service-role uploads/reads, so application rollback and table `INSERT`
      revocation are the effective write stops.
- [ ] **Preserve evidence:** do not delete the bucket, raw objects, metadata
      tables or rows. Destructive deletion or schema removal needs separate
      owner approval and a retention review.
