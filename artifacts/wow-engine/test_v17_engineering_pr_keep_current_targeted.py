import copy
import io
import json
import urllib.error
import pytest
from v17 import engineering_pr_keep_current as kc

REPO = 'gregoryharper84-ship-it/WOW-Dashboard'
PATH = f'/repos/{REPO}/pulls/2908'
OLD, NEW, BASE = 'a'*40, 'b'*40, 'c'*40


def row(**over):
    r = dict(number=2908, state='open', draft=False, user={'login': kc.ENGINEERING_BOT_LOGIN},
             mergeable_state='behind', auto_merge=None, body='',
             head={'sha': OLD, 'ref': 'wow-engineering/replay', 'repo': {'full_name': REPO}},
             base={'ref': 'main', 'repo': {'full_name': REPO}})
    r.update(over)
    return r


def exact_replay_row(**over):
    return row(head={'sha': OLD, 'ref': 'wow-engineering/exact-replay-2908-abcd',
                     'repo': {'full_name': REPO}}, **over)


def updated(**over):
    r = row(mergeable_state='clean', **over)
    r['head']['sha'] = NEW
    return r


def run(responses, attempts=2):
    calls = []
    def request(method, path, body):
        calls.append((method, path, body))
        assert responses, 'unexpected request'
        expected_method, expected_path, status, data = responses.pop(0)
        assert (method, path) == (expected_method, expected_path)
        if method == 'PUT':
            assert body == {'expected_head_sha': OLD}
        return status, copy.deepcopy(data)
    return calls, lambda: kc.sync_targeted_pr(request, repository=REPO, number=2908, sleep=lambda _: None, attempts=attempts)


def get(r):
    return ('GET', PATH, 200, r)


def put(status=202):
    return ('PUT', PATH+'/update-branch', status, {})


def merge_main(status=201):
    return ('POST', f'/repos/{REPO}/merges', status, {})


def cmp(behind=0):
    return ('GET', f'/repos/{REPO}/compare/main...{NEW}', 200, {'behind_by': behind, 'base_commit': {'sha': BASE}})


def main(sha=BASE):
    return ('GET', f'/repos/{REPO}/commits/main', 200, {'sha': sha})


def test_keep_current_targeted_app_pr_syncs_only_requested_pr_without_auto_merge():
    responses = [get(row()), put(), get(row()), get(updated()), cmp(), get(updated()), main()]
    calls, execute = run(responses)
    result = execute()
    assert result == dict(pr_number=2908, old_head_sha=OLD, new_head_sha=NEW, main_sha=BASE, behind_by=0, can_execute=False)
    assert not responses
    assert [x for x in calls if x[0] == 'PUT'] == [('PUT', PATH+'/update-branch', {'expected_head_sha': OLD})]
    assert not any('auto-merge' in x[1] or x[1].endswith('/pulls') for x in calls)


def test_keep_current_polls_async_202_and_fails_closed_when_head_unchanged():
    calls, execute = run([get(row()), put(), get(row()), get(row())])
    with pytest.raises(kc.TargetedSyncError, match='BRANCH_SYNC_TIMEOUT'):
        execute()
    assert sum(x[0] == 'PUT' for x in calls) == 1


@pytest.mark.parametrize('status', [429, 500, 503, 401])
def test_keep_current_separates_non_conflict_http_errors_from_merge_conflicts(status):
    _, execute = run([get(row()), put(status)])
    with pytest.raises(kc.TargetedSyncError, match=f'BRANCH_SYNC_HTTP_ERROR:update:{status}'):
        execute()


def test_keep_current_update_403_still_fails_for_non_exact_replay_app_ref():
    _, execute = run([get(row()), put(403)])
    with pytest.raises(kc.TargetedSyncError, match='BRANCH_SYNC_HTTP_ERROR:update:403'):
        execute()


def test_exact_replay_update_403_falls_back_to_git_merge_contents_write():
    over = dict(head={'sha': OLD, 'ref': 'wow-engineering/exact-replay-2908-abcd',
                      'repo': {'full_name': REPO}})
    responses = [get(copy.deepcopy(row(**over))), put(403), merge_main(),
                 get(copy.deepcopy(updated(**over))), cmp(),
                 get(copy.deepcopy(updated(**over))), main()]
    calls, execute = run(responses)
    result = execute()
    assert result['behind_by'] == 0 and result['new_head_sha'] == NEW
    assert calls[1] == ('PUT', PATH+'/update-branch', {'expected_head_sha': OLD})
    assert calls[2][0:2] == ('POST', f'/repos/{REPO}/merges')
    assert calls[2][2]['base'] == 'wow-engineering/exact-replay-2908-abcd'
    assert calls[2][2]['head'] == 'main'


def test_exact_replay_merge_fallback_reports_merge_conflict_when_dirty():
    over = dict(head={'sha': OLD, 'ref': 'wow-engineering/exact-replay-2908-abcd',
                      'repo': {'full_name': REPO}})
    _, execute = run([get(copy.deepcopy(row(**over))), put(403), merge_main(409),
                      get(copy.deepcopy(row(**over, mergeable_state='dirty')))])
    with pytest.raises(kc.TargetedSyncError, match='PR_UPDATE_CONFLICT:merge_fallback:409'):
        execute()


def test_update_branch_403_logs_safe_response_message_and_falls_back(monkeypatch, capsys):
    token = 'ghs_' + 'T' * 24
    extra_secret = 'extra-secret-value-123456'
    monkeypatch.setenv('GH_TOKEN', token)
    monkeypatch.setenv('TEST_API_SECRET', extra_secret)
    over = dict(head={'sha': OLD, 'ref': 'wow-engineering/exact-replay-2908-abcd',
                      'repo': {'full_name': REPO}})
    responses = [get(copy.deepcopy(row(**over))), put(403), merge_main(),
                 get(copy.deepcopy(updated(**over))), cmp(),
                 get(copy.deepcopy(updated(**over))), main()]

    class Response:
        def __init__(self, status, data):
            self.status = status
            self._raw = json.dumps(data).encode()
        def read(self):
            return self._raw
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False

    calls = []
    class Opener:
        def open(self, req, timeout=15):
            path = req.full_url.removeprefix('https://api.github.com')
            method = req.get_method()
            calls.append((method, path))
            expected_method, expected_path, status, data = responses.pop(0)
            assert (method, path) == (expected_method, expected_path)
            if status == 403:
                body = json.dumps({
                    'message': (f'Resource not accessible by integration: {token} {extra_secret} '
                                f'ghp_abcdefgh12345678\nsecond line'),
                    'documentation_url': 'https://docs.github.com/rest/pulls/pulls',
                    'token': token,
                }).encode()
                raise urllib.error.HTTPError(req.full_url, status, 'Forbidden', {}, io.BytesIO(body))
            return Response(status, data)

    monkeypatch.setattr(kc.urllib.request, 'build_opener', lambda *a, **k: Opener())
    assert kc.main(['sync-targeted', '--repository', REPO, '--pr-number', '2908']) == 0
    assert not responses
    out = capsys.readouterr()
    assert 'GITHUB_HTTP_ERROR:method=PUT:endpoint=update-branch:status=403:message=' in out.err
    assert 'Resource not accessible by integration' in out.err
    assert '[REDACTED]' in out.err
    assert token not in out.err and extra_secret not in out.err
    assert 'ghp_abcdefgh12345678' not in out.err
    assert 'documentation_url' not in out.err
    assert ('GITHUB_HTTP_ERROR:method=PUT:endpoint=update-branch:status=403:message='
            'Resource not accessible by integration: [REDACTED] [REDACTED] [REDACTED] second line'
            ) in out.err
    assert ('POST', f'/repos/{REPO}/merges') in calls


def test_safe_http_error_message_discards_raw_body_and_caps_length():
    assert kc._safe_http_error_message(b'raw ghs_abcdefgh12345678 secret') == '<unparsed>'
    long = kc._safe_http_error_message(json.dumps({'message': 'x' * 1000}).encode())
    assert len(long) <= kc._GITHUB_HTTP_ERROR_LIMIT
    assert long.endswith('...')


def test_redispatch_blocked_only_for_matching_head_and_typed_403():
    marker = kc.keep_current_denial_comment(
        head_sha=OLD, error=kc.TargetedSyncError('BRANCH_SYNC_HTTP_ERROR', 'update', 403))
    assert kc.redispatch_blocked_for_head(head_sha=OLD, comment_bodies=[marker['body']])
    assert not kc.redispatch_blocked_for_head(head_sha=NEW, comment_bodies=[marker['body']])
    assert not kc.redispatch_blocked_for_head(head_sha=OLD, comment_bodies=['unrelated'])
    fallback = kc.keep_current_denial_comment(
        head_sha=OLD, error=kc.TargetedSyncError('BRANCH_SYNC_HTTP_ERROR', 'merge_fallback', 403))
    assert kc.redispatch_blocked_for_head(head_sha=OLD, comment_bodies=[fallback['body']])
    assert not kc.redispatch_blocked_for_head(head_sha=NEW, comment_bodies=[fallback['body']])
    assert 'code=BRANCH_SYNC_HTTP_ERROR:merge_fallback:403' in fallback['body']
    fallback_500 = kc.keep_current_denial_comment(
        head_sha=OLD, error=kc.TargetedSyncError('BRANCH_SYNC_HTTP_ERROR', 'merge_fallback', 500))
    assert kc.redispatch_blocked_for_head(head_sha=OLD, comment_bodies=[fallback_500['body']])
    assert not kc.redispatch_blocked_for_head(head_sha=OLD, comment_bodies=[
        marker['body'].replace('update:403', 'merge_fallback:9999')])
    with pytest.raises(ValueError):
        kc.keep_current_denial_comment(
            head_sha=OLD, error=kc.TargetedSyncError('BRANCH_SYNC_HTTP_ERROR', 'update', 500))
    with pytest.raises(ValueError):
        kc.keep_current_denial_comment(
            head_sha=OLD, error=kc.TargetedSyncError('PR_UPDATE_CONFLICT', 'merge_fallback', 409))


@pytest.mark.parametrize('status', [409, 422])
def test_ambiguous_conflict_needs_actual_dirty_readback(status):
    _, execute = run([get(row()), put(status), get(row())])
    with pytest.raises(kc.TargetedSyncError, match=f'BRANCH_SYNC_HTTP_ERROR:update:{status}'):
        execute()
    _, execute = run([get(row()), put(status), get(row(mergeable_state='dirty'))])
    with pytest.raises(kc.TargetedSyncError, match=f'PR_UPDATE_CONFLICT:update:{status}'):
        execute()


@pytest.mark.parametrize('over', [dict(user={'login':'owner'}), dict(mergeable_state='dirty'),
    dict(draft=True), dict(state='closed'), dict(number=2909), dict(auto_merge={'enabled': True}),
    dict(head={'sha': OLD, 'repo': {'full_name':'fork/repo'}}), dict(base={'ref':'other','repo':{'full_name':REPO}})])
def test_keep_current_rejects_non_app_author_or_dirty_conflict(over):
    calls, execute = run([get(row(**over))])
    with pytest.raises(kc.TargetedSyncError):
        execute()
    assert not any(x[0] == 'PUT' for x in calls)


def test_changed_head_still_behind_never_counts_as_success():
    _, execute = run([get(row()), put(), get(updated()), cmp(2), get(updated()), cmp(1)])
    with pytest.raises(kc.TargetedSyncError, match='BRANCH_SYNC_TIMEOUT'):
        execute()


def test_main_moves_before_final_readback():
    _, execute = run([get(row()), put(), get(updated()), cmp(), get(updated()), main('d'*40)], attempts=1)
    with pytest.raises(kc.TargetedSyncError, match='BRANCH_SYNC_TIMEOUT'):
        execute()


def test_ordinary_opt_in_preserved():
    over = dict(user={'login':'owner'}, body=kc.ORDINARY_OPT_IN)
    _, execute = run([get(row(**over)), put(), get(updated(**over)), cmp(), get(updated(**over)), main()])
    assert execute()['behind_by'] == 0


def test_cli_fails_nonzero_on_sync_timeout(monkeypatch, capsys):
    monkeypatch.setenv('GH_TOKEN', 'mock-not-real')
    def fail(*args, **kwargs):
        raise kc.TargetedSyncError('BRANCH_SYNC_TIMEOUT', 'poll_head_or_ancestry')
    monkeypatch.setattr(kc, 'sync_targeted_pr', fail)
    assert kc.main(['sync-targeted', '--repository', REPO, '--pr-number', '2908']) == 1
    assert 'BRANCH_SYNC_TIMEOUT' in capsys.readouterr().err


def test_exact_replay_merge_fallback_403_raises_typed_merge_fallback_error():
    over = dict(head={'sha': OLD, 'ref': 'wow-engineering/exact-replay-2908-abcd',
                      'repo': {'full_name': REPO}})
    _, execute = run([get(copy.deepcopy(row(**over))), put(403), merge_main(403)])
    with pytest.raises(kc.TargetedSyncError, match='BRANCH_SYNC_HTTP_ERROR:merge_fallback:403'):
        execute()


def test_merge_fallback_denial_writes_marker_and_auto_repair_skips(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    import yaml

    repo_root = Path(__file__).resolve().parents[2]
    keep_wf = repo_root / '.github/workflows/wow-v17-engineering-pr-keep-current.yml'
    content = keep_wf.read_text()
    marker = '          set -euo pipefail\n\n          if [ -n "${ORDINARY_PR:-}" ]; then\n'
    shell = marker + content.split(marker, 1)[1]
    keep_script = '\n'.join(line[10:] if line.startswith(' '*10) else line for line in shell.splitlines())

    tools_a = tmp_path / 'a'
    tools_b = tmp_path / 'b'
    tools_a.mkdir()
    tools_b.mkdir()
    fake_python = tools_a / 'python'
    fake_python.write_text(
        '#!/bin/bash\n'
        'if [ "$1" = "artifacts/wow-engine/v17/engineering_pr_keep_current.py" ]'
        ' && [ "$2" = "sync-targeted" ]; then\n'
        '  echo "GITHUB_HTTP_ERROR:method=PUT:endpoint=update-branch:status=403:message=Resource not accessible by integration" >&2\n'
        '  echo "GITHUB_HTTP_ERROR:method=POST:endpoint=merge-fallback:status=403:message=Resource not accessible by integration" >&2\n'
        '  echo "BRANCH_SYNC_HTTP_ERROR:merge_fallback:403" >&2\n'
        '  exit 1\n'
        'fi\n'
        'exec "$REAL_PYTHON" "$@"\n'
    )
    fake_python.chmod(0o755)
    keep_calls = tmp_path / 'keep_calls'
    comment_body = tmp_path / 'comment_body'
    keep_summary = tmp_path / 'keep_summary'
    gh_keep = tools_a / 'gh'
    gh_keep.write_text('#!' + sys.executable + '\n' + '''import json, os, sys
args = sys.argv[1:]
with open(os.environ['CALLS'], 'a') as f:
    f.write(json.dumps(args) + '\\n')
repo = os.environ['GITHUB_REPOSITORY']
def pr():
    return dict(number=2908, user={'login': 'wow-engineering[bot]'}, state='open', draft=False,
        base={'ref': 'main', 'repo': {'full_name': repo}},
        head={'repo': {'full_name': repo}, 'ref': 'wow-engineering/exact-replay-2908-abcd',
              'sha': os.environ['OLD_SHA']},
        auto_merge=None, mergeable_state='behind')
if args == ['api', f'/repos/{repo}/pulls/2908']:
    print(json.dumps(pr())); sys.exit(0)
if args[:2] == ['pr', 'comment']:
    open(os.environ['COMMENT_BODY'], 'w').write(args[args.index('--body') + 1]); sys.exit(0)
print('UNEXPECTED_GH', args, file=sys.stderr); sys.exit(99)
''')
    gh_keep.chmod(0o755)
    env = {**os.environ, 'PATH': f'{tools_a}:{os.environ["PATH"]}', 'REAL_PYTHON': sys.executable,
           'ORDINARY_PR': '2908', 'GITHUB_REPOSITORY': REPO, 'OLD_SHA': OLD,
           'GITHUB_STEP_SUMMARY': str(keep_summary), 'CALLS': str(keep_calls),
           'COMMENT_BODY': str(comment_body)}
    result = subprocess.run(['bash', '-c', keep_script], cwd=repo_root, env=env,
                            capture_output=True, text=True)
    assert result.returncode == 1, result.stderr
    marker_body = comment_body.read_text()
    assert marker_body.startswith(
        f'<!-- WOW_KEEP_CURRENT_DENIED:head_sha={OLD}:code=BRANCH_SYNC_HTTP_ERROR:merge_fallback:403 -->')
    assert 'automatic merge fallback denied' in marker_body
    assert (f'BRANCH_SYNC_HTTP_ERROR:merge_fallback:403' in keep_summary.read_text())

    auto_wf = repo_root / '.github/workflows/wow-v17-engineering-auto-repair.yml'
    workflow = yaml.safe_load(auto_wf.read_text())
    step = next(s for s in workflow['jobs']['discover']['steps']
                if s.get('name') == 'Delegate one stale App integration to keep-current')
    comments = tmp_path / 'comments.json'
    comments.write_text(json.dumps([{'body': marker_body}]))
    auto_calls = tmp_path / 'auto_calls'
    auto_summary = tmp_path / 'auto_summary'
    gh_auto = tools_b / 'gh'
    gh_auto.write_text('#!' + sys.executable + '\n' + '''import json, os, sys
args = sys.argv[1:]
with open(os.environ['CALLS'], 'a') as f:
    f.write(json.dumps(args) + '\\n')
repo = os.environ['GITHUB_REPOSITORY']
def pr():
    return dict(number=2908, user={'login': 'wow-engineering[bot]'}, state='open', draft=False,
        base={'ref': 'main', 'repo': {'full_name': repo}},
        head={'repo': {'full_name': repo}, 'ref': 'wow-engineering/exact-replay-2908-abcd',
              'sha': os.environ['OLD_SHA']},
        auto_merge=None, mergeable_state='behind')
if args and args[0] == 'workflow':
    sys.exit(0)
if '/actions/workflows/wow-v17-engineering-pr-keep-current.yml/runs' in args[-1]:
    print(json.dumps({'workflow_runs': [{'status': 'completed'}]})); sys.exit(0)
if 'pulls?' in args[-1]:
    print(json.dumps([pr()])); sys.exit(0)
if '/pulls/' in args[-1] and '?' not in args[-1]:
    print(json.dumps(pr())); sys.exit(0)
if any('/issues/' in a and 'comments' in a for a in args):
    sys.stdout.write(open(os.environ['COMMENTS']).read()); sys.exit(0)
print('UNEXPECTED_GH', args, file=sys.stderr); sys.exit(99)
''')
    gh_auto.chmod(0o755)
    py_bin = Path(__file__).resolve().parent / '.venv' / 'bin'
    auto_env = {**os.environ, 'PATH': f'{py_bin}:{tools_b}:{os.environ["PATH"]}',
                'GITHUB_REPOSITORY': REPO, 'GITHUB_STEP_SUMMARY': str(auto_summary),
                'CALLS': str(auto_calls), 'COMMENTS': str(comments),
                'OLD_SHA': OLD, 'GH_TOKEN': 'mock-not-real'}
    auto_env.pop('READ_TOKEN', None)
    result = subprocess.run(['bash', '-c', step['run']], cwd=repo_root, env=auto_env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in auto_calls.read_text().splitlines()]
    writes = [args for args in calls if args and args[0] == 'workflow']
    assert writes == []
    assert f'KEEP_CURRENT_REDIRECT_SKIPPED:typed_403:#2908:head={OLD}' in auto_summary.read_text()


@pytest.mark.parametrize('exit_code', [0, 1])
def test_targeted_workflow_never_invokes_default_sweep(tmp_path, exit_code):
    import os
    import subprocess
    from pathlib import Path
    workflow = Path(__file__).resolve().parents[2] / '.github/workflows/wow-v17-engineering-pr-keep-current.yml'
    content = workflow.read_text()
    marker = '          set -euo pipefail\n\n          if [ -n "${ORDINARY_PR:-}" ]; then\n'
    shell = marker + content.split(marker, 1)[1]
    script = '\n'.join(line[10:] if line.startswith(' '*10) else line for line in shell.splitlines())
    calls = tmp_path / 'calls'
    fake = tmp_path / 'python'
    fake.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> "$CALLS"\nexit {exit_code}\n')
    fake.chmod(0o755)
    gh = tmp_path / 'gh'
    gh.write_text(
        '#!/bin/bash\n'
        'if [ "$#" -ne 2 ] || [ "$1" != api ] || [ "$2" != "/repos/$GITHUB_REPOSITORY/pulls/2908" ]; then\n'
        '  echo UNEXPECTED_GH >> "$CALLS"; exit 99\n'
        'fi\n'
        'echo "gh $*" >> "$CALLS"\n'
        'printf \'%s\\n\' \'{"user":{"login":"wow-engineering[bot]"},"mergeable_state":"behind"}\'\n'
    )
    gh.chmod(0o755)
    result = subprocess.run(['bash', '-c', script], env={**os.environ, 'PATH': str(tmp_path)+':'+os.environ['PATH'],
        'ORDINARY_PR':'2908', 'GITHUB_REPOSITORY':REPO, 'GITHUB_STEP_SUMMARY':str(tmp_path/'summary'), 'CALLS':str(calls)}, capture_output=True)
    assert result.returncode == exit_code
    assert calls.read_text().splitlines() == [
        f'gh api /repos/{REPO}/pulls/2908',
        f'artifacts/wow-engine/v17/engineering_pr_keep_current.py sync-targeted --pr-number 2908 --repository {REPO}',
    ]


@pytest.mark.parametrize('case,expected,code', [
    # App exact-replay keep-current no longer requires five-check SUCCESS on the
    # stale behind head (that gate permanently deadlocked WIP when QA/Release
    # failed because the branch was behind). Dispatch the newest eligible App PR.
    ('green', 2985, 0), ('wrong_author', 2953, 0), ('clean', 2953, 0),
    ('dirty', 2953, 0), ('foreign_app', 2985, 0), ('pending', 2985, 0),
    ('auto_merge', 2953, 0), ('incomplete_checks', 2985, 0),
    ('empty', None, 0), ('dispatch_failed', 2985, 1), ('bad_inventory', None, 5),
    ('wrong_head', 2985, 0), ('newer_foreign', 2985, 0),
    ('sync_active', None, 0), ('bad_runs', None, 5),
    ('typed_403_denied', 2953, 0),
])
def test_hourly_controller_delegates_one_stale_app_integration(tmp_path, case, expected, code):
    import json
    import os
    import subprocess
    from pathlib import Path
    import yaml

    wf = Path(__file__).resolve().parents[2] / '.github/workflows/wow-v17-engineering-auto-repair.yml'
    workflow = yaml.safe_load(wf.read_text())
    step = next(s for s in workflow['jobs']['discover']['steps']
                if s.get('name') == 'Delegate one stale App integration to keep-current')
    assert "github.event_name == 'schedule'" in step['if']
    # The hourly cron is shed (3 runs in ~48 h on 12-01/02); QA/Release completions
    # already wake discover many times an hour.
    assert "github.event_name == 'workflow_run'" in step['if']
    assert "github.ref == 'refs/heads/main'" in step['if']
    assert "steps.targets.outputs.has_targets == 'false'" in step['if']
    assert step['continue-on-error'] is True
    assert step['env']['GH_TOKEN'] == '$' + '{{ github.token }}'
    # App path must not re-introduce the stale-head five-check SUCCESS gate.
    assert 'WOW Independent QA exact-head' not in step['run'].split(
        '# Existing protected candidates may need sync without ordinary auto-merge.')[0]
    assert 'fresh CI/QA/Release required after sync' in step['run']
    gh = tmp_path / 'gh'
    gh.write_text('''#!/usr/bin/env python3
import json, os, sys
args=sys.argv[1:]; repo=os.environ['GITHUB_REPOSITORY']; case=os.environ['CASE']
with open(os.environ['CALLS'],'a') as f: f.write(json.dumps(args)+'\\n')
def pr(n):
    return dict(number=n,user={'login':'wow-engineering[bot]'},state='open',draft=False,
        base={'ref':'main','repo':{'full_name':repo}},head={'repo':{'full_name':repo},'ref':'wow-engineering/exact-replay-'+str(n),'sha':('a' if n==2985 else 'b')*40},
        auto_merge=None,mergeable_state='behind')
if args[0]=='workflow': sys.exit(1 if case=='dispatch_failed' else 0)
if '/actions/workflows/wow-v17-engineering-pr-keep-current.yml/runs' in args[-1]:
    if case=='bad_runs': print('{}'); sys.exit()
    print(json.dumps(dict(workflow_runs=[dict(status='completed'),dict(status='queued' if case=='sync_active' else 'completed')]))); sys.exit()
if 'pulls?' in args[-1]:
    if case=='bad_inventory': print('{}'); sys.exit()
    print(json.dumps([] if case=='empty' else [pr(2953),pr(2985)])); sys.exit()
if '/pulls/' in args[-1] and '?' not in args[-1]:
    n=int(args[-1].split('/')[-1]); r=pr(n)
    if n==2985:
        if case=='wrong_author': r['user']['login']='owner'
        if case in ('clean','dirty'): r['mergeable_state']=case
        if case=='auto_merge': r['auto_merge']={}
    print(json.dumps(r)); sys.exit()
if any('/issues/' in a and 'comments' in a for a in args):
    issue_path=next(a for a in args if '/issues/' in a and 'comments' in a)
    if case=='typed_403_denied' and '/issues/2985/' in issue_path:
        body=('<!-- WOW_KEEP_CURRENT_DENIED:head_sha='+('a'*40)
              +':code=BRANCH_SYNC_HTTP_ERROR:update:403 -->')
        print(json.dumps([dict(body=body)])); sys.exit()
    print(json.dumps([])); sys.exit()
# App keep-current no longer reads check-runs; ordinary sync-only still may.
print(json.dumps(dict(total_count=0,check_runs=[])))
''')
    gh.chmod(0o755)
    log=tmp_path/'calls'; summary=tmp_path/'summary'
    repo_root = wf.parents[1].parent
    py_bin = Path(__file__).resolve().parent / '.venv' / 'bin'
    result=subprocess.run(['bash','-c',step['run']],
        cwd=repo_root,
        env={**os.environ,'PATH':f'{py_bin}:{tmp_path}:{os.environ["PATH"]}',
             'CASE':case,'CALLS':str(log),'GITHUB_REPOSITORY':REPO,'GITHUB_STEP_SUMMARY':str(summary)},
        capture_output=True,text=True)
    assert result.returncode==code, result.stderr
    calls=[json.loads(x) for x in log.read_text().splitlines()]
    writes=[a for a in calls if a[0]=='workflow']
    assert writes==([] if expected is None else [['workflow','run','wow-v17-engineering-pr-keep-current.yml','--repo',REPO,'--ref','main','-f',f'pr_number={expected}']])
    assert not any('PUT' in a or 'merge' in a for a in calls)
    # App path must not fetch check-runs before dispatch.
    if expected is not None and case not in ('wrong_author', 'clean', 'dirty', 'auto_merge'):
        assert not any('/check-runs' in ' '.join(a) for a in calls)
