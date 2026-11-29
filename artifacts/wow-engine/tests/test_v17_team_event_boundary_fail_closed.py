"""Fail-closed contract at the governed team-event batch boundary.

These checks are plumbing, not probability behavior: a package that is already
numerically unusable must not be promoted to COMPLETED, publishable or
rank-eligible, and a point/ranking value must never stand in for a calibrated
lower bound (ENGINE_ALIGNMENT_CONTRACT: probability_domain_strict,
point_estimate_is_not_lower_bound).
"""
import math
import re
from pathlib import Path

import pytest

from team_event_request_runtime import (
    TeamEventRequestRow,
    _completed,
    _completed_nfl,
    _completed_registered,
)

EVENT = {"home_team": "HOME", "away_team": "AWAY"}


def _row(sport="MLB", lane="OUTRIGHT_WIN_PROBABILITY", home="HOME", away="AWAY"):
    return TeamEventRequestRow(
        research_run_id="boundary-contract-test",
        objective_lane=lane,
        sport=sport,
        league=sport,
        event_key=f"{sport}:EVT-1",
        event_state="PREGAME",
        event_date="2026-11-05",
        timezone="America/Chicago",
        price_required_for_objective=False,
        event_start_time_utc="2026-11-06T00:00:00Z",
        home_team=home,
        away_team=away,
    )


def _mlb_package(**overrides):
    package = {
        "calibrated_home_probability": 0.62,
        "calibrated_away_probability": 0.38,
        "calibrated_home_lower_bound": 0.55,
        "calibrated_away_lower_bound": 0.31,
        "calibrated_home_upper_bound": 0.69,
        "calibrated_away_upper_bound": 0.45,
        "probability_publishable": True,
        "rank_eligible": True,
        "can_execute": False,
    }
    package.update(overrides)
    return package


def _registered_package(**overrides):
    package = {
        "calibrated_probability": 0.61,
        "calibrated_lower_bound": 0.54,
        "calibrated_upper_bound": 0.68,
        "selected_participant": "HOME",
        "probability_publishable": True,
        "rank_eligible": True,
        "can_execute": False,
    }
    package.update(overrides)
    return package


def _nfl_package(**overrides):
    package = {
        "code": "GOVERNED_PROBABILITY_PUBLISHED",
        "terminal_label": "FINAL_APPROVED",
        "selected_participant": "HOME",
        "calibrated_selection_probability": 0.61,
        "rank_calibrated_lower_bound": 0.55,
        "calibrated_home_upper_bound": 0.69,
        "calibrated_away_upper_bound": 0.45,
        "probability_publishable": True,
        "can_execute": False,
    }
    package.update(overrides)
    return package


def test_team_event_selection_contract_codes_are_registered():
    # Registry policy: a typed code is documented in the change that introduces
    # it. Scope is deliberately the LLP team-event selected-side contract only;
    # NFL-specific participant codes are owned by that lane and are not absorbed
    # into this check.
    root = Path(__file__).resolve().parents[1]
    source = (root / "team_event_request_runtime.py").read_text()
    registry = (root / "docs/failure_codes.md").read_text()
    codes = set(re.findall(r'"(TEAM_EVENT_SELECTED_[A-Z_]+)"', source))
    # The NFL lane's participant check is the same contract on a sport-specific
    # code, so it is covered here without absorbing unrelated NFL_* families.
    codes |= set(re.findall(r'"(NFL_SELECTED_PARTICIPANT_[A-Z_]+)"', source))
    # Governed-package blockers live in the same module; GOVERNED_PROBABILITY_
    # COMPLETE is a decision label, so the shared prefix is enumerated rather
    # than wildcarded.
    codes |= set(re.findall(
        r'"(GOVERNED_PROBABILITY_(?:FIELDS_INVALID|BOUNDS_INCONSISTENT))"', source
    ))
    codes |= set(re.findall(r'"(NFL_GOVERNED_[A-Z_]+)"', source))
    codes |= set(re.findall(
        r'"(TEAM_EVENT_(?:ROW_SCORER_FAILURE|IDENTITY_INCOMPLETE|CONSTRUCTION_FAULT))"', source
    ))
    codes |= set(re.findall(
        r'"(NFL_(?:ROW_SCORER_FAILURE|SCOUT_EVENT_IDENTITY_INCOMPLETE))"', source
    ))
    codes |= {"ROW_SCORER_FAILURE"} if '"ROW_SCORER_FAILURE"' in source else set()
    assert codes, "expected the selection contract to emit typed codes"
    undocumented = sorted(code for code in codes if f"`{code}`" not in registry)
    assert not undocumented, undocumented


def test_valid_packages_still_complete_with_execution_disabled():
    mlb = _completed(_row(), EVENT, _mlb_package())
    registered = _completed_registered(_row("NHL"), _registered_package())
    nfl = _completed_nfl(_row("NFL"), _nfl_package())

    for outcome in (mlb, registered, nfl):
        assert outcome["terminal_status"] == "COMPLETED"
        assert outcome["probability_publishable"] is True
        assert outcome["objective_rank_eligible"] is True
        assert outcome["can_execute"] is False


def test_closed_unit_interval_endpoints_are_output_invalid():
    for endpoint in (0.0, 1.0):
        held = _completed(
            _row(), EVENT, _mlb_package(calibrated_home_probability=endpoint)
        )
        assert held["terminal_status"] == "HELD"
        assert held["code"] == "MODEL_OUTPUT_INVALID"
        assert "GOVERNED_PROBABILITY_FIELDS_INVALID" in held["blockers"]
        assert held["probability_publishable"] is False
        assert held["rank_eligible"] is False
        assert held["can_execute"] is False


def test_inconsistent_bounds_are_output_invalid():
    # A lower bound above its own point estimate is not a usable package.
    held = _completed(
        _row(), EVENT, _mlb_package(calibrated_home_lower_bound=0.70)
    )
    assert held["terminal_status"] == "HELD"
    assert held["code"] == "MODEL_OUTPUT_INVALID"
    assert "GOVERNED_PROBABILITY_BOUNDS_INCONSISTENT" in held["blockers"]
    assert held["probability_publishable"] is False
    assert held["rank_eligible"] is False

    registered = _completed_registered(
        _row("NHL"), _registered_package(calibrated_upper_bound=0.50)
    )
    assert registered["terminal_status"] == "HELD"
    assert "GOVERNED_PROBABILITY_BOUNDS_INCONSISTENT" in registered["blockers"]


def test_nfl_point_estimate_is_not_accepted_as_calibrated_lower_bound():
    package = _nfl_package()
    del package["rank_calibrated_lower_bound"]
    package["ranked_probability"] = 0.55

    held = _completed_nfl(_row("NFL"), package)
    assert held["terminal_status"] == "HELD"
    assert held["code"] == "MODEL_OUTPUT_INVALID"
    assert "NFL_GOVERNED_PROBABILITY_FIELDS_INVALID" in held["blockers"]
    assert held["probability_publishable"] is False
    assert held["rank_eligible"] is False
    assert held["can_execute"] is False


def test_nfl_explicit_selection_lower_bound_is_accepted():
    package = _nfl_package()
    del package["rank_calibrated_lower_bound"]
    package["calibrated_selection_lower_bound"] = 0.55

    outcome = _completed_nfl(_row("NFL"), package)
    assert outcome["terminal_status"] == "COMPLETED"
    assert outcome["calibrated_lower_bound"] == 0.55
    assert outcome["can_execute"] is False


PROBABILITY_FIELDS = (
    "calibrated_home_probability",
    "calibrated_away_probability",
    "calibrated_home_lower_bound",
    "calibrated_away_lower_bound",
    "calibrated_home_upper_bound",
    "calibrated_away_upper_bound",
)


@pytest.mark.parametrize("field", PROBABILITY_FIELDS)
@pytest.mark.parametrize(
    "invalid",
    [math.nan, math.inf, -math.inf, True, False, "0.5", None, -0.01, 1.01],
)
def test_non_numeric_non_finite_and_out_of_domain_values_are_held(field, invalid):
    held = _completed(_row(), EVENT, _mlb_package(**{field: invalid}))
    assert held["terminal_status"] == "HELD", field
    assert held["code"] == "MODEL_OUTPUT_INVALID", field
    assert held["probability_publishable"] is False
    assert held["rank_eligible"] is False
    assert held.get("objective_rank_eligible", False) is False
    assert held["can_execute"] is False


def test_registered_away_selection_publishes_the_away_side_pair():
    # Generic calibrated_* is home-oriented; an away selection must use the
    # away pair, matching the SQL/TS governed-selection lookups.
    package = _registered_package(
        selected_participant="AWAY",
        calibrated_away_probability=0.41,
        calibrated_away_lower_bound=0.34,
        calibrated_away_upper_bound=0.48,
    )
    outcome = _completed_registered(_row("NHL"), package)
    assert outcome["terminal_status"] == "COMPLETED"
    assert outcome["selected_team"] == "AWAY"
    assert outcome["calibrated_probability"] == 0.41
    assert outcome["calibrated_lower_bound"] == 0.34
    assert outcome["calibrated_upper_bound"] == 0.48
    assert outcome["can_execute"] is False


def test_registered_away_selection_without_away_pair_is_never_published():
    held = _completed_registered(
        _row("NHL"), _registered_package(selected_participant="AWAY")
    )
    assert held["terminal_status"] == "HELD"
    assert held["code"] == "MODEL_OUTPUT_INVALID"
    assert "TEAM_EVENT_SELECTED_SIDE_PROBABILITY_MISSING" in held["blockers"]
    assert held["probability_publishable"] is False
    assert held["can_execute"] is False

    partial = _completed_registered(
        _row("NHL"),
        _registered_package(
            selected_participant="AWAY",
            calibrated_away_probability=0.41,
            calibrated_away_upper_bound=0.48,
        ),
    )
    assert partial["terminal_status"] == "HELD"
    assert partial["code"] == "MODEL_OUTPUT_INVALID"
    assert "TEAM_EVENT_SELECTED_SIDE_PROBABILITY_MISSING" in partial["blockers"]


def test_registered_unmatched_selection_holds_instead_of_publishing_home():
    # A present but unrecognized selection was previously published as the home
    # pair under that label. It now holds explicitly.
    held = _completed_registered(
        _row("NHL"), _registered_package(selected_participant="SOME OTHER CLUB")
    )
    assert held["terminal_status"] == "HELD"
    assert held["code"] == "MODEL_OUTPUT_INVALID"
    assert "TEAM_EVENT_SELECTED_PARTICIPANT_IDENTITY_UNMATCHED" in held["blockers"]
    assert held["probability_publishable"] is False
    assert held["rank_eligible"] is False
    assert held["can_execute"] is False


def test_registered_identical_participant_identity_still_takes_home_pair():
    # Characterization, not endorsement: when the row's home and away identities
    # normalize to the same club, both side matches succeed and the home pair is
    # published. That is a canonical event-identity conflict owned by upstream
    # identity resolution, so this boundary does not silently change it; pinning
    # it keeps any future rejection a deliberate decision.
    outcome = _completed_registered(
        _row("NHL", home="Same Club", away="same club"),
        _registered_package(selected_participant="Same Club"),
    )
    assert outcome["terminal_status"] == "COMPLETED"
    assert outcome["selected_team"] == "Same Club"
    assert outcome["calibrated_probability"] == 0.61
    assert outcome["can_execute"] is False


def test_registered_case_insensitive_side_matching_is_unchanged():
    home = _completed_registered(
        _row("NHL"), _registered_package(selected_participant="home")
    )
    assert home["terminal_status"] == "COMPLETED"
    assert home["calibrated_probability"] == 0.61

    away = _completed_registered(
        _row("NHL"),
        _registered_package(
            selected_participant="away",
            calibrated_away_probability=0.39,
            calibrated_away_lower_bound=0.33,
            calibrated_away_upper_bound=0.45,
        ),
    )
    assert away["terminal_status"] == "COMPLETED"
    assert away["selected_team"] == "away"
    assert away["calibrated_probability"] == 0.39


def test_governed_probability_fields_invalid_is_the_typed_blocker():
    held = _completed(_row(), EVENT, _mlb_package(calibrated_home_upper_bound="0.69"))
    assert held["terminal_status"] == "HELD"
    assert held["code"] == "MODEL_OUTPUT_INVALID"
    assert "GOVERNED_PROBABILITY_FIELDS_INVALID" in held["blockers"]
    assert held["probability_publishable"] is False
    assert held["can_execute"] is False


def test_nfl_inconsistent_bounds_are_the_nfl_governed_blocker():
    held = _completed_nfl(_row("NFL"), _nfl_package(calibrated_home_upper_bound=0.50))
    assert held["terminal_status"] == "HELD"
    assert held["code"] == "MODEL_OUTPUT_INVALID"
    assert "NFL_GOVERNED_PROBABILITY_BOUNDS_INCONSISTENT" in held["blockers"]
    assert held["can_execute"] is False


def test_nfl_unproven_publication_falls_back_to_the_typed_blocker():
    # No publishability, no blockers, no code: the fallback must be typed and
    # must not complete the row.
    held = _completed_nfl(_row("NFL"), {})
    assert held["terminal_status"] == "HELD"
    assert held["code"] == "NFL_GOVERNED_PUBLICATION_NOT_PROVEN"
    assert "NFL_GOVERNED_PUBLICATION_NOT_PROVEN" in held["blockers"]
    assert held["probability_publishable"] is False
    assert held["rank_eligible"] is False
    assert held["can_execute"] is False


def test_registered_package_without_selection_is_held_not_defaulted_to_home():
    # None of the five registered multisport model packages emits a selection
    # field: _base_package describes a home-oriented pair only. The boundary
    # must not infer a side from that orientation, so a genuinely selectionless
    # package stays held. This pins the current contract; if a bridge begins
    # emitting selected_participant, it must do so explicitly.
    package = _registered_package()
    package.pop("selected_participant")
    held = _completed_registered(_row("NHL"), package)
    assert held["terminal_status"] == "HELD"
    assert held["code"] == "MODEL_OUTPUT_INVALID"
    assert "TEAM_EVENT_SELECTED_PARTICIPANT_IDENTITY_MISSING" in held["blockers"]
    assert held["probability_publishable"] is False
    assert held["can_execute"] is False


@pytest.mark.parametrize(
    "invalid",
    [0.0, 1.0, math.nan, math.inf, -math.inf, True, False, "0.6", None, -0.01, 1.01],
)
def test_registered_package_rejects_invalid_point_estimate(invalid):
    held = _completed_registered(
        _row("NHL"), _registered_package(calibrated_probability=invalid)
    )
    assert held["terminal_status"] == "HELD"
    assert held["code"] == "MODEL_OUTPUT_INVALID"
    assert held["can_execute"] is False


def test_nfl_explicit_rank_ineligibility_is_preserved():
    outcome = _completed_nfl(_row("NFL"), _nfl_package(rank_eligible=False))
    assert outcome["terminal_status"] == "COMPLETED"
    assert outcome["probability_rank_eligible"] is False
    assert outcome["objective_rank_eligible"] is False
    assert outcome["can_execute"] is False


def test_nfl_absent_rank_eligible_default_is_characterized_not_silently_changed():
    # Documented current contract: the NFL publication bridge always emits an
    # explicit rank_eligible (True or False), so this default is only reachable
    # by bypassing that bridge. It stays True until a governed ranking decision
    # changes it; this test exists to make any change deliberate.
    package = _nfl_package()
    package.pop("rank_eligible", None)
    outcome = _completed_nfl(_row("NFL"), package)
    assert outcome["probability_rank_eligible"] is True
    assert outcome["objective_rank_eligible"] is True


def test_nfl_out_of_domain_probability_is_output_invalid():
    held = _completed_nfl(
        _row("NFL"), _nfl_package(calibrated_selection_probability=1.0)
    )
    assert held["terminal_status"] == "HELD"
    assert held["code"] == "MODEL_OUTPUT_INVALID"
    assert "NFL_GOVERNED_PROBABILITY_DOMAIN_INVALID" in held["blockers"]
    assert held["can_execute"] is False


def test_row_scoring_exception_codes_are_registered_and_intake_visible():
    # A row code only raises an incident if all three links hold: the route emits
    # it, the registry documents it, and intake both matches and allows it. Pin
    # the whole chain, because any single link going missing is silent.
    root = Path(__file__).resolve().parents[1]
    registry = (root / "docs/failure_codes.md").read_text()
    emitters = {
        "PROP_SCORER_EXCEPTION": (root / "v17/daily_snapshot_runtime.py").read_text(),
        "TEAM_EVENT_SCORER_EXCEPTION": (root / "v17/daily_snapshot_runtime.py").read_text(),
        "ROW_SCORING_UNAVAILABLE": (root / "v17/interactive_pick_parallel.py").read_text(),
    }
    from v17.log_incident_intake import ALLOWED_TYPED_CODES, CODE_PATTERN

    for code, source in emitters.items():
        assert f'"{code}"' in source, f"{code} is no longer emitted"
        assert f"`{code}`" in registry, f"{code} has no registry row"
        assert code in ALLOWED_TYPED_CODES, f"{code} is dropped by the allowlist"
        assert CODE_PATTERN.search(f"WOW_V17_RUN codes={code}"), f"{code} does not match the pattern"

    daily = emitters["PROP_SCORER_EXCEPTION"]
    assert "WOW_V17_DAILY_ROW_FAILURES codes=%s" in daily
    assert "codes=%s" in emitters["ROW_SCORING_UNAVAILABLE"]
