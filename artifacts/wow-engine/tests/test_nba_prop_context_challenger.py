import copy
import json
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
import pytest
from v17.nba_prop_context_challenger import train_and_compare,score_context,digest,FEATURE_NAMES
from v17.nba_prop_context_runtime import inspect_research_context
from test_nba_prop_context_research import sample,run,ASOF,START


def make_report(i, event, at):
    # Fabricated only to exercise mechanics, never used for real predictive claims.
    w={'minutes_mean':28+i%8,'per_minute':{'PTS':.5+i%5*.1,'REB':.2,'AST':.12},'shot_profile':{'mean':{'TWO_PA':10+i%5,'THREE_PA':3,'FTA':4},'two_pt_pct':.55,'three_pt_pct':.33,'ft_pct':.75}}
    return {'version':'WOW-PROP-CONTEXT-001','event_id':event,'player_id':'1','stat_type':'PRA','exact_line':'30.5','decision_as_of':at,'missing':[],
            'windows':{k:copy.deepcopy(w) for k in ('L3','L5','L10','SEASON')},'context':{'team_script':{'projected_possessions':98+i%4,'projected_margin':-4+i%8,'projected_total':220},'opponent_adjusted':{'offensive_efficiency':113,'defensive_efficiency':112},'role_redistribution':{'projected_minutes':28+i%8,'usage':.24,'touches':60},'schedule':{'rest_days':2}},'can_execute':False,'probability_publishable':False,'rank_eligible':False}


def cohort(n=20):
    out=[]
    for i in range(n):
        start=datetime(2026,10,1,tzinfo=timezone.utc)+timedelta(days=i*2);at=(start-timedelta(hours=1)).isoformat(); event=f'NBA:{i+100:010d}';offer=f'offer-{i}'
        inc={'offer_id':offer,'event_id':event,'player_id':'1','stat_type':'PRA','line':30.5,'direction':'MORE','probability':.5,'recorded_at':at,'artifact_id':'fixture-incumbent','prediction_id':f'pred-{i}'}
        out.append({'event_id':event,'player_id':'1','stat_type':'PRA','line':30.5,'direction':'MORE','event_start':start.isoformat(),'as_of':at,'settled_at':(start+timedelta(hours=3)).isoformat(),'context':make_report(i,event,at),'outcome':{'PTS':16+i%5*3,'REB':7+i%3,'AST':4+i%2},'snapshot_sha256':'a'*64,'outcome_sha256':'b'*64,'evidence_class':'SYNTHETIC_FIXTURE','offer_id':offer,'incumbent_probability':.5,'incumbent_receipt':inc})
    return out


def fit(rows=None): return train_and_compare(cohort() if rows is None else rows,fixture_mode=True,min_events_per_split=2)


def test_fit_reloads_and_replays_untouched_predictions():
    rows=cohort();result=fit(rows);art=json.loads(json.dumps(result['artifact']));assert digest(art)==result['artifact_sha256']
    assert result['split_counts']=={'train':12,'residual':4,'test':4} and result['metrics']['paired_n']==4
    for row,p in zip(rows[-4:],result['paired_test']):
        x=score_context(art,row['context'],line=30.5,stat_type='PRA',direction='MORE',fixture_mode=True);assert x['raw_research_probability']==p['probability'];assert x['calibrated_probability'] is None and not x['probability_publishable']
    assert result['status']=='FIXTURE_ONLY' and result['certification_status']=='NOT_CERTIFIED'


def test_context_changes_component_distribution_and_side_complement():
    rows=cohort();art=fit(rows)['artifact'];r=rows[-1]['context'];s=copy.deepcopy(r);s['context']['role_redistribution']['projected_minutes']=44
    a=score_context(art,r,line=30.5,stat_type='PRA',direction='MORE',fixture_mode=True);b=score_context(art,s,line=30.5,stat_type='PRA',direction='MORE',fixture_mode=True);c=score_context(art,r,line=30.5,stat_type='PRA',direction='LESS',fixture_mode=True)
    assert a['component_means']!=b['component_means'];assert a['raw_research_probability']+c['raw_research_probability']==1


@pytest.mark.parametrize('reason', ['duplicate','missing','late_label','late_incumbent','wrong_context','mixed_route','wrong_incumbent','bad_digest','bad_percentage'])
def test_invalid_corpus_fails_closed(reason):
    rows=cohort();r=rows[0]
    if reason=='duplicate': rows.append(copy.deepcopy(r))
    if reason=='missing': r['context']['missing']=['SHOT_PROFILE_MISSING']
    if reason=='late_label': r['settled_at']=rows[13]['event_start']
    if reason=='late_incumbent': r['incumbent_receipt']['recorded_at']=r['event_start']
    if reason=='wrong_context': r['context']['player_id']='2'
    if reason=='wrong_incumbent': r['incumbent_receipt']['offer_id']='other'
    if reason=='bad_digest': r['snapshot_sha256']='x'
    if reason=='bad_percentage': r['context']['windows']['L3']['shot_profile']['ft_pct']=1.2
    if reason=='mixed_route': r['stat_type']=r['context']['stat_type']=r['incumbent_receipt']['stat_type']='POINTS'
    with pytest.raises(ValueError): fit(rows)


def test_empty_or_synthetic_cannot_be_real():
    with pytest.raises(ValueError,match='INSUFFICIENT'): fit([])
    with pytest.raises(ValueError,match='EVIDENCE_CLASS'): train_and_compare(cohort())


def test_route_and_authority_conflicts():
    rows=cohort();art=fit(rows)['artifact'];r=rows[0]['context']
    with pytest.raises(ValueError,match='ROUTE'): score_context(art,r,line=31.5,stat_type='PRA',direction='MORE',fixture_mode=True)
    art['probability_publishable']=True
    with pytest.raises(ValueError,match='AUTHORITY'): score_context(art,r,line=30.5,stat_type='PRA',direction='MORE',fixture_mode=True)


def rpc():
    e=sample();e.update(ok=True,code='PROP_EVIDENCE_READY',sport='NBA',player='Fixture Player',source_snapshot_id='fixture');return e


def test_rpc_seam_rejects_missing_official_tip_and_reports_missing_context():
    e=rpc();req=SimpleNamespace(event_id=e['event_id'],player=e['player'],stat_type=e['stat_type'],line=36.5)
    assert inspect_research_context(e,req,decision_as_of=ASOF)['missing']==['OFFICIAL_TIP_RECEIPT_MISSING_OR_INVALID']
    tip={'verification_status':'PASS','event_id':e['event_id'],'source_kind':'INDEPENDENT_OFFICIAL_SCHEDULE','official_start':START,'observed_at':ASOF}
    result=inspect_research_context(e,req,official_tip_receipt=tip,expected_player_id='1',decision_as_of=ASOF,availability_max_age_seconds=60)
    assert result['status']=='HOLD' and 'TEAM_SCRIPT_MISSING' in result['missing'] and result['context_report']['windows']['L10']['n']==10
    assert result['probability_publishable'] is False
    tip['observed_at']=START
    assert inspect_research_context(e,req,official_tip_receipt=tip,expected_player_id='1',decision_as_of=ASOF)['missing']==['CONTEXT_EVIDENCE_INVALID']


def test_synthetic_artifact_cannot_score_real_request():
    rows=cohort();art=fit(rows)['artifact']
    with pytest.raises(ValueError,match='EVIDENCE_CLASS'): score_context(art,rows[0]['context'],line=30.5,stat_type='PRA',direction='MORE')


def test_default_runtime_is_hold_and_source_failure_does_not_escape():
    from v17.nba_prop_context_runtime import evaluate_contextual_challenger
    e=rpc();req=SimpleNamespace(event_id=e['event_id'],player=e['player'],stat_type=e['stat_type'],line=36.5)
    assert evaluate_contextual_challenger(e,req,decision_as_of=ASOF)['missing']==['CONTEXT_SOURCE_ADAPTER_UNAVAILABLE']
    def fail(*a): raise RuntimeError('fixture failure')
    assert evaluate_contextual_challenger(e,req,decision_as_of=ASOF,trusted_context_loader=fail)['status']=='HOLD'


def test_retain_source_fields_without_changing_exact_stat():
    from v17.nba_prop_context_source import retain_boxscore_context
    s=sample();s.update(stat_type='POINTS',line='21.5')
    for row in s['box_score_log']:
        raw={**row['components'],**row['shot_profile']}
        context=retain_boxscore_context(raw)
        row['components']={'PTS':raw['PTS']};row.update(context)
        assert row['components']=={'PTS':raw['PTS']}
    report=run(s,expected_stat='POINTS',expected_line=21.5)
    assert report['windows']['L10']['shot_profile'] is not None
    assert report['windows']['L10']['mean']['PRA']>report['windows']['L10']['mean']['PTS']
    s['box_score_log'][0]['context_components']['PTS']+=1
    with pytest.raises(ValueError,match='CONTEXT_COMPONENT_CONFLICT'):run(s,expected_stat='POINTS',expected_line=21.5)


def test_absent_and_inconsistent_shots_not_fabricated():
    from v17.nba_prop_context_source import retain_boxscore_context
    raw={'PTS':20,'REB':9,'AST':5}
    assert set(retain_boxscore_context(raw))=={'context_components'}
    raw.update(FGM=1,FGA=10,FG3M=0,FG3A=2,FTM=0,FTA=0)
    assert 'shot_profile' not in retain_boxscore_context(raw)
    assert retain_boxscore_context({'PTS':20})=={}


def test_training_artifact_binds_full_cohort_and_is_order_invariant():
    rows=cohort();a=fit(rows);b=fit(list(reversed(rows)))
    assert a['artifact_sha256']==b['artifact_sha256']
    assert a['dataset_sha256']==a['artifact']['dataset_sha256']
    rows[-1]['outcome']['PTS']+=1
    c=fit(rows)
    assert c['dataset_sha256']!=a['dataset_sha256']
    assert c['artifact_sha256']!=a['artifact_sha256']
    # Test labels affect provenance/evaluation, not the fitted coefficients.
    assert c['artifact']['beta']==a['artifact']['beta']
    assert c['artifact']['joint_residuals']==a['artifact']['joint_residuals']


@pytest.mark.parametrize(('stat','keys'), [
    ('POINTS_REBOUNDS',('PTS','REB')),
    ('POINTS_ASSISTS',('PTS','AST')),
    ('REBOUNDS_ASSISTS',('REB','AST')),
])
def test_composite_fit_exact_outcome_replay_and_route_isolation(stat,keys):
    rows=cohort()
    for row in rows:
        row.update(stat_type=stat,line=20.5)
        row['context'].update(stat_type=stat,exact_line='20.5')
        row['incumbent_receipt'].update(stat_type=stat,line=20.5)
    fitted=fit(rows); artifact=fitted['artifact']
    assert artifact['stat_type']==stat
    for row, pair in zip(rows[-4:],fitted['paired_test']):
        assert pair['outcome']==int(sum(row['outcome'][k] for k in keys)>20.5)
        more=score_context(artifact,row['context'],line=20.5,stat_type=stat,direction='MORE',fixture_mode=True)
        less=score_context(artifact,row['context'],line=20.5,stat_type=stat,direction='LESS',fixture_mode=True)
        assert more['raw_research_probability']==pair['probability']
        assert more['raw_research_probability']+less['raw_research_probability']==pytest.approx(1)
        assert more['rank_eligible'] is False and more['calibrated_probability'] is None
        wrong=copy.deepcopy(row['context']); wrong['stat_type']='PRA'
        with pytest.raises(ValueError,match='ROUTE_MISMATCH'):
            score_context(artifact,wrong,line=20.5,stat_type='PRA',direction='MORE',fixture_mode=True)
