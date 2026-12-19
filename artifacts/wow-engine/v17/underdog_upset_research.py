"""#2918 additive research classification; no model, market math or rank authority.

Only consumes structurally bound caller-supplied evidence. Receipt strings are
not authentication. Production integration must use existing trusted LLP
point-in-time verification and the existing market diagnostic, not this helper
as a substitute. Labels are hypotheses, not forecast or terminal statuses.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping

AXES = ('underdog_strength', 'favorite_vulnerability', 'matchup_exploitation',
        'volatility_dependence', 'outright_conversion')
STATES = frozenset(('SUPPORTED', 'NOT_SUPPORTED', 'UNKNOWN', 'CONTRADICTORY'))
SPORTS = frozenset(('NFL', 'NCAAF', 'NBA', 'NCAAB', 'WNBA', 'MLB', 'NHL',
                    'SOCCER', 'TENNIS', 'PGA', 'MMA', 'BOXING', 'CRICKET'))


def _text(x):
    return isinstance(x, str) and bool(x) and x == x.strip()


def _utc(x):
    if not isinstance(x, str):
        raise ValueError('time_invalid')
    t = datetime.fromisoformat(x.replace('Z', '+00:00'))
    if t.utcoffset() is None:
        raise ValueError('time_not_aware')
    return t.astimezone(timezone.utc)


@dataclass(frozen=True)
class EventIdentity:
    sport: str
    event_id: str
    market: str
    period: str
    settlement: str
    outcome_ids: tuple[str, ...]
    participant_ids: tuple[str, ...]
    outcome_space: str
    draw_id: str | None = None

    def valid(self):
        if not _text(self.sport) or self.sport not in SPORTS or self.market != 'OUTRIGHT_WINNER':
            return False
        if not all(_text(v) for v in (self.event_id, self.period, self.settlement)):
            return False
        if not isinstance(self.outcome_ids, tuple) or not isinstance(self.participant_ids, tuple):
            return False
        if not all(_text(v) for v in self.outcome_ids + self.participant_ids):
            return False
        outcomes, participants = set(self.outcome_ids), set(self.participant_ids)
        if len(outcomes) != len(self.outcome_ids) or len(participants) != len(self.participant_ids):
            return False
        if len(participants) < 2:
            return False
        if self.outcome_space == 'THREE_WAY':
            return (len(participants) == 2 and _text(self.draw_id) and self.draw_id not in participants
                    and outcomes == participants | {self.draw_id})
        if self.outcome_space == 'BINARY':
            return len(participants) == 2 and self.draw_id is None and outcomes == participants
        if self.outcome_space == 'FIELD':
            return self.draw_id is None and outcomes == participants
        return False


@dataclass(frozen=True)
class MarketRoleEvidence:
    identity: EventIdentity
    favorite_id: str
    selection_id: str
    role: str
    captured_at: str
    available_at: str
    receipt_id: str
    # Caller-declared only, independently checked upstream before integration.
    role_verified: bool


@dataclass(frozen=True)
class AxisEvidence:
    identity: EventIdentity
    favorite_id: str
    selection_id: str
    axis: str
    state: str
    available_at: str
    assessed_at: str
    receipt_id: str
    finding: str
    # Older source facts may remain relevant, but require explicit update-bound
    # revalidation evidence. These caller declarations are not authentication.
    revalidated_update_at: str | None = None
    revalidation_receipt_id: str | None = None


def classify_underdog_research(*, identity: EventIdentity, selection_id: str,
                                decision_at: str, event_start: str,
                                latest_material_update: str,
                                role: MarketRoleEvidence | None,
                                axes: Mapping[str, AxisEvidence]) -> dict:
    """Return separate market role and evidence class; never grant eligibility.

    A missing or contradictory axis is NOT negative evidence. A draw is not a
    participant upset. Multi-outcome markets require exact outcome identity.
    Existing upstream quote freshness, settlement, and receipt verification
    remain mandatory. This helper deliberately does not compute market value.
    """
    result = {
        'contract': 'V17_UNDERDOG_UPSET_RESEARCH_CANDIDATE_V1',
        'official_event_id': identity.event_id if isinstance(identity, EventIdentity) else None,
        'selection_id': selection_id,
        'market_role': 'UNRESOLVED',
        'upset_research_class': 'UNRESOLVED',
        'axis_states': {k: 'UNVERIFIED' for k in AXES},
        'axis_receipt_ids': {},
        'axis_revalidation_receipt_ids': {},
        'role_receipt_id': None,
        'market_value_status': 'SEPARATE_EXISTING_DIAGNOSTIC_REQUIRED',
        'reason_codes': [],
        'provenance': 'CALLER_DECLARED_STRUCTURAL_ONLY',
        'qualified_upset_prediction': False,
        'probability': None,
        'calibrated_lower_bound': None,
        'rank_eligible': False,
        'probability_mutated': False,
        'automatic_pick_promotion': False,
        'can_execute': False,
    }
    def hold(reason):
        result['reason_codes'].append(reason)
        return result
    if not isinstance(identity, EventIdentity) or not identity.valid() or selection_id not in identity.outcome_ids:
        return hold('RESEARCH_IDENTITY_UNRESOLVED')
    try:
        cutoff, start, update = map(_utc, (decision_at, event_start, latest_material_update))
    except (ValueError, TypeError, OverflowError):
        return hold('RESEARCH_CHRONOLOGY_INVALID')
    if cutoff >= start or update > cutoff:
        return hold('RESEARCH_NOT_CURRENT_PREGAME')
    if selection_id == identity.draw_id:
        result['market_role'] = 'DRAW_OUTCOME'
        result['upset_research_class'] = 'NOT_PARTICIPANT_UPSET'
        return result
    if (not isinstance(role, MarketRoleEvidence) or role.identity != identity
            or role.selection_id != selection_id or role.role_verified is not True
            or not _text(role.receipt_id) or role.favorite_id not in identity.outcome_ids):
        return hold('RESEARCH_MARKET_ROLE_UNVERIFIED')
    try:
        captured, available = map(_utc, (role.captured_at, role.available_at))
    except (ValueError, TypeError, OverflowError):
        return hold('RESEARCH_MARKET_ROLE_CHRONOLOGY_INVALID')
    if not update <= captured <= available <= cutoff:
        return hold('RESEARCH_MARKET_ROLE_STALE_OR_LATE')
    if role.role not in ('FAVORITE', 'UNDERDOG') or (role.role == 'FAVORITE') != (selection_id == role.favorite_id):
        return hold('RESEARCH_MARKET_ROLE_CONFLICT')
    result['market_role'] = role.role
    result['role_receipt_id'] = role.receipt_id
    if role.role == 'FAVORITE':
        result['upset_research_class'] = 'NOT_UNDERDOG'
        return result
    if role.favorite_id == identity.draw_id:
        return hold('RESEARCH_TEAM_FAVORITE_UNRESOLVED')
    if not isinstance(axes, Mapping) or set(axes) - set(AXES):
        return hold('RESEARCH_AXIS_SCHEMA_INVALID')
    for name in AXES:
        evidence = axes.get(name)
        if (not isinstance(evidence, AxisEvidence) or evidence.identity != identity
                or evidence.selection_id != selection_id or evidence.favorite_id != role.favorite_id
                or evidence.axis != name or not _text(evidence.state) or evidence.state not in STATES
                or not _text(evidence.receipt_id) or not _text(evidence.finding)):
            result['reason_codes'].append('RESEARCH_AXIS_UNVERIFIED:' + name)
            continue
        try:
            observed, assessed = map(_utc, (evidence.available_at, evidence.assessed_at))
        except (ValueError, TypeError, OverflowError):
            result['reason_codes'].append('RESEARCH_AXIS_CHRONOLOGY_INVALID:' + name)
            continue
        if not observed <= assessed <= cutoff or assessed < update:
            result['reason_codes'].append('RESEARCH_AXIS_STALE_OR_LATE:' + name)
            continue
        if observed < update:
            try:
                revalidated_update = _utc(evidence.revalidated_update_at)
            except (ValueError, TypeError, OverflowError):
                revalidated_update = None
            if revalidated_update != update or not _text(evidence.revalidation_receipt_id):
                result['reason_codes'].append('RESEARCH_AXIS_MATERIAL_UPDATE_REVALIDATION_REQUIRED:' + name)
                continue
            result['axis_revalidation_receipt_ids'][name] = evidence.revalidation_receipt_id
        result['axis_states'][name] = evidence.state
        result['axis_receipt_ids'][name] = evidence.receipt_id
    states = result['axis_states']
    if any(s not in ('SUPPORTED', 'NOT_SUPPORTED') for s in states.values()):
        return hold('RESEARCH_AXIS_EVIDENCE_INCOMPLETE_OR_CONFLICTED')
    dog, favorite, matchup, volatility, conversion = (states[a] == 'SUPPORTED' for a in AXES)
    if dog and favorite and matchup and conversion and not volatility:
        classification = 'TWO_SIDED_UPSET_HYPOTHESIS'
    elif dog and conversion and not volatility:
        classification = 'COMPETITIVE_UNDERDOG_HYPOTHESIS'
    elif volatility and conversion:
        classification = 'VOLATILITY_DEPENDENT_UPSET_HYPOTHESIS'
    elif favorite and not (dog and conversion):
        classification = 'FAVORITE_VULNERABILITY_ONLY'
    else:
        classification = 'OUTRIGHT_UPSET_HYPOTHESIS_NOT_ESTABLISHED'
    result['upset_research_class'] = classification
    return result
