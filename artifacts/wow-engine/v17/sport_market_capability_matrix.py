"""Deterministic 7-sport x 4-market-category capability matrix for WOW V17.

This module provides one fail-closed capability view across the 7 audited sports
(NFL, NBA, NHL, NCAAF, NCAAB, SOCCER, TENNIS) and 4 market categories
(PLAYER_PROPS, MONEYLINE, SPREAD_HANDICAP, TOTALS).

It strictly separates four milestones that must never be conflated:
1. FITTED_MODEL_PRESENT
2. PROBABILITY_GENERATED
3. CALIBRATED_CERTIFIED
4. QUALIFIED_PUBLISHABLE

A capability earns a milestone only when every lower milestone is proven
(strict monotone ladder). Missing lower milestones cap the achieved level and
surface typed blockers.

Key governance invariants enforced here:
- ``can_execute`` is always ``False`` (dry-run only, no live trading/orders).
- Exactly one controlling specialist per (sport, market_category).
- ``CROSS_MARKET_DERIVATION_FORBIDDEN``: never convert a moneyline/win-prob
  specialist into a spread/handicap or totals probability owner.
- Sport-specific settlement and outcome-space requirements are declared per
  (sport, market_category) (e.g. Soccer 3-way 1X2 normalization, regulation vs
  extra time/penalties/qualification, Asian/European handicap settlement;
  Tennis surface-aware match winner, games/sets handicap & totals
  distributions, and retirement/walkover settlement rules).

IMPORTANT: ``DEFAULT_AUDIT_EVIDENCE_SNAPSHOT`` is a conservative static seed
reproducing the Dec 2, 2026 audit table (marking unverified cells as
``UNVERIFIED``). This static snapshot is NOT authority; live capability
assessments must be supplied by runtime resolvers.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from typing import Any, Literal, Mapping

from v17.cross_sport_certification_inventory import CertificationStatus
from v17.team_event_capability_manifest import (
    ACTIVATABLE_TEAM_EVENT_CERTIFICATIONS,
    CERTIFIED_TEAM_EVENT_SPORTS,
    EXPECTED_TEAM_EVENT_SPORTS,
    normalize_team_event_sport,
)
from v17.team_event_specialist_ownership import FIRST_SIX_TEAM_EVENT_OWNERS

CAN_EXECUTE = False
DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS = True
GLOBAL_TERMINAL_REDUCER = "V17_TERMINAL_REDUCER"
MATRIX_CONTRACT_VERSION = "V17_SPORT_MARKET_CAPABILITY_MATRIX_V1"

AUDIT_SPORTS: tuple[str, ...] = (
    "NFL",
    "NBA",
    "NHL",
    "NCAAF",
    "NCAAB",
    "SOCCER",
    "TENNIS",
)

# Verify every audited sport is part of the canonical V17 team/event catalog.
assert set(AUDIT_SPORTS).issubset(set(EXPECTED_TEAM_EVENT_SPORTS))

MarketCategory = Literal[
    "PLAYER_PROPS",
    "MONEYLINE",
    "SPREAD_HANDICAP",
    "TOTALS",
]

MARKET_CATEGORIES: tuple[MarketCategory, ...] = (
    "PLAYER_PROPS",
    "MONEYLINE",
    "SPREAD_HANDICAP",
    "TOTALS",
)

MilestoneLevel = Literal[
    "NONE",
    "FITTED_MODEL_PRESENT",
    "PROBABILITY_GENERATED",
    "CALIBRATED_CERTIFIED",
    "QUALIFIED_PUBLISHABLE",
]

MILESTONE_LADDER: tuple[MilestoneLevel, ...] = (
    "NONE",
    "FITTED_MODEL_PRESENT",
    "PROBABILITY_GENERATED",
    "CALIBRATED_CERTIFIED",
    "QUALIFIED_PUBLISHABLE",
)

MILESTONE_RANK: dict[MilestoneLevel, int] = {
    level: idx for idx, level in enumerate(MILESTONE_LADDER)
}

TypedBlocker = Literal[
    "MODEL_BUILD_REQUIRED",
    "SETTLEMENT_ADAPTER_REQUIRED",
    "FORWARD_EVIDENCE_INSUFFICIENT",
    "CERTIFICATION_REPLAY_REQUIRED",
    "UNVERIFIED",
    "CROSS_MARKET_DERIVATION_FORBIDDEN",
    "CONTROLLING_SPECIALIST_MISSING",
    "MULTIPLE_CONTROLLING_SPECIALISTS_FORBIDDEN",
    "LADDER_MONOTONICITY_VIOLATION",
]

KNOWN_TYPED_BLOCKERS: frozenset[str] = frozenset(
    {
        "MODEL_BUILD_REQUIRED",
        "SETTLEMENT_ADAPTER_REQUIRED",
        "FORWARD_EVIDENCE_INSUFFICIENT",
        "CERTIFICATION_REPLAY_REQUIRED",
        "UNVERIFIED",
        "CROSS_MARKET_DERIVATION_FORBIDDEN",
        "CONTROLLING_SPECIALIST_MISSING",
        "MULTIPLE_CONTROLLING_SPECIALISTS_FORBIDDEN",
        "LADDER_MONOTONICITY_VIOLATION",
    }
)

# Known moneyline / outright-winner specialist identifiers from existing V17
# registries. Used by the CROSS_MARKET_DERIVATION_FORBIDDEN guard.
KNOWN_MONEYLINE_SPECIALIST_IDS: frozenset[str] = frozenset(
    {
        *(s.lower() for s in CERTIFIED_TEAM_EVENT_SPORTS.values()),
        *(s.lower() for s in ACTIVATABLE_TEAM_EVENT_CERTIFICATIONS.values()),
        *(o.controlling_specialist.lower() for o in FIRST_SIX_TEAM_EVENT_OWNERS.values()),
        "wow.nfl-game-win-probability-expert",
        "wow.mlb-game-win-probability-expert",
        "nhl_game_win_probability_expert_v1",
        "nba_game_win_probability_expert_v1",
        "soccer_1x2_win_probability_expert_v1",
        "tennis_match_win_probability_expert_v1",
    }
)

_MONEYLINE_SPECIALIST_PATTERN = re.compile(
    r"(?:^|[._-])(moneyline|win[_-]?prob|win[_-]?probability|game[_-]?win|match[_-]?win|1x2|outright[_-]?winner)(?:$|[._-])",
    re.IGNORECASE,
)


def is_moneyline_specialist_id(specialist_id: str | None) -> bool:
    """Return True if ``specialist_id`` names a moneyline/win-probability specialist."""
    normalized = str(specialist_id or "").strip().lower()
    if not normalized:
        return False
    if normalized in KNOWN_MONEYLINE_SPECIALIST_IDS:
        return True
    return bool(_MONEYLINE_SPECIALIST_PATTERN.search(normalized))


@dataclass(frozen=True)
class SportMarketContract:
    """Declared governance contract for one (sport, market_category) cell."""

    sport: str
    market_category: MarketCategory
    outcome_space: str
    required_capabilities: tuple[str, ...]
    required_settlement_rules: tuple[str, ...]
    cross_market_derivation_allowed: bool = False
    exactly_one_controlling_specialist: bool = True
    can_execute: bool = CAN_EXECUTE


_COMMON_PROP_CAPABILITIES: tuple[str, ...] = (
    "ROLE_OPPORTUNITY_COMPARABILITY",
    "ESS_DISCERNMENT_GATE",
    "BIDIRECTIONAL_MORE_LESS_AUDIT",
    "EXACT_STAT_LINE_BOUNDARY_BINDING",
)

_COMMON_SPREAD_CAPABILITIES: tuple[str, ...] = (
    "SPORT_SPECIFIC_FITTED_MARGIN_DISTRIBUTION_SPECIALIST",
    "EXACT_LINE_BINDING",
    "PUSH_VOID_SETTLEMENT_HANDLING",
    "NO_MONEYLINE_HEURISTIC_CONVERSION",
)

_COMMON_TOTALS_CAPABILITIES: tuple[str, ...] = (
    "SPORT_SPECIFIC_FITTED_SCORING_DISTRIBUTION_SPECIALIST",
    "EXACT_LINE_BINDING",
    "PUSH_VOID_SETTLEMENT_HANDLING",
    "NO_MONEYLINE_HEURISTIC_CONVERSION",
)


def _build_contracts() -> dict[tuple[str, MarketCategory], SportMarketContract]:
    contracts: dict[tuple[str, MarketCategory], SportMarketContract] = {}
    for sport in AUDIT_SPORTS:
        # 1. PLAYER_PROPS
        prop_settlement = ("EXACT_STAT_OFFICIAL_BOXSCORE_SETTLEMENT", "DNP_VOID_HANDLING")
        if sport == "TENNIS":
            prop_settlement = prop_settlement + ("TENNIS_RETIREMENT_SETTLEMENT_RULES",)
        elif sport == "SOCCER":
            prop_settlement = prop_settlement + (
                "REGULATION_VS_ET_PENALTIES_QUALIFICATION_DISTINCTION",
            )
        contracts[(sport, "PLAYER_PROPS")] = SportMarketContract(
            sport=sport,
            market_category="PLAYER_PROPS",
            outcome_space="TWO_SIDED_MORE_LESS_PUSH_VOID",
            required_capabilities=_COMMON_PROP_CAPABILITIES,
            required_settlement_rules=prop_settlement,
        )

        # 2. MONEYLINE
        if sport == "SOCCER":
            contracts[(sport, "MONEYLINE")] = SportMarketContract(
                sport=sport,
                market_category="MONEYLINE",
                outcome_space="HOME_DRAW_AWAY_3WAY_1X2",
                required_capabilities=(
                    "SOCCER_3WAY_1X2_NORMALIZATION",
                    "PUSH_DRAW_VOID_PRESERVATION",
                    "REGULATION_VS_ET_PENALTIES_QUALIFICATION_DISTINCTION",
                ),
                required_settlement_rules=(
                    "SOCCER_90MIN_REGULATION_VS_ET_PENALTIES_QUALIFICATION",
                    "DRAW_STATE_PRESERVED",
                    "ABANDONED_VOID_SETTLEMENT_HANDLING",
                ),
            )
        elif sport == "TENNIS":
            contracts[(sport, "MONEYLINE")] = SportMarketContract(
                sport=sport,
                market_category="MONEYLINE",
                outcome_space="PLAYER_A_PLAYER_B_MATCH_WINNER",
                required_capabilities=(
                    "SURFACE_AWARE_MATCH_WINNER_SPECIALIST",
                    "TENNIS_RETIREMENT_SETTLEMENT_RULES",
                ),
                required_settlement_rules=(
                    "TENNIS_RETIREMENT_WALKOVER_BOOK_SPECIFIC_SETTLEMENT",
                    "SURFACE_IDENTITY_BINDING",
                ),
            )
        elif sport == "NHL":
            contracts[(sport, "MONEYLINE")] = SportMarketContract(
                sport=sport,
                market_category="MONEYLINE",
                outcome_space="HOME_AWAY_INCLUDING_OT_SO_OR_REGULATION",
                required_capabilities=(
                    "GOALIE_AWARE_TEAM_EVENT_SPECIALIST",
                    "REGULATION_VS_OT_SO_SETTLEMENT_DISTINCTION",
                ),
                required_settlement_rules=(
                    "EXACT_PERIOD_REGULATION_VS_OT_SO_SETTLEMENT",
                ),
            )
        else:
            contracts[(sport, "MONEYLINE")] = SportMarketContract(
                sport=sport,
                market_category="MONEYLINE",
                outcome_space="HOME_AWAY_OUTRIGHT_WINNER",
                required_capabilities=(
                    "SPORT_SPECIFIC_TEAM_EVENT_WIN_SPECIALIST",
                    "EXACT_EVENT_SETTLEMENT_IDENTITY",
                ),
                required_settlement_rules=(
                    "FULL_GAME_INCLUDING_OT_SETTLEMENT",
                    "PUSH_TIE_VOID_HANDLING",
                ),
            )

        # 3. SPREAD_HANDICAP
        if sport == "SOCCER":
            contracts[(sport, "SPREAD_HANDICAP")] = SportMarketContract(
                sport=sport,
                market_category="SPREAD_HANDICAP",
                outcome_space="ASIAN_OR_EUROPEAN_HANDICAP_WITH_PUSH_HALF_SPLIT",
                required_capabilities=_COMMON_SPREAD_CAPABILITIES
                + (
                    "ASIAN_EUROPEAN_HANDICAP_SETTLEMENT",
                    "REGULATION_VS_ET_PENALTIES_QUALIFICATION_DISTINCTION",
                    "PUSH_DRAW_VOID_PRESERVATION",
                ),
                required_settlement_rules=(
                    "ASIAN_HANDICAP_QUARTER_HALF_WHOLE_LINE_SETTLEMENT",
                    "EUROPEAN_3WAY_HANDICAP_SETTLEMENT",
                    "SOCCER_90MIN_REGULATION_VS_ET_PENALTIES_QUALIFICATION",
                ),
            )
        elif sport == "TENNIS":
            contracts[(sport, "SPREAD_HANDICAP")] = SportMarketContract(
                sport=sport,
                market_category="SPREAD_HANDICAP",
                outcome_space="GAMES_OR_SETS_HANDICAP_WITH_PUSH_VOID",
                required_capabilities=_COMMON_SPREAD_CAPABILITIES
                + (
                    "SURFACE_AWARE_GAMES_SETS_HANDICAP_DISTRIBUTION",
                    "TENNIS_RETIREMENT_SETTLEMENT_RULES",
                ),
                required_settlement_rules=(
                    "TENNIS_RETIREMENT_WALKOVER_BOOK_SPECIFIC_SETTLEMENT",
                    "EXACT_GAMES_VS_SETS_HANDICAP_SETTLEMENT",
                ),
            )
        else:
            contracts[(sport, "SPREAD_HANDICAP")] = SportMarketContract(
                sport=sport,
                market_category="SPREAD_HANDICAP",
                outcome_space="SIGNED_MARGIN_COVER_PUSH_VOID",
                required_capabilities=_COMMON_SPREAD_CAPABILITIES,
                required_settlement_rules=(
                    "EXACT_SIGNED_SPREAD_PUSH_SETTLEMENT",
                    "FULL_GAME_INCLUDING_OT_SETTLEMENT",
                ),
            )

        # 4. TOTALS
        if sport == "SOCCER":
            contracts[(sport, "TOTALS")] = SportMarketContract(
                sport=sport,
                market_category="TOTALS",
                outcome_space="OVER_UNDER_PUSH_VOID_REGULATION_GOALS",
                required_capabilities=_COMMON_TOTALS_CAPABILITIES
                + (
                    "REGULATION_VS_ET_PENALTIES_QUALIFICATION_DISTINCTION",
                    "PUSH_DRAW_VOID_PRESERVATION",
                ),
                required_settlement_rules=(
                    "SOCCER_90MIN_REGULATION_VS_ET_PENALTIES_QUALIFICATION",
                    "EXACT_TOTAL_GOALS_PUSH_SETTLEMENT",
                ),
            )
        elif sport == "TENNIS":
            contracts[(sport, "TOTALS")] = SportMarketContract(
                sport=sport,
                market_category="TOTALS",
                outcome_space="OVER_UNDER_PUSH_VOID_GAMES_OR_SETS",
                required_capabilities=_COMMON_TOTALS_CAPABILITIES
                + (
                    "SURFACE_AWARE_GAMES_SETS_TOTALS_DISTRIBUTION",
                    "TENNIS_RETIREMENT_SETTLEMENT_RULES",
                ),
                required_settlement_rules=(
                    "TENNIS_RETIREMENT_WALKOVER_BOOK_SPECIFIC_SETTLEMENT",
                    "EXACT_GAMES_VS_SETS_TOTALS_SETTLEMENT",
                ),
            )
        else:
            contracts[(sport, "TOTALS")] = SportMarketContract(
                sport=sport,
                market_category="TOTALS",
                outcome_space="OVER_UNDER_PUSH_VOID_TOTAL_SCORE",
                required_capabilities=_COMMON_TOTALS_CAPABILITIES,
                required_settlement_rules=(
                    "EXACT_TOTAL_LINE_PUSH_SETTLEMENT",
                    "FULL_GAME_INCLUDING_OT_SETTLEMENT",
                ),
            )
    return contracts


SPORT_MARKET_CONTRACTS: dict[tuple[str, MarketCategory], SportMarketContract] = (
    _build_contracts()
)


@dataclass(frozen=True)
class CapabilityEvidence:
    """Resolver-supplied evidence for one (sport, market_category) cell."""

    sport: str
    market_category: MarketCategory
    # Strict milestone evidence flags:
    fitted_model_present: bool = False
    probability_generated: bool = False
    calibrated_certified: bool = False
    qualified_publishable: bool = False
    # Specialist ownership (must be exactly one when probability_generated=True):
    controlling_specialists: tuple[str, ...] = ()
    # Settlement & forward-evidence flags:
    settlement_adapter_ready: bool = False
    forward_evidence_sufficient: bool = False
    certification_replay_passed: bool = False
    # Verification flag: False means live evidence has not been verified yet.
    verified: bool = False
    # Optional cross-sport inventory status bridge (does not self-promote):
    inventory_status: CertificationStatus | None = None
    notes: tuple[str, ...] = ()
    can_execute: bool = CAN_EXECUTE


@dataclass(frozen=True)
class CapabilityAssessment:
    """Deterministic, fail-closed assessment for one (sport, market_category)."""

    sport: str
    market_category: MarketCategory
    achieved_milestone: MilestoneLevel
    milestone_rank: int
    controlling_specialist: str | None
    blockers: tuple[str, ...]
    contract: SportMarketContract
    verified: bool
    probability_publishable: bool
    inventory_status: CertificationStatus | None
    notes: tuple[str, ...]
    global_terminal_authority: str = GLOBAL_TERMINAL_REDUCER
    can_execute: bool = CAN_EXECUTE


def _normalize_sport(value: str) -> str:
    sport = normalize_team_event_sport(value)
    if sport not in AUDIT_SPORTS:
        raise ValueError(f"unsupported capability matrix sport: {sport}")
    return sport


def _normalize_market(value: str) -> MarketCategory:
    market = str(value or "").strip().upper()
    if market not in MARKET_CATEGORIES:
        raise ValueError(f"unsupported capability matrix market_category: {market}")
    return market  # type: ignore[return-value]


def assess(evidence: CapabilityEvidence) -> CapabilityAssessment:
    """Pure, deterministic assessment mapping evidence to the strict milestone ladder.

    Enforces:
    - ``can_execute=False`` invariant.
    - Strict monotone milestone ladder (no higher milestone without every lower one).
    - Exactly-one-controlling-specialist rule.
    - ``CROSS_MARKET_DERIVATION_FORBIDDEN`` for SPREAD_HANDICAP and TOTALS.
    - Fail-closed typed blockers.
    """
    if evidence.can_execute:
        raise ValueError("V17 capability matrix cannot grant execution authority")

    sport = _normalize_sport(evidence.sport)
    market = _normalize_market(evidence.market_category)
    contract = SPORT_MARKET_CONTRACTS[(sport, market)]

    specialists = tuple(
        s.strip() for s in evidence.controlling_specialists if str(s or "").strip()
    )
    blockers: list[str] = []

    if not evidence.verified:
        blockers.append("UNVERIFIED")

    # Exactly-one-controlling-specialist enforcement
    controlling_specialist: str | None = None
    specialist_valid = False
    if len(specialists) == 1:
        controlling_specialist = specialists[0]
        specialist_valid = True
    elif len(specialists) > 1:
        blockers.append("MULTIPLE_CONTROLLING_SPECIALISTS_FORBIDDEN")
    else:
        if (
            evidence.fitted_model_present
            or evidence.probability_generated
            or evidence.calibrated_certified
            or evidence.qualified_publishable
        ):
            blockers.append("CONTROLLING_SPECIALIST_MISSING")

    # Explicit CROSS_MARKET_DERIVATION_FORBIDDEN guard:
    # A spread/handicap or totals probability cannot be owned/derived by a
    # moneyline or outright-winner specialist.
    cross_market_violation = False
    if market in ("SPREAD_HANDICAP", "TOTALS"):
        if any(is_moneyline_specialist_id(s) for s in specialists):
            cross_market_violation = True
            blockers.append("CROSS_MARKET_DERIVATION_FORBIDDEN")

    # Detect non-monotone claims (higher milestone claimed while lower is missing)
    claimed_flags = (
        evidence.fitted_model_present,
        evidence.probability_generated,
        evidence.calibrated_certified,
        evidence.qualified_publishable,
    )
    seen_false = False
    for flag in claimed_flags:
        if not flag:
            seen_false = True
        elif seen_false:
            blockers.append("LADDER_MONOTONICITY_VIOLATION")
            break

    # Compute strict monotone ladder achievement
    achieved: MilestoneLevel = "NONE"

    if cross_market_violation:
        # Forbidden cross-market derivation fails closed to NONE.
        achieved = "NONE"
    elif not evidence.fitted_model_present:
        blockers.append("MODEL_BUILD_REQUIRED")
        achieved = "NONE"
    else:
        achieved = "FITTED_MODEL_PRESENT"

        if evidence.probability_generated and specialist_valid:
            achieved = "PROBABILITY_GENERATED"
        else:
            if not specialist_valid and "CONTROLLING_SPECIALIST_MISSING" not in blockers and "MULTIPLE_CONTROLLING_SPECIALISTS_FORBIDDEN" not in blockers:
                blockers.append("CONTROLLING_SPECIALIST_MISSING")

        if achieved == "PROBABILITY_GENERATED":
            if evidence.calibrated_certified and evidence.certification_replay_passed:
                achieved = "CALIBRATED_CERTIFIED"
            else:
                blockers.append("CERTIFICATION_REPLAY_REQUIRED")

        if achieved == "CALIBRATED_CERTIFIED":
            if not evidence.settlement_adapter_ready:
                blockers.append("SETTLEMENT_ADAPTER_REQUIRED")
            if not evidence.forward_evidence_sufficient:
                blockers.append("FORWARD_EVIDENCE_INSUFFICIENT")
            if (
                evidence.qualified_publishable
                and evidence.verified
                and evidence.settlement_adapter_ready
                and evidence.forward_evidence_sufficient
            ):
                achieved = "QUALIFIED_PUBLISHABLE"

    # Surface settlement/forward blockers even at lower rungs when not yet ready
    if achieved in ("FITTED_MODEL_PRESENT", "PROBABILITY_GENERATED"):
        if not evidence.settlement_adapter_ready:
            blockers.append("SETTLEMENT_ADAPTER_REQUIRED")
        if not evidence.forward_evidence_sufficient:
            blockers.append("FORWARD_EVIDENCE_INSUFFICIENT")

    deduped_blockers = tuple(sorted(set(blockers)))
    publishable = achieved == "QUALIFIED_PUBLISHABLE" and not deduped_blockers

    return CapabilityAssessment(
        sport=sport,
        market_category=market,
        achieved_milestone=achieved,
        milestone_rank=MILESTONE_RANK[achieved],
        controlling_specialist=controlling_specialist if not cross_market_violation else None,
        blockers=deduped_blockers,
        contract=contract,
        verified=evidence.verified,
        probability_publishable=publishable,
        inventory_status=evidence.inventory_status,
        notes=evidence.notes,
        global_terminal_authority=GLOBAL_TERMINAL_REDUCER,
        can_execute=CAN_EXECUTE,
    )


# Conservative static seed reproducing the Dec 2, 2026 audit table.
# NOT AUTHORITY: live capability evidence must come from runtime resolvers.
DEFAULT_AUDIT_EVIDENCE_SNAPSHOT: dict[tuple[str, MarketCategory], CapabilityEvidence] = {
    # NFL
    ("NFL", "PLAYER_PROPS"): CapabilityEvidence(
        sport="NFL",
        market_category="PLAYER_PROPS",
        fitted_model_present=True,
        probability_generated=True,
        controlling_specialists=("WOW_PROP_FITTED_MODEL_V1",),
        settlement_adapter_ready=True,
        forward_evidence_sufficient=False,
        certification_replay_passed=False,
        verified=False,
        inventory_status="READY_FOR_LIFECYCLE_REVIEW",
        notes=(
            "Audit: 1,312 IMMUTABLE_PREGAME_SETTLED rows in 7d = 678 all-time cohort theses, 47 settled;"
            " below PHASE_B_MIN_N per route.",
        ),
    ),
    ("NFL", "MONEYLINE"): CapabilityEvidence(
        sport="NFL",
        market_category="MONEYLINE",
        fitted_model_present=True,
        probability_generated=True,
        calibrated_certified=False,
        controlling_specialists=("wow.nfl-game-win-probability-expert",),
        settlement_adapter_ready=True,
        forward_evidence_sufficient=False,
        certification_replay_passed=False,
        verified=False,
        inventory_status="READY_FOR_LIFECYCLE_REVIEW",
        notes=("Runtime champion/calibrator promotion must be proven by live DB resolver.",),
    ),
    ("NFL", "SPREAD_HANDICAP"): CapabilityEvidence(
        sport="NFL",
        market_category="SPREAD_HANDICAP",
        fitted_model_present=True,
        probability_generated=False,
        calibrated_certified=False,
        controlling_specialists=("NFL_SPREAD_MARGIN_DISTRIBUTION_CHALLENGER_V1",),
        settlement_adapter_ready=False,
        forward_evidence_sufficient=False,
        certification_replay_passed=False,
        verified=False,
        inventory_status="CANDIDATE_ONLY",
        notes=("Class C challenger only; audit found no qualified spread receipts.",),
    ),
    ("NFL", "TOTALS"): CapabilityEvidence(
        sport="NFL",
        market_category="TOTALS",
        fitted_model_present=True,
        probability_generated=False,
        controlling_specialists=("wow.nfl-total-points-tiebreaker-specialist",),
        settlement_adapter_ready=False,
        forward_evidence_sufficient=False,
        certification_replay_passed=False,
        verified=False,
        inventory_status="CANDIDATE_ONLY",
        notes=("Tiebreaker/research challenger only; not a certified totals probability lane.",),
    ),
    # NBA
    ("NBA", "PLAYER_PROPS"): CapabilityEvidence(
        sport="NBA",
        market_category="PLAYER_PROPS",
        fitted_model_present=True,
        probability_generated=False,
        controlling_specialists=("wow.nba-player-prop-probability-expert",),
        settlement_adapter_ready=False,
        forward_evidence_sufficient=False,
        certification_replay_passed=False,
        verified=False,
        inventory_status="CANDIDATE_ONLY",
        notes=("Audit: 0 of 2 request rows evaluated; zero eligible settled calibration rows per category.",),
    ),
    ("NBA", "MONEYLINE"): CapabilityEvidence(
        sport="NBA",
        market_category="MONEYLINE",
        fitted_model_present=True,
        probability_generated=False,
        controlling_specialists=("wow.nba-game-win-probability-expert",),
        settlement_adapter_ready=False,
        forward_evidence_sufficient=False,
        certification_replay_passed=False,
        verified=False,
        inventory_status="CANDIDATE_ONLY",
        notes=("Champion promotion remains a runtime/database condition.",),
    ),
    ("NBA", "SPREAD_HANDICAP"): CapabilityEvidence(
        sport="NBA",
        market_category="SPREAD_HANDICAP",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("Margin challenger supports NBA in replay; no certified serving specialist.",),
    ),
    ("NBA", "TOTALS"): CapabilityEvidence(
        sport="NBA",
        market_category="TOTALS",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("No fitted NBA totals specialist.",),
    ),
    # NHL
    ("NHL", "PLAYER_PROPS"): CapabilityEvidence(
        sport="NHL",
        market_category="PLAYER_PROPS",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("No certified NHL player-prop specialist.",),
    ),
    ("NHL", "MONEYLINE"): CapabilityEvidence(
        sport="NHL",
        market_category="MONEYLINE",
        fitted_model_present=True,
        probability_generated=True,
        controlling_specialists=("NHL_GAME_WIN_PROBABILITY_EXPERT_V1",),
        settlement_adapter_ready=False,
        forward_evidence_sufficient=False,
        certification_replay_passed=False,
        verified=False,
        inventory_status="CANDIDATE_ONLY",
        notes=("Fitted chronological logistic specialist; server calibration/hydration unverified.",),
    ),
    ("NHL", "SPREAD_HANDICAP"): CapabilityEvidence(
        sport="NHL",
        market_category="SPREAD_HANDICAP",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("No fitted NHL puck-line/spread specialist.",),
    ),
    ("NHL", "TOTALS"): CapabilityEvidence(
        sport="NHL",
        market_category="TOTALS",
        fitted_model_present=True,
        probability_generated=False,
        controlling_specialists=("NHL_TOTAL_GOALS_POISSON_RESEARCH_V1",),
        settlement_adapter_ready=False,
        forward_evidence_sufficient=False,
        certification_replay_passed=False,
        verified=False,
        inventory_status="CANDIDATE_ONLY",
        notes=("Research challenger only; not a serving scorer or goalie-aware specialist.",),
    ),
    # NCAAF
    ("NCAAF", "PLAYER_PROPS"): CapabilityEvidence(
        sport="NCAAF",
        market_category="PLAYER_PROPS",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("Audit: 210/210 request rows MODEL_UNAVAILABLE; no NCAAF prop artifact registered.",),
    ),
    ("NCAAF", "MONEYLINE"): CapabilityEvidence(
        sport="NCAAF",
        market_category="MONEYLINE",
        fitted_model_present=False,
        controlling_specialists=("wow.ncaaf-game-win-probability-expert",),
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=(
            "Audit: 352 forward captures, 67 settlements, 0 rank-eligible; no row in"
            " wow_ncaaf_fitted_model_artifacts, so the artifact registry must be reconciled.",
        ),
    ),
    ("NCAAF", "SPREAD_HANDICAP"): CapabilityEvidence(
        sport="NCAAF",
        market_category="SPREAD_HANDICAP",
        fitted_model_present=True,
        probability_generated=False,
        controlling_specialists=("WOW_V17_SPREAD_MARGIN_DISTRIBUTION_CHALLENGER_V1",),
        settlement_adapter_ready=False,
        forward_evidence_sufficient=False,
        certification_replay_passed=False,
        verified=False,
        inventory_status="CANDIDATE_ONLY",
        notes=("Class C challenger; production canary fails with statement_timeout 57014 (#2663, fix in #2915).",),
    ),
    ("NCAAF", "TOTALS"): CapabilityEvidence(
        sport="NCAAF",
        market_category="TOTALS",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("No fitted NCAAF totals specialist.",),
    ),
    # NCAAB
    ("NCAAB", "PLAYER_PROPS"): CapabilityEvidence(
        sport="NCAAB",
        market_category="PLAYER_PROPS",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("No fitted NCAAB player-prop specialist.",),
    ),
    ("NCAAB", "MONEYLINE"): CapabilityEvidence(
        sport="NCAAB",
        market_category="MONEYLINE",
        fitted_model_present=False,
        controlling_specialists=("wow.ncaab-game-win-probability-expert",),
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=(
            "Audit: 1,336 forward captures, 241 settlements, 0 publishable;"
            " fitted moneyline certification not yet proven.",
        ),
    ),
    ("NCAAB", "SPREAD_HANDICAP"): CapabilityEvidence(
        sport="NCAAB",
        market_category="SPREAD_HANDICAP",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("No certified NCAAB spread specialist.",),
    ),
    ("NCAAB", "TOTALS"): CapabilityEvidence(
        sport="NCAAB",
        market_category="TOTALS",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("No fitted NCAAB totals specialist.",),
    ),
    # SOCCER
    ("SOCCER", "PLAYER_PROPS"): CapabilityEvidence(
        sport="SOCCER",
        market_category="PLAYER_PROPS",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("No fitted Soccer player-prop specialist.",),
    ),
    ("SOCCER", "MONEYLINE"): CapabilityEvidence(
        sport="SOCCER",
        market_category="MONEYLINE",
        fitted_model_present=True,
        probability_generated=True,
        controlling_specialists=("SOCCER_1X2_WIN_PROBABILITY_EXPERT_V1",),
        settlement_adapter_ready=False,
        forward_evidence_sufficient=False,
        certification_replay_passed=False,
        verified=False,
        inventory_status="CANDIDATE_ONLY",
        notes=("Audit: 39 forward captures, latest Nov 25 (stale), no settlement records.",),
    ),
    ("SOCCER", "SPREAD_HANDICAP"): CapabilityEvidence(
        sport="SOCCER",
        market_category="SPREAD_HANDICAP",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("Requires Asian/European handicap specialist; moneyline derivation forbidden.",),
    ),
    ("SOCCER", "TOTALS"): CapabilityEvidence(
        sport="SOCCER",
        market_category="TOTALS",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("Requires regulation-time goals distribution specialist; moneyline derivation forbidden.",),
    ),
    # TENNIS
    ("TENNIS", "PLAYER_PROPS"): CapabilityEvidence(
        sport="TENNIS",
        market_category="PLAYER_PROPS",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("No fitted Tennis player-prop specialist.",),
    ),
    ("TENNIS", "MONEYLINE"): CapabilityEvidence(
        sport="TENNIS",
        market_category="MONEYLINE",
        fitted_model_present=False,
        probability_generated=False,
        controlling_specialists=("TENNIS_MATCH_WIN_PROBABILITY_EXPERT_V1",),
        settlement_adapter_ready=False,
        forward_evidence_sufficient=False,
        certification_replay_passed=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=(
            "Specialist id declared in code only; audit found no tennis captures, predictions or"
            " request rows.",
        ),
    ),
    ("TENNIS", "SPREAD_HANDICAP"): CapabilityEvidence(
        sport="TENNIS",
        market_category="SPREAD_HANDICAP",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("Requires surface-aware games/sets handicap distribution & retirement settlement.",),
    ),
    ("TENNIS", "TOTALS"): CapabilityEvidence(
        sport="TENNIS",
        market_category="TOTALS",
        fitted_model_present=False,
        verified=False,
        inventory_status="MODEL_BUILD_REQUIRED",
        notes=("Requires surface-aware games/sets totals distribution & retirement settlement.",),
    ),
}


def build_capability_matrix(
    observations: Mapping[tuple[str, MarketCategory], CapabilityEvidence] | None = None,
    *,
    use_static_audit_seed: bool = False,
) -> dict[str, Any]:
    """Build the complete 7 x 4 capability matrix, never silently omitting a cell.

    By default, omitted cells evaluate as unverified empty evidence (fail-closed).
    Passing ``use_static_audit_seed=True`` seeds omitted cells from
    ``DEFAULT_AUDIT_EVIDENCE_SNAPSHOT`` for audit reporting only; the returned
    payload explicitly records ``static_snapshot_is_authority=False``.
    """
    obs: dict[tuple[str, MarketCategory], CapabilityEvidence] = {}
    for raw_key, evidence in (observations or {}).items():
        if not isinstance(raw_key, tuple) or len(raw_key) != 2:
            raise ValueError(f"invalid capability matrix observation key: {raw_key!r}")
        key_sport = _normalize_sport(raw_key[0])
        key_market = _normalize_market(raw_key[1])
        ev_sport = _normalize_sport(evidence.sport)
        ev_market = _normalize_market(evidence.market_category)
        if (key_sport, key_market) != (ev_sport, ev_market):
            raise ValueError(
                f"capability matrix observation key {(key_sport, key_market)!r} "
                f"does not match embedded evidence identity {(ev_sport, ev_market)!r}"
            )
        norm_key = (key_sport, key_market)
        if norm_key in obs:
            raise ValueError(f"duplicate normalized capability matrix observation key: {norm_key!r}")
        obs[norm_key] = evidence
    rows: list[dict[str, Any]] = []
    for sport in AUDIT_SPORTS:
        for market in MARKET_CATEGORIES:
            key = (sport, market)
            evidence = obs.get(key)
            if evidence is None:
                if use_static_audit_seed:
                    evidence = DEFAULT_AUDIT_EVIDENCE_SNAPSHOT[key]
                else:
                    evidence = CapabilityEvidence(sport=sport, market_category=market)
            rows.append(asdict(assess(evidence)))

    return {
        "matrix_contract_version": MATRIX_CONTRACT_VERSION,
        "sports": list(AUDIT_SPORTS),
        "market_categories": list(MARKET_CATEGORIES),
        "milestone_ladder": list(MILESTONE_LADDER),
        "cell_count": len(rows),
        "cells": rows,
        "static_snapshot_used": bool(use_static_audit_seed),
        "static_snapshot_is_authority": False,
        "live_evidence_required": True,
        "cross_market_derivation_allowed": False,
        "global_terminal_authority": GLOBAL_TERMINAL_REDUCER,
        "can_execute": CAN_EXECUTE,
        "dry_run_only": DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS,
    }


__all__ = [
    "AUDIT_SPORTS",
    "CAN_EXECUTE",
    "DEFAULT_AUDIT_EVIDENCE_SNAPSHOT",
    "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS",
    "GLOBAL_TERMINAL_REDUCER",
    "KNOWN_MONEYLINE_SPECIALIST_IDS",
    "KNOWN_TYPED_BLOCKERS",
    "MARKET_CATEGORIES",
    "MATRIX_CONTRACT_VERSION",
    "MILESTONE_LADDER",
    "MILESTONE_RANK",
    "SPORT_MARKET_CONTRACTS",
    "CapabilityAssessment",
    "CapabilityEvidence",
    "MarketCategory",
    "MilestoneLevel",
    "SportMarketContract",
    "TypedBlocker",
    "assess",
    "build_capability_matrix",
    "is_moneyline_specialist_id",
]
