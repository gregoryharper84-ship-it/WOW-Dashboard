"""Pure unit tests for the read-only live capability evidence loader."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any

import pytest

import v17.sport_market_capability_evidence_loader as loader
from v17.sport_market_capability_evidence_loader import (
    build_live_capability_matrix,
    load_live_capability_evidence,
)


class _FakeResponse:
    def __init__(self, data: list[dict[str, Any]]) -> None:
        self.data = data


class _FakeQuery:
    def __init__(
        self,
        table: str,
        rows: list[dict[str, Any]],
        error: Exception | None = None,
    ) -> None:
        self._table = table
        self._rows = list(rows)
        self._error = error
        self._gte: tuple[str, str] | None = None
        self._start: int | None = None
        self._end: int | None = None

    def select(self, _columns: str) -> "_FakeQuery":
        return self

    def gte(self, column: str, value: str) -> "_FakeQuery":
        self._gte = (column, value)
        return self

    def range(self, start: int, end: int) -> "_FakeQuery":
        self._start = start
        self._end = end
        return self

    def execute(self) -> _FakeResponse:
        if self._error is not None:
            raise self._error
        rows = self._rows
        if self._gte is not None:
            col, cutoff = self._gte
            rows = [r for r in rows if str(r.get(col) or "") >= cutoff]
        if self._start is not None and self._end is not None:
            rows = rows[self._start : self._end + 1]
        return _FakeResponse(rows)


class _FakeSupabaseClient:
    def __init__(
        self,
        tables: dict[str, list[dict[str, Any]]] | None = None,
        errors: dict[str, Exception] | None = None,
    ) -> None:
        self._tables = tables or {}
        self._errors = errors or {}

    def table(self, name: str) -> _FakeQuery:
        return _FakeQuery(
            table=name,
            rows=self._tables.get(name, []),
            error=self._errors.get(name),
        )


def _cell_map(matrix: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(c["sport"], c["market_category"]): c for c in matrix["cells"]}


def test_empty_database_produces_28_verified_none_cells() -> None:
    db = _FakeSupabaseClient()
    matrix = build_live_capability_matrix(db, now=datetime(2026, 12, 2, tzinfo=timezone.utc))
    assert matrix["cell_count"] == 28
    assert matrix["can_execute"] is False
    assert matrix["dry_run_only"] is True
    assert matrix["static_snapshot_used"] is False
    for cell in matrix["cells"]:
        assert cell["verified"] is True
        assert cell["achieved_milestone"] == "NONE"
        assert cell["probability_publishable"] is False
        assert "MODEL_BUILD_REQUIRED" in cell["blockers"]
        assert "UNVERIFIED" not in cell["blockers"]


def test_table_to_flag_mapping_and_window_filtering() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    recent_ts = "2026-12-01T12:00:00+00:00"
    stale_ts = "2026-09-01T12:00:00+00:00"

    db = _FakeSupabaseClient(
        tables={
            "wow_prop_fitted_model_artifacts": [
                {
                    "sport": "NFL",
                    "provider_identity": "WOW_PROP_FITTED_MODEL_V1",
                    "model_family": "NFL_PROP_ROLLING_FITTED_V1",
                    "calibrator_version": "cal_v1",
                    "certification_id": "cert_1",
                    "active": True,
                    "promoted": True,
                    "probability_publishable": False,
                    "validation_metrics": {},
                },
                {
                    "sport": "NBA",
                    "provider_identity": "WOW_PROP_FITTED_MODEL_V1",
                    "model_family": "NBA_PROP_V1",
                    "active": False,
                    "promoted": False,
                    "probability_publishable": False,
                },
            ],
            "wow_predictions": [
                {
                    "sport": "NFL",
                    "market_family": None,
                    "probability_publishable": False,
                    "calibration_training_n": 100,
                    "created_at": recent_ts,
                },
                {
                    "sport": "NBA",
                    "market_family": None,
                    "probability_publishable": False,
                    "calibration_training_n": 0,
                    "created_at": stale_ts,
                },
            ],
            "wow_basketball_team_event_model_artifacts": [
                {
                    "sport": "NBA",
                    "model_family": "BASKETBALL_TEAM_EVENT_LOGISTIC_V1",
                    "model_artifact_version": "v1",
                    "active": False,
                    "promoted": False,
                }
            ],
            "wow_basketball_team_event_certification": [
                {
                    "sport": "NBA",
                    "capability_status": "SHADOW",
                    "reason_code": "CERTIFICATION_REPLAY_REQUIRED",
                    "model_artifact_version": "v1",
                    "calibrator_version": "c1",
                    "settled_rows": 500,
                }
            ],
            "wow_v17_forward_evidence_registrations": [
                {
                    "registration_id": "reg-nhl",
                    "sport": "NHL",
                    "market_family": "OUTRIGHT_WINNER",
                    "model_family": "NHL_REGULAR_SEASON_LOGISTIC_V1",
                    "model_artifact_version": "nhl_v1",
                }
            ],
            "wow_v17_forward_evidence_captures": [
                {
                    "registration_id": "reg-nhl",
                    "sport": "NHL",
                    "probability_publishable": False,
                    "created_at": recent_ts,
                }
            ],
            "wow_v17_forward_evidence_settlements": [
                {"sport": "NHL", "outcome": "HOME"}
            ],
            "wow_v17_spread_card_receipts": [
                {
                    "sport": "NFL",
                    "market_family": "SPREAD",
                    "controlling_spread_specialist": "NFL_SPREAD_MARGIN_V1",
                    "model_artifact_version": "spread_v1",
                    "probability_publishable": False,
                    "created_at": recent_ts,
                }
            ],
        }
    )

    matrix = build_live_capability_matrix(db, generated_window_days=30, now=now)
    cells = _cell_map(matrix)

    # NFL PLAYER_PROPS: fitted + recent generated, not certified (no replay_passed)
    nfl_props = cells[("NFL", "PLAYER_PROPS")]
    assert nfl_props["achieved_milestone"] == "PROBABILITY_GENERATED"
    assert nfl_props["controlling_specialist"] == "WOW_PROP_FITTED_MODEL_V1"
    assert "CERTIFICATION_REPLAY_REQUIRED" in nfl_props["blockers"]

    # NBA PLAYER_PROPS: fitted, but only stale prediction -> stays FITTED_MODEL_PRESENT
    nba_props = cells[("NBA", "PLAYER_PROPS")]
    assert nba_props["achieved_milestone"] == "FITTED_MODEL_PRESENT"

    # NBA MONEYLINE: SHADOW + CERTIFICATION_REPLAY_REQUIRED -> stays FITTED_MODEL_PRESENT
    nba_ml = cells[("NBA", "MONEYLINE")]
    assert nba_ml["achieved_milestone"] == "FITTED_MODEL_PRESENT"
    assert nba_ml["verified"] is True

    # NHL MONEYLINE: forward registration + recent capture + settlement -> PROBABILITY_GENERATED
    nhl_ml = cells[("NHL", "MONEYLINE")]
    assert nhl_ml["achieved_milestone"] == "PROBABILITY_GENERATED"
    assert nhl_ml["controlling_specialist"] == "NHL_REGULAR_SEASON_LOGISTIC_V1"

    # NFL SPREAD_HANDICAP: spread card receipt -> PROBABILITY_GENERATED
    nfl_spread = cells[("NFL", "SPREAD_HANDICAP")]
    assert nfl_spread["achieved_milestone"] == "PROBABILITY_GENERATED"
    assert nfl_spread["controlling_specialist"] == "NFL_SPREAD_MARGIN_V1"


def test_query_error_marks_only_affected_cells_unverified_with_typed_note() -> None:
    db = _FakeSupabaseClient(
        errors={
            "wow_nfl_event_predictions": RuntimeError("statement_timeout 57014"),
        }
    )
    matrix = build_live_capability_matrix(db, now=datetime(2026, 12, 2, tzinfo=timezone.utc))
    cells = _cell_map(matrix)

    nfl_ml = cells[("NFL", "MONEYLINE")]
    assert nfl_ml["verified"] is False
    assert "UNVERIFIED" in nfl_ml["blockers"]
    assert any(
        note.startswith("QUERY_ERROR:wow_nfl_event_predictions:RuntimeError:")
        for note in nfl_ml["notes"]
    )

    # Unaffected cell stays verified
    nba_ml = cells[("NBA", "MONEYLINE")]
    assert nba_ml["verified"] is True
    assert "UNVERIFIED" not in nba_ml["blockers"]


def test_row_publishable_without_publishable_artifact_is_never_qualified() -> None:
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    recent_ts = "2026-12-01T12:00:00+00:00"
    db = _FakeSupabaseClient(
        tables={
            "wow_nfl_event_fitted_model_artifacts": [
                {
                    "provider_identity": "WOW_NFL_EVENT_FITTED_MODEL_V1",
                    "model_family": "NFL_OUTRIGHT_WIN_LOGREG_V1",
                    "calibrator_id": "cal_1",
                    "certification_id": "cert_1",
                    "active": True,
                    "promoted": True,
                    "probability_publishable": False,
                    "validation_metrics": {"certification_replay_passed": True},
                }
            ],
            "wow_nfl_event_predictions": [
                {
                    "model_probability_publishable": True,
                    "blend_publishable": True,
                    "calibration_training_n": 500,
                    "created_at": recent_ts,
                }
            ],
            "wow_v17_forward_evidence_graded": [
                {
                    "sport": "NFL",
                    "market_family": "OUTRIGHT_WINNER",
                    "probability_publishable": True,
                }
            ],
        }
    )
    matrix = build_live_capability_matrix(db, now=now)
    nfl_ml = _cell_map(matrix)[("NFL", "MONEYLINE")]
    assert nfl_ml["achieved_milestone"] == "CALIBRATED_CERTIFIED"
    assert nfl_ml["probability_publishable"] is False
    assert any("ROW_PUBLISHABLE_WITHOUT_PUBLISHABLE_ARTIFACT" in n for n in nfl_ml["notes"])


def test_multiple_specialists_blocks_progression() -> None:
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    recent_ts = "2026-12-01T12:00:00+00:00"
    db = _FakeSupabaseClient(
        tables={
            "wow_v17_forward_evidence_registrations": [
                {
                    "registration_id": "r1",
                    "sport": "SOCCER",
                    "market_family": "OUTRIGHT_WINNER",
                    "model_family": "SOCCER_1X2_EPL_V1",
                    "model_artifact_version": "v1",
                },
                {
                    "registration_id": "r2",
                    "sport": "SOCCER",
                    "market_family": "OUTRIGHT_WINNER",
                    "model_family": "SOCCER_1X2_LALIGA_V1",
                    "model_artifact_version": "v1",
                },
            ],
            "wow_v17_forward_evidence_captures": [
                {
                    "registration_id": "r1",
                    "sport": "SOCCER",
                    "probability_publishable": False,
                    "created_at": recent_ts,
                }
            ],
        }
    )
    matrix = build_live_capability_matrix(db, now=now)
    soccer_ml = _cell_map(matrix)[("SOCCER", "MONEYLINE")]
    assert soccer_ml["achieved_milestone"] == "FITTED_MODEL_PRESENT"
    assert "MULTIPLE_CONTROLLING_SPECIALISTS_FORBIDDEN" in soccer_ml["blockers"]


def test_cross_market_guard_applies_to_live_loaded_spread_specialist() -> None:
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    recent_ts = "2026-12-01T12:00:00+00:00"
    db = _FakeSupabaseClient(
        tables={
            "wow_v17_spread_card_receipts": [
                {
                    "sport": "NFL",
                    "market_family": "SPREAD",
                    "controlling_spread_specialist": "wow.nfl-game-win-probability-expert",
                    "model_artifact_version": "bad_v1",
                    "probability_publishable": True,
                    "created_at": recent_ts,
                }
            ]
        }
    )
    matrix = build_live_capability_matrix(db, now=now)
    nfl_spread = _cell_map(matrix)[("NFL", "SPREAD_HANDICAP")]
    assert nfl_spread["achieved_milestone"] == "NONE"
    assert nfl_spread["probability_publishable"] is False
    assert "CROSS_MARKET_DERIVATION_FORBIDDEN" in nfl_spread["blockers"]


def test_qualified_publishable_requires_every_single_gate() -> None:
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    recent_ts = "2026-12-01T12:00:00+00:00"
    db = _FakeSupabaseClient(
        tables={
            "wow_team_event_specialist_certifications": [
                {
                    "sport": "NFL",
                    "controlling_specialist": "wow.nfl-game-win-probability-expert",
                    "model_family": "NFL_OUTRIGHT_WIN_LOGREG_V1",
                    "artifact_id": "art_1",
                    "calibration_artifact_id": "cal_1",
                    "independent_verification_status": "PASSED",
                    "certification_status": "CERTIFIED",
                    "probability_publishable": True,
                }
            ],
            "wow_nfl_event_predictions": [
                {
                    "model_probability_publishable": True,
                    "blend_publishable": False,
                    "calibration_training_n": 1000,
                    "created_at": recent_ts,
                }
            ],
            "wow_v17_forward_evidence_graded": [
                {
                    "sport": "NFL",
                    "market_family": "OUTRIGHT_WINNER",
                    "probability_publishable": True,
                }
            ],
        }
    )
    matrix = build_live_capability_matrix(db, now=now)
    nfl_ml = _cell_map(matrix)[("NFL", "MONEYLINE")]
    assert nfl_ml["achieved_milestone"] == "QUALIFIED_PUBLISHABLE"
    assert nfl_ml["probability_publishable"] is True
    assert nfl_ml["blockers"] == ()
    assert nfl_ml["can_execute"] is False


def test_pagination_and_cli_json_output(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    db = _FakeSupabaseClient(
        tables={
            "wow_v17_forward_evidence_settlements": [
                {"sport": "NHL", "outcome": "HOME"},
                {"sport": "NCAAB", "outcome": "AWAY"},
                {"sport": "NCAAF", "outcome": "HOME"},
            ]
        }
    )
    # Force page_size=1 to exercise pagination loop
    evidence = load_live_capability_evidence(db, page_size=1)
    assert evidence[("NHL", "MONEYLINE")].settlement_adapter_ready is True
    assert evidence[("NCAAB", "MONEYLINE")].settlement_adapter_ready is True
    assert evidence[("NCAAF", "MONEYLINE")].settlement_adapter_ready is True

    monkeypatch.setattr(loader, "create_readonly_supabase_client", lambda: db)
    rc = loader.main(["--window-days", "30", "--indent", "0"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["cell_count"] == 28
    assert payload["can_execute"] is False


def _soccer_registration(reg_id: str, league: str | None, model_family: str, market: str = "OUTRIGHT_WINNER") -> dict[str, Any]:
    return {
        "registration_id": reg_id,
        "sport": "SOCCER",
        "league": league,
        "market_family": market,
        "model_family": model_family,
        "model_artifact_version": f"{model_family}_v1",
    }


def test_one_specialist_per_league_is_not_multiple_controlling_specialists() -> None:
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    db = _FakeSupabaseClient(
        tables={
            "wow_v17_forward_evidence_registrations": [
                _soccer_registration("r1", "EPL", "SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL"),
                _soccer_registration("r2", "LALIGA", "SOCCER_1X2_MULTINOMIAL_LOGIT_V1_LALIGA"),
                _soccer_registration("r3", "LIGUE_1", "SOCCER_1X2_MULTINOMIAL_LOGIT_V1_LIGUE_1"),
            ],
        }
    )
    soccer_ml = _cell_map(build_live_capability_matrix(db, now=now))[("SOCCER", "MONEYLINE")]
    assert "MULTIPLE_CONTROLLING_SPECIALISTS_FORBIDDEN" not in soccer_ml["blockers"]
    assert soccer_ml["achieved_milestone"] == "FITTED_MODEL_PRESENT"
    assert soccer_ml["controlling_specialist"] == (
        "PER_LEAGUE[EPL=SOCCER_1X2_MULTINOMIAL_LOGIT_V1_EPL,"
        "LALIGA=SOCCER_1X2_MULTINOMIAL_LOGIT_V1_LALIGA,"
        "LIGUE_1=SOCCER_1X2_MULTINOMIAL_LOGIT_V1_LIGUE_1]"
    )


def test_two_specialists_in_one_league_still_block() -> None:
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    db = _FakeSupabaseClient(
        tables={
            "wow_v17_forward_evidence_registrations": [
                _soccer_registration("r1", "EPL", "SOCCER_1X2_EPL_A"),
                _soccer_registration("r2", "EPL", "SOCCER_1X2_EPL_B"),
                _soccer_registration("r3", "LALIGA", "SOCCER_1X2_LALIGA"),
            ],
        }
    )
    soccer_ml = _cell_map(build_live_capability_matrix(db, now=now))[("SOCCER", "MONEYLINE")]
    assert "MULTIPLE_CONTROLLING_SPECIALISTS_FORBIDDEN" in soccer_ml["blockers"]


def test_unscoped_owner_conflicting_with_league_owner_blocks() -> None:
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    db = _FakeSupabaseClient(
        tables={
            "wow_v17_forward_evidence_registrations": [
                _soccer_registration("r1", None, "SOCCER_1X2_ALL_LEAGUES"),
                _soccer_registration("r2", "EPL", "SOCCER_1X2_EPL"),
            ],
        }
    )
    soccer_ml = _cell_map(build_live_capability_matrix(db, now=now))[("SOCCER", "MONEYLINE")]
    assert "MULTIPLE_CONTROLLING_SPECIALISTS_FORBIDDEN" in soccer_ml["blockers"]


def test_league_scoped_moneyline_owner_on_spread_still_trips_cross_market_guard() -> None:
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    db = _FakeSupabaseClient(
        tables={
            "wow_v17_forward_evidence_registrations": [
                _soccer_registration("r1", "EPL", "nba_game_win_probability_expert_v1", market="SPREAD"),
            ],
        }
    )
    spread = _cell_map(build_live_capability_matrix(db, now=now))[("SOCCER", "SPREAD_HANDICAP")]
    assert "CROSS_MARKET_DERIVATION_FORBIDDEN" in spread["blockers"]
    assert spread["achieved_milestone"] == "NONE"
