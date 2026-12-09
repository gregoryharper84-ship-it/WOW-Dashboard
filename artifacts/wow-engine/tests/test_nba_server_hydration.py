from datetime import datetime, timezone, timedelta
from hashlib import sha256
import json
import pytest
from v17.nba_server_hydration import replay_scoreboard, assemble_hydration

NOW = datetime(2026,12,1,22,0,tzinfo=timezone.utc)
TIP = NOW + timedelta(hours=1)
PACKAGE = {'status':'PASS','sport':'NBA','official_event_id':'espn-401999999', 'home_team_id':'espn-1','away_team_id':'espn-2','event_start_time_utc':TIP.isoformat(),'features':{'x':1},'feature_audit':{}}

def raw(**changes):
    c = {'id':'401999999','date':TIP.isoformat(),'status':{'type':{'state':'pre','completed':False}},'competitors':[{'homeAway':'home','team':{'id':'1'}},{'homeAway':'away','team':{'id':'2'}}]}
    c.update(changes)
    return json.dumps({'events':[{'id':'401999999','date':TIP.isoformat(),'competitions':[c]}]}).encode()

def replay(body, **kw):
    return replay_scoreboard(body, expected_sha256=sha256(body).hexdigest(), package=PACKAGE, source_http_date=NOW.isoformat(), capture_time=NOW.isoformat(), freeze_time=(NOW+timedelta(seconds=1)).isoformat(), **kw)

def test_replay_exact_raw_and_identity():
    body=raw(); manifest, receipt=replay(body)
    assert manifest['raw_sha256']==sha256(body).hexdigest()
    assert receipt['status']=='RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS'
    assert receipt['independent_timestamp_attestation']=='NOT_ESTABLISHED'

@pytest.mark.parametrize('change',[{'id':'other'},{'date':(TIP+timedelta(minutes=1)).isoformat()},{'status':{'type':{'state':'in','completed':False}}},{'competitors':[{'homeAway':'home','team':{'id':'2'}},{'homeAway':'away','team':{'id':'1'}}]},{'competitors':[{'homeAway':'home','team':{'id':'1'}},{'homeAway':'home','team':{'id':'2'}}]}])
def test_identity_and_pregame_fail_closed(change):
    with pytest.raises(ValueError): replay(raw(**change))

def test_digest_mismatch():
    with pytest.raises(ValueError): replay_scoreboard(raw(),expected_sha256='0'*64,package=PACKAGE,source_http_date=NOW.isoformat(),capture_time=NOW.isoformat(),freeze_time=NOW.isoformat())

def test_duplicate_events():
    p=json.loads(raw());p['events']*=2
    with pytest.raises(ValueError): replay(json.dumps(p).encode())

def test_late_capture():
    with pytest.raises(ValueError): replay_scoreboard(raw(),expected_sha256=sha256(raw()).hexdigest(),package=PACKAGE,source_http_date=TIP.isoformat(),capture_time=TIP.isoformat(),freeze_time=TIP.isoformat())

def test_missing_authorization_never_calls_dependencies():
    def forbidden(*a,**k): pytest.fail('called unapproved dependency')
    assert assemble_hydration(None,None,source_authorized=False,load_capture=forbidden,build_features=forbidden,bind_features=forbidden,attest_features=forbidden) is None

def test_verified_attestation_required_and_no_lineup_promotion():
    body=raw(); cap={'body':body,'sha256':sha256(body).hexdigest(),'source_http_date':NOW.isoformat(),'capture_time':NOW.isoformat()}
    def bind(package,**kw): return {**package,'source_snapshot_id':'sha256:'+cap['sha256'],'feature_audit':{'source_replay_status':'RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS','timestamp_attestation':'NOT_ESTABLISHED'}}
    kwargs=dict(source_authorized=True,load_capture=lambda p:cap,build_features=lambda db,req:PACKAGE,bind_features=bind,clock=lambda:NOW+timedelta(seconds=2))
    from types import SimpleNamespace
    req = SimpleNamespace(official_event_id=PACKAGE["official_event_id"], event_start_time_utc=TIP.isoformat())
    assert assemble_hydration(None,req,attest_features=lambda *a,**k:a[1],**kwargs) is None
    def attest(db,p,**kw): return {**p,'feature_audit':{**p['feature_audit'],'timestamp_attestation':'VERIFIED','timestamp_attestation_id':'test-id','as_of':(NOW+timedelta(seconds=3)).isoformat()}}
    out=assemble_hydration(None,req,attest_features=attest,**kwargs)
    assert out['feature_package']['feature_audit']['server_owned'] is True
    assert out['lineup_evidence']['injury_report']['status']=='UNAVAILABLE'
    assert out['feature_package']['can_execute'] is False
    assert out['feature_package']['probability_publishable'] is False


def test_duplicate_json_key_rejected():
    body=raw().replace(b'"id": "401999999"', b'"id": "0", "id": "401999999"',1)
    with pytest.raises(ValueError): replay(body)


def test_dormant_entrypoint_without_grant():
    from v17.nba_server_hydration import hydrate_nba_features
    assert hydrate_nba_features(None,None,source_authorized=False,load_capture=None) is None


def _composition(req=None, *, package=PACKAGE, audit_override=None, result_override=None, now=NOW):
    from types import SimpleNamespace
    body = raw()
    cap = {'body':body, 'sha256':sha256(body).hexdigest(), 'source_http_date':NOW.isoformat(), 'capture_time':NOW.isoformat()}
    def bind(p, **kw):
        return {**p, 'source_snapshot_id':'sha256:'+cap['sha256'], 'feature_audit':{'source_replay_status':'RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS','timestamp_attestation':'NOT_ESTABLISHED'}}
    def attest(db,p):
        return {**p, 'feature_audit':{**p['feature_audit'],'timestamp_attestation':'VERIFIED','timestamp_attestation_id':'test-id','as_of':(now+timedelta(seconds=3)).isoformat(), **(audit_override or {})}, **(result_override or {})}
    req = req or SimpleNamespace(official_event_id=PACKAGE['official_event_id'], event_start_time_utc=TIP.isoformat())
    return assemble_hydration(None,req,source_authorized=True,load_capture=lambda p:cap,build_features=lambda db,req:package,bind_features=bind,attest_features=attest,clock=lambda:now+timedelta(seconds=2))


def test_requested_event_must_bind_to_canonical_package():
    from types import SimpleNamespace
    req = SimpleNamespace(official_event_id='espn-401999998',event_start_time_utc=TIP.isoformat())
    with pytest.raises(ValueError,match='NBA_CAPTURE_EVENT_IDENTITY_MISMATCH'):
        _composition(req)


def test_requested_tipoff_must_bind_to_canonical_package():
    from types import SimpleNamespace
    req = SimpleNamespace(official_event_id=PACKAGE['official_event_id'],event_start_time_utc=(TIP+timedelta(minutes=1)).isoformat())
    with pytest.raises(ValueError,match='NBA_CAPTURE_EVENT_IDENTITY_MISMATCH'):
        _composition(req)


@pytest.mark.parametrize('altered', [{'features':{'x':999}}, {'official_event_id':'espn-401999998'}, {'home_team_id':'espn-3'}, {'event_start_time_utc':(TIP+timedelta(minutes=1)).isoformat()}])
def test_attester_cannot_substitute_bound_payload(altered):
    assert _composition(result_override=altered) is None


def test_attester_cannot_modify_payload_in_place():
    from types import SimpleNamespace
    import copy
    package = copy.deepcopy(PACKAGE)
    body=raw(); cap={'body':body,'sha256':sha256(body).hexdigest(),'source_http_date':NOW.isoformat(),'capture_time':NOW.isoformat()}
    def bind(p,**kw):
        return {**p,'source_snapshot_id':'sha256:'+cap['sha256'],'feature_audit':{'source_replay_status':'RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS'}}
    def attest(db,p):
        p['features']['x']=999
        p['feature_audit'].update(timestamp_attestation='VERIFIED', timestamp_attestation_id='test-id',as_of=(NOW+timedelta(seconds=3)).isoformat())
        return p
    req=SimpleNamespace(official_event_id=PACKAGE['official_event_id'],event_start_time_utc=TIP.isoformat())
    assert assemble_hydration(None,req,source_authorized=True,load_capture=lambda p:cap,build_features=lambda db,req:package,bind_features=bind,attest_features=attest,clock=lambda:NOW+timedelta(seconds=2)) is None


def test_exact_receipt_replay_keeps_original_server_time():
    first = _composition()
    assert first is not None
    original = first['feature_package']['feature_audit']['as_of']
    retry = _composition(now=NOW+timedelta(minutes=5), audit_override={'as_of':original})
    assert retry is not None
    assert retry['feature_package']['feature_audit']['as_of'] == original
    assert retry['feature_package']['feature_audit']['timestamp_attestation_id'] == first['feature_package']['feature_audit']['timestamp_attestation_id']
    assert retry['feature_package']['can_execute'] is False
    assert retry['feature_package']['probability_publishable'] is False


@pytest.mark.parametrize('attested_at', [NOW-timedelta(seconds=1), TIP, TIP+timedelta(seconds=1)])
def test_replay_receipt_outside_capture_to_tipoff_window_rejected(attested_at):
    assert _composition(now=NOW+timedelta(minutes=5), audit_override={'as_of':attested_at.isoformat()}) is None


def test_replay_never_allows_post_tipoff_hydration():
    with pytest.raises(ValueError, match='NBA_FROZEN_SOURCE_NOT_PREGAME'):
        _composition(now=TIP, audit_override={'as_of':(NOW+timedelta(seconds=3)).isoformat()})


def test_replay_accepts_equivalent_uppercase_digest():
    body = raw()
    manifest, _ = replay_scoreboard(
        body, expected_sha256=sha256(body).hexdigest().upper(), package=PACKAGE,
        source_http_date=NOW.isoformat(), capture_time=NOW.isoformat(),
        freeze_time=NOW.isoformat(),
    )
    assert manifest['raw_sha256'] == sha256(body).hexdigest()


@pytest.mark.parametrize('capture', [None, [], {}, {'body': b'{}'}])
def test_missing_capture_never_binds_or_attests(capture):
    from types import SimpleNamespace
    req = SimpleNamespace(official_event_id=PACKAGE['official_event_id'], event_start_time_utc=TIP.isoformat())
    def forbidden(*args, **kwargs):
        pytest.fail('missing capture must never bind or attest')
    assert assemble_hydration(
        None, req, source_authorized=True, load_capture=lambda p: capture,
        build_features=lambda db, req: PACKAGE, bind_features=forbidden,
        attest_features=forbidden, clock=lambda: NOW,
    ) is None


@pytest.mark.parametrize('as_of', [None, '', 'not-a-date', '2026-12-01T22:00:03'])
def test_malformed_attestation_time_fails_closed(as_of):
    assert _composition(audit_override={'as_of': as_of}) is None


@pytest.mark.parametrize('audit', [None, [], 'VERIFIED'])
def test_non_mapping_attestation_audit_fails_closed(audit):
    assert _composition(result_override={'feature_audit': audit}) is None
