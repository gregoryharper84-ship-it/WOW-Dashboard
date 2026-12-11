import copy
import pytest
from v17.nba_prop_context_research import extract_context

ASOF='2026-12-08T23:30:00+00:00'
START='2026-12-09T00:00:00+00:00'

def sample():
    # Synthetic fixture, not an actual player's historical record.
    return {'event_id':'NBA:0022601229','captured_at':ASOF,'can_execute':False,'stat_type':'PRA','line':'36.5',
        'source_timestamps':{'LOG':ASOF},'role_status':{'player_id':'1','official_game_id':'0022601229','team':'ATL',
        'availability':{'basis':'CONFIRMED_STARTER','fresh':True,'athlete_id':'1','event_id':'0022601229','team':'ATL','captured_at':ASOF}},
        'box_score_log':[{'date':f'2026-11-{i+10:02d}','game_id':str(i+100),'minutes':30+i,
          'components':{'PTS':20+i,'REB':10,'AST':5+i},'shot_profile':{'FGM':7,'FGA':15,'FG3M':2,'FG3A':4,'FTM':4+i,'FTA':4+i}} for i in range(10)]}

def run(s, **kw):
    return extract_context(s, **({'expected_event_id':'NBA:0022601229','expected_player_id':'1','official_start':START,'decision_as_of':ASOF,'expected_stat':'PRA','expected_line':36.5}|kw))

def test_windows_and_scoring_identity():
    r=run(sample()); w=r['windows']['L5']; assert w['mean']['PTS']==27
    assert w['mean']['PRA']==49
    assert sum(w['shot_profile']['scoring_points'].values())==135
    assert w['covariance']['PTS_AST']>0
    assert r['windows']['SEASON'] is None
    assert r['probability_publishable'] is False and r['rank_eligible'] is False and r['can_execute'] is False
    assert all(x['probability'] is None for x in r['scenario_status'].values())

def test_missing_shots_stay_unknown():
    s=sample(); del s['box_score_log'][-1]['shot_profile']; r=run(s)
    assert r['windows']['L3']['shot_profile'] is None and 'L3_SHOT_PROFILE_MISSING' in r['missing']

def test_missing_role_does_not_get_promoted():
    s=sample(); s['role_status']['availability']['basis']='PROBABLE_STARTER'; assert 'CONFIRMED_AVAILABILITY_MISSING' in run(s)['missing']

@pytest.mark.parametrize('change', ['future_source','duplicate','current_event','same_day','bad_shots','bad_minutes','bad_player','bad_event','execute','future_context','wrong_context_player'])
def test_rejects_invalid_evidence(change):
    s=sample(); c={}
    if change=='future_source': s['source_timestamps']['LOG']=START
    if change=='duplicate': s['box_score_log'][1]['game_id']=s['box_score_log'][0]['game_id']
    if change=='current_event': s['box_score_log'][0]['game_id']='NBA:0022601229'
    if change=='same_day': s['box_score_log'][0]['date']='2026-12-08'
    if change=='bad_shots': s['box_score_log'][0]['shot_profile']['FTM']=0
    if change=='bad_minutes': s['box_score_log'][0]['minutes']=0
    if change=='bad_player': s['role_status']['player_id']='2'
    if change=='bad_event': s['event_id']='NBA:wrong'
    if change=='execute': s['can_execute']=True
    if change=='future_context': c={'team_script':{'event_id':'0022601229','source':'fixture','captured_at':START,'values':{}}}
    if change=='wrong_context_player': c={'role_redistribution':{'event_id':'0022601229','player_id':'2','source':'fixture','captured_at':ASOF,'values':{}}}
    with pytest.raises(ValueError): run(s,context=c)

def test_started_game_rejected():
    with pytest.raises(ValueError,match='NOT_PREGAME'): run(sample(),decision_as_of=START)

def test_later_scoring_requires_refresh():
    assert 'AVAILABILITY_FINAL_REFRESH_REQUIRED' in run(sample(),decision_as_of='2026-12-08T23:31:00+00:00')['missing']

def test_l10_never_imputed():
    s=sample(); s['box_score_log']=s['box_score_log'][:5]
    assert run(s)['windows']['L10'] is None

def test_conditional_minutes_and_role_sensitivity():
    def scenario(mins, p=1, r=1, a=1):
        return {'event_id':'0022601229','player_id':'1','source':'synthetic experiment','captured_at':ASOF,
                'values':{'minutes':mins,'PTS_rate_factor':p,'REB_rate_factor':r,'AST_rate_factor':a}}
    r=run(sample(),context={'scenarios':{'competitive':scenario(36),'blowout':scenario(24),
        'role_shift':scenario(36,p=.8,a=1.4)}})['scenario_status']
    assert r['competitive']['conditional_PRA']>r['blowout']['conditional_PRA']
    assert r['role_shift']['conditional_components']['PTS']<r['competitive']['conditional_components']['PTS']
    assert r['role_shift']['conditional_components']['AST']>r['competitive']['conditional_components']['AST']
    assert all(x['probability'] is None for x in r.values())

def test_explicit_availability_ttl_required():
    assert 'AVAILABILITY_FINAL_REFRESH_REQUIRED' in run(sample())['missing']
    assert 'AVAILABILITY_FINAL_REFRESH_REQUIRED' not in run(sample(),availability_max_age_seconds=60)['missing']

def test_prefixed_duplicate_rejected():
    s=sample(); s['box_score_log'][1]['game_id']='NBA:'+s['box_score_log'][0]['game_id']
    with pytest.raises(ValueError): run(s)

def test_incomplete_context_not_filled():
    c={'team_script':{'event_id':'0022601229','source':'fixture','captured_at':ASOF,'values':{'projected_total':215}}}
    r=run(sample(),context=c)
    assert 'TEAM_SCRIPT_INCOMPLETE' in r['missing'] and 'team_script' not in r['context']


def test_exact_market_identity():
    with pytest.raises(ValueError,match='MARKET_IDENTITY_MISMATCH'): run(sample(),expected_line=35.5)
    with pytest.raises(ValueError,match='MARKET_IDENTITY_MISMATCH'): run(sample(),expected_stat='POINTS')
    s=sample(); s['opportunity_ledger']={'quoted_offer':{'line':35.5}}
    with pytest.raises(ValueError,match='MARKET_QUOTE_MISMATCH'): run(s)

def test_points_scenario_is_not_pra():
    s=sample(); s.update(stat_type='POINTS',line='21.5')
    c={'scenarios':{'competitive':{'event_id':'0022601229','player_id':'1','source':'synthetic','captured_at':ASOF,
        'values':{'minutes':36,'PTS_rate_factor':1,'REB_rate_factor':1,'AST_rate_factor':1}}}}
    r=run(s,expected_stat='POINTS',expected_line=21.5,context=c)['scenario_status']['competitive']
    assert r['conditional_stat']==r['conditional_components']['PTS']
    assert r['distance_to_line']==r['conditional_stat']-21.5
    assert r['conditional_PRA']>r['conditional_stat']


@pytest.mark.parametrize(('stat','alias','keys'), [
    ('POINTS_REBOUNDS','PTS+REB',('PTS','REB')),
    ('POINTS_ASSISTS','PTS+AST',('PTS','AST')),
    ('REBOUNDS_ASSISTS','REB+AST',('REB','AST')),
])
def test_composite_scenario_uses_exact_components(stat, alias, keys):
    s=sample(); s.update(stat_type=stat,line='20.5')
    ctx={'scenarios':{'competitive':{'event_id':'0022601229','player_id':'1','source':'synthetic','captured_at':ASOF,
         'values':{'minutes':36,'PTS_rate_factor':1,'REB_rate_factor':1,'AST_rate_factor':1}}}}
    report=run(s,expected_stat=alias,expected_line=20.5,context=ctx)
    scenario=report['scenario_status']['competitive']
    assert report['stat_type']==stat
    assert scenario['conditional_stat']==sum(scenario['conditional_components'][k] for k in keys)
    assert scenario['distance_to_line']==scenario['conditional_stat']-20.5
    assert scenario['conditional_stat'] < scenario['conditional_PRA']
    assert report['rank_eligible'] is False and report['probability_publishable'] is False
    with pytest.raises(ValueError,match='MARKET_IDENTITY_MISMATCH'):
        run(s,expected_stat='PRA',expected_line=20.5)
