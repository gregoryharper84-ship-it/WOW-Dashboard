from __future__ import annotations

import json

import pytest

from v17 import scout_brain_persistence as persistence


def _row():
    return {
        "official_event_id": "evt-1",
        "sport_key": "baseball_mlb",
        "commence_time": "2026-09-14T20:00:00Z",
        "home_team": "Texas Rangers",
        "away_team": "Houston Astros",
        "route": "LLP_TEAM_BETTING_ENGINE",
        "controlling_specialist_route": "LLP_TEAM_BETTING_ENGINE",
        "scout_team_id": "MLB_SCOUT_TEAM",
        "research_status": "RESEARCH_INTEREST_LOW",
        "data_completeness": 100.0,
        "source_freshness_score": 96.0,
        "market_evidence_status": "AVAILABLE",
        "market_evidence": {
            "bookmaker": "ESPN",
            "source_provider": "ESPN_SCOREBOARD_RESEARCH_FALLBACK",
            "source_class": "SECONDARY_MEDIA",
            "market_key": "h2h",
            "outcome_name": "Texas Rangers",
            "price": -120,
            "market_last_update": "2026-09-14T19:58:00Z",
            "prediction_authority": False,
            "can_execute": False,
        },
        "can_execute": False,
    }


def test_source_snapshot_identity_is_deterministic_and_non_candidate_scoped():
    row = _row()
    evidence = row["market_evidence"]
    sid1, payload1, hash1 = persistence.stable_source_snapshot_id(row, evidence)
    sid2, payload2, hash2 = persistence.stable_source_snapshot_id(row, dict(evidence))
    assert sid1 == sid2
    assert payload1 == payload2
    assert hash1 == hash2
    changed = dict(evidence)
    changed["price"] = -125
    sid3, _, _ = persistence.stable_source_snapshot_id(row, changed)
    assert sid3 != sid1


def test_observation_text_is_compact_and_resolves_to_full_source_snapshot():
    row = _row()
    row["market_evidence"]["raw_quote_payload"] = "x" * 4096
    evidence = row["market_evidence"]
    observation = persistence.observation_rows("candidate-1", row)[0]
    snapshot_id, payload, payload_hash = persistence.stable_source_snapshot_id(row, evidence)
    summary = json.loads(observation[6])
    reference = json.loads(observation[7])

    assert summary["source_snapshot_id"] == snapshot_id
    assert summary["payload_hash"] == payload_hash
    assert observation[10] == payload_hash
    assert reference == {"source_snapshot_id": snapshot_id, "payload_hash": payload_hash}
    assert json.loads(payload) == evidence
    assert "market_evidence" not in summary
    assert len(observation[6]) < len(payload)


def test_priority_score_counts_list_evidence_rows():
    row = _row()
    row["market_evidence"] = [dict(row["market_evidence"]), {**row["market_evidence"], "bookmaker": "BetMGM"}]
    assert persistence.priority_score(row) == 39.0


def test_history_snapshot_references_evidence_without_copying_payload():
    row = _row()
    row["market_evidence"] = [
        {**row["market_evidence"], "quote_blob": "x" * 4096, "bookmaker": f"book-{index}"}
        for index in range(100)
    ]
    row["evidence_slice"] = {"index": 0, "offset": 0, "count": 100, "total": 250, "final": False}

    compact = persistence.compact_history_snapshot(row)
    encoded = json.dumps(compact, sort_keys=True, separators=(",", ":"))
    original = json.dumps(row, sort_keys=True, separators=(",", ":"))

    assert "market_evidence" not in compact
    assert "evidence_slice" not in compact
    assert compact["evidence_row_count"] == 250
    assert compact["evidence_reference"] == (
        "wow_scout.observations,wow_scout.source_snapshots,wow_scout.candidate_source_links"
    )
    assert compact["can_execute"] is False
    assert len(encoded) < len(original) / 100


def test_history_snapshot_rejects_invalid_evidence_slice_total():
    row = _row()
    row["evidence_slice"] = {"total": -1}
    with pytest.raises(ValueError, match="SCOUT_EVIDENCE_TOTAL_INVALID"):
        persistence.compact_history_snapshot(row)


class FakeCursor:
    def __init__(self):
        self.statements = []
        self._fetchone = (True,)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.statements.append((" ".join(sql.split()), params))
        if "returning (xmax = 0)" in sql:
            self._fetchone = (True,)

    def fetchone(self):
        return self._fetchone


class FakeConnection:
    def __init__(self):
        self.cur = FakeCursor()
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return self.cur

    def commit(self):
        self.committed = True


def test_persist_handoff_writes_observation_snapshot_and_link(monkeypatch):
    conn = FakeConnection()
    monkeypatch.setattr(persistence, "database_url", lambda: "postgresql://unused")
    monkeypatch.setattr(persistence.psycopg, "connect", lambda url: conn)
    handoff = {
        "status": "DISCOVERY_COMPLETE",
        "run_id": "run-1",
        "research_run_id": "research-1",
        "model_handoff": {"team_event_candidates": [_row()], "prop_candidates": []},
        "can_execute": False,
    }
    result = persistence.persist_handoff(handoff)
    sql = "\n".join(statement for statement, _ in conn.cur.statements)
    assert "insert into wow_scout.observations" in sql
    assert "insert into wow_scout.source_snapshots" in sql
    assert "insert into wow_scout.candidate_source_links" in sql
    observation_params = next(
        params for statement, params in conn.cur.statements
        if "insert into wow_scout.observations" in statement
    )
    source_snapshot_params = next(
        params for statement, params in conn.cur.statements
        if "insert into wow_scout.source_snapshots" in statement
    )
    observation_reference = json.loads(observation_params[7])
    assert observation_reference == {
        "source_snapshot_id": source_snapshot_params[0],
        "payload_hash": source_snapshot_params[10],
    }
    assert observation_params[10] == source_snapshot_params[10]
    assert json.loads(source_snapshot_params[9]) == _row()["market_evidence"]
    link_sql, link_params = next(
        (statement, params)
        for statement, params in conn.cur.statements
        if "insert into wow_scout.candidate_source_links" in statement
    )
    assert "'{}'::jsonb" in link_sql
    assert link_params == (persistence.stable_candidate_id(_row()), source_snapshot_params[0])
    history_sql, history_params = next(
        (statement, params)
        for statement, params in conn.cur.statements
        if "insert into wow_scout.candidate_history" in statement
    )
    history_snapshot = json.loads(history_params[10])
    assert "where not exists" in history_sql
    assert "market_evidence" not in history_snapshot
    assert "evidence_slice" not in history_snapshot
    assert history_snapshot["evidence_row_count"] == 1
    assert history_snapshot["evidence_reference"] == (
        "wow_scout.observations,wow_scout.source_snapshots,wow_scout.candidate_source_links"
    )
    assert history_snapshot["can_execute"] is False
    assert history_params[11] == history_params[0]
    assert history_params[12] == history_params[1]
    assert result["observation_count"] == 1
    assert result["source_snapshot_count"] == 1
    assert result["candidate_source_link_count"] == 1
    assert result["can_execute"] is False
    assert conn.committed is True
