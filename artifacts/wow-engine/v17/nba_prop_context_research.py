"""Research-only feature extraction for frozen NBA P/R/A evidence.

No scorer/promotion/ledger writes. Source adapters must supply actual evidence;
missing fields are not estimated. This is a challenger feature interface, not a
replacement for existing specialist or terminal reducer.
"""
from collections.abc import Mapping
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from itertools import combinations
from math import isfinite
from statistics import mean, covariance
from zoneinfo import ZoneInfo

from .nba_scalar_fitted_candidate import COMPONENTS_BY_STAT, canonical_stat

VERSION = 'WOW-PROP-CONTEXT-001'
COMPONENTS = ('PTS', 'REB', 'AST')
SHOT_KEYS = ('FGM', 'FGA', 'FG3M', 'FG3A', 'FTM', 'FTA')
CONTEXT_FIELDS = {
    'team_script': ('projected_possessions', 'projected_margin', 'projected_total'),
    'opponent_adjusted': ('offensive_efficiency', 'defensive_efficiency', 'position_matchup', 'shot_zone_defense'),
    'role_redistribution': ('projected_minutes', 'usage', 'touches', 'scoring_role', 'rebounding_role', 'creation_role', 'teammate_availability'),
    'schedule': ('rest_days', 'travel', 'schedule_density'),
    'shot_zones': ('shot_zone_attempts', 'shot_zone_conversion'),
    'season_coverage': ('complete_current_season',),
}
SCENARIOS = ('competitive', 'slow_pace', 'blowout', 'foul_trouble', 'overtime', 'late_fouling', 'role_shift', 'efficiency_regression')


def _ts(value):
    if not isinstance(value, str):
        raise ValueError('TIMESTAMP_INVALID')
    t = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if t.tzinfo is None or t.utcoffset() is None:
        raise ValueError('TIMESTAMP_INVALID')
    return t.astimezone(timezone.utc)


def _num(value, *, count=False):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError('NUMERIC_INVALID')
    n = float(value)
    if not isfinite(n) or n < 0 or (count and not n.is_integer()):
        raise ValueError('NUMERIC_INVALID')
    return n


def _event(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('EVENT_ID_INVALID')
    return value.removeprefix('NBA:')


def _line(value):
    try:
        if isinstance(value, bool):
            raise ValueError('LINE_INVALID')
        n = Decimal(str(value))
        if not n.is_finite() or n < 0:
            raise ValueError('LINE_INVALID')
        return n
    except (InvalidOperation, TypeError) as exc:
        raise ValueError('LINE_INVALID') from exc


def _shot(row):
    # Official raw-stat names only; never invent absent attempts or makes.
    raw = row.get('shot_profile')
    if not isinstance(raw, Mapping) or not all(k in raw for k in SHOT_KEYS):
        return None
    x = {k: _num(raw[k], count=True) for k in SHOT_KEYS}
    two_m, two_a = x['FGM'] - x['FG3M'], x['FGA'] - x['FG3A']
    if not (0 <= two_m <= two_a and x['FG3M'] <= x['FG3A'] and x['FTM'] <= x['FTA']):
        raise ValueError('SHOT_PROFILE_INCONSISTENT')
    if 2*two_m + 3*x['FG3M'] + x['FTM'] != row['components']['PTS']:
        raise ValueError('SHOT_POINTS_MISMATCH')
    return dict(TWO_PM=two_m, TWO_PA=two_a, THREE_PM=x['FG3M'], THREE_PA=x['FG3A'], FTM=x['FTM'], FTA=x['FTA'], FGA=x['FGA'])


def _window(rows):
    if not rows:
        return None
    minutes = sum(r['minutes'] for r in rows)
    vectors = {k: [r['components'][k] for r in rows] for k in COMPONENTS}
    pra = [sum(r['components'].values()) for r in rows]
    shots = [r['shot'] for r in rows]
    out = {'n': len(rows), 'minutes_mean': minutes/len(rows), 'mean': {**{k: mean(v) for k,v in vectors.items()}, 'PRA': mean(pra)},
           'per_minute': {**{k: sum(v)/minutes for k,v in vectors.items()}, 'PRA': sum(pra)/minutes},
           'covariance': {f'{a}_{b}': covariance(vectors[a], vectors[b]) for a,b in combinations(COMPONENTS,2)} if len(rows)>1 else None,
           'shot_profile': None}
    if all(s is not None for s in shots):
        totals = {k: sum(s[k] for s in shots) for k in shots[0]}
        out['shot_profile'] = {'mean': {k: v/len(rows) for k,v in totals.items()},
            'two_pt_pct': totals['TWO_PM']/totals['TWO_PA'] if totals['TWO_PA'] else None,
            'three_pt_pct': totals['THREE_PM']/totals['THREE_PA'] if totals['THREE_PA'] else None,
            'ft_pct': totals['FTM']/totals['FTA'] if totals['FTA'] else None,
            'ft_rate': totals['FTA']/totals['FGA'] if totals['FGA'] else None,
            'scoring_points': {'two': 2*totals['TWO_PM'], 'three': 3*totals['THREE_PM'], 'ft': totals['FTM']}}
    return out


def extract_context(snapshot, *, expected_event_id, expected_player_id, official_start, decision_as_of, expected_stat, expected_line, context=None, availability_max_age_seconds=None):
    """Read a frozen snapshot; caller must supply independent official event start.

    Historical date-only rows are accepted only if strictly before both local
    capture and event dates. This is descriptive research, not a backtest-ready
    proof of when each historical result became available.
    """
    start, asof, captured = map(_ts, (official_start, decision_as_of, snapshot['captured_at']))
    if not captured <= asof < start:
        raise ValueError('NOT_PREGAME')
    if _event(snapshot['event_id']) != _event(expected_event_id):
        raise ValueError('EVENT_MISMATCH')
    try:
        stat = canonical_stat(expected_stat)
    except ValueError as exc:
        raise ValueError('STAT_UNSUPPORTED') from exc
    try:
        snapshot_stat = canonical_stat(snapshot.get('stat_type'))
    except ValueError as exc:
        raise ValueError('MARKET_IDENTITY_MISMATCH') from exc
    if snapshot_stat != stat or _line(snapshot.get('line')) != _line(expected_line):
        raise ValueError('MARKET_IDENTITY_MISMATCH')
    quote = (snapshot.get('opportunity_ledger') or {}).get('quoted_offer')
    if isinstance(quote, Mapping) and _line(quote.get('line')) != _line(expected_line):
        raise ValueError('MARKET_QUOTE_MISMATCH')
    role = snapshot.get('role_status') or {}
    if str(role.get('player_id')) != str(expected_player_id) or _event(role.get('official_game_id')) != _event(expected_event_id):
        raise ValueError('PLAYER_OR_ROLE_EVENT_MISMATCH')
    if snapshot.get('can_execute') is not False:
        raise ValueError('EXECUTION_FLAG_INVALID')
    clocks = snapshot.get('source_timestamps') or {}
    if not clocks or any(_ts(t) > captured for t in clocks.values()):
        raise ValueError('SOURCE_CLOCK_INVALID')
    cutoff = min(start.astimezone(ZoneInfo('America/New_York')).date(), captured.astimezone(ZoneInfo('America/New_York')).date())
    seen, rows = set(), []
    for r in snapshot.get('box_score_log') or []:
        d = date.fromisoformat(r['date']); gid = r['game_id']
        if d >= cutoff or not isinstance(gid, str) or not gid or _event(gid) in seen or _event(gid) == _event(expected_event_id):
            raise ValueError('HISTORY_CUTOFF_OR_ID_INVALID')
        seen.add(_event(gid))
        mins = _num(r['minutes'])
        if not 0 < mins <= 70:
            raise ValueError('MINUTES_INVALID')
        exact = r['components']
        raw = r.get('context_components', exact)
        comp = {k: _num(raw[k], count=True) for k in COMPONENTS}
        if any(k in exact and _num(exact[k],count=True)!=comp[k] for k in COMPONENTS):
            raise ValueError('CONTEXT_COMPONENT_CONFLICT')
        rows.append(dict(date=d, game_id=gid, minutes=mins, components=comp, shot=_shot(dict(r, components=comp))))
    rows.sort(key=lambda r: (r['date'], r['game_id']), reverse=True)
    windows = {f'L{n}': _window(rows[:n]) if len(rows)>=n else None for n in (3,5,10)}
    missing = []
    for k,v in windows.items():
        if v is None: missing.append(k+'_INSUFFICIENT')
        elif v['shot_profile'] is None: missing.append(k+'_SHOT_PROFILE_MISSING')
    avail = role.get('availability') or {}
    if avail.get('basis') != 'CONFIRMED_STARTER' or avail.get('fresh') is not True:
        missing.append('CONFIRMED_AVAILABILITY_MISSING')
    else:
        if (_event(avail.get('event_id')) != _event(expected_event_id) or str(avail.get('athlete_id')) != str(expected_player_id)
                or avail.get('team') != role.get('team') or _ts(avail['captured_at']) > captured):
            raise ValueError('AVAILABILITY_ID_OR_CLOCK_INVALID')
        # A frozen confirmation is not proof of freshness at a later scoring time.
        age = (asof - _ts(avail['captured_at'])).total_seconds()
        if availability_max_age_seconds is None or age > _num(availability_max_age_seconds):
            missing.append('AVAILABILITY_FINAL_REFRESH_REQUIRED')
    context = context or {}
    supplied = {}
    for group, fields in CONTEXT_FIELDS.items():
        record = context.get(group)
        if not isinstance(record, Mapping):
            missing.append(group.upper()+'_MISSING'); continue
        if (_event(record.get('event_id')) != _event(expected_event_id) or not record.get('source')
                or _ts(record['captured_at']) > asof):
            raise ValueError('CONTEXT_ID_OR_CLOCK_INVALID')
        if group in ('role_redistribution','shot_zones','season_coverage') and str(record.get('player_id')) != str(expected_player_id):
            raise ValueError('CONTEXT_PLAYER_MISMATCH')
        values = record.get('values') or {}
        if not all(k in values and values[k] is not None for k in fields):
            missing.append(group.upper()+'_INCOMPLETE'); continue
        if group == 'season_coverage' and values['complete_current_season'] is not True:
            missing.append('SEASON_COVERAGE_INCOMPLETE'); continue
        supplied[group] = {k: values[k] for k in fields}
    # Never label a finite recent sample the season baseline without an explicit
    # complete-season attestation from the source adapter.
    windows['SEASON'] = _window(rows) if 'season_coverage' in supplied else None
    scenario_output = {}
    scenario_inputs = context.get('scenarios') or {}
    for scenario in SCENARIOS:
        record = scenario_inputs.get(scenario)
        result = {'status': 'UNWEIGHTED_NOT_FITTED', 'probability': None, 'conditional_PRA': None, 'conditional_stat': None, 'distance_to_line': None}
        if record is not None:
            if (_event(record.get('event_id')) != _event(expected_event_id)
                    or str(record.get('player_id')) != str(expected_player_id)
                    or not record.get('source') or _ts(record['captured_at']) > asof):
                raise ValueError('SCENARIO_ID_OR_CLOCK_INVALID')
            values = record.get('values') or {}
            # Explicit analyst/experiment inputs only: minutes and separate
            # opportunity-rate adjustments. Never synthesize a scenario weight.
            if windows['L10'] and all(k in values for k in ('minutes', 'PTS_rate_factor', 'REB_rate_factor', 'AST_rate_factor')):
                mins = _num(values['minutes'])
                if mins > 70:
                    raise ValueError('SCENARIO_MINUTES_INVALID')
                conditional = {k: windows['L10']['per_minute'][k]*mins*_num(values[k+'_rate_factor']) for k in COMPONENTS}
                component_keys = {'points':'PTS','rebounds':'REB','assists':'AST'}
                conditional_stat = sum(conditional[component_keys[k]] for k in COMPONENTS_BY_STAT[stat])
                result.update(status='CONDITIONAL_SENSITIVITY_ONLY', conditional_components=conditional,
                              conditional_PRA=sum(conditional.values()), conditional_stat=conditional_stat,
                              distance_to_line=conditional_stat-float(_line(expected_line)), source=record['source'])
        if result['conditional_PRA'] is None:
            missing.append('SCENARIO_'+scenario.upper()+'_UNSPECIFIED')
        scenario_output[scenario] = result
    return {'version': VERSION, 'event_id': expected_event_id, 'player_id': expected_player_id,
            'decision_as_of': asof.isoformat(), 'stat_type': stat, 'exact_line': str(_line(expected_line)), 'windows': windows, 'context': supplied,
            'scenario_status': scenario_output, 'missing': sorted(set(missing + list(snapshot.get('blockers') or []))),
            'status': 'RESEARCH_ONLY', 'probability_publishable': False, 'rank_eligible': False, 'can_execute': False}
