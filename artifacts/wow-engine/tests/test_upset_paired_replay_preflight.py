from copy import deepcopy
import pytest
from v17.underdog_upset_research import EventIdentity
from v17.upset_paired_replay_preflight import prepare_upset_replay,evaluate_upset_replay


def fixture(event='E', selection='D', favorite='F'):
    e=EventIdentity('NBA',event,'OUTRIGHT_WINNER','FULL_GAME','OT_INCLUDED',('D','F'),('D','F'),'BINARY')
    t='2026-12-13T18:00:00Z'; start='2026-12-13T19:00:00Z'
    m=dict(identity=e,selection_id=selection,cutoff=t,event_start=start,manifest_frozen_at='2026-12-13T17:00:00Z',manifest_receipt_id='M')
    z=dict(sport='NBA',event_id=event,market='OUTRIGHT_WINNER',period='FULL_GAME',selection=selection,settlement_basis='OT_INCLUDED',line='NO_LINE',direction='WIN',event_start_utc=start,forecast_asof_utc=t)
    r=dict(identity=e,selection_id=selection,trial=dict(incumbent=dict(z,immutable_prediction_id='I'+event),challenger=dict(z,immutable_prediction_id='C'+event),settlement=z.copy()),market_role_receipt=dict(identity=e,selection_id=selection,favorite_id=favorite,captured_at='2026-12-13T17:59:00Z',available_at=t,quote_gate_pass=True,receipt_id='Q'+event,role='FAVORITE' if selection==favorite else 'UNDERDOG',no_vig_selection_probability=.4))
    return m,r


def test_cohorts_and_delegate():
    m,r=fixture(); m2,r2=fixture('E2','F'); calls=[]
    def spy(trials,minimum_n):
        calls.append((len(trials),minimum_n))
        return {'received':len(trials),'eligible_unattested':len(trials),'held':0,
                'input_provenance_attested':False,'probability_publishable':False,'can_execute':False,
                'rows':[dict(row_index=i,status='REPLAY_CANDIDATE_UNVERIFIED',input_provenance_attested=False,model_probability_publishable=False,can_execute=False) for i in range(len(trials))]}
    x=evaluate_upset_replay([m,m2],[r,r2],evaluator=spy)
    assert calls==[(2,30),(1,30),(1,30)] and x['input_indices_reconciled']==2 and not x['promotion_authorized']

@pytest.mark.parametrize('mutate,reason',[
    (lambda m,r:r['trial']['challenger'].update(forecast_asof_utc='2026-12-13T18:01:00Z'),'PAIR_FORECAST_CUTOFF_MISMATCH'),
    (lambda m,r:r['trial']['settlement'].update(settlement_basis='REGULATION'),'PAIR_IDENTITY_OR_SETTLEMENT_MISMATCH'),
    (lambda m,r:m.update(manifest_frozen_at='2026-12-13T18:01:00Z'),'MANIFEST_SELECTION_OR_CHRONOLOGY_INVALID'),
    (lambda m,r:r['trial']['challenger'].update(immutable_prediction_id='IE'),'PAIR_RECEIPT_MISSING_OR_REUSED'),
    (lambda m,r:r.update(selection_id='F'),'EXACT_EVENT_OR_SELECTION_MISMATCH'),
])
def test_invalid_pair(mutate,reason):
    m,r=fixture(); mutate(m,r); x=prepare_upset_replay([m],[r]); assert not x['sporting_trials'] and x['manifest_dispositions'][0]['reason']==reason

@pytest.mark.parametrize('change',[None,{'captured_at':'2026-12-13T17:44:59Z'},{'available_at':'2026-12-13T18:01:00Z'},{'role':'FAVORITE'},{'quote_gate_pass':False},{'favorite_id':'DRAW'},{'no_vig_selection_probability':True}])
def test_market_failure_preserves_sporting(change):
    m,r=fixture()
    if change is None:r.pop('market_role_receipt')
    else:r['market_role_receipt'].update(change)
    x=prepare_upset_replay([m],[r]); assert len(x['sporting_trials'])==1 and not x['underdog_trials'] and not x['favorite_trials']


def test_duplicate_manifest_and_extra_conservation():
    m,r=fixture(); _,extra=fixture('E2'); x=prepare_upset_replay([m,m],[r,extra]); assert not x['sporting_trials'] and x['input_indices_reconciled']==2 and len(x['manifest_dispositions'])==2 and len(x['extra_inputs'])==2 and all(not d['input_indices'] for d in x['manifest_dispositions'])


def test_duplicate_inputs_not_first_wins():
    m,r=fixture(); x=prepare_upset_replay([m],[r,deepcopy(r)]); assert not x['sporting_trials'] and x['input_indices_reconciled']==2


def test_global_reused_receipts():
    m,r=fixture(); m2,r2=fixture('E2'); r2['trial']['incumbent']['immutable_prediction_id']='IE'; x=prepare_upset_replay([m,m2],[r,r2]); assert not x['sporting_trials']


def test_missing_input_retained():
    m,_=fixture(); x=prepare_upset_replay([m],[]); assert x['manifest_dispositions'][0]['reason']=='MANIFEST_EVENT_MISSING'


def test_draw_excluded_as_selected_participant():
    m,r=fixture(); e=EventIdentity('SOCCER','E','OUTRIGHT_WINNER','REGULATION','1X2',('D','F','DRAW'),('D','F'),'THREE_WAY','DRAW'); m.update(identity=e,selection_id='DRAW');r.update(identity=e,selection_id='DRAW'); x=prepare_upset_replay([m],[r]);assert not x['sporting_trials']
