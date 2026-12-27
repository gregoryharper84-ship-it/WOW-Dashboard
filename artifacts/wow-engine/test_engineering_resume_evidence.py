"""Offline tests: a PR that cannot advance must not hold the resume slot (#1021)."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest

ENGINE = Path(__file__).resolve().parent
sys.path.insert(0, str(ENGINE))
from v17 import engineering_24x7_selector as selector  # noqa: E402
from v17 import engineering_delivery_pipeline as pipeline  # noqa: E402
from v17 import engineering_resume_evidence as evidence  # noqa: E402

MAIN = "f" * 40
REPO = evidence.REPO


def sha(number):
    return f"{number:040x}"


def issue(number, *tags, updated="2026-12-26T00:00:00Z"):
    return {"number": number, "state": "open", "updated_at": updated,
            "labels": [{"name": tag} for tag in tags]}


def pr(number, incident, **extra):
    return {"number": number, "state": "open", "draft": False,
            "body": f"Incident: #{incident}",
            "base": {"ref": "main", "repo": {"full_name": REPO}},
            "head": {"sha": sha(number), "repo": {"full_name": REPO}}, **extra}


def check(name, app, conclusion="success", title="PASS", ident=1, status="completed"):
    return {"id": ident, "name": name, "app": {"id": app}, "status": status,
            "conclusion": conclusion, "output": {"title": title, "summary": ""}}


APP_PASSES = [
    check(pipeline.INDEPENDENT_QA_CHECK, pipeline.QA_APP_ID, ident=2),
    check(pipeline.RELEASE_CHECK, pipeline.RELEASE_APP_ID, ident=3),
]


class GitHub:
    """Answers the two reads by head SHA and records every command."""

    def __init__(self, behind=None, checks=None, history=None, fail=(), files=None):
        self.behind, self.checks = behind or {}, checks or {}
        self.history, self.fail, self.calls = history or {}, fail, []
        self.files = files or ["artifacts/wow-engine/v17/ordinary_change.py"]

    def __call__(self, command, **_kwargs):
        self.calls.append(command)
        path = next(part for part in command if part.startswith("/repos/"))
        if any(word in path for word in self.fail):
            return SimpleNamespace(returncode=1, stdout="")
        if "/files" in path:
            return SimpleNamespace(returncode=0, stdout="".join(
                json.dumps(name) + "\n" for name in self.files))
        if "/compare/" in path:
            head = path.split("...")[1].split("?")[0]
            return SimpleNamespace(returncode=0, stdout=f"{self.behind.get(head, 0)}\n")
        head = path.split("/commits/")[1].split("/")[0]
        source = self.history if "filter=all" in path else self.checks
        return SimpleNamespace(returncode=0, stdout="".join(
            json.dumps(row) + "\n" for row in source.get(head, [])))


class AssessTests(unittest.TestCase):
    def assess(self, github):
        return evidence.assess(pr(10, 1), MAIN, runner=github)

    def test_head_behind_main_is_a_typed_hold_without_reading_checks(self):
        github = GitHub(behind={sha(10): 677}, checks={sha(10): APP_PASSES})
        result = self.assess(github)
        self.assertEqual((result["actionable"], result["decision"]),
                         (False, "STALE_HEAD_BEHIND_MAIN"))
        self.assertEqual(len(github.calls), 1)

    def test_current_head_with_both_app_passes_is_actionable(self):
        self.assertTrue(self.assess(GitHub(checks={sha(10): APP_PASSES}))["actionable"])

    def test_current_head_without_app_evidence_is_held(self):
        result = self.assess(GitHub())
        self.assertEqual((result["actionable"], result["decision"]), (False, "EVIDENCE_PENDING"))

    def test_older_signed_reject_in_history_still_binds(self):
        reject = check(pipeline.QA_CHECK, pipeline.QA_APP_ID, "failure", "REJECT: finding")
        result = self.assess(GitHub(checks={sha(10): APP_PASSES}, history={sha(10): [reject]}))
        self.assertEqual((result["actionable"], result["decision"]),
                         (False, "SEMANTIC_REJECT_SAME_SHA"))

    def test_unreadable_evidence_is_held_never_actionable(self):
        for word in ("/compare/", "/check-runs", "/files"):
            with self.subTest(word=word):
                result = self.assess(GitHub(checks={sha(10): APP_PASSES}, fail=(word,)))
                self.assertEqual((result["actionable"], result["decision"]),
                                 (False, "RESUME_EVIDENCE_UNREADABLE"))

    def test_absent_semantic_review_holds_a_change_it_applies_to(self):
        for path in (".github/workflows/x.yml", "CLAUDE.md", "render.yaml",
                     "artifacts/wow-engine/v17/engineering_24x7_selector.py",
                     "artifacts/wow-engine/v17/nfl_calibration.py",
                     "artifacts/wow-engine/migrations/20261227_x.sql"):
            with self.subTest(path=path):
                result = self.assess(GitHub(checks={sha(10): APP_PASSES}, files=["a.py", path]))
                self.assertEqual((result["actionable"], result["decision"]),
                                 (False, "SEMANTIC_REVIEW_REQUIRED"))

    def test_present_semantic_pass_satisfies_a_change_it_applies_to(self):
        review = check(pipeline.QA_CHECK, pipeline.QA_APP_ID, title="PASS")
        github = GitHub(checks={sha(10): [review, *APP_PASSES]}, files=["CLAUDE.md"])
        self.assertTrue(self.assess(github)["actionable"])

    def test_empty_or_truncated_file_list_requires_the_review(self):
        self.assertTrue(evidence.semantic_review_required([]))
        self.assertTrue(evidence.semantic_review_required(["a.py"] * evidence.GITHUB_FILE_LIMIT))

    def test_only_read_requests_are_made(self):
        github = GitHub(checks={sha(10): APP_PASSES})
        self.assess(github)
        for command in github.calls:
            self.assertEqual(command[:2], ["gh", "api"])
            self.assertFalse({"-X", "--method", "-f", "-F", "--input"} & set(command))


class SelectionTests(unittest.TestCase):
    def select(self, issues, prs, github, **kwargs):
        return selector.plan_with_resume_evidence(
            issues, prs, lambda row: evidence.assess(row, MAIN, runner=github), **kwargs)

    def test_stale_pr_with_old_passes_yields_to_next_pr_of_same_incident(self):
        # The #3104 case: exact old QA and Release passes, 677 commits behind.
        github = GitHub(behind={sha(3104): 677},
                        checks={sha(3104): APP_PASSES, sha(3374): APP_PASSES})
        prs = [pr(3104, 1988), pr(3374, 1988)]
        self.assertEqual(selector.plan([issue(1988, "P0")], prs)["pr"], 3104)
        result = self.select([issue(1988, "P0")], prs, github)
        self.assertEqual((result["action"], result["pr"]), ("RESUME_PR", 3374))
        self.assertEqual([(r["pr"], r["decision"]) for r in result["resume_held"]],
                         [(3104, "STALE_HEAD_BEHIND_MAIN")])

    def test_held_incident_yields_to_next_incident(self):
        issues = [issue(1, "P0", updated="2026-12-26T02:00:00Z"), issue(2, "P0")]
        github = GitHub(behind={sha(10): 5}, checks={sha(20): APP_PASSES})
        result = self.select(issues, [pr(10, 1), pr(20, 2)], github)
        self.assertEqual((result["action"], result["incident"]), ("RESUME_PR", 2))

    def test_all_held_is_typed_idle_and_never_a_duplicate_build(self):
        github = GitHub(behind={sha(10): 5, sha(11): 5})
        result = self.select([issue(1, "P0")], [pr(10, 1), pr(11, 1)], github)
        self.assertEqual((result["action"], result["reason"]),
                         ("IDLE", "ALL_RESUMABLE_PRS_HELD_BY_EVIDENCE"))
        self.assertEqual([r["pr"] for r in result["resume_held"]], [10, 11])
        self.assertFalse(result["can_execute"])

    def test_new_evidence_reenters_on_the_next_tick(self):
        args = ([issue(1, "P0")], [pr(10, 1)])
        self.assertEqual(self.select(*args, GitHub())["action"], "IDLE")
        self.assertEqual(self.select(*args, GitHub(checks={sha(10): APP_PASSES}))["action"],
                         "RESUME_PR")

    def test_build_still_comes_first_and_costs_no_evidence_reads(self):
        github = GitHub()
        result = self.select([issue(1, "P0"), issue(2, "P1")], [pr(10, 1)], github)
        self.assertEqual((result["action"], result["incident"]), ("BUILD", 2))
        self.assertEqual(github.calls, [])

    def test_draft_and_foreign_prs_keep_their_claim(self):
        foreign = pr(11, 1)
        foreign["head"]["repo"]["full_name"] = "someone/else"
        for prs in ([pr(10, 1, draft=True)], [pr(10, 1), foreign]):
            result = self.select([issue(1, "P0")], prs, GitHub(checks={sha(10): APP_PASSES}))
            self.assertEqual(result["action"], "IDLE")

    def test_assessment_limit_is_reported(self):
        prs = [pr(100 + n, 1) for n in range(selector.MAX_RESUME_ASSESSMENTS + 1)]
        github = GitHub(behind={row["head"]["sha"]: 1 for row in prs})
        result = self.select([issue(1, "P0")], prs, github)
        self.assertEqual((result["action"], result["reason"]),
                         ("IDLE", "RESUME_ASSESSMENT_LIMIT_REACHED"))
        self.assertEqual(len(github.calls), selector.MAX_RESUME_ASSESSMENTS)


class ManualOnlyReviewTests(unittest.TestCase):
    """The semantic review is manual-only; its absence cannot block forever."""

    def test_absent_manual_review_leaves_the_pinned_app_checks_in_charge(self):
        cases = [
            (APP_PASSES, "REVIEW_STAGE_ACCEPTED"),
            (APP_PASSES[:1], "RELEASE_EVIDENCE_PENDING"),
            (APP_PASSES[1:], "EVIDENCE_PENDING"),
            ([check(pipeline.INDEPENDENT_QA_CHECK, pipeline.RELEASE_APP_ID), APP_PASSES[1]],
             "QA_GATE_NOT_ACCEPTED"),
        ]
        for checks, expected in cases:
            with self.subTest(expected=expected):
                result = pipeline.reduce_pr(pr(10, 1), checks, sha(10), semantic_required=False)
                self.assertEqual(result["decision"], expected)
                self.assertFalse(result["merge_authorized"])
                self.assertFalse(result["review_approved"])

    def test_unverified_applicability_is_held(self):
        for required in (None, True):
            result = pipeline.reduce_pr(pr(10, 1), APP_PASSES, sha(10), semantic_required=required)
            self.assertEqual(result["decision"], "SEMANTIC_REVIEW_REQUIRED")

    def test_present_manual_review_still_binds(self):
        for conclusion, title, expected in (
                ("failure", "REJECT: finding", "SEMANTIC_REJECT_SAME_SHA"),
                ("failure", "HOLD", "INDEPENDENT_QA_NOT_ACCEPTED")):
            row = check(pipeline.QA_CHECK, pipeline.QA_APP_ID, conclusion, title)
            result = pipeline.reduce_pr(pr(10, 1), [row, *APP_PASSES], sha(10))
            self.assertEqual(result["decision"], expected)


class WiringTests(unittest.TestCase):
    def test_controller_reads_evidence_before_it_selects_and_keeps_the_receipt(self):
        workflow = (ENGINE.parents[1] / ".github/workflows/wow-engineering-24x7.yml").read_text()
        select = workflow.split("\n  select:\n", 1)[1].split("\n  resume:\n", 1)[0]
        self.assertIn('--resume-evidence-main-sha "$GITHUB_SHA"', select)
        self.assertIn("GH_TOKEN: ${{ github.token }}", select.split("id: plan", 1)[1])
        self.assertIn("name: engineering-selection-${{ github.run_id }}", select)

    def test_cli_refuses_an_abbreviated_main_sha(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("issues", "prs"):
                (root / name).write_text("[]")
            call = subprocess.run(
                [sys.executable, selector.__file__, "--issues", str(root / "issues"),
                 "--prs", str(root / "prs"), "--resume-evidence-main-sha", "abc",
                 "--output", str(root / "out")], capture_output=True)
            self.assertNotEqual(call.returncode, 0)
            self.assertFalse((root / "out").exists())


if __name__ == "__main__":
    unittest.main()
