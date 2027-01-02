"""Strict NBA artifact regime identity at every #1950 boundary."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from basketball_specialist_pipeline import SEASON_RESET_CODE_FILES, TRAINING_CODE_FILES
from basketball_team_event_specialist import FEATURE_SCHEMA_VERSION
from nba_fit_corpus_window import NBA_SEASON_RESET_LAST3_SEASONS, NBA_STD_LAST3_SEASONS
from v17 import basketball_team_event_certification_replay as replay
from v17 import fitted_team_event_certification as certification
from v17 import nba_current_pregame_scorer as scorer
from v17 import nba_server_hydration as hydration
from v17.nba_fit_regime_identity import NBAFitRegimeIdentityError, strict_fit_regime_for_version

P = "NBA_TEAM_EVENT_LOGISTIC_V1_"
LEGACY = P + "20261124T133404Z"
W3STD = P + "W3STD_2024_2026_20261221T160738Z"
W3RESET = P + "W3RESET_2024_2026_20270101T131348Z"
BAD = [
    P + "W3RESET_2025_2027_20270101T131348Z",
    P + "W3STD_2024_2026_W3RESET_2024_2026_20270101T131348Z",
    P + "W4NEW_2024_2026_20270101T131348Z",
    "WNBA_TEAM_EVENT_LOGISTIC_V1_20270101T131348Z",
    LEGACY + "\n", " " + LEGACY, LEGACY.lower(), P + "2026112\u0664T133404Z",
    "NBA_MODEL_V1", "", None,
]


@pytest.mark.parametrize("version, expected", [
    (LEGACY, None), (W3STD, NBA_STD_LAST3_SEASONS), (W3RESET, NBA_SEASON_RESET_LAST3_SEASONS),
])
def test_every_stored_version_form_resolves(version, expected):
    assert strict_fit_regime_for_version(version) is expected


@pytest.mark.parametrize("version", BAD)
def test_unknown_or_ambiguous_version_is_rejected_at_every_boundary(version, monkeypatch):
    with pytest.raises(NBAFitRegimeIdentityError) as caught:
        strict_fit_regime_for_version(version)
    assert caught.value.code == "NBA_FIT_REGIME_UNRECOGNISED"
    with pytest.raises(ValueError):
        scorer._artifact_feature_schema(version)
    # The replay returns a typed blocker; it must not raise.
    blockers = replay._artifact_blockers({
        "sport": "NBA", "model_artifact_version": version,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
    })
    assert "ARTIFACT_FIT_REGIME_UNRECOGNISED" in blockers
    # Hydration must not fall back to the cumulative producer.
    monkeypatch.setattr(certification, "resolve_certification",
                        lambda *_a, **_k: SimpleNamespace(model_version=version))
    with pytest.raises(NBAFitRegimeIdentityError):
        hydration._active_nba_fit_regime(object())


def test_wnba_replay_dispatch_is_unchanged():
    for version in ("WNBA_TEAM_EVENT_LOGISTIC_V1_20270101T131435Z", "ANY"):
        artifact = {"sport": "WNBA", "model_artifact_version": version}
        assert replay._expected_feature_schema(artifact) == FEATURE_SCHEMA_VERSION


@pytest.mark.parametrize("regime, audit, ok", [
    (None, {}, True),
    (None, {"fit_regime_tag": "W3RESET_2024_2026"}, False),
    (None, {"fit_regime_tag": "W3STD_2024_2026"}, False),
    (NBA_STD_LAST3_SEASONS, {}, True),
    (NBA_STD_LAST3_SEASONS, {"fit_regime_tag": "W3STD_2024_2026"}, True),
    (NBA_STD_LAST3_SEASONS, {"fit_regime_tag": "W3RESET_2024_2026"}, False),
    (NBA_STD_LAST3_SEASONS, {"fit_regime_tag": ""}, False),
    (NBA_SEASON_RESET_LAST3_SEASONS,
     {"fit_regime_tag": "W3RESET_2024_2026", "feature_design": "SEASON_RESET_FORM"}, True),
    (NBA_SEASON_RESET_LAST3_SEASONS, {"feature_design": "SEASON_RESET_FORM"}, False),
])
def test_a_supplied_regime_marker_must_match_the_artifact(regime, audit, ok):
    blocker = scorer._feature_regime_blocker(regime, {"feature_audit": audit})
    assert blocker == (None if ok else "NBA_FEATURE_REGIME_MISMATCH")


def test_strict_parser_stays_outside_the_hashed_training_code():
    """Saved W3RESET models are bound to the hash of these files."""
    bound = TRAINING_CODE_FILES + SEASON_RESET_CODE_FILES
    assert "nba_fit_corpus_window.py" in bound
    assert not any("nba_fit_regime_identity" in name for name in bound)
