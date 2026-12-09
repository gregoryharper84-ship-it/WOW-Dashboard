"""Read-only, conservative cross-sport market coverage inventory.

This module reports declared sport/market applicability, not runtime
certification. Every market family has independent evidence requirements;
a winner artifact never certifies a spread, total, segment market, or prop.
No side effects, scoring, probability, or order paths.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from v17.team_event_capability_manifest import (
    EXPECTED_TEAM_EVENT_SPORTS,
    TEAM_EVENT_INPUT_CONTRACTS,
    team_event_capability,
)

Market = Literal[
    "MONEYLINE",
    "SPREAD",
    "GAME_TOTAL",
    "TEAM_TOTAL",
    "SEGMENT_MONEYLINE",
    "SEGMENT_SPREAD",
    "SEGMENT_TOTAL",
    "PLAYER_PROP",
]
MARKETS: tuple[Market, ...] = (
    "MONEYLINE",
    "SPREAD",
    "GAME_TOTAL",
    "TEAM_TOTAL",
    "SEGMENT_MONEYLINE",
    "SEGMENT_SPREAD",
    "SEGMENT_TOTAL",
    "PLAYER_PROP",
)
AUDIT_SCHEMA_VERSION = "WOW_V17_UNIVERSAL_SPORT_MARKET_AUDIT_V2"

# Team totals are structurally meaningful for team competitions. A missing
# team-total specialist is NOT grounds for NOT_APPLICABLE: applicable rows
# remain visible and fail closed on their own evidence requirements.
_TEAM_SPORTS = frozenset({
    "MLB", "NFL", "NBA", "WNBA", "NCAAF", "NCAAB", "NHL", "SOCCER", "CRICKET",
})
MARKET_APPLICABILITY: dict[str, frozenset[Market]] = {
    sport: frozenset(
        market for market in MARKETS
        if market != "TEAM_TOTAL" or sport in _TEAM_SPORTS
    )
    for sport in EXPECTED_TEAM_EVENT_SPORTS
}


@dataclass(frozen=True)
class MarketAuditRow:
    sport: str
    market: Market
    controlling_route: str
    status: str
    declared_specialist: str | None
    required_inputs: tuple[str, ...]
    missing_evidence: tuple[str, ...]
    is_certified_market: bool = False
    production_verified: bool = False
    can_execute: bool = False


# Evidence requirements are intentionally independent by exact market family.
# These are completeness requirements, not claims that evidence currently exists.
_MARKET_EVIDENCE: dict[Market, tuple[str, ...]] = {
    "MONEYLINE": (
        "exact_official_event_identity", "pregame_feature_provenance",
        "binary_or_multiclass_outcome_space", "sport_specific_fitted_artifact",
        "chronological_holdout", "independent_calibration_and_bounds",
        "immutable_pregame_receipt", "official_settlement_reconciliation",
        "independent_acceptance", "deployed_exact_sha_readback",
    ),
    "SPREAD": (
        "exact_handicap_line_side_period_and_settlement",
        "fitted_margin_distribution", "push_half_win_half_loss_void_rules",
        "chronological_holdout", "independent_calibration",
        "immutable_pregame_receipt", "official_settlement_reconciliation",
        "independent_acceptance", "deployed_exact_sha_readback",
    ),
    "GAME_TOTAL": (
        "exact_total_line_over_under_period_and_settlement",
        "fitted_joint_event_score_distribution", "push_void_and_overtime_rules",
        "chronological_holdout", "independent_calibration",
        "immutable_pregame_receipt", "official_settlement_reconciliation",
        "independent_acceptance", "deployed_exact_sha_readback",
    ),
    "TEAM_TOTAL": (
        "exact_team_identity_total_line_over_under_period_and_settlement",
        "fitted_team_score_distribution", "push_void_and_overtime_rules",
        "chronological_holdout", "independent_calibration",
        "immutable_pregame_receipt", "official_settlement_reconciliation",
        "independent_acceptance", "deployed_exact_sha_readback",
    ),
    "SEGMENT_MONEYLINE": (
        "exact_segment_identity_and_outcome_space",
        "segment_specific_fitted_artifact", "segment_settlement_rules",
        "chronological_holdout", "independent_calibration",
        "immutable_pregame_receipt", "official_settlement_reconciliation",
        "independent_acceptance", "deployed_exact_sha_readback",
    ),
    "SEGMENT_SPREAD": (
        "exact_segment_handicap_line_side_and_settlement",
        "segment_margin_distribution", "segment_push_and_void_rules",
        "chronological_holdout", "independent_calibration",
        "immutable_pregame_receipt", "official_settlement_reconciliation",
        "independent_acceptance", "deployed_exact_sha_readback",
    ),
    "SEGMENT_TOTAL": (
        "exact_segment_total_line_over_under_and_settlement",
        "segment_scoring_distribution", "segment_push_and_void_rules",
        "chronological_holdout", "independent_calibration",
        "immutable_pregame_receipt", "official_settlement_reconciliation",
        "independent_acceptance", "deployed_exact_sha_readback",
    ),
    "PLAYER_PROP": (
        "sport_specific_player_scalar_owner", "canonical_player_identity",
        "exact_stat_line_period_direction_and_settlement",
        "fitted_player_outcome_distribution", "availability_and_role_provenance",
        "chronological_holdout", "independent_calibration",
        "immutable_pregame_receipt", "official_settlement_reconciliation",
        "independent_acceptance", "deployed_exact_sha_readback",
    ),
}


def build_universal_sport_market_audit() -> tuple[MarketAuditRow, ...]:
    """Construct a fail-closed inventory; NEVER use as capability promotion."""
    assert set(EXPECTED_TEAM_EVENT_SPORTS) == set(TEAM_EVENT_INPUT_CONTRACTS)
    assert set(EXPECTED_TEAM_EVENT_SPORTS) == set(MARKET_APPLICABILITY)
    assert set(MARKETS) == set(_MARKET_EVIDENCE)
    rows: list[MarketAuditRow] = []
    for sport in EXPECTED_TEAM_EVENT_SPORTS:
        capability = team_event_capability(sport)
        for market in MARKETS:
            if market not in MARKET_APPLICABILITY[sport]:
                rows.append(MarketAuditRow(
                    sport=sport, market=market,
                    controlling_route="LLP_TEAM_BETTING_ENGINE",
                    status="NOT_APPLICABLE", declared_specialist=None,
                    required_inputs=(), missing_evidence=(),
                ))
                continue
            is_prop = market == "PLAYER_PROP"
            rows.append(MarketAuditRow(
                sport=sport,
                market=market,
                controlling_route="WOW_PROP_LANE" if is_prop else "LLP_TEAM_BETTING_ENGINE",
                status="REQUIRES_EVENT_LEVEL_VERIFICATION",
                declared_specialist=(
                    capability.controlling_specialist if market == "MONEYLINE" else None
                ),
                required_inputs=tuple(capability.required_inputs),
                missing_evidence=_MARKET_EVIDENCE[market],
            ))
    return tuple(rows)


def audit_summary() -> dict[str, object]:
    rows = build_universal_sport_market_audit()
    return {
        "schema_version": AUDIT_SCHEMA_VERSION,
        "kind": "NON_AUTHORITATIVE_READ_ONLY_INVENTORY",
        "sport_count": len(EXPECTED_TEAM_EVENT_SPORTS),
        "market_family_count": len(MARKETS),
        "row_count": len(rows),
        "certified_market_rows": 0,
        "production_verified_rows": 0,
        "can_execute": False,
        "rows": [asdict(row) for row in rows],
    }
