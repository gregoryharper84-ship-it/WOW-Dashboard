# Exact-head CI requeue after merging #2512 provenance tip.
from datetime import datetime, timezone
import json
from pathlib import Path
import textwrap
from types import SimpleNamespace

import pytest

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

import v17.basketball_model_maintenance as maintenance
from basketball_certification_write import BasketballCertificationWriteError


def test_default_maintenance_live_fetch_persists_but_explicit_replay_cannot_borrow_later_snapshot(monkeypatch):
    """Verify default maintenance live fetch persists but explicit replay cannot borrow later snapshot."""
    import basketball_event_hydration_runtime as hydration

    class Clock(datetime):
        calls = 0

        @classmethod
        def now(cls, tz=None):
            """Freeze the ambient live clock without requesting a historical replay."""
            cls.calls += 1
            return cls(2026, 11, 6, 8, 0, cls.calls, tzinfo=timezone.utc)

    row = {
        "game_id": "401", "game_date": "2026-11-05",
        "game_date_time": "2026-11-05T23:30:00-05:00",
        "home_id": "7", "away_id": "8", "season": "2027", "season_type": "2",
        "home_score": "111", "away_score": "109",
        "status_type_completed": "true", "status_type_description": "Final",
        "_wow_source_observed_at": "2026-11-06T08:00:02Z",
    }
    monkeypatch.setattr(maintenance, "datetime", Clock)
    monkeypatch.setattr(hydration, "datetime", Clock)
    monkeypatch.setattr(maintenance, "hydrate", hydration.hydrate)
    monkeypatch.setattr(hydration, "fetch_sportsdataverse_games", lambda *_: [row])
    monkeypatch.setattr(hydration, "_latest_persisted_game_date", lambda *_: None)
    batches = []
    monkeypatch.setattr(hydration, "_persist_rows", lambda _db, _sport, rows: (batches.append(list(rows)), len(rows))[1])
    monkeypatch.setattr(maintenance, "run_training_replay", lambda *_args, **_kwargs: {"status": "TEST_ONLY"})
    live = maintenance.run_basketball_model_maintenance(object(), sports=("NBA",), seasons=(2027,))
    assert live["rows"][0]["hydration"]["settled_rows"] == 1
    assert batches[-1][0]["source_retrieved_at"] == row["_wow_source_observed_at"]
    replay = maintenance.run_basketball_model_maintenance(
        object(), sports=("NBA",), seasons=(2027,),
        now=Clock(2026, 11, 6, 8, 0, 1, tzinfo=timezone.utc),
    )
    assert replay["rows"][0]["hydration"]["settled_rows"] == 0
    assert batches[-1] == []
    assert live["probability_publishable"] is False


def test_default_seasons_are_four_year_window():
    """Verify default seasons are four year window."""
    assert maintenance.default_seasons(datetime(2026, 9, 15, tzinfo=timezone.utc)) == (2023, 2024, 2025, 2026)


def test_maintenance_updates_shadow_evidence_without_promotion(monkeypatch):
    """Verify maintenance updates shadow evidence without promotion."""
    seen = []

    def fake_hydrate(sport, seasons, client=None, *, now=None):
        seen.append(("hydrate", sport, tuple(seasons), client, now))
        return {"sport": sport, "settled_rows": 100, "can_execute": False}

    def fake_replay(sport, client=None):
        seen.append(("replay", sport, client))
        return {
            "sport": sport,
            "persisted_status": "SHADOW",
            "promotion_attempted": False,
            "can_execute": False,
        }

    monkeypatch.setattr(maintenance, "hydrate", fake_hydrate)
    monkeypatch.setattr(maintenance, "run_training_replay", fake_replay)
    db = object()
    result = maintenance.run_basketball_model_maintenance(db, seasons=(2025, 2026))

    assert result["status"] == "COMPLETE"
    assert result["rows_updated"] == 2
    assert result["rows_fresh_acquisition_degraded"] == 0
    assert result["automatic_certification"] is False
    assert result["automatic_promotion"] is False
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False
    assert all(row["status"] == "SHADOW_EVIDENCE_UPDATED" for row in result["rows"])
    assert all(row["hydration_status"] == "FRESH_ACQUISITION_UPDATED" for row in result["rows"])
    assert all(row["promotion_attempted"] is False for row in result["rows"])
    assert seen[0][:3] == ("hydrate", "NBA", (2025, 2026))
    # The default run lets hydration acquire its own post-fetch cutoff.
    # Explicit historical cutoffs are covered separately and remain fixed.
    assert seen[0][4] is None


def test_missing_provider_credential_replays_persisted_corpus(monkeypatch):
    """Verify missing provider credential replays persisted corpus."""
    def fail_hydration(*_args, **_kwargs):
        raise maintenance.BasketballHydrationError("BALLDONTLIE_API_KEY unavailable")

    replay_calls = []

    def replay(sport, client=None):
        replay_calls.append((sport, client))
        return {
            "sport": sport,
            "persisted_status": "SHADOW",
            "provenance_preflight": {"provenance_complete": True},
            "freshness_preflight": {"freshness_status": "PASS"},
            "promotion_attempted": False,
            "can_execute": False,
        }

    monkeypatch.setattr(maintenance, "hydrate", fail_hydration)
    monkeypatch.setattr(maintenance, "run_training_replay", replay)
    db = object()
    result = maintenance.run_basketball_model_maintenance(db, sports=("NBA",), seasons=(2026,))
    row = result["rows"][0]

    assert result["status"] == "COMPLETE"
    assert result["rows_updated"] == 1
    assert result["rows_fresh_acquisition_degraded"] == 1
    assert row["status"] == "SHADOW_EVIDENCE_UPDATED"
    assert row["hydration_status"] == "FRESH_ACQUISITION_BLOCKED_USING_PERSISTED_CORPUS"
    assert row["hydration_blocker"]["code"] == "BALLDONTLIE_API_KEY unavailable"
    assert row["hydration_blocker"]["stage"] == "FRESH_SOURCE_HYDRATION"
    assert replay_calls == [("NBA", db)]
    assert row["probability_publishable"] is False
    assert row["can_execute"] is False


def test_partial_hydration_write_never_trains_a_half_persisted_corpus(monkeypatch):
    """Verify partial hydration write never trains a half persisted corpus."""
    def partial_hydrate(*_args, **_kwargs):
        raise maintenance.BasketballHydrationPartialWriteError(
            "BASKETBALL_HYDRATION_PARTIAL_WRITE_REPLAY_FORBIDDEN"
        )

    def forbidden_replay(*_args, **_kwargs):
        raise AssertionError("partial persisted corpus must never reach replay")

    monkeypatch.setattr(maintenance, "hydrate", partial_hydrate)
    monkeypatch.setattr(maintenance, "run_training_replay", forbidden_replay)
    result = maintenance.run_basketball_model_maintenance(
        object(), sports=("NBA",), seasons=(2025, 2026)
    )
    row = result["rows"][0]
    assert result["status"] == "BLOCKED"
    assert result["rows_updated"] == 0
    assert row["status"] == "BLOCKED"
    assert row["code"] == "BASKETBALL_HYDRATION_PARTIAL_WRITE_REPLAY_FORBIDDEN"
    assert row["hydration_blocker"]["requires_corpus_reconciliation"] is True
    assert row["hydration_blocker"]["recoverable"] is False
    assert row["probability_publishable"] is False
    assert row["can_execute"] is False


def test_hydration_and_persisted_replay_failure_remain_blocked(monkeypatch):
    """Verify hydration and persisted replay failure remain blocked."""
    def fail_hydration(*_args, **_kwargs):
        raise maintenance.BasketballHydrationError("BALLDONTLIE_API_KEY unavailable")

    def fail_replay(*_args, **_kwargs):
        raise RuntimeError("WNBA_TRAINING_CORPUS_EMPTY")

    monkeypatch.setattr(maintenance, "hydrate", fail_hydration)
    monkeypatch.setattr(maintenance, "run_training_replay", fail_replay)
    result = maintenance.run_basketball_model_maintenance(object(), sports=("WNBA",), seasons=(2026,))
    row = result["rows"][0]

    assert result["status"] == "BLOCKED"
    assert row["code"] == "WNBA_TRAINING_CORPUS_EMPTY"
    assert row["hydration_blocker"]["code"] == "BALLDONTLIE_API_KEY unavailable"
    assert row["probability_publishable"] is False
    assert row["can_execute"] is False


def test_maintenance_route_is_internal_and_auth_wrapped(monkeypatch):
    """Verify maintenance route is internal and auth wrapped."""
    app = FastAPI()
    monkeypatch.setattr(maintenance, "scout_route_auth_dependency", lambda dep: dep)
    monkeypatch.setattr(
        maintenance,
        "run_basketball_model_maintenance",
        lambda db: {
            "status": "BLOCKED",
            "rows": [],
            "automatic_certification": False,
            "automatic_promotion": False,
            "probability_publishable": False,
            "can_execute": False,
        },
    )
    maintenance.install_basketball_model_maintenance_route(
        app,
        auth_dependency=Depends(lambda: None),
        db_client_fn=lambda: SimpleNamespace(),
    )
    client = TestClient(app)
    response = client.post("/internal/v17/basketball-model-maintenance")
    assert response.status_code == 200
    assert response.json()["can_execute"] is False
    assert sum(route.path == "/internal/v17/basketball-model-maintenance" for route in app.routes) == 1

    maintenance.install_basketball_model_maintenance_route(
        app,
        auth_dependency=Depends(lambda: None),
        db_client_fn=lambda: SimpleNamespace(),
    )
    assert sum(route.path == "/internal/v17/basketball-model-maintenance" for route in app.routes) == 1


def test_maintenance_route_runs_isolated_nba_lineup_research(monkeypatch):
    """The research hook gets the bound event API and can never change maintenance."""
    app = FastAPI()
    monkeypatch.setattr(maintenance, "scout_route_auth_dependency", lambda dep: dep)
    base = {"status": "COMPLETE", "rows": [], "automatic_certification": False,
            "automatic_promotion": False, "probability_publishable": False, "can_execute": False}
    monkeypatch.setattr(maintenance, "run_basketball_model_maintenance", lambda db: dict(base))
    db, event_api, seen = SimpleNamespace(), SimpleNamespace(), {}

    def fake_research(*args, **kwargs):
        seen["args"], seen["kwargs"] = args, kwargs
        raise RuntimeError("research outage")

    monkeypatch.setattr("v17.native_research.runner.nba_lineup_research_after_maintenance", fake_research)
    maintenance.install_basketball_model_maintenance_route(
        app, auth_dependency=Depends(lambda: None), db_client_fn=lambda: db, event_api=event_api,
    )
    response = TestClient(app).post("/internal/v17/basketball-model-maintenance")
    body = response.json()
    assert response.status_code == 200 and body["status"] == "COMPLETE" and body["can_execute"] is False
    assert seen["args"] == (db,) and seen["kwargs"]["event_api"] is event_api
    assert body["native_research"] == {"status": "FAILED", "code": "NATIVE_RESEARCH_HOOK_RUNTIMEERROR",
                                       "evidence_only": True, "can_execute": False}


def test_maintenance_route_sanitizes_unhandled_exception(monkeypatch):
    """Verify maintenance failures do not expose exception or provider detail."""
    app = FastAPI()
    monkeypatch.setattr(maintenance, "scout_route_auth_dependency", lambda dep: dep)

    def broken_client():
        raise RuntimeError("postgres://secret-provider-detail")

    maintenance.install_basketball_model_maintenance_route(
        app,
        auth_dependency=Depends(lambda: None),
        db_client_fn=broken_client,
    )

    response = TestClient(app).post("/internal/v17/basketball-model-maintenance")

    assert response.status_code == 500
    assert response.json() == {
        "status": "BLOCKED",
        "stage": "BASKETBALL_MODEL_MAINTENANCE",
        "code": "BASKETBALL_MODEL_MAINTENANCE_FAILED",
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }
    assert "postgres://secret-provider-detail" not in response.text
    assert "RuntimeError" not in response.text


def test_live_basketball_maintenance_never_runs_on_push():
    """Verify live basketball maintenance never runs on push."""
    repo_root = Path(__file__).resolve().parents[2]
    workflow = (
        repo_root / ".github" / "workflows" / "wow-v17-basketball-model-maintenance.yml"
    ).read_text(encoding="utf-8")

    assert "if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'" in workflow
    assert "(github.event_name == 'push' && github.ref == 'refs/heads/main')" not in workflow
    assert 'WOW_CAN_EXECUTE: "false"' in workflow
    assert 'WOW_DRY_RUN_ONLY: "true"' in workflow


def test_replay_success_cannot_disguise_stale_basketball_source(monkeypatch):
    """Verify replay success cannot disguise stale basketball source."""
    monkeypatch.setattr(
        maintenance, "hydrate",
        lambda *_args, **_kwargs: {
            "sport": "NBA", "settled_rows": 0,
            "fresh_acquisition_new_settled_games": 0,
            "latest_game_date_before": "2026-06-13",
            "latest_game_date_after": "2026-06-13",
            "recent_supplement_status": {2026: "NO_NEW_SETTLEMENT"},
            "can_execute": False,
        },
    )
    monkeypatch.setattr(
        maintenance, "run_training_replay",
        lambda *_args, **_kwargs: {
            "sport": "NBA", "persisted_status": "SHADOW",
            "promotion_attempted": False, "can_execute": False,
        },
    )
    result = maintenance.run_basketball_model_maintenance(object(), sports=("NBA",), seasons=(2026,))
    assert result["status"] == "COMPLETE"  # Existing corpus was replayed, not hydrated
    assert result["rows_updated"] == 1
    assert result["rows_no_new_settlements"] == 1
    assert result["rows_fresh_acquisition_degraded"] == 0
    assert result["rows"][0]["hydration_status"] == "FRESH_ACQUISITION_NO_NEW_SETTLEMENTS_USING_PERSISTED_CORPUS"
    assert result["rows"][0]["status"] == "SHADOW_EVIDENCE_UPDATED"
    assert result["automatic_promotion"] is False
    assert result["probability_publishable"] is False


def test_provider_blocked_after_successful_csv_is_counted_as_degraded(monkeypatch):
    """Verify provider blocked after successful csv is counted as degraded."""
    monkeypatch.setattr(
        maintenance, "hydrate",
        lambda *_args, **_kwargs: {
            "sport": "NBA",
            "settled_rows": 0, "fresh_acquisition_new_settled_games": 0,
            "recent_supplement_status": {2026: "SOURCE_BLOCKED:ESPN_RECENT_SOURCE_HTTP_403"},
            "can_execute": False,
        },
    )
    monkeypatch.setattr(
        maintenance, "run_training_replay",
        lambda *_args, **_kwargs: {"persisted_status": "SHADOW", "can_execute": False},
    )
    out = maintenance.run_basketball_model_maintenance(object(), sports=("NBA",), seasons=(2026,))
    assert out["status"] == "COMPLETE"  # Replay result independent of provider network
    assert out["rows_fresh_acquisition_degraded"] == 1
    assert out["rows"][0]["hydration_status"] == "FRESH_ACQUISITION_PARTIAL_SOURCE_BLOCKED_USING_PERSISTED_CORPUS"
    assert out["rows_no_new_settlements"] == 0
    assert out["probability_publishable"] is False
    assert out["can_execute"] is False


def test_missing_fresh_acquisition_counter_is_unverified_not_updated(monkeypatch):
    """Verify missing fresh acquisition counter is unverified not updated."""
    monkeypatch.setattr(
        maintenance, "hydrate",
        lambda *_args, **_kwargs: {"sport": "NBA", "can_execute": False},
    )
    monkeypatch.setattr(
        maintenance, "run_training_replay",
        lambda *_args, **_kwargs: {"persisted_status": "SHADOW", "can_execute": False},
    )
    out = maintenance.run_basketball_model_maintenance(object(), sports=("NBA",), seasons=(2026,))
    assert out["rows"][0]["hydration_status"] == "FRESH_ACQUISITION_NOT_VERIFIED"
    assert out["rows_fresh_acquisition_unverified"] == 1
    assert out["automatic_certification"] is False


def test_opening_ramp_uses_trusted_2027_espn_nba_release_but_2026_wnba(monkeypatch):
    """Verify opening ramp uses trusted 2027 espn nba release but 2026 wnba."""
    calls = []
    def fake_hydrate(sport, seasons, client=None, *, now=None):
        calls.append((sport, tuple(seasons), now))
        return {
            "sport": sport, "settled_rows": 1,
            "fresh_acquisition_new_settled_games": 1,
            "latest_game_date_after": "2026-10-22",
            "can_execute": False,
        }
    monkeypatch.setattr(maintenance, "hydrate", fake_hydrate)
    monkeypatch.setattr(
        maintenance, "run_training_replay",
        lambda sport, client=None: {
            "persisted_status": "SHADOW", "can_execute": False,
        },
    )
    outcome = maintenance.run_basketball_model_maintenance(
        object(), sports=("NBA", "WNBA"),
        now=datetime(2026, 10, 23, 17, tzinfo=timezone.utc),
    )
    expected_clock = datetime(2026, 10, 23, 17, tzinfo=timezone.utc)
    assert calls == [
        ("NBA", (2024, 2025, 2026, 2027), expected_clock),
        ("WNBA", (2023, 2024, 2025, 2026), expected_clock),
    ]
    assert outcome["seasons_by_sport"] == {
        "NBA": [2024, 2025, 2026, 2027],
        "WNBA": [2023, 2024, 2025, 2026],
    }
    # Acquisition keeps the explicit clock and sport-specific season labels;
    # unbounded persisted replay cannot claim historical shadow evidence.
    assert outcome["rows_updated"] == 0
    assert all(row["code"] == "BASKETBALL_HISTORICAL_REPLAY_CUTOFF_UNSUPPORTED" for row in outcome["rows"])
    assert outcome["automatic_certification"] is False
    assert outcome["automatic_promotion"] is False
    assert outcome["probability_publishable"] is False
    assert outcome["can_execute"] is False


def test_nba_release_year_rotates_only_after_october_opening():
    """Verify nba release year rotates only after october opening."""
    assert maintenance.default_seasons(
        datetime(2026, 9, 30, tzinfo=timezone.utc), sport="NBA",
    ) == (2023, 2024, 2025, 2026)
    assert maintenance.default_seasons(
        datetime(2026, 10, 1, tzinfo=timezone.utc), sport="NBA",
    ) == (2024, 2025, 2026, 2027)
    assert maintenance.default_seasons(
        datetime(2026, 10, 23, tzinfo=timezone.utc), sport="WNBA",
    ) == (2023, 2024, 2025, 2026)
    assert maintenance.default_seasons(
        datetime(2027, 1, 1, tzinfo=timezone.utc), sport="NBA",
    ) == (2024, 2025, 2026, 2027)

def test_scheduled_nba_november_rejects_june_only_corpus_before_replay(monkeypatch):
    # Actual 2026-11-03 scheduler reported COMPLETE despite latest NBA
    # persisted settled game still being 2026-06-13. This must be a HOLD.
    """Verify scheduled nba november rejects june only corpus before replay."""
    monkeypatch.setattr(maintenance, "hydrate", lambda *_args, **_kwargs: {
        "sport": "NBA", "settled_rows": 8919,
        "latest_game_date_before": "2026-06-13",
        "latest_game_date_after": "2026-06-13",
        "fresh_acquisition_new_settled_games": 0,
        "can_execute": False,
    })
    monkeypatch.setattr(
        maintenance, "run_training_replay",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Never train on a stale current-season corpus")
        ),
    )
    result = maintenance.run_basketball_model_maintenance(
        object(), sports=("NBA",),
        now=datetime(2026, 11, 4, 12, tzinfo=timezone.utc),
    )
    assert result["status"] == "BLOCKED"
    assert result["rows_updated"] == 0
    assert result["rows_blocked"] == 1
    assert result["rows"][0]["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"
    assert result["rows"][0]["hydration_blocker"]["required_season_start"] == "2026-10-01"
    assert result["rows"][0]["hydration_blocker"]["latest_persisted_game_date"] == "2026-06-13"
    assert result["can_execute"] is False
    assert result["probability_publishable"] is False


def test_scheduled_nba_replay_allowed_when_current_season_is_persisted(monkeypatch):
    """A default live refresh still replays the current verified corpus."""
    class LiveClock(datetime):
        @classmethod
        def now(cls, tz=None):
            """Freeze the ambient live clock without requesting a historical replay."""
            return cls(2026, 11, 4, 12, tzinfo=timezone.utc)

    monkeypatch.setattr(maintenance, "datetime", LiveClock)
    monkeypatch.setattr(maintenance, "_nba_verified_current_season_date",
                        lambda _db, _clock: "2026-11-03")
    called = []
    monkeypatch.setattr(maintenance, "hydrate", lambda *_args, **_kwargs: {
        "sport": "NBA", "settled_rows": 0,
        "latest_game_date_before": "2026-11-03",
        "latest_game_date_after": "2026-11-03",
        "fresh_acquisition_new_settled_games": 0,
        "can_execute": False,
    })
    monkeypatch.setattr(
        maintenance, "run_training_replay",
        lambda sport, client=None: (
            called.append(sport) or {
                "sport": sport, "persisted_status": "SHADOW",
                "promotion_attempted": False, "can_execute": False,
            }
        ),
    )
    result = maintenance.run_basketball_model_maintenance(
        object(), sports=("NBA",),
    )
    assert result["status"] == "COMPLETE"
    assert result["rows"][0]["hydration_status"] == "FRESH_ACQUISITION_NO_NEW_SETTLEMENTS_USING_PERSISTED_CORPUS"
    assert called == ["NBA"]
    assert result["automatic_certification"] is False
    assert result["can_execute"] is False


def test_nba_scheduled_unverified_or_future_date_fails_closed(monkeypatch):
    """Verify nba scheduled unverified or future date fails closed."""
    for invalid in (None, "not-a-date", "2026-11-08"):
        monkeypatch.setattr(maintenance, "hydrate", lambda *_args, **_kwargs: {
            "sport": "NBA",
            "latest_game_date_after": invalid,
            "fresh_acquisition_new_settled_games": 0,
            "can_execute": False,
        })
        monkeypatch.setattr(
            maintenance, "run_training_replay",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("unverified corpus cannot be replayed")
            ),
        )
        result = maintenance.run_basketball_model_maintenance(
            object(), sports=("NBA",),
            now=datetime(2026, 11, 4, tzinfo=timezone.utc),
        )
        assert result["rows"][0]["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"
        assert result["rows_updated"] == 0
        assert result["can_execute"] is False


def test_nba_current_season_hydration_failure_is_not_successful_replay(monkeypatch):
    """Verify nba current season hydration failure is not successful replay."""
    def unavailable(*_args, **_kwargs):
        raise maintenance.BasketballHydrationError("NBA_SOURCE_HTTP_503")

    monkeypatch.setattr(maintenance, "hydrate", unavailable)
    monkeypatch.setattr(
        maintenance, "run_training_replay",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cannot replay without current-season settled evidence")
        ),
    )
    result = maintenance.run_basketball_model_maintenance(
        object(), sports=("NBA",),
        now=datetime(2026, 11, 4, tzinfo=timezone.utc),
    )
    assert result["status"] == "BLOCKED"
    assert result["rows_updated"] == 0
    assert result["rows"][0]["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"
    assert result["rows"][0]["hydration_blocker"]["latest_persisted_game_date"] is None
    upstream = result["rows"][0]["hydration_blocker"]["upstream_hydration_blocker"]
    assert upstream["code"] == "NBA_SOURCE_HTTP_503"
    assert upstream["error_type"] == "BasketballHydrationError"
    assert upstream["stage"] == "FRESH_SOURCE_HYDRATION"
    assert upstream["can_execute"] is False
    assert result["rows"][0]["probability_publishable"] is False
    assert result["can_execute"] is False


def test_nba_current_season_gap_preserves_wnba_and_offseason(monkeypatch):
    """Verify nba current season gap preserves wnba and offseason."""
    assert maintenance._nba_current_season_data_gap(
        {"latest_game_date_after": "2026-06-13",
         "regular_season_start_by_season": {2027: "2026-10-20T23:30:00Z"},
         "source_by_season": {2027: "SPORTSDATAVERSE_ESPN"}},
        datetime(2026, 10, 17, tzinfo=timezone.utc),
    ) is None
    assert maintenance._nba_current_season_data_gap(
        {"latest_game_date_after": "2026-12-31",
         "latest_current_season_game_date_after": "2026-12-31"},
        datetime(2027, 1, 3, tzinfo=timezone.utc),
    ) is None
    assert maintenance._nba_current_season_data_gap(
        {"latest_game_date_after": "2026-06-13"},
        datetime(2027, 1, 3, tzinfo=timezone.utc),
    )["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"


def test_nba_current_season_recovery_target_rotates_with_year():
    """Verify nba current season recovery target rotates with year."""
    gap_2027 = maintenance._nba_current_season_data_gap(
        {"latest_game_date_after": "2026-06-13"},
        datetime(2026, 11, 5, tzinfo=timezone.utc),
    )
    gap_2028 = maintenance._nba_current_season_data_gap(
        {"latest_game_date_after": "2027-06-18"},
        datetime(2027, 11, 5, tzinfo=timezone.utc),
    )
    assert gap_2027["required_season_label"] == 2027
    assert gap_2027["next_action"] == (
        "REACQUIRE_CANONICAL_2027_SDV_SEASON_AND_VERIFY_PERSISTED_SETTLEMENTS"
    )
    assert gap_2028["required_season_label"] == 2028
    assert gap_2028["next_action"] == (
        "REACQUIRE_CANONICAL_2028_SDV_SEASON_AND_VERIFY_PERSISTED_SETTLEMENTS"
    )
    assert gap_2028["can_execute"] is False


def test_failed_calibration_builder_persists_typed_nonpromotable_shadow(monkeypatch):
    """A non-promotable Platt fit must not disappear before review receipts."""
    from dataclasses import dataclass
    import basketball_specialist_pipeline as pipeline
    from v17.basketball_team_event_calibration_artifact import BasketballCalibrationArtifactError

    @dataclass
    class FakeArtifact:
        artifact_checksum: str = "a" * 64
        training_row_count: int = 300
        train_start_date: str = "2024-01-01"
        train_end_date: str = "2025-01-01"
        holdout_row_count: int = 80
        holdout_brier: float = 0.23
        holdout_log_loss: float = 0.65
        holdout_accuracy: float = 0.60

    @dataclass
    class FakeDecision:
        capability_status: str = "CERTIFIED"
        reason_code: str = "OK"

    writes = {}
    rows = {}
    class FakeTable:
        def __init__(self, name):
            """Initialize recorded DDL statements and the synthetic failure trigger."""
            self.name = name
            self.mode = "write"
        def insert(self, row):
            writes[self.name] = row
            return self
        def upsert(self, row, **_kwargs):
            writes[self.name] = row
            rows[self.name] = dict(row)
            return self
        def select(self, *_args, **_kwargs):
            self.mode = "select"
            return self
        def eq(self, *_args):
            return self
        def limit(self, *_args):
            return self
        def execute(self):
            """Record DDL and return the row this fake was asked to persist."""
            if self.mode == "select" and self.name in rows:
                return SimpleNamespace(data=[rows[self.name]])
            return SimpleNamespace(data=[])

    class FakeDb:
        def table(self, name):
            return FakeTable(name)

    artifact = FakeArtifact()
    calibration = SimpleNamespace(
        result=None,
        coefficients=SimpleNamespace(a=0.1, b=0.9),
        metrics=SimpleNamespace(brier=0.24, log_loss=0.65, ece=0.05, calibration_bias=0.01),
    )
    monkeypatch.setattr(pipeline, "load_games", lambda *_args: [object()])
    monkeypatch.setattr(pipeline, "build_pregame_features", lambda *_args: [object()])
    monkeypatch.setattr(pipeline, "train_specialist", lambda *_args, **_kw: artifact)
    monkeypatch.setattr(pipeline, "disjoint_calibration_and_holdout",
                        lambda *_args: ([object()], [object()]))
    monkeypatch.setattr(pipeline, "_walk_forward_raw",
                        lambda *_args: ([0.4]*240, [0, 1]*120, [i//40 for i in range(240)],
                                        ["2025-01-01T00:00:00+00:00"]*240))
    monkeypatch.setattr(pipeline, "phase_b_platt", lambda *_args: calibration)
    monkeypatch.setattr(pipeline, "evaluate_untouched_calibrated_holdout",
                        lambda *_args: {"holdout_rows": 80, "publication_authorized": False})
    monkeypatch.setattr(pipeline, "certification_decision", lambda *_args, **_kw: FakeDecision())
    def reject_calibration_artifact(**_kw):
        raise BasketballCalibrationArtifactError("BASKETBALL_PLATT_CALIBRATION_NOT_PROMOTABLE")
    monkeypatch.setattr(pipeline, "build_shadow_binary_calibration_artifact",
                        reject_calibration_artifact)

    result = pipeline.fit_and_persist("NBA", client=FakeDb(), provenance_complete=True)
    assert result["persisted_status"] == "SHADOW"
    assert result["calibration_artifact_sha256"] is None
    assert result["calibration_artifact_certification_status"] is None
    assert result["calibration_artifact_block"] == "BASKETBALL_PLATT_CALIBRATION_NOT_PROMOTABLE"
    model = writes["wow_basketball_team_event_model_artifacts"]
    calibrator = writes["wow_basketball_team_event_calibrators"]
    certification = writes["wow_basketball_team_event_certification"]
    assert model["active"] is calibrator["active"] is False
    assert model["promoted"] is calibrator["promoted"] is False
    assert calibrator["calibration_artifact_payload"] is None
    assert calibrator["calibration_artifact_sha256"] is None
    assert certification["capability_status"] == "SHADOW"
    assert certification["reason_code"] == "BASKETBALL_CALIBRATION_ARTIFACT_BLOCKED"
    assert certification["certification_notes"]["calibration_artifact_block"] == (
        "BASKETBALL_PLATT_CALIBRATION_NOT_PROMOTABLE"
    )
    assert certification["certification_notes"]["promotion_attempted"] is False
    assert result["can_execute"] is False


@pytest.mark.parametrize("sport", ["NBA", "WNBA"])
@pytest.mark.parametrize("source_failed", [False, True])
def test_explicit_clock_never_replays_unbounded_persisted_corpus(monkeypatch, sport, source_failed):
    """A cutoff on hydration cannot authorize fitting a later persisted corpus."""
    def hydrate(*_args, **_kwargs):
        """Acquire and persist canonical settled evidence with source and calendar metadata."""
        if source_failed:
            raise maintenance.BasketballHydrationError("SOURCE_HTTP_503")
        return {"settled_rows": 0, "latest_game_date_after": "2026-11-04"}

    replayed = []
    monkeypatch.setattr(maintenance, "hydrate", hydrate)
    monkeypatch.setattr(maintenance, "run_training_replay", lambda *a, **kw: replayed.append(sport) or {})
    cutoff = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)
    result = maintenance.run_basketball_model_maintenance(
        object(), sports=(sport,), seasons=(2027,), now=cutoff,
    )
    assert replayed == []
    assert result["status"] == "BLOCKED"
    assert result["rows_updated"] == 0
    row = result["rows"][0]
    assert row["code"] == "BASKETBALL_HISTORICAL_REPLAY_CUTOFF_UNSUPPORTED"
    assert row["replay_cutoff"] == cutoff.isoformat()
    assert row["replay_attempted"] is False
    assert row["promotion_attempted"] is False
    assert row["probability_publishable"] is False
    assert row["can_execute"] is False
    if source_failed:
        assert row["hydration_blocker"]["code"] == "SOURCE_HTTP_503"
    else:
        assert row["hydration"]["settled_rows"] == 0


@pytest.mark.parametrize("latest", [None, "2026-06-13", "2026-10-24"])
def test_late_october_requires_current_season_persisted_settlement(latest):
    """A prior, absent or future corpus cannot pass after the acquired opening."""
    evidence = {
        "latest_game_date_after": latest,
        "regular_season_start_by_season": {2027: "2026-10-20T23:30:00Z"},
        "source_by_season": {2027: "SPORTSDATAVERSE_ESPN"},
    }
    gap = maintenance._nba_current_season_data_gap(evidence, datetime(2026, 10, 23, tzinfo=timezone.utc))
    assert gap["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"
    assert gap["required_season_start"] == "2026-10-01"
    assert gap["required_season_label"] == 2027


@pytest.mark.parametrize("opening", [None, "bad", "2026-10-20T23:30:00", "2027-01-01T00:00:00Z"])
def test_october_preopening_exception_requires_valid_acquired_calendar(opening):
    """Unknown, naive or wrong-season opening evidence cannot waive the data hold."""
    evidence = {
        "latest_game_date_after": "2026-06-13",
        "regular_season_start_by_season": {2027: opening},
        "source_by_season": {2027: "SPORTSDATAVERSE_ESPN"},
    }
    gap = maintenance._nba_current_season_data_gap(evidence, datetime(2026, 10, 17, tzinfo=timezone.utc))
    assert gap["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"


def test_late_october_source_failure_keeps_native_error_and_never_replays(monkeypatch):
    """Missing October acquisition cannot turn a June corpus into a successful refresh."""
    class OctoberClock(datetime):
        @classmethod
        def now(cls, tz=None):
            """Freeze the ambient live clock after the actual season opening."""
            return cls(2026, 10, 23, tzinfo=timezone.utc)

    monkeypatch.setattr(maintenance, "datetime", OctoberClock)
    def unavailable(*_args, **_kwargs):
        raise maintenance.BasketballHydrationError("NBA_SOURCE_HTTP_503")
    replayed = []
    monkeypatch.setattr(maintenance, "hydrate", unavailable)
    monkeypatch.setattr(maintenance, "run_training_replay", lambda *a, **kw: replayed.append(True) or {})
    result = maintenance.run_basketball_model_maintenance(object(), sports=("NBA",))
    assert replayed == []
    row = result["rows"][0]
    assert row["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"
    assert row["hydration_blocker"]["upstream_hydration_blocker"]["code"] == "NBA_SOURCE_HTTP_503"
    assert result["rows_updated"] == 0


@pytest.mark.parametrize("clock", ["2026-10-17T12:00:00Z", "2026-10-20T23:29:59Z"])
def test_verified_acquired_opening_preserves_preseason_shadow_replay(clock):
    """Before canonical opening, a prior-season corpus remains a valid research input."""
    evidence = {
        "latest_game_date_after": "2026-06-13",
        "regular_season_start_by_season": {"2027": "2026-10-20T23:30:00Z"},
        "source_by_season": {"2027": "SPORTSDATAVERSE_ESPN"},
    }
    assert maintenance._nba_current_season_data_gap(evidence, datetime.fromisoformat(clock.replace("Z", "+00:00"))) is None


@pytest.mark.parametrize("change", [{}, {"season": "2026"}, {"game_date_time": "bad"}, {"game_date": "2026-11-01", "game_date_time": "2026-11-01T01:30:00"}])
def test_opening_calendar_uses_acquired_regular_schedule_and_rejects_ambiguity(change):
    """Season conflict, malformed start or ambiguous Eastern time cannot waive a hold."""
    import basketball_event_hydration_runtime as hydration
    first = {"game_id": "1", "game_date": "2026-10-20", "home_id": "7", "away_id": "8", "season": "2027", "season_type": "2", "game_date_time": "2026-10-20T19:30:00", **change}
    later = {"game_id": "2", "game_date": "2026-10-21", "home_id": "7", "away_id": "8", "season": "2027", "season_type": "2", "game_date_time": "2026-10-21T19:30:00"}
    opening = hydration._sportsdataverse_regular_season_start([later, first], 2027)
    assert opening == (None if change else "2026-10-20T23:30:00+00:00")


def test_hydrate_returns_opening_from_canonical_schedule_without_settling_future_game(monkeypatch):
    """Actual hydration exposes the acquired opening while a future game stays unsettled."""
    import basketball_event_hydration_runtime as hydration
    raw = {"game_id": "1", "game_date": "2026-10-20", "home_id": "7", "away_id": "8", "season": "2027", "season_type": "2", "game_date_time": "2026-10-20T19:30:00", "status_type_completed": "false"}
    monkeypatch.setattr(hydration, "fetch_sportsdataverse_games", lambda *_args: [raw])
    monkeypatch.setattr(hydration, "_latest_persisted_game_date", lambda *_args: None)
    written = []
    monkeypatch.setattr(hydration, "_persist_rows", lambda _db, _sport, rows: written.extend(rows) or 0)
    result = hydration.hydrate("NBA", (2027,), object(), now=datetime(2026, 10, 17, tzinfo=timezone.utc))
    assert result["regular_season_start_by_season"] == {2027: "2026-10-20T23:30:00+00:00"}
    assert result["source_by_season"] == {2027: "SPORTSDATAVERSE_ESPN"}
    assert result["settled_rows"] == 0
    assert written == []


@pytest.mark.parametrize("clock", ["2026-10-20T23:30:00Z", "2026-10-21T01:30:00+02:00"])
def test_opening_instant_already_requires_current_settlement(clock):
    """Equivalent UTC offsets cannot extend the pre-opening exception through tipoff."""
    evidence = {"latest_game_date_after": "2026-06-13", "regular_season_start_by_season": {2027: "2026-10-20T23:30:00Z"}, "source_by_season": {2027: "SPORTSDATAVERSE_ESPN"}}
    gap = maintenance._nba_current_season_data_gap(evidence, datetime.fromisoformat(clock.replace("Z", "+00:00")))
    assert gap["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"


@pytest.mark.parametrize("provider", ["BALLDONTLIE", "ESPN_SCOREBOARD"])
def test_unverified_provider_cannot_claim_preopening_exception(provider):
    """Only the existing canonical acquired schedule can establish opening evidence."""
    evidence = {"latest_game_date_after": "2026-06-13", "regular_season_start_by_season": {2027: "2026-10-20T23:30:00Z"}, "source_by_season": {2027: provider}}
    assert maintenance._nba_current_season_data_gap(evidence, datetime(2026, 10, 17, tzinfo=timezone.utc))["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"


def test_conflicting_same_game_calendar_cannot_prove_preopening():
    """Contradictory starts for one source ID invalidate its opening evidence."""
    import basketball_event_hydration_runtime as hydration
    row = {"game_id": "1", "game_date": "2026-10-20", "home_id": "7", "away_id": "8", "season_type": "2", "game_date_time": "2026-10-20T19:30:00"}
    assert hydration._sportsdataverse_regular_season_start([row, {**row, "game_date": "2026-10-21", "game_date_time": "2026-10-21T19:30:00"}], 2027) is None
    assert hydration._sportsdataverse_regular_season_start([{**row, "season_type": "1"}], 2027) is None


def test_current_october_settlement_preserves_live_replay_without_calendar_bypass():
    """Actual persisted current-season evidence passes even without an opening exception."""
    assert maintenance._nba_current_season_data_gap(
        {"latest_game_date_after": "2026-10-22",
         "latest_current_season_game_date_after": "2026-10-22"},
        datetime(2026, 10, 23, tzinfo=timezone.utc),
    ) is None


@pytest.mark.parametrize("latest", ["not-a-date", "2026-10-18", ""])
def test_preopening_cannot_waive_invalid_persisted_chronology(latest):
    """A verified future opening cannot authorize malformed or future corpus dates."""
    evidence = {"latest_game_date_after": latest, "regular_season_start_by_season": {2027: "2026-10-20T23:30:00Z"}, "source_by_season": {2027: "SPORTSDATAVERSE_ESPN"}}
    gap = maintenance._nba_current_season_data_gap(evidence, datetime(2026, 10, 17, tzinfo=timezone.utc))
    assert gap["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"


@pytest.mark.parametrize("latest", [None, "2026-06-13"])
def test_preopening_preserves_absent_or_valid_prior_corpus_contract(latest):
    """The pre-opening exception remains available only for absent or valid past evidence."""
    evidence = {"latest_game_date_after": latest, "regular_season_start_by_season": {2027: "2026-10-20T23:30:00Z"}, "source_by_season": {2027: "SPORTSDATAVERSE_ESPN"}}
    assert maintenance._nba_current_season_data_gap(evidence, datetime(2026, 10, 17, tzinfo=timezone.utc)) is None


def test_fresh_nba_calendar_date_without_same_season_persisted_proof_holds():
    """A cross-season October row cannot qualify a stale NBA model corpus."""
    gap = maintenance._nba_current_season_data_gap(
        {"latest_game_date_after": "2026-10-22"},
        datetime(2026, 10, 23, tzinfo=timezone.utc),
    )
    assert gap["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"
    assert gap["current_season_readback_code"] == "NBA_CURRENT_SEASON_PERSISTED_PROOF_MISSING"


def test_verified_nba_season_readback_enforces_exact_label_and_canonical_source():
    """The DB result must match the season filter, ESPN ID, and SDV provenance."""
    class Query:
        def __init__(self, rows):
            self.rows = rows
            self.filters = []
            self.limit_count = None
            self.page = None
        def select(self, fields, *, count=None):
            assert fields == "game_date,season,game_id,source_provider"
            assert count in (None, "exact")
            return self
        def eq(self, name, value):
            self.filters.append((name, value))
            return self
        def gte(self, name, value):
            assert (name, value) == ("game_date", "2026-10-01")
            return self
        def lte(self, name, value):
            assert (name, value) == ("game_date", "2026-11-06")
            return self
        def order(self, key, *, desc):
            assert key in {"game_date", "game_id"} and desc
            return self
        def limit(self, count):
            assert count in (1, 101)
            self.limit_count = count
            return self
        def range(self, start, end):
            assert end - start == 99
            self.page = (start, end)
            return self
        def execute(self):
            assert ("settled", True) in self.filters
            if self.page is not None:
                return SimpleNamespace(
                    data=self.rows[self.page[0]:self.page[1] + 1],
                    count=len(self.rows),
                )
            if self.limit_count == 1:
                return SimpleNamespace(data=self.rows[:1])
            assert ("game_date", "2026-11-05") in self.filters
            return SimpleNamespace(data=[
                x for x in self.rows if x.get("game_date") == "2026-11-05"
            ][:self.limit_count])
    class DB:
        def __init__(self, rows):
            self.rows = rows
        def table(self, table_name):
            assert table_name == "wow_nba_training_games"
            return Query(self.rows)
    clock = datetime(2026, 11, 6, tzinfo=timezone.utc)
    good = {"game_date": "2026-11-05", "season": 2027,
            "game_id": "espn-401809999", "source_provider": "SPORTSDATAVERSE_ESPN"}
    assert maintenance._nba_verified_current_season_date(DB([good]), clock) == "2026-11-05"
    assert maintenance._nba_verified_current_season_date(DB([]), clock) is None
    for bad in ({**good, "season": 2026},
                {**good, "game_id": "401809999"},
                {**good, "source_provider": "ESPN_SCOREBOARD"}):
        with pytest.raises(maintenance.BasketballHydrationError):
            maintenance._nba_verified_current_season_date(DB([bad]), clock)
    # A valid 2027 game on the same calendar day must not mask a
    # separate mislabeled, alien-provider or duplicate settled game.
    another = {**good, "game_id": "espn-401810000"}
    assert maintenance._nba_verified_current_season_date(DB([good, another]), clock) == "2026-11-05"
    for contaminant in ({**another, "season": 2026},
                        {**another, "source_provider": "ESPN_SCOREBOARD"},
                        {**another, "game_id": good["game_id"]},
                        {**another, "game_id": "espn-²"}):
        with pytest.raises(maintenance.BasketballHydrationError):
            maintenance._nba_verified_current_season_date(DB([good, contaminant]), clock)

    earlier = {**another, "game_date": "2026-10-28"}
    assert maintenance._nba_verified_current_season_date(DB([good, earlier]), clock) == "2026-11-05"
    # The last day is clean, but one older settled row is not: no shadow replay.
    for prior_bad in ({**earlier, "season": 2026},
                      {**earlier, "source_provider": "ESPN_SCOREBOARD"},
                      {**earlier, "season": None},
                      {**earlier, "source_provider": None},
                      {**earlier, "game_id": "espn-²"}):
        with pytest.raises(maintenance.BasketballHydrationError):
            maintenance._nba_verified_current_season_date(DB([good, prior_bad]), clock)


def test_scheduled_nba_replay_refuses_wrong_season_or_untrusted_hydration_proof(monkeypatch):
    """A recent but wrongly labeled stored row cannot unlock shadow fitting."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 6, 16, tzinfo=timezone.utc)
    monkeypatch.setattr(maintenance, "datetime", Clock)
    monkeypatch.setattr(maintenance, "hydrate", lambda *_args, **_kwargs: {
        "sport": "NBA", "latest_game_date_after": "2026-11-05",
        "latest_current_season_game_date_after": "2026-11-05",
        "fresh_acquisition_new_settled_games": 1,
    })
    monkeypatch.setattr(maintenance, "_nba_verified_current_season_date", lambda *_: None)
    monkeypatch.setattr(maintenance, "run_training_replay",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("a wrong-season corpus must never replay")
        ))
    result = maintenance.run_basketball_model_maintenance(object(), sports=("NBA",))
    assert result["status"] == "BLOCKED"
    assert result["rows_updated"] == 0
    assert result["rows"][0]["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"
    assert result["rows"][0]["hydration_blocker"]["current_season_readback_code"] == (
        "NBA_CURRENT_SEASON_PERSISTED_PROOF_MISSING"
    )
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_scheduled_nba_readback_transport_failure_holds_without_secret_leak(monkeypatch):
    """Readback errors must never become SHADOW_EVIDENCE_UPDATED."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 6, 16, tzinfo=timezone.utc)
    monkeypatch.setattr(maintenance, "datetime", Clock)
    monkeypatch.setattr(maintenance, "hydrate", lambda *_args, **_kwargs: {
        "sport": "NBA", "latest_game_date_after": "2026-11-05",
        "fresh_acquisition_new_settled_games": 1,
    })
    def fail(*_):
        raise RuntimeError("postgres://secret-provider-host")
    monkeypatch.setattr(maintenance, "_nba_verified_current_season_date", fail)
    monkeypatch.setattr(maintenance, "run_training_replay",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("never replay unverified season")
        ))
    outcome = maintenance.run_basketball_model_maintenance(object(), sports=("NBA",))
    hold = outcome["rows"][0]
    assert hold["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"
    assert hold["hydration_blocker"]["current_season_readback_code"] == (
        "NBA_CURRENT_SEASON_PERSISTED_READBACK_FAILED"
    )
    assert "secret-provider-host" not in str(hold)
    assert outcome["can_execute"] is False


def test_nba_latest_settled_row_must_itself_be_current_season():
    """An older valid season row cannot excuse a newer wrongly labeled row."""
    gap = maintenance._nba_current_season_data_gap(
        {"latest_game_date_after": "2026-11-05",
         "latest_current_season_game_date_after": "2026-10-22"},
        datetime(2026, 11, 6, tzinfo=timezone.utc),
    )
    assert gap["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"
    assert gap["latest_verified_current_season_game_date"] == "2026-10-22"
    assert gap["can_execute"] is False


@pytest.mark.parametrize(
    "verified",
    ["2026-09-30", "2026-11-06", "2026-11-07", "not-a-date", "", None],
)
def test_nba_verified_season_date_must_match_latest_settlement(verified):
    """Malformed, pre-season, later-than-latest or future verified dates HOLD."""
    gap = maintenance._nba_current_season_data_gap(
        {"latest_game_date_after": "2026-11-05",
         "latest_current_season_game_date_after": verified},
        datetime(2026, 11, 6, tzinfo=timezone.utc),
    )
    assert gap["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"
    assert gap["can_execute"] is False


def test_nba_latest_day_readback_rejects_oversized_or_unverified_rows():
    """Partial day retrieval and missing identity must not authorize replay."""
    class Query:
        def __init__(self, rows, call):
            self.rows, self.call = rows, call
        def select(self, _fields):
            return self
        def eq(self, *_args):
            return self
        def order(self, *_args, **_kwargs):
            return self
        def limit(self, _n):
            return self
        def execute(self):
            return SimpleNamespace(data=self.rows[:1] if self.call == 0 else self.rows)
    class DB:
        def __init__(self, rows):
            self.rows, self.call = rows, 0
        def table(self, _name):
            q = Query(self.rows, self.call)
            self.call += 1
            return q
    clock = datetime(2026, 11, 6, tzinfo=timezone.utc)
    valid = {"game_date": "2026-11-05", "season": 2027,
             "game_id": "espn-401810000", "source_provider": "SPORTSDATAVERSE_ESPN"}
    with pytest.raises(maintenance.BasketballHydrationError, match="NBA_CURRENT_SEASON_READBACK_INCOMPLETE"):
        maintenance._nba_verified_current_season_date(DB([valid] * 101), clock)
    # The returned latest-day list must include the row read as globally latest.
    missing_identity = {**valid, "game_id": "espn-401810001"}
    class SplitDB:
        def __init__(self):
            self.call = 0
        def table(self, _name):
            q = Query([valid] if self.call == 0 else [missing_identity], self.call)
            self.call += 1
            return q
    with pytest.raises(maintenance.BasketballHydrationError, match="NBA_CURRENT_SEASON_PERSISTED_IDENTITY_MISMATCH"):
        maintenance._nba_verified_current_season_date(SplitDB(), clock)


def test_nba_current_season_full_window_paginates_and_never_trusts_truncation():
    """All pages of the settled October-November season are checked."""
    class Query:
        def __init__(self, db):
            self.db, self.lim, self.page = db, None, None
        def select(self, _fields, *, count=None):
            assert count in (None, "exact")
            return self
        def eq(self, *_args):
            return self
        def gte(self, *_args):
            return self
        def lte(self, *_args):
            return self
        def order(self, *_args, **_kwargs):
            return self
        def limit(self, count):
            self.lim = count
            return self
        def range(self, a, b):
            self.page = (a, b)
            return self
        def execute(self):
            if self.page is not None:
                a, b = self.page
                selected = self.db.rows[a:b + 1]
                if self.db.cap is not None:
                    selected = selected[:self.db.cap]
                return SimpleNamespace(
                    data=selected,
                    count=len(self.db.rows) if self.db.has_exact_count else None,
                )
            if self.lim == 1:
                return SimpleNamespace(data=self.db.rows[:1])
            return SimpleNamespace(data=[
                r for r in self.db.rows if r["game_date"] == "2026-11-05"
            ][:101])
    class DB:
        def __init__(self, rows, *, cap=None, has_exact_count=True):
            self.rows, self.cap, self.has_exact_count = rows, cap, has_exact_count
        def table(self, _name):
            return Query(self)
    clock = datetime(2026, 11, 6, tzinfo=timezone.utc)
    rows = [
        {"game_date": "2026-11-05" if i == 0 else "2026-10-28", "season": 2027,
         "game_id": f"espn-{401810000 + i}",
         "source_provider": "SPORTSDATAVERSE_ESPN"}
        for i in range(135)
    ]
    assert maintenance._nba_verified_current_season_date(DB(rows), clock) == "2026-11-05"
    # An API cap of 50 rows must not hide the other 85 settled games.
    for limited in (DB(rows, cap=50), DB(rows, has_exact_count=False)):
        with pytest.raises(
            maintenance.BasketballHydrationError,
            match="NBA_CURRENT_SEASON_READBACK_INCOMPLETE",
        ):
            maintenance._nba_verified_current_season_date(limited, clock)
    corrupted = [{**r} for r in rows]
    corrupted[110]["season"] = 2026
    with pytest.raises(maintenance.BasketballHydrationError, match="NBA_CURRENT_SEASON_PERSISTED_PROVENANCE_INVALID"):
        maintenance._nba_verified_current_season_date(DB(corrupted), clock)



def test_typed_maintenance_failure_codes_never_expose_provider_or_db_details():
    """Sanitize exception messages without relabeling known typed failures."""
    assert maintenance._public_failure_code(
        maintenance.BasketballHydrationError("NBA_SOURCE_HTTP_503"),
        "BASKETBALL_HYDRATION_FAILED",
    ) == "NBA_SOURCE_HTTP_503"
    assert maintenance._public_failure_code(
        maintenance.BasketballHydrationError(
            "NBA_CURRENT_SEASON_PERSISTED_PROVENANCE_INVALID"
        ),
        "NBA_CURRENT_SEASON_PERSISTED_READBACK_FAILED",
    ) == "NBA_CURRENT_SEASON_PERSISTED_PROVENANCE_INVALID"
    assert maintenance._public_failure_code(
        maintenance.BasketballHydrationError(
            "NBA_CANONICAL_SDV_SOURCE_UNAVAILABLE:postgres://secret-host"
        ),
        "BASKETBALL_HYDRATION_FAILED",
    ) == "NBA_CANONICAL_SDV_SOURCE_UNAVAILABLE"
    assert maintenance._public_failure_code(
        maintenance.BasketballHydrationError("BALLDONTLIE_API_KEY unavailable"),
        "BASKETBALL_HYDRATION_FAILED",
    ) == "BALLDONTLIE_API_KEY unavailable"
    assert maintenance._public_failure_code(
        RuntimeError("WNBA_TRAINING_CORPUS_EMPTY"),
        "BASKETBALL_TRAINING_REPLAY_BLOCKED",
    ) == "WNBA_TRAINING_CORPUS_EMPTY"
    assert maintenance._public_failure_code(
        maintenance.BasketballHydrationError("NBA_CANONICAL_DAY_READBACK_FAILED"),
        "BASKETBALL_HYDRATION_FAILED",
    ) == "NBA_CANONICAL_DAY_READBACK_FAILED"
    assert maintenance._public_failure_code(
        maintenance.BasketballHydrationError("NBA_CANONICAL_DAY_READBACK_INCOMPLETE"),
        "BASKETBALL_HYDRATION_FAILED",
    ) == "NBA_CANONICAL_DAY_READBACK_INCOMPLETE"
    assert maintenance._public_failure_code(
        maintenance.BasketballHydrationError("NBA_CANONICAL_DAY_PROVIDER_UNVERIFIED"),
        "BASKETBALL_HYDRATION_FAILED",
    ) == "NBA_CANONICAL_DAY_PROVIDER_UNVERIFIED"
    assert maintenance._public_failure_code(
        RuntimeError("NBA_TRAINING_PAGINATION_DUPLICATE_GAME_IDS sample=1,2"),
        "BASKETBALL_TRAINING_REPLAY_BLOCKED",
    ) == "NBA_TRAINING_PAGINATION_DUPLICATE_GAME_IDS"
    assert maintenance._public_failure_code(
        RuntimeError("WNBA_TRAINING_PAGINATION_DUPLICATE_GAME_IDS sample=9"),
        "BASKETBALL_TRAINING_REPLAY_BLOCKED",
    ) == "WNBA_TRAINING_PAGINATION_DUPLICATE_GAME_IDS"
    assert maintenance._public_failure_code(
        RuntimeError("NBA_SECRET_DATABASE_PASSWORD"),
        "BASKETBALL_HYDRATION_FAILED",
    ) == "BASKETBALL_HYDRATION_FAILED"
    assert maintenance._public_failure_code(
        RuntimeError(""),
        "BASKETBALL_HYDRATION_FAILED",
    ) == "BASKETBALL_HYDRATION_FAILED"
    assert maintenance._public_failure_code(
        RuntimeError(":x"),
        "BASKETBALL_HYDRATION_FAILED",
    ) == "BASKETBALL_HYDRATION_FAILED"
    for error in (RuntimeError("postgres://secret-provider-host"),
                  ValueError("https://private-user:private-pass@example.com"),
                  maintenance.BasketballHydrationError("bad secret"),
                  RuntimeError("NBA_FAILURE secret=password"),
                  RuntimeError("NBA_SECRET_DATABASE_PASSWORD")):
        public_code = maintenance._public_failure_code(error, "BASKETBALL_HYDRATION_FAILED")
        assert "secret" not in public_code and "example.com" not in public_code
        assert public_code in ("BASKETBALL_HYDRATION_FAILED", "NBA_FAILURE")


def test_internal_maintenance_return_redacts_caught_database_exception(monkeypatch):
    """A caught runtime exception must not leak into the HTTP result payload."""
    monkeypatch.setattr(maintenance, "hydrate",
        lambda *_args, **_kwargs: {"sport": "WNBA", "settled_rows": 0})
    def replay_failed(*_args, **_kwargs):
        raise RuntimeError("postgres://secret-db-host:user-token")
    monkeypatch.setattr(maintenance, "run_training_replay", replay_failed)
    result = maintenance.run_basketball_model_maintenance(
        object(), sports=("WNBA",), seasons=(2026,)
    )
    assert result["status"] == "BLOCKED"
    assert result["rows"][0]["code"] == "BASKETBALL_TRAINING_REPLAY_BLOCKED"
    assert "secret-db-host" not in str(result)
    assert result["can_execute"] is False


def test_hydration_transport_error_is_redacted_inside_an_upstream_blocker(monkeypatch):
    """NBA current-season fallback preserves a typed cause, never the secret."""
    monkeypatch.setattr(maintenance, "hydrate",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            ConnectionError("postgres://secret-db-host:key")
        ))
    result = maintenance.run_basketball_model_maintenance(
        object(), sports=("NBA",),
        now=datetime(2026, 11, 6, tzinfo=timezone.utc),
    )
    assert result["status"] == "BLOCKED"
    row = result["rows"][0]
    assert row["code"] == "NBA_CURRENT_SEASON_SETTLED_DATA_MISSING"
    assert row["hydration_blocker"]["upstream_hydration_blocker"]["code"] == (
        "BASKETBALL_HYDRATION_FAILED"
    )
    assert "secret-db-host" not in str(row)
    assert row["can_execute"] is False



# --- Owner decision 2026-11-24: NBA refits do not move the forward candidate ---

def _run_fit_with_registration(monkeypatch, sport, registered, *, read_error=False):
    import basketball_specialist_pipeline as pipeline
    from dataclasses import dataclass

    @dataclass
    class FakeArtifact:
        artifact_checksum: str = "b" * 64
        training_row_count: int = 300
        train_start_date: str = "2024-01-01"
        train_end_date: str = "2025-01-01"
        holdout_row_count: int = 80
        holdout_brier: float = 0.23
        holdout_log_loss: float = 0.65
        holdout_accuracy: float = 0.60

    @dataclass
    class FakeDecision:
        capability_status: str = "CERTIFIED"
        reason_code: str = "OK"

    writes, upserts, reads = {}, [], []
    rows = {}
    # Only the forward-candidate probe counts as a registration read; the
    # post-write read-back selects different fields.
    FREEZE_FIELDS = "capability_status,model_artifact_version"

    class FakeTable:
        def __init__(self, name):
            self.name = name
            self.mode = None
            self.fields = None
        def select(self, fields=None, *_args, **_kwargs):
            self.mode = "select"
            self.fields = fields
            return self
        def eq(self, *_args):
            return self
        def limit(self, *_args):
            return self
        def insert(self, row):
            writes[self.name] = row
            return self
        def upsert(self, row, **_kwargs):
            upserts.append((self.name, row))
            rows[self.name] = dict(row)
            return self
        def execute(self):
            if self.mode == "select" and self.name == "wow_basketball_team_event_certification":
                if self.fields == FREEZE_FIELDS:
                    reads.append(self.name)
                if read_error:
                    raise RuntimeError("registration read denied")
                if self.name in rows:
                    return SimpleNamespace(data=[rows[self.name]])
                return SimpleNamespace(data=[] if registered is None else [registered])
            return SimpleNamespace(data=[])

    class FakeDb:
        def table(self, name):
            return FakeTable(name)

    calibration = SimpleNamespace(
        result=None,
        coefficients=SimpleNamespace(a=0.1, b=0.9),
        metrics=SimpleNamespace(brier=0.24, log_loss=0.65, ece=0.05, calibration_bias=0.01),
    )
    monkeypatch.setattr(pipeline, "load_games", lambda *_args: [object()])
    monkeypatch.setattr(pipeline, "build_pregame_features", lambda *_args: [object()])
    monkeypatch.setattr(pipeline, "train_specialist", lambda *_args, **_kw: FakeArtifact())
    monkeypatch.setattr(pipeline, "disjoint_calibration_and_holdout",
                        lambda *_args: ([object()], [object()]))
    monkeypatch.setattr(pipeline, "_walk_forward_raw",
                        lambda *_args: ([0.4]*240, [0, 1]*120, [i//40 for i in range(240)],
                                        ["2025-01-01T00:00:00+00:00"]*240))
    monkeypatch.setattr(pipeline, "phase_b_platt", lambda *_args: calibration)
    monkeypatch.setattr(pipeline, "evaluate_untouched_calibrated_holdout",
                        lambda *_args: {"holdout_rows": 80, "publication_authorized": False})
    monkeypatch.setattr(pipeline, "certification_decision", lambda *_args, **_kw: FakeDecision())
    monkeypatch.setattr(pipeline, "build_shadow_binary_calibration_artifact",
                        lambda **_kw: ({"certification_status": "SHADOW"}, "c" * 64))
    result = None
    error = None
    try:
        result = pipeline.fit_and_persist(sport, client=FakeDb(), provenance_complete=True)
    except Exception as exc:  # noqa: BLE001 - asserted by caller
        error = exc
    return result, error, writes, upserts, reads


def test_nba_refit_keeps_registered_shadow_candidate_and_stores_inactive_challenger(monkeypatch):
    registered = {"capability_status": "SHADOW",
                  "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z"}
    result, error, writes, upserts, _ = _run_fit_with_registration(monkeypatch, "NBA", registered)
    assert error is None
    assert upserts == []  # the registration pointer is not moved
    model = writes["wow_basketball_team_event_model_artifacts"]
    calibrator = writes["wow_basketball_team_event_calibrators"]
    assert model["active"] is False and model["promoted"] is False
    assert calibrator["active"] is False and calibrator["promoted"] is False
    assert model["model_artifact_version"] != registered["model_artifact_version"]
    assert result["registered_candidate_frozen"] is True
    assert result["registered_candidate_version"] == registered["model_artifact_version"]
    assert result["promotion_attempted"] is False and result["can_execute"] is False


def test_nba_first_registration_still_writes_the_pointer(monkeypatch):
    for registered in (None, {"capability_status": "SHADOW", "model_artifact_version": None}):
        result, error, _w, upserts, _ = _run_fit_with_registration(monkeypatch, "NBA", registered)
        assert error is None
        assert [name for name, _row in upserts] == ["wow_basketball_team_event_certification"]
        assert result["registered_candidate_frozen"] is False
        assert result["registered_candidate_version"] == upserts[0][1]["model_artifact_version"]


def test_nba_non_shadow_registration_is_not_frozen(monkeypatch):
    registered = {"capability_status": "NOT_CERTIFIED",
                  "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261101T000000Z"}
    result, error, _w, upserts, _ = _run_fit_with_registration(monkeypatch, "NBA", registered)
    assert error is None
    assert len(upserts) == 1
    assert result["registered_candidate_frozen"] is False


def test_wnba_refit_behavior_is_unchanged(monkeypatch):
    registered = {"capability_status": "SHADOW",
                  "model_artifact_version": "WNBA_TEAM_EVENT_LOGISTIC_V1_20261124T133416Z"}
    result, error, _w, upserts, reads = _run_fit_with_registration(monkeypatch, "WNBA", registered)
    assert error is None
    assert reads == []  # WNBA does not read or freeze the registration
    assert len(upserts) == 1
    assert result["registered_candidate_frozen"] is False


def test_nba_registration_read_failure_fails_closed_before_any_write(monkeypatch):
    result, error, writes, upserts, _ = _run_fit_with_registration(
        monkeypatch, "NBA", None, read_error=True)
    assert result is None
    assert isinstance(error, RuntimeError)
    assert writes == {} and upserts == []

class _ProviderError(Exception):
    """Minimal stand-in for postgrest.exceptions.APIError."""

    def __init__(self, payload):
        super().__init__("provider rejected the write")
        self.message = payload


def test_blocked_row_carries_provider_error_fields(monkeypatch):
    def fail_replay(*_args, **_kwargs):
        raise _ProviderError(
            {
                "code": "PGRST204",
                "message": "Could not find the 'sport' column in the schema cache",
                "details": "Searched the cached schema for the column.",
                "hint": "Reload the PostgREST schema cache.",
            }
        )

    monkeypatch.setattr(maintenance, "hydrate", lambda *args, **kwargs: {"sport": "NBA"})
    monkeypatch.setattr(maintenance, "run_training_replay", fail_replay)

    result = maintenance.run_basketball_model_maintenance(
        object(), sports=("NBA",), seasons=(2026,)
    )
    row = result["rows"][0]

    assert result["status"] == "BLOCKED"
    assert row["code"] == "BASKETBALL_MODEL_MAINTENANCE_FAILED"
    assert row["error_type"] == "_ProviderError"
    assert row["error_details"] == {
        "code": "PGRST204",
        "message": "Could not find the 'sport' column in the schema cache",
        "details": "Searched the cached schema for the column.",
        "hint": "Reload the PostgREST schema cache.",
    }
    assert row["probability_publishable"] is False
    assert row["can_execute"] is False


def _ci_blocked_projection(payload):
    """Run the workflow's own blocked-row projection against a fake payload."""
    repo_root = Path(__file__).resolve().parents[2]
    workflow = (
        repo_root / ".github" / "workflows" / "wow-v17-basketball-model-maintenance.yml"
    ).read_text(encoding="utf-8")
    marker = workflow.index("blocked_rows = [")
    start = workflow.rindex("\n", 0, marker) + 1
    block = workflow[start:workflow.index("basketball = payload", start)]
    scope = {"json": json, "payload": payload}
    with pytest.raises(RuntimeError) as raised:
        exec(compile(textwrap.dedent(block), "<workflow>", "exec"), scope)
    prefix, _, body = str(raised.value).partition(":")
    assert prefix == "BASKETBALL_MAINTENANCE_BLOCKED"
    return json.loads(body)


def test_ci_blocked_projection_carries_provider_error_fields():
    payload = {
        "status": "BLOCKED",
        "rows": [
            {
                "sport": "NBA",
                "status": "BLOCKED",
                "code": "BASKETBALL_MODEL_MAINTENANCE_FAILED",
                "error_type": "APIError",
                "error_details": {
                    "code": "PGRST204",
                    "message": "schema cache miss",
                    "details": "column not found",
                    "hint": "reload the cache",
                },
            }
        ],
    }

    projected = _ci_blocked_projection(payload)
    row = projected["blocked_rows"][0]

    assert projected["status"] == "BLOCKED"
    assert row["sport"] == "NBA"
    assert row["code"] == "BASKETBALL_MODEL_MAINTENANCE_FAILED"
    assert row["error_type"] == "APIError"
    assert row["error_code"] == "PGRST204"
    assert row["error_message"] == "schema cache miss"
    assert row["error_details"] == "column not found"
    assert row["error_hint"] == "reload the cache"


def test_ci_blocked_projection_tolerates_rows_without_provider_details():
    payload = {
        "status": "BLOCKED",
        "rows": [{"sport": "WNBA", "status": "BLOCKED", "code": "WNBA_CORPUS_EMPTY"}],
    }

    row = _ci_blocked_projection(payload)["blocked_rows"][0]

    assert row["code"] == "WNBA_CORPUS_EMPTY"
    assert row["error_code"] is None
    assert row["error_message"] is None
    assert row["error_details"] is None
    assert row["error_hint"] is None


def test_certification_write_failure_uses_its_own_governed_code(monkeypatch):
    def fail_replay(*_args, **_kwargs):
        raise BasketballCertificationWriteError(
            "BASKETBALL_CERTIFICATION_WRITE_NOT_OBSERVED sport=NBA "
            "expected=v2 observed=v1 capability_status=SHADOW "
            "reason_code=CERTIFICATION_REPLAY_REQUIRED"
        )

    monkeypatch.setattr(maintenance, "hydrate", lambda *args, **kwargs: {"sport": "NBA"})
    monkeypatch.setattr(maintenance, "run_training_replay", fail_replay)

    result = maintenance.run_basketball_model_maintenance(
        object(), sports=("NBA",), seasons=(2026,)
    )
    row = result["rows"][0]

    assert result["status"] == "BLOCKED"
    assert row["code"] == "BASKETBALL_CERTIFICATION_WRITE_NOT_OBSERVED"
    assert row["error_type"] == "BasketballCertificationWriteError"
    assert "observed=v1" in row["error_details"]["message"]
    assert row["promotion_attempted"] is False
    assert row["can_execute"] is False
