"""Guard against cross-sport market coverage silently becoming certification."""
import pytest

from v17.universal_sport_market_audit import (
    AUDIT_SCHEMA_VERSION, MARKET_APPLICABILITY, MARKETS, audit_summary,
    build_universal_sport_market_audit,
)
from v17.team_event_capability_manifest import EXPECTED_TEAM_EVENT_SPORTS


def test_all_sports_and_explicit_market_families_are_accounted_for():
    rows = build_universal_sport_market_audit()
    expected = {
        (sport, market)
        for sport in EXPECTED_TEAM_EVENT_SPORTS
        for market in MARKETS
    }
    assert len(EXPECTED_TEAM_EVENT_SPORTS) == 13
    assert len(rows) == len(expected) == 13 * 8
    assert {(row.sport, row.market) for row in rows} == expected
    for row in rows:
        if row.market in MARKET_APPLICABILITY[row.sport]:
            assert row.status == "REQUIRES_EVENT_LEVEL_VERIFICATION"
        else:
            assert row.status == "NOT_APPLICABLE"
    assert set(MARKETS) == {
        "MONEYLINE", "SPREAD", "GAME_TOTAL", "TEAM_TOTAL",
        "SEGMENT_MONEYLINE", "SEGMENT_SPREAD", "SEGMENT_TOTAL", "PLAYER_PROP",
    }


def test_each_market_routes_to_its_own_authority_and_never_executes():
    for row in build_universal_sport_market_audit():
        assert not row.is_certified_market
        assert not row.production_verified
        assert not row.can_execute
        assert row.status in {"REQUIRES_EVENT_LEVEL_VERIFICATION", "NOT_APPLICABLE"}
        if row.market == "PLAYER_PROP":
            assert row.controlling_route == "WOW_PROP_LANE"
            assert row.declared_specialist is None
        else:
            assert row.controlling_route == "LLP_TEAM_BETTING_ENGINE"
        if row.market != "MONEYLINE":
            assert row.declared_specialist is None
        if row.status != "NOT_APPLICABLE":
            assert "immutable_pregame_receipt" in row.missing_evidence
            assert "independent_acceptance" in row.missing_evidence


def test_summary_is_explicitly_non_authoritative():
    report = audit_summary()
    assert report["schema_version"] == AUDIT_SCHEMA_VERSION
    assert report["kind"] == "NON_AUTHORITATIVE_READ_ONLY_INVENTORY"
    assert report["row_count"] == 104
    assert report["market_family_count"] == 8
    assert report["certified_market_rows"] == 0
    assert report["production_verified_rows"] == 0
    assert report["can_execute"] is False


def test_team_total_is_not_applicable_only_to_non_team_sports():
    rows = {(row.sport, row.market): row for row in build_universal_sport_market_audit()}
    for sport in ("MLB", "NFL", "NBA", "WNBA", "NCAAF", "NCAAB", "NHL", "SOCCER", "CRICKET"):
        row = rows[(sport, "TEAM_TOTAL")]
        assert row.status == "REQUIRES_EVENT_LEVEL_VERIFICATION"
        assert "fitted_team_score_distribution" in row.missing_evidence
    for sport in ("TENNIS", "PGA", "MMA", "BOXING"):
        row = rows[(sport, "TEAM_TOTAL")]
        assert row.status == "NOT_APPLICABLE"


@pytest.mark.parametrize("sport,market", (
    ("NBA", "MONEYLINE"), ("NBA", "SPREAD"), ("NBA", "GAME_TOTAL"),
    ("NBA", "TEAM_TOTAL"), ("NBA", "SEGMENT_TOTAL"), ("NHL", "GAME_TOTAL"),
    ("SOCCER", "MONEYLINE"), ("SOCCER", "SEGMENT_SPREAD"),
))
def test_each_team_event_market_has_independent_distribution_and_settlement_requirements(sport, market):
    row = next(x for x in build_universal_sport_market_audit()
               if x.sport == sport and x.market == market)
    assert row.status == "REQUIRES_EVENT_LEVEL_VERIFICATION"
    assert row.missing_evidence
    assert "official_settlement_reconciliation" in row.missing_evidence
    assert row.controlling_route == "LLP_TEAM_BETTING_ENGINE"
    assert row.can_execute is False


def test_structural_exclusion_remains_non_authoritative(monkeypatch):
    baseline = audit_summary()
    monkeypatch.setitem(
        MARKET_APPLICABILITY, "NBA",
        frozenset(MARKET_APPLICABILITY["NBA"] - {"TEAM_TOTAL"}),
    )
    report = audit_summary()
    excluded = [row for row in report["rows"]
                if row["sport"] == "NBA" and row["market"] == "TEAM_TOTAL"]
    assert len(excluded) == 1
    assert excluded[0]["status"] == "NOT_APPLICABLE"
    assert excluded[0]["missing_evidence"] == ()
    assert report["certified_market_rows"] == 0
    assert report["production_verified_rows"] == 0
    assert report["can_execute"] is False
    assert len(report["rows"]) == len(baseline["rows"])
