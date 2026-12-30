from datetime import datetime, timedelta, timezone
from threading import Barrier, Lock

import pytest

from v17.cross_sport_certification_inventory import CERTIFICATION_SPORTS
from v17.prop_capability_manifest import BUILD_REQUIRED, DECLARED_PROP_LANES
from v17.prop_universal_forward_evidence import (
    COLLECTOR_GENERIC,
    COLLECTOR_NONE,
    COLLECTOR_SEPARATE,
    MODEL_BUILD_REQUIRED,
    UniversalPropForwardEvidenceRequest,
    build_forward_evidence_inventory,
    run_generic_forward_route,
    run_universal_prop_forward_evidence,
)


NOW = datetime(2026, 9, 16, 18, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _save_clock(monkeypatch):
    monkeypatch.setattr("v17.prop_forward_lock.lock_clock", lambda: NOW)


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table, rows):
        self.db = db
        self.table = table
        self.rows = list(rows)
        self._limit = None
        self._upsert = None

    def select(self, *_args): return self
    def eq(self, field, value):
        self.rows = [row for row in self.rows if row.get(field) == value]
        return self
    def gt(self, field, value):
        self.rows = [row for row in self.rows if str(row.get(field) or "") > str(value)]
        return self
    def in_(self, field, values):
        allowed = set(values)
        self.rows = [row for row in self.rows if row.get(field) in allowed]
        return self
    def order(self, field, desc=False):
        self.rows.sort(key=lambda row: str(row.get(field) or ""), reverse=desc)
        return self
    def limit(self, value):
        self._limit = value
        return self
    def range(self, start, end):
        self.rows = self.rows[start:end + 1]
        return self
    def upsert(self, payload, **_kwargs):
        self._upsert = dict(payload)
        self._upsert_conflict = tuple(
            field.strip() for field in str(_kwargs.get("on_conflict") or "").split(",")
            if field.strip()
        )
        self._upsert_ignore_duplicates = _kwargs.get("ignore_duplicates") is True
        return self
    def execute(self):
        if self._upsert is not None:
            rows = self.db.tables.setdefault(self.table, [])
            existing = next((row for row in rows if self._upsert_conflict and all(
                row.get(field) == self._upsert.get(field) for field in self._upsert_conflict
            )), None)
            if existing is not None:
                if self._upsert_ignore_duplicates:
                    return _Result([])
                existing.update(self._upsert)
                return _Result([existing])
            rows.append(self._upsert)
            return _Result([self._upsert])
        data = self.rows[: self._limit] if self._limit is not None else self.rows
        return _Result(data)


class _Db:
    def __init__(self, tables):
        self.tables = {name: list(rows) for name, rows in tables.items()}
    def table(self, name):
        return _Query(self, name, self.tables.setdefault(name, []))


class _Req:
    def __init__(self, **kwargs):
        self.payload = kwargs


class _Market:
    ScorePropRequest = _Req

    def score_prop(self, req, _identity):
        direction = req.payload["direction"]
        p_more, p_less, p_push = 0.62, 0.36, 0.02
        return {
            "probability_publishable": False,
            "research_only": True,
            "acquisition_evidence": {"evidence_snapshot_id": req.payload.get("source_snapshot_id")},
            "research_model_output": {
                "raw_specialist_probability": p_more if direction == "MORE" else p_less,
                "raw_probability_more": p_more,
                "raw_probability_less": p_less,
                "push_probability": p_push,
                "provider_identity": "WOW_PROP_FITTED_MODEL_V1",
                "model_family": "WNBA_PROP_POISSON_LOGGLM_V1",
                "model_artifact_version": "WNBA_POINTS_MODEL_V1",
                "model_artifact_checksum": "a" * 64,
                "calibration_status": "PRECALIBRATION_SHRINKAGE",
                "calibration_version": "WNBA_PROP_PRECALIBRATION_BOOTSTRAP_V1",
                "model_timestamp": NOW.isoformat(),
            },
            "blockers": ["FORWARD_CALIBRATION_CERTIFICATION_REQUIRED"],
        }


def _snapshot(snapshot_id, *, captured_minutes=10):
    return {
        "source_snapshot_id": snapshot_id,
        "captured_at": (NOW - timedelta(minutes=captured_minutes)).isoformat(),
        "event_id": "WNBA:TEST-1",
        "event_start_time": (NOW + timedelta(hours=2)).isoformat(),
        "sport": "WNBA",
        "player": "Test Player",
        "team": "AAA",
        "opponent": "BBB",
        "stat_type": "POINTS",
        "line": 20.5,
        "hydration_status": "PASS",
        "blockers": [],
    }


def test_inventory_accounts_for_every_declared_route_and_required_sport():
    rows = build_forward_evidence_inventory()
    route_rows = {
        (row["sport"], row["stat_type"]): row
        for row in rows
        if row["stat_type"] != "__SPORT_PROP_CATEGORY_INVENTORY__"
    }
    assert set(route_rows) == set(DECLARED_PROP_LANES)
    assert set(CERTIFICATION_SPORTS).issubset({row["sport"] for row in rows})
    assert all(row["can_execute"] is False for row in rows)


def test_cross_sport_build_targets_are_visible_but_have_no_phantom_collector():
    rows = build_forward_evidence_inventory()
    ncaaf_rows = [row for row in rows if row["sport"] == "NCAAF"]
    assert ncaaf_rows
    assert all(row["stat_type"] != "__SPORT_PROP_CATEGORY_INVENTORY__" for row in ncaaf_rows)
    assert all(row["declared_lane_status"] == BUILD_REQUIRED for row in ncaaf_rows)
    assert all(row["controlling_specialist"] is None for row in ncaaf_rows)
    assert all(row["collector"] == COLLECTOR_NONE for row in ncaaf_rows)
    assert all(row["status"] == MODEL_BUILD_REQUIRED for row in ncaaf_rows)
    assert all(row["blocker"] == "PROP_FITTED_SPECIALIST_BUILD_REQUIRED" for row in ncaaf_rows)
    assert all(row["can_execute"] is False for row in ncaaf_rows)


def test_1ip_remains_on_its_separate_exact_route_contract():
    rows = build_forward_evidence_inventory()
    row = next(
        row for row in rows
        if row["sport"] == "MLB" and row["stat_type"] == "1ST_INNING_PITCHES_THROWN"
    )
    assert row["collector"] == COLLECTOR_SEPARATE
    assert row["blocker"] == "EXACT_ROUTE_SEPARATE_FORWARD_CONTRACT_REQUIRED"


def test_generic_wnba_route_dedupes_refreshed_snapshots_before_capture():
    db = _Db({
        "wow_prop_evidence_snapshots": [
            _snapshot("00000000-0000-0000-0000-000000000001", captured_minutes=20),
            _snapshot("00000000-0000-0000-0000-000000000002", captured_minutes=10),
        ],
        "wow_predictions": [],
        "wow_outcomes": [],
    })
    result = run_generic_forward_route(
        sport="WNBA",
        stat_type="POINTS",
        max_snapshots=10,
        db=db,
        market_api=_Market(),
        now=NOW,
    )
    assert result["collector"] == COLLECTOR_GENERIC
    assert result["snapshots_considered"] == 1
    assert result["captured_forward_predictions"] == 2
    assert result["calibration_readiness"]["forward_prediction_n"] == 1
    assert result["calibration_readiness"]["counting_basis"] == "UNIQUE_EVENT_PLAYER_STAT_LINE_THESIS"
    assert len(db.tables["wow_predictions"]) == 2
    assert {row["source_snapshot_id"] for row in db.tables["wow_predictions"]} == {
        "00000000-0000-0000-0000-000000000002"
    }
    assert {row["direction"] for row in db.tables["wow_predictions"]} == {"MORE", "LESS"}
    assert all(row["probability_publishable"] is False for row in db.tables["wow_predictions"])
    assert result["can_execute"] is False


def test_directional_twins_settle_as_one_independent_thesis():
    db = _Db({
        "wow_prop_evidence_snapshots": [_snapshot("00000000-0000-0000-0000-000000000003")],
        "wow_predictions": [],
        "wow_outcomes": [],
    })
    first = run_generic_forward_route(
        sport="WNBA",
        stat_type="POINTS",
        max_snapshots=10,
        db=db,
        market_api=_Market(),
        now=NOW,
    )
    prediction_ids = [row["prediction_id"] for row in db.tables["wow_predictions"]]
    db.tables["wow_outcomes"] = [
        {
            "prediction_id": prediction_id,
            "actual_stat": 24.0,
            "settlement_timestamp": (NOW + timedelta(hours=5)).isoformat(),
            "void": False,
        }
        for prediction_id in prediction_ids
    ]
    second = run_generic_forward_route(
        sport="WNBA",
        stat_type="POINTS",
        max_snapshots=10,
        db=db,
        market_api=_Market(),
        now=NOW,
    )
    assert first["calibration_readiness"]["forward_prediction_n"] == 1
    assert second["calibration_readiness"]["forward_prediction_n"] == 1
    assert second["calibration_readiness"]["forward_settled_n"] == 1


def test_universal_selected_route_reconciles_exactly_once_without_promotion():
    db = _Db({
        "wow_prop_evidence_snapshots": [_snapshot("00000000-0000-0000-0000-000000000004")],
        "wow_predictions": [],
        "wow_outcomes": [],
    })
    result = run_universal_prop_forward_evidence(
        UniversalPropForwardEvidenceRequest(routes=["WNBA:POINTS"], max_snapshots_per_route=5),
        db=db,
        market_api=_Market(),
        now=NOW,
    )
    assert result["run_status"] == "COMPLETED"
    assert result["routes_requested"] == 1
    assert result["routes_terminated"] == 1
    assert result["route_reconciliation_balanced"] is True
    assert result["certification_performed"] is False
    assert result["promotion_performed"] is False
    assert result["production_registration_performed"] is False
    assert result["can_execute"] is False


def test_universal_route_collection_is_bounded_parallel_and_ordered(monkeypatch):
    routes = ["WNBA:POINTS", "WNBA:REBOUNDS"]
    barrier = Barrier(len(routes))
    lock = Lock()
    active = 0
    peak = 0

    def fake_collect(*, sport, stat_type, **_kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        barrier.wait(timeout=2)
        with lock:
            active -= 1
        return {"sport": sport, "stat_type": stat_type, "collector": COLLECTOR_GENERIC, "can_execute": False}

    monkeypatch.setattr("v17.prop_universal_forward_evidence.run_generic_forward_route", fake_collect)
    result = run_universal_prop_forward_evidence(
        UniversalPropForwardEvidenceRequest(routes=routes, max_snapshots_per_route=1),
        db=_Db({}),
        market_api=_Market(),
        now=NOW,
    )

    assert peak == 2
    assert [f'{row["sport"]}:{row["stat_type"]}' for row in result["route_results"]] == routes
    assert result["route_reconciliation_balanced"] is True
    assert result["can_execute"] is False


def test_nfl_forward_capture_requires_exact_scored_snapshot_identity():
    from v17.prop_universal_forward_evidence import _prediction_payload

    snapshot = _snapshot("snapshot-A")
    snapshot.update(sport="NFL", event_id="NFL:TEST-1")
    model = {
        "raw_model_probability": 0.62,
        "model_timestamp": NOW.isoformat(),
        "model_provider_identity": "WOW_PROP_FITTED_MODEL_V1",
        "model_family": "NFL_PROP_ROLLING_FITTED_V1",
        "model_artifact_version": "fixture-v1",
        "model_artifact_checksum": "a" * 64,
    }
    matched = {**model, "source_snapshot_id": "snapshot-A"}
    cases = [
        ({"prediction": matched, "probability_publishable": True}, ()),
        ({"prediction": matched, "acquisition_evidence": {"evidence_snapshot_id": "snapshot-A"}}, ()),
        ({"prediction": {**model, "source_snapshot_id": "snapshot-B"}}, ("NFL_FORWARD_SCORED_SNAPSHOT_MISMATCH",)),
        ({"prediction": matched, "acquisition_evidence": {"evidence_snapshot_id": "snapshot-B"}}, ("NFL_FORWARD_SCORED_SNAPSHOT_MISMATCH",)),
        ({"research_model_output": model, "research_only": True, "probability_publishable": True,
          "acquisition_evidence": {"evidence_snapshot_id": "snapshot-A"}}, ()),
        ({"research_model_output": model, "acquisition_evidence": {"evidence_snapshot_id": "snapshot-B"}}, ("NFL_FORWARD_SCORED_SNAPSHOT_MISMATCH",)),
        ({"prediction": model, "acquisition_evidence": {"evidence_snapshot_id": "snapshot-A"}},
         ("NFL_FORWARD_SCORED_SNAPSHOT_UNPROVEN",)),
        ({"prediction": {**model, "source_snapshot_id": None}, "acquisition_evidence": {"evidence_snapshot_id": "snapshot-A"}},
         ("NFL_FORWARD_SCORED_SNAPSHOT_UNPROVEN",)),
        ({"prediction": {**model, "source_snapshot_id": 123}, "acquisition_evidence": {"evidence_snapshot_id": "snapshot-A"}},
         ("NFL_FORWARD_SCORED_SNAPSHOT_UNPROVEN",)),
        ({"research_model_output": matched}, ("NFL_FORWARD_SCORED_SNAPSHOT_UNPROVEN",)),
        ({"research_model_output": {**model, "source_snapshot_id": "snapshot-B"},
          "acquisition_evidence": {"evidence_snapshot_id": "snapshot-A"}}, ("NFL_FORWARD_SCORED_SNAPSHOT_MISMATCH",)),
        ({"prediction": model}, ("NFL_FORWARD_SCORED_SNAPSHOT_UNPROVEN",)),
        ({"prediction": {**model, "source_snapshot_id": ""}}, ("NFL_FORWARD_SCORED_SNAPSHOT_UNPROVEN",)),
        ({}, ("FORWARD_MODEL_OUTPUT_MISSING",)),
    ]
    for stat in ("PASSING_YARDS", "RUSHING_YARDS", "RECEIVING_YARDS", "ANYTIME_TD"):
        snapshot["stat_type"] = stat
        for scored, expected in cases:
            payload, blockers = _prediction_payload(
                sport="NFL", stat_type=stat, snapshot=snapshot,
                direction="MORE", scored=scored, now=NOW,
            )
            assert blockers == expected
            if expected:
                assert payload is None
            else:
                assert payload["source_snapshot_id"] == "snapshot-A"
                assert payload["probability_publishable"] is (
                    scored.get("probability_publishable") is True
                    and scored.get("research_only") is not True
                )


def test_nba_candidate_output_aliases_package_into_forward_payload():
    """NBA scalar research emits raw_candidate_probability + P(MORE/LESS/PUSH)."""
    from v17.prop_universal_forward_evidence import _extract_output, _prediction_payload

    snapshot = _snapshot("snapshot-nba-pra")
    snapshot.update(
        sport="NBA",
        event_id="NBA:0022600001",
        player="Fixture Player",
        stat_type="PRA",
        line=22.5,
    )
    scored = {
        "research_only": True,
        "probability_publishable": False,
        "candidate_model_output": {
            "raw_candidate_probability": 0.62,
            "P(MORE)": 0.62,
            "P(LESS)": 0.35,
            "P(PUSH)": 0.03,
            "model_family": "NBA_JOINT_COMPONENT_RESIDUAL_V1",
            "model_version": "NBA_PRA_JOINT_RESIDUAL_CANDIDATE_V1_fixture",
            "model_artifact_checksum": "a" * 64,
            "model_timestamp": NOW.isoformat(),
            "feature_schema_version": "PROP_FEATURES_V1",
        },
    }

    extracted = _extract_output(scored, "MORE")
    assert extracted is not None
    assert extracted["raw_model_probability"] == 0.62
    assert extracted["probability_more"] == 0.62
    assert extracted["probability_less"] == 0.35
    assert extracted["push_probability"] == 0.03

    payload, blockers = _prediction_payload(
        sport="NBA",
        stat_type="PRA",
        snapshot=snapshot,
        direction="MORE",
        scored=scored,
        now=NOW,
    )
    assert blockers == ()
    assert payload is not None
    assert payload["raw_model_probability"] == 0.62
    assert payload["probability_more"] == 0.62
    assert payload["probability_less"] == 0.35
    assert payload["push_probability"] == 0.03
    assert payload["probability_publishable"] is False
    assert payload["model_artifact_version"] == "NBA_PRA_JOINT_RESIDUAL_CANDIDATE_V1_fixture"


def test_nba_candidate_output_missing_raw_still_fails_closed():
    from v17.prop_universal_forward_evidence import _extract_output

    assert _extract_output({"candidate_model_output": {"model_family": "X"}}, "MORE") is None


def test_nba_candidate_directional_side_wins_over_raw_candidate():
    from v17.prop_universal_forward_evidence import _extract_output

    scored = {
        "candidate_model_output": {
            # Side-bound candidate scalar for MORE must not invert LESS extraction.
            "raw_candidate_probability": 0.62,
            "P(MORE)": 0.62,
            "P(LESS)": 0.35,
            "P(PUSH)": 0.03,
        }
    }
    less = _extract_output(scored, "LESS")
    assert less is not None
    assert less["raw_model_probability"] == 0.35
    more = _extract_output(scored, "MORE")
    assert more is not None
    assert more["raw_model_probability"] == 0.62
