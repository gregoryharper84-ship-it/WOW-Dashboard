"""Owner-authorized exact-head sync is not source authorship or merge authority."""
import copy
from pathlib import Path
import subprocess
import os

import pytest
import yaml
from v17 import engineering_pr_keep_current as kc

REPO = 'gregoryharper84-ship-it/WOW-Dashboard'
OWNER = REPO.split('/')[0]
PR = 3039
PATH = f'/repos/{REPO}/pulls/{PR}'
OLD = 'a' * 40
NEW = 'b' * 40
BASE = 'c' * 40


def row(**overrides):
    p = dict(number=PR, state='open', draft=False, user={'login': OWNER},
             mergeable_state='behind', auto_merge=None,
             body='Incident: #433\nClass C — protected model research.',
             head={'sha': OLD, 'ref': 'cursor/model-research', 'repo': {'full_name': REPO}},
             base={'ref': 'main', 'repo': {'full_name': REPO}})
    p.update(overrides)
    return p


def newrow(**overrides):
    p = row(mergeable_state='clean', **overrides)
    p['head']['sha'] = NEW
    return p


def get(p):
    return ('GET', PATH, 200, p)


def put(status=202):
    return ('PUT', PATH + '/update-branch', status, {})


def cmp(behind=0, base=BASE):
    return ('GET', f'/repos/{REPO}/compare/main...{NEW}', 200,
            {'behind_by': behind, 'base_commit': {'sha': base}})


def merge_commit(parents=(OLD, BASE), sha=NEW):
    return ('GET', f'/repos/{REPO}/commits/{NEW}', 200,
            {'sha': sha, 'parents': [{'sha': p} for p in parents]})


def main(sha=BASE):
    return ('GET', f'/repos/{REPO}/commits/main', 200, {'sha': sha})


def run(responses, *, expected=OLD, attempts=2):
    calls = []
    def request(method, path, body):
        calls.append((method, path, body))
        assert responses, 'unexpected request'
        m, p, status, data = responses.pop(0)
        assert (method, path) == (m, p)
        if method == 'PUT':
            assert body == {'expected_head_sha': OLD}
        return status, copy.deepcopy(data)
    def execute():
        return kc.sync_targeted_pr(request, repository=REPO, number=PR,
                                  expected_head_sha=expected, sleep=lambda _: None,
                                  attempts=attempts)
    return calls, execute


def test_protected_pr_sync_only_without_ordinary_auto_merge_or_lease():
    responses = [get(row()), put(), get(newrow()), cmp(), merge_commit(), get(newrow()), main()]
    calls, execute = run(responses)
    result = execute()
    assert result == dict(pr_number=PR, old_head_sha=OLD, new_head_sha=NEW,
                          main_sha=BASE, behind_by=0, can_execute=False)
    assert not responses
    assert [x for x in calls if x[0] != 'GET'] == [('PUT', PATH + '/update-branch', {'expected_head_sha': OLD})]


@pytest.mark.parametrize('expected', ['not-a-sha', 'd'*40])
def test_rejects_invalid_or_stale_dispatch_head_without_put(expected):
    calls, execute = run([get(row())], expected=expected)
    with pytest.raises(kc.TargetedSyncError):
        execute()
    assert not any(c[0] == 'PUT' for c in calls)


@pytest.mark.parametrize('overrides', [
    dict(draft=True), dict(state='closed'), dict(number=3040),
    dict(user={}), dict(auto_merge={'enabled': True}),
    dict(mergeable_state='dirty'), dict(mergeable_state='clean'),
    dict(head={'sha': OLD, 'ref': 'main', 'repo': {'full_name': REPO}}),
    dict(head={'sha': OLD, 'ref': 'fork', 'repo': {'full_name': 'foreign/repo'}}),
    dict(base={'ref': 'other', 'repo': {'full_name': REPO}}),
    dict(base={'ref': 'main', 'repo': {'full_name': 'foreign/repo'}}),
])
def test_sync_only_rejects_unsafe_targets(overrides):
    calls, execute = run([get(row(**overrides))])
    with pytest.raises(kc.TargetedSyncError):
        execute()
    assert not any(c[0] == 'PUT' for c in calls)


@pytest.mark.parametrize('status', [403, 429, 500, 503, 401])
def test_transport_failures_never_retry_mutation(status):
    calls, execute = run([get(row()), put(status)])
    with pytest.raises(kc.TargetedSyncError, match='BRANCH_SYNC_HTTP_ERROR'):
        execute()
    assert sum(c[0] == 'PUT' for c in calls) == 1


@pytest.mark.parametrize('status', [409, 422])
def test_conflict_needs_authenticated_dirty_readback(status):
    calls, execute = run([get(row()), put(status), get(row(mergeable_state='dirty'))])
    with pytest.raises(kc.TargetedSyncError, match='PR_UPDATE_CONFLICT'):
        execute()
    assert sum(c[0] == 'PUT' for c in calls) == 1
    calls, execute = run([get(row()), put(status), get(row())])
    with pytest.raises(kc.TargetedSyncError, match='BRANCH_SYNC_HTTP_ERROR'):
        execute()
    assert sum(c[0] == 'PUT' for c in calls) == 1


def test_accepted_update_without_changed_head_is_not_success():
    calls, execute = run([get(row()), put(), get(row()), get(row())])
    with pytest.raises(kc.TargetedSyncError, match='BRANCH_SYNC_TIMEOUT'):
        execute()
    assert sum(c[0] == 'PUT' for c in calls) == 1


@pytest.mark.parametrize('parents', [(BASE,), ('d'*40, BASE), (OLD, 'd'*40), (OLD, BASE, 'd'*40)])
def test_rejects_unrelated_or_unexpected_new_commit(parents):
    calls, execute = run([get(row()), put(), get(newrow()), cmp(), merge_commit(parents=parents)])
    with pytest.raises(kc.TargetedSyncError, match='BRANCH_SYNC_UNEXPECTED_MERGE'):
        execute()
    assert sum(c[0] == 'PUT' for c in calls) == 1


def test_moving_main_invalidates_success():
    _, execute = run([get(row()), put(), get(newrow()), cmp(), merge_commit(), get(newrow()), main('d'*40)], attempts=1)
    with pytest.raises(kc.TargetedSyncError, match='BRANCH_SYNC_TIMEOUT'):
        execute()


def test_auto_merge_enabled_during_sync_invalidates_result():
    _, execute = run([get(row()), put(), get(newrow(auto_merge={'enabled': True}))])
    with pytest.raises(kc.TargetedSyncError, match='TARGETED_PR_SYNC_INELIGIBLE'):
        execute()


def test_existing_ordinary_and_app_policy_not_relaxed_without_explicit_sha():
    assert kc.select_ordinary_pr(row(), repository=REPO) == []
    assert kc.select_targeted_app_pr(row(), repository=REPO, number=PR) == []
    assert kc.select_ordinary_pr(row(body=kc.ORDINARY_OPT_IN), repository=REPO)
    assert kc.select_targeted_app_pr(row(user={'login': kc.ENGINEERING_BOT_LOGIN}), repository=REPO, number=PR)


@pytest.mark.parametrize('actor,trigger,ref,event,pr,sha,ok', [
    (OWNER, OWNER, 'refs/heads/main', 'workflow_dispatch', '3039', OLD, True),
    ('intruder', OWNER, 'refs/heads/main', 'workflow_dispatch', '3039', OLD, False),
    (OWNER, 'intruder', 'refs/heads/main', 'workflow_dispatch', '3039', OLD, False),
    (OWNER, OWNER, 'refs/heads/other', 'workflow_dispatch', '3039', OLD, False),
    (OWNER, OWNER, 'refs/heads/main', 'workflow_run', '3039', OLD, False),
    (OWNER, OWNER, 'refs/heads/main', 'workflow_dispatch', '', OLD, False),
    (OWNER, OWNER, 'refs/heads/main', 'workflow_dispatch', '3039', 'bad', False),
])
def test_owner_only_sync_preflight_before_token(actor, trigger, ref, event, pr, sha, ok):
    workflow_path = Path(__file__).resolve().parents[2] / '.github/workflows/wow-v17-engineering-pr-keep-current.yml'
    workflow = yaml.safe_load(workflow_path.read_text())
    steps = workflow['jobs']['keep-current']['steps']
    guard = next(s for s in steps if s.get('name') == 'Require owner authorization for sync-only request')
    mint = next(s for s in steps if s.get('name') == 'Mint wow-engineering App token')
    assert steps.index(guard) < steps.index(mint)
    env = dict(os.environ, GITHUB_ACTOR=actor, GITHUB_TRIGGERING_ACTOR=trigger,
               GITHUB_REPOSITORY_OWNER=OWNER, GITHUB_REF=ref, GITHUB_EVENT_NAME=event,
               ORDINARY_PR=pr, EXPECTED_HEAD_SHA=sha)
    proc = subprocess.run(['bash', '-c', guard['run']], env=env, capture_output=True, text=True)
    assert (proc.returncode == 0) is ok


@pytest.mark.parametrize('case,expected', [
    ('green', True), ('red', False), ('foreign_app', False), ('stale_head', False),
    ('incomplete', False), ('newer_foreign', False), ('wrong_pr', False),
    ('changed_head', False), ('clean', False), ('auto_merge', False),
    ('pending', False), ('fork', False), ('empty', False),
])
def test_bot_sync_requires_authenticated_complete_exact_head_checks(tmp_path, case, expected):
    import json
    workflow_path = Path(__file__).resolve().parents[2] / '.github/workflows/wow-v17-engineering-pr-keep-current.yml'
    steps = yaml.safe_load(workflow_path.read_text())['jobs']['keep-current']['steps']
    guard = next(s for s in steps if s.get('name') == 'Require owner authorization for sync-only request')
    pr = row()
    checks = [dict(name=name, app={'id': app}, id=i+1, head_sha=OLD, status='completed', conclusion='success')
              for i, (name, app) in enumerate([
                  ('WOW required-three regression', 15368), ('WOW governed probability backend', 15368),
                  ('WOW additional required regression', 15368), ('WOW Independent QA exact-head', 5245832),
                  ('WOW Release Authority exact-head', 5245853)])]
    if case == 'red': checks[-1]['conclusion'] = 'failure'
    if case == 'foreign_app': checks[-1]['app']['id'] = 1
    if case == 'stale_head': checks[-1]['head_sha'] = 'd'*40
    if case == 'newer_foreign': checks.append(dict(checks[-1], id=99, app={'id': 1}))
    if case == 'wrong_pr': pr['number'] += 1
    if case == 'changed_head': pr['head']['sha'] = NEW
    if case == 'clean': pr['mergeable_state'] = 'clean'
    if case == 'auto_merge': pr['auto_merge'] = {'enabled': True}
    if case == 'pending': checks[-1]['status'] = 'in_progress'
    if case == 'fork': pr['head']['repo']['full_name'] = 'foreign/repo'
    if case == 'empty': checks = []
    (tmp_path/'pr.json').write_text(json.dumps(pr))
    (tmp_path/'checks.json').write_text(json.dumps(dict(total_count=len(checks)+(case=='incomplete'), check_runs=checks)))
    gh = tmp_path/'gh'
    gh.write_text('''#!/bin/bash
set -eu
[ "$1" = api ]
printf "%s\\n" "$*" >> "$CALLS"
case "$2" in
  */pulls/3039) cat "$PR_FIXTURE";;
  */check-runs\?*) cat "$CHECK_FIXTURE";;
  *) exit 99;;
esac
''')
    gh.chmod(0o755)
    env = dict(os.environ, PATH=f'{tmp_path}:{os.environ["PATH"]}', GITHUB_ACTOR='github-actions[bot]',
               GITHUB_TRIGGERING_ACTOR='github-actions[bot]', GITHUB_REPOSITORY_OWNER=OWNER, GITHUB_REPOSITORY=REPO,
               GITHUB_REF='refs/heads/main', GITHUB_EVENT_NAME='workflow_dispatch', ORDINARY_PR=str(PR),
               EXPECTED_HEAD_SHA=OLD, PR_FIXTURE=str(tmp_path/'pr.json'), CHECK_FIXTURE=str(tmp_path/'checks.json'), CALLS=str(tmp_path/'calls'))
    proc = subprocess.run(['bash', '-c', guard['run']], env=env, capture_output=True, text=True)
    assert (proc.returncode == 0) is expected, proc.stderr
    assert all(line.startswith('api /repos/') for line in (tmp_path/'calls').read_text().splitlines())


@pytest.mark.parametrize('case,dispatch', [
    ('green', True), ('red', False), ('foreign_app', False), ('stale_head', False),
    ('incomplete', False), ('dirty', False), ('active', False), ('head_changed', False),
    ('author_changed', False), ('auto_merge', False), ('draft', False), ('foreign', False),
    ('dispatch_failed', True), ('inventory_invalid', False), ('newer_foreign', False),
])
def test_existing_controller_delegates_only_one_verified_sync_only_pr(tmp_path, case, dispatch):
    import json
    workflow_path = Path(__file__).resolve().parents[2] / '.github/workflows/wow-v17-engineering-auto-repair.yml'
    steps = yaml.safe_load(workflow_path.read_text())['jobs']['discover']['steps']
    step = next(s for s in steps if s.get('name') == 'Delegate one stale App integration to keep-current')
    assert step['continue-on-error'] is True
    gh = tmp_path/'gh'
    gh.write_text('''#!/usr/bin/env python3
import json, os, sys
args=sys.argv[1:]; case=os.environ['CASE']; repo=os.environ['GITHUB_REPOSITORY']; sha='a'*40
with open(os.environ['CALLS'],'a') as f: f.write(json.dumps(args)+'\\n')
def pr(n):
    return dict(number=n,user={'login':repo.split('/')[0]},state='open',draft=False,
        base={'ref':'main','repo':{'full_name':repo}},head={'repo':{'full_name':repo},'ref':'cursor/model-'+str(n),'sha':sha},
        auto_merge=None,mergeable_state='behind')
if args[0]=='workflow': sys.exit(1 if case=='dispatch_failed' else 0)
if '/actions/workflows/wow-v17-engineering-pr-keep-current.yml/runs' in args[-1]:
    print(json.dumps(dict(workflow_runs=[dict(status='in_progress' if case=='active' else 'completed')]))); sys.exit()
if 'pulls?' in args[-1]:
    if case=='inventory_invalid': print('{}'); sys.exit()
    print(json.dumps([pr(3038),pr(3039)])); sys.exit()
if '/pulls/' in args[-1]:
    n=int(args[-1].split('/')[-1]); r=pr(n)
    if case=='dirty': r['mergeable_state']='dirty'
    if case=='head_changed': r['head']['sha']='d'*40
    if case=='author_changed': r['user']['login']='foreign'
    if case=='auto_merge': r['auto_merge']={}
    if case=='draft': r['draft']=True
    if case=='foreign': r['head']['repo']['full_name']='foreign/repo'
    print(json.dumps(r)); sys.exit()
checks=[dict(name=n,app={'id':a},id=i+1,head_sha=sha,status='completed',conclusion='success') for i,(n,a) in enumerate([
 ('WOW required-three regression',15368),('WOW governed probability backend',15368),('WOW additional required regression',15368),
 ('WOW Independent QA exact-head',5245832),('WOW Release Authority exact-head',5245853)])]
if case=='red': checks[-1]['conclusion']='failure'
if case=='foreign_app': checks[-1]['app']['id']=1
if case=='stale_head': checks[-1]['head_sha']='d'*40
if case=='newer_foreign': checks.append(dict(checks[-1],id=99,app={'id':1}))
print(json.dumps(dict(total_count=len(checks)+(case=='incomplete'),check_runs=checks)))
''')
    gh.chmod(0o755)
    log=tmp_path/'calls'; summary=tmp_path/'summary'
    result=subprocess.run(['bash','-c',step['run']],env={**os.environ,'PATH':str(tmp_path)+':'+os.environ['PATH'],
        'CASE':case,'CALLS':str(log),'GITHUB_REPOSITORY':REPO,'GITHUB_STEP_SUMMARY':str(summary),'GITHUB_RUN_NUMBER':'0'},capture_output=True,text=True)
    assert (result.returncode!=0) is (case in ('dispatch_failed','inventory_invalid')), result.stderr
    calls=[json.loads(x) for x in log.read_text().splitlines()]
    writes=[a for a in calls if a[0]=='workflow']
    assert writes==([['workflow','run','wow-v17-engineering-pr-keep-current.yml','--repo',REPO,'--ref','main','-f','pr_number=3039','-f',f'expected_head_sha={OLD}']] if dispatch else [])
    assert not any('PUT' in a or 'merge' in a for a in calls)


@pytest.mark.parametrize('count', [0, 1, 7, 20, 101])
@pytest.mark.parametrize('app', [True, False])
def test_sync_scan_rotation_covers_stable_inventory(count, app):
    import json
    import re
    path = Path(__file__).resolve().parents[2] / '.github/workflows/wow-v17-engineering-auto-repair.yml'
    steps = yaml.safe_load(path.read_text())['jobs']['discover']['steps']
    script = next(s['run'] for s in steps if s.get('name') == 'Delegate one stale App integration to keep-current')
    variable = 'candidates' if app else 'other'
    pattern = rf"{variable}=\$\(jq -c --arg repo \"\$GITHUB_REPOSITORY\" --argjson rotation \"\$rotation\" '([\s\S]+?)'\s*<<<\"\$inventory\"\)"
    match = re.search(pattern, script)
    assert match, 'actual workflow selector not found'
    inventory = []
    for number in range(1, count + 1):
        item = row(number=number)
        if app:
            item['user']['login'] = kc.ENGINEERING_BOT_LOGIN
            item['head']['ref'] = 'wow-engineering/exact-replay-' + str(number)
        inventory.append(item)
    seen = set()
    limit = 3 if app else 6
    for run in range(max(count, 1)):
        result = subprocess.run(['jq', '-c', '--arg', 'repo', REPO, '--argjson', 'rotation', str(run), match.group(1)],
                                input=json.dumps(inventory), text=True, capture_output=True, check=True)
        selected = json.loads(result.stdout)
        ids = selected if app else [x['number'] for x in selected]
        assert len(ids) <= limit and len(set(ids)) == len(ids)
        seen.update(ids)
    assert seen == set(range(1, count + 1))
