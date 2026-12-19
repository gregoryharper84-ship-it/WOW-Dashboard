-- Class B proposal | migration candidate, NOT APPLIED until owner approval.
-- Raw NBA source payload metadata for forward-only SportsDataverse schedule rows.
--
-- Stores snapshot identities and per-game bindings only. Raw provider bytes live
-- in the private wow-nba-raw bucket; bucket provisioning and object uploads are
-- separate operator/application steps and are not part of this migration.
-- There are no timestamp or object URI columns: timing evidence stays in the
-- dedicated receipts, and the object key is derived from snapshot fields.
--
-- Evidence only. This never certifies a model, sets a probability, or authorizes
-- publication, ranking or execution. can_execute=false.

begin;

create table if not exists public.wow_nba_source_snapshots (
  snapshot_id uuid primary key default gen_random_uuid(),
  provider text not null,
  dataset text not null,
  season integer not null,
  source_url text not null,
  source_raw_sha256 text not null,
  raw_byte_count bigint not null,
  can_execute boolean not null default false check (can_execute = false),
  constraint wow_nba_source_snapshots_provider_allowlist
    check (provider = 'SPORTSDATAVERSE_ESPN'),
  constraint wow_nba_source_snapshots_dataset_allowlist
    check (dataset = 'SCHEDULES'),
  constraint wow_nba_source_snapshots_season_positive
    check (season > 0),
  constraint wow_nba_source_snapshots_source_url_canonical
    check (
      source_url = 'https://github.com/sportsdataverse/sportsdataverse-data/releases/download/espn_nba_schedules/nba_schedule_'
        || season::text || '.csv'
    ),
  constraint wow_nba_source_snapshots_raw_sha256_shape
    check (source_raw_sha256 ~ '^[0-9a-f]{64}$'),
  constraint wow_nba_source_snapshots_raw_byte_count_bounds
    check (raw_byte_count between 1 and 33554432),
  constraint wow_nba_source_snapshots_identity_unique
    unique (provider, dataset, season, source_raw_sha256)
);

create table if not exists public.wow_nba_training_source_bindings (
  game_id text primary key,
  snapshot_id uuid not null references public.wow_nba_source_snapshots(snapshot_id),
  source_payload_sha256 text not null,
  extractor_version text not null,
  extractor_code_sha256 text not null,
  can_execute boolean not null default false check (can_execute = false),
  constraint wow_nba_training_source_bindings_game_id_nonempty
    check (length(btrim(game_id)) between 1 and 128),
  constraint wow_nba_training_source_bindings_payload_sha256_shape
    check (source_payload_sha256 ~ '^[0-9a-f]{64}$'),
  constraint wow_nba_training_source_bindings_extractor_version_allowlist
    check (extractor_version = 'SPORTSDATAVERSE_CSV_V1'),
  constraint wow_nba_training_source_bindings_extractor_code_sha256_shape
    check (extractor_code_sha256 ~ '^[0-9a-f]{64}$')
);

drop trigger if exists trg_wow_nba_source_snapshots_immutable
  on public.wow_nba_source_snapshots;
create trigger trg_wow_nba_source_snapshots_immutable
  before update or delete on public.wow_nba_source_snapshots
  for each row execute function public.wow_reject_immutable_mutation();

drop trigger if exists trg_wow_nba_training_source_bindings_immutable
  on public.wow_nba_training_source_bindings;
create trigger trg_wow_nba_training_source_bindings_immutable
  before update or delete on public.wow_nba_training_source_bindings
  for each row execute function public.wow_reject_immutable_mutation();

alter table public.wow_nba_source_snapshots enable row level security;
alter table public.wow_nba_training_source_bindings enable row level security;

revoke all on table public.wow_nba_source_snapshots
  from public, anon, authenticated, service_role;
revoke all on table public.wow_nba_training_source_bindings
  from public, anon, authenticated, service_role;

grant select, insert on table public.wow_nba_source_snapshots to service_role;
grant select, insert on table public.wow_nba_training_source_bindings to service_role;

commit;
