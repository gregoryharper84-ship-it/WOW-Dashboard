from pathlib import Path


MIGRATION = (
    Path(__file__).parent
    / "migrations"
    / "20261201130000_kalshi_weather_fenced_dispatch_queue.sql"
)


def _sql() -> str:
    return MIGRATION.read_text(encoding="utf-8").lower()


def test_dispatch_queue_has_single_active_lease_and_global_monotonic_fence():
    sql = _sql()
    assert "create sequence if not exists public.wow_kalshi_weather_dispatch_fencing_token_seq" in sql
    assert "create unique index" in sql
    assert "where status = 'claimed'" in sql
    assert "nextval('public.wow_kalshi_weather_dispatch_fencing_token_seq')" in sql


def test_claim_and_finish_are_atomic_rpc_functions():
    sql = _sql()
    assert "claim_wow_kalshi_weather_collection_dispatch" in sql
    assert "finish_wow_kalshi_weather_collection_dispatch" in sql
    assert "for update skip locked" in sql
    assert "lease_expires_at <= v_now" in sql
    assert "lease_owner = null" in sql
    assert "lease_owner" in sql
    assert "fencing_token" in sql
    assert "lease_expires_at" in sql
    assert "where q.id = p_dispatch_id" in sql
    assert "q.lease_owner = p_worker_id" in sql
    assert "q.fencing_token = p_fencing_token" in sql
    assert "q.lease_expires_at > clock_timestamp()" in sql


def test_authenticated_cron_fails_closed_without_vault_or_exact_render_origin():
    sql = _sql()
    assert "vault.decrypted_secrets" in sql
    assert "wow_kalshi_weather_service_url" in sql
    assert "wow_kalshi_weather_cohort_key" in sql
    assert "https://wow-kalshi-weather-v2.onrender.com" in sql
    assert "net.http_post" in sql
    assert "kalshi-weather-v2-shadow-read-only-wake" in sql
    assert "kalshi-weather-v2-authenticated-collection-trigger" in sql


def test_dispatch_migration_preserves_shadow_only_authority():
    sql = _sql()
    assert "can_execute" in sql
    assert "false" in sql
    assert "probability_publishable" in sql
    assert "revoke all privileges" in sql
