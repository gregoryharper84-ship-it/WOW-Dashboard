"""NFL winner research evidence gate; structural checks, never model inference."""
from datetime import datetime, timezone
from collections.abc import Mapping

CHECKS = (
    'offensive_reliability', 'defensive_efficiency', 'compressed_scoring',
    'qb_replacement', 'weather', 'special_teams', 'turnover_field_position',
    'rest_travel', 'personnel_matchups', 'favorite_failure', 'underdog_exploitation',
)
WINDOWS = ('season', 'l3', 'l5', 'l10')


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _time(value):
    try:
        dt = datetime.fromisoformat(_text(value).replace('Z', '+00:00'))
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else None
    except ValueError:
        return None


def audit_nfl_fragility(selection, *, event_id, home, away, selected_at):
    """Never qualify a sporting probability or flip a winner from these checks.

    Evidence receipts are caller-declared, not independently authenticated.
    UNKNOWN/CONTRADICTORY and absent data keep the shortlist on review.
    """
    data = selection.get('nfl_fragility_evidence')
    data = data if isinstance(data, Mapping) else {}
    freeze = _time(selected_at)
    warnings = []
    states = {}
    teams = {_text(home).casefold(), _text(away).casefold()}
    market = selection.get('market_context')
    market = market if isinstance(market, Mapping) else {}
    favorite = _text(market.get('favorite')).casefold()
    market_time = _time(market.get('as_of_utc'))
    market_valid = bool(freeze and market_time and market_time <= freeze and
                        (freeze-market_time).total_seconds() <= 3600 and favorite in teams)
    for name in CHECKS:
        row = data.get(name)
        row = row if isinstance(row, Mapping) else {}
        when = _time(row.get('available_to_user_at_utc'))
        participants = row.get('participants')
        state = _text(row.get('state')).upper()
        valid = (bool(event_id) and row.get('official_event_id') == event_id and
                 len(teams) == 2 and '' not in teams and
                 isinstance(participants, (list, tuple)) and len(participants) == 2 and
                 {_text(t).casefold() for t in participants} == teams and
                 bool(freeze and when and when <= freeze) and
                 bool(_text(row.get('source_receipt_id'))) and bool(_text(row.get('finding'))))
        if name in ('offensive_reliability', 'defensive_efficiency'):
            samples = row.get('team_window_samples')
            valid = valid and isinstance(samples, Mapping) and set(samples) == teams
            if valid:
                for sample in samples.values():
                    valid = valid and isinstance(sample, Mapping) and all(
                        type(sample.get(w)) is int and sample[w] > 0 and
                        (w == 'season' or sample[w] == min(int(w[1:]), sample['season']))
                        for w in WINDOWS)
        if name in ('favorite_failure', 'underdog_exploitation'):
            other = teams - {favorite}
            valid = valid and market_valid and len(other) == 1 and (
                _text(row.get('favorite')).casefold() == favorite and
                _text(row.get('underdog')).casefold() in other)
        states[name] = state if valid and state in ('SUPPORTED', 'NOT_SUPPORTED', 'UNKNOWN', 'CONTRADICTORY') else 'UNVERIFIED'
        if states[name] not in ('SUPPORTED', 'NOT_SUPPORTED'):
            warnings.append('NFL_FRAGILITY_EVIDENCE_REVIEW:' + name)
    if not market_valid:
        warnings.append('NFL_FRAGILITY_MARKET_ROLE_UNVERIFIED')
    vulnerability = states['favorite_failure'] == 'SUPPORTED'
    exploitation = states['underdog_exploitation'] == 'SUPPORTED'
    if vulnerability:
        warnings.append('NFL_FAVORITE_FAILURE_PATH_REVIEW')
    if states['compressed_scoring'] == 'SUPPORTED':
        warnings.append('NFL_COMPRESSED_SCORING_REVIEW')
    if states['offensive_reliability'] == 'NOT_SUPPORTED':
        warnings.append('NFL_OFFENSIVE_RELIABILITY_REVIEW')
    label = ('TWO_SIDED_UPSET_HYPOTHESIS' if vulnerability and exploitation else
             'FAVORITE_VULNERABILITY_ONLY' if vulnerability else 'UPSET_NOT_ESTABLISHED')
    return {'states': states, 'upset_research_class': label,
            'shortlist_review_required': bool(warnings), 'warnings': warnings,
            'provenance': 'CALLER_DECLARED_STRUCTURAL_ONLY',
            'qualified_upset_prediction': False, 'probability': None, 'can_execute': False}
