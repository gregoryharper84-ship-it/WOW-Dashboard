"""WOW-SI-20261130: typed absence enrichment for SI niche lanes."""
from v17.prop_capability_manifest import prop_capability
from v17.si_typed_absence_enrichment import CAN_EXECUTE, enrich_typed_absence_with_si


def test_non_niche_absence_unchanged():
    base = {"ok": False, "code": "PROP_MODEL_ARTIFACT_NOT_FOUND"}
    out = enrich_typed_absence_with_si(base, sport="NBA", stat_type="POINTS")
    assert out == base
    assert "si_research_gate" not in out
    assert CAN_EXECUTE is False


def test_fta_absence_is_safe_hold_with_settlement_contract():
    lane = prop_capability("NBA", "FTA")
    base = {
        "ok": False,
        "code": lane.blocker,
        "capability_manifest": lane.as_dict(),
        "probability_publishable": False,
        "can_execute": False,
    }
    out = enrich_typed_absence_with_si(base, sport=lane.sport, stat_type=lane.stat_type)
    assert out["si_research_gate"]["status"] == "SAFE_HOLD"
    assert out["si_terminal_label"] == "SAFE_HOLD"
    assert out["si_niche_settlement_contract"]["period"] == "FULL_GAME"
    assert out["probability_publishable"] is False
    assert out["can_execute"] is False


def test_3pa_absence_forbids_3pm_adjacent_and_stays_unpublished():
    lane = prop_capability("NBA", "3PA")
    assert lane.stat_type == "THREE_POINT_ATTEMPTS"
    out = enrich_typed_absence_with_si(
        {"ok": False, "code": lane.blocker},
        sport=lane.sport,
        stat_type=lane.stat_type,
    )
    assert out["si_research_gate"]["status"] in {
        "MODEL_ROUTE_UNSUPPORTED",
        "MODEL_INPUTS_INSUFFICIENT",
    }
    assert "THREE_POINTERS_MADE" in out["si_niche_settlement_contract"]["forbidden_adjacent_stats"]
    assert out["probability_publishable"] is False
