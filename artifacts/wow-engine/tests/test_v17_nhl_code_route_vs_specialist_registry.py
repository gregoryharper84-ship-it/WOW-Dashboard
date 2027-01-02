"""NHL OUTRIGHT_WINNER routing: code route exists separately from wow_specialist_registry.

Live wow_specialist_registry has no NHL row. That DB gap is not repaired here
by a production write or by inventing a first-six ownership row. The governed
Python route is the fitted NHL specialist on the multisport team-event bridge.
Publication and execution stay closed.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from v17.multisport_team_event_bridges import BRIDGE_SCORERS, score_nhl_team_event_request
from v17.multisport_team_event_models import MODEL_SCORERS, MODEL_SPECS
from v17.nhl_certified_scoring_adapter import CONTROLLING_SPECIALIST
from v17.nhl_fitted_specialist import score_nhl_fitted_team_event
from v17.team_event_capability_manifest import (
    DECLARED_TEAM_EVENT_SPECIALIST_IDENTITIES,
    NHL_GAME_WIN_PROBABILITY_EXPERT,
    TEAM_EVENT_INPUT_CONTRACTS,
    team_event_capability,
)
from v17.team_event_specialist_ownership import FIRST_SIX_TEAM_EVENT_OWNERS, owner_for


ENGINE_ROOT = Path(__file__).resolve().parents[1]
FIRST_SIX_SQL = ENGINE_ROOT / "migrations" / "20260915_first_six_team_event_ownership.sql"
NFL_SQL = ENGINE_ROOT / "migrations" / "20260901_nfl_event_model_p0.sql"


def test_nhl_python_route_is_the_fitted_specialist_not_a_generic_fallback():
    assert "NHL" in MODEL_SPECS
    assert MODEL_SPECS["NHL"]["specialist"] == "NHL_GAME_WIN_PROBABILITY_EXPERT_V1"
    assert MODEL_SCORERS["NHL"] is score_nhl_fitted_team_event
    assert BRIDGE_SCORERS["NHL"] is score_nhl_team_event_request
    assert CONTROLLING_SPECIALIST == "NHL_GAME_WIN_PROBABILITY_EXPERT_V1"


def test_nhl_capability_manifest_declares_identity_without_certifying():
    assert "NHL" in TEAM_EVENT_INPUT_CONTRACTS
    assert DECLARED_TEAM_EVENT_SPECIALIST_IDENTITIES["NHL"] == NHL_GAME_WIN_PROBABILITY_EXPERT
    capability = team_event_capability("NHL")
    assert capability.can_execute is False
    assert capability.status == "MODEL_UNAVAILABLE"
    assert capability.blocker == "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED"


def test_first_six_ownership_does_not_silently_absorb_nhl():
    assert "NHL" not in FIRST_SIX_TEAM_EVENT_OWNERS
    with pytest.raises(ValueError, match="unsupported first-six team/event sport: NHL"):
        owner_for("NHL")


def test_governed_registry_migrations_do_not_insert_nhl_outright_winner():
    first_six = FIRST_SIX_SQL.read_text(encoding="utf-8")
    nfl = NFL_SQL.read_text(encoding="utf-8")
    assert "('NHL', 'OUTRIGHT_WINNER'" not in first_six
    assert "('NHL', 'OUTRIGHT_WINNER'" not in nfl
    assert "wow.nhl-game-win-probability-expert" not in first_six
    # Registry insertion is a later owner-applied migration. This repair does
    # not write production and does not mint a specialist-registry row.


def test_nhl_route_never_enables_execution():
    from v17 import nhl_fitted_specialist as fitted

    assert fitted.CAN_EXECUTE is False
    assert fitted.PROBABILITY_PUBLISHABLE is False
