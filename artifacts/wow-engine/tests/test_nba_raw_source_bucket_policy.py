"""Contract tests for the separate proposed wow-nba-raw bucket artifact."""
from __future__ import annotations

from pathlib import Path
import re

from v17.nba_raw_source_storage import MAX_RAW_SOURCE_BYTES, RAW_BUCKET, object_key

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "20261217_nba_raw_source_bucket.sql"
)
ROLLBACK = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "20261217_nba_raw_source_bucket_rollback.sql"
)
RAW_MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "20261217_nba_raw_source_payload_storage.sql"
)
RAW_ROLLBACK = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "20261217_nba_raw_source_payload_storage_rollback.sql"
)
OBJECT_PATH_REGEX = (
    r"^nba/sportsdataverse/schedules/[1-9][0-9]*/[0-9a-f]{64}[.]csv$"
)


def _sql_body(sql: str) -> str:
    """Strip SQL comments and collapse whitespace for stable matching."""
    without_comments = [re.sub(r"--.*$", "", line) for line in sql.splitlines()]
    return " ".join(" ".join(without_comments).split())


def test_bucket_artifact_is_separate_unapplied_and_private():
    sql = MIGRATION.read_text(encoding="utf-8")
    body = _sql_body(sql)

    assert "NOT APPLIED" in sql
    assert "can_execute=false" in sql
    assert "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true" in sql
    assert body.startswith("begin;")
    assert body.endswith("commit;")
    assert "create table" not in body
    assert "create function" not in body
    assert "create trigger" not in body
    assert "create policy" in body
    assert "storage.buckets" in body
    assert "storage.objects" in body

    assert "where id = 'wow-nba-raw'" in body
    assert "for update" in body
    assert (
        "insert into storage.buckets "
        "(id, name, public, file_size_limit, allowed_mime_types) "
        "values ('wow-nba-raw', 'wow-nba-raw', false, "
        f"{MAX_RAW_SOURCE_BYTES}, array['text/csv']::text[])"
    ) in body
    assert "existing_bucket.public is distinct from false" in body
    assert (
        "existing_bucket.file_size_limit is distinct from "
        f"{MAX_RAW_SOURCE_BYTES}"
    ) in body
    assert (
        "existing_bucket.allowed_mime_types is distinct from "
        "array['text/csv']::text[]"
    ) in body
    assert "NBA_RAW_SOURCE_BUCKET_CONFIG_CONFLICT" in body
    assert RAW_BUCKET == "wow-nba-raw"
    assert MAX_RAW_SOURCE_BYTES == 33554432
    assert not re.search(r"\b(delete|truncate|grant|revoke|drop\s+table)\b", body)


def test_object_policies_allow_only_scoped_service_role_read_and_create():
    body = _sql_body(MIGRATION.read_text(encoding="utf-8"))

    assert body.count("create policy ") == 2
    assert body.count("drop policy if exists ") == 2
    assert "drop policy if exists wow_nba_raw_service_role_select on storage.objects;" in body
    assert "drop policy if exists wow_nba_raw_service_role_insert on storage.objects;" in body
    assert (
        "create policy wow_nba_raw_service_role_select on storage.objects "
        "for select to service_role using ( bucket_id = 'wow-nba-raw' "
        f"and name ~ '{OBJECT_PATH_REGEX}' )"
    ) in body
    assert (
        "create policy wow_nba_raw_service_role_insert on storage.objects "
        "for insert to service_role with check ( bucket_id = 'wow-nba-raw' "
        f"and name ~ '{OBJECT_PATH_REGEX}' )"
    ) in body
    assert "to anon" not in body
    assert "to authenticated" not in body
    assert "to public" not in body
    assert "for update on storage.objects" not in body
    assert body.count("for update") == 1
    assert "for delete" not in body
    assert "for all" not in body
    assert "using (true)" not in body
    assert "with check (true)" not in body
    assert "wow-nba-raw" in body
    assert "service_role" in body

    pattern = re.compile(OBJECT_PATH_REGEX)
    assert pattern.fullmatch(object_key(2027, "a" * 64))
    assert pattern.fullmatch(object_key(1, "0" * 64))
    assert not pattern.fullmatch("nba/sportsdataverse/schedules/0/" + "a" * 64 + ".csv")
    assert not pattern.fullmatch("nba/sportsdataverse/schedules/2027/" + "A" * 64 + ".csv")
    assert not pattern.fullmatch("other/sportsdataverse/schedules/2027/" + "a" * 64 + ".csv")
    assert not pattern.fullmatch("nba/sportsdataverse/schedules/2027/" + "a" * 64 + ".json")


def test_bucket_rollback_removes_only_explicit_policies():
    sql = ROLLBACK.read_text(encoding="utf-8")
    body = _sql_body(sql)

    assert "Retain the private" in sql
    assert "deleting raw evidence needs separate owner approval" in sql
    assert body == (
        "begin; "
        "drop policy if exists wow_nba_raw_service_role_insert on storage.objects; "
        "drop policy if exists wow_nba_raw_service_role_select on storage.objects; "
        "commit;"
    )
    assert "drop table" not in body
    assert "delete from" not in body
    assert "storage.buckets" not in body


def test_bucket_storage_sql_stays_out_of_table_migrations():
    for path in (RAW_MIGRATION, RAW_ROLLBACK):
        body = _sql_body(path.read_text(encoding="utf-8")).lower()
        assert "storage.buckets" not in body
        assert "storage.objects" not in body
        assert "create policy" not in body
        assert "wow-nba-raw" not in body
