from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
import team_event_request_runtime as team_request_runtime
from team_event_request_runtime import install_team_event_request_routes

EVENT = {"official_event_id":"123","official_date":"2026-09-02",
 "event_start_time":"2026-09-02T23:00:00+00:00","home_team":"Home","away_team":"Away",
 "venue_name":"Park","home_probable_pitcher":"H","away_probable_pitcher":"A",
 "snapshot_id":"11111111-1111-4111-8111-111111111111",
 "snapshot_timestamp":"2026-09-01T12:00:00+00:00","feature_hydration_status":"PASS"}

class Query:
    def __init__(self, rows=None, error=None): self.rows, self.error = rows, error
    def select(self,*a): return self
    def eq(self,*a): return self
    def order(self,*a,**k): return self
    def limit(self,*a): return self
    def execute(self):
        if self.error: raise self.error
        return type("R",(),{"data":self.rows})()
class DB:
    def __init__(self, rows=None, error=None): self.rows,self.error=rows,error
    def table(self,n): return Query(self.rows,self.error)
class API:
    class ScoreEventRequest:
        def __init__(self,**p): self.payload=p
    @staticmethod
    def score_event(req): return {"calibrated_home_probability":.62,"calibrated_away_probability":.38,
      "calibrated_home_lower_bound":.57,"calibrated_away_lower_bound":.33,
      "calibrated_home_upper_bound":.67,"calibrated_away_upper_bound":.43,
      "probability_publishable":True}

def row(**u):
    x={"research_run_id":"run","objective_lane":"OUTRIGHT_WIN_PROBABILITY","sport":"MLB",
       "league":"MLB","event_key":"MLB:123","event_state":"PREGAME","event_date":"2026-09-02",
       "timezone":"America/Chicago","price_required_for_objective":False}; x.update(u); return x
def client(db,api=API):
    app=FastAPI(); install_team_event_request_routes(app,auth_dependency=Depends(lambda: None),db_client_fn=lambda:db,event_api=api)
    return TestClient(app)

def test_market_failure_does_not_erase_sporting_probability():
    b=client(DB([EVENT])).post("/score-team-event-request",json={"rows":[row(objective_lane="MARKET_EDGE",price_required_for_objective=True)]}).json()
    assert b["rows"][0]["calibrated_probability"]==.62
    assert b["rows"][0]["blockers"]==["MARKET_DATA_UNOBTAINABLE"]
    assert b["can_execute"] is False
def test_connector_failure_taxonomy():
    b=client(DB(error=RuntimeError())).post("/score-team-event-request",json={"rows":[row()]}).json()
    assert b["rows"][0]["code"]=="PROVIDER_UNAVAILABLE" and b["reconciliation_pass"]
def test_one_row_failure_is_partial():
    class Partial(API):
        calls=0
        @classmethod
        def score_event(c,r):
            c.calls+=1
            if c.calls==2: raise RuntimeError()
            return API.score_event(r)
    b=client(DB([EVENT]),Partial).post("/score-team-event-request",json={"rows":[row(research_run_id="a"),row(research_run_id="b")]}).json()
    assert b["run_status"]=="RUN_PARTIAL" and b["rows_completed"]==1 and len(b["rows"])==2
    assert b["rows"][1]["code"]=="TRANSPORT_FAILURE"

def test_certified_nfl_lane_with_incomplete_identity_is_inputs_insufficient():
    b=client(DB([EVENT])).post("/score-team-event-request",json={"rows":[row(sport="NFL",league="NFL",event_key="NFL:1")]}).json()
    assert b["rows"][0]["code"]=="MODEL_INPUTS_INSUFFICIENT"
    assert "NFL_SCOUT_EVENT_IDENTITY_INCOMPLETE" in b["rows"][0]["blockers"]
    assert b["rows"][0]["probability_publishable"] is False
    assert b["rows"][0]["can_execute"] is False

def test_genuinely_unsupported_sport_is_model_unavailable():
    b=client(DB([EVENT])).post("/score-team-event-request",json={"rows":[row(sport="NHL",league="NHL",event_key="NHL:1")]}).json()
    assert b["rows"][0]["code"]=="MODEL_UNAVAILABLE"
    assert b["rows"][0]["probability_publishable"] is False
    assert b["rows"][0]["can_execute"] is False


def _boom(*_args, **_kwargs):
    raise RuntimeError("scorer exploded")


def test_nfl_row_scorer_failure_keeps_its_typed_blocker(monkeypatch):
    monkeypatch.setattr(team_request_runtime, "_nfl_score_request", lambda _row: object())
    monkeypatch.setattr(team_request_runtime, "score_v17_team_event_request", _boom)
    payload = {"rows": [row(sport="NFL", league="NFL", event_key="NFL:1",
                            event_start_time_utc="2026-09-02T23:00:00Z",
                            home_team="Home", away_team="Away")]}
    b = client(DB([EVENT])).post("/score-team-event-request", json=payload).json()
    assert b["rows"][0]["code"] == "MODEL_SCORER_FAILED"
    assert "NFL_ROW_SCORER_FAILURE" in b["rows"][0]["blockers"]
    assert b["rows"][0]["can_execute"] is False


def test_registered_row_scorer_failure_keeps_its_typed_blocker(monkeypatch):
    monkeypatch.setenv("WOW_V17_ACTIVE", "1")
    monkeypatch.setattr(team_request_runtime, "_registered_score_request", lambda _row: object())
    monkeypatch.setattr(team_request_runtime, "score_v17_team_event_request", _boom)
    payload = {"rows": [row(sport="NHL", league="NHL", event_key="NHL:1",
                            event_start_time_utc="2026-09-02T23:00:00Z",
                            home_team="Home", away_team="Away")]}
    b = client(DB([EVENT])).post("/score-team-event-request", json=payload).json()
    assert b["rows"][0]["code"] == "MODEL_SCORER_FAILED"
    assert "TEAM_EVENT_ROW_SCORER_FAILURE" in b["rows"][0]["blockers"]
    assert b["rows"][0]["can_execute"] is False


def test_registered_identity_incomplete_keeps_its_typed_blocker(monkeypatch):
    monkeypatch.setenv("WOW_V17_ACTIVE", "1")
    payload = {"rows": [row(sport="NHL", league="NHL", event_key="NHL:1")]}
    b = client(DB([EVENT])).post("/score-team-event-request", json=payload).json()
    assert b["rows"][0]["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert "TEAM_EVENT_IDENTITY_INCOMPLETE" in b["rows"][0]["blockers"]
    assert b["rows"][0]["can_execute"] is False


def test_mlb_row_scorer_failure_keeps_its_typed_blocker():
    class Exploding(API):
        @staticmethod
        def score_event(_req):
            raise RuntimeError("boom")

    b = client(DB([EVENT]), Exploding).post(
        "/score-team-event-request", json={"rows": [row()]}
    ).json()
    assert b["rows"][0]["code"] == "TRANSPORT_FAILURE"
    assert "ROW_SCORER_FAILURE" in b["rows"][0]["blockers"]
    assert b["rows"][0]["can_execute"] is False


def test_mlb_builder_value_error_is_an_identity_input_defect():
    # A hydrated record that cannot satisfy the request identity/schema contract
    # is an input class; calling it a transport failure moves the blame to a
    # layer that never ran.
    class Invalid(API):
        class ScoreEventRequest:
            def __init__(self, **_payload):
                raise ValueError("identity incomplete")

    b = client(DB([EVENT]), Invalid).post(
        "/score-team-event-request", json={"rows": [row()]}
    ).json()
    assert b["rows"][0]["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert b["rows"][0]["blockers"] == ["TEAM_EVENT_IDENTITY_INCOMPLETE"]
    assert b["rows"][0]["detail"]["error_type"] == "ValueError"
    assert b["rows"][0]["probability_publishable"] is False
    assert b["run_status"] == "BLOCKED"
    assert b["can_execute"] is False


def test_mlb_v17_builder_value_error_keeps_the_identity_class(monkeypatch):
    # The V17 builder is the one production uses; its identity/schema ValueError
    # must land on the input class, not on the 500 residual arm.
    monkeypatch.setenv("WOW_V17_ACTIVE", "1")
    monkeypatch.setattr(
        team_request_runtime, "_mlb_v17_score_request",
        lambda *_a, **_k: (_ for _ in ()).throw(ValueError("identity incomplete")),
    )
    b = client(DB([EVENT])).post(
        "/score-team-event-request", json={"rows": [row()]}
    ).json()
    assert b["rows"][0]["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert b["rows"][0]["blockers"] == ["TEAM_EVENT_IDENTITY_INCOMPLETE"]
    assert b["rows"][0]["detail"]["error_type"] == "ValueError"
    assert b["rows"][0]["terminal_status"] == "HELD"
    assert b["rows"][0]["probability_publishable"] is False
    assert b["rows_held"] == 1 and b["rows_completed"] == 0
    assert b["run_status"] == "BLOCKED"
    assert b["can_execute"] is False


def test_mlb_builder_key_error_fails_the_request(monkeypatch):
    monkeypatch.setenv("WOW_V17_ACTIVE", "1")
    monkeypatch.setattr(
        team_request_runtime, "_mlb_v17_score_request",
        lambda *_a, **_k: (_ for _ in ()).throw(KeyError("venue_name")),
    )
    resp = client(DB([EVENT])).post("/score-team-event-request", json={"rows": [row()]})
    assert resp.status_code == 500
    detail = resp.json()["detail"]
    assert detail["code"] == "TEAM_EVENT_CONSTRUCTION_FAULT"
    assert detail["error_type"] == "KeyError"
    assert detail["can_execute"] is False


def _raise_value_error(*_args, **_kwargs):
    raise ValueError("TEAM_EVENT_IDENTITY_INCOMPLETE")


def test_registered_identity_value_error_keeps_the_identity_class(monkeypatch):
    monkeypatch.setenv("WOW_V17_ACTIVE", "1")
    monkeypatch.setattr(team_request_runtime, "_registered_score_request", _raise_value_error)
    payload = {"rows": [row(sport="NHL", league="NHL", event_key="NHL:1",
                            event_start_time_utc="2026-09-02T23:00:00Z",
                            home_team="Home", away_team="Away")]}
    b = client(DB([EVENT])).post("/score-team-event-request", json=payload).json()
    assert b["rows"][0]["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert "TEAM_EVENT_IDENTITY_INCOMPLETE" in b["rows"][0]["blockers"]
    assert "TEAM_EVENT_ROW_SCORER_FAILURE" not in b["rows"][0]["blockers"]
    assert b["rows"][0]["can_execute"] is False


def test_registered_scorer_value_error_remains_a_scorer_failure(monkeypatch):
    # Same exception type and message, but raised by the scoring call: origin,
    # not the message, decides the class.
    monkeypatch.setenv("WOW_V17_ACTIVE", "1")
    monkeypatch.setattr(team_request_runtime, "_registered_score_request", lambda _row: object())
    monkeypatch.setattr(team_request_runtime, "score_v17_team_event_request", _raise_value_error)
    payload = {"rows": [row(sport="NHL", league="NHL", event_key="NHL:1",
                            event_start_time_utc="2026-09-02T23:00:00Z",
                            home_team="Home", away_team="Away")]}
    b = client(DB([EVENT])).post("/score-team-event-request", json=payload).json()
    assert b["rows"][0]["code"] == "MODEL_SCORER_FAILED"
    assert "TEAM_EVENT_ROW_SCORER_FAILURE" in b["rows"][0]["blockers"]
    assert "TEAM_EVENT_IDENTITY_INCOMPLETE" not in b["rows"][0]["blockers"]
    assert b["rows"][0]["can_execute"] is False


def _raise_type_error(*_args, **_kwargs):
    raise TypeError("envelope shape invalid")


def test_registered_envelope_type_error_is_a_construction_fault(monkeypatch):
    # Identity and schema validation raise ValueError; a TypeError can only come
    # from calling the builder with the wrong shape, so it is our own defect and
    # must fail the request instead of being absorbed into a row receipt.
    monkeypatch.setenv("WOW_V17_ACTIVE", "1")
    monkeypatch.setattr(team_request_runtime, "_registered_score_request", _raise_type_error)
    payload = {"rows": [row(sport="NHL", league="NHL", event_key="NHL:1",
                            event_start_time_utc="2026-09-02T23:00:00Z",
                            home_team="Home", away_team="Away")]}
    resp = client(DB([EVENT])).post("/score-team-event-request", json=payload)
    assert resp.status_code == 500
    detail = resp.json()["detail"]
    assert detail["code"] == "TEAM_EVENT_CONSTRUCTION_FAULT"
    assert detail["error_type"] == "TypeError"
    assert detail["can_execute"] is False
    assert "TEAM_EVENT_IDENTITY_INCOMPLETE" not in resp.text

def test_registered_construction_bug_is_not_reported_as_an_input_defect(monkeypatch):
    # An identity/schema ValueError belongs to the input class; a KeyError from
    # the builder itself fails the request rather than borrowing that class.
    monkeypatch.setenv("WOW_V17_ACTIVE", "1")

    def build(row_):
        if row_.research_run_id == "identity-fail":
            raise ValueError("TEAM_EVENT_IDENTITY_INCOMPLETE")
        raise KeyError("home_team")

    monkeypatch.setattr(team_request_runtime, "_registered_score_request", build)

    def post(run_id):
        return client(DB([EVENT])).post("/score-team-event-request", json={"rows": [
            row(sport="NHL", league="NHL", event_key="NHL:1", research_run_id=run_id,
                event_start_time_utc="2026-09-02T23:00:00Z", home_team="Home", away_team="Away")]})

    b = post("identity-fail").json()
    assert b["rows"][0]["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert b["rows"][0]["blockers"] == ["TEAM_EVENT_IDENTITY_INCOMPLETE"]
    assert b["rows"][0]["detail"]["error_type"] == "ValueError"
    assert b["rows_held"] == 1 and b["rows_completed"] == 0

    resp = post("bug-row")
    assert resp.status_code == 500
    detail = resp.json()["detail"]
    assert detail["code"] == "TEAM_EVENT_CONSTRUCTION_FAULT"
    assert detail["error_type"] == "KeyError"
    assert detail["can_execute"] is False
    assert "TEAM_EVENT_IDENTITY_INCOMPLETE" not in resp.text

def test_registered_envelope_typed_provider_failure_keeps_its_code(monkeypatch):
    # Construction can raise a typed provider failure; it must not be relabelled
    # as an identity-input defect.
    monkeypatch.setenv("WOW_V17_ACTIVE", "1")

    def _typed_failure(_row):
        raise HTTPException(
            status_code=422,
            detail={"code": "PROVIDER_UNAVAILABLE", "blocker_code": "PROVIDER_EVIDENCE_UNAVAILABLE"},
        )

    monkeypatch.setattr(team_request_runtime, "_registered_score_request", _typed_failure)
    payload = {"rows": [row(sport="NHL", league="NHL", event_key="NHL:1",
                            event_start_time_utc="2026-09-02T23:00:00Z",
                            home_team="Home", away_team="Away")]}
    b = client(DB([EVENT])).post("/score-team-event-request", json=payload).json()
    assert b["rows"][0]["code"] == "PROVIDER_UNAVAILABLE"
    assert "PROVIDER_EVIDENCE_UNAVAILABLE" in b["rows"][0]["blockers"]
    assert "TEAM_EVENT_IDENTITY_INCOMPLETE" not in b["rows"][0]["blockers"]
    assert b["rows"][0]["can_execute"] is False


def _flaky_completion(real):
    def complete(row_, *args):
        if row_.research_run_id == "bad-row":
            raise RuntimeError("completion bug")
        return real(row_, *args)

    return complete


def test_mlb_completion_fault_holds_row_and_keeps_the_partial_run(monkeypatch):
    monkeypatch.setattr(
        team_request_runtime, "_completed",
        _flaky_completion(team_request_runtime._completed),
    )
    payload = {"rows": [row(research_run_id="bad-row"), row(research_run_id="good-row")]}
    b = client(DB([EVENT])).post("/score-team-event-request", json=payload).json()
    assert b["run_status"] == "RUN_PARTIAL"
    assert b["rows_completed"] == 1 and b["rows_held"] == 1
    assert b["rows"][0]["code"] == "MODEL_OUTPUT_INVALID"
    assert "TEAM_EVENT_BACKEND_INVALID_RESPONSE" in b["rows"][0]["blockers"]
    assert b["rows"][0]["can_execute"] is False
    assert b["rows"][1]["terminal_status"] == "COMPLETED"
    assert b["can_execute"] is False


def test_registered_completion_fault_holds_row_and_keeps_the_partial_run(monkeypatch):
    monkeypatch.setenv("WOW_V17_ACTIVE", "1")
    monkeypatch.setattr(team_request_runtime, "_registered_score_request", lambda _row: object())
    package = {
        "calibrated_probability": 0.61,
        "calibrated_lower_bound": 0.54,
        "calibrated_upper_bound": 0.68,
        "selected_participant": "Home",
        "probability_publishable": True,
        "rank_eligible": True,
        "can_execute": False,
    }
    monkeypatch.setattr(team_request_runtime, "score_v17_team_event_request", lambda *a, **k: dict(package))
    monkeypatch.setattr(
        team_request_runtime, "_completed_registered",
        _flaky_completion(team_request_runtime._completed_registered),
    )
    payload = {"rows": [
        row(sport="NHL", league="NHL", event_key="NHL:1", research_run_id="bad-row",
            event_start_time_utc="2026-09-02T23:00:00Z", home_team="Home", away_team="Away"),
        row(sport="NHL", league="NHL", event_key="NHL:2", research_run_id="good-row",
            event_start_time_utc="2026-09-02T23:00:00Z", home_team="Home", away_team="Away"),
    ]}
    b = client(DB([EVENT])).post("/score-team-event-request", json=payload).json()
    assert b["run_status"] == "RUN_PARTIAL"
    assert b["rows_completed"] == 1 and b["rows_held"] == 1
    assert b["rows"][0]["code"] == "MODEL_OUTPUT_INVALID"
    assert b["rows"][1]["terminal_status"] == "COMPLETED"
    assert b["can_execute"] is False


def test_nfl_completion_fault_holds_row_and_keeps_the_partial_run(monkeypatch):
    package = {
        "code": "GOVERNED_PROBABILITY_PUBLISHED",
        "terminal_label": "FINAL_APPROVED",
        "selected_participant": "Home",
        "calibrated_selection_probability": 0.61,
        "rank_calibrated_lower_bound": 0.55,
        "calibrated_home_upper_bound": 0.69,
        "probability_publishable": True,
        "rank_eligible": True,
        "can_execute": False,
    }
    monkeypatch.setattr(team_request_runtime, "_nfl_score_request", lambda _row: object())
    monkeypatch.setattr(team_request_runtime, "score_v17_team_event_request", lambda *a, **k: dict(package))
    monkeypatch.setattr(
        team_request_runtime, "_completed_nfl",
        _flaky_completion(team_request_runtime._completed_nfl),
    )
    payload = {"rows": [
        row(sport="NFL", league="NFL", event_key="NFL:1", research_run_id="bad-row",
            event_start_time_utc="2026-09-02T23:00:00Z", home_team="Home", away_team="Away"),
        row(sport="NFL", league="NFL", event_key="NFL:2", research_run_id="good-row",
            event_start_time_utc="2026-09-02T23:00:00Z", home_team="Home", away_team="Away"),
    ]}
    b = client(DB([EVENT])).post("/score-team-event-request", json=payload).json()
    assert b["run_status"] == "RUN_PARTIAL"
    assert b["rows_completed"] == 1 and b["rows_held"] == 1
    assert b["rows"][0]["code"] == "MODEL_OUTPUT_INVALID"
    assert b["rows"][1]["terminal_status"] == "COMPLETED"
    assert b["can_execute"] is False


def test_nfl_builder_defects_fail_the_request_while_identity_value_error_is_input(monkeypatch):
    def build(row_):
        if row_.research_run_id == "identity-fail":
            raise ValueError("NFL_SCOUT_EVENT_IDENTITY_INCOMPLETE")
        if row_.research_run_id == "type-fail":
            raise TypeError("envelope shape invalid")
        raise KeyError("home_team")

    monkeypatch.setattr(team_request_runtime, "_nfl_score_request", build)

    def post(run_id):
        return client(DB([EVENT])).post("/score-team-event-request", json={"rows": [
            row(sport="NFL", league="NFL", event_key=f"NFL:{run_id}", research_run_id=run_id,
                event_start_time_utc="2026-09-02T23:00:00Z", home_team="Home", away_team="Away")]})

    b = post("identity-fail").json()
    assert b["rows"][0]["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert b["rows"][0]["blockers"] == ["NFL_SCOUT_EVENT_IDENTITY_INCOMPLETE"]
    assert b["rows"][0]["detail"]["error_type"] == "ValueError"

    for run_id, exc_name in (("type-fail", "TypeError"), ("key-fail", "KeyError")):
        resp = post(run_id)
        assert resp.status_code == 500
        detail = resp.json()["detail"]
        assert detail["code"] == "TEAM_EVENT_CONSTRUCTION_FAULT"
        assert detail["error_type"] == exc_name
        assert detail["can_execute"] is False
        assert "NFL_SCOUT_EVENT_IDENTITY_INCOMPLETE" not in resp.text

def test_nfl_construction_fault_is_input_class_while_scorer_fault_is_not(monkeypatch):
    def build(row_):
        if row_.research_run_id == "build-fail":
            raise ValueError("identity inputs unusable")
        return {"research_run_id": row_.research_run_id}

    def score(req, **_kwargs):
        if req["research_run_id"] == "score-fail":
            raise ValueError("scorer exploded")
        raise AssertionError("unexpected scoring request")

    monkeypatch.setattr(team_request_runtime, "_nfl_score_request", build)
    monkeypatch.setattr(team_request_runtime, "score_v17_team_event_request", score)
    payload = {"rows": [
        row(sport="NFL", league="NFL", event_key="NFL:1", research_run_id="build-fail",
            event_start_time_utc="2026-09-02T23:00:00Z", home_team="Home", away_team="Away"),
        row(sport="NFL", league="NFL", event_key="NFL:2", research_run_id="score-fail",
            event_start_time_utc="2026-09-02T23:00:00Z", home_team="Home", away_team="Away"),
    ]}
    b = client(DB([EVENT])).post("/score-team-event-request", json=payload).json()
    assert b["rows_completed"] == 0 and b["rows_held"] == 2
    construction, scorer = b["rows"]
    assert construction["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert construction["blockers"] == ["NFL_SCOUT_EVENT_IDENTITY_INCOMPLETE"]
    assert construction["detail"]["error_type"] == "ValueError"
    assert scorer["code"] == "MODEL_SCORER_FAILED"
    assert scorer["blockers"] == ["NFL_ROW_SCORER_FAILURE"]
    assert scorer["detail"]["error_type"] == "ValueError"
    assert b["can_execute"] is False
