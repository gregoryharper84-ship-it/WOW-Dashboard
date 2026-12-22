-- Rollback for 20261221_d1_training_rows_latest_version.sql. No ledger row changes.
drop view if exists public.wow_d1_training_rows_latest;
drop index if exists public.wow_d1_training_rows_latest_version_idx;
