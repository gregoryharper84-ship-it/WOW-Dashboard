from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import os
import uuid

from fastapi.testclient import TestClient

import api_prod


TEST_KEY = "test-g11-action-key"
os.environ["WOW_ACTION_API_KEY"] = TEST_KEY
AUTH = {"Authorization": f"Bearer {TEST_KEY}"}
client = TestClient(api_prod.app)


class _FakeQuery:
    def __init__(self, parent):
        self.parent = parent
        self.capability_key = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, key, value):
        if key == "capability_key":
            self.capability_key = value
        return self

    def limit(self, _n):
        return self

    def execute(self):
        row = self.parent.capabilities.get(self.capability_key)
        return SimpleNamespace(data=[row] if row else [])


class _FakeClient:
    def __init__(self, *, prop_status="UNAVAILABLE", evidence=None):
        self.capabilities = {
            "PROP_PROBABILITY": {
                "capability_key": "PROP_PROBABILITY",
                "capability_status": prop_status,
                "evidence": {"reason": "GENERIC_PROP_FITTED_PROVIDER_UNAVAILABLE"},
                "can_execute": False,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            "MLB_EVENT_PROBABILITY": {
                "capability_key": "MLB_EVENT_PROBABILITY",
                "capability_status": "UNAVAILABLE",
                "evidence": {"reason": "TEST_EVENT_HOLD"},
                "can_execute": False,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        }
        self.evidence = evidence or _ready_evidence()
        self.rpc_calls = []

    def table(self, _name):
        return _FakeQuery(self)

    def rpc(self, name, params):
        self.rpc_calls.append((name, params))
        if name == "wow_prop_evidence_snapshot":
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.evidence))
        raise AssertionError(f"unexpected RPC {name}")


def _request_payload():
    start = datetime.now(timezone.utc) + timedelta(days=1)
    return {
        "event_id": "WNBA:TEST:1",
        "event_start_time": start.isoformat(),
        "sport": "WNBA",
        "player": "Test Player",
        "stat_type": "REB",
        "line": 10.5,
        "direction": "MORE",
        "source_snapshot_id": str(uuid.uuid4()),
        "money_lane_status": "PAYOUT_UNRESOLVED",
    }


def _ready_evidence():
    return {
        "ok": True,
        "code": "PROP_EVIDENCE_READY",
        "hydration_status": "PASS",
        "source_snapshot_id": str(uuid.uuid4()),
        "game_log": [10, 12, 11, 9, 14, 8, 13, 12, 10, 15],
        "box_score_log": [{"minutes": 34, "date": f"2026-08-{20 - i:02d}"} for i in range(10)],
        "role_status": {"status": "ACTIVE", "role": "STARTER"},
        "role_timestamp": datetime.now(timezone.utc).isoformat(),
        "opportunity_ledger": {"status": "PASS"},
        "source_timestamps": {"box_score_log": datetime.now(timezone.utc).isoformat()},
        "evidence_version": "PROP_EVIDENCE_V1",
        "rate_provenance": "BOX_SCORE_L10_MINUTES_WEIGHTED_PER_MINUTE_V1",
        "probability_publishable": False,
        "can_execute": False,
    }


def _specialist():
    return {
        "sport": "WNBA",
        "canonical_prop_type": "REB",
        "controlling_specialist": "wow.wnba-player-prop-generative-expert",
        "min_event_tree_simulations": 0,
    }


def test_llp_identity_is_rejected_from_player_prop_route(monkeypatch):
    fake = _FakeClient()
    monkeypatch.setattr(api_prod, "get_client", lambda: fake)

    response = client.post(
        "/score-prop",
        json=_request_payload(),
        headers={**AUTH, "X-WOW-Model-Identity": "LLP_TEAM_BETTING_MODEL"},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "LLP_PLAYER_PROP_SCOPE_PROHIBITED"
    assert detail["probability_publishable"] is False
    assert detail["can_execute"] is False
    assert fake.rpc_calls == []


def test_prop_lane_unavailable_still_proves_supabase_hydration_before_model_block(monkeypatch):
    fake = _FakeClient(prop_status="UNAVAILABLE")
    monkeypatch.setattr(api_prod, "get_client", lambda: fake)
    monkeypatch.setattr(api_prod.base_api, "_controlling_specialist_provider", lambda _sport, _stat: _specialist())

    response = client.post("/score-prop", json=_request_payload(), headers=AUTH)
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "PROP_PROBABILITY_UNAVAILABLE"
    assert detail["evidence_hydration"] == "PASS"
    assert detail["backend_traversal"]["supabase_evidence"] == "PASS"
    assert detail["backend_traversal"]["governed_model"] == "BLOCKED"
    assert detail["backend_traversal"]["prediction_ledger_write"] == "NOT_ATTEMPTED"
    visible = detail["acquisition_evidence"]
    assert visible["l10_n"] == 10
    assert visible["l5_n"] == 5
    assert visible["l10_values"] == [10, 12, 11, 9, 14, 8, 13, 12, 10, 15]
    assert visible["exact_line_results"] == {
        "line": 10.5,
        "more_n": 6,
        "less_n": 4,
        "push_n": 0,
    }
    assert visible["role_status"]["role"] == "STARTER"
    assert visible["opportunity_ledger"]["status"] == "PASS"
    assert visible["source_timestamps"]["box_score_log"]
    assert visible["evidence_version"] == "PROP_EVIDENCE_V1"
    assert visible["rate_provenance"] == "BOX_SCORE_L10_MINUTES_WEIGHTED_PER_MINUTE_V1"
    assert visible["probability_fields_withheld"] is True
    assert detail["probability_publishable"] is False
    assert fake.rpc_calls[0][0] == "wow_prop_evidence_snapshot"


def test_incomplete_prop_evidence_terminates_before_specialist_or_probability(monkeypatch):
    fake = _FakeClient(
        prop_status="UNAVAILABLE",
        evidence={
            "ok": False,
            "code": "RUN_INVALID_ACQUISITION_INCOMPLETE",
            "hydration_status": "INCOMPLETE",
            "blockers": ["WNBA_EVIDENCE:EXACT_L10_INCOMPLETE:n=4<10"],
            "probability_publishable": False,
            "can_execute": False,
        },
    )
    specialist_calls = []
    monkeypatch.setattr(api_prod, "get_client", lambda: fake)
    monkeypatch.setattr(
        api_prod.base_api,
        "_controlling_specialist_provider",
        lambda sport, stat: specialist_calls.append((sport, stat)) or _specialist(),
    )

    response = client.post("/score-prop", json=_request_payload(), headers=AUTH)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "RUN_INVALID_ACQUISITION_INCOMPLETE"
    assert detail["failure_class"] == "RUN_INVALID_ACQUISITION_INCOMPLETE"
    assert detail["probability_publishable"] is False
    assert detail["can_execute"] is False
    assert specialist_calls == []


def test_available_prop_lane_can_never_reach_legacy_fitted_params_path(monkeypatch):
    fake = _FakeClient(prop_status="AVAILABLE")
    legacy_calls = []
    monkeypatch.setattr(api_prod, "get_client", lambda: fake)
    monkeypatch.setattr(api_prod.base_api, "_controlling_specialist_provider", lambda _sport, _stat: _specialist())
    monkeypatch.setattr(
        api_prod.base_api,
        "_fitted_params_provider",
        lambda *_args, **_kwargs: legacy_calls.append(True) or (_ for _ in ()).throw(AssertionError("legacy fitted provider called")),
    )

    response = client.post("/score-prop", json=_request_payload(), headers=AUTH)
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "PROP_DISCRETE_RUNTIME_ENTRYPOINT_REQUIRED"
    assert detail["backend_traversal"]["legacy_fitted_params_path"] == "DISABLED"
    assert detail["prediction_ledger_write"] if "prediction_ledger_write" in detail else "NOT_ATTEMPTED"
    assert detail["probability_publishable"] is False
    assert detail["can_execute"] is False
    assert legacy_calls == []


def test_governance_reports_lane_split(monkeypatch):
    """Expose lane state and the exact Render deployment identity."""
    monkeypatch.setenv("RENDER_GIT_COMMIT", "a" * 40)
    fake = _FakeClient(prop_status="UNAVAILABLE")
    monkeypatch.setattr(api_prod, "get_client", lambda: fake)
    monkeypatch.setattr(api_prod.base_api, "_query_deployment_gate_state", lambda: {
        "governed_probability_capability": "UNAVAILABLE",
        "governed_probability_status": "NOT_PRODUCED",
        "deployment_gates": [{"gate_id": "G11", "status": "FAIL"}],
    })
    monkeypatch.setattr(api_prod.base_api, "_query_calibration_health", lambda: {"status": "BLOCKED"})

    response = client.get("/governance")
    assert response.status_code == 200
    body = response.json()
    assert body["compute_provider"] == "RENDER"
    assert body["database_provider"] == "SUPABASE"
    assert body["deployed_sha"] == "a" * 40
    assert body["lane_capabilities"]["PROP_PROBABILITY"]["status"] == "UNAVAILABLE"
    assert body["routing_contract"]["LLP_TEAM_BETTING_MODEL"].startswith("/score-event")
    assert body["arithmetic_audit"]["provider"] == "PYTHON_PRIMARY"
    assert body["arithmetic_audit"]["external_transport_required"] is False
    assert body["arithmetic_audit"]["blocks_model_probability"] is False
    assert body["can_execute"] is False


def test_render_deployed_sha_rejects_missing_or_malformed_value(monkeypatch):
    """Keep unknown or malformed Render commit metadata explicitly null."""
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)
    assert api_prod.base_api._render_deployed_sha() is None
    monkeypatch.setenv("RENDER_GIT_COMMIT", "not-a-commit")
    assert api_prod.base_api._render_deployed_sha() is None


def test_visible_model_evidence_contains_ess_bounds_and_provenance_without_execution():
    row = SimpleNamespace(
        effective_sample_size=87.5,
        simulation_draws=50000,
        regime_model_version="WNBA_ASSISTS_V1",
        calibration_status="PLATT_TIME_SPLIT_V1",
        calibration_version="CAL_V1",
        bounds_method_version="PREDICTIVE_BOUNDS_V1",
        calibrated_probability_lower_bound=0.51,
        calibrated_probability_upper_bound=0.64,
        model_timestamp="2026-08-29T01:00:00+00:00",
        probability_publishable=True,
    )
    visible = api_prod._visible_model_evidence(row)
    assert visible == {
        "effective_sample_size": 87.5,
        "simulation_draws": 50000,
        "regime_model_version": "WNBA_ASSISTS_V1",
        "calibration_status": "PLATT_TIME_SPLIT_V1",
        "calibration_version": "CAL_V1",
        "bounds_method_version": "PREDICTIVE_BOUNDS_V1",
        "calibrated_probability_lower_bound": 0.51,
        "calibrated_probability_upper_bound": 0.64,
        "model_timestamp": "2026-08-29T01:00:00+00:00",
        "probability_publishable": True,
        "can_execute": False,
    }


# Stored snapshot c13666b1 (2026_16_GB_CHI, receiving yards), oldest game first.
_NFL_LOG = [123, 104, 39, 79, 164, 70, 39, 136, 94, 38]
_NFL_DATES = [
    "2026-10-11T17:00:00+00:00", "2026-10-19T00:20:00+00:00", "2026-10-25T20:25:00+00:00",
    "2026-10-30T00:15:00+00:00", "2026-11-08T21:25:00+00:00", "2026-11-15T18:00:00+00:00",
    "2026-11-26T01:00:00+00:00", "2026-12-06T18:00:00+00:00", "2026-12-14T01:20:00+00:00",
    "2026-12-20T18:00:00+00:00",
]


def _visible(log, dates, line=29.5):
    boxes = [{"date": value} if value else {} for value in dates]
    return api_prod._visible_acquisition_evidence({"game_log": log, "box_score_log": boxes}, line)


def test_l5_is_the_latest_five_games_when_history_is_stored_oldest_first():
    visible = _visible(_NFL_LOG, _NFL_DATES)
    assert visible["l5_values"] == [70, 39, 136, 94, 38]
    assert visible["l10_values"] == _NFL_LOG
    assert visible["history_order"] == "OLDEST_FIRST"
    assert visible["exact_line_results"] == {"line": 29.5, "more_n": 10, "less_n": 0, "push_n": 0}


def test_l5_is_the_latest_five_games_when_history_is_stored_newest_first():
    """MLB, NBA and WNBA store the newest game first; a plain [-5:] would break them."""
    dates = [value[:10] for value in reversed(_NFL_DATES)]
    visible = _visible(list(reversed(_NFL_LOG)), dates)
    assert visible["l5_values"] == [38, 94, 136, 39, 70]
    assert visible["history_order"] == "NEWEST_FIRST"


def test_displayed_l5_matches_the_nfl_model_l5_feature():
    import nfl_prop_model_adapter as nfl

    boxes = [{"date": value, "opportunity": 7} for value in _NFL_DATES]
    evidence = {"game_log": _NFL_LOG, "box_score_log": boxes}
    visible = api_prod._visible_acquisition_evidence(evidence, 29.5)
    vector = dict(zip(nfl.FEATURE_NAMES, nfl.feature_vector(evidence)))
    assert sum(visible["l5_values"]) / 5 == vector["l5_stat_mean"]


def test_more_than_ten_games_keeps_the_latest_ten():
    dates = [f"2026-10-{day:02d}" for day in range(1, 13)]
    log = list(range(1, 13))
    assert _visible(log, dates)["l10_values"] == log[-10:]
    assert _visible(log[::-1], dates[::-1])["l10_values"] == log[::-1][:10]


def _assert_withheld(visible):
    assert visible["history_order"] == "UNVERIFIED"
    assert visible["l5_values"] == visible["l10_values"] == []
    assert visible["l5_n"] == visible["l10_n"] == 0
    assert visible["history_n"] == 10
    assert visible["exact_line_results"] == {"line": 29.5, "more_n": 0, "less_n": 0, "push_n": 0}


def test_unverifiable_history_withholds_l5_and_l10():
    shuffled = [_NFL_DATES[1], _NFL_DATES[0], *_NFL_DATES[2:]]
    mixed = [_NFL_DATES[0][:10], *_NFL_DATES[1:]]
    naive = [_NFL_DATES[0][:19], *_NFL_DATES[1:]]
    for dates in ([None] * 10, shuffled, mixed, naive, ["not a date"] * 10, ["20261011"] * 10,
                  [_NFL_DATES[0]] * 10):
        _assert_withheld(_visible(_NFL_LOG, dates))
    boxes = [{"date": value} for value in _NFL_DATES[:9]]
    _assert_withheld(api_prod._visible_acquisition_evidence({"game_log": _NFL_LOG, "box_score_log": boxes}, 29.5))


# Stored snapshot ff13bb32-5727-5230-8954-d3733be956bc: NFL season/week labels, no timestamps.
_WEEK_LOG = [0, 58, 18, 0, 89, 16, 13, 10, 2, 74]
_WEEK_BOXES = [
    {"date": "2025-W11", "week": 11, "season": 2025, "game_id": "2025_11_BAL_CLE"},
    {"date": "2025-W12", "week": 12, "season": 2025, "game_id": "2025_12_CLE_LV"},
    {"date": "2025-W13", "week": 13, "season": 2025, "game_id": "2025_13_SF_CLE"},
    {"date": "2025-W14", "week": 14, "season": 2025, "game_id": "2025_14_TEN_CLE"},
    {"date": "2025-W15", "week": 15, "season": 2025, "game_id": "2025_15_CLE_CHI"},
    {"date": "2025-W17", "week": 17, "season": 2025, "game_id": "2025_17_PIT_CLE"},
    {"date": "2025-W18", "week": 18, "season": 2025, "game_id": "2025_18_CLE_CIN"},
    {"date": "2026-W02", "week": 2, "season": 2026, "game_id": "2026_02_CLE_TB"},
    {"date": "2026-W04", "week": 4, "season": 2026, "game_id": "2026_04_PIT_CLE"},
    {"date": "2026-W05", "week": 5, "season": 2026, "game_id": "2026_05_CLE_NYJ"},
]


def _week_visible(changes=None, log=None):
    boxes = [dict(box) for box in _WEEK_BOXES]
    for index, change in (changes or {}).items():
        boxes[index].update(change)
    return api_prod._visible_acquisition_evidence({"game_log": log or _WEEK_LOG, "box_score_log": boxes}, 29.5)


def test_nfl_season_week_history_uses_nfl_weeks():
    visible = _week_visible()
    assert visible["history_order"] == "OLDEST_FIRST"
    assert visible["l5_values"] == [16, 13, 10, 2, 74]
    assert visible["l10_values"] == _WEEK_LOG
    assert api_prod._chronology(_WEEK_LOG, _WEEK_BOXES)[1][0] == (_WEEK_BOXES[0]["season"], _WEEK_BOXES[0]["week"])


def test_nfl_season_week_history_rejects_bad_identity():
    first, second = _WEEK_BOXES[0], _WEEK_BOXES[1]
    for changes in (
        {0: {"week": first["week"] + 1}},
        {0: {"season": first["season"] - 1}},
        {0: {"week": str(first["week"])}},
        {0: {"game_id": second["game_id"]}},
        {0: {"game_id": "401872990"}},
        {0: {"game_id": None}},
        {0: {"date": "2025-10-11T17:00:00+00:00"}},
        {0: dict(second)},
        {0: dict(second), 1: dict(first)},
        {9: {"date": "2026-W23", "season": 2026, "week": 23, "game_id": "2026_23_NE_SEA"}},
    ):
        _assert_withheld(_week_visible(changes))


def test_duplicate_game_ids_withhold_every_window():
    boxes = [{"date": value, "game_id": f"g{i}"} for i, value in enumerate(_NFL_DATES)]
    evidence = {"game_log": _NFL_LOG, "box_score_log": boxes}
    assert api_prod._visible_acquisition_evidence(evidence, 29.5)["l5_n"] == 5
    boxes[3]["game_id"] = "g2"
    _assert_withheld(api_prod._visible_acquisition_evidence(evidence, 29.5))


def test_same_date_games_across_the_l5_boundary_withhold_only_l5():
    dates = [f"2026-12-{day:02d}" for day in (20, 18, 16, 14, 12, 12, 9, 7, 5, 3)]
    visible = _visible(_NFL_LOG, dates)
    assert visible["history_order"] == "NEWEST_FIRST"
    assert visible["l5_values"] == [] and visible["l5_n"] == 0
    assert visible["l10_values"] == _NFL_LOG
    inside = [f"2026-12-{day:02d}" for day in (20, 18, 18, 14, 12, 11, 9, 7, 5, 3)]
    assert _visible(_NFL_LOG, inside)["l5_values"] == _NFL_LOG[:5]


def _basis(opportunities):
    boxes = [{"date": day, "opportunity": value} for day, value in zip(_NFL_DATES, opportunities)]
    return api_prod._visible_acquisition_evidence({"game_log": _NFL_LOG, "box_score_log": boxes}, 29.5)


def test_history_basis_says_that_games_without_an_opportunity_are_left_out():
    visible = _basis([7.0] * 10)
    assert visible["history_basis"] == "GAMES_WITH_RECORDED_OPPORTUNITY"
    assert "may not be the last games played" in visible["history_basis_note"]
    plain = _visible(_NFL_LOG, _NFL_DATES)
    for key in ("l5_values", "l10_values", "history_order", "exact_line_results"):
        assert visible[key] == plain[key]


def test_history_basis_is_not_claimed_without_a_positive_opportunity_for_every_game():
    for bad in (0, None, "7", True, float("nan")):
        assert _basis([7.0] * 9 + [bad])["history_basis"] == "UNSPECIFIED"
    for evidence in ({}, {"game_log": _NFL_LOG}, {"game_log": _NFL_LOG, "box_score_log": [None] * 10}):
        visible = api_prod._visible_acquisition_evidence(evidence, 29.5)
        assert visible["history_basis"] == "UNSPECIFIED" and visible["history_basis_note"] is None
