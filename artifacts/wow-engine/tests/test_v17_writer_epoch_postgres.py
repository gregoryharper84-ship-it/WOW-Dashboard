"""Actual PostgreSQL protocol/race tests, restricted to an ephemeral local DB.

This module provisions ONLY the isolated writer fixture. It cannot accept a
remote host, arbitrary libpq options, production database or service credential.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest

DSN = os.environ.get("WOW_WRITER_ISOLATED_TEST_DSN")
if not DSN or os.environ.get("WOW_WRITER_ISOLATED_TEST_ATTESTATION") != "NONPRODUCTION_EPHEMERAL_ONLY":
    pytest.skip("Isolated writer PostgreSQL not configured", allow_module_level=True)

psycopg = pytest.importorskip("psycopg")
from psycopg.conninfo import conninfo_to_dict

info = conninfo_to_dict(DSN)
if (set(info) - {"host", "port", "dbname", "user", "password"}
        or info.get("host") not in {"127.0.0.1", "localhost", "::1"}
        or info.get("dbname") != "wow_release_fence_test"):
    raise RuntimeError("WRITER_ISOLATED_DB_IDENTITY_UNVERIFIED")

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations/20261027_writer_mutation_fence_REVIEW_ONLY.sql"
OWNER = "github-actions:worker:123"


def connection():
    return psycopg.connect(DSN, autocommit=True, connect_timeout=10,
                           options="-c statement_timeout=5000 -c lock_timeout=2000")


@pytest.fixture(scope="module", autouse=True)
def install_isolated_writer_fixture():
    with connection() as db:
        # The legacy table shape was checked read-only against the designated
        # project; this fixture does not claim to attest its production grants.
        db.execute("""DO $$ BEGIN
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='anon') THEN CREATE ROLE anon NOLOGIN; END IF;
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='authenticated') THEN CREATE ROLE authenticated NOLOGIN; END IF;
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='service_role') THEN CREATE ROLE service_role NOLOGIN BYPASSRLS; END IF;
        END $$;
        CREATE TABLE public.wow_engineering_incident_writer_leases (
          incident_id bigint PRIMARY KEY, owner_id text NOT NULL,
          epoch bigint NOT NULL, lease_group text NOT NULL,
          branch text NOT NULL DEFAULT '', pr_number bigint,
          state text NOT NULL, acquired_at timestamptz NOT NULL,
          expires_at timestamptz NOT NULL, updated_at timestamptz NOT NULL
        );
        GRANT ALL ON public.wow_engineering_incident_writer_leases TO service_role;
        ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO service_role;""")
        db.execute(MIGRATION.read_text())
        yield
        # No production cleanup path: all objects live in the service container.


@pytest.fixture(autouse=True)
def clean_isolated_rows():
    with connection() as db:
        db.execute("TRUNCATE public.wow_engineering_incident_writer_leases CASCADE")


def claim(db, incident=1739, epoch=1, owner=OWNER, group="GLOBAL"):
    db.execute("""INSERT INTO public.wow_engineering_incident_writer_leases
        (incident_id,owner_id,epoch,lease_group,state,acquired_at,expires_at,updated_at)
        VALUES (%s,%s,%s,%s,'HELD',clock_timestamp(),clock_timestamp()+interval '1 hour',clock_timestamp())""",
        (incident, owner, epoch, group))


def begin(db, *, incident=1739, epoch=1, owner=OWNER, group="GLOBAL", mutation=None, **overrides):
    values = dict(p_mutation_id=mutation or str(uuid4()), p_incident_id=incident,
        p_owner_id=owner, p_epoch=epoch, p_lease_group=group, p_operation="CREATE_BRANCH",
        p_branch=f"wow-engineering/fenced-{incident}-{epoch}-12345678",
        p_sha="a"*40, p_digest="b"*64, p_source_pr=None, p_source_sha="", p_draft=True,
        p_repair_pr=None, p_repair_sha="")
    values.update(overrides)
    result = db.execute("SELECT public.wow_engineering_begin_writer_mutation(" +
        ",".join(f"{key} => %s" for key in values) + ")", list(values.values())).fetchone()[0]
    return result["status"]


def close(db, incident=1739, owner=OWNER, epoch=1, group="GLOBAL"):
    return db.execute("SELECT public.wow_engineering_close_writer_epoch(%s,%s,%s,%s)",
                      (incident, owner, epoch, group)).fetchone()[0]["status"]


def confirm(db, mutation):
    return confirm_intent(db, mutation)


def confirm_intent(db, mutation, *, incident=1739, owner=OWNER, epoch=1, digest="b"*64):
    return db.execute("SELECT public.wow_engineering_confirm_writer_mutation(%s,%s,%s,%s,%s)",
                      (mutation, incident, owner, epoch, digest)).fetchone()[0]


def release(db):
    # Exercise the exact UPDATE used by the live legacy release RPC.
    db.execute("UPDATE public.wow_engineering_incident_writer_leases SET state='RELEASED',expires_at=clock_timestamp() WHERE incident_id=1739")


def test_close_blocks_new_ids_but_allows_pending_readback_confirmation():
    with connection() as db:
        claim(db)
        mutation = str(uuid4())
        assert begin(db, mutation=mutation) == "STARTED"
        assert close(db) == "DRAINING"
        assert begin(db) == "DENIED"
        assert begin(db, mutation=mutation) == "PENDING"
        with pytest.raises(psycopg.Error, match="WRITER_MUTATION_IN_FLIGHT"):
            release(db)
        assert confirm(db, mutation) is True
        assert close(db) == "DRAINED"
        release(db)
        assert begin(db, mutation=mutation) == "CONFIRMED"
        assert begin(db) == "DENIED"


def test_legacy_release_requires_close_and_epoch_cannot_be_reopened():
    with connection() as db:
        claim(db)
        with pytest.raises(psycopg.Error, match="WRITER_EPOCH_NOT_CLOSED"):
            release(db)
        assert close(db) == "DRAINED"
        release(db)
        with pytest.raises(psycopg.Error, match="WRITER_EPOCH_NOT_MONOTONIC|WRITER_EPOCH_CLOSED"):
            db.execute("UPDATE public.wow_engineering_incident_writer_leases SET state='HELD' WHERE incident_id=1739")
        db.execute("UPDATE public.wow_engineering_incident_writer_leases SET state='HELD', epoch=2, owner_id='github-actions:new-worker',expires_at=clock_timestamp()+interval '1 hour' WHERE incident_id=1739")
        assert begin(db, epoch=2, owner="github-actions:new-worker") == "STARTED"
        assert begin(db) == "DENIED"


def test_repair_ref_is_bound_to_exact_pr_head_and_old_sha():
    with connection() as db:
        claim(db)
        old, new = "c" * 40, "a" * 40
        mutation = str(uuid4())
        assert begin(db, mutation=mutation, p_operation="REPAIR_REF",
                     p_branch="claude/engineering/123-1",
                     p_repair_pr=2158, p_repair_sha=old, p_draft=True) == "STARTED"
        assert begin(db, mutation=mutation, p_operation="REPAIR_REF",
                     p_branch="claude/engineering/123-1",
                     p_repair_pr=2158, p_repair_sha=old, p_draft=True) == "PENDING"
        # Same UUID cannot be reused with a different expected old head or PR.
        assert begin(db, mutation=mutation, p_operation="REPAIR_REF",
                     p_branch="claude/engineering/123-1",
                     p_repair_pr=2158, p_repair_sha=new, p_draft=True) == "DENIED"
        assert begin(db, p_operation="REPAIR_REF", p_branch="claude/engineering/123-1",
                     p_repair_pr=2159, p_repair_sha=old, p_draft=True) == "DENIED"
        assert confirm_intent(db, mutation) is True
        assert db.execute(
            "SELECT repair_pr, repair_sha FROM public.wow_engineering_writer_mutation_intents "
            "WHERE mutation_id=%s", (mutation,)).fetchone() == (2158, old)


@pytest.mark.parametrize("overrides", [
    {"p_operation": "REPAIR_REF", "p_repair_pr": 2158, "p_repair_sha": "c"*40, "p_branch": "main"},
    {"p_operation": "REPAIR_REF", "p_repair_pr": 2158, "p_repair_sha": "c"*40, "p_branch": "refs/heads/x"},
    {"p_operation": "REPAIR_REF", "p_repair_pr": 2158, "p_repair_sha": "c"*40, "p_branch": "a..b"},
    {"p_operation": "REPAIR_REF", "p_repair_pr": 2158, "p_repair_sha": "c"*40, "p_draft": False},
    {"p_operation": "REPAIR_REF", "p_repair_pr": 2158, "p_repair_sha": "c"*40,
     "p_source_pr": 2158, "p_source_sha": "c"*40, "p_draft": False},
    {"p_operation": "REPAIR_REF"},
    {"p_operation": "PUSH_REF", "p_repair_pr": 2158, "p_repair_sha": "c"*40},
    {"p_operation": "CREATE_BRANCH", "p_branch": "claude/engineering/123-1"},
    {"p_operation": "CREATE_BRANCH", "p_draft": False},
])
def test_invalid_repair_or_worker_provenance_denied(overrides):
    with connection() as db:
        claim(db)
        assert begin(db, **overrides) == "DENIED"
        assert db.execute("SELECT count(*) FROM public.wow_engineering_writer_mutation_intents").fetchone()[0] == 0


def test_fenced_worker_create_pr_allows_draft_and_non_draft():
    with connection() as db:
        claim(db)
        mutation = str(uuid4())
        assert begin(db, mutation=mutation, p_operation="CREATE_PR",
                     p_branch="wow-engineering/fenced-1739-1-chatgpt-99-1",
                     p_draft=False) == "STARTED"
        assert confirm_intent(db, mutation) is True
        assert close(db) == "DRAINED"
        release(db)
        db.execute("UPDATE public.wow_engineering_incident_writer_leases SET state='HELD', "
                   "epoch=2, expires_at=clock_timestamp()+interval '1 hour' WHERE incident_id=1739")
        assert begin(db, epoch=2, p_operation="PUSH_REF",
                     p_branch="wow-engineering/fenced-1739-2-chatgpt-99-1",
                     p_draft=False) == "DENIED"
        assert begin(db, epoch=2, p_operation="CREATE_BRANCH",
                     p_branch="wow-engineering/fenced-1739-2-chatgpt-99-1",
                     p_draft=False) == "DENIED"
        assert begin(db, epoch=2, p_operation="CREATE_BRANCH",
                     p_branch="wow-engineering/fenced-1739-2-chatgpt-99-1",
                     p_draft=True) == "STARTED"


def test_delete_cannot_erase_epoch_history():
    with connection() as db:
        claim(db)
        with pytest.raises(psycopg.Error, match="WRITER_LEASE_DELETE_FORBIDDEN"):
            db.execute("DELETE FROM public.wow_engineering_incident_writer_leases WHERE incident_id=1739")


@pytest.mark.parametrize("column", ["p_operation", "p_branch", "p_sha", "p_digest", "p_source_sha", "p_draft", "p_repair_sha", "p_epoch", "p_owner_id", "p_lease_group"])
def test_null_input_denies_without_inserting_intent(column):
    with connection() as db:
        claim(db)
        assert begin(db, **{column: None}) == "DENIED"
        assert db.execute("SELECT count(*) FROM public.wow_engineering_writer_mutation_intents").fetchone()[0] == 0


def test_closed_epoch_stays_closed_after_renewal():
    with connection() as db:
        claim(db)
        assert close(db) == "DRAINED"
        db.execute("UPDATE public.wow_engineering_incident_writer_leases SET expires_at=clock_timestamp()+interval '2 hours' WHERE incident_id=1739")
        assert begin(db) == "DENIED"


def test_expired_pending_intent_blocks_takeover_and_other_global_incident():
    with connection() as db:
        claim(db)
        assert begin(db) == "STARTED"
        assert close(db) == "DRAINING"
        db.execute("UPDATE public.wow_engineering_incident_writer_leases SET expires_at=clock_timestamp()-interval '1 hour' WHERE incident_id=1739")
        with pytest.raises(psycopg.Error, match="WRITER_MUTATION_IN_FLIGHT"):
            db.execute("UPDATE public.wow_engineering_incident_writer_leases SET epoch=2,owner_id='github-actions:new-worker' WHERE incident_id=1739")
        with pytest.raises(psycopg.Error, match="WRITER_LEASE_GROUP_CONFLICT"):
            claim(db, incident=1740)


def test_two_connections_close_and_begin_have_one_serial_order():
    with connection() as db:
        claim(db)
    barrier = Barrier(2)
    def race(operation):
        with connection() as db:
            barrier.wait(timeout=10)
            return operation(db)
    with ThreadPoolExecutor(max_workers=2) as pool:
        closing = pool.submit(race, close)
        writing = pool.submit(race, begin)
        result = closing.result(timeout=15), writing.result(timeout=15)
    assert result in {("DRAINED", "DENIED"), ("DRAINING", "STARTED")}
    with connection() as db:
        assert begin(db) == "DENIED"


def test_wrong_owner_cannot_close_and_closed_identity_is_immutable():
    with connection() as db:
        claim(db)
        assert close(db, owner="github-actions:other-worker") == "DENIED"
        assert begin(db) == "STARTED"
        assert close(db) == "DRAINING"
        with pytest.raises(psycopg.Error, match="WRITER_EPOCH_CLOSURE_IMMUTABLE"):
            db.execute("DELETE FROM public.wow_engineering_closed_writer_epochs")
        with pytest.raises(psycopg.Error, match="WRITER_EPOCH_CLOSURE_IMMUTABLE"):
            db.execute("UPDATE public.wow_engineering_closed_writer_epochs SET owner_id='forged'")


def test_service_role_has_no_erase_or_trigger_privileges():
    with connection() as db:
        for table in ("wow_engineering_incident_writer_leases",
                      "wow_engineering_writer_mutation_intents",
                      "wow_engineering_closed_writer_epochs"):
            for privilege in ("DELETE", "TRUNCATE", "TRIGGER", "REFERENCES"):
                assert db.execute("SELECT has_table_privilege('service_role',%s,%s)",
                                  ("public."+table, privilege)).fetchone()[0] is False
        assert db.execute("SELECT has_table_privilege('service_role','public.wow_engineering_closed_writer_epochs','UPDATE')").fetchone()[0] is False


def test_service_role_cannot_bypass_writer_rpc_with_direct_dml():
    # BYPASSRLS does not authorize bypassing protected writer RPCs.
    with connection() as db:
        claim(db)
        for table, privilege in (
            ("wow_engineering_writer_mutation_intents", "INSERT"),
            ("wow_engineering_writer_mutation_intents", "UPDATE"),
            ("wow_engineering_closed_writer_epochs", "INSERT"),
        ):
            assert db.execute(
                "SELECT has_table_privilege('service_role',%s,%s)",
                ("public." + table, privilege),
            ).fetchone()[0] is False
        db.execute("SET ROLE service_role")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("""INSERT INTO public.wow_engineering_closed_writer_epochs
                (incident_id,epoch,owner_id,lease_group)
                VALUES (1739,1,%s,'GLOBAL')""", (OWNER,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("""UPDATE public.wow_engineering_writer_mutation_intents
                SET state='CONFIRMED' WHERE incident_id=1739""")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("""INSERT INTO public.wow_engineering_writer_mutation_intents
                (mutation_id,incident_id,owner_id,epoch,lease_group,operation,branch,sha,
                 payload_digest,state)
                VALUES (%s,1739,%s,1,'GLOBAL','CREATE_BRANCH',%s,%s,%s,'PENDING')""",
                (str(uuid4()), OWNER, 'wow-engineering/fenced-1739-1-12345678', 'a'*40, 'b'*64))
        mutation = str(uuid4())
        assert begin(db, mutation=mutation) == 'STARTED'
        assert confirm(db, mutation) is True
        assert close(db) == 'DRAINED'


def test_writer_rpc_definers_are_attested_and_search_path_pinned():
    with connection() as db:
        rows = db.execute("""SELECT p.proname, p.prosecdef,
                pg_catalog.pg_get_userbyid(p.proowner), p.proconfig
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='public' AND p.proname IN
              ('wow_engineering_begin_writer_mutation','wow_engineering_close_writer_epoch',
               'wow_engineering_confirm_writer_mutation')""").fetchall()
        assert len(rows) == 3
        for name, is_definer, owner, settings in rows:
            assert is_definer is True, name
            assert owner == 'postgres', name
            assert 'search_path=pg_catalog' in settings, name


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_untrusted_roles_cannot_close_epoch(role):
    with connection() as db:
        claim(db)
        db.execute("SET ROLE " + role)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            close(db)


def test_trusted_gateway_role_can_close_without_delete_privilege():
    with connection() as db:
        claim(db)
        db.execute("SET ROLE service_role")
        assert close(db) == "DRAINED"


def test_legacy_claim_upsert_checks_actual_incremented_epoch():
    with connection() as db:
        claim(db)
        assert close(db) == "DRAINED"
        release(db)
        # The real legacy RPC proposes epoch=1 in BEFORE INSERT, then increments
        # the conflicting existing row. The UPDATE trigger must assess epoch=2.
        db.execute("""INSERT INTO public.wow_engineering_incident_writer_leases AS l
          (incident_id,owner_id,epoch,lease_group,state,acquired_at,expires_at,updated_at)
          VALUES (1739,'github-actions:new-worker',1,'GLOBAL','HELD',now(),now()+interval '1 hour',now())
          ON CONFLICT (incident_id) DO UPDATE SET
          owner_id=excluded.owner_id,epoch=l.epoch+1,state='HELD',
          expires_at=excluded.expires_at WHERE l.state='RELEASED' OR l.expires_at<=clock_timestamp()""")
        assert begin(db, epoch=2, owner="github-actions:new-worker") == "STARTED"


def claim_rpc(db, incident=1800, owner=OWNER, group="GLOBAL"):
    return db.execute(
        "SELECT public.wow_engineering_claim_writer_lease(%s,%s,%s,'',NULL,900)",
        (incident, owner, group)).fetchone()[0]


def check_rpc(db, incident, owner, epoch):
    return db.execute("SELECT public.wow_engineering_check_writer_lease(%s,%s,%s)",
                      (incident, owner, epoch)).fetchone()[0]


def renew_rpc(db, incident, owner, epoch):
    return db.execute("SELECT public.wow_engineering_renew_writer_lease(%s,%s,%s,900)",
                      (incident, owner, epoch)).fetchone()[0]


def release_rpc(db, incident, owner, epoch):
    return db.execute("SELECT public.wow_engineering_release_writer_lease(%s,%s,%s)",
                      (incident, owner, epoch)).fetchone()[0]


def test_service_role_cannot_mutate_lease_table_directly():
    with connection() as db:
        assert claim_rpc(db)["ok"] is True
        assert db.execute("SELECT has_table_privilege('service_role',"
                          "'public.wow_engineering_incident_writer_leases','INSERT')"
                          ).fetchone()[0] is False
        assert db.execute("SELECT has_table_privilege('service_role',"
                          "'public.wow_engineering_incident_writer_leases','UPDATE')"
                          ).fetchone()[0] is False
        db.execute("SET ROLE service_role")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("""INSERT INTO public.wow_engineering_incident_writer_leases
                (incident_id,owner_id,epoch,lease_group,state,acquired_at,expires_at,updated_at)
                VALUES (1809,%s,1,'GLOBAL','HELD',now(),now()+interval '1 hour',now())""",
                (OWNER,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("UPDATE public.wow_engineering_incident_writer_leases SET owner_id='forged-owner' WHERE incident_id=1800")
        assert check_rpc(db, 1800, OWNER, 1) is True
        assert renew_rpc(db, 1800, OWNER, 1) is True
        assert close(db, incident=1800, owner=OWNER, epoch=1) == "DRAINED"
        assert release_rpc(db, 1800, OWNER, 1) is True


def test_legacy_claim_rpc_is_security_definer_and_untrusted_roles_denied():
    with connection() as db:
        rows = db.execute("""SELECT p.proname, p.prosecdef,
                pg_catalog.pg_get_userbyid(p.proowner), p.proconfig
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='public' AND p.proname IN
              ('wow_engineering_claim_writer_lease','wow_engineering_check_writer_lease',
               'wow_engineering_renew_writer_lease','wow_engineering_release_writer_lease')""").fetchall()
        assert len(rows) == 4
        for name, is_definer, owner, settings in rows:
            assert is_definer is True, name
            assert owner == 'postgres', name
            assert 'search_path=pg_catalog' in settings, name
        for role in ("anon", "authenticated"):
            db.execute("SET ROLE " + role)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                claim_rpc(db)
            db.execute("RESET ROLE")


def test_repaired_claim_rpc_and_stale_epoch_rejected_after_takeover():
    with connection() as db:
        first = claim_rpc(db, incident=1806, owner=OWNER)
        assert first["ok"] is True and first["epoch"] == 1
        mutation = str(uuid4())
        assert begin(db, incident=1806, owner=OWNER, epoch=1, mutation=mutation) == "STARTED"
        assert db.execute(
            "SELECT public.wow_engineering_confirm_writer_mutation(%s,1806,%s,1,%s)",
            (mutation, OWNER, "b" * 64)).fetchone()[0] is True
        assert close(db, incident=1806, owner=OWNER, epoch=1) == "DRAINED"
        assert release_rpc(db, 1806, OWNER, 1) is True
        second = claim_rpc(db, incident=1806, owner="github-actions:new-worker")
        assert second["ok"] is True and second["epoch"] == 2
        assert check_rpc(db, 1806, OWNER, 1) is False
        assert renew_rpc(db, 1806, OWNER, 1) is False
        assert release_rpc(db, 1806, OWNER, 1) is False
        assert begin(db, incident=1806, owner=OWNER, epoch=1, mutation=str(uuid4())) == "DENIED"
        assert begin(db, incident=1806, owner="github-actions:new-worker", epoch=2,
                     mutation=str(uuid4())) == "STARTED"


def test_concurrent_same_incident_claims_have_single_winner():
    barrier = Barrier(2)
    owners = ["github-actions:worker-a", "github-actions:worker-b"]

    def race(owner):
        with connection() as db:
            barrier.wait(timeout=10)
            return claim_rpc(db, incident=1801, owner=owner)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=15) for f in
                   [pool.submit(race, o) for o in owners]]
    assert sorted(bool(r["ok"]) for r in results) == [False, True]
    with connection() as db:
        assert db.execute("SELECT count(*) FROM public.wow_engineering_incident_writer_leases "
                          "WHERE incident_id=1801 AND state='HELD'").fetchone()[0] == 1


def test_concurrent_distinct_incidents_same_group_cannot_both_claim():
    barrier = Barrier(2)
    incidents = [1802, 1803]

    def race(incident):
        with connection() as db:
            barrier.wait(timeout=10)
            return claim_rpc(db, incident=incident,
                             owner="github-actions:worker-" + str(incident))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=15) for f in
                   [pool.submit(race, i) for i in incidents]]
    assert sorted(bool(r["ok"]) for r in results) == [False, True]
    with connection() as db:
        assert db.execute("SELECT count(*) FROM public.wow_engineering_incident_writer_leases "
                          "WHERE state='HELD' AND lease_group='GLOBAL'"
                          ).fetchone()[0] == 1


def test_disjoint_lease_groups_can_claim_concurrently():
    with connection() as db:
        one = claim_rpc(db, incident=1804, owner="github-actions:worker-nfl", group="P0_NFL")
        two = claim_rpc(db, incident=1805, owner="github-actions:worker-nba", group="P0_NBA")
        assert one["ok"] is True and one["epoch"] == 1
        assert two["ok"] is True and two["epoch"] == 1
        assert claim_rpc(db, incident=1810, owner="github-actions:worker-global",
                         group="GLOBAL")["ok"] is False


def test_pending_mutation_blocks_legacy_claim_rpc_takeover():
    with connection() as db:
        first = claim_rpc(db, incident=1807, owner=OWNER)
        assert first["ok"] is True
        assert begin(db, incident=1807, owner=OWNER, epoch=1) == "STARTED"
        assert close(db, incident=1807, owner=OWNER, epoch=1) == "DRAINING"
        db.execute("UPDATE public.wow_engineering_incident_writer_leases "
                   "SET expires_at=clock_timestamp()-interval '1 hour' WHERE incident_id=1807")
        denied = claim_rpc(db, incident=1807, owner="github-actions:new-worker")
        assert denied["ok"] is False
        assert denied["reason"] in {"WRITER_MUTATION_IN_FLIGHT", "WRITER_EPOCH_NOT_CLOSED"}


def test_check_and_renew_rpc_reject_closed_epoch():
    with connection() as db:
        assert claim_rpc(db, incident=1808, owner=OWNER)["ok"] is True
        assert check_rpc(db, 1808, OWNER, 1) is True
        assert renew_rpc(db, 1808, OWNER, 1) is True
        assert close(db, incident=1808, owner=OWNER, epoch=1) == "DRAINED"
        assert check_rpc(db, 1808, OWNER, 1) is False
        assert renew_rpc(db, 1808, OWNER, 1) is False


def test_close_and_release_rpc_are_retry_safe_and_still_deny_new_epoch():
    with connection() as db:
        assert claim_rpc(db, incident=1811, owner=OWNER)["ok"] is True
        # A HELD lease cannot be released before its epoch is closed.
        assert release_rpc(db, 1811, OWNER, 1) is False
        assert close(db, incident=1811, owner=OWNER, epoch=1) == "DRAINED"
        assert release_rpc(db, 1811, OWNER, 1) is True
        # Exact retries are idempotent; foreign identities remain denied.
        assert close(db, incident=1811, owner=OWNER, epoch=1) == "DRAINED"
        assert release_rpc(db, 1811, OWNER, 1) is True
        assert close(db, incident=1811, owner="github-actions:other-worker", epoch=1) == "DENIED"
        assert release_rpc(db, 1811, "github-actions:other-worker", 1) is False
        takeover = claim_rpc(db, incident=1811, owner="github-actions:new-worker")
        assert takeover["ok"] is True and takeover["epoch"] == 2
        assert close(db, incident=1811, owner=OWNER, epoch=1) == "DENIED"
        assert release_rpc(db, 1811, OWNER, 1) is False
        assert claim_rpc(db, incident=1811, owner="github-actions:new-worker")["ok"] is False


@pytest.mark.parametrize("length,allowed", [(7, False), (8, True), (255, True),
                                            (256, True), (257, False)])
def test_claim_rpc_owner_id_length_boundaries(length, allowed):
    owner = ("github-actions:" + "a" * 300)[:length]
    assert len(owner) == length
    with connection() as db:
        claimed = claim_rpc(db, incident=1820, owner=owner)
        assert claimed["ok"] is allowed
        if not allowed:
            assert claimed == {"ok": False, "reason": "BAD_PROVENANCE"}
            assert begin(db, incident=1820, owner=owner, epoch=1,
                         mutation=str(uuid4())) == "DENIED"
            return
        mutation = str(uuid4())
        assert begin(db, incident=1820, owner=owner, epoch=1,
                     mutation=mutation) == "STARTED"
        assert db.execute(
            "SELECT public.wow_engineering_confirm_writer_mutation(%s,1820,%s,1,%s)",
            (mutation, owner, "b" * 64)).fetchone()[0] is True
        assert close(db, incident=1820, owner=owner, epoch=1) == "DRAINED"
        assert release_rpc(db, 1820, owner, 1) is True


@pytest.mark.parametrize("length,allowed", [(7, False), (8, True), (255, True),
                                            (256, True), (257, False)])
def test_renew_and_close_rpc_accept_the_same_owner_id_bounds(length, allowed):
    owner = ("github-actions:" + "b" * 300)[:length]
    with connection() as db:
        assert claim_rpc(db, incident=1821, owner=owner)["ok"] is allowed
        assert check_rpc(db, 1821, owner, 1) is allowed
        assert renew_rpc(db, 1821, owner, 1) is allowed
        assert (close(db, incident=1821, owner=owner, epoch=1) == "DRAINED") is allowed


@pytest.mark.parametrize("owner", [
    "github-actions:bad owner", "github-actions:bad;drop", "github-actions:bad'quote",
    "github-actions:worker|pipe", "github actions:worker", "github-actions:worker\n",
    "github-actions:worker*", "github-actions:worker%", "github-actions:worker#1",
])
def test_claim_rpc_rejects_invalid_owner_characters(owner):
    with connection() as db:
        denied = claim_rpc(db, incident=1822, owner=owner)
        assert denied == {"ok": False, "reason": "BAD_PROVENANCE"}
        assert begin(db, incident=1822, owner=owner, epoch=1,
                     mutation=str(uuid4())) == "DENIED"
        assert db.execute("SELECT count(*) FROM public.wow_engineering_incident_writer_leases"
                          ).fetchone()[0] == 0


@pytest.mark.parametrize("parameter", ["owner", "group", "incident", "ttl"])
def test_claim_rpc_null_or_invalid_inputs_deny(parameter):
    values = {"incident": 1823, "owner": OWNER, "group": "GLOBAL", "ttl": 900}
    values[parameter] = None
    with connection() as db:
        result = db.execute(
            "SELECT public.wow_engineering_claim_writer_lease(%s,%s,%s,'',NULL,%s)",
            (values["incident"], values["owner"], values["group"],
             values["ttl"])).fetchone()[0]
        assert result == {"ok": False, "reason": "BAD_PROVENANCE"}
        assert db.execute("SELECT count(*) FROM public.wow_engineering_incident_writer_leases"
                          ).fetchone()[0] == 0


def test_owner_id_null_does_not_match_begin_or_claim():
    with connection() as db:
        assert claim_rpc(db, incident=1824, owner=OWNER)["ok"] is True
        assert db.execute(
            "SELECT public.wow_engineering_check_writer_lease(%s,NULL,%s)",
            (1824, 1)).fetchone()[0] is False
        assert db.execute(
            "SELECT public.wow_engineering_claim_writer_lease(%s,NULL,%s,'',NULL,900)",
            (1824, "GLOBAL")).fetchone()[0] == {"ok": False, "reason": "BAD_PROVENANCE"}


class SqlStore:
    """The admission module's store, bound to the real RPCs as service_role."""

    def __init__(self, db):
        self.db = db
        db.execute("SET ROLE service_role")

    def renew_writer_lease(self, incident, owner, epoch, ttl):
        return self.db.execute("SELECT public.wow_engineering_renew_writer_lease(%s,%s,%s,%s)",
                               (incident, owner, epoch, ttl)).fetchone()[0]

    def lease_held_and_open(self, incident, owner, epoch):
        # The two filters of SupabaseRpcStore.lease_held_and_open, as SQL.
        return self.db.execute("""SELECT EXISTS (
            SELECT 1 FROM public.wow_engineering_incident_writer_leases
            WHERE incident_id=%s AND owner_id=%s AND epoch=%s AND state='HELD')
          AND NOT EXISTS (SELECT 1 FROM public.wow_engineering_closed_writer_epochs
            WHERE incident_id=%s AND epoch>=%s)""",
            (incident, owner, epoch, incident, epoch)).fetchone()[0]

    def close_epoch(self, incident, owner, epoch, group):
        return close(self.db, incident, owner, epoch, group)

    def release_writer_lease(self, incident, owner, epoch):
        return release_rpc(self.db, incident, owner, epoch)

    def claim_writer_lease(self, incident, owner, group):
        from v17.engineering_fenced_writer import FencingHold
        value = claim_rpc(self.db, incident, owner, group)
        if value["ok"] is not True:
            raise FencingHold(value["reason"])
        return value


def _expired_receipt(db, tmp_path):
    import json
    claim(db)
    db.execute("""UPDATE public.wow_engineering_incident_writer_leases
        SET expires_at=clock_timestamp()-interval '1 minute' WHERE incident_id=1739""")
    path = tmp_path / "lease.json"
    path.write_text(json.dumps([{"incident_id": 1739, "owner_id": OWNER, "epoch": 1,
                                 "lease_group": "GLOBAL"}]))
    return path


def test_delivery_resumes_its_expired_lease_on_a_new_epoch(tmp_path):
    import json
    from v17 import engineering_writer_admission as admission
    with connection() as db:
        path = _expired_receipt(db, tmp_path)
        # Expiry alone does not tombstone the epoch. The same run can still
        # resume before any other claim; a competing claim after expiry is the
        # orphan-recovery path and is proven separately.
        admission.resume(path, store=SqlStore(db), expected_owner=OWNER)
        assert json.loads(path.read_text())[0]["epoch"] == 2
        assert begin(db, epoch=1) == "DENIED"
        assert begin(db, epoch=2) == "STARTED"


def test_delivery_cannot_resume_an_epoch_somebody_closed(tmp_path):
    from v17 import engineering_writer_admission as admission
    with connection() as db:
        path = _expired_receipt(db, tmp_path)
        assert close(db) == "DRAINED"
        with pytest.raises(admission.AdmissionError, match="LEASE_LOST:1739"):
            admission.resume(path, store=SqlStore(db), expected_owner=OWNER)
        assert begin(db, epoch=2) == "DENIED"


def test_delivery_yields_when_another_incident_holds_the_group(tmp_path):
    from v17 import engineering_writer_admission as admission
    from v17.engineering_fenced_writer import FencingHold
    with connection() as db:
        path = _expired_receipt(db, tmp_path)
        assert claim_rpc(db, 1800, "github-actions:other:9")["ok"] is True
        with pytest.raises(FencingHold, match="WRITER_LEASE_GROUP_CONFLICT"):
            admission.resume(path, store=SqlStore(db), expected_owner=OWNER)
        assert not path.exists()


def expire(db, incident):
    db.execute("UPDATE public.wow_engineering_incident_writer_leases "
               "SET expires_at=clock_timestamp()-interval '1 hour' WHERE incident_id=%s",
               (incident,))


def orphans(db):
    return db.execute(
        "SELECT public.wow_engineering_orphaned_writer_mutations()").fetchone()[0]


def test_crashed_runner_lease_is_reclaimable_after_expiry_and_stays_fenced():
    dead, fresh = "github-actions:1:1:dead", "github-actions:2:1:next"
    with connection() as db:
        assert claim_rpc(db, incident=1830, owner=dead)["epoch"] == 1
        assert claim_rpc(db, incident=1830, owner=fresh)["ok"] is False
        expire(db, 1830)
        taken = claim_rpc(db, incident=1830, owner=fresh)
        assert taken["ok"] is True and taken["epoch"] == 2
        assert db.execute("SELECT owner_id FROM public.wow_engineering_closed_writer_epochs "
                          "WHERE incident_id=1830 AND epoch=1").fetchone()[0] == dead
        assert begin(db, incident=1830, owner=dead, epoch=1) == "DENIED"
        assert renew_rpc(db, 1830, dead, 1) is False
        assert release_rpc(db, 1830, dead, 1) is False
        assert close(db, incident=1830, owner=dead, epoch=1) == "DENIED"
        assert begin(db, incident=1830, owner=fresh, epoch=2) == "STARTED"


def test_refused_takeover_does_not_close_the_expired_epoch():
    with connection() as db:
        assert claim_rpc(db, incident=1831, owner=OWNER)["ok"] is True
        expire(db, 1831)
        assert claim_rpc(db, incident=1832, owner="github-actions:other")["ok"] is True
        assert claim_rpc(db, incident=1831, owner="github-actions:next") == {
            "ok": False, "reason": "WRITER_LEASE_GROUP_CONFLICT"}
        assert db.execute("SELECT count(*) FROM public.wow_engineering_closed_writer_epochs "
                          "WHERE incident_id=1831").fetchone()[0] == 0


def test_orphaned_pending_write_blocks_group_until_confirmed_then_recovers():
    mutation = str(uuid4())
    with connection() as db:
        assert claim_rpc(db, incident=1833, owner=OWNER)["ok"] is True
        assert begin(db, incident=1833, mutation=mutation) == "STARTED"
        assert orphans(db) == []
        expire(db, 1833)
        for incident in (1833, 1834):
            assert claim_rpc(db, incident=incident, owner="github-actions:next")["ok"] is False
        assert [row["mutation_id"] for row in orphans(db)] == [mutation]
        assert confirm_intent(db, mutation, incident=1833) is True
        assert orphans(db) == []
        assert claim_rpc(db, incident=1833, owner="github-actions:next")["epoch"] == 2


def test_concurrent_takeover_of_a_dead_lease_has_one_winner():
    with connection() as db:
        assert claim_rpc(db, incident=1835, owner=OWNER)["ok"] is True
        expire(db, 1835)
    barrier = Barrier(2)

    def race(owner):
        with connection() as db:
            barrier.wait(timeout=10)
            return claim_rpc(db, incident=1835, owner=owner)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=15) for f in [
            pool.submit(race, o) for o in ("github-actions:racer-a", "github-actions:racer-b")]]
    assert sorted(bool(r["ok"]) for r in results) == [False, True]
    assert [r["epoch"] for r in results if r["ok"]] == [2]


def test_orphan_listing_is_service_role_only():
    with connection() as db:
        for role in ("anon", "authenticated"):
            db.execute("SET ROLE " + role)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                orphans(db)
            db.execute("RESET ROLE")
        db.execute("SET ROLE service_role")
        assert orphans(db) == []
