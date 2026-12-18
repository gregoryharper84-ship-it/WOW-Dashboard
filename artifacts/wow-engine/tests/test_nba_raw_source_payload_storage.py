"""Contract tests for the proposed NBA raw source payload storage SQL."""
from __future__ import annotations

from pathlib import Path
import re

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "20261217_nba_raw_source_payload_storage.sql"
)
ROLLBACK = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "20261217_nba_raw_source_payload_storage_rollback.sql"
)
SNAPSHOT_URL_PREFIX = (
    "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/"
    "espn_nba_schedules/nba_schedule_"
)


def _sql_body(sql: str) -> str:
    """Strip SQL comments and collapse whitespace for stable matching."""
    without_comments = [re.sub(r"--.*$", "", line) for line in sql.splitlines()]
    return " ".join(" ".join(without_comments).split())


def test_migration_defines_raw_source_tables_with_proposed_constraints():
    sql = MIGRATION.read_text(encoding="utf-8")
    body = _sql_body(sql)

    assert "migration candidate, NOT APPLIED" in sql
    assert body.startswith("begin;")
    assert body.endswith("commit;")
    assert "create table if not exists public.wow_nba_source_snapshots" in body
    assert "create table if not exists public.wow_nba_training_source_bindings" in body

    for fragment in (
        "snapshot_id uuid primary key default gen_random_uuid()",
        "provider text not null",
        "dataset text not null",
        "season integer not null",
        "source_url text not null",
        "source_raw_sha256 text not null",
        "raw_byte_count bigint not null",
        "game_id text primary key",
        "snapshot_id uuid not null references public.wow_nba_source_snapshots(snapshot_id)",
        "source_payload_sha256 text not null",
        "extractor_version text not null",
        "extractor_code_sha256 text not null",
    ):
        assert fragment in body

    for fragment in (
        "check (provider = 'SPORTSDATAVERSE_ESPN')",
        "check (dataset = 'SCHEDULES')",
        "check (season > 0)",
        f"source_url = '{SNAPSHOT_URL_PREFIX}' || season::text || '.csv'",
        "source_raw_sha256 ~ '^[0-9a-f]{64}$'",
        "raw_byte_count between 1 and 33554432",
        "unique (provider, dataset, season, source_raw_sha256)",
        "length(btrim(game_id)) between 1 and 128",
        "source_payload_sha256 ~ '^[0-9a-f]{64}$'",
        "extractor_version = 'SPORTSDATAVERSE_CSV_V1'",
        "extractor_code_sha256 ~ '^[0-9a-f]{64}$'",
    ):
        assert fragment in body

    assert body.count("check (can_execute = false)") == 2
    assert "wow_nba_training_games" not in body
    assert not re.search(
        r"\b(timestamp|created_at|object_key|object_uri|object_path)\b", body
    )


def test_migration_is_least_privilege_and_uses_existing_immutable_triggers():
    body = _sql_body(MIGRATION.read_text(encoding="utf-8"))

    for table in ("wow_nba_source_snapshots", "wow_nba_training_source_bindings"):
        assert f"alter table public.{table} enable row level security;" in body
        assert (
            f"revoke all on table public.{table} "
            "from public, anon, authenticated, service_role;"
        ) in body
        assert f"grant select, insert on table public.{table} to service_role;" in body
        assert (
            f"create trigger trg_{table}_immutable "
            f"before update or delete on public.{table} "
            "for each row execute function public.wow_reject_immutable_mutation();"
        ) in body

    assert len(re.findall(r"\bgrant\b", body)) == 2
    assert body.count("revoke ") == 2
    assert not re.search(r"\bcreate\s+(?:or\s+replace\s+)?function\b", body)


def test_migration_and_rollback_contain_no_storage_sql():
    for path in (MIGRATION, ROLLBACK):
        lowered = _sql_body(path.read_text(encoding="utf-8")).lower()
        assert "storage" not in lowered
        assert "bucket" not in lowered
        assert "wow-nba-raw" not in lowered


def test_rollback_revokes_inserts_only_and_keeps_schema():
    assert _sql_body(ROLLBACK.read_text(encoding="utf-8")) == (
        "begin; "
        "revoke insert on table public.wow_nba_training_source_bindings "
        "from service_role; "
        "revoke insert on table public.wow_nba_source_snapshots "
        "from service_role; "
        "commit;"
    )
