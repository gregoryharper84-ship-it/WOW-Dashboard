"""Offline exact admission state-machine / reader integration tests."""
import datetime as dt
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

SRC = Path(__file__).resolve().parent / 'v17' / 'engineering_provider_worker_admission.py'
sys.path.insert(0, str(SRC.parent))
spec = importlib.util.spec_from_file_location('worker_inventory_integration', SRC)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
REAL_RUN = subprocess.run


def _run(monkeypatch, capsys, rows, *, total=None, job=None, failed_log=None):
    monkeypatch.setenv('GITHUB_REPOSITORY', module.REPO)
    monkeypatch.setenv('GITHUB_REF', 'refs/heads/main')
    monkeypatch.setenv('GITHUB_RUN_ID', '100')
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '1')
    monkeypatch.setenv('GH_TOKEN', 'mock-not-a-secret')
    monkeypatch.setattr(sys, 'argv', ['admission', '--provider', 'openai'])
    payload = json.dumps({'total_count': len(rows) if total is None else total, 'workflow_runs': rows})

    def fake_run(argv, **kwargs):
        if argv[:2] == ['gh', 'api'] and '/actions/workflows/' in argv[2]:
            if len(argv) == 3:
                return subprocess.CompletedProcess(argv, 0, payload, '')
            assert argv[3] == '--jq'
            return REAL_RUN(['jq', '-c', argv[4]], input=payload, text=True, capture_output=True, check=False)
        if argv[:2] == ['gh', 'api'] and '/attempts/1/jobs?' in argv[2]:
            assert len(argv) == 3
            run_id = int(argv[2].split('/actions/runs/')[1].split('/')[0])
            evidence = job if job is not None else {'total_count': 1, 'jobs': [{
                'run_id': run_id, 'name': module.WORKFLOWS['openai'][1], 'status': 'completed',
                'conclusion': 'success', 'steps': [{'name': module.AGENT_STEP, 'conclusion': 'success'}],
            }]}
            return subprocess.CompletedProcess(argv, 0, json.dumps(evidence), '')
        if argv[:3] == ['gh', 'run', 'view']:
            assert failed_log is not None and '--log-failed' in argv
            return subprocess.CompletedProcess(argv, 0, failed_log, '')
        raise AssertionError('unexpected call')

    monkeypatch.setattr(module.subprocess, 'run', fake_run)
    rc = module.main()
    return rc, json.loads(capsys.readouterr().out)


def _row(run_id, status, **kwargs):
    return {'id': run_id, 'status': status, 'run_attempt': 1, **kwargs}


def test_oversized_inventory_admits_healthy_previous_worker(monkeypatch, capsys):
    rows = [_row(100, 'in_progress', irrelevant='x' * 12000)] + [
        _row(i, 'completed', irrelevant='x' * 12000) for i in range(99, 0, -1)]
    assert len(json.dumps(rows).encode()) > 1048576
    rc, result = _run(monkeypatch, capsys, rows)
    assert (rc, result['status'], result['code'], result['can_execute']) == (0, 'ADMITTED', 'PREVIOUS_WORKER_HEALTHY', False)


@pytest.mark.parametrize('rows,total,job,reason', [
    ([_row(100, 'in_progress'), _row(99, 'in_progress')], None, None, 'PROVIDER_WORKER_OTHER_INFLIGHT'),
    ([_row(100, 'in_progress'), _row(100, 'in_progress')], None, None, 'PROVIDER_WORKER_RUN_DUPLICATED'),
    ([_row(100, 'in_progress')], 2, None, 'PROVIDER_WORKER_INVENTORY_GAP_OR_DRIFT'),
    ([], None, None, 'PROVIDER_WORKER_CURRENT_RUN_UNVERIFIED'),
    ([_row(100, 'in_progress'), None], None, None, 'PROVIDER_WORKER_RUN_INVALID'),
    ([_row(100, 'completed')], None, None, 'PROVIDER_WORKER_SELF_INVALID'),
    ([_row(100, 'in_progress'), _row(99, 'completed')], None, {'total_count': 0, 'jobs': []}, 'PROVIDER_WORKER_JOB_EVIDENCE_INVALID'),
])
def test_admission_negative_controls(monkeypatch, capsys, rows, total, job, reason):
    rc, result = _run(monkeypatch, capsys, rows, total=total, job=job)
    assert (rc, result['status'], result['code'], result['can_execute']) == (1, 'HELD', reason, False)

@pytest.mark.parametrize('sibling_status', ['queued', 'pending', 'waiting', 'requested'])
def test_non_running_sibling_does_not_block_current_worker(monkeypatch, capsys, sibling_status):
    rows = [_row(100, 'in_progress'), _row(99, sibling_status)]
    rc, result = _run(monkeypatch, capsys, rows)
    assert (rc, result['status'], result['code'], result['can_execute']) == (
        0, 'ADMITTED', 'NO_PREVIOUS_PROVIDER_INVOCATION', False
    )


def test_unknown_sibling_status_remains_fail_closed(monkeypatch, capsys):
    rows = [_row(100, 'in_progress'), _row(99, 'unknown')]
    rc, result = _run(monkeypatch, capsys, rows)
    assert (rc, result['status'], result['code'], result['can_execute']) == (
        1, 'HELD', 'PROVIDER_WORKER_OTHER_INFLIGHT', False
    )


def _oversized_log(extra=""):
    noise = ("WOW V17 ChatGPT engineering team\tCheckout\t"
             "2026-12-22T13:06:00Z unrelated checkout output " + "x" * 900 + "\n") * 1200
    payload = noise + extra
    assert len(payload.encode("utf-8")) > 1048576
    return payload


def _now_stamp():
    return dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _failed_run_rows():
    return [
        _row(100, 'in_progress'),
        _row(99, 'completed', conclusion='failure', head_branch='main',
             event='workflow_dispatch',
             path='.github/workflows/wow-v17-chatgpt-engineering-worker.yml'),
    ]


def _failed_job(steps, *, completed_at):
    return {'total_count': 1, 'jobs': [{
        'id': 555, 'run_id': 99, 'name': module.WORKFLOWS['openai'][1],
        'status': 'completed', 'conclusion': 'failure', 'completed_at': completed_at,
        'steps': steps,
    }]}


def test_oversized_failure_log_exact_step_receipt_admits_task_failure(monkeypatch, capsys):
    stamp = _now_stamp()
    job = _failed_job([
        {'name': module.AUTH_STEPS['openai'], 'status': 'completed', 'conclusion': 'success'},
        {'name': module.AGENT_STEP, 'status': 'completed', 'conclusion': 'success'},
        {'name': 'Enforce actionable repair delivery', 'status': 'completed', 'conclusion': 'failure'},
    ], completed_at=stamp)
    log = _oversized_log(
        "WOW V17 ChatGPT engineering team\tEnforce actionable repair delivery\t"
        "2026-12-22T13:12:49Z ##[error]ACTIONABLE_REPAIR_IMPLEMENTATION_FAILED: "
        "incident=2401; agent=skipped; normalize=skipped.\n")
    rc, result = _run(monkeypatch, capsys, _failed_run_rows(), job=job, failed_log=log)
    assert (rc, result['status'], result['code'], result['can_execute']) == (
        0, 'ADMITTED',
        'PROVIDER_TASK_FAILURE_NON_PROVIDER:ACTIONABLE_REPAIR_IMPLEMENTATION_FAILED',
        False,
    )


def test_oversized_failure_log_without_receipt_is_held(monkeypatch, capsys):
    stamp = _now_stamp()
    job = _failed_job([
        {'name': module.AUTH_STEPS['openai'], 'status': 'completed', 'conclusion': 'success'},
        {'name': module.AGENT_STEP, 'status': 'completed', 'conclusion': 'success'},
        {'name': 'Enforce actionable repair delivery', 'status': 'completed', 'conclusion': 'failure'},
    ], completed_at=stamp)
    log = _oversized_log(
        "WOW V17 ChatGPT engineering team\tCheckout\t"
        "2026-12-22T13:12:49Z more unrelated checkout lines\n")
    rc, result = _run(monkeypatch, capsys, _failed_run_rows(), job=job, failed_log=log)
    assert (rc, result['status'], result['code'], result['can_execute']) == (
        1, 'HELD', 'PROVIDER_WORKER_FAILURE_LOG_UNVERIFIED', False
    )


def test_oversized_failure_log_preserves_circuit_breaker(monkeypatch, capsys):
    stamp = _now_stamp()
    job = _failed_job([
        {'name': module.AUTH_STEPS['openai'], 'conclusion': 'success'},
        {'name': module.AGENT_STEP, 'conclusion': 'failure', 'completed_at': stamp},
    ], completed_at=stamp)
    log = _oversized_log(
        "WOW V17 ChatGPT engineering team\tEngineering Lead agent\t"
        "2026-12-22T13:12:49Z ##[error]You exceeded your current quota: insufficient_quota\n")
    rc, result = _run(monkeypatch, capsys, _failed_run_rows(), job=job, failed_log=log)
    assert (rc, result['status'], result['code'], result['can_execute']) == (
        1, 'HELD', 'PROVIDER_WORKER_CIRCUIT_BREAKER:OPENAI_API_QUOTA_EXCEEDED', False
    )
