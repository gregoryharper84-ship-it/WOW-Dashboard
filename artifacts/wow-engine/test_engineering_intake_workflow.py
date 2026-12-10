"""Prevent regression to unvalidated multi-page controller intake."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class WorkflowIntakeTests(unittest.TestCase):
    def test_helper_only_changes_trigger_controller_validation(self):
        wf = (ROOT / '.github/workflows/wow-engineering-24x7.yml').read_text()
        paths = wf.split('  pull_request:\n', 1)[1].split('\npermissions:', 1)[0]
        for path in ('v17/engineering_intake_api.py', 'test_engineering_intake_api.py',
                     'test_engineering_intake_workflow.py'):
            self.assertIn(f'"artifacts/wow-engine/{path}"', paths)

    def test_five_minute_intake_cannot_fan_out_after_every_workflow_completion(self):
        wf = (ROOT / '.github/workflows/wow-engineering-24x7.yml').read_text()
        triggers = wf.split('\non:\n', 1)[1].split('\npermissions:', 1)[0]
        self.assertIn('cron: "*/5 * * * *"', triggers)
        self.assertNotIn('\n  workflow_run:', triggers)
        self.assertIn('\n  issues:', triggers)
        self.assertIn('\n  pull_request_target:', triggers)
        self.assertIn('\n  workflow_dispatch:', triggers)
        self.assertIn('\n  pull_request:', triggers)
        # The exact selector must still run for scheduled and owner-targeted
        # paths; disabling the fan-out is not disabling all autonomous work.
        self.assertIn("github.event_name != 'pull_request'", wf)
        self.assertIn('python artifacts/wow-engine/v17/engineering_intake_api.py', wf)

    def test_every_intake_stage_uses_verified_pager(self):
        wf = (ROOT / '.github/workflows/wow-engineering-24x7.yml').read_text()
        self.assertEqual(wf.count('python artifacts/wow-engine/v17/engineering_intake_api.py'), 5)
        self.assertNotIn('gh api --paginate "/repos/$GITHUB_REPOSITORY/issues?', wf)
        self.assertNotIn('gh api --paginate "/repos/$GITHUB_REPOSITORY/pulls?', wf)
        self.assertNotIn('"$RUNNER_TEMP/fresh-runs.json" | jq', wf)
        self.assertIn('--worker "$worker" --runs "$RUNNER_TEMP/observed-runs.json"', wf)
        self.assertIn('--issues "$RUNNER_TEMP/issues.json"', wf)
        self.assertIn('--prs "$RUNNER_TEMP/prs.json"', wf)

    def test_intake_and_evidence_jobs_have_required_read_scopes(self):
        wf = (ROOT / '.github/workflows/wow-engineering-24x7.yml').read_text()
        workflow_perms = wf.split('\npermissions:\n', 1)[1].split('\n\nconcurrency:', 1)[0]
        self.assertIn('issues: read', workflow_perms)
        self.assertIn('pull-requests: read', workflow_perms)
        blocks = {
            'test': wf.split('\n  test:\n', 1)[1].split('\n  select:\n', 1)[0],
            'resume': wf.split('\n  resume:\n', 1)[1].split('\n  dispatch:\n', 1)[0],
            'dispatch': wf.split('\n  dispatch:\n', 1)[1],
        }
        required = {
            'test': ('contents: read', 'actions: read', 'issues: read',
                     'pull-requests: read', 'checks: read'),
            'resume': ('contents: read', 'actions: read', 'pull-requests: read', 'checks: read'),
            'dispatch': ('contents: read', 'actions: write', 'issues: read', 'pull-requests: read'),
        }
        for job, scopes in required.items():
            perms = blocks[job].split('    permissions:\n', 1)[1].split('\n    steps:', 1)[0]
            for scope in scopes:
                self.assertIn(scope, perms)
            if job == 'test':
                self.assertNotIn(': write', perms)
        select_block = wf.split('\n  select:\n', 1)[1].split('\n  resume:\n', 1)[0]
        self.assertNotIn('    permissions:', select_block)

    def test_provider_inventory_history_is_still_strictly_bounded(self):
        helper = (ROOT / 'artifacts/wow-engine/v17/engineering_intake_api.py').read_text()
        self.assertIn("LIMITS = {'issues': 5000, 'prs': 2000, 'runs': 999}", helper)
        self.assertIn('WORKER_RUN_HISTORY_TRUNCATED', helper)
        self.assertIn('ENGINEERING_INTAKE_DUPLICATE_ID', helper)
        self.assertIn('ENGINEERING_INTAKE_TOTAL_MISMATCH', helper)
        self.assertIn('ENGINEERING_INTAKE_REPOSITORY_UNTRUSTED', helper)


if __name__ == '__main__':
    unittest.main()
