import hashlib
import json

from v17 import research_source_snapshot_store as snapshot_store
from v17.research_identity_reconciliation import IdentityResolution
from v17.research_source_adapters import ResearchFetchResult
from v17.research_source_snapshot_store import snapshot_id_for


def test_snapshot_identity_is_stable_for_same_payload():
    a = ResearchFetchResult(True, "SPORTSDATAIO", "americanfootball_nfl", "injuries", "ESTABLISHED_STATS_PROVIDER", data=[{"PlayerID": 1}], observed_at="2026-09-12T04:00:00Z")
    b = ResearchFetchResult(True, "SPORTSDATAIO", "americanfootball_nfl", "injuries", "ESTABLISHED_STATS_PROVIDER", data=[{"PlayerID": 1}], observed_at="2026-09-12T05:00:00Z")
    assert snapshot_id_for(a) == snapshot_id_for(b)


def test_snapshot_identity_changes_when_provider_payload_changes():
    a = ResearchFetchResult(True, "SPORTSDATAIO", "americanfootball_nfl", "injuries", "ESTABLISHED_STATS_PROVIDER", data=[{"PlayerID": 1, "Status": "Questionable"}])
    b = ResearchFetchResult(True, "SPORTSDATAIO", "americanfootball_nfl", "injuries", "ESTABLISHED_STATS_PROVIDER", data=[{"PlayerID": 1, "Status": "Out"}])
    assert snapshot_id_for(a) != snapshot_id_for(b)


def test_unresolved_identity_has_no_prediction_or_execution_authority():
    result = IdentityResolution(status="IDENTITY_UNRESOLVED", provider="SPORTSDATAIO", sport_key="americanfootball_ncaaf", entity_type="TEAM", provider_entity_id="123", reason_code="VERIFIED_PROVIDER_MAPPING_MISSING")
    payload = result.to_dict()
    assert payload["verified"] is False
    assert payload["prediction_authority"] is False
    assert payload["can_execute"] is False


def test_linked_identity_still_has_no_prediction_or_execution_authority():
    result = IdentityResolution(status="LINKED", provider="SPORTSDATAIO", sport_key="baseball_mlb", entity_type="TEAM", provider_entity_id="15", canonical_entity_id="mlb:LAD", canonical_name="Los Angeles Dodgers", verified=True)
    payload = result.to_dict()
    assert payload["verified"] is True
    assert payload["prediction_authority"] is False
    assert payload["can_execute"] is False


class _Cursor:
    def __init__(self):
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.statements.append((" ".join(sql.split()), params))


class _Connection:
    def __init__(self):
        self.cur = _Cursor()
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return self.cur

    def commit(self):
        self.committed = True


def test_source_snapshot_replay_sql_omits_observed_at_and_guards_unchanged_update(monkeypatch):
    result = ResearchFetchResult(
        True,
        "SPORTSDATAIO",
        "americanfootball_nfl",
        "injuries",
        "ESTABLISHED_STATS_PROVIDER",
        data=[{"PlayerID": 1, "Status": "Questionable"}],
        status=200,
        code="SOURCE_FETCH_OK",
        observed_at="2026-09-12T04:00:00Z",
    )
    conn = _Connection()
    monkeypatch.setattr(snapshot_store, "database_url", lambda: "postgresql://unused")
    monkeypatch.setattr(snapshot_store.psycopg, "connect", lambda url: conn)

    receipt = snapshot_store.persist_source_result(result)

    sql, params = conn.cur.statements[0]
    lowered = sql.lower()
    assert "insert into wow_scout.source_snapshots" in lowered
    assert "on conflict (snapshot_id) do update set" in lowered
    update_clause = lowered.split("on conflict (snapshot_id) do update set", 1)[1].split(" where ", 1)[0]
    assert "observed_at" not in update_clause
    where_clause = lowered.split(" where ", 1)[1]
    assert "observed_at" not in where_clause
    for condition in (
        "source_status is distinct from excluded.source_status",
        "source_code is distinct from excluded.source_code",
        "source_http_status is distinct from excluded.source_http_status",
        "payload is distinct from excluded.payload",
        "payload_hash is distinct from excluded.payload_hash",
        "prediction_authority is distinct from false",
        "can_execute is distinct from false",
    ):
        assert condition in where_clause
    payload_hash = hashlib.sha256(
        json.dumps(result.data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    sid = snapshot_id_for(result)
    assert params[0] == sid
    assert params[5] == "2026-09-12T04:00:00Z"
    assert params[10] == payload_hash
    assert receipt == {
        "snapshot_id": sid,
        "provider": "SPORTSDATAIO",
        "sport_key": "americanfootball_nfl",
        "capability": "injuries",
        "source_status": "OK",
        "source_code": "SOURCE_FETCH_OK",
        "prediction_authority": False,
        "can_execute": False,
    }
    assert conn.committed is True
