"""Synthetic adapter-to-native evaluator contract tests, not a fitted backtest."""
from dataclasses import replace
import pytest
from v17.underdog_upset_research import SPORTS
from v17.universal_sports_intelligence_research import SPORT_DOMAINS
from v17.upset_paired_replay_preflight import evaluate_upset_replay
from test_upset_paired_replay_preflight import fixture


def complete(event='E', sport='NBA', selection='D', result=1):
    m,r=fixture(event,selection)
    e=replace(m['identity'],sport=sport)
    m['identity']=r['identity']=r['market_role_receipt']['identity']=e
    t=r['trial']
    for z in t.values():
        # Explicit local outright test convention; no source-line coercion.
        z.update(sport=sport,line='NO_LINE',direction='WIN',partition='HOLDOUT')
    for key,checksum,p,lb in [('incumbent','a',.4,.3),('challenger','b',.55,.45)]:
        t[key].update(model_artifact_id=key,artifact_checksum=checksum*64,
                      training_cutoff_utc='2026-12-01T00:00:00Z',
                      latest_feature_available_utc='2026-12-13T17:59:00Z',
                      calibrated_probability=p,calibrated_lower_bound=lb)
    t['settlement'].update(settled_at_utc='2026-12-13T22:00:00Z',
                           result_status='FINAL',void_or_push=False,result=result)
    return m,r


def test_registry_exact_keys():
    assert SPORTS==frozenset(SPORT_DOMAINS)


@pytest.mark.parametrize('sport',sorted(SPORT_DOMAINS))
def test_native_accepts_complete_synthetic_pair(sport):
    m,r=complete(sport=sport)
    x=evaluate_upset_replay([m],[r])
    assert x['sporting_metrics']['eligible_unattested']==1
    assert x['underdog_metrics']['eligible_unattested']==1
    assert x['sporting_metrics']['incumbent_brier_unattested']==pytest.approx(.36)
    assert x['sporting_metrics']['challenger_brier_unattested']==pytest.approx(.2025)
    assert x['manifest_dispositions'][0]['sporting_status']=='SCORED_UNATTESTED_RESEARCH'
    assert x['sporting_metrics']['statistically_significant_superiority'] is None
    assert not x['promotion_authorized'] and not x['can_execute']


@pytest.mark.parametrize('record,change,status',[
    ('challenger',{'artifact_checksum':'a'*64},'REPLAY_FITTED_ARTIFACT_BYTES_NOT_DISTINCT'),
    ('challenger',{'latest_feature_available_utc':'2026-12-13T18:01:00Z'},'REPLAY_TIME_LEAKAGE_OR_MISMATCH'),
    ('challenger',{'calibrated_lower_bound':.9},'REPLAY_PROBABILITY_PACKAGE_INVALID'),
    ('settlement',{'void_or_push':True},'REPLAY_UNSETTLED_OR_VOID'),
])
def test_native_holds_propagate_to_manifest(record,change,status):
    m,r=complete();r['trial'][record].update(change)
    x=evaluate_upset_replay([m],[r]);d=x['manifest_dispositions'][0]
    assert d['evaluator_status']==d['reason']==status
    assert d['sporting_status']=='HELD_BY_EXISTING_EVALUATOR'
    assert x['sporting_metrics']['held']==x['underdog_metrics']['held']==1
    assert x['sporting_metrics']['incumbent_brier_unattested'] is None


def test_mixed_cohorts_missing_market_and_held_pair():
    a,ar=complete('A'); b,br=complete('B',selection='F',result=0)
    c,cr=complete('C');cr.pop('market_role_receipt')
    d,dr=complete('D');dr['trial']['settlement']['result_status']='PENDING'
    x=evaluate_upset_replay([a,b,c,d],[ar,br,cr,dr])
    assert x['input_indices_reconciled']==4
    assert x['sporting_metrics']['received']==4 and x['sporting_metrics']['eligible_unattested']==3
    assert x['underdog_metrics']['received']==2 and x['underdog_metrics']['eligible_unattested']==1
    assert x['favorite_metrics']['received']==1 and x['favorite_metrics']['eligible_unattested']==1
    assert x['manifest_dispositions'][2]['market_role']=='UNRESOLVED'
    assert x['manifest_dispositions'][2]['sporting_status']=='SCORED_UNATTESTED_RESEARCH'
    assert x['manifest_dispositions'][3]['sporting_status']=='HELD_BY_EXISTING_EVALUATOR'


def test_missing_native_disposition_fails_closed():
    m,r=complete()
    with pytest.raises(ValueError,match='UPSET_REPLAY_NATIVE_RESPONSE_INVALID'):
        evaluate_upset_replay([m],[r],evaluator=lambda trials,minimum_n: {'received':len(trials)})


@pytest.mark.parametrize('field,value', [('direction','LOSE'),('direction','MORE'),('line',0),('line',-1.5),('line',''),('direction',None),('line',None)])
def test_agreeing_non_outright_contract_cannot_enter_cohort(field,value):
    m,r=complete()
    for record in r['trial'].values():
        record[field]=value
    x=evaluate_upset_replay([m],[r]); d=x['manifest_dispositions'][0]
    assert d['reason']=='PAIR_OUTRIGHT_WIN_CONTRACT_MISMATCH'
    assert d['sporting_status']=='HELD'
    assert x['sporting_metrics']['received']==x['underdog_metrics']['received']==0


@pytest.mark.parametrize('record', ['incumbent','challenger','settlement'])
@pytest.mark.parametrize('field', ['line','direction'])
def test_missing_outright_contract_cannot_enter_cohort(record,field):
    m,r=complete(); del r['trial'][record][field]
    x=evaluate_upset_replay([m],[r]); d=x['manifest_dispositions'][0]
    assert d['reason']=='PAIR_OUTRIGHT_WIN_CONTRACT_MISMATCH'
    assert x['sporting_metrics']['received']==0


@pytest.mark.parametrize('record', ['incumbent','challenger','settlement'])
def test_mismatched_direction_never_forwarded(record):
    m,r=complete(); r['trial'][record]['direction']='MORE'
    x=evaluate_upset_replay([m],[r]); d=x['manifest_dispositions'][0]
    assert d['reason']=='PAIR_OUTRIGHT_WIN_CONTRACT_MISMATCH'
    assert d['evaluator_status'] is None
    assert x['sporting_metrics']['received']==0
