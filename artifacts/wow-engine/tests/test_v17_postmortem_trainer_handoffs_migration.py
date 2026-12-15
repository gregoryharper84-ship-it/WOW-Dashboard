from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "20261215113003_v17_postmortem_trainer_handoffs_20261215.sql"


def test_trainer_handoff_ledger_is_append_only_and_service_role_only():
    sql = MIGRATION.read_text().lower()
    assert "create table if not exists public.wow_intelligence_trainer_handoffs" in sql
    assert "references public.wow_intelligence_challenger_proposals(proposal_id) on delete restrict" in sql
    assert "receipt jsonb not null" in sql
    assert "enable row level security" in sql
    assert "revoke all on table public.wow_intelligence_trainer_handoffs from service_role" in sql
    assert "grant select, insert on table public.wow_intelligence_trainer_handoffs to service_role" in sql
    assert "revoke all on table public.wow_intelligence_trainer_handoffs from public, anon, authenticated" in sql
    assert "before update or delete" in sql
    assert "before truncate" in sql
    assert "wow_core_intelligence_block_mutation" in sql
    assert "can_execute = false" in sql
    assert "automatic_promotion = false" in sql
    assert "probability_publishable = false" in sql
    assert "terminal_authority = 'v17_terminal_reducer'" in sql
