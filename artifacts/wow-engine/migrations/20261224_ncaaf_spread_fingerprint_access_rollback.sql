-- Revert reader to previous code before dropping its read-only view.
drop view if exists public.wow_ncaaf_spread_forward_feature_identity;
drop index if exists public.wow_d1_training_rows_ncaaf_spread_fingerprint_idx;
