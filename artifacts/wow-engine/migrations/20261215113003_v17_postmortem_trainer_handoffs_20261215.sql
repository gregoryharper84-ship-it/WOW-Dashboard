begin;

create table if not exists public.wow_intelligence_trainer_handoffs (
    handoff_id text primary key check (handoff_id ~ '^[0-9a-f]{64}$'),
    proposal_id uuid not null references public.wow_intelligence_challenger_proposals(proposal_id) on delete restrict,
    schema_version text not null check (schema_version = 'WOW17_POSTMORTEM_TRAINER_HANDOFF_V1'),
    handoff_status text not null check (handoff_status in ('ROUTED', 'HOLD')),
    handoff_kind text not null check (handoff_kind in (
        'NONE', 'UNIVERSAL_INHOUSE_TRAINER', 'REFIT_SCHEDULER',
        'MODEL_IMPROVEMENT_EXPERIMENT', 'EXISTING_MAINTENANCE_LANE'
    )),
    code text,
    trigger_source text not null,
    trigger_id text not null,
    proposal_type text not null,
    target_key text not null,
    source_prediction_kind text check (source_prediction_kind is null or source_prediction_kind in ('PROP', 'EVENT')),
    sport text,
    league text,
    market_family text,
    stat_type text,
    direction text,
    model_family text,
    artifact_version text,
    calibration_version text,
    evidence_n integer not null check (evidence_n >= 0),
    trainer_route text,
    trainer_adapter_status text,
    trainer_version text,
    next_action text not null,
    proposal_snapshot_sha256 text not null check (proposal_snapshot_sha256 ~ '^[0-9a-f]{64}$'),
    receipt_sha256 text not null check (receipt_sha256 ~ '^[0-9a-f]{64}$'),
    receipt jsonb not null check (jsonb_typeof(receipt) = 'object'),
    authority text not null default 'ADVISORY_ONLY' check (authority = 'ADVISORY_ONLY'),
    can_execute boolean not null default false check (can_execute = false),
    training_invoked boolean not null default false check (training_invoked = false),
    candidate_created boolean not null default false check (candidate_created = false),
    model_parameters_changed boolean not null default false check (model_parameters_changed = false),
    automatic_certification boolean not null default false check (automatic_certification = false),
    automatic_promotion boolean not null default false check (automatic_promotion = false),
    probability_publishable boolean not null default false check (probability_publishable = false),
    terminal_authority text not null default 'V17_TERMINAL_REDUCER'
        check (terminal_authority = 'V17_TERMINAL_REDUCER'),
    created_at timestamptz not null default now()
);

comment on table public.wow_intelligence_trainer_handoffs is
'Append-only advisory queue from verified V17 postmortem/Core Intelligence proposals to existing trainer, refit, and experiment lanes. A ROUTED row is not a trained candidate or production approval.';

create index if not exists idx_wow_intelligence_trainer_handoffs_status_created
on public.wow_intelligence_trainer_handoffs(handoff_status, created_at desc);

create index if not exists idx_wow_intelligence_trainer_handoffs_proposal_created
on public.wow_intelligence_trainer_handoffs(proposal_id, created_at desc);

create index if not exists idx_wow_intelligence_trainer_handoffs_route_created
on public.wow_intelligence_trainer_handoffs(trainer_route, created_at desc)
where trainer_route is not null;

alter table public.wow_intelligence_trainer_handoffs enable row level security;
revoke all on table public.wow_intelligence_trainer_handoffs from service_role;
grant select, insert on table public.wow_intelligence_trainer_handoffs to service_role;
revoke all on table public.wow_intelligence_trainer_handoffs from public, anon, authenticated;

drop trigger if exists trg_wow_intelligence_trainer_handoffs_immutable
on public.wow_intelligence_trainer_handoffs;
create trigger trg_wow_intelligence_trainer_handoffs_immutable
before update or delete on public.wow_intelligence_trainer_handoffs
for each row execute function public.wow_core_intelligence_block_mutation();

drop trigger if exists trg_wow_intelligence_trainer_handoffs_immutable_truncate
on public.wow_intelligence_trainer_handoffs;
create trigger trg_wow_intelligence_trainer_handoffs_immutable_truncate
before truncate on public.wow_intelligence_trainer_handoffs
for each statement execute function public.wow_core_intelligence_block_mutation();

revoke all on function public.wow_core_intelligence_block_mutation() from public, anon, authenticated;
grant execute on function public.wow_core_intelligence_block_mutation() to service_role;

commit;
