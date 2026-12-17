"""WOW-SI-20261130 SI-A: sport-agnostic dynamic opportunity contract.

Research/feature contract only. Does not publish probability, does not replace
any controlling specialist, and never invents missing inputs. True numeric
zero is distinct from missing/unavailable evidence.

can_execute=false. V17_TERMINAL_REDUCER remains sole terminal authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Mapping, Sequence

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"

MODEL_INPUTS_INSUFFICIENT = "MODEL_INPUTS_INSUFFICIENT"
OPPORTUNITY_INPUTS_READY = "OPPORTUNITY_INPUTS_READY"
CROSS_SPORT_CONTRACT_READY = "CROSS_SPORT_CONTRACT_READY"
CROSS_SPORT_CONTRACT_HOLD = "CROSS_SPORT_CONTRACT_HOLD"

CROSS_SPORT_OPPORTUNITY_SCHEMAS: dict[str, dict[str, Any]] = {
    "NBA": {
        "priority_tier": "P0",
        "required_metrics": ("minutes", "rotation", "usage", "potential_assists", "rebound_chances"),
        "supported_markets": ("PRA", "POINTS", "REBOUNDS", "ASSISTS", "THREE_POINTERS", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "PARTIAL_PREGAME_SNAPSHOTS_VERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SHADOW",
    },
    "WNBA": {
        "priority_tier": "P2",
        "required_metrics": ("minutes", "rotation", "usage", "potential_assists", "rebound_chances"),
        "supported_markets": ("PRA", "POINTS", "REBOUNDS", "ASSISTS", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_CORPUS",
    },
    "NFL": {
        "priority_tier": "P0",
        "required_metrics": ("snaps", "routes", "targets", "carries", "red_zone_usage"),
        "supported_markets": ("ANYTIME_TD", "RECEIVING_YARDS", "RUSHING_YARDS", "PASSING_YARDS", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "PREGAME_SNAPSHOTS_VERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SHADOW",
    },
    "NCAAF": {
        "priority_tier": "P1",
        "required_metrics": ("snaps", "routes", "targets", "carries", "red_zone_usage"),
        "supported_markets": ("ANYTIME_TD", "RECEIVING_YARDS", "RUSHING_YARDS", "PASSING_YARDS", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SETTLED",
    },
    "NHL": {
        "priority_tier": "P0",
        "required_metrics": ("ice_time", "line_assignments", "power_play_usage", "shot_attempts"),
        "supported_markets": ("POINTS", "ASSISTS", "SHOTS_ON_GOAL", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SETTLED",
    },
    "NCAAB": {
        "priority_tier": "P1",
        "required_metrics": ("rotation", "minutes_volatility", "pace", "foul_risk"),
        "supported_markets": ("PRA", "POINTS", "REBOUNDS", "ASSISTS", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SETTLED",
    },
    "MLB": {
        "priority_tier": "P2",
        "required_metrics": ("lineup_position", "plate_appearances", "pitch_count", "bullpen_exposure"),
        "supported_markets": ("PITCHER_STRIKEOUTS", "PITCHING_OUTS", "PLATE_APPEARANCES", "STRIKES_THROWN", "BALLS_THROWN", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "PREGAME_SNAPSHOTS_VERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_CORPUS",
    },
    "SOCCER": {
        "priority_tier": "P1",
        "required_metrics": ("starting_xi", "minutes", "tactical_roles", "set_pieces"),
        "supported_markets": ("SHOTS", "SHOTS_ON_TARGET", "ASSISTS", "GOALS", "OUTRIGHT_WINNER", "1X2", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SETTLED_1X2",
    },
    "TENNIS": {
        "priority_tier": "P2",
        "required_metrics": ("surface", "serve", "return_metrics", "match_duration"),
        "supported_markets": ("ACES", "GAMES_WON", "TOTAL_GAMES", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_CORPUS",
    },
    "GOLF": {
        "priority_tier": "P2",
        "required_metrics": ("course_fit", "conditions", "expected_rounds"),
        "supported_markets": ("BIRDIES_OR_BETTER", "ROUND_SCORE", "FINISHING_POSITION", "OUTRIGHT_WINNER"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
    },
    "MMA": {
        "priority_tier": "P2",
        "required_metrics": ("matchup_style", "pace", "expected_duration"),
        "supported_markets": ("SIGNIFICANT_STRIKES", "TAKEDOWNS", "FIGHT_MINUTES", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
    },
    "BOXING": {
        "priority_tier": "P2",
        "required_metrics": ("matchup_style", "pace", "expected_duration"),
        "supported_markets": ("PUNCHES_LANDED", "ROUNDS_FOUGHT", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
    },
}


def build_sport_opportunity_readiness_summary() -> dict[str, Any]:
    """Return the priority-tiered 12-sport opportunity intelligence readiness summary."""
    sports: dict[str, dict[str, Any]] = {}
    for sport, spec in CROSS_SPORT_OPPORTUNITY_SCHEMAS.items():
        sports[sport] = {
            "priority_tier": spec["priority_tier"],
            "schema_implemented": bool(spec["schema_implemented"]),
            "verified_source_coverage": spec["verified_source_coverage"],
            "team_event_source_coverage": spec["team_event_source_coverage"],
            "required_metrics": list(spec["required_metrics"]),
            "supported_markets": list(spec["supported_markets"]),
        }
    return {
        "sport_count": len(sports),
        "sports": sports,
        "can_execute": False,
        "probability_publishable": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }

_SPORT_ALIASES = {"PGA": "GOLF", "CBB": "NCAAB", "CFB": "NCAAF"}
_FRESHNESS_VALID = frozenset({"FRESH", "STALE", "EXPIRED", "UNKNOWN"})
_MISSINGNESS_VALID = frozenset({"COMPLETE", "PARTIAL_NON_CRITICAL", "MISSING_REQUIRED", "GENUINE_ZERO"})


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _is_hex64(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def validate_cross_sport_opportunity_contract(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate cross-sport opportunity intelligence under the shared fail-closed contract.

    Distinguishes implemented schema support from verified live source coverage,
    rejects contradictory/future information, and explicitly holds unsupported
    sports or markets. Research/feature contract only (can_execute=False).
    """
    body = payload if isinstance(payload, Mapping) else {}
    raw_sport = str(body.get("sport") or "").strip().upper()
    sport = _SPORT_ALIASES.get(raw_sport, raw_sport)
    spec = CROSS_SPORT_OPPORTUNITY_SCHEMAS.get(sport)
    blockers: list[str] = []

    if spec is None:
        return {
            "status": CROSS_SPORT_CONTRACT_HOLD,
            "sport": sport or None,
            "schema_implemented": False,
            "verified_source_coverage": "UNSUPPORTED_SPORT",
            "blockers": ["OPPORTUNITY_SPORT_UNSUPPORTED"],
            "probability_publishable": False,
            "can_execute": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }

    market = str(body.get("market_applicability") or "").strip().upper()
    if not market or market not in spec["supported_markets"]:
        blockers.append("OPPORTUNITY_MARKET_UNSUPPORTED")

    for req_str in ("participant_id", "event_id", "team_regime", "role_regime", "source_id"):
        if not str(body.get(req_str) or "").strip():
            blockers.append(f"OPPORTUNITY_MISSING:{req_str}")

    if not _is_hex64(body.get("source_provenance_sha256")):
        blockers.append("OPPORTUNITY_SOURCE_PROVENANCE_INVALID")
    if body.get("source_rights_authorized") is not True:
        blockers.append("OPPORTUNITY_SOURCE_RIGHTS_UNVERIFIED")

    observed = _parse_utc(body.get("observed_at_utc"))
    available = _parse_utc(body.get("available_at_utc"))
    cutoff = _parse_utc(body.get("forecast_cutoff_utc"))
    if observed is None or available is None or cutoff is None:
        blockers.append("OPPORTUNITY_TIMESTAMP_INVALID")
    else:
        if observed > available:
            blockers.append("OPPORTUNITY_CHRONOLOGY_CONTRADICTION")
        if observed > cutoff or available > cutoff:
            blockers.append("OPPORTUNITY_FUTURE_INFORMATION_REJECTED")

    freshness = str(body.get("freshness_status") or "").strip().upper()
    if freshness not in _FRESHNESS_VALID:
        blockers.append("OPPORTUNITY_FRESHNESS_INVALID")
    elif freshness in {"STALE", "EXPIRED"}:
        blockers.append(f"OPPORTUNITY_FRESHNESS_{freshness}")

    missingness = str(body.get("missingness_classification") or "").strip().upper()
    if missingness not in _MISSINGNESS_VALID:
        blockers.append("OPPORTUNITY_MISSINGNESS_CLASSIFICATION_INVALID")
    elif missingness == "MISSING_REQUIRED":
        blockers.append("OPPORTUNITY_REQUIRED_EVIDENCE_MISSING")

    uncertainty = body.get("uncertainty")
    if not isinstance(uncertainty, Mapping) or not uncertainty:
        blockers.append("OPPORTUNITY_UNCERTAINTY_MISSING")

    # Reject contradictory duplicate observations if caller supplies observation_records
    records = body.get("observation_records")
    if isinstance(records, Sequence) and not isinstance(records, (str, bytes)):
        seen_obs: dict[tuple[str, str], Any] = {}
        for rec in records:
            if not isinstance(rec, Mapping):
                blockers.append("OPPORTUNITY_RECORD_SHAPE_INVALID")
                continue
            key = (str(rec.get("participant_id") or "").strip(), str(rec.get("metric") or "").strip())
            val = rec.get("value")
            if key in seen_obs and seen_obs[key] != val:
                blockers.append(f"OPPORTUNITY_CONTRADICTORY_RECORD:{key[0]}:{key[1]}")
            seen_obs[key] = val

    metrics = body.get("sport_metrics")
    missing_metrics: list[str] = []
    if not isinstance(metrics, Mapping):
        missing_metrics = list(spec["required_metrics"])
        blockers.append("OPPORTUNITY_SPORT_METRICS_MISSING")
    else:
        for m in spec["required_metrics"]:
            if m not in metrics or metrics.get(m) is None:
                missing_metrics.append(m)
        if missing_metrics:
            blockers.extend(f"OPPORTUNITY_METRIC_MISSING:{m}" for m in missing_metrics)

    blockers = sorted(set(blockers))
    ready = not blockers
    return {
        "status": CROSS_SPORT_CONTRACT_READY if ready else CROSS_SPORT_CONTRACT_HOLD,
        "sport": sport,
        "market_applicability": market,
        "participant_id": str(body.get("participant_id") or "").strip() or None,
        "event_id": str(body.get("event_id") or "").strip() or None,
        "team_regime": str(body.get("team_regime") or "").strip() or None,
        "role_regime": str(body.get("role_regime") or "").strip() or None,
        "schema_implemented": True,
        "verified_source_coverage": spec["verified_source_coverage"],
        "required_metrics": list(spec["required_metrics"]),
        "missing_metrics": missing_metrics,
        "freshness_status": freshness or None,
        "missingness_classification": missingness or None,
        "blockers": blockers,
        "probability_publishable": False,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }

RequiredField = Literal[
    "role_state",
    "expected_minutes_or_workload",
    "lineup_state",
    "teammate_displacement",
]

REQUIRED_FIELDS: tuple[RequiredField, ...] = (
    "role_state",
    "expected_minutes_or_workload",
    "lineup_state",
    "teammate_displacement",
)


@dataclass(frozen=True)
class OpportunityField:
    name: RequiredField
    present: bool
    value: Any = None
    is_genuine_zero: bool = False
    source_digest: str | None = None


@dataclass(frozen=True)
class OpportunityAssessment:
    status: str
    missing_fields: tuple[str, ...]
    fields: tuple[OpportunityField, ...]
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "missing_fields": list(self.missing_fields),
            "fields": [
                {
                    "name": f.name,
                    "present": f.present,
                    "value": f.value,
                    "is_genuine_zero": f.is_genuine_zero,
                    "source_digest": f.source_digest,
                }
                for f in self.fields
            ],
            "can_execute": False,
        }


def _normalize_field(name: RequiredField, raw: Mapping[str, Any] | None) -> OpportunityField:
    if not isinstance(raw, Mapping):
        return OpportunityField(name=name, present=False)
    if "value" not in raw and "is_genuine_zero" not in raw:
        return OpportunityField(name=name, present=False)
    value = raw.get("value")
    is_zero = bool(raw.get("is_genuine_zero"))
    if value is None and not is_zero:
        return OpportunityField(name=name, present=False)
    digest = raw.get("source_digest")
    if digest is not None and (not isinstance(digest, str) or not digest.strip()):
        return OpportunityField(name=name, present=False)
    return OpportunityField(
        name=name,
        present=True,
        value=0 if is_zero and value is None else value,
        is_genuine_zero=is_zero or value == 0,
        source_digest=digest if isinstance(digest, str) else None,
    )


def assess_opportunity_inputs(payload: Mapping[str, Any] | None) -> OpportunityAssessment:
    """Fail closed when any required opportunity input is missing.

    A genuine zero (e.g. zero expected minutes after certified DNP evidence)
    is admissible. An omitted field or null without is_genuine_zero is not.
    """
    body = payload if isinstance(payload, Mapping) else {}
    fields = tuple(_normalize_field(name, body.get(name) if isinstance(body.get(name), Mapping) else None) for name in REQUIRED_FIELDS)
    missing = tuple(f.name for f in fields if not f.present)
    if missing:
        return OpportunityAssessment(
            status=MODEL_INPUTS_INSUFFICIENT,
            missing_fields=missing,
            fields=fields,
        )
    return OpportunityAssessment(
        status=OPPORTUNITY_INPUTS_READY,
        missing_fields=(),
        fields=fields,
    )


__all__ = [
    "CAN_EXECUTE",
    "PROBABILITY_PUBLISHABLE",
    "TERMINAL_AUTHORITY",
    "MODEL_INPUTS_INSUFFICIENT",
    "OPPORTUNITY_INPUTS_READY",
    "CROSS_SPORT_CONTRACT_READY",
    "CROSS_SPORT_CONTRACT_HOLD",
    "CROSS_SPORT_OPPORTUNITY_SCHEMAS",
    "REQUIRED_FIELDS",
    "OpportunityAssessment",
    "OpportunityField",
    "RequiredField",
    "assess_opportunity_inputs",
    "validate_cross_sport_opportunity_contract",
]
