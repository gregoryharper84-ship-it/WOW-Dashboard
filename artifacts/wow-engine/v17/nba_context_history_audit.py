"""Offline audit for the existing NBA PropLine history adapter.

Consumes independently authenticated page receipts and an independently
reconciled list of played event IDs. No networking, persistence, scoring,
source authorization or promotion. Pagination exhaustion alone is NOT proof
of complete season coverage. Never backdate late observations.
"""
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from math import isfinite
import re

SHOT_KEYS = ('FGM','FGA','FG3M','FG3A','FTM','FTA')
COMPONENTS = ('PTS','REB','AST')
ALLOWED_SEASON_TYPES = frozenset({'regular','cup_final','play_in','postseason'})
SHA = re.compile(r'^[a-f0-9]{64}$')


def utc(s):
    if not isinstance(s,str): raise ValueError('INVALID_CLOCK')
    t = datetime.fromisoformat(s.replace('Z','+00:00'))
    if t.utcoffset() is None: raise ValueError('INVALID_CLOCK')
    return t.astimezone(timezone.utc)


def count(v):
    if isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(v) or v<0 or int(v)!=v:
        raise ValueError('INVALID_COUNT')
    return int(v)


def audit_history(pages, *, player_id, season, season_types, event_start, decision_as_of,
                  expected_played_event_ids, reviewed_field_map, verified_receipt_digests):
    """Audits already captured pages. The caller must authenticate source bytes,
    receipt digests, expected event inventory and reviewed field map separately.
    This helper cannot confer source authority; it is not a trusted live loader.
    """
    out = {'status':'HOLD','missing':[], 'season_complete':False,'rows':[],
           'can_execute':False,'rank_eligible':False,'probability_publishable':False}
    try:
        cutoff, start=utc(decision_as_of),utc(event_start)
        if cutoff>=start: raise ValueError('NOT_PREGAME')
        if not isinstance(player_id,str) or not player_id.startswith('nba:') or not player_id[4:].isdigit(): raise ValueError('PLAYER_ID_INVALID')
        if not isinstance(season,str) or not re.fullmatch(r'\d{4}-\d{2}',season): raise ValueError('SEASON_INVALID')
        if not season_types or not set(season_types)<=ALLOWED_SEASON_TYPES: raise ValueError('SEASON_TYPE_INVALID')
        if not isinstance(pages,Sequence) or isinstance(pages,(str,bytes)) or not pages: raise ValueError('PAGES_MISSING')
        expected=list(expected_played_event_ids) if expected_played_event_ids is not None else None
        if expected is not None and (not expected or any(not isinstance(x,str) or not x for x in expected) or len(set(expected))!=len(expected)):
            raise ValueError('EXPECTED_EVENT_INVENTORY_INVALID')
        keys=(*COMPONENTS,*SHOT_KEYS,'MIN')
        if not isinstance(reviewed_field_map,Mapping) or set(reviewed_field_map)!=set(keys) or any(not isinstance(v,str) or not v for v in reviewed_field_map.values()) or len(set(reviewed_field_map.values()))!=len(keys):
            raise ValueError('REVIEWED_FIELD_MAP_REQUIRED')
        rows={}; cursor=None; seen_cursors=set(); seen_digests=set(); missing=set()
        for index,page in enumerate(pages):
            if not isinstance(page,Mapping): raise ValueError('PAGE_INVALID')
            digest=page.get('receipt_sha256'); observed=utc(page['observed_at'])
            if not isinstance(digest,str) or not SHA.fullmatch(digest) or digest not in verified_receipt_digests or digest in seen_digests: raise ValueError('RECEIPT_UNVERIFIED_OR_DUPLICATE')
            seen_digests.add(digest)
            if observed>cutoff: raise ValueError('LATE_PAGE')
            if page.get('player_id')!=player_id or page.get('season')!=season or set(page.get('season_types') or ())!=set(season_types): raise ValueError('PAGE_SCOPE_MISMATCH')
            if 'request_before' not in page or 'next_before' not in page or page.get('request_before')!=cursor or (index and cursor is None): raise ValueError('CURSOR_CHAIN_INVALID')
            games=page.get('games')
            if not isinstance(games,list): raise ValueError('GAME_LIST_INVALID')
            for game in games:
                gid=game.get('event_id'); tip=utc(game['commence_time'])
                # For historical finals, the page must have been captured after the historical tip and before decision.
                if not isinstance(gid,str) or not gid or gid in rows: raise ValueError('GAME_ID_INVALID_OR_DUPLICATE')
                if not tip<observed or tip>=cutoff or (cursor is not None and tip>=utc(cursor)): raise ValueError('HISTORY_NOT_PRIOR')
                if game.get('season')!=season or game.get('season_type') not in season_types or game.get('status')!='final': raise ValueError('GAME_SCOPE_OR_FINALITY_INVALID')
                stats=game.get('stats'); minutes=stats.get(reviewed_field_map['MIN']) if isinstance(stats,Mapping) else None
                if not isinstance(stats,Mapping) or isinstance(minutes,bool) or not isinstance(minutes,(int,float)) or not isfinite(minutes) or not 0<minutes<=70: raise ValueError('PLAYED_ROW_INVALID')
                components={k:count(stats[reviewed_field_map[k]]) for k in COMPONENTS}
                try:
                    shot={k:count(stats[reviewed_field_map[k]]) for k in SHOT_KEYS}
                    if not (0<=shot['FGM']-shot['FG3M']<=shot['FGA']-shot['FG3A'] and shot['FG3M']<=shot['FG3A'] and shot['FTM']<=shot['FTA'] and 2*(shot['FGM']-shot['FG3M'])+3*shot['FG3M']+shot['FTM']==components['PTS']): raise ValueError('SHOT_ARITHMETIC_INVALID')
                except (KeyError,ValueError):
                    shot=None; missing.add('SHOT_PROFILE_INCOMPLETE_OR_INVALID')
                rows[gid]={'game_id':gid,'commence_time':tip.isoformat(),'minutes':minutes,'components':components,'shot_profile':shot,'receipt_sha256':digest}
            cursor=page['next_before']
            if cursor is not None:
                c=utc(cursor)
                if not games or c>=cutoff or (page.get('request_before') is not None and c>=utc(page['request_before'])) or cursor in seen_cursors: raise ValueError('CURSOR_NOT_PROGRESSING')
                seen_cursors.add(cursor)
        if cursor is not None: missing.add('PAGINATION_INCOMPLETE')
        if expected is None: missing.add('INDEPENDENT_PLAYED_EVENT_INVENTORY_MISSING')
        elif set(rows)!=set(expected): missing.add('SEASON_EVENT_INVENTORY_MISMATCH')
        out['rows']=sorted(rows.values(),key=lambda r:(r['commence_time'],r['game_id']),reverse=True)
        out['season_complete']=not any(k in missing for k in ('PAGINATION_INCOMPLETE','INDEPENDENT_PLAYED_EVENT_INVENTORY_MISSING','SEASON_EVENT_INVENTORY_MISMATCH'))
        if len(rows)<10: missing.add('L10_INSUFFICIENT')
        out['missing']=sorted(missing)
        out['status']='RESEARCH_EVIDENCE_SHAPE_READY' if not missing else 'HOLD'
    except (ValueError,KeyError,TypeError,AttributeError,OverflowError) as exc:
        # Fixed diagnostic, not raw provider data or secret-bearing exceptions.
        out['missing']=['HISTORY_EVIDENCE_INVALID']; out['rows']=[]; out['season_complete']=False
    return out


def reconcile_history_snapshot(snapshot, packet, *, expected_player_id, official_start, decision_as_of):
    """Create an ephemeral research copy; never update a frozen evidence row.

    The trusted loader must independently bind the page digests, reviewed map,
    and played-game inventory to actual source receipts. No additional fetches.
    This adapter intentionally supports only the established PropLine namespace.
    """
    from copy import deepcopy
    from zoneinfo import ZoneInfo

    if not isinstance(packet, Mapping):
        raise ValueError('HISTORY_PACKET_REQUIRED')
    captured = utc(snapshot['captured_at'])
    if not captured <= utc(decision_as_of) < utc(official_start):
        raise ValueError('HISTORY_SNAPSHOT_CLOCK_INVALID')
    role = snapshot.get('role_status') or {}
    if (str(role.get('player_id')) != str(expected_player_id)
            or role.get('source') != 'PropLine NBA lineups + player game log + event odds'):
        raise ValueError('HISTORY_SOURCE_OR_PLAYER_MISMATCH')
    player_id = 'nba:' + str(expected_player_id).removeprefix('nba:')
    local_tip = utc(official_start).astimezone(ZoneInfo('America/New_York'))
    year = local_tip.year if local_tip.month >= 10 else local_tip.year - 1
    if packet['season'] != f'{year}-{(year+1)%100:02d}' or set(packet['season_types']) != ALLOWED_SEASON_TYPES:
        raise ValueError('HISTORY_FULL_CURRENT_SEASON_SCOPE_REQUIRED')
    pages = packet['pages']
    # All enrichment must have existed by the immutable original capture.
    audit = audit_history(pages, player_id=player_id, season=packet['season'],
        season_types=packet['season_types'], event_start=official_start,
        decision_as_of=snapshot['captured_at'],
        expected_played_event_ids=packet['expected_played_event_ids'],
        reviewed_field_map=packet['reviewed_field_map'],
        verified_receipt_digests=packet['verified_receipt_digests'])
    if audit['status'] != 'RESEARCH_EVIDENCE_SHAPE_READY':
        raise ValueError('HISTORY_AUDIT_INCOMPLETE')
    frozen = snapshot.get('box_score_log')
    if not isinstance(frozen, list) or len(frozen) != 10:
        raise ValueError('HISTORY_FROZEN_L10_REQUIRED')
    lookup = {'PROPLINE:' + r['game_id']: r for r in audit['rows'][:10]}
    seen = set()
    for row in frozen:
        gid = row['game_id']
        if gid in seen or gid not in lookup:
            raise ValueError('HISTORY_FROZEN_ID_MISMATCH')
        seen.add(gid)
        match = lookup[gid]
        if (row['components'] != match['components'] or row['minutes'] != match['minutes']
                or row['date'] != utc(match['commence_time']).date().isoformat()
                or (row.get('shot_profile') is not None and row['shot_profile'] != match['shot_profile'])):
            raise ValueError('HISTORY_FROZEN_VALUE_MISMATCH')
    result = deepcopy(snapshot)
    # Match the established producer's UTC-date convention. The extractor still
    # independently rejects ambiguous same-day historical results.
    result['box_score_log'] = [dict(game_id='PROPLINE:' + r['game_id'],
        date=utc(r['commence_time']).date().isoformat(), minutes=r['minutes'],
        components=r['components'], shot_profile=r['shot_profile']) for r in audit['rows']]
    at = max(utc(p['observed_at']) for p in pages).isoformat()
    result['source_timestamps']['CONTEXT_HISTORY_AUDIT'] = at
    coverage = dict(event_id=snapshot['event_id'], player_id=str(expected_player_id),
        source='AUDITED_PROPLINE_HISTORY_RESEARCH_ONLY', captured_at=at,
        values={'complete_current_season': True})
    return result, coverage
