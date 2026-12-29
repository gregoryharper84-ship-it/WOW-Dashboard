"""TDD regression tests for GitHub intake page validation and completeness."""
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).parent / 'v17' / 'engineering_intake_api.py'


def load():
    spec = importlib.util.spec_from_file_location('engineering_intake_api', SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_selector():
    path = SRC.with_name('engineering_24x7_selector.py')
    spec = importlib.util.spec_from_file_location('engineering_24x7_selector', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def row(i):
    return {'number': i, 'state': 'open', 'body': None, 'labels': []}


def worker(i):
    return {'id': i, 'display_title': f'worker incident={i}', 'created_at': '2026-11-16T00:00:00Z',
            'updated_at': '2026-11-16T00:01:00Z', 'status': 'completed', 'conclusion': 'failure'}


class FakeRun:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        result = next(self.responses)
        if isinstance(result, tuple):
            return subprocess.CompletedProcess(args, result[0], stdout=result[1], stderr='mock-error')
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(result), stderr='')


class IntakeTests(unittest.TestCase):
    def test_missing_pr_ownership_fields_cannot_reach_duplicate_dispatch(self):
        for field in ('state', 'body'):
            with self.subTest(field=field):
                m = load()
                item = {**row(100), 'body': 'Incident: #23'}
                del item[field]
                with self.assertRaises(m.IntakeFailure):
                    m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls',
                                  runner=FakeRun([[item]] * 5), sleep=lambda _: None)

    def test_invalid_issue_or_pr_ownership_fields_are_rejected(self):
        for kind in ('issues', 'prs'):
            for field, value in (('state', None), ('state', 'closed'), ('body', {})):
                with self.subTest(kind=kind, field=field, value=value):
                    m = load()
                    item = {**row(100), field: value}
                    with self.assertRaises(m.IntakeFailure):
                        m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', kind, '/items',
                                      runner=FakeRun([[item]] * 5), sleep=lambda _: None)

    def test_explicit_null_body_remains_valid(self):
        m = load()
        result = m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls',
                              runner=FakeRun([[row(1)], [row(1)]]), sleep=lambda _: None)
        self.assertEqual(result[0]['body'], None)

    def test_incomplete_worker_evidence_cannot_reach_duplicate_dispatch(self):
        m = load()
        selector = load_selector()
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / 'runs.json'
            dest.write_text('[{"sentinel":true}]')
            payload = {'total_count': 1, 'workflow_runs': [{'id': 23}]}
            with self.assertRaises(m.IntakeFailure):
                m.collect(repo='gregoryharper84-ship-it/WOW-Dashboard', runs=dest,
                          worker=m.WORKERS[0], runner=FakeRun([payload] * 5), sleep=lambda _: None)
                decision = selector.plan(
                    [{'number': 23, 'state': 'open', 'labels': ['P0']}], [],
                    runs=json.loads(dest.read_text()))
                self.fail(f'incomplete evidence reached selection: {decision}')
            self.assertEqual(json.loads(dest.read_text()), [{'sentinel': True}])

    def test_missing_worker_ownership_fields_are_rejected(self):
        for field in ('display_title', 'status', 'created_at', 'updated_at', 'conclusion'):
            with self.subTest(field=field):
                m = load()
                item = worker(23)
                del item[field]
                payload = {'total_count': 1, 'workflow_runs': [item]}
                with self.assertRaises(m.IntakeFailure):
                    m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'runs', '/runs',
                                  runner=FakeRun([payload] * 5), sleep=lambda _: None)

    def test_invalid_worker_ownership_fields_are_rejected(self):
        for field, value in (
            ('id', True), ('display_title', ''), ('display_title', 23),
            ('status', None), ('status', 'unknown'), ('created_at', 'invalid'),
            ('created_at', '2026-11-16T00:00:00'), ('updated_at', None),
            ('updated_at', '2026-11-15T00:00:00Z'), ('conclusion', None),
            ('conclusion', 'unknown'),
        ):
            with self.subTest(field=field, value=value):
                m = load()
                item = {**worker(23), field: value}
                payload = {'total_count': 1, 'workflow_runs': [item]}
                with self.assertRaises(m.IntakeFailure):
                    m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'runs', '/runs',
                                  runner=FakeRun([payload] * 5), sleep=lambda _: None)

    def test_active_worker_with_null_conclusion_is_valid(self):
        m = load()
        item = {**worker(23), 'status': 'in_progress', 'conclusion': None}
        result = m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'runs', '/runs',
                              runner=FakeRun([{'total_count': 1, 'workflow_runs': [item]}]),
                              sleep=lambda _: None)
        self.assertEqual(result[0]['status'], 'in_progress')

    def test_active_worker_with_non_null_conclusion_is_rejected(self):
        m = load()
        item = {**worker(23), 'status': 'in_progress', 'conclusion': 'success'}
        payload = {'total_count': 1, 'workflow_runs': [item]}
        with self.assertRaisesRegex(m.IntakeFailure, 'active worker cannot have a conclusion'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'runs', '/runs',
                          runner=FakeRun([payload] * 5), sleep=lambda _: None)

    def test_moving_page_cannot_hide_an_open_pr_or_issue(self):
        for kind in ('prs', 'issues'):
            with self.subTest(kind=kind):
                m = load()
                # Row 4 closes after page one, shifting still-open row 2 out
                # of the first enumeration. The second enumeration exposes it.
                run = FakeRun(([[row(4), row(3)], [row(1)],
                                [row(3), row(2)], [row(1)]]) * 2)
                with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_INVENTORY_UNSTABLE'):
                    m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', kind, '/items',
                                  runner=run, sleep=lambda _: None, page_size=2)

    def test_same_ids_with_changed_ownership_evidence_are_held(self):
        m = load()
        run = FakeRun(([[{**row(1), 'body': 'Incident: #23'}],
                        [{**row(1), 'body': 'Incident: #24'}]]) * 2)
        with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_INVENTORY_UNSTABLE'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls',
                          runner=run, sleep=lambda _: None)

    def test_pr_nondecision_metadata_drift_does_not_stall_safe_inventory(self):
        # PR comment counts and updated_at can change while the same incident
        # claim, HEAD, target and lifecycle scope remain unchanged.
        m = load()
        first = {**row(100), 'body': 'Incident: #23',
                 'updated_at': '2026-11-16T20:00:00Z', 'comments': 2}
        second = {**first, 'updated_at': '2026-11-16T20:01:00Z',
                  'comments': 3}
        accepted = m.fetch_pages(
            'gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls',
            runner=FakeRun([[first], [second]]), sleep=lambda _: None,
        )
        self.assertEqual(accepted, [first])

    def test_pr_changed_source_head_still_holds_every_output(self):
        m = load()
        first = {**row(100), 'body': 'Incident: #23',
                 'head': {'sha': 'a' * 40, 'ref': 'fix/controller'}}
        second = {**first, 'head': {'sha': 'b' * 40, 'ref': 'fix/controller'}}
        with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_INVENTORY_UNSTABLE'):
            m.fetch_pages(
                'gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls',
                runner=FakeRun([[first], [second]] * 2), sleep=lambda _: None,
            )

    def test_issue_timestamp_change_still_holds_issue_priority_evidence(self):
        m = load()
        first = {**row(7), 'updated_at': '2026-11-16T20:00:00Z'}
        second = {**first, 'updated_at': '2026-11-16T20:01:00Z'}
        with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_INVENTORY_UNSTABLE'):
            m.fetch_pages(
                'gregoryharper84-ship-it/WOW-Dashboard', 'issues', '/issues',
                runner=FakeRun([[first], [second]] * 2), sleep=lambda _: None,
            )

    def test_reordered_identical_inventory_is_complete(self):
        m = load()
        result = m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls',
                              runner=FakeRun([[row(1), row(2)], [row(2), row(1)]]),
                              sleep=lambda _: None)
        self.assertEqual(result, [row(1), row(2)])

    def test_pr_change_during_census_recovers_only_after_two_stable_complete_scans(self):
        """A legitimate PR HEAD change is safe only after two later full scans agree."""
        m = load()
        before = {**row(100), 'body': 'Incident: #23',
                  'head': {'sha': 'a' * 40, 'ref': 'fix/controller'}}
        after = {**before, 'head': {'sha': 'b' * 40, 'ref': 'fix/controller'}}
        run = FakeRun([[before], [after], [after]])
        err = io.StringIO()
        with redirect_stderr(err):
            result = m.fetch_pages(
                'gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls',
                runner=run, sleep=lambda _: None,
            )
        self.assertEqual(result, [after])
        self.assertEqual(len(run.calls), 3)
        self.assertIn('ENGINEERING_INTAKE_SNAPSHOT_DRIFT prs scan=2', err.getvalue())
        self.assertIn('ENGINEERING_INTAKE_STABLE_AFTER_RETRY prs scan=3', err.getvalue())

    def test_persistent_pr_churn_has_bounded_fail_closed_diagnostics(self):
        m = load()
        before = {**row(100), 'body': 'Incident: #23'}
        after = {**before, 'body': 'Incident: #24'}
        run = FakeRun([[before], [after]] * 2)
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaisesRegex(m.IntakeFailure,
                                         'ENGINEERING_INTAKE_INVENTORY_UNSTABLE prs scans=4'):
                m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls',
                              runner=run, sleep=lambda _: None)
        self.assertEqual(len(run.calls), 4)
        self.assertIn('changed_ids=[100]', err.getvalue())

    def test_unstable_second_inventory_never_overwrites_prior_artifacts(self):
        m = load()
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / 'prs.json'
            dest.write_text('[{"sentinel":true}]')
            before = {**row(100), 'body': 'Incident: #23'}
            after = {**before, 'body': 'Incident: #24'}
            with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_INVENTORY_UNSTABLE'):
                m.collect(repo='gregoryharper84-ship-it/WOW-Dashboard', prs=dest,
                          runner=FakeRun([[before], [after]] * 2), sleep=lambda _: None)
            self.assertEqual(json.loads(dest.read_text()), [{'sentinel': True}])

    def test_duplicate_run_id_across_providers_is_rejected(self):
        m = load()
        payload = {'total_count': 1, 'workflow_runs': [worker(23)]}
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / 'runs.json'
            dest.write_text('[]')
            with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_DUPLICATE_ID'):
                m.collect(repo='gregoryharper84-ship-it/WOW-Dashboard', runs=dest,
                          runner=FakeRun([payload, payload]), sleep=lambda _: None)
            self.assertEqual(dest.read_text(), '[]')

    def test_duplicate_worker_id_across_pages_is_rejected(self):
        m = load()
        run = FakeRun([{'total_count': 3, 'workflow_runs': [worker(1), worker(2)]},
                       {'total_count': 3, 'workflow_runs': [worker(2)]}])
        with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_DUPLICATE_ID'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'runs', '/runs',
                          runner=run, sleep=lambda _: None, page_size=2)

    def test_worker_total_drift_across_pages_is_rejected(self):
        m = load()
        run = FakeRun([{'total_count': 3, 'workflow_runs': [worker(1), worker(2)]},
                       {'total_count': 2, 'workflow_runs': [worker(3)]}])
        with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_TOTAL_MISMATCH'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'runs', '/runs',
                          runner=run, sleep=lambda _: None, page_size=2)

    def test_api_error_in_later_inventory_preserves_every_output(self):
        m = load()
        with tempfile.TemporaryDirectory() as d:
            issues, prs = Path(d) / 'issues.json', Path(d) / 'prs.json'
            issues.write_text('[{"old":"issues"}]')
            prs.write_text('[{"old":"prs"}]')
            run = FakeRun([[row(1)], [row(1)], (1, ''), (1, ''), (1, '')])
            with self.assertRaises(m.IntakeFailure):
                m.collect(repo='gregoryharper84-ship-it/WOW-Dashboard', issues=issues, prs=prs,
                          runner=run, sleep=lambda _: None)
            self.assertEqual(json.loads(issues.read_text()), [{'old': 'issues'}])
            self.assertEqual(json.loads(prs.read_text()), [{'old': 'prs'}])

    def test_failed_atomic_replace_preserves_previous_file_and_cleans_temp(self):
        m = load()
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / 'runs.json'
            dest.write_text('[]')
            with patch.object(m.os, 'replace', side_effect=OSError('disk failure')):
                with self.assertRaises(OSError):
                    m._write_json_atomic(dest, [worker(23)])
            self.assertEqual(dest.read_text(), '[]')
            self.assertEqual(list(Path(d).iterdir()), [dest])

    def test_truncated_first_page_is_retried_and_complete(self):
        m = load()
        run = FakeRun([(0, '[{"number":'), [row(1)], [row(1)]])
        items = m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues', '/issues?state=open', runner=run,
                              sleep=lambda _: None, page_size=50)
        self.assertEqual(items, [row(1)])
        self.assertEqual(len(run.calls), 3)
        self.assertIn('page=1', run.calls[0][2])

    def test_failed_second_page_does_not_return_first_page(self):
        m = load()
        run = FakeRun([[row(i) for i in range(1, 51)], (1, ''), (1, ''), (1, '')])
        with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_API_FAILURE.*issues.*page=2'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues', '/issues?state=open', runner=run,
                          sleep=lambda _: None, page_size=50)
        self.assertEqual(len(run.calls), 4)

    def test_malformed_json_exhausted_is_explicit_failure(self):
        m = load()
        run = FakeRun([(0, '')] * 5)
        with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_JSON_INVALID'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues', '/issues?state=open', runner=run,
                          sleep=lambda _: None, page_size=50)

    def test_duplicate_cross_page_identity_is_held(self):
        m = load()
        # Every complete rescan repeats the duplicate, so it is not a moving page.
        run = FakeRun([[row(i) for i in range(1, 51)], [row(50)]] * 4)
        with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_DUPLICATE_ID'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues', '/issues?state=open', runner=run,
                          sleep=lambda _: None, page_size=50)
        self.assertEqual(len(run.calls), 8)

    def test_row_opened_mid_scan_restarts_the_whole_census(self):
        # Run 50964111031: a new row pushed an accepted row onto the next page.
        for kind in ('prs', 'issues'):
            with self.subTest(kind=kind):
                m = load()
                moved = [[row(3), row(2)], [row(2), row(1)]]
                stable = [[row(4), row(3)], [row(2), row(1)], []]
                run = FakeRun(moved + stable * 2)
                err = io.StringIO()
                with redirect_stderr(err):
                    result = m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', kind, '/items',
                                           runner=run, sleep=lambda _: None, page_size=2)
                # The row opened mid-scan is present; nothing was deduplicated.
                self.assertEqual([r['number'] for r in result], [4, 3, 2, 1])
                self.assertEqual(len(run.calls), 8)
                self.assertIn(f'ENGINEERING_INTAKE_CENSUS_MOVED {kind} scan=1 page=2', err.getvalue())
                self.assertIn(f'ENGINEERING_INTAKE_STABLE_AFTER_RETRY {kind} scan=3', err.getvalue())

    def test_moved_scan_never_counts_as_one_of_the_two_agreeing_scans(self):
        # stable, moved, stable: the two clean scans are not consecutive.
        m = load()
        stable = [[row(2), row(1)], []]
        moved = [[row(2), row(1)], [row(1)]]
        run = FakeRun(stable + moved + stable + stable)
        result = m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls',
                               runner=run, sleep=lambda _: None, page_size=2)
        self.assertEqual([r['number'] for r in result], [2, 1])
        self.assertEqual(len(run.calls), 8)

    def test_single_clean_scan_after_moved_scans_is_still_held(self):
        m = load()
        moved = [[row(2), row(1)], [row(1)]]
        run = FakeRun(moved * 3 + [[row(2), row(1)], []])
        with self.assertRaisesRegex(m.IntakeFailure,
                                     'ENGINEERING_INTAKE_INVENTORY_UNSTABLE prs scans=4'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls',
                          runner=run, sleep=lambda _: None, page_size=2)

    def test_duplicate_inside_one_page_is_corrupt_and_not_rescanned(self):
        m = load()
        run = FakeRun([[row(2), row(2)]])
        with self.assertRaisesRegex(m.IntakeFailure,
                                     'ENGINEERING_INTAKE_DUPLICATE_ID prs page=1 scope=page'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls',
                          runner=run, sleep=lambda _: None, page_size=2)
        self.assertEqual(len(run.calls), 1)

    def test_persistent_moving_census_writes_no_output(self):
        m = load()
        with tempfile.TemporaryDirectory() as tmp:
            issues, prs = Path(tmp) / 'issues.json', Path(tmp) / 'prs.json'
            issues.write_text('prior-issues')
            prs.write_text('prior-prs')
            full = [row(i) for i in range(1, 51)]
            run = FakeRun([[row(9)]] * 2 + [full, [row(50)]] * 4)
            with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_DUPLICATE_ID prs'):
                m.collect(repo='gregoryharper84-ship-it/WOW-Dashboard', issues=issues, prs=prs,
                          runner=run, sleep=lambda _: None)
            self.assertEqual(issues.read_text(), 'prior-issues')
            self.assertEqual(prs.read_text(), 'prior-prs')

    def test_worker_1000_cap_fails_closed_even_if_page_short(self):
        m = load()
        run = FakeRun([{'total_count': 1000, 'workflow_runs': [worker(1)]}])
        with self.assertRaisesRegex(m.IntakeFailure, 'WORKER_RUN_HISTORY_TRUNCATED'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'runs', '/actions/workflows/a.yml/runs', runner=run,
                          sleep=lambda _: None, page_size=50)

    def test_workflow_runs_mapped_and_validated(self):
        m = load()
        run = FakeRun([{'total_count': 1, 'workflow_runs': [worker(23)]}])
        items = m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'runs', '/actions/workflows/a.yml/runs', runner=run,
                              sleep=lambda _: None, page_size=50)
        self.assertEqual(items[0]['databaseId'], 23)
        self.assertEqual(items[0]['displayTitle'], 'worker incident=23')
        self.assertEqual(items[0]['updatedAt'], '2026-11-16T00:01:00Z')

    def test_issue_pr_rows_are_filtered_after_validated_raw_paging(self):
        m = load()
        issue_pr = {**row(2), 'pull_request': {'url': 'example'}}
        run = FakeRun([[row(1), issue_pr], [row(1), issue_pr]])
        self.assertEqual(m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues', '/issues?state=open',
                                       runner=run, sleep=lambda _: None), [row(1)])

    def test_shape_error_fails_closed_not_empty_success(self):
        m = load()
        run = FakeRun([{'error': 'not a list'}] * 5)
        with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_JSON_INVALID'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'prs', '/pulls?state=open',
                          runner=run, sleep=lambda _: None)

    def test_atomic_output_preserves_previous_file_on_error(self):
        m = load()
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / 'runs.json'
            dest.write_text('[{"sentinel":true}]')
            with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_JSON_INVALID'):
                m.collect(repo='gregoryharper84-ship-it/WOW-Dashboard', runs=dest, runner=FakeRun([(0, '')] * 5),
                          sleep=lambda _: None)
            self.assertEqual(json.loads(dest.read_text()), [{'sentinel': True}])

    def test_two_providers_join_without_losing_identity(self):
        m = load()
        data = [ {'total_count': 1, 'workflow_runs': [worker(1)]},
                 {'total_count': 1, 'workflow_runs': [worker(2)]} ]
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / 'runs.json'
            m.collect(repo='gregoryharper84-ship-it/WOW-Dashboard', runs=dest, runner=FakeRun(data),
                      sleep=lambda _: None)
            rows = json.loads(dest.read_text())
            self.assertEqual([x['databaseId'] for x in rows], [1, 2])

    def test_worker_total_count_mismatch_fails_closed(self):
        m = load()
        run = FakeRun([{'total_count': 2, 'workflow_runs': [worker(1)]}])
        with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_TOTAL_MISMATCH'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'runs',
                          '/actions/workflows/a.yml/runs', runner=run, sleep=lambda _: None)

    def test_empty_worker_history_is_valid(self):
        m = load()
        run = FakeRun([{'total_count': 0, 'workflow_runs': []}])
        self.assertEqual(m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'runs',
                           '/actions/workflows/a.yml/runs', runner=run, sleep=lambda _: None), [])

    def test_rate_limit_retries_fail_closed_without_response_text_in_logs(self):
        m = load()
        err = io.StringIO()
        run = FakeRun([(1, 'HTTP 403 API rate limit exceeded TOKEN_SECRET')] * 3)
        delays = []
        with redirect_stderr(err):
            with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_API_FAILURE.*attempts=3'):
                m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues', '/issues?state=open',
                              runner=run, sleep=delays.append)
        self.assertEqual(len(run.calls), 3)
        self.assertEqual(delays, [1.0, 2.0])
        self.assertNotIn('TOKEN_SECRET', err.getvalue())

    def test_transient_markup_page_retries_with_exponential_backoff_and_bounded_diagnostics(self):
        m = load()
        err = io.StringIO()
        delays = []
        run = FakeRun([(0, '<html>502 Bad Gateway</html>')] * 5)
        with redirect_stderr(err):
            with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_JSON_INVALID.*attempts=5'):
                m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues',
                              '/issues?state=open', runner=run, sleep=delays.append)
        self.assertEqual(delays, [1.0, 2.0, 4.0, 8.0])
        logged = err.getvalue()
        self.assertIn('head=markup', logged)
        self.assertIn('bytes=', logged)
        self.assertNotIn('Bad Gateway', logged)

    def test_non_text_rejected_page_diagnostic_does_not_log_content(self):
        m = load()
        err = io.StringIO()
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(
                args, 0, stdout=b'<html>502 Bad Gateway SECRET PAGE TEXT</html>', stderr='')

        with redirect_stderr(err):
            with self.assertRaisesRegex(m.IntakeFailure, 'ENGINEERING_INTAKE_JSON_INVALID.*attempts=5'):
                m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues',
                              '/issues?state=open', runner=runner, sleep=lambda _: None)
        self.assertEqual(len(calls), 5)
        logged = err.getvalue()
        self.assertIn('bytes=unknown', logged)
        self.assertNotIn('SECRET PAGE TEXT', logged)

    def test_closed_row_snapshot_race_recovers_within_retry_budget(self):
        m = load()
        delays = []
        closed = {**row(1), 'state': 'closed'}
        run = FakeRun([[closed], [row(1)], [row(1)]])
        result = m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues',
                               '/issues?state=open', runner=run, sleep=delays.append)
        self.assertEqual(result, [row(1)])
        self.assertEqual(delays, [1.0])

    def test_intake_decodes_utf8_independently_of_locale(self):
        m = load()
        seen = {}

        class Recorder(FakeRun):
            def __call__(self, args, **kwargs):
                seen.update(kwargs)
                return super().__call__(args, **kwargs)

        run = Recorder([[row(1)], [row(1)]])
        m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues',
                      '/issues?state=open', runner=run, sleep=lambda _: None)
        self.assertEqual(seen.get('encoding'), 'utf-8')
        self.assertNotIn('errors', seen)

    def test_transient_page_recovers_on_fifth_attempt(self):
        m = load()
        delays = []
        run = FakeRun([(0, '<html>502 Bad Gateway</html>')] * 4 + [[row(1)], [row(1)]])
        result = m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues',
                               '/issues?state=open', runner=run, sleep=delays.append)
        self.assertEqual(result, [row(1)])
        self.assertEqual(delays, [1.0, 2.0, 4.0, 8.0])
        self.assertEqual(len(run.calls), 6)

    def test_rejected_page_logs_underlying_shape_cause_not_page_content(self):
        m = load()
        err = io.StringIO()
        bad = {**row(1), 'state': 'closed', 'body': 'SECRET PAGE TEXT'}
        with redirect_stderr(err):
            with self.assertRaisesRegex(m.IntakeFailure, 'incomplete row ownership fields'):
                m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues',
                              '/issues?state=open', runner=FakeRun([[bad]] * 5),
                              sleep=lambda _: None)
        logged = err.getvalue()
        self.assertIn('reason=row=1 incomplete row ownership fields', logged)
        self.assertIn('head=array', logged)
        self.assertNotIn('SECRET PAGE TEXT', logged)

    def test_invalid_page_ceiling_survives_mixed_api_failures(self):
        cases = {
            'invalid_then_api': ([(0, ''), (1, 'x'), (1, 'x'), (1, 'x'), (1, 'x')],
                                 'ENGINEERING_INTAKE_API_FAILURE.*attempts=5'),
            'api_then_invalid': ([(1, 'x'), (0, ''), (0, ''), (0, ''), (0, '')],
                                 'ENGINEERING_INTAKE_JSON_INVALID.*attempts=5'),
        }
        for name, (responses, expected) in cases.items():
            with self.subTest(case=name):
                m = load()
                run = FakeRun(responses)
                delays = []
                with self.assertRaisesRegex(m.IntakeFailure, expected):
                    m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues',
                                  '/issues?state=open', runner=run, sleep=delays.append)
                self.assertEqual(len(run.calls), 5)
                self.assertEqual(delays, [1.0, 2.0, 4.0, 8.0])

    def test_retry_budget_bounds_total_backoff_across_pages(self):
        m = load()
        delays = []
        first = [row(i) for i in range(1, 51)]
        second = [row(i) for i in range(51, 101)]
        run = FakeRun([(0, '')] * 4 + [first] + [(0, '')] * 4 + [second] + [(0, '')])
        with self.assertRaisesRegex(m.IntakeFailure,
                                    'ENGINEERING_INTAKE_JSON_INVALID.*attempts=1.*retry_budget=exhausted'):
            m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'issues',
                          '/issues?state=open', runner=run, sleep=delays.append)
        self.assertEqual(len(run.calls), 11)
        self.assertEqual(delays, [1.0, 2.0, 4.0, 8.0] * 2)


    def test_invalid_worker_timestamp_never_leaks_untrusted_value(self):
        m = load()
        secret = 'PRIVATE_REJECTED_RESPONSE_CONTENT'
        bad = {**worker(23), 'created_at': secret}
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(m.IntakeFailure) as caught:
                m.fetch_pages('gregoryharper84-ship-it/WOW-Dashboard', 'runs',
                              '/actions/workflows/a.yml/runs',
                              runner=FakeRun([{'total_count': 1, 'workflow_runs': [bad]}] * 5),
                              sleep=lambda _: None)
        self.assertNotIn(secret, err.getvalue())
        self.assertNotIn(secret, str(caught.exception))
        self.assertIn('row=23 invalid worker timestamp created_at', str(caught.exception))

    def test_invalid_utf8_pr_ownership_bytes_are_rejected_and_retried(self):
        m = load()
        secret_body = b'[{"number":23,"state":"open","body":"Incident:\xff #23"}]'
        calls = []
        def runner(args, **kwargs):
            calls.append(kwargs)
            return subprocess.CompletedProcess(args, 0, stdout=secret_body, stderr=b'')
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / 'prs.json'
            dest.write_text('[{"number":999,"state":"open","body":"old"}]')
            with self.assertRaises(m.IntakeFailure):
                m.collect(repo='gregoryharper84-ship-it/WOW-Dashboard', prs=dest,
                          runner=runner, sleep=lambda _: None)
            self.assertEqual(len(calls), 5)
            self.assertTrue(all(call.get('encoding') == 'utf-8' for call in calls))
            self.assertTrue(all('errors' not in call for call in calls))
            self.assertEqual(json.loads(dest.read_text()),
                             [{'number': 999, 'state': 'open', 'body': 'old'}])
        # No selector input can be produced: collect fails before publishing an inventory.

if __name__ == '__main__':
    unittest.main()
