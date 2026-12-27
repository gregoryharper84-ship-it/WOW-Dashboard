from __future__ import annotations

from v17 import nfl_prop_capability_overlay as subject


class _BaseApi:
    def _controlling_specialist_provider(self, _sport, stat):
        # Simulate the live condition that motivated #932: aggregate props can be
        # available while these exact NFL stat routes still resolve unavailable.
        if stat in {"PASSING_YARDS", "RUSHING_YARDS"}:
            return {"controlling_specialist": "MODEL_UNAVAILABLE"}
        return {"controlling_specialist": "WOW_NFL_PROP_SPECIALIST@v1"}


class _Prod:
    PROP_CAPABILITY_KEY = "PROP_PROBABILITY"
    base_api = _BaseApi()

    @staticmethod
    def _runtime_capability(_key):
        return {"capability_status": "AVAILABLE", "evidence": {}}


class _Market:
    prod = _Prod()

    @staticmethod
    def _prop_route_artifact(_sport, stat):
        if stat in {"PASSING_YARDS", "RUSHING_YARDS"}:
            return {"ok": False, "code": "PROP_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND"}
        return {
            "ok": True,
            "code": "PROP_CERTIFIED_MODEL_ARTIFACT_READY",
            "model_artifact_version": f"TEST_{stat}",
            "specialist_version": "WOW_NFL_PROP_SPECIALIST@v1",
        }


def test_exact_nfl_runtime_matrix_exposes_all_declared_lanes():
    result = subject.build_nfl_prop_lane_runtime(_Market())

    # Includes WOW-SI-20261130 Q1_COMBINED_KICKER_FGM BUILD_REQUIRED niche
    # and the NFL TARGETS lane (+2 → 12). The four validated direct-prop lanes
    # are prospective shadow holds, not publishable production lanes (#1896 Option A).
    assert result["declared_lane_count"] == 12
    assert result["declared_certified_production_lane_count"] == 0
    assert result["declared_supported_hold_lane_count"] == 4
    assert result["declared_publication_allowed_lane_count"] == 0
    assert result["declared_candidate_lane_count"] == 1
    assert result["declared_build_required_lane_count"] == 7
    assert result["aggregate_prop_capability_is_not_lane_authority"] is True
    assert result["can_execute"] is False

    by_stat = {row["stat_type"]: row for row in result["lanes"]}
    for stat in ("PASSING_YARDS", "RUSHING_YARDS", "RECEIVING_YARDS", "ANYTIME_TD"):
        assert by_stat[stat]["declared_lane_status"] == "SUPPORTED_HOLD_ONLY"
        assert by_stat[stat]["declared_publication_allowed"] is False
        assert by_stat[stat]["declared_blocker"] == "NFL_PROP_PROSPECTIVE_NOT_PUBLISHABLE"
        assert by_stat[stat]["probability_publishable"] is False
    assert by_stat["PASSING_YARDS"]["runtime_scoreable"] is False
    assert by_stat["PASSING_YARDS"]["runtime_code"] == "MODEL_UNAVAILABLE"
    assert by_stat["RUSHING_YARDS"]["runtime_scoreable"] is False
    assert by_stat["RUSHING_YARDS"]["runtime_code"] == "MODEL_UNAVAILABLE"
    assert by_stat["FANTASY_SCORE"]["declared_lane_status"] == "CANDIDATE_ONLY"
    assert by_stat["FANTASY_SCORE"]["declared_publication_allowed"] is False
    assert by_stat["PASS_ATTEMPTS"]["declared_lane_status"] == "BUILD_REQUIRED"
    assert by_stat["Q1_COMBINED_KICKER_FGM"]["declared_lane_status"] == "BUILD_REQUIRED"
    assert by_stat["Q1_COMBINED_KICKER_FGM"]["declared_publication_allowed"] is False
    assert by_stat["TARGETS"]["declared_lane_status"] == "BUILD_REQUIRED"
    assert by_stat["TARGETS"]["declared_publication_allowed"] is False


class _ReadyBaseApi:
    def _controlling_specialist_provider(self, _sport, _stat):
        return {"controlling_specialist": "WOW_NFL_PROP_SPECIALIST@v1"}


class _ReadyProd:
    PROP_CAPABILITY_KEY = "PROP_PROBABILITY"
    base_api = _ReadyBaseApi()

    @staticmethod
    def _runtime_capability(_key):
        return {"capability_status": "AVAILABLE", "evidence": {}}


class _ReadyMarket:
    prod = _ReadyProd()

    @staticmethod
    def _prop_route_artifact(_sport, stat):
        return {
            "ok": True,
            "code": "PROP_CERTIFIED_MODEL_ARTIFACT_READY",
            "model_artifact_version": f"TEST_{stat}",
            "specialist_version": "WOW_NFL_PROP_SPECIALIST@v1",
        }


def test_overlay_reports_shadow_ready_hold_without_publication():
    result = subject.build_nfl_prop_lane_runtime(_ReadyMarket())
    by_stat = {row["stat_type"]: row for row in result["lanes"]}
    for stat in ("PASSING_YARDS", "RUSHING_YARDS", "RECEIVING_YARDS", "ANYTIME_TD"):
        row = by_stat[stat]
        assert row["declared_lane_status"] == "SUPPORTED_HOLD_ONLY"
        assert row["declared_publication_allowed"] is False
        assert row["runtime_scoreable"] is True
        assert row["runtime_code"] == "PROP_LANE_PROSPECTIVE_HOLD_NOT_PUBLISHABLE"
        assert row["probability_publishable"] is False
        assert row["can_execute"] is False
    assert by_stat["FANTASY_SCORE"]["declared_lane_status"] == "CANDIDATE_ONLY"
    assert by_stat["FANTASY_SCORE"]["declared_publication_allowed"] is False
    assert by_stat["TARGETS"]["declared_lane_status"] == "BUILD_REQUIRED"
    assert by_stat["TARGETS"]["declared_publication_allowed"] is False
    assert result["declared_publication_allowed_lane_count"] == 0
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_capability_overlay_uses_existing_capability_action_without_new_route(monkeypatch):
    from v17 import full_board_runtime as runtime

    monkeypatch.setattr(
        runtime,
        "capability_matrix",
        lambda: {
            "runtime_generation": "V17_ACTIVE",
            "global_terminal_authority": "V17_TERMINAL_REDUCER",
            "can_execute": False,
        },
    )
    monkeypatch.setattr(runtime, subject._PATCH_FLAG, False, raising=False)

    assert subject.install_nfl_prop_capability_overlay(_Market()) is True
    result = runtime.capability_matrix()

    assert "player_prop_lane_runtime" in result
    assert result["player_prop_lane_runtime"]["NFL"]["declared_lane_count"] == 12
    assert result["global_terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert result["can_execute"] is False
