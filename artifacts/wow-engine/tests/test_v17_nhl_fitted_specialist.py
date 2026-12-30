"""Fitted NHL specialist: registry provenance, chronological replay, typed holds."""
# Replacement PR #2569 unique tip for Actions enqueue.
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import v17.nhl_fitted_specialist as nhl
from v17.nhl_provenance import SOURCE_PAYLOAD_HASH_SCOPE, provenance_envelope_hash
from team_event_request_runtime import TeamEventRequestRow, _completed_registered

FIXTURE = Path(__file__).parent / "fixtures" / "nhl_fitted_candidate_20261107.json"
NOW = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)
START = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
SEASON = "20262027"


def _candidate_row() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class _Query:
    def __init__(self, db, table_name):
        self.db = db
        self.table_name = table_name
        self.rows = db.tables.setdefault(table_name, [])
        self.filters: list[tuple[str, object]] = []
        self.orders: list[tuple[str, bool]] = []
        self.limit_n: int | None = None
        self.range_: tuple[int, int] | None = None
        self.mode = "select"
        self.payload: list[dict] = []
        self.on_conflict = ""

    def select(self, *args):
        self.mode = "select"
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def order(self, field, desc=False):
        self.orders.append((field, bool(desc)))
        return self

    def limit(self, value):
        self.limit_n = value
        return self

    def range(self, start, end):
        self.range_ = (start, end)
        return self

    def upsert(self, payload, *, on_conflict=None, ignore_duplicates=False):
        del ignore_duplicates
        self.mode = "upsert"
        self.payload = [dict(item) for item in payload]
        self.on_conflict = str(on_conflict or "")
        return self

    def execute(self):
        if self.mode == "upsert":
            keys = tuple(key for key in self.on_conflict.split(",") if key)
            inserted: list[dict] = []
            for payload in self.payload:
                if keys:
                    self.rows[:] = [
                        existing
                        for existing in self.rows
                        if not all(
                            existing.get(key) == payload.get(key) for key in keys
                        )
                    ]
                row = dict(payload)
                self.rows.append(row)
                inserted.append(row)
            return SimpleNamespace(data=inserted)
        rows = [
            row
            for row in self.rows
            if all(str(row.get(key)) == str(value) for key, value in self.filters)
        ]
        for field, desc in reversed(self.orders):
            rows.sort(key=lambda row, field=field: str(row.get(field) or ""), reverse=desc)
        if self.range_:
            rows = rows[self.range_[0] : self.range_[1] + 1]
        if self.limit_n is not None:
            rows = rows[: self.limit_n]
        return SimpleNamespace(data=rows)


class _DB:
    def __init__(self, *, candidates=None, events=None, receipts=None):
        self.tables = {
            nhl.CANDIDATE_TABLE: candidates if candidates is not None else [_candidate_row()],
            nhl.SOURCE_TABLE: events if events is not None else _events(),
            nhl.TIMELINE_RECEIPT_TABLE: receipts if receipts is not None else [],
        }

    def table(self, name):
        return _Query(self, name)


def _event(index: int, home: str, away: str, home_score: int, away_score: int) -> dict:
    start = datetime(2026, 10, 1, tzinfo=timezone.utc) + timedelta(days=index)
    event_id = f"202602{index:04d}"
    outcome = {
        "home_score": home_score,
        "away_score": away_score,
        "positive_outcome": home_score > away_score,
        "game_type": 2,
        "neutral_site": False,
        "game_state": "FINAL",
        "provenance_version": nhl.SOURCE_PROVENANCE_VERSION,
        "source_payload_commitment": hashlib.sha256(
            f"nhl-raw-{index}".encode()
        ).hexdigest(),
        "payload_hash_scope": SOURCE_PAYLOAD_HASH_SCOPE,
    }
    envelope = provenance_envelope_hash(
        official_event_id=event_id,
        season=SEASON,
        event_start_time=start.isoformat(),
        home_team=home,
        away_team=away,
        home_score=home_score,
        away_score=away_score,
        game_type=2,
        game_state="FINAL",
        neutral_site=False,
    )
    return {
        "sport": "NHL",
        "official_event_id": event_id,
        "season": SEASON,
        "event_start_time": start.isoformat(),
        "home_participant": home,
        "away_participant": away,
        "outcome_json": outcome,
        "source_provider": "NHL_PUBLIC_WEB_API",
        "source_uri": f"https://api-web.nhle.com/v1/club-schedule-season/{home}/20262027",
        "source_payload_sha256": envelope,
    }


def _events() -> list[dict]:
    events: list[dict] = []
    for index in range(1, 11):
        if index % 2:
            events.append(_event(index, "BOS", "TOR", 3, 2))
        else:
            events.append(_event(index, "NYR", "MTL", 2, 3))
    return events


def _legacy_event(event: dict) -> dict:
    legacy = dict(event)
    legacy["source_payload_sha256"] = "a" * 64
    legacy["outcome_json"] = {
        "home_score": event["outcome_json"]["home_score"],
        "away_score": event["outcome_json"]["away_score"],
        "positive_outcome": event["outcome_json"]["positive_outcome"],
    }
    return legacy


def _schedule_coverage_for_events(events: list[dict], *, season: str = SEASON) -> dict:
    """Independent schedule coverage matching a synthetic settled-only timeline."""
    return nhl.build_independent_schedule_coverage(
        [
            {
                "official_event_id": str(event["official_event_id"]),
                "event_start_time": event["event_start_time"],
                "game_state": str(event["outcome_json"]["game_state"]),
                "game_type": 2,
            }
            for event in events
        ],
        season=season,
        retrieved_at=NOW.isoformat(),
    )


def _timeline_receipt(
    events: list[dict],
    *,
    home: str = "BOS",
    away: str = "NYR",
    target_start: datetime = START,
    season: str = SEASON,
) -> dict:
    """Test-authority full-season prior receipt for a synthetic timeline."""
    del home, away  # retained for call-site compatibility
    prior_ids: set[str] = set()
    for event in events:
        start = datetime.fromisoformat(str(event["event_start_time"]).replace("Z", "+00:00"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if start >= target_start:
            continue
        prior_ids.add(str(event["official_event_id"]))
    return {
        "provenance_complete": True,
        "season": str(season),
        "settled_prior_event_ids": sorted(prior_ids),
        "verified_at": NOW.isoformat(),
        "source": "TEST_TIMELINE_RECEIPT",
    }


def _reconstruct(events: list[dict], **kwargs):
    params = {
        "official_event_id": "2026029001",
        "event_start_time": START.isoformat(),
        "home_team": "BOS",
        "away_team": "NYR",
        "season": SEASON,
        "source_timeline_receipt": kwargs.get(
            "source_timeline_receipt", _timeline_receipt(events)
        ),
    }
    params.update(kwargs)
    return nhl.reconstruct_nhl_pregame_features(events, **params)


def _request(**evidence_overrides):
    evidence = {
        "official_event_id": "2026029001",
        "settlement_basis": nhl.SETTLEMENT_CONTRACT,
        "goalie_status": "CONFIRMED",
        "goalie_status_observed_at": (NOW - timedelta(minutes=10)).isoformat(),
        "goalie_identity_snapshot_id": "goalie-snapshot-20261119",
        "injury_report": {"home": [], "away": []},
        "rest_travel": {"home_days": 2, "away_days": 3},
        "source_snapshot_id": "nhl-source-snapshot-20261119",
        "source_snapshot_timestamp": (NOW - timedelta(minutes=15)).isoformat(),
        "season": SEASON,
        "neutral_site": False,
    }
    evidence.update(evidence_overrides)
    return SimpleNamespace(
        event_key="NHL:2026029001",
        official_event_id="2026029001",
        event_start_time_utc=START.isoformat(),
        home_team="BOS",
        away_team="NYR",
        sport="NHL",
        league="NHL",
        sport_specific_evidence=evidence,
    )


def _reconstruction(db=None):
    events = (db or _DB()).table(nhl.SOURCE_TABLE).execute().data
    return nhl.reconstruct_nhl_pregame_features(
        events,
        official_event_id="2026029001",
        event_start_time=START.isoformat(),
        home_team="BOS",
        away_team="NYR",
        season=SEASON,
        source_timeline_receipt=_timeline_receipt(events),
    )



@pytest.fixture(autouse=True)
def _install_test_timeline_receipt_provider():
    """Score path must not trust caller evidence; use a synthetic server seam."""
    def _provider(*, season, event_start_time, home_team="", away_team="", session=None, db=None, as_of_utc=None, **_kwargs):
        del session, db, as_of_utc
        return _timeline_receipt(
            _events(),
            home=str(home_team or "BOS"),
            away=str(away_team or "NYR"),
            target_start=event_start_time if isinstance(event_start_time, datetime) else START,
            season=str(season),
        )
    nhl.install_nhl_timeline_receipt_provider(_provider)
    yield
    nhl.reset_nhl_timeline_receipt_provider()


def test_feature_schema_matches_training_pipeline():
    import nhl_candidate_pipeline as pipeline

    assert nhl.FEATURE_NAMES == pipeline.FEATURE_NAMES
    assert nhl.MODEL_FAMILY == pipeline.MODEL_FAMILY
    assert nhl.FEATURE_SCHEMA_VERSION == pipeline.FEATURE_SCHEMA_VERSION
    assert nhl.SOURCE_POLICY_ID == pipeline.SOURCE_ID
    assert nhl.SOURCE_PROVENANCE_VERSION == pipeline.SOURCE_PROVENANCE_VERSION


def test_real_governed_candidate_checksum_is_reproduced():
    row = _candidate_row()
    assert nhl._sha256(row["artifact_payload"]) == row["artifact_checksum"]


def test_registry_loader_accepts_exact_candidate_and_withholds_publication():
    candidate = nhl.load_nhl_fitted_candidate(_DB(), as_of_utc=NOW)
    assert candidate.model_version == "NHL_RS_LOGISTIC_V1-5528ab8891df79fd-372bef19a04a"
    assert candidate.dataset_hash.startswith("5528ab8891df79fd")
    assert candidate.publication_capable is False
    assert candidate.selected_calibrator_method == nhl.IDENTITY_CALIBRATION_METHOD
    assert candidate.has_calibrated_bounds is False


def test_registry_loader_rejects_tampered_artifact():
    row = _candidate_row()
    row["artifact_payload"]["coefficients"][0] = 0.99
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.load_nhl_fitted_candidate(_DB(candidates=[row]), as_of_utc=NOW)
    assert "NHL_FITTED_ARTIFACT_CHECKSUM_MISMATCH" in caught.value.blockers


def test_registry_loader_rejects_promoted_or_wrong_schema_rows():
    promoted = _candidate_row()
    promoted["promoted"] = True
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.load_nhl_fitted_candidate(_DB(candidates=[promoted]), as_of_utc=NOW)
    assert "NHL_FITTED_ARTIFACT_UNAVAILABLE" in caught.value.blockers

    wrong_schema = _candidate_row()
    wrong_schema["feature_schema_version"] = "NHL_DRIFTED_FEATURES_V2"
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.load_nhl_fitted_candidate(_DB(candidates=[wrong_schema]), as_of_utc=NOW)
    assert "NHL_FITTED_ARTIFACT_FEATURE_SCHEMA_MISMATCH" in caught.value.blockers


def _ineligible_registry_row(index: int, created_at: datetime) -> dict:
    row = _candidate_row()
    row["candidate_id"] = f"ineligible-{index:02d}"
    row["created_at"] = created_at.isoformat()
    row["feature_schema_version"] = "NHL_DRIFTED_FEATURES_V2"
    return row


def test_registry_loader_finds_eligible_candidate_older_than_newest_25_rows():
    rows = [
        _ineligible_registry_row(index, NOW - timedelta(minutes=index))
        for index in range(26)
    ]
    eligible = _candidate_row()
    eligible["candidate_id"] = "eligible-older-than-cutoff"
    eligible["created_at"] = (NOW - timedelta(hours=3)).isoformat()
    rows.append(eligible)

    candidate = nhl.load_nhl_fitted_candidate(_DB(candidates=rows), as_of_utc=NOW)

    assert candidate.created_at == datetime.fromisoformat(eligible["created_at"])
    assert candidate.publication_capable is False


def test_registry_loader_keeps_newest_eligible_candidate_ahead_of_older_pages():
    newest = _candidate_row()
    newest["candidate_id"] = "eligible-newest"
    newest["created_at"] = (NOW - timedelta(minutes=1)).isoformat()
    older = _candidate_row()
    older["candidate_id"] = "eligible-older"
    older["created_at"] = (NOW - timedelta(hours=4)).isoformat()
    rows = [newest, older]
    rows.extend(
        _ineligible_registry_row(index, NOW - timedelta(minutes=index + 2))
        for index in range(30)
    )

    candidate = nhl.load_nhl_fitted_candidate(_DB(candidates=rows), as_of_utc=NOW)

    assert candidate.created_at == datetime.fromisoformat(newest["created_at"])


def test_registry_loader_skips_duplicate_candidate_ids_across_pages():
    rows = [
        _ineligible_registry_row(index, NOW - timedelta(minutes=index))
        for index in range(25)
    ]
    duplicate = dict(rows[-1])
    eligible = _candidate_row()
    eligible["candidate_id"] = "eligible-after-duplicate-page"
    eligible["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    rows.extend([duplicate, eligible])

    candidate = nhl.load_nhl_fitted_candidate(_DB(candidates=rows), as_of_utc=NOW)

    assert candidate.created_at == datetime.fromisoformat(eligible["created_at"])


def test_registry_loader_continues_past_future_rows_on_later_pages():
    rows = []
    for index in range(25):
        row = _candidate_row()
        row["candidate_id"] = f"future-{index:02d}"
        row["created_at"] = (NOW + timedelta(hours=1, minutes=index)).isoformat()
        rows.append(row)
    eligible = _candidate_row()
    eligible["candidate_id"] = "eligible-after-future-page"
    eligible["created_at"] = (NOW - timedelta(minutes=10)).isoformat()
    rows.append(eligible)

    candidate = nhl.load_nhl_fitted_candidate(_DB(candidates=rows), as_of_utc=NOW)

    assert candidate.created_at == datetime.fromisoformat(eligible["created_at"])


def test_registry_loader_fails_closed_when_a_full_page_does_not_advance():
    class _StalledQuery(_Query):
        def range(self, start, end):
            del start, end
            self.range_ = (0, nhl.NHL_FITTED_REGISTRY_PAGE_SIZE - 1)
            return self

    class _StalledDB(_DB):
        def table(self, name):
            query = _StalledQuery(self, name)
            return query

    rows = [
        _ineligible_registry_row(index, NOW - timedelta(minutes=index))
        for index in range(nhl.NHL_FITTED_REGISTRY_PAGE_SIZE)
    ]
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.load_nhl_fitted_candidate(_StalledDB(candidates=rows), as_of_utc=NOW)
    assert caught.value.blockers == ("NHL_FITTED_REGISTRY_PAGE_STALLED",)
    assert caught.value.detail["rows_examined"] == nhl.NHL_FITTED_REGISTRY_PAGE_SIZE


def test_registry_loader_skips_malformed_newest_candidate_and_falls_back():
    malformed = _candidate_row()
    malformed["training_rows"] = "3676"
    malformed["created_at"] = "2026-11-18T00:00:00+00:00"
    valid = _candidate_row()
    valid["created_at"] = "2026-11-17T00:00:00+00:00"

    candidate = nhl.load_nhl_fitted_candidate(
        _DB(candidates=[malformed, valid]), as_of_utc=NOW
    )

    assert candidate.model_version == "NHL_RS_LOGISTIC_V1-5528ab8891df79fd-372bef19a04a"


def test_identity_calibrator_scores_deterministically_and_withholds_bounds():
    candidate = nhl.load_nhl_fitted_candidate(_DB(), as_of_utc=NOW)
    reconstruction = _reconstruction()
    evidence = {
        "source_snapshot_id": "nhl-source-snapshot-20261119",
        "source_snapshot_timestamp": (NOW - timedelta(minutes=15)).isoformat(),
    }
    first = nhl.score_nhl_fitted_candidate(
        candidate, reconstruction, event_key="NHL:2026029001", evidence=evidence
    )
    second = nhl.score_nhl_fitted_candidate(
        candidate, reconstruction, event_key="NHL:2026029001", evidence=evidence
    )
    assert first["raw_home_probability"] == second["raw_home_probability"]
    assert 0.0 < first["calibrated_probability"] < 1.0
    assert first["selected_participant"] in {"BOS", "NYR"}
    assert first["calibrated_lower_bound"] is None
    assert first["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert "NHL_CALIBRATED_LOWER_BOUND_UNAVAILABLE" in first["blockers"]
    assert first["probability_publishable"] is False
    assert first["rank_eligible"] is False
    assert first["can_execute"] is False
    assert first["model_version"] == candidate.model_version
    assert first["feature_reconstruction"]["timeline_hash"] == reconstruction.timeline_hash
    assert first["candidate_id"] == candidate.candidate_id
    assert first["prediction_id"] == first["event_prediction_id"]
    assert first["outcome_space"] == nhl.FULL_GAME_SETTLEMENT
    assert first["source_snapshot_id"] == evidence["source_snapshot_id"]
    assert first["source_snapshot_timestamp"] == evidence["source_snapshot_timestamp"]


def test_empirical_calibrator_bounds_contain_the_selected_probability():
    candidate = nhl.load_nhl_fitted_candidate(_DB(), as_of_utc=NOW)
    calibrator = {
        "method": nhl.EMPIRICAL_CALIBRATION_METHOD,
        "training_n": 1226,
        "selection_version": "FORWARD_CALIBRATION_SELECTION_V2",
        "bins": [
            {
                "raw_mean": value,
                "calibrated_probability": min(max(value, 0.02), 0.98),
                "wilson_lower": max(0.001, value - 0.05),
                "wilson_upper": min(0.999, value + 0.05),
            }
            for value in (0.05, 0.25, 0.45, 0.65, 0.85, 0.95)
        ],
    }
    empirical = replace(candidate, calibrator=calibrator)
    package = nhl.score_nhl_fitted_candidate(
        empirical, _reconstruction(), event_key="NHL:2026029001", evidence={}
    )
    assert package["calibrated_lower_bound"] is not None
    assert package["calibrated_upper_bound"] is not None
    # Generic calibrated_* stay home-oriented; selected_* track the winner side.
    assert package["calibrated_probability"] == package["calibrated_home_probability"]
    assert package["calibrated_lower_bound"] == package["calibrated_home_lower_bound"]
    assert package["calibrated_upper_bound"] == package["calibrated_home_upper_bound"]
    assert (
        package["selected_calibrated_lower_bound"]
        <= package["selected_calibrated_probability"]
        <= package["selected_calibrated_upper_bound"]
    )
    assert package["blockers"] == []
    assert package["code"] == "SPORTING_PROBABILITY_SCORED_CANDIDATE"
    assert package["probability_publishable"] is False
    assert package["can_execute"] is False


def test_generic_calibrated_fields_remain_home_oriented_for_away_selection():
    candidate = nhl.load_nhl_fitted_candidate(_DB(), as_of_utc=NOW)
    calibrator = {
        "method": nhl.EMPIRICAL_CALIBRATION_METHOD,
        "training_n": 1226,
        "selection_version": "FORWARD_CALIBRATION_SELECTION_V2",
        "bins": [
            {
                "raw_mean": 0.20,
                "calibrated_probability": 0.20,
                "wilson_lower": 0.10,
                "wilson_upper": 0.30,
            }
        ],
    }
    # Force a low home lower-bound so the selected participant is away.
    empirical = replace(candidate, calibrator=calibrator)
    package = nhl.score_nhl_fitted_candidate(
        empirical, _reconstruction(), event_key="NHL:2026029001", evidence={}
    )
    assert package["selected_participant"] == "NYR"
    assert package["calibrated_probability"] == package["calibrated_home_probability"]
    assert package["selected_calibrated_probability"] == package["calibrated_away_probability"]
    outcome = _completed_registered(
        TeamEventRequestRow(
            research_run_id="run",
            objective_lane="OUTRIGHT_WIN_PROBABILITY",
            sport="NHL",
            league="NHL",
            event_key="NHL:2026029001",
            event_state="PREGAME",
            event_date="2026-11-19",
            timezone="America/Chicago",
            price_required_for_objective=False,
            home_team="BOS",
            away_team="NYR",
        ),
        package,
    )
    assert outcome["terminal_status"] == "COMPLETED"
    assert outcome["calibrated_probability"] == package["calibrated_away_probability"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda receipt: None,
        lambda receipt: {**receipt, "provenance_complete": False},
        lambda receipt: {**receipt, "season": "20252026"},
        lambda receipt: {k: v for k, v in receipt.items() if k != "settled_prior_event_ids"},
        lambda receipt: {**receipt, "settled_prior_event_ids": "not-a-list"},
        lambda receipt: {
            **receipt,
            "settled_prior_event_ids": list(receipt["settled_prior_event_ids"]) + ["2026029999"],
        },
        lambda receipt: {
            **receipt,
            "settled_prior_event_ids": list(receipt["settled_prior_event_ids"])[:-1],
        },
    ],
)
def test_missing_or_mismatched_timeline_receipt_holds_incomplete(mutate):
    events = _events()
    baseline = _timeline_receipt(events)
    receipt = mutate(baseline)
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.reconstruct_nhl_pregame_features(
            events,
            official_event_id="2026029001",
            event_start_time=START.isoformat(),
            home_team="BOS",
            away_team="NYR",
            season=SEASON,
            **({"source_timeline_receipt": receipt} if receipt is not None else {}),
        )
    assert "NHL_SOURCE_TIMELINE_INCOMPLETE" in caught.value.blockers


def test_build_official_season_timeline_receipt_uses_default_session_and_filters_by_start(monkeypatch):
    from types import SimpleNamespace

    captured: dict[str, object] = {}

    def _fake_fetch(start_years, *, teams=None, session=None, strict=False):
        captured["session"] = session
        captured["teams"] = teams
        captured["strict"] = strict
        return [
            SimpleNamespace(
                game_id="2026020001",
                event_start_time=(START - timedelta(days=2)).isoformat(),
                game_type=2,
                home_team="BOS",
                away_team="TOR",
            ),
            SimpleNamespace(
                game_id="2026020002",
                event_start_time=START.isoformat(),
                game_type=2,
                home_team="NYR",
                away_team="MTL",
            ),
            SimpleNamespace(
                game_id="2026020003",
                event_start_time=(START + timedelta(days=1)).isoformat(),
                game_type=2,
                home_team="BOS",
                away_team="NYR",
            ),
        ]

    monkeypatch.setattr("nhl_candidate_pipeline.fetch_historical_games", _fake_fetch)
    receipt = nhl.build_official_season_timeline_receipt(
        season=int(SEASON),
        event_start_time=START,
    )
    assert captured["session"] is None  # default session path (kwargs omitted)
    assert captured["teams"] is None  # full season
    assert captured["strict"] is True
    assert receipt["settled_prior_event_ids"] == ["2026020001"]
    assert receipt["provenance_complete"] is True

    def _boom(*_args, **_kwargs):
        from nhl_candidate_pipeline import NHLCandidateError
        raise NHLCandidateError("NHL_SOURCE_TRANSPORT_FAILED", "boom")

    monkeypatch.setattr("nhl_candidate_pipeline.fetch_historical_games", _boom)
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.build_official_season_timeline_receipt(season=int(SEASON), event_start_time=START)
    assert "NHL_SOURCE_TIMELINE_INCOMPLETE" in caught.value.blockers


def test_score_current_ignores_caller_supplied_timeline_receipt(monkeypatch):
    # Poisoned caller evidence must not authorize an incomplete stored timeline.
    poisoned = {
        "provenance_complete": True,
        "season": SEASON,
        "settled_prior_event_ids": [],
    }
    request = _request(source_timeline_receipt=poisoned)
    package = nhl.score_current_nhl_event(request, db=_DB(), now_utc=NOW)
    assert package["can_execute"] is False
    assert "NHL_SOURCE_TIMELINE_INCOMPLETE" not in package.get("blockers", [])
    assert package.get("timeline_receipt_verified_at") == NOW.isoformat()


@pytest.mark.parametrize(
    "timestamp",
    [None, "not-a-timestamp", (NOW + timedelta(hours=1)).isoformat(), START.isoformat()],
)
def test_score_current_requires_valid_caller_source_snapshot_timestamp(timestamp):
    overrides = {"source_snapshot_timestamp": timestamp}
    if timestamp is None:
        overrides = {"source_snapshot_timestamp": ""}
    request = _request(**overrides)
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.score_current_nhl_event(request, db=_DB(), now_utc=NOW)
    assert "NHL_SOURCE_SNAPSHOT_TIMESTAMP_MISSING" in caught.value.blockers


def test_resolve_timeline_receipt_uses_persisted_full_season_receipt(monkeypatch):
    nhl.reset_nhl_timeline_receipt_provider()
    events = _events()
    stored = nhl.build_reingest_timeline_receipt(
        events,
        season=SEASON,
        ingest_code_sha="b" * 40,
        schedule_coverage=_schedule_coverage_for_events(events),
    )
    db = _DB(events=events, receipts=[])
    nhl.persist_nhl_season_timeline_receipt(db, stored)

    fetch_calls: list[object] = []

    def _boom(*_args, **_kwargs):
        fetch_calls.append(True)
        raise AssertionError("score path must not fetch club schedules")

    monkeypatch.setattr("nhl_candidate_pipeline.fetch_historical_games", _boom)
    receipt = nhl.resolve_nhl_timeline_receipt(
        season=int(SEASON),
        event_start_time=START,
        db=db,
    )
    assert fetch_calls == []
    assert receipt["provenance_complete"] is True
    assert receipt["settled_prior_event_ids"] == _timeline_receipt(events)["settled_prior_event_ids"]


def test_resolve_timeline_receipt_fail_closed_without_persisted_receipt(monkeypatch):
    nhl.reset_nhl_timeline_receipt_provider()
    fetch_calls: list[object] = []

    def _boom(*_args, **_kwargs):
        fetch_calls.append(True)
        raise AssertionError("score path must not fetch club schedules")

    monkeypatch.setattr("nhl_candidate_pipeline.fetch_historical_games", _boom)
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.resolve_nhl_timeline_receipt(
            season=int(SEASON),
            event_start_time=START,
            db=_DB(receipts=[]),
        )
    assert "NHL_SOURCE_TIMELINE_INCOMPLETE" in caught.value.blockers
    assert caught.value.detail["reason"] == "SOURCE_TIMELINE_RECEIPT_MISSING"
    assert fetch_calls == []


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda row: {**row, "provenance_complete": False}, "SOURCE_TIMELINE_RECEIPT_INCOMPLETE"),
        (lambda row: {**row, "season_scope": "PARTIAL"}, "SOURCE_TIMELINE_RECEIPT_PARTIAL_SCOPE"),
        (lambda row: {**row, "season": "20992000"}, "SOURCE_TIMELINE_SEASON_MISMATCH"),
        (lambda row: {**row, "settled_events": {"bad": True}}, "SOURCE_TIMELINE_RECEIPT_INVALID"),
        (lambda row: {**row, "schedule_digest": ""}, "SOURCE_TIMELINE_SCHEDULE_DIGEST_MISSING"),
        (lambda row: {**row, "scheduled_events": None}, "SOURCE_TIMELINE_SCHEDULE_COVERAGE_INVALID"),
        (
            lambda row: {
                **row,
                "verified_at": (NOW - timedelta(hours=25)).isoformat(),
            },
            "SOURCE_TIMELINE_RECEIPT_STALE",
        ),
        (lambda row: {**row, "verified_at": "not-a-timestamp"}, "SOURCE_TIMELINE_RECEIPT_STALE"),
        (
            lambda row: {
                **row,
                "verified_at": (NOW + timedelta(hours=1)).isoformat(),
            },
            "SOURCE_TIMELINE_RECEIPT_STALE",
        ),
    ],
)
def test_timeline_receipt_for_target_fail_closed_guards(mutate, reason):
    events = _events()
    stored = nhl.build_reingest_timeline_receipt(
        events,
        season=SEASON,
        ingest_code_sha="c" * 40,
        schedule_coverage=_schedule_coverage_for_events(events),
    )
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.timeline_receipt_for_target(
            mutate(stored),
            event_start_time=START,
            season=SEASON,
            as_of_utc=NOW,
        )
    assert "NHL_SOURCE_TIMELINE_INCOMPLETE" in caught.value.blockers
    assert caught.value.detail["reason"] == reason


@pytest.mark.parametrize(
    "mutate",
    [
        lambda row: {**row, "provenance_complete": False},
        lambda row: {**row, "season": ""},
        lambda row: {**row, "settled_events": None},
    ],
)
def test_persist_nhl_season_timeline_receipt_fail_closed(mutate):
    events = _events()
    stored = nhl.build_reingest_timeline_receipt(
        events,
        season=SEASON,
        ingest_code_sha="d" * 40,
        schedule_coverage=_schedule_coverage_for_events(events),
    )
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.persist_nhl_season_timeline_receipt(_DB(receipts=[]), mutate(stored))
    assert "NHL_SOURCE_TIMELINE_INCOMPLETE" in caught.value.blockers


def test_feature_reconstruction_requires_minimum_prior_games():
    events = [_event(1, "BOS", "TOR", 3, 2), _event(2, "NYR", "MTL", 2, 3)]
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.reconstruct_nhl_pregame_features(
            events,
            official_event_id="2026029001",
            event_start_time=START.isoformat(),
            home_team="BOS",
            away_team="NYR",
            season=SEASON,
            source_timeline_receipt=_timeline_receipt(events),
        )
    assert "NHL_PRIOR_GAMES_INSUFFICIENT" in caught.value.blockers


def test_feature_reconstruction_rejects_already_settled_target():
    events = _events() + [_event(15, "BOS", "NYR", 4, 1)]
    target = events[-1]["official_event_id"]
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.reconstruct_nhl_pregame_features(
            events,
            official_event_id=target,
            event_start_time=START.isoformat(),
            home_team="BOS",
            away_team="NYR",
            season=SEASON,
            source_timeline_receipt=_timeline_receipt(events),
        )
    assert "NHL_EVENT_ALREADY_SETTLED" in caught.value.blockers


def test_feature_reconstruction_rejects_conflicting_duplicate_identity():
    events = _events()
    duplicate = dict(events[0])
    duplicate["outcome_json"] = {
        **events[0]["outcome_json"],
        "home_score": 1,
        "away_score": 5,
        "positive_outcome": False,
    }
    duplicate["source_payload_sha256"] = provenance_envelope_hash(
        official_event_id=duplicate["official_event_id"],
        season=SEASON,
        event_start_time=duplicate["event_start_time"],
        home_team=duplicate["home_participant"],
        away_team=duplicate["away_participant"],
        home_score=1,
        away_score=5,
        game_type=2,
        game_state="FINAL",
        neutral_site=False,
    )
    events.append(duplicate)
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.reconstruct_nhl_pregame_features(
            events,
            official_event_id="2026029001",
            event_start_time=START.isoformat(),
            home_team="BOS",
            away_team="NYR",
            season=SEASON,
            source_timeline_receipt=_timeline_receipt(events),
        )
    assert "NHL_SOURCE_EVENT_IDENTITY_CONFLICT" in caught.value.blockers


def test_legacy_source_rows_without_provenance_cannot_be_replayed():
    events = _events()
    events[0]["outcome_json"].pop("provenance_version")
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.reconstruct_nhl_pregame_features(
            events,
            official_event_id="2026029001",
            event_start_time=START.isoformat(),
            home_team="BOS",
            away_team="NYR",
            season=SEASON,
            source_timeline_receipt=_timeline_receipt(events),
        )
    assert "NHL_SOURCE_PROVENANCE_UNVERIFIED" in caught.value.blockers


def test_replay_prefers_a_v2_sibling_over_a_legacy_duplicate():
    events = _events()
    legacy = dict(events[0])
    legacy["source_payload_sha256"] = hashlib.sha256(b"legacy-sibling").hexdigest()
    legacy["outcome_json"] = {
        "home_score": events[0]["outcome_json"]["home_score"],
        "away_score": events[0]["outcome_json"]["away_score"],
        "positive_outcome": events[0]["outcome_json"]["positive_outcome"],
    }
    events.append(legacy)
    reconstruction = nhl.reconstruct_nhl_pregame_features(
        events,
        official_event_id="2026029001",
        event_start_time=START.isoformat(),
        home_team="BOS",
        away_team="NYR",
        season=SEASON,
        source_timeline_receipt=_timeline_receipt(events),
    )
    assert reconstruction.home_prior_games == 5
    assert reconstruction.away_prior_games == 5


def test_v2_row_supersedes_a_legacy_sibling_for_the_same_event():
    events = _events()
    events.append(_legacy_event(events[0]))
    reconstruction = _reconstruct(events)
    assert reconstruction.prior_event_count == 10


def test_legacy_only_event_remains_fail_closed():
    events = _events()
    events[0] = _legacy_event(events[0])
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        _reconstruct(events)
    assert "NHL_SOURCE_PROVENANCE_UNVERIFIED" in caught.value.blockers


def test_replay_rejects_a_tampered_event_envelope():
    events = _events()
    events[0]["outcome_json"]["home_score"] += 1
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.reconstruct_nhl_pregame_features(
            events,
            official_event_id="2026029001",
            event_start_time=START.isoformat(),
            home_team="BOS",
            away_team="NYR",
            season=SEASON,
            source_timeline_receipt=_timeline_receipt(events),
        )
    assert "NHL_SOURCE_PAYLOAD_HASH_MISMATCH" in caught.value.blockers


def test_replay_rejects_a_tampered_event_identity():
    events = _events()
    events[0]["home_participant"] = "SEA"
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        _reconstruct(events)
    assert "NHL_SOURCE_PAYLOAD_HASH_MISMATCH" in caught.value.blockers


def test_reconstruction_requires_explicit_neutral_site_boolean():
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.reconstruct_nhl_pregame_features(
            _events(),
            official_event_id="2026029001",
            event_start_time=START.isoformat(),
            home_team="BOS",
            away_team="NYR",
            season=SEASON,
            source_timeline_receipt=_timeline_receipt(_events()),
            neutral_site="unknown",
        )
    assert "NHL_NEUTRAL_SITE_UNVERIFIED" in caught.value.blockers


def test_current_event_requires_confirmed_fresh_goalie_evidence():
    request = _request(goalie_status="EXPECTED")
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.score_current_nhl_event(request, db=_DB(), now_utc=NOW)
    assert "NHL_STARTING_GOALIE_NOT_CONFIRMED" in caught.value.blockers

    stale = _request(goalie_status_observed_at=(NOW - timedelta(hours=3)).isoformat())
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.score_current_nhl_event(stale, db=_DB(), now_utc=NOW)
    assert "NHL_GOALIE_STATUS_STALE" in caught.value.blockers


def test_current_event_holds_when_registry_provider_is_absent(monkeypatch):
    monkeypatch.setattr(nhl, "_REGISTRY_DB_PROVIDER", None)
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.score_current_nhl_event(_request(), now_utc=NOW)
    assert caught.value.code == "MODEL_UNAVAILABLE"
    assert "NHL_FITTED_REGISTRY_UNAVAILABLE" in caught.value.blockers


def test_current_event_scores_from_registry_and_ignores_caller_calibration():
    caller_artifact = {
        "artifact_type": "BINARY_PLATT_CALIBRATOR",
        "sport": "NHL",
        "platt_a": 9.0,
        "platt_b": 9.0,
        "model_family": "CALLER_SUPPLIED",
    }
    request = _request(calibration_artifact=caller_artifact, neutral_site=False)
    package = nhl.score_current_nhl_event(request, db=_DB(), now_utc=NOW)
    assert package["model_version"] == "NHL_RS_LOGISTIC_V1-5528ab8891df79fd-372bef19a04a"
    assert package["calibration_method"] == nhl.IDENTITY_CALIBRATION_METHOD
    assert package["official_event_id"] == "2026029001"
    assert package["fitted_registry_scoring"] is True
    assert package["probability_publishable"] is False
    assert package["can_execute"] is False
    assert package["feature_reconstruction"]["home_prior_games"] == 5
    assert package["feature_reconstruction"]["away_prior_games"] == 5


def test_batch_boundary_admits_candidate_receipt_without_publication():
    candidate = nhl.load_nhl_fitted_candidate(_DB(), as_of_utc=NOW)
    calibrator = {
        "method": nhl.EMPIRICAL_CALIBRATION_METHOD,
        "training_n": 1226,
        "bins": [
            {
                "raw_mean": value,
                "calibrated_probability": min(max(value, 0.02), 0.98),
                "wilson_lower": max(0.001, value - 0.05),
                "wilson_upper": min(0.999, value + 0.05),
            }
            for value in (0.05, 0.25, 0.45, 0.65, 0.85, 0.95)
        ],
    }
    package = nhl.score_nhl_fitted_candidate(
        replace(candidate, calibrator=calibrator),
        _reconstruction(),
        event_key="NHL:2026029001",
        evidence={},
    )
    row = TeamEventRequestRow(
        research_run_id="nhl-fitted-boundary",
        objective_lane="OUTRIGHT_WIN_PROBABILITY",
        sport="NHL",
        league="NHL",
        event_key="NHL:2026029001",
        event_state="PREGAME",
        event_date="2026-11-20",
        timezone="America/Chicago",
        price_required_for_objective=False,
        event_start_time_utc=START.isoformat(),
        home_team="BOS",
        away_team="NYR",
        settlement_basis=nhl.SETTLEMENT_CONTRACT,
    )
    outcome = _completed_registered(row, package)
    assert outcome["terminal_status"] == "COMPLETED"
    assert outcome["selected_team"] in {"BOS", "NYR"}
    assert outcome["probability_publishable"] is False
    assert outcome["objective_rank_eligible"] is False
    assert outcome["can_execute"] is False


def test_batch_boundary_resolves_full_club_names_to_the_selected_side():
    candidate = nhl.load_nhl_fitted_candidate(_DB(), as_of_utc=NOW)
    calibrator = {
        "method": nhl.EMPIRICAL_CALIBRATION_METHOD,
        "training_n": 1226,
        "bins": [
            {
                "raw_mean": value,
                "calibrated_probability": min(max(value, 0.02), 0.98),
                "wilson_lower": max(0.001, value - 0.05),
                "wilson_upper": min(0.999, value + 0.05),
            }
            for value in (0.05, 0.25, 0.45, 0.65, 0.85, 0.95)
        ],
    }
    package = nhl.score_nhl_fitted_candidate(
        replace(candidate, calibrator=calibrator),
        _reconstruction(),
        event_key="NHL:2026029001",
        evidence={},
    )
    row = TeamEventRequestRow(
        research_run_id="nhl-fitted-alias",
        objective_lane="OUTRIGHT_WIN_PROBABILITY",
        sport="NHL",
        league="NHL",
        event_key="NHL:2026029001",
        event_state="PREGAME",
        event_date="2026-11-20",
        timezone="America/Chicago",
        price_required_for_objective=False,
        event_start_time_utc=START.isoformat(),
        home_team="Boston Bruins",
        away_team="New York Rangers",
        settlement_basis=nhl.SETTLEMENT_CONTRACT,
    )
    outcome = _completed_registered(row, package)
    assert outcome["terminal_status"] == "COMPLETED"
    assert outcome["selected_team"] == package["selected_participant"]
    assert outcome["can_execute"] is False

    package["selected_participant"] = "Montreal Canadiens"
    held = _completed_registered(row, package)
    assert held["terminal_status"] == "HELD"
    assert "TEAM_EVENT_SELECTED_PARTICIPANT_IDENTITY_INVALID" in held["blockers"]


def test_games_after_target_start_never_leak_into_features():
    baseline = _reconstruct(_events())
    future = _event(60, "BOS", "NYR", 9, 0)  # starts after START
    leaked = _reconstruct(_events() + [future])
    assert dict(leaked.features) == dict(baseline.features)
    assert leaked.prior_event_count == baseline.prior_event_count
    assert leaked.timeline_hash == baseline.timeline_hash


def test_request_regulation_settlement_mismatches_full_game_evidence():
    request = _request()
    request.settlement_basis = "REGULATION_3_WAY"
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.score_current_nhl_event(request, db=_DB(), now_utc=NOW)
    assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
    assert "NHL_SETTLEMENT_BASIS_MISMATCH" in caught.value.blockers


def test_current_event_rejects_mismatched_or_malformed_season_evidence():
    for bad_season in ("20252026", "not-a-season", "²", "٢٠٢٥٢٠٢٦", 20252026, True):
        with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
            nhl.score_current_nhl_event(
                _request(season=bad_season), db=_DB(), now_utc=NOW
            )
        assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
        assert "NHL_SEASON_IDENTITY_INVALID" in caught.value.blockers


@pytest.mark.parametrize("bad_season", ["20252026", "not-a-season", "²", "٢٠٢٥٢٠٢٦"])
def test_reconstruction_rejects_mismatched_or_malformed_season_evidence(bad_season):
    events = _DB().table(nhl.SOURCE_TABLE).execute().data
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.reconstruct_nhl_pregame_features(
            events,
            official_event_id="2026029001",
            event_start_time=START.isoformat(),
            home_team="BOS",
            away_team="NYR",
            season=bad_season,
            source_timeline_receipt=_timeline_receipt(events),
        )
    assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
    assert "NHL_SEASON_IDENTITY_INVALID" in caught.value.blockers


def test_bridge_preserves_fitted_specialist_typed_blockers(monkeypatch):
    from fastapi import HTTPException

    import v17.multisport_team_event_bridges as bridges
    import v17.team_event_request_runtime as host_routing

    monkeypatch.setattr(
        host_routing,
        "resolve_host_route",
        lambda *_args: SimpleNamespace(
            requester_host_identity="test-requester-host",
            controlling_engine_identity="V17_TEAM_EVENT_BRIDGE",
            candidate_family="NHL",
        ),
    )

    def _blocked(_req):
        raise nhl.NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT", ["NHL_PRIOR_GAMES_INSUFFICIENT"]
        )

    monkeypatch.setitem(bridges.MODEL_SCORERS, "NHL", _blocked)
    monkeypatch.setattr(bridges, "_route_contract", lambda _req: SimpleNamespace())
    monkeypatch.setattr(
        bridges.base_runtime, "_run_mandatory_scout_research", lambda _req: {}
    )
    request = SimpleNamespace(
        sport="NHL",
        league="NHL",
        event_key="NHL:2026029001",
        requester_host_identity="test-requester-host",
        candidate_family="NHL",
    )
    with pytest.raises(HTTPException) as caught:
        bridges._score_one("NHL", request, event_api=None)
    assert caught.value.status_code == 422
    assert caught.value.detail["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert "NHL_PRIOR_GAMES_INSUFFICIENT" in caught.value.detail["blockers"]
    assert caught.value.detail["can_execute"] is False


def test_fitted_http_failure_maps_model_unavailable_to_bridge_409(monkeypatch):
    """Align NHL fitted MODEL_UNAVAILABLE with shared bridge 409 semantics."""
    from fastapi import HTTPException

    import v17.team_event_request_runtime as host_routing

    monkeypatch.setattr(
        host_routing,
        "resolve_host_route",
        lambda *_args: SimpleNamespace(
            requester_host_identity="test-requester-host",
            controlling_engine_identity="V17_TEAM_EVENT_BRIDGE",
            candidate_family="NHL",
        ),
    )
    request = SimpleNamespace(
        sport="NHL",
        league="NHL",
        event_key="NHL:2026029001",
        requester_host_identity="test-requester-host",
        candidate_family="NHL",
    )
    failure = nhl._fitted_http_failure(
        request,
        nhl.NHLFittedSpecialistError(
            "MODEL_UNAVAILABLE", ["NHL_FITTED_REGISTRY_UNAVAILABLE"]
        ),
    )
    assert isinstance(failure, HTTPException)
    assert failure.status_code == 409
    assert failure.detail["code"] == "MODEL_UNAVAILABLE"
    assert "NHL_FITTED_REGISTRY_UNAVAILABLE" in failure.detail["blockers"]


def test_score_one_preserves_fitted_http_goalie_stale_hold(monkeypatch):
    """Production MODEL_SCORERS['NHL'] emits HTTPException; keep 422 + blockers.

    Regression for the wrapper path that previously collapsed typed NHL holds
    into MODEL_SCORER_FAILED.
    """
    from fastapi import HTTPException

    import v17.multisport_team_event_bridges as bridges
    import v17.team_event_request_runtime as host_routing

    monkeypatch.setattr(
        host_routing,
        "resolve_host_route",
        lambda *_args: SimpleNamespace(
            requester_host_identity="test-requester-host",
            controlling_engine_identity="V17_TEAM_EVENT_BRIDGE",
            candidate_family="NHL",
        ),
    )
    monkeypatch.setattr(bridges, "_route_contract", lambda _req: SimpleNamespace())
    monkeypatch.setattr(
        bridges.base_runtime, "_run_mandatory_scout_research", lambda _req: {}
    )

    def _blocked(_req, **_kwargs):
        raise nhl.NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT", ["NHL_GOALIE_STATUS_STALE"]
        )

    monkeypatch.setattr(nhl, "score_current_nhl_event", _blocked)
    # Keep the production scorer entry so HTTPException is raised into _score_one.
    monkeypatch.setitem(
        bridges.MODEL_SCORERS, "NHL", nhl.score_nhl_fitted_team_event
    )
    request = SimpleNamespace(
        sport="NHL",
        league="NHL",
        event_key="NHL:2026029001",
        requester_host_identity="test-requester-host",
        candidate_family="NHL",
    )
    with pytest.raises(HTTPException) as caught:
        bridges._score_one("NHL", request, event_api=None)
    assert caught.value.status_code == 422
    assert caught.value.detail["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert "NHL_GOALIE_STATUS_STALE" in caught.value.detail["blockers"]
    assert caught.value.detail["can_execute"] is False


@pytest.mark.usefixtures("clean_team_event_registry")
def test_registered_nhl_scorer_translates_native_typed_failure(monkeypatch):
    from fastapi import HTTPException

    import v17.team_event_bridge_runtime as bridge_runtime
    import v17.team_event_request_runtime as host_routing

    monkeypatch.setattr(
        host_routing,
        "resolve_host_route",
        lambda *_args: SimpleNamespace(
            requester_host_identity="test-requester-host",
            controlling_engine_identity="V17_TEAM_EVENT_BRIDGE",
            candidate_family="NHL",
        ),
    )

    def _blocked(_req, **_kwargs):
        raise nhl.NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT", ["NHL_GOALIE_STATUS_STALE"]
        )

    monkeypatch.setattr(nhl, "score_current_nhl_event", _blocked)
    bridge_runtime.register_team_event_bridge(
        "NHL",
        adapter_name="TEST_NHL_ADAPTER",
        controlling_specialist="TEST_NHL_SPECIALIST",
        scorer=nhl.score_nhl_fitted_team_event,
        required_inputs=("official_event_id",),
    )
    request = _request()
    request.requester_host_identity = "test-requester-host"
    request.candidate_family = "NHL"
    with pytest.raises(HTTPException) as caught:
        bridge_runtime.score_registered_team_event_request(
            request, event_api=object()
        )
    assert caught.value.status_code == 422
    assert caught.value.detail["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert "NHL_GOALIE_STATUS_STALE" in caught.value.detail["blockers"]
    assert caught.value.detail["model_invoked"] is True
    assert caught.value.detail["can_execute"] is False


def test_nhl_bridge_registration_uses_the_fitted_server_scorer():
    from v17.multisport_team_event_bridges import (
        BRIDGE_SCORERS,
        MODEL_SCORERS,
        SPORT_MODEL_INPUTS,
        score_nhl_team_event_request,
    )
    from v17.nhl_fitted_specialist import score_nhl_fitted_team_event

    # The bridge entry point must be the governed request wrapper so NHL keeps
    # route contract, Scout/Research barrier, terminal reduction and official
    # publication guarding. The fitted specialist is the raw model scorer.
    assert BRIDGE_SCORERS["NHL"] is score_nhl_team_event_request
    assert MODEL_SCORERS["NHL"] is score_nhl_fitted_team_event
    assert "calibration_artifact" not in SPORT_MODEL_INPUTS["NHL"]
    assert "goalie_identity_snapshot_id" in SPORT_MODEL_INPUTS["NHL"]


def test_fitted_registry_bridge_output_keeps_identity_hold_and_requires_provenance(
    monkeypatch,
):
    from fastapi import HTTPException

    import v17.team_event_bridge_runtime as bridge_runtime
    import v17.team_event_request_runtime as host_routing

    request = _request()
    request.requester_host_identity = "test-requester-host"
    request.candidate_family = "NHL"
    monkeypatch.setattr(
        host_routing,
        "resolve_host_route",
        lambda *_args: SimpleNamespace(
            requester_host_identity="test-requester-host",
            controlling_engine_identity="V17_TEAM_EVENT_BRIDGE",
            candidate_family="NHL",
        ),
    )
    hold = {
        "fitted_registry_scoring": True,
        "candidate_id": "06a765ad-845f-4a57-986e-62a8d9adfaed",
        "prediction_id": "NHL:NHL_RS_LOGISTIC_V1:2026029001",
        "immutable_model_timestamp": NOW.isoformat(),
        "calibration_method": nhl.IDENTITY_CALIBRATION_METHOD,
        "calibration_version": "FORWARD_CALIBRATION_SELECTION_V2",
        "source_snapshot_id": "nhl-source-snapshot-20261119",
        "source_snapshot_timestamp": (NOW - timedelta(minutes=15)).isoformat(),
        "outcome_space": nhl.FULL_GAME_SETTLEMENT,
        "calibrated_probability": 0.55,
        "calibrated_lower_bound": None,
        "calibrated_upper_bound": None,
        "blockers": ["NHL_CALIBRATED_LOWER_BOUND_UNAVAILABLE"],
        "rank_eligible": True,
        "probability_publishable": True,
        "can_execute": False,
    }
    validated_hold = bridge_runtime._validate_standard_bridge_output(request, hold)
    assert validated_hold["rank_eligible"] is False
    assert validated_hold["probability_publishable"] is False
    assert validated_hold["can_execute"] is False
    assert "NHL_CALIBRATED_LOWER_BOUND_UNAVAILABLE" in validated_hold["blockers"]

    passed = {
        **hold,
        "model_version": "NHL_RS_LOGISTIC_V1-test",
        "calibration_method": nhl.EMPIRICAL_CALIBRATION_METHOD,
        "calibrated_lower_bound": 0.50,
        "calibrated_upper_bound": 0.60,
        "blockers": [],
        "rank_eligible": True,
        "probability_publishable": True,
    }
    validated_pass = bridge_runtime._validate_standard_bridge_output(request, passed)
    assert validated_pass["rank_eligible"] is True
    assert validated_pass["probability_publishable"] is True
    assert validated_pass["can_execute"] is False

    unmarked = {
        **hold,
        "calibration_method": nhl.EMPIRICAL_CALIBRATION_METHOD,
        "blockers": [],
    }
    with pytest.raises(HTTPException) as unmarked_caught:
        bridge_runtime._validate_standard_bridge_output(request, unmarked)
    assert unmarked_caught.value.status_code == 409
    assert unmarked_caught.value.detail["code"] == "MODEL_OUTPUT_INVALID"

    for bypass_attempt in (
        # Hold blocker and null bounds, but a non-identity calibrator.
        {**hold, "calibration_method": nhl.EMPIRICAL_CALIBRATION_METHOD},
        # Identity calibrator and null bounds, but no hold blocker.
        {**hold, "blockers": []},
    ):
        with pytest.raises(HTTPException) as bypass_caught:
            bridge_runtime._validate_standard_bridge_output(request, bypass_attempt)
        assert bypass_caught.value.status_code == 409
        assert bypass_caught.value.detail["code"] == "MODEL_OUTPUT_INVALID"

    broken = dict(hold)
    broken.pop("candidate_id")
    broken.pop("prediction_id")
    with pytest.raises(HTTPException) as caught:
        bridge_runtime._validate_standard_bridge_output(request, broken)
    assert caught.value.status_code == 409
    assert caught.value.detail["code"] == "MODEL_OUTPUT_INVALID"
    assert (
        "CANDIDATE_ID_REQUIRED" in caught.value.detail["blockers"]
        or "PREDICTION_ID_OR_CANDIDATE_ID_REQUIRED" in caught.value.detail["blockers"]
    )


def test_registered_nhl_path_applies_reducer_and_publication_guard(monkeypatch):
    import v17.multisport_team_event_bridges as bridges

    called: dict[str, object] = {}

    def _reduce(_req, package):
        called["reduce"] = dict(package)
        return {
            "status": "HOLD",
            "terminal_label": "MODEL_QUALIFIED_HOLD",
            "terminal_ceiling": "MODEL_QUALIFIED_HOLD",
            "probability_publishable": False,
            "rank_eligible": False,
            "global_terminal_reducer": bridges.GLOBAL_TERMINAL_REDUCER,
            "blockers": ["TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED"],
            "can_execute": False,
        }

    def _publication(result):
        called["publication"] = dict(result)
        return {
            "official_publication_allowed": False,
            "blockers": ["OFFICIAL_PUBLICATION_NOT_CERTIFIED"],
        }

    monkeypatch.setitem(
        bridges.MODEL_SCORERS,
        "NHL",
        lambda _req: {
            "fitted_registry_scoring": True,
            "selected_participant": "BOS",
            "raw_probability": 0.55,
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
            "code": "MODEL_INPUTS_INSUFFICIENT",
            "blockers": ["NHL_CALIBRATED_LOWER_BOUND_UNAVAILABLE"],
        },
    )
    monkeypatch.setattr(
        bridges,
        "_route_contract",
        lambda _req: SimpleNamespace(
            requester_host_identity="test-requester-host",
            candidate_family="NHL",
        ),
    )
    monkeypatch.setattr(
        bridges.base_runtime,
        "_run_mandatory_scout_research",
        lambda _req: {"status": "PASS"},
    )
    monkeypatch.setattr(bridges, "reduce_multisport_team_event", _reduce)
    monkeypatch.setattr(
        bridges, "evaluate_team_event_official_publication", _publication
    )

    request = SimpleNamespace(
        sport="NHL",
        league="NHL",
        event_key="NHL:2026029001",
        requester_host_identity="test-requester-host",
        candidate_family="NHL",
    )
    result = bridges._score_one("NHL", request, event_api=None)

    # A raw fitted package may never reach the caller without the shared
    # terminal reducer and official-publication guard being applied.
    assert "reduce" in called and "publication" in called
    assert result["llp_governance"]["status"] == "HOLD"
    assert result["official_publication_guard"]["official_publication_allowed"] is False
    assert result["probability_publishable"] is False
    assert result["rank_eligible"] is False
    assert result["can_execute"] is False
    assert "NHL_CALIBRATED_LOWER_BOUND_UNAVAILABLE" in result["blockers"]
    assert "OFFICIAL_PUBLICATION_NOT_CERTIFIED" in result["blockers"]
    # Specialist model-failure code must survive governance / publication HOLD.
    assert result["code"] == "MODEL_INPUTS_INSUFFICIENT"


def test_registered_nhl_path_preserves_pass_then_denies_official_publication(monkeypatch):
    import v17.multisport_team_event_bridges as bridges

    def _reduce(_req, package):
        return {
            "status": "PASS",
            "terminal_label": bridges.FINAL_APPROVED,
            "terminal_ceiling": bridges.FINAL_APPROVED,
            "probability_publishable": True,
            "rank_eligible": True,
            "global_terminal_reducer": bridges.GLOBAL_TERMINAL_REDUCER,
            "blockers": [],
            "can_execute": False,
        }

    monkeypatch.setitem(
        bridges.MODEL_SCORERS,
        "NHL",
        lambda _req: {
            "fitted_registry_scoring": True,
            "selected_participant": "BOS",
            "raw_probability": 0.55,
            "calibrated_probability": 0.55,
            "calibrated_lower_bound": 0.40,
            "calibrated_upper_bound": 0.70,
            "probability_publishable": True,
            "rank_eligible": True,
            "can_execute": False,
            "code": "GOVERNED_PROBABILITY_PUBLISHED",
            "blockers": [],
        },
    )
    monkeypatch.setattr(
        bridges,
        "_route_contract",
        lambda _req: SimpleNamespace(
            requester_host_identity="test-requester-host",
            candidate_family="NHL",
        ),
    )
    monkeypatch.setattr(
        bridges.base_runtime,
        "_run_mandatory_scout_research",
        lambda _req: {"status": "PASS"},
    )
    monkeypatch.setattr(bridges, "reduce_multisport_team_event", _reduce)
    monkeypatch.setattr(
        bridges,
        "evaluate_team_event_official_publication",
        lambda _result: {
            "official_publication_allowed": False,
            "blockers": ["OFFICIAL_PUBLICATION_NOT_CERTIFIED"],
        },
    )

    result = bridges._score_one(
        "NHL",
        SimpleNamespace(
            sport="NHL",
            league="NHL",
            event_key="NHL:2026029001",
            requester_host_identity="test-requester-host",
            candidate_family="NHL",
        ),
        event_api=None,
    )
    assert result["probability_publishable"] is False
    assert result["rank_eligible"] is False
    assert result["terminal_label"] == "MODEL_QUALIFIED_HOLD"
    assert result["terminal_ceiling"] == "MODEL_QUALIFIED_HOLD"
    assert result["code"] == "LLP_EVENT_GOVERNANCE_NOT_PROVEN"
    assert "OFFICIAL_PUBLICATION_NOT_CERTIFIED" in result["blockers"]
    assert result["can_execute"] is False


def test_unversioned_calibrator_is_rejected_during_candidate_selection():
    malformed = _candidate_row()
    calibrator = dict(malformed["calibrator_payload"])
    calibrator.pop("selection_version", None)
    malformed["calibrator_payload"] = calibrator
    valid = _candidate_row()
    valid["created_at"] = "2026-11-17T00:00:00+00:00"
    malformed["created_at"] = "2026-11-18T00:00:00+00:00"

    candidate = nhl.load_nhl_fitted_candidate(
        _DB(candidates=[malformed, valid]), as_of_utc=NOW
    )
    # Both fixtures share model_version; created_at proves the older valid row won.
    assert candidate.created_at == datetime.fromisoformat(valid["created_at"])


@pytest.mark.parametrize("bad_feature_names", [1, True, {"bad": "data"}, "one-string", None])
def test_untrusted_fitted_feature_name_shape_is_typed_invalid(bad_feature_names):
    # Malformed artifacts must not escape candidate selection with Python TypeError.
    malformed = _candidate_row()
    malformed["artifact_payload"]["feature_names"] = bad_feature_names
    malformed["artifact_checksum"] = nhl._sha256(malformed["artifact_payload"])
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl._verify_candidate(malformed)
    assert "NHL_FITTED_ARTIFACT_FEATURE_ORDER_MISMATCH" in caught.value.blockers


def test_registry_loader_recovers_from_noniterable_newest_feature_names():
    newest = _candidate_row()
    newest["artifact_payload"]["feature_names"] = 1
    newest["artifact_checksum"] = nhl._sha256(newest["artifact_payload"])
    newest["created_at"] = "2026-11-18T00:00:00+00:00"
    prior = _candidate_row()
    prior["created_at"] = "2026-11-17T00:00:00+00:00"

    selected = nhl.load_nhl_fitted_candidate(
        _DB(candidates=[newest, prior]), as_of_utc=NOW
    )
    assert selected.created_at == datetime.fromisoformat(prior["created_at"])
    assert selected.publication_capable is False


@pytest.mark.parametrize(
    ("point", "lower", "upper", "raw_mean"),
    [
        (0.5, 0.8, 0.2, 0.5),
        (0.5, 0.1, 0.4, 0.5),
        (0.5, 0.6, 0.9, 0.5),
        (0.5, 0.2, 0.8, -0.1),
        (0.5, 0.2, 0.8, 1.1),
    ],
)
def test_fitted_candidate_rejects_inverted_empirical_wilson_interval(
    point, lower, upper, raw_mean
):
    row = _candidate_row()
    calibrator = dict(row["calibrator_payload"])
    calibrator["method"] = nhl.EMPIRICAL_CALIBRATION_METHOD
    calibrator["bins"] = [{
        "calibrated_probability": point,
        "wilson_lower": lower, "wilson_upper": upper,
        "raw_mean": raw_mean,
    }]
    row["calibrator_payload"] = calibrator
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl._verify_candidate(row)
    assert "NHL_FITTED_CALIBRATOR_BINS_INVALID" in caught.value.blockers


def test_fitted_candidate_recovers_to_older_artifact_after_invalid_bounds():
    invalid = _candidate_row()
    cal = dict(invalid["calibrator_payload"])
    cal["method"] = nhl.EMPIRICAL_CALIBRATION_METHOD
    cal["bins"] = [{
        "calibrated_probability": 0.5, "wilson_lower": 0.8,
        "wilson_upper": 0.2, "raw_mean": 0.5,
    }]
    invalid["calibrator_payload"] = cal
    invalid["created_at"] = "2026-11-18T00:00:00+00:00"
    valid = _candidate_row()
    valid["created_at"] = "2026-11-17T00:00:00+00:00"
    selected = nhl.load_nhl_fitted_candidate(
        _DB(candidates=[invalid, valid]), as_of_utc=NOW
    )
    assert selected.created_at == datetime.fromisoformat(valid["created_at"])
    assert selected.publication_capable is False


@pytest.mark.parametrize(
    ("metric", "bad"),
    [
        ("calibrated_brier", None),
        ("calibrated_log_loss", -0.01),
        ("raw_brier", "not-numeric"),
        ("raw_log_loss", float("nan")),
        ("ece", 1.01),
    ],
)
def test_fitted_candidate_requires_quantified_validation_metrics(metric, bad):
    candidate = _candidate_row()
    metrics = dict(candidate["validation_metrics"])
    metrics[metric] = bad
    candidate["validation_metrics"] = metrics
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl._verify_candidate(candidate)
    assert "NHL_FITTED_VALIDATION_METRICS_INVALID" in caught.value.blockers


def test_overflowing_validation_metric_is_typed_invalid_not_python_abort():
    # Oversized ints raise OverflowError on float(); must stay on the typed path.
    candidate = _candidate_row()
    metrics = dict(candidate["validation_metrics"])
    metrics["calibrated_brier"] = 10**400
    candidate["validation_metrics"] = metrics
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl._verify_candidate(candidate)
    assert "NHL_FITTED_VALIDATION_METRICS_INVALID" in caught.value.blockers


def test_registry_loader_recovers_after_overflowing_newest_metric():
    newest = _candidate_row()
    metrics = dict(newest["validation_metrics"])
    metrics["calibrated_brier"] = 10**400
    newest["validation_metrics"] = metrics
    newest["created_at"] = "2026-11-18T00:00:00+00:00"
    prior = _candidate_row()
    prior["created_at"] = "2026-11-17T00:00:00+00:00"
    selected = nhl.load_nhl_fitted_candidate(
        _DB(candidates=[newest, prior]), as_of_utc=NOW
    )
    assert selected.created_at == datetime.fromisoformat(prior["created_at"])
    assert selected.publication_capable is False
    assert selected.research_screen_pass is True


# --- rest_travel is server-derived from the official timeline (#1952) -------

_CALLER_BLOCKERS_WITHOUT_EVIDENCE = {
    "NHL_GOALIE_IDENTITY_UNVERIFIED",
    "NHL_GOALIE_STATUS_STALE",
    "NHL_INJURY_REPORT_UNAVAILABLE",
    "NHL_SETTLEMENT_BASIS_UNVERIFIED",
    "NHL_SOURCE_SNAPSHOT_MISSING",
    "NHL_STARTING_GOALIE_NOT_CONFIRMED",
}


def test_rest_travel_is_not_a_caller_input_hold():
    """Daily discovery rows carry no caller rest mapping; rest is server-owned."""
    request = _request()
    request.sport_specific_evidence = {"official_event_id": "2026029001"}
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.score_current_nhl_event(request, db=_DB(), now_utc=NOW)
    assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
    assert set(caught.value.blockers) == _CALLER_BLOCKERS_WITHOUT_EVIDENCE
    assert "NHL_REST_TRAVEL_UNAVAILABLE" not in caught.value.blockers


def test_missing_caller_rest_travel_scores_with_server_derived_rest():
    package = nhl.score_current_nhl_event(
        _request(rest_travel=None), db=_DB(), now_utc=NOW
    )
    rest = package["evidence_consumed"]["rest_travel"]
    reconstruction = _reconstruction()
    assert rest["derivation"] == nhl.SERVER_REST_TRAVEL_DERIVATION
    assert rest["source_policy_id"] == nhl.SOURCE_POLICY_ID
    assert rest["timeline_hash"] == reconstruction.timeline_hash
    assert rest["home_rest_days"] == round(reconstruction.home_rest_days, 6)
    assert rest["away_rest_days"] == round(reconstruction.away_rest_days, 6)
    assert rest["home_back_to_back"] is bool(reconstruction.features["home_back_to_back"])
    assert rest["away_back_to_back"] is bool(reconstruction.features["away_back_to_back"])
    assert rest["travel"] == "NOT_MODELED"
    assert rest["caller_value_consumed"] is False
    assert rest["can_execute"] is False
    assert package["probability_publishable"] is False
    assert package["can_execute"] is False


def test_caller_rest_travel_cannot_override_or_change_probability():
    bogus = {"home_days": 99, "away_days": 0, "travel": "TRANSATLANTIC"}
    with_caller = nhl.score_current_nhl_event(
        _request(rest_travel=bogus), db=_DB(), now_utc=NOW
    )
    without_caller = nhl.score_current_nhl_event(
        _request(rest_travel=None), db=_DB(), now_utc=NOW
    )
    assert with_caller["evidence_consumed"]["rest_travel"] == (
        without_caller["evidence_consumed"]["rest_travel"]
    )
    assert "home_days" not in with_caller["evidence_consumed"]["rest_travel"]
    assert with_caller["raw_home_probability"] == without_caller["raw_home_probability"]


def test_server_rest_travel_fails_closed_without_timeline_rest(monkeypatch):
    original = nhl.reconstruct_nhl_pregame_features

    def _no_rest(*args, **kwargs):
        return replace(original(*args, **kwargs), home_rest_days=None)

    monkeypatch.setattr(nhl, "reconstruct_nhl_pregame_features", _no_rest)
    with pytest.raises(nhl.NHLFittedSpecialistError) as caught:
        nhl.score_current_nhl_event(_request(), db=_DB(), now_utc=NOW)
    assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
    assert caught.value.blockers == ("NHL_REST_TRAVEL_UNAVAILABLE",) or list(
        caught.value.blockers
    ) == ["NHL_REST_TRAVEL_UNAVAILABLE"]


def test_reconstruction_exposes_rest_days_consistent_with_features():
    reconstruction = _reconstruction()
    capped = min(reconstruction.home_rest_days, 14.0) - min(reconstruction.away_rest_days, 14.0)
    assert reconstruction.features["rest_days_delta"] == capped
    assert reconstruction.features["home_back_to_back"] == (
        1.0 if reconstruction.home_rest_days <= 1.5 else 0.0
    )
