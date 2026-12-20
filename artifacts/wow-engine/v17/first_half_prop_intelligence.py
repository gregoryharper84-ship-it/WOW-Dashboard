"""V17 first-half prop research preflight. Research-only; never emits probability."""
from __future__ import annotations
from dataclasses import dataclass, asdict
import math
from typing import Any, Mapping
CAN_EXECUTE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
VERSION = "WOW_V17_FIRST_HALF_PROP_PREFLIGHT_V1"
POSTGAME = {"actual_result","actual_stat","settled_value","final_value","observed_outcome","live_current_value","in_game_value"}
def _present(v: Any) -> bool: return v is not None and v != "" and v != [] and v != {}
def _finite(v: Any) -> bool:
    try: return math.isfinite(float(v))
    except (TypeError, ValueError): return False
@dataclass(frozen=True)
class FirstHalfPreflight:
    status: str
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    evidence_completeness: float
    research_only: bool = True
    governed_probability: None = None
    calibrated_probability: None = None
    calibrated_lower_bound: None = None
    terminal_authority: str = TERMINAL_AUTHORITY
    can_execute: bool = CAN_EXECUTE
    version: str = VERSION
    def as_dict(self) -> dict[str, Any]: return asdict(self)
def evaluate_first_half_candidate(row: Mapping[str, Any]) -> FirstHalfPreflight:
    blockers, warnings = [], []
    status = str(row.get("event_status") or row.get("board_status") or "").strip().upper()
    if status in {"LIVE","STARTED","FINAL","FINISHED","SETTLED"}: blockers.append("FIRST_HALF_CANDIDATE_NOT_PREGAME")
    leaked = sorted(k for k in POSTGAME if _present(row.get(k)))
    if leaked: blockers.append("POSTGAME_FEATURE_LEAK:" + ",".join(leaked))
    period = str(row.get("period") or "").strip().upper().replace(" ","_")
    if period not in {"1H","FIRST_HALF","1ST_HALF"}: blockers.append("EXACT_FIRST_HALF_PERIOD_REQUIRED")
    if str(row.get("direction") or "").strip().upper() not in {"MORE","LESS"}: blockers.append("EXACT_DIRECTION_REQUIRED")
    if not _finite(row.get("exact_line",row.get("line"))): blockers.append("EXACT_MARKET_LINE_REQUIRED")
    for field, code in {"market_id":"CANONICAL_MARKET_IDENTITY_REQUIRED","stat_type":"CANONICAL_MARKET_IDENTITY_REQUIRED","event_id":"CANONICAL_EVENT_AND_PLAYER_ID_REQUIRED","player_id":"CANONICAL_EVENT_AND_PLAYER_ID_REQUIRED"}.items():
        if not _present(row.get(field)): blockers.append(code)
    required = {"pregame_as_of":"PREGAME_TIMESTAMP_REQUIRED","starting_qb_id":"STARTING_QB_ID_UNVERIFIED","starting_qb_status":"STARTING_QB_STATUS_UNVERIFIED","player_availability":"PLAYER_AVAILABILITY_UNVERIFIED","role_status":"PLAYER_ROLE_UNVERIFIED","expected_first_half_exposure":"FIRST_HALF_EXPOSURE_UNVERIFIED","first_half_opportunity_distribution":"FIRST_HALF_OPPORTUNITY_DISTRIBUTION_MISSING","game_script_scenarios":"GAME_SCRIPT_SCENARIOS_MISSING","exact_offer_source":"EXACT_OFFER_SOURCE_MISSING","exact_offer_timestamp":"EXACT_OFFER_TIMESTAMP_MISSING"}
    for field, code in required.items():
        if not _present(row.get(field)): blockers.append(code)
    if row.get("quarterback_changed") and not _present(row.get("qb_conditioned_distribution")): blockers.append("QB_CHANGE_REQUIRES_CONDITIONED_DISTRIBUTION")
    if row.get("role_changed") and not _present(row.get("role_conditioned_distribution")): blockers.append("ROLE_CHANGE_REQUIRES_CONDITIONED_DISTRIBUTION")
    if row.get("material_inactive") and not _present(row.get("workload_reallocation_evidence")): blockers.append("INACTIVE_REQUIRES_WORKLOAD_REALLOCATION_EVIDENCE")
    n = row.get("comparable_first_half_sample_n")
    if not _finite(n) or float(n) < 8: warnings.append("FIRST_HALF_COMPARABLE_SAMPLE_BELOW_8")
    stat = str(row.get("stat_type") or "").upper()
    if stat in {"RECEIVING_YARDS","RECEPTIONS","FIRST_HALF_RECEIVING_YARDS","FIRST_HALF_RECEPTIONS"} and not _present(row.get("route_participation")): blockers.append("ROUTE_PARTICIPATION_MISSING")
    if stat in {"PASSING_YARDS","FIRST_HALF_PASSING_YARDS"} and not _present(row.get("pass_attempt_scenarios")): blockers.append("FIRST_HALF_PASS_ATTEMPT_SCENARIOS_MISSING")
    if stat in {"RUSHING_YARDS","FIRST_HALF_RUSHING_YARDS"} and not _present(row.get("carry_target_scenarios")): blockers.append("FIRST_HALF_CARRY_SCENARIOS_MISSING")
    fields = list(required) + ["period","direction","exact_line","market_id","stat_type","event_id","player_id"]
    completeness = round(sum(_present(row.get(k)) for k in fields)/len(fields),4)
    blockers = tuple(dict.fromkeys(blockers))
    return FirstHalfPreflight("RESEARCH_REVIEWABLE_UNCERTIFIED" if not blockers else "RESEARCH_HOLD",blockers,tuple(dict.fromkeys(warnings)),completeness)
