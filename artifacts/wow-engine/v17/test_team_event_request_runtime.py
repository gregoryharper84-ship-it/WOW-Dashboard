import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from agent_runtime.scout_research import RESEARCH_RECONCILER, RESEARCH_WORKERS
from v17.host_routing import LLP_TEAM_BETTING_ENGINE, WOW_BETTING_ENGINE
from v17 import team_event_request_runtime as team_event_module
from v17.team_event_request_runtime import TeamEventRequest, score_team_event_request


class _FakeScoreEventRequest:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class _FakeEventApi:
    ScoreEventRequest = _FakeScoreEventRequest

    @staticmethod
    def score_event(req):
        return {
            "ok": True,
            "code": "REAL_FITTED_MODEL_PATH_PROVEN",
            "official_event_id": req.official_event_id,
            "probability_fields_withheld": True,
            "probability_publishable": False,
            "can_execute": False,
        }


class _RpcResult:
    def __init__(self, data):
        self.data = data


class _RpcCall:
    def __init__(self, data):
        self._data = data

    def execute(self):
        return _RpcResult(self._data)


class _GovernanceClient:
    def __init__(self, payload):
        self.payload = payload
        self.last_rpc = None
        self.last_params = None

    def rpc(self, name, params):
        self.last_rpc = name
        self.last_params = params
        return _RpcCall(self.payload)


class _GovernedEventApi:
    ScoreEventRequest = _FakeScoreEventRequest
    client = _GovernanceClient(
        {
            "status": "PASS",
            "probability_audit_result": "PASS_PROBABILITY_AUDIT",
            "event_decision": "SELECTED",
            "event_mutex_status": "PASS",
            "postmodel_gates_status": "PASS",
            "final_gates_status": "PASS",
            "terminal_label": "FINAL_APPROVED",
            "probability_publishable": True,
            "rank_eligible": True,
            "global_terminal_reducer": "V17_TERMINAL_REDUCER",
            "can_execute": False,
        }
    )

    @staticmethod
    def score_event(req):
        return {
            "ok": True,
            "code": "GOVERNED_PROBABILITY_PUBLISHED",
            "official_event_id": req.official_event_id,
            "score_snapshot_id": "00000000-0000-0000-0000-000000000099",
            "raw_home_probability": 0.61,
            "raw_away_probability": 0.39,
            "independent_home_probability": 0.61,
            "independent_away_probability": 0.39,
            "calibrated_home_probability": 0.60,
            "calibrated_away_probability": 0.40,
            "calibrated_home_lower_bound": 0.56,
            "calibrated_home_upper_bound": 0.64,
            "calibrated_away_lower_bound": 0.36,
            "calibrated_away_upper_bound": 0.44,
            "calibration_method": "PLATT_TIME_SPLIT_V1",
            "calibration_version": "mlb-cal-v1",
            "calibration_training_n": 500,
            "calibration_health_status": "PASS",
            "model_version": "MLB_EVENT_TEST_V1",
            "model_timestamp": datetime.now(timezone.utc).isoformat(),
            "probability_fields_withheld": False,
            "probability_publishable": True,
            "can_execute": False,
        }

    @classmethod
    def get_client(cls):
        return cls.client


class _PublishedWithoutGovernanceEventApi:
    ScoreEventRequest = _FakeScoreEventRequest

    @staticmethod
    def score_event(req):
        return {
            "ok": True,
            "code": "GOVERNED_PROBABILITY_PUBLISHED",
            "official_event_id": req.official_event_id,
            "score_snapshot_id": "00000000-0000-0000-0000-000000000099",
            "raw_home_probability": 0.61,
            "raw_away_probability": 0.39,
            "independent_home_probability": 0.61,
            "independent_away_probability": 0.39,
            "calibrated_home_probability": 0.60,
            "calibrated_away_probability": 0.40,
            "calibrated_home_lower_bound": 0.56,
            "calibrated_home_upper_bound": 0.64,
            "calibrated_away_lower_bound": 0.36,
            "calibrated_away_upper_bound": 0.44,
            "calibration_method": "PLATT_TIME_SPLIT_V1",
            "calibration_version": "mlb-cal-v1",
            "calibration_training_n": 500,
            "calibration_health_status": "PASS",
            "model_version": "MLB_EVENT_TEST_V1",
            "model_timestamp": datetime.now(timezone.utc).isoformat(),
            "probability_fields_withheld": False,
            "probability_publishable": True,
            "can_execute": False,
        }


def _future() -> str:
    return (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()


def _base(**overrides):
    payload = {
        "requester_host_identity": WOW_BETTING_ENGINE,
        "research_run_id": "rr-v17-team-event-test",
        "requested_slate_date": (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat(),
        "requested_timezone": "America/Chicago",
        "scan_stage": "PREGAME",
        "candidate_family": "TEAM_EVENT",
        "decision_intent": "BEST_SIDE",
        "event_key": "MLB:test-1",
        "official_event_id": "test-1",
        "event_start_time_utc": _future(),
        "sport": "MLB",
        "league": "MLB",
        "market_family": "OUTRIGHT_WINNER",
        "settlement_basis": "FULL_GAME_INCLUDING_EXTRA_INNINGS",
        "home_team": "Home Team",
        "away_team": "Away Team",
        "source_snapshot_id": "00000000-0000-0000-0000-000000000001",
        "sport_specific_evidence": {
            "venue": "Test Park",
            "home_starting_pitcher": "Home Starter",
            "away_starting_pitcher": "Away Starter",
            "home_starter_status": "PROBABLE",
            "away_starter_status": "PROBABLE",
            "home_lineup_status": "PROJECTED",
            "away_lineup_status": "PROJECTED",
        },
    }
    payload.update(overrides)
    return TeamEventRequest(**payload)


def test_wow_requester_team_event_is_controlled_by_llp():
    result = score_team_event_request(_base(), event_api=_FakeEventApi)
    assert result["requester_host_identity"] == WOW_BETTING_ENGINE
    assert result["controlling_engine_identity"] == LLP_TEAM_BETTING_ENGINE
    assert result["host_terminal_authority"] is False
    assert result["can_execute"] is False


def test_llp_requester_team_event_is_controlled_by_llp():
    result = score_team_event_request(
        _base(requester_host_identity=LLP_TEAM_BETTING_ENGINE), event_api=_FakeEventApi
    )
    assert result["requester_host_identity"] == LLP_TEAM_BETTING_ENGINE
    assert result["controlling_engine_identity"] == LLP_TEAM_BETTING_ENGINE


def test_unsupported_sport_fails_closed_without_probability():
    # A sport with no bridge, scorer or adapter is "unsupported" and must fail
    # closed as MODEL_UNAVAILABLE. NFL and NBA are deliberately no longer the
    # fixture here: both now register a real bridge at production startup
    # (team_event_bridge_runtime.install_team_event_bridge_runtime), so a
    # failure on those rows is a failure of that bridge's own typed inputs or
    # scorer -- never "the sport is unsupported". An evidence-free NBA row is
    # therefore MODEL_INPUTS_INSUFFICIENT once the runtime is installed, which
    # is why using NBA here only passed while startup had not yet run.
    # CRICKET is cataloged for discovery but has no registered bridge or scorer.
    req = _base(
        sport="CRICKET",
        league="CRICKET",
        event_key="CRICKET:test-2",
        official_event_id="test-2",
        settlement_basis="FULL_GAME_OUTRIGHT",
        sport_specific_evidence={},
    )
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    assert exc_info.value.status_code == 409
    detail = exc_info.value.detail
    assert detail["code"] == "MODEL_UNAVAILABLE"
    assert detail["controlling_engine_identity"] == LLP_TEAM_BETTING_ENGINE
    assert detail["probability_publishable"] is False
    assert detail["market_probability_substitution_allowed"] is False
    assert detail["generic_reasoning_substitution_allowed"] is False
    assert detail["can_execute"] is False
    assert not any(
        key in detail
        for key in ("raw_probability", "calibrated_probability", "calibrated_lower_bound")
    )


def test_baseball_sport_family_alias_with_mlb_league_reaches_the_mlb_adapter():
    # A caller sending sport="baseball", league="MLB" was previously
    # uppercased to "BASEBALL" and never matched the "MLB" dispatch check,
    # producing a false MODEL_UNAVAILABLE even though the MLB adapter is
    # registered and otherwise fully able to score the row.
    result = score_team_event_request(_base(sport="baseball", league="MLB"), event_api=_FakeEventApi)
    assert result["code"] == "LLP_EVENT_GOVERNANCE_NOT_PROVEN"
    assert result["upstream_model_code"] == "REAL_FITTED_MODEL_PATH_PROVEN"
    assert result["can_execute"] is False


def test_baseball_mlb_sport_alias_reaches_the_mlb_adapter():
    result = score_team_event_request(_base(sport="baseball_mlb", league="MLB"), event_api=_FakeEventApi)
    assert result["code"] == "LLP_EVENT_GOVERNANCE_NOT_PROVEN"


def test_baseball_alias_with_a_different_baseball_league_still_fails_closed():
    # "baseball" is a sport family, not a league. A non-MLB baseball league
    # (NPB, KBO, ...) must never be silently scored by the MLB-fitted
    # adapter -- it should fail closed exactly like any other unsupported
    # sport, not be misrouted to the wrong league's model.
    req = _base(
        sport="baseball",
        league="NPB",
        event_key="NPB:test-3",
        official_event_id="test-3",
        settlement_basis="FULL_GAME_OUTRIGHT",
        sport_specific_evidence={},
    )
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    assert exc_info.value.status_code == 409
    detail = exc_info.value.detail
    assert detail["code"] == "MODEL_UNAVAILABLE"
    assert detail["sport"] == "BASEBALL"
    assert detail["can_execute"] is False


def test_normalize_team_event_sport_unit_cases():
    normalize = team_event_module.normalize_team_event_sport
    assert normalize("baseball", "MLB") == "MLB"
    assert normalize("BASEBALL_MLB", "mlb") == "MLB"
    assert normalize("mlb", "MLB") == "MLB"
    assert normalize("baseball", "NPB") == "BASEBALL"
    assert normalize("NFL", "NFL") == "NFL"


def test_mlb_missing_sport_specific_evidence_is_acquisition_incomplete():
    req = _base(sport_specific_evidence={})
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    assert exc_info.value.status_code == 422
    detail = exc_info.value.detail
    assert detail["code"] == "RUN_INVALID_ACQUISITION_INCOMPLETE"
    assert detail["controlling_engine_identity"] == LLP_TEAM_BETTING_ENGINE
    assert detail["probability_publishable"] is False
    assert detail["can_execute"] is False


def test_valid_mlb_fitted_model_is_held_until_llp_governance_is_proven():
    result = score_team_event_request(_base(), event_api=_FakeEventApi)
    assert result["code"] == "LLP_EVENT_GOVERNANCE_NOT_PROVEN"
    assert result["upstream_model_code"] == "REAL_FITTED_MODEL_PATH_PROVEN"
    assert result["probability_fields_withheld"] is True
    assert result["probability_publishable"] is False
    assert result["terminal_label"] == "MODEL_QUALIFIED_HOLD"
    assert "LLP_PROBABILITY_CLAIM_AUDIT_NOT_PROVEN" in result["blockers"]
    assert "LLP_EVENT_DECISION_GOVERNOR_NOT_PROVEN" in result["blockers"]
    assert result["controlling_engine_identity"] == LLP_TEAM_BETTING_ENGINE
    assert result["global_terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_numeric_mlb_result_is_stripped_when_llp_bridge_is_unavailable():
    result = score_team_event_request(_base(), event_api=_PublishedWithoutGovernanceEventApi)
    assert result["code"] == "LLP_EVENT_GOVERNANCE_NOT_PROVEN"
    assert result["probability_publishable"] is False
    assert result["probability_fields_withheld"] is True
    assert "raw_home_probability" not in result
    assert "calibrated_home_probability" not in result
    assert result["terminal_ceiling"] == "MODEL_QUALIFIED_HOLD"


def test_numeric_mlb_result_can_publish_only_after_explicit_llp_bridge_pass():
    result = score_team_event_request(_base(), event_api=_GovernedEventApi)
    assert _GovernedEventApi.client.last_rpc == "wow_v17_mlb_team_event_governance_bridge"
    assert result["code"] == "GOVERNED_PROBABILITY_PUBLISHED"
    assert result["probability_publishable"] is True
    assert result["calibrated_home_probability"] == 0.60
    assert result["llp_probability_audit_result"] == "PASS_PROBABILITY_AUDIT"
    assert result["event_mutex_status"] == "PASS"
    assert result["terminal_label"] == "FINAL_APPROVED"
    assert result["global_terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert result["can_execute"] is False


def test_rank_ineligible_governance_cannot_publish_even_when_other_gates_pass():
    original = _GovernedEventApi.client
    _GovernedEventApi.client = _GovernanceClient({**original.payload, "rank_eligible": False})
    try:
        result = score_team_event_request(_base(), event_api=_GovernedEventApi)
    finally:
        _GovernedEventApi.client = original
    assert result["probability_publishable"] is False
    assert result["rank_eligible"] is False
    assert result["terminal_label"] == "MODEL_QUALIFIED_HOLD"
    assert result["code"] == "LLP_EVENT_GOVERNANCE_NOT_PROVEN"


def test_early_governance_hold_always_contains_terminal_reducer_receipt():
    result = score_team_event_request(_base(), event_api=_FakeEventApi)
    receipt = result["terminal_reducer_input"]
    assert receipt["terminal_output"] == "MODEL_QUALIFIED_HOLD"
    assert receipt["global_terminal_reducer"] == "V17_TERMINAL_REDUCER"


def test_intentionally_withheld_model_result_reaches_llp_by_snapshot_reference():
    class HeldApi(_GovernedEventApi):
        client = _GovernanceClient({
            **_GovernedEventApi.client.payload,
            "probability_publishable": False,
            "rank_eligible": False,
            "terminal_label": "MODEL_QUALIFIED_HOLD",
        })

        @staticmethod
        def score_event(req):
            return {
                "ok": True,
                "code": "REAL_FITTED_MODEL_PATH_PROVEN",
                "official_event_id": req.official_event_id,
                "score_snapshot_id": "00000000-0000-0000-0000-000000000099",
                "probability_fields_withheld": True,
                "probability_publishable": False,
                "can_execute": False,
            }

    result = score_team_event_request(_base(), event_api=HeldApi)
    assert HeldApi.client.last_rpc == "wow_v17_mlb_team_event_governance_bridge"
    assert result["code"] == "LLP_EVENT_GOVERNANCE_NOT_PROVEN"
    assert result["probability_publishable"] is False
    assert result["terminal_reducer_input"]["global_terminal_reducer"] == "V17_TERMINAL_REDUCER"


def test_prospective_base_score_snapshot_reaches_llp_bridge():
    class ProspectiveApi(_GovernedEventApi):
        client = _GovernanceClient({**_GovernedEventApi.client.payload, "probability_publishable": False, "terminal_label": "MODEL_QUALIFIED_HOLD", "rank_eligible": False})

        @staticmethod
        def score_event(req):
            payload = _GovernedEventApi.score_event(req)
            payload["base_score_snapshot_id"] = payload.pop("score_snapshot_id")
            payload["probability_publishable"] = False
            payload["rank_eligible"] = False
            return payload

    result = score_team_event_request(_base(), event_api=ProspectiveApi)
    assert ProspectiveApi.client.last_rpc == "wow_v17_mlb_team_event_governance_bridge"
    assert result["probability_publishable"] is False
    assert result["terminal_reducer_input"]["global_terminal_reducer"] == "V17_TERMINAL_REDUCER"


def test_market_handoff_is_explicit_and_model_prior_drops_envelope_only_fields():
    captured = {}

    class MarketApi(_FakeEventApi):
        @staticmethod
        def score_event(req):
            captured.update(req.market_prior)
            return _FakeEventApi.score_event(req)

    req = _base(market_prior={
        "home_probability": 0.55,
        "away_probability": 0.45,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "quality": "EXACT_TWO_WAY_NO_VIG",
        "source": "TEST_BOOKS",
        "snapshot_id": "market-snapshot-1",
        "book_count": 4,
    })
    result = score_team_event_request(req, event_api=MarketApi)
    assert set(captured) == {"home_probability", "away_probability", "timestamp", "quality", "source"}
    assert result["candidate_envelope"]["market_status"] == "EXACT_LINE"
    assert "NOT_CALLED" not in str(result["candidate_envelope"])


def test_canonical_hydration_model_translation_and_llp_bridge_integrate_end_to_end():
    req = _base()
    snapshot_at = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    canonical_row = {
        "official_event_id": req.official_event_id,
        "event_start_time": req.event_start_time_utc,
        "event_status": "Scheduled",
        "home_team": req.home_team,
        "away_team": req.away_team,
        "venue_name": "Test Park",
        "home_probable_pitcher": "Home Starter",
        "away_probable_pitcher": "Away Starter",
        "snapshot_id": "00000000-0000-0000-0000-000000000010",
        "snapshot_timestamp": snapshot_at,
        "feature_hydration_status": "PASS",
    }

    class Result:
        def __init__(self, data): self.data = data

    class Query:
        def select(self, *_a, **_k): return self
        def eq(self, *_a, **_k): return self
        def order(self, *_a, **_k): return self
        def limit(self, *_a, **_k): return self
        def execute(self): return Result([canonical_row])

    class Client(_GovernanceClient):
        def table(self, _name): return Query()

    class IntegratedApi(_GovernedEventApi):
        client = Client(_GovernedEventApi.client.payload)

    result = score_team_event_request(
        req,
        event_api=IntegratedApi,
        canonical_hydration_required=True,
    )
    assert IntegratedApi.client.last_rpc == "wow_v17_mlb_team_event_governance_bridge"
    assert result["probability_publishable"] is True
    assert result["rank_eligible"] is True
    assert result["candidate_envelope"]["official_event_id"] == req.official_event_id
    assert result["candidate_envelope"]["source_snapshot_id"] == canonical_row["snapshot_id"]
    assert result["canonical_acquisition"]["status"] == "PASS"
    assert result["terminal_reducer_input"]["terminal_output"] == "FINAL_APPROVED"
    assert result["can_execute"] is False


def test_unknown_requester_host_fails_closed():
    req = _base(requester_host_identity="RANDOM_GPT")
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    assert exc_info.value.status_code == 422
    assert exc_info.value.detail["code"] == "UNAUTHORIZED_WOW_REQUESTER_HOST"
    assert exc_info.value.detail["can_execute"] is False


def test_same_team_event_identity_fails_closed():
    req = _base(home_team="Same Team", away_team="Same Team")
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    assert exc_info.value.status_code == 422
    assert "EVENT_PARTICIPANTS_NOT_MUTUALLY_EXCLUSIVE" in exc_info.value.detail["errors"]


def test_past_event_fails_closed():
    req = _base(
        event_start_time_utc=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    )
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    assert exc_info.value.status_code == 422
    assert "EVENT_NOT_PREGAME_OR_TIMESTAMP_INVALID" in exc_info.value.detail["errors"]


def test_mandatory_scout_research_barrier_runs_before_specialist_and_is_reported():
    result = score_team_event_request(_base(), event_api=_FakeEventApi)
    barrier = result["scout_research_barrier"]
    assert barrier["status"] == "SUCCEEDED"
    worker_ids = [stage["worker_id"] for stage in barrier["stages"]]
    assert worker_ids == [
        "wow.global-scout-coordinator",
        "wow.ml-event-scout-router",
        *RESEARCH_WORKERS,
        RESEARCH_RECONCILER,
    ]
    assert all(stage["status"] == "SUCCEEDED" for stage in barrier["stages"])
    assert all(stage["blockers"] == [] for stage in barrier["stages"])


def test_mandatory_scout_research_barrier_blocks_specialist_when_a_stage_fails(monkeypatch):
    calls: list[str] = []
    real_execute_envelope = team_event_module.execute_envelope

    def _fail_reconciler(env):
        out = real_execute_envelope(env)
        if env.worker_id == RESEARCH_RECONCILER:
            return out.model_copy(update={"status": "BLOCKED", "blockers": ["RESEARCH_TEAM_INCOMPLETE"]})
        return out

    monkeypatch.setattr(team_event_module, "execute_envelope", _fail_reconciler)

    class _SpyEventApi:
        ScoreEventRequest = _FakeScoreEventRequest

        @staticmethod
        def score_event(req):
            calls.append("score_event")
            return _FakeEventApi.score_event(req)

    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(_base(), event_api=_SpyEventApi)

    assert exc_info.value.status_code == 409
    detail = exc_info.value.detail
    assert detail["code"] == "SCOUT_RESEARCH_BARRIER_BLOCKED"
    assert detail["stage"] == RESEARCH_RECONCILER
    assert "RESEARCH_TEAM_INCOMPLETE" in detail["blockers"]
    assert detail["probability_publishable"] is False
    assert calls == [], "controlling specialist must never be reached when the barrier blocks"


def test_mandatory_scout_research_barrier_blocks_specialist_when_global_scout_fails(monkeypatch):
    calls: list[str] = []
    real_execute_envelope = team_event_module.execute_envelope

    def _fail_global_scout(env):
        if env.worker_id == "wow.global-scout-coordinator":
            out = real_execute_envelope(env)
            return out.model_copy(update={"status": "BLOCKED", "blockers": ["SCOUT_CANDIDATE_MISSING"]})
        return real_execute_envelope(env)

    monkeypatch.setattr(team_event_module, "execute_envelope", _fail_global_scout)

    class _SpyEventApi:
        ScoreEventRequest = _FakeScoreEventRequest

        @staticmethod
        def score_event(req):
            calls.append("score_event")
            return _FakeEventApi.score_event(req)

    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(_base(), event_api=_SpyEventApi)

    assert exc_info.value.status_code == 409
    detail = exc_info.value.detail
    assert detail["code"] == "SCOUT_RESEARCH_BARRIER_BLOCKED"
    assert detail["stage"] == "wow.global-scout-coordinator"
    assert calls == [], "controlling specialist must never be reached when scout blocks"


def test_scout_research_workers_cannot_smuggle_predictive_authority_into_the_barrier():
    """Defense-in-depth: even if a candidate payload carried a forbidden
    authority key, execute_envelope's own validate_non_predictive_output
    check inside the real Scout/Research handlers blocks it -- the v17
    ingress does not add or need a second check for this."""
    from agent_runtime.scout_research import FORBIDDEN_AUTHORITY_KEYS

    assert "model_probability" in FORBIDDEN_AUTHORITY_KEYS
    assert "terminal_label" in FORBIDDEN_AUTHORITY_KEYS
    assert "calibrated_probability_lower_bound" in FORBIDDEN_AUTHORITY_KEYS


# --- NHL: official pregame source receipt beside the capability blocker ------

_NHL_EVENT_ID = "2026020245"
_NHL_GAMECENTER_URL = f"https://api-web.nhle.com/v1/gamecenter/{_NHL_EVENT_ID}/landing"


def _nhl_start() -> str:
    return (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0).isoformat()


class _SourceResponse:
    """Streamable response shaped like the official gamecenter landing payload."""

    def __init__(self, *, start: str, raw: bytes | None = None, status: int = 200,
                 url: str = _NHL_GAMECENTER_URL):
        self.status_code = status
        self.url = url
        self.content = raw if raw is not None else json.dumps({
            "id": int(_NHL_EVENT_ID),
            "startTimeUTC": start,
            "homeTeam": {"abbrev": "NSH"},
            "awayTeam": {"abbrev": "CAR"},
            "gameType": 2,
            "gameState": "FUT",
        }).encode("utf-8")
        self.closed = False

    def iter_content(self, *, chunk_size):
        for index in range(0, len(self.content), chunk_size):
            yield self.content[index:index + chunk_size]

    def close(self):
        self.closed = True


class _SourceSession:
    def __init__(self, response=None, *, error: Exception | None = None):
        self.response = response
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error is not None:
            raise self.error
        return self.response


def _nhl_request(**overrides):
    start = _nhl_start()
    values = {
        "sport": "NHL",
        "league": "NHL",
        "event_key": f"NHL:{_NHL_EVENT_ID}",
        "official_event_id": _NHL_EVENT_ID,
        "event_start_time_utc": start,
        "settlement_basis": "FULL_GAME_INCLUDING_OT_SO",
        "home_team": "Nashville Predators",
        "away_team": "Carolina Hurricanes",
        "capture_official_source": True,
        "sport_specific_evidence": {},
    }
    values.update(overrides)
    return _base(**values), start



@pytest.mark.parametrize("entrypoint", ["public_route", "bridge_dispatcher"])
def test_nhl_official_source_is_default_off_with_no_network_or_changed_model_code(monkeypatch, entrypoint):
    """Default NHL scoring is never delayed by optional official-source capture.

    Exercise both runtime compositions: observability may replace the public
    scorer with the bridge dispatcher, which must preserve the typed blocker.
    """
    from v17 import team_event_bridge_runtime as bridges

    req, _ = _nhl_request(capture_official_source=False)
    session = _SourceSession(error=AssertionError("default NHL rows must not fetch"))
    monkeypatch.setattr(team_event_module, "_OFFICIAL_SOURCE_SESSION", session)
    scorer = (
        team_event_module.score_team_event_request
        if entrypoint == "public_route"
        else bridges.score_registered_team_event_request
    )
    with pytest.raises(HTTPException) as exc_info:
        scorer(req, event_api=_FakeEventApi)

    detail = exc_info.value.detail
    assert detail["code"] in ("MODEL_UNAVAILABLE", "MODEL_INPUTS_INSUFFICIENT")
    assert detail["team_event_capability"]["blocker"] == (
        "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED"
    )
    assert detail["official_source"]["status"] == "HELD"
    assert detail["official_source"]["hold_code"] == "NHL_SOURCE_CAPTURE_NOT_REQUESTED"
    assert detail["official_source"]["freshness"] is None
    assert detail["probability_publishable"] is False
    assert detail["can_execute"] is False
    assert session.calls == []


def test_nhl_row_reports_captured_official_identity_beside_the_capability_blocker(monkeypatch):
    req, start = _nhl_request()
    session = _SourceSession(_SourceResponse(start=start))
    monkeypatch.setattr(team_event_module, "_OFFICIAL_SOURCE_SESSION", session)
    monkeypatch.setattr(
        team_event_module, "_OFFICIAL_SOURCE_CLOCK",
        lambda: datetime.now(timezone.utc),
    )
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    assert exc_info.value.status_code in (409, 422)
    detail = exc_info.value.detail
    # Which layer answers depends on whether the governed bridge runtime is
    # installed: the registered bridge reports typed input insufficiency, the
    # base runtime reports MODEL_UNAVAILABLE. Both are fail-closed, and neither
    # may carry a probability or displace the certification blocker.
    assert detail["code"] in ("MODEL_UNAVAILABLE", "MODEL_INPUTS_INSUFFICIENT")
    capability = detail["team_event_capability"]
    assert capability["status"] == "MODEL_UNAVAILABLE"
    assert capability["blocker"] == "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED"
    assert capability["controlling_specialist"] is None
    assert "goalie_status" in capability["required_inputs"]
    source = detail["official_source"]
    assert source["status"] == "CAPTURED"
    assert source["identity"]["official_event_id"] == _NHL_EVENT_ID
    assert source["identity"]["home_team"] == "NSH"
    assert source["identity"]["away_team"] == "CAR"
    assert source["identity"]["game_state"] == "FUT"
    assert source["freshness"]["is_pregame"] is True
    assert source["freshness"]["seconds_until_start"] > 0
    assert source["goalies_confirmed"] is False
    assert source["model_invoked"] is False
    assert source["probability_publishable"] is False
    assert source["rank_eligible"] is False
    assert source["can_execute"] is False
    assert session.calls[0][1]["allow_redirects"] is False
    assert session.calls[0][1]["stream"] is True


def test_nhl_source_capture_failure_never_replaces_the_capability_blocker(monkeypatch):
    req, _start = _nhl_request()
    session = _SourceSession(error=TimeoutError("source offline"))
    monkeypatch.setattr(team_event_module, "_OFFICIAL_SOURCE_SESSION", session)
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    assert exc_info.value.status_code in (409, 422)
    detail = exc_info.value.detail
    assert detail["code"] in ("MODEL_UNAVAILABLE", "MODEL_INPUTS_INSUFFICIENT")
    assert detail["team_event_capability"]["status"] == "MODEL_UNAVAILABLE"
    assert detail["team_event_capability"]["blocker"] == (
        "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED"
    )
    assert detail["official_source"]["status"] == "HELD"
    assert detail["official_source"]["hold_code"] == "NHL_SOURCE_FETCH_FAILED"
    assert detail["official_source"]["freshness"] is None
    assert detail["official_source"]["requested_identity"]["official_event_id"] == _NHL_EVENT_ID
    assert detail["probability_publishable"] is False
    assert detail["can_execute"] is False


def test_nhl_identity_mismatch_is_a_typed_hold_not_a_probability(monkeypatch):
    req, start = _nhl_request()
    mismatched = _SourceResponse(start=start, raw=json.dumps({
        "id": 2026020246,
        "startTimeUTC": start,
        "homeTeam": {"abbrev": "NSH"},
        "awayTeam": {"abbrev": "CAR"},
        "gameType": 2,
        "gameState": "FUT",
    }).encode("utf-8"))
    monkeypatch.setattr(
        team_event_module, "_OFFICIAL_SOURCE_SESSION", _SourceSession(mismatched)
    )
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    detail = exc_info.value.detail
    assert detail["code"] in ("MODEL_UNAVAILABLE", "MODEL_INPUTS_INSUFFICIENT")
    assert detail["official_source"]["hold_code"] == "NHL_SOURCE_EVENT_IDENTITY_MISMATCH"
    assert "identity" not in detail["official_source"]
    assert detail["official_source"]["probability_publishable"] is False


def test_official_source_evidence_never_raises_for_a_duck_typed_request():
    # The bridge dispatcher accepts duck-typed requests. Enrichment must degrade
    # to a typed hold rather than raising, otherwise it would replace the
    # caller's own typed failure with an untyped 500.
    from types import SimpleNamespace

    blocks = team_event_module.official_source_evidence(
        SimpleNamespace(sport="NHL", official_event_id="2026020245")
    )
    assert blocks["official_source"]["status"] == "HELD"
    captured = team_event_module.official_source_evidence(
        SimpleNamespace(
            sport="NHL", official_event_id="2026020245", capture_official_source=True
        )
    )
    source = captured["official_source"]
    assert source["status"] == "HELD"
    assert source["hold_code"] == "NHL_SOURCE_REQUEST_IDENTITY_MISSING"
    assert source["freshness"] is None
    assert source["probability_publishable"] is False
    assert source["can_execute"] is False
    assert captured["team_event_capability"]["status"] == "MODEL_UNAVAILABLE"


def test_non_nhl_rows_never_attempt_capture_official_source(monkeypatch):
    req = _base(
        sport="CRICKET",
        league="CRICKET",
        event_key="CRICKET:test-9",
        official_event_id="test-9",
        settlement_basis="FULL_GAME_OUTRIGHT",
        sport_specific_evidence={},
    )
    session = _SourceSession(error=AssertionError("capture must not be attempted"))
    monkeypatch.setattr(team_event_module, "_OFFICIAL_SOURCE_SESSION", session)
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    detail = exc_info.value.detail
    assert detail["code"] == "MODEL_UNAVAILABLE"
    assert "official_source" not in detail
    assert "team_event_capability" not in detail
    assert session.calls == []


def test_nhl_official_source_evidence_carries_no_probability_fields(monkeypatch):
    req, start = _nhl_request()
    monkeypatch.setattr(
        team_event_module, "_OFFICIAL_SOURCE_SESSION",
        _SourceSession(_SourceResponse(start=start)),
    )
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    detail = exc_info.value.detail
    assert not any(
        key in detail
        for key in ("raw_probability", "calibrated_probability", "calibrated_lower_bound")
    )
    assert detail["probability_publishable"] is False
    assert detail["market_probability_substitution_allowed"] is False
    assert detail["generic_reasoning_substitution_allowed"] is False
    assert detail["official_source"]["probability_publishable"] is False


def test_nhl_capture_is_not_attempted_unless_the_request_opts_in(monkeypatch):
    req, _start = _nhl_request()
    req = req.model_copy(update={"capture_official_source": False})
    session = _SourceSession(error=AssertionError("capture must not run by default"))
    monkeypatch.setattr(team_event_module, "_OFFICIAL_SOURCE_SESSION", session)
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    detail = exc_info.value.detail
    assert detail["official_source"]["status"] == "HELD"
    assert detail["official_source"]["hold_code"] == "NHL_SOURCE_CAPTURE_NOT_REQUESTED"
    assert detail["official_source"]["freshness"] is None
    assert detail["official_source"]["requested_identity"]["official_event_id"] == _NHL_EVENT_ID
    assert detail["team_event_capability"]["status"] == "MODEL_UNAVAILABLE"
    assert detail["probability_publishable"] is False
    assert session.calls == []


_NHL_EVIDENCE_BLOCKS = {
    "team_event_capability": {
        "sport": "NHL",
        "status": "MODEL_UNAVAILABLE",
        "blocker": "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED",
        "controlling_specialist": None,
        "required_inputs": ["home_goalie_status"],
    },
    "official_source": {
        "status": "HELD",
        "hold_code": "NHL_SOURCE_CAPTURE_NOT_REQUESTED",
        "freshness": None,
        "requested_identity": {"official_event_id": _NHL_EVENT_ID},
        "probability_publishable": False,
    },
}


def _audited_consumer(name, req):
    """Return one production detail-rewriting consumer keyed by ``name``."""
    from v17 import full_board_overlay
    from v17 import team_event_recoverable_hold_overlay as holds
    from v17 import team_event_sport_parity as parity
    from v17 import universal_team_event_governance as governance
    from v17.team_event_governance_profiles import governance_profile_preflight

    if name == "recoverable_hold":
        return lambda detail: holds._typed_hold(dict(detail))
    if name == "sport_parity":
        return lambda detail: parity._annotate_payload(req, dict(detail), {})
    if name == "universal_governance":
        preflight = governance_profile_preflight(req)
        return lambda detail: governance._augment_exception(
            HTTPException(status_code=409, detail=detail), preflight
        ).detail
    if name == "full_board":
        return lambda detail: dict(
            full_board_overlay._typed_http_failure(
                HTTPException(status_code=409, detail=detail)
            )
        )
    raise AssertionError(f"unknown audited consumer: {name}")


@pytest.mark.parametrize(
    "consumer", ["recoverable_hold", "sport_parity", "universal_governance", "full_board"]
)
@pytest.mark.parametrize("code", ["MODEL_UNAVAILABLE", "MODEL_INPUTS_INSUFFICIENT"])
def test_detail_rewriting_consumers_preserve_official_source_evidence(consumer, code):
    """Every stage that rewrites the fail-closed detail must copy these blocks.

    These wrappers annotate with ``dict(detail)``; a consumer that re-keyed the
    detail, or read the nested blocks as the row verdict, would silently erase or
    relabel the NHL evidence on its way to the caller.
    """
    req, _start = _nhl_request(capture_official_source=False)
    source = {
        "code": code,
        "blockers": ["NHL_MODEL_NOT_CERTIFIED"],
        "probability_publishable": False,
        "can_execute": False,
        **_NHL_EVIDENCE_BLOCKS,
    }

    out = _audited_consumer(consumer, req)(source)

    assert out["code"] == code
    assert out["team_event_capability"] == _NHL_EVIDENCE_BLOCKS["team_event_capability"]
    assert out["official_source"] == _NHL_EVIDENCE_BLOCKS["official_source"]
    assert out["can_execute"] is False
    assert out["probability_publishable"] is False


def test_official_source_evidence_survives_the_installed_governance_stack(monkeypatch):
    """The real overlay stack must not drop or relabel the NHL evidence blocks.

    Installs the production order from ``v17_observability`` (bridge, recoverable
    holds, universal governance, then the outer sport-parity wrapper) and verifies
    the outermost scorer still reports both blocks with the upstream typed code.
    """
    from v17 import team_event_bridge_runtime as bridges
    from v17 import team_event_recoverable_hold_overlay as holds
    from v17 import team_event_sport_parity as parity
    from v17 import universal_team_event_governance as governance

    watched = [
        (bridges, "score_registered_team_event_request", True),
        (bridges, "team_event_bridge_health", True),
        (team_event_module, "score_team_event_request", True),
        (bridges, "_v17_team_event_recoverable_hold_installed", False),
        (bridges, "_v17_team_event_sport_parity_installed", False),
        (governance, "_INSTALLED", False),
        (governance, "_ORIGINAL_SCORE", False),
        (governance, "_ORIGINAL_HEALTH", False),
    ]
    for module, attribute, required in watched:
        if required or hasattr(module, attribute):
            monkeypatch.setattr(
                module, attribute, getattr(module, attribute, None), raising=not required
            )

    req, _start = _nhl_request(capture_official_source=False)
    # The runtime's own evidence is the reference: the stack must return these
    # exact blocks, not a re-derived or relabelled copy.
    reference = team_event_module.official_source_evidence(req)
    session = _SourceSession(error=AssertionError("the overlay stack must not capture"))
    monkeypatch.setattr(team_event_module, "_OFFICIAL_SOURCE_SESSION", session)

    bridges.install_team_event_bridge_runtime()
    holds.install_team_event_recoverable_hold_overlay()
    governance.install_universal_team_event_governance()
    parity.install_team_event_sport_parity()

    with pytest.raises(HTTPException) as exc_info:
        team_event_module.score_team_event_request(req, event_api=_FakeEventApi)

    detail = exc_info.value.detail
    assert detail["code"] in ("MODEL_UNAVAILABLE", "MODEL_INPUTS_INSUFFICIENT")
    assert detail["team_event_capability"] == reference["team_event_capability"]
    assert detail["official_source"] == reference["official_source"]
    assert detail["sport_parity_contract"]["sport"] == "NHL"
    assert "universal_governance_profile" in detail
    assert detail["can_execute"] is False
    assert detail["probability_publishable"] is False
    assert detail["rank_eligible"] is False
    assert session.calls == []


class _JsonRowDetailDB:
    """Fake PostgREST table that stores rows only as JSON text, like jsonb.

    Encoding through ``json.dumps`` makes the fake reject anything a real jsonb
    column could not hold, so a non-serializable evidence value fails here rather
    than at the production write boundary.
    """

    def __init__(self):
        self.stored = {}
        self._op = None
        self._run_id = None
        self._start = 0
        self._end = 9999
        self._fields = None
        self._payload = None

    def table(self, name):
        from v17.daily_response_contract import DAILY_ROW_DETAIL_TABLE

        assert name == DAILY_ROW_DETAIL_TABLE
        self._op = None
        self._run_id = None
        self._start, self._end, self._fields, self._payload = 0, 9999, None, None
        return self

    def upsert(self, payload, **_kwargs):
        self._op = "upsert"
        self._payload = payload
        return self

    def select(self, fields):
        self._op = "select"
        self._fields = [field.strip() for field in str(fields).split(",")]
        return self

    def eq(self, field, value):
        assert field == "run_id"
        self._run_id = value
        return self

    def order(self, *_args, **_kwargs):
        return self

    def range(self, start, end):
        self._start, self._end = start, end
        return self

    def execute(self):
        from types import SimpleNamespace

        if self._op == "upsert":
            for row in self._payload:
                self.stored[(row["run_id"], row["row_index"])] = json.dumps(row, allow_nan=False)
            return SimpleNamespace(data=[])
        rows = []
        for (run_id, _index), raw in sorted(self.stored.items(), key=lambda item: item[0][1]):
            if run_id != self._run_id:
                continue
            decoded = json.loads(raw)
            rows.append({field: decoded.get(field) for field in self._fields})
        return SimpleNamespace(data=rows[self._start:self._end + 1])


@pytest.mark.parametrize("capture", [False, True])
def test_nhl_evidence_blocks_survive_row_detail_persistence_and_read_back(
    monkeypatch, capture
):
    """The evidence blocks must cross the jsonb boundary unchanged.

    ``persist_row_detail`` writes the whole terminal row under one ``detail``
    column and only reconciles ``row_index``; a compact response therefore loses
    the evidence unless the stored payload keeps it. This drives the real write,
    a jsonb-faithful store, and the real paged read-back.
    """
    from v17.daily_response_contract import persist_row_detail, read_row_detail_page
    from v17.daily_snapshot_runtime import _terminal_row

    req, start = _nhl_request(capture_official_source=capture)
    session = (
        _SourceSession(_SourceResponse(start=start))
        if capture
        else _SourceSession(error=AssertionError("persistence must not trigger a capture"))
    )
    monkeypatch.setattr(team_event_module, "_OFFICIAL_SOURCE_SESSION", session)
    with pytest.raises(HTTPException) as exc_info:
        score_team_event_request(req, event_api=_FakeEventApi)
    payload = exc_info.value.detail

    row = _terminal_row(
        "MONEYLINE",
        {"official_event_id": _NHL_EVENT_ID, "sport": "NHL", "can_execute": False},
        payload,
        {
            "final_terminal": "HELD",
            "stages": ["EVENT_IDENTITY", "SPORT_MODEL_SELECTED"],
            "can_execute": False,
        },
    )
    db = _JsonRowDetailDB()
    context = {
        "requested_slate_date": "2026-11-04",
        "requested_timezone": "America/Chicago",
        "caller_class": "V17_DAILY_ACTION",
        "can_execute": False,
    }

    receipt = persist_row_detail(
        db, run_id="v17-nhl-held", rows=[row], request_context=context
    )
    assert receipt["status"] == "PERSISTED"
    assert receipt["rows_persisted"] == 1
    assert receipt["detail_available"] is True

    page = read_row_detail_page(db, run_id="v17-nhl-held")
    assert page["status"] == "OK"
    assert page["returned"] == 1
    stored = page["rows"][0]["detail"]

    assert stored["row_status"] == "HELD"
    assert stored["result"]["code"] == payload["code"]
    assert stored["result"]["team_event_capability"] == payload["team_event_capability"]
    assert stored["result"]["official_source"] == payload["official_source"]
    assert stored["result"]["probability_publishable"] is False
    # A fail-closed detail omits rank_eligible; absence must never be read as
    # eligibility, and an explicit True would still fail here.
    assert stored["result"].get("rank_eligible") is not True
    assert stored["result"]["can_execute"] is False
    assert stored["probability_publishable"] is False
    assert stored["can_execute"] is False
    assert stored["terminal_reduction"]["can_execute"] is False
    assert stored["daily_request_context"]["requested_slate_date"] == "2026-11-04"

    source = stored["result"]["official_source"]
    # A captured receipt is evidence persisted beside the hold; it is never a
    # published probability, and an uncaptured row stays an explicit typed hold.
    assert source["status"] == ("CAPTURED" if capture else "HELD")
    if capture:
        assert source.get("hold_code") is None
    else:
        assert source["hold_code"] == "NHL_SOURCE_CAPTURE_NOT_REQUESTED"
    assert stored["result"]["team_event_capability"]["blocker"] == (
        "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED"
    )
    assert not any(
        key in stored["result"]
        for key in ("model_probability", "calibrated_probability", "calibrated_lower_bound")
    )
    if not capture:
        assert session.calls == []


@pytest.mark.parametrize("nonfinite", [float("nan"), float("inf"), float("-inf")])
def test_jsonb_fake_rejects_non_finite_nhl_evidence(nonfinite):
    """A jsonb-incompatible number must fail closed at the real persistence seam."""
    from v17.daily_response_contract import persist_row_detail
    from v17.daily_snapshot_runtime import _terminal_row

    row = _terminal_row(
        "MONEYLINE",
        {"sport": "NHL", "can_execute": False},
        {
            "official_source": {"nonfinite_evidence": nonfinite},
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        },
        {"final_terminal": "HELD", "can_execute": False},
    )
    db = _JsonRowDetailDB()
    receipt = persist_row_detail(db, run_id="v17-nhl-invalid-jsonb", rows=[row])

    assert receipt["status"] == "PERSISTENCE_UNAVAILABLE"
    assert receipt["detail_available"] is False
    assert receipt["rows_persisted"] == 0
    assert any("ValueError" in blocker for blocker in receipt["blockers"])
    assert db.stored == {}
