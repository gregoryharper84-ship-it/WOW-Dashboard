from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from ncaaf_feature_compiler import (
    NCAAFFeatureCompileBlocked,
    REQUIRED_SCOPED_KEYS,
    compile_training_feature_row,
    _paged,
)
from ncaaf_feature_transform import model_features_from_snapshot


START = datetime(2026, 9, 20, 23, 0, tzinfo=timezone.utc)


def game() -> dict:
    return {
        "training_game_id": "00000000-0000-0000-0000-000000000001",
        "official_event_id": "evt-1",
        "event_start_time": START.isoformat(),
        "home_team": "Texas",
        "away_team": "Oklahoma",
        "neutral_site": False,
        "home_won": True,
        "can_execute": False,
    }


def _row(kind: str, scope: str, *, idx: int, value: float = 1.0) -> dict:
    team = None
    if scope == "HOME":
        team = "Texas"
    elif scope == "AWAY":
        team = "Oklahoma"
    payload: dict[str, float] = {"value": value}
    if kind == "REST_TRAVEL":
        payload = {"rest_days": 7.0}
        if scope == "AWAY":
            payload["travel_distance_miles"] = 191.0
    elif kind == "WEATHER":
        payload = {"wind_mph": 8.0, "precip_probability": 0.2, "temperature_f": 81.0}
    return {
        "evidence_id": f"ev-{idx}",
        "official_event_id": "evt-1",
        "event_start_time": START.isoformat(),
        "evidence_kind": kind,
        "scope": scope,
        "team": team,
        "source_provider": "TEST_APPROVED_PROVIDER",
        "evidence_timestamp": (START - timedelta(hours=4) + timedelta(seconds=idx)).isoformat(),
        "payload": payload,
        "payload_sha256": f"{idx + 1:064x}"[-64:],
        "provenance_grade": "A",
        "blocker_codes": [],
        "can_execute": False,
    }


def complete_evidence() -> list[dict]:
    rows: list[dict] = []
    for i, (kind, scope) in enumerate(REQUIRED_SCOPED_KEYS):
        # QB certainty is explicitly a bounded probability-like confidence
        # feature and must stay in [0, 1]. Other numeric evidence families use
        # deliberately varied values to exercise the transform without implying
        # a shared scale across unrelated features.
        if kind == "QB_CERTAINTY":
            value = 0.8 if scope == "HOME" else 0.7
        else:
            value = float(i + 1) / 10.0
        rows.append(_row(kind, scope, idx=i, value=value))
    return rows


def test_complete_pregame_evidence_compiles_exact_model_feature_contract():
    compiled = compile_training_feature_row(game(), complete_evidence())
    assert compiled["feature_schema_version"] == "NCAAF_FEATURES_V1"
    assert compiled["market_home_no_vig"] is None
    assert compiled["market_away_no_vig"] is None
    assert compiled["market_timestamp"] is None
    assert compiled["can_execute"] is False
    assert compiled["feature_source_manifest"]["market_features_used"] is False
    assert compiled["feature_source_manifest"]["can_execute"] is False
    assert datetime.fromisoformat(compiled["feature_as_of"]) < START

    # This is the strongest schema check: the output must be consumable by the
    # exact shared training/serving transform without defaults or market priors.
    transformed = model_features_from_snapshot({**compiled, **game()})
    assert len(transformed) == 18
    assert "power_delta" in transformed
    assert "weather_precip_probability" in transformed


def test_missing_required_evidence_fails_closed_instead_of_imputing():
    rows = complete_evidence()
    rows = [row for row in rows if not (row["evidence_kind"] == "QB_VALUE" and row["scope"] == "AWAY")]
    with pytest.raises(NCAAFFeatureCompileBlocked) as caught:
        compile_training_feature_row(game(), rows)
    assert caught.value.code == "NCAAF_MODEL_FEATURE_EVIDENCE_INCOMPLETE"
    assert "QB_VALUE:AWAY" in caught.value.blockers


def test_post_start_evidence_is_ineligible_and_cannot_leak_into_training():
    rows = complete_evidence()
    target = next(row for row in rows if row["evidence_kind"] == "TEAM_POWER" and row["scope"] == "HOME")
    target["evidence_timestamp"] = (START + timedelta(seconds=1)).isoformat()
    with pytest.raises(NCAAFFeatureCompileBlocked) as caught:
        compile_training_feature_row(game(), rows)
    assert caught.value.code == "NCAAF_MODEL_FEATURE_EVIDENCE_INCOMPLETE"
    assert "TEAM_POWER:HOME" in caught.value.blockers


def test_team_identity_mismatch_cannot_supply_a_feature():
    rows = complete_evidence()
    target = next(row for row in rows if row["evidence_kind"] == "OFF_EPA" and row["scope"] == "HOME")
    target["team"] = "Not Texas"
    with pytest.raises(NCAAFFeatureCompileBlocked) as caught:
        compile_training_feature_row(game(), rows)
    assert caught.value.code == "NCAAF_MODEL_FEATURE_EVIDENCE_INCOMPLETE"
    assert "OFF_EPA:HOME" in caught.value.blockers


def test_latest_eligible_pregame_evidence_wins_deterministically():
    rows = complete_evidence()
    original = next(row for row in rows if row["evidence_kind"] == "TEAM_POWER" and row["scope"] == "HOME")
    newer = deepcopy(original)
    newer["evidence_id"] = "ev-newer"
    newer["payload_sha256"] = "f" * 64
    newer["payload"] = {"value": 99.0}
    newer["evidence_timestamp"] = (START - timedelta(minutes=5)).isoformat()
    rows.append(newer)
    compiled = compile_training_feature_row(game(), rows)
    assert compiled["home_power_rating"] == 99.0


def test_market_evidence_never_enters_fitted_feature_manifest_or_values():
    rows = complete_evidence()
    rows.append({
        **_row("WEATHER", "EVENT", idx=900),
        "evidence_id": "market-1",
        "evidence_kind": "MARKET_NO_VIG",
        "payload": {"home_no_vig": 0.99, "away_no_vig": 0.01},
        "payload_sha256": "e" * 64,
    })
    compiled = compile_training_feature_row(game(), rows)
    assert compiled["market_home_no_vig"] is None
    assert compiled["market_away_no_vig"] is None
    assert all(
        item["evidence_kind"] != "MARKET_NO_VIG"
        for item in compiled["feature_source_manifest"]["evidence"]
    )


def test_invalid_numeric_payload_is_typed_and_never_persistable():
    rows = complete_evidence()
    target = next(row for row in rows if row["evidence_kind"] == "QB_CERTAINTY" and row["scope"] == "HOME")
    target["payload"] = {"value": 1.5}
    with pytest.raises(NCAAFFeatureCompileBlocked) as caught:
        compile_training_feature_row(game(), rows)
    assert caught.value.code == "NCAAF_MODEL_FEATURE_PAYLOAD_INVALID"
    assert "QB_CERTAINTY:HOME:OUT_OF_RANGE" in caught.value.blockers


class _PagedQuery:
    def __init__(self, db, table):
        self.db = db
        self.table_name = table
        self.order_key = None
        self.columns = ""
        self.start = self.end = 0

    def select(self, columns):
        self.columns = columns
        return self

    def order(self, column):
        self.order_key = column
        self.db.order_calls.append((self.table_name, column))
        return self

    def range(self, start, end):
        self.start, self.end = start, end
        return self

    def execute(self):
        from types import SimpleNamespace
        if self.order_key is None:
            raise AssertionError("All NCAAF pagination must use an explicit total order")
        rows = sorted(self.db.rows[self.table_name], key=lambda row: str(row.get(self.order_key) or ""))
        return SimpleNamespace(data=rows[self.start:self.end + 1])


class _PagedDB:
    def __init__(self, rows):
        self.rows = rows
        self.order_calls = []

    def table(self, table):
        return _PagedQuery(self, table)


@pytest.mark.parametrize("table,key", [
    ("wow_ncaaf_training_games", "training_game_id"),
    ("wow_ncaaf_pregame_evidence", "evidence_id"),
    ("wow_ncaaf_training_features", "feature_row_id"),
])
def test_feature_source_pages_have_stable_total_order_and_no_omissions(table, key):
    db = _PagedDB({table: [{key: "c"}, {key: "a"}, {key: "b"}]})
    rows = _paged(db, table, "value", page_size=2)
    assert [row[key] for row in rows] == ["a", "b", "c"]
    assert db.order_calls == [(table, key), (table, key)]
    assert all(row[key] for row in rows)


@pytest.mark.parametrize("rows,reason", [
    ([{"training_game_id": "a"}, {"training_game_id": "a"}], "ROW_ID_DUPLICATED"),
    ([{"training_game_id": "a"}, {"bad_key": "b"}], "ROW_ID_MISSING"),
])
def test_feature_source_pagination_rejects_duplicate_or_missing_identity(rows, reason):
    table = "wow_ncaaf_training_games"
    with pytest.raises(NCAAFFeatureCompileBlocked) as caught:
        _paged(_PagedDB({table: rows}), table, "training_game_id", page_size=1)
    assert caught.value.code == "NCAAF_FEATURE_PAGINATION_INVALID"
    assert f"{table}:{reason}" in caught.value.blockers


def test_feature_source_pagination_does_not_accept_unknown_table_or_zero_page_size():
    table = "wow_ncaaf_training_games"
    db = _PagedDB({table: []})
    with pytest.raises(ValueError):
        _paged(db, "other_table", "training_game_id")
    with pytest.raises(ValueError):
        _paged(db, table, "training_game_id", page_size=0)


class _MaterializeQuery:
    def __init__(self, db, table):
        self.db = db
        self.table_name = table
        self.order_key = None
        self.start = 0
        self.end = 999
        self.payload = None
        self.filters = {}

    def select(self, _columns):
        return self

    def order(self, column):
        self.order_key = column
        return self

    def range(self, start, end):
        self.start, self.end = start, end
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def limit(self, n):
        self.end = n - 1
        return self

    def insert(self, payload):
        self.payload = dict(payload)
        return self

    def execute(self):
        from types import SimpleNamespace
        if self.payload is not None:
            row = dict(self.payload)
            row.setdefault("feature_row_id", f"feat-{len(self.db.rows[self.table_name]) + 1}")
            if self.db.persist_insert:
                self.db.rows[self.table_name].append(row)
            if self.db.insert_representation == "empty":
                return SimpleNamespace(data=[])
            return SimpleNamespace(data=[row])
        rows = list(self.db.rows[self.table_name])
        if self.filters:
            rows = [row for row in rows if all(row.get(k) == v for k, v in self.filters.items())]
        if self.order_key:
            rows.sort(key=lambda row: str(row.get(self.order_key) or ""))
        return SimpleNamespace(data=rows[self.start:self.end + 1])


class _MaterializeDB:
    def __init__(self, rows, *, insert_representation="row", persist_insert=True):
        self.rows = rows
        self.insert_representation = insert_representation
        self.persist_insert = persist_insert

    def table(self, table):
        return _MaterializeQuery(self, table)


def _settled_game():
    row = game()
    row["season"] = 2026
    return row


def test_empty_pregame_evidence_does_not_persist_or_impute_v1_features():
    from ncaaf_feature_compiler import materialize_complete_training_features

    db = _MaterializeDB({
        "wow_ncaaf_training_games": [_settled_game()],
        "wow_ncaaf_pregame_evidence": [],
        "wow_ncaaf_training_features": [],
    })
    report = materialize_complete_training_features(db)
    assert report["status"] == "BLOCKED"
    assert report["features_persisted"] == 0
    assert report["evidence_rows_seen"] == 0
    assert report["empty_evidence_blocker"] == "NCAAF_PREGAME_EVIDENCE_EMPTY"
    assert report["blocker_counts"]["NCAAF_MODEL_FEATURE_EVIDENCE_INCOMPLETE"] == 1
    assert db.rows["wow_ncaaf_training_features"] == []
    assert report["can_execute"] is False


def test_complete_pregame_evidence_persists_disposable_v1_feature_row():
    from ncaaf_feature_compiler import materialize_complete_training_features

    db = _MaterializeDB({
        "wow_ncaaf_training_games": [_settled_game()],
        "wow_ncaaf_pregame_evidence": complete_evidence(),
        "wow_ncaaf_training_features": [],
    })
    report = materialize_complete_training_features(db)
    assert report["status"] == "COMPLETE"
    assert report["features_persisted"] == 1
    assert report["empty_evidence_blocker"] is None
    stored = db.rows["wow_ncaaf_training_features"][0]
    assert stored["training_game_id"] == game()["training_game_id"]
    assert stored["feature_schema_version"] == "NCAAF_FEATURES_V1"
    assert stored["can_execute"] is False
    assert stored["market_home_no_vig"] is None


def test_minimal_insert_readback_counts_a_confirmed_v1_feature_row():
    from ncaaf_feature_compiler import materialize_complete_training_features

    db = _MaterializeDB({
        "wow_ncaaf_training_games": [_settled_game()],
        "wow_ncaaf_pregame_evidence": complete_evidence(),
        "wow_ncaaf_training_features": [],
    }, insert_representation="empty")
    report = materialize_complete_training_features(db)
    assert report["status"] == "COMPLETE"
    assert report["features_persisted"] == 1
    assert report["blocked_games"] == 0
    assert len(db.rows["wow_ncaaf_training_features"]) == 1
    assert report["can_execute"] is False


def test_unconfirmed_insert_does_not_count_as_a_persisted_v1_feature_row():
    from ncaaf_feature_compiler import materialize_complete_training_features

    db = _MaterializeDB({
        "wow_ncaaf_training_games": [_settled_game()],
        "wow_ncaaf_pregame_evidence": complete_evidence(),
        "wow_ncaaf_training_features": [],
    }, insert_representation="empty", persist_insert=False)
    report = materialize_complete_training_features(db)
    assert report["status"] == "BLOCKED"
    assert report["features_persisted"] == 0
    assert report["blocked_games"] == 1
    assert report["blocker_counts"]["NCAAF_FEATURE_PERSIST_UNCONFIRMED"] == 1
    assert report["blocker_samples"][0]["code"] == "NCAAF_FEATURE_PERSIST_UNCONFIRMED"
    assert db.rows["wow_ncaaf_training_features"] == []
    assert report["can_execute"] is False
