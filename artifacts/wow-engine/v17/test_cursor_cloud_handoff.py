"""Deterministic no-network tests for the Cursor engineering handoff."""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import BytesIO, StringIO
from urllib import error, parse
from unittest.mock import patch

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
sys.path.insert(0, str(HERE))
import engineering_remote_fallback as remote

spec = importlib.util.spec_from_file_location("cursor_cloud_handoff", HERE / "cursor_cloud_handoff.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
SHA = "a" * 40
REPO = "gregoryharper84-ship-it/WOW-Dashboard"
INCIDENT = 2008
ACTOR = "gregoryharper84-ship-it"
MAIN_SHA = "c" * 40


def pr(sha=SHA, repo=REPO, state="open", base="main", body="Incident: #2008"):
    return {"number": 1948, "state": state, "body": body,
            "head": {"sha": sha, "ref": "fix/daily", "repo": {"full_name": repo}},
            "base": {"ref": base}}


def issue(number=INCIDENT, state="open", repo=REPO):
    return {"number": number, "state": state,
            "html_url": f"https://github.com/{repo}/issues/{number}"}


def dispatch(*args, **kwargs):
    kwargs.setdefault("incident_number", INCIDENT)
    kwargs.setdefault("actor", ACTOR)
    return mod.dispatch(*args, **kwargs)


class FakeApi:
    def __init__(self, *, global_agents=None, pr_agents=None, global_next=None,
                 pr_next=None, issue_data=None, stale_pr_read=None,
                 malformed_pr_read=None, post_result=None, post_error=None,
                 moved_branch_read=None,
                 fail_ledger_write=False, identity=None, repositories=None,
                 global_pages=None, pr_pages=None):
        self.calls = []
        self.comments = []
        self.cursor_posts = []
        self.global_agents = global_agents or []
        self.pr_agents = pr_agents or []
        self.global_next = global_next
        self.pr_next = pr_next
        self.issue_data = issue_data or issue()
        self.stale_pr_read = stale_pr_read
        self.malformed_pr_read = malformed_pr_read
        self.moved_branch_read = moved_branch_read
        self.pr_reads = 0
        self.post_result = post_result
        self.post_error = post_error
        self.fail_ledger_write = fail_ledger_write
        self.identity = identity if identity is not None else {
            "apiKeyName": "private key label", "createdAt": "2026-01-01T00:00:00Z",
            "userId": 42, "userEmail": "private@example.invalid",
        }
        self.repositories = repositories if repositories is not None else {
            "items": [{"url": f"https://github.com/{REPO}"}],
        }
        self.global_pages = global_pages
        self.pr_pages = pr_pages

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if "/pulls/" in url:
            self.pr_reads += 1
            if self.pr_reads == self.malformed_pr_read:
                return []
            response = pr(sha="b" * 40) if self.pr_reads == self.stale_pr_read else pr()
            if self.pr_reads == self.moved_branch_read:
                response["head"]["ref"] = "fix/moved"
            return response
        if "/issues/comments/" in url and kwargs.get("method") == "PATCH":
            self.comments[0]["body"] = kwargs["body"]["body"]
            return self.comments[0]
        if "/issues/1138/comments" in url:
            if kwargs.get("body") is not None:
                if self.fail_ledger_write:
                    raise remote.ProviderUnavailable("HTTP_403")
                saved = {"id": 55, "body": kwargs["body"]["body"]}
                self.comments.append(saved)
                return saved
            return self.comments
        if f"/issues/{INCIDENT}" in url:
            return self.issue_data
        if "/commits/main" in url:
            return {"sha": MAIN_SHA}
        if url == mod.CURSOR_API + "/v1/me":
            return self.identity
        if url.split("?", 1)[0] == mod.CURSOR_API + "/v1/repositories":
            return self.repositories
        if "/v1/agents" in url:
            if kwargs.get("method") == "POST":
                self.cursor_posts.append(kwargs)
                if self.post_error is not None:
                    raise self.post_error
                if self.post_result is not None:
                    return self.post_result
                return {"agent": {"id": kwargs["body"]["agentId"]},
                        "run": {"id": "run-example", "status": "CREATING"}}
            query = parse.parse_qs(parse.urlsplit(url).query)
            cursor = query.get("cursor", [None])[0]
            if "prUrl" in query:
                if self.pr_pages is not None:
                    return self.pr_pages[cursor]
                response = {"items": self.pr_agents}
                if self.pr_next:
                    response["nextCursor"] = self.pr_next
                return response
            if self.global_pages is not None:
                return self.global_pages[cursor]
            response = {"items": self.global_agents}
            if self.global_next:
                response["nextCursor"] = self.global_next
            return response
        raise AssertionError(url)


class HandoffTests(unittest.TestCase):
    def test_entitlement_preflight_is_read_only_and_minimal(self):
        api = FakeApi(repositories={"items": [
            {"url": "https://github.com/another/private-repo"},
            {"url": f"https://github.com/{REPO.lower()}"},
        ]})
        receipt = mod.repository_entitlement(REPO, "cursor", api)
        self.assertEqual(receipt, {"credential_kind": "user",
                                  "repository_entitled": True})
        self.assertEqual([u for u, _ in api.calls], [
            mod.CURSOR_API + "/v1/me",
            mod.CURSOR_API + "/v1/repositories?limit=100",
        ])
        self.assertTrue(all(k.get("basic") and k.get("method", "GET") == "GET"
                            for _, k in api.calls))
        self.assertNotIn("private", json.dumps(receipt))
        self.assertEqual(api.cursor_posts, [])
        self.assertEqual(api.comments, [])

    def test_absent_repo_blocks_before_reservation_and_create(self):
        api = FakeApi(repositories={"items": [
            {"url": f"https://github.com/{REPO}-different"},
        ]})
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix it", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_REPOSITORY_NOT_ENTITLED")
        self.assertIs(cm.exception.details["repository_entitled"], False)
        self.assertEqual(api.cursor_posts, [])
        self.assertEqual(api.comments, [])

    def test_service_key_empty_inventory_is_unverified_not_denied(self):
        api = FakeApi(identity={"apiKeyName": "service", "createdAt": "2026-01-01T00:00:00Z"},
                      repositories={"items": []})
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix it", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_SERVICE_ACCOUNT_ENTITLEMENT_UNVERIFIED")
        self.assertIsNone(cm.exception.details["repository_entitled"])
        self.assertEqual(api.cursor_posts, [])
        self.assertEqual(api.comments, [])

    def test_malformed_entitlement_inventory_fails_closed(self):
        malformed_values = (
            [], {},
            {"items": [{"url": f"https://github.com/{REPO}"}, {"url": None}]},
            {"items": [{"url": f"https://github.com/{REPO}?fake=1"}]},
        )
        for value in malformed_values:
            with self.subTest(value=value):
                api = FakeApi(repositories=value)
                with self.assertRaises(mod.HandoffBlocked) as cm:
                    dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
                self.assertEqual(cm.exception.code, "CURSOR_REPOSITORY_INVENTORY_UNVERIFIED")
                self.assertEqual(api.cursor_posts, [])
                self.assertEqual(api.comments, [])
        api = FakeApi(repositories={"items": [], "nextCursor": "more"})
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_REPOSITORY_INVENTORY_UNVERIFIED")
        self.assertEqual(cm.exception.details["reason"], "CURSOR_REPOSITORY_CURSOR_REPEATED")
        self.assertFalse(cm.exception.details["inventory_complete"])

    def test_invalid_identity_response_fails_before_repository_read(self):
        for identity in ({}, {"apiKeyName": "key", "createdAt": "date", "userId": True},
                         {"apiKeyName": "key", "createdAt": "date", "userId": None}):
            with self.subTest(identity=identity):
                api = FakeApi(identity=identity)
                with self.assertRaises(mod.HandoffBlocked) as cm:
                    dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
                self.assertEqual(cm.exception.code, "CURSOR_CREDENTIAL_IDENTITY_UNVERIFIED")
                self.assertFalse(any(u.split("?", 1)[0].endswith("/v1/repositories") for u, _ in api.calls))
                self.assertEqual(api.cursor_posts, [])

    def test_400_classifies_allowlisted_code_but_never_message(self):
        for raw_code, expected in (
            ("VALIDATION_ERROR", "CURSOR_REQUEST_VALIDATION_FAILED"),
            ("repository_access", "CURSOR_PROVIDER_REPOSITORY_ACCESS_DENIED"),
            ("unknown-private-code", "CURSOR_BAD_REQUEST_OR_REPOSITORY_ACCESS"),
        ):
            with self.subTest(raw_code=raw_code):
                body = json.dumps({"error": {"code": raw_code, "message": "private-token"}}).encode()
                exc = error.HTTPError("https://api.cursor.com/v1/agents", 400, "blocked", {}, BytesIO(body))
                with patch.object(mod.request, "urlopen", side_effect=exc):
                    with self.assertRaises(mod.HandoffBlocked) as cm:
                        mod.api_json("https://api.cursor.com/v1/agents", token="fake", basic=True,
                                     method="POST", body={"agentId": "test"})
                self.assertEqual(cm.exception.code, expected)
                self.assertEqual(cm.exception.details["provider_http_status"], 400)
                self.assertNotIn("private", json.dumps(cm.exception.details))

    def test_400_untrusted_or_oversized_body_stays_generic(self):
        for raw in (b'{"error":{"message":"validation_error"}}',
                    b'{"error":{"code":"validation_error","code":"repository_access"}}',
                    b'{"error":{"code":"validation_error","message":"' + b'x'*5000 + b'"}}',
                    b'not JSON', b'[]'):
            with self.subTest(raw=raw[:100]):
                exc = error.HTTPError("https://api.cursor.com/v1/agents", 400, "blocked", {}, BytesIO(raw))
                with patch.object(mod.request, "urlopen", side_effect=exc):
                    with self.assertRaises(mod.HandoffBlocked) as cm:
                        mod.api_json("https://api.cursor.com/v1/agents", token="fake", basic=True,
                                     method="POST", body={"agentId": "test"})
                self.assertEqual(cm.exception.code, "CURSOR_BAD_REQUEST_OR_REPOSITORY_ACCESS")

    def test_entitlement_mode_never_enters_provider_control_or_launch_pilot(self):
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/wow-v17-engineering-provider-dispatcher.yml").read_text()
        )
        inputs = workflow[True]["workflow_dispatch"]["inputs"]
        self.assertIn("entitlement", inputs["cursor_verification_pilot"]["options"])
        control = workflow["jobs"]["provider-control"]
        self.assertIn("inputs.cursor_verification_pilot != 'entitlement'", control["if"])
        job = workflow["jobs"]["cursor-entitlement-preflight"]
        self.assertIn("github.actor == 'gregoryharper84-ship-it'", job["if"])
        self.assertIn("github.triggering_actor == github.actor", job["if"])
        self.assertIn("github.ref == 'refs/heads/main'", job["if"])
        self.assertIn("inputs.cursor_verification_pilot == 'entitlement'", job["if"])
        self.assertEqual(job["permissions"], {"contents": "read"})
        command = " ".join(step.get("run", "") for step in job["steps"])
        self.assertIn("--preflight-only", command)
        self.assertNotIn("--task", command)
        self.assertNotIn("gh workflow run", command)
        self.assertNotIn("'entitlement'", workflow["jobs"]["cursor-verification-pilot"]["if"])
        self.assertIn("inputs.cursor_verification_pilot == 'entitlement'", workflow["concurrency"]["group"])
        self.assertEqual(job["steps"][0]["with"]["persist-credentials"], False)
        self.assertEqual(job["steps"][1]["env"], {"CURSOR_API_KEY": "${{ secrets.CURSOR_API_KEY }}"})

    def test_preflight_cli_never_dispatches_and_writes_redacted_receipt(self):
        for extra, result, expected, exit_code in (
            ([], {"credential_kind": "user", "repository_entitled": True},
             "CURSOR_REPOSITORY_ENTITLEMENT_VERIFIED", 0),
            ([], mod.HandoffBlocked("CURSOR_SERVICE_ACCOUNT_ENTITLEMENT_UNVERIFIED",
                                    credential_kind="service_account", repository_entitled=None),
             "CURSOR_SERVICE_ACCOUNT_ENTITLEMENT_UNVERIFIED", 1),
            (["--pr-number", "private-input"], None,
             "CURSOR_PREFLIGHT_LAUNCH_INPUTS_NOT_ALLOWED", 1),
        ):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as temp:
                receipt_path = pathlib.Path(temp) / "entitlement.json"
                args = ["cursor_cloud_handoff.py", "--repo", REPO, "--preflight-only",
                        "--receipt", str(receipt_path), *extra]
                stdout = StringIO()
                with patch.object(sys, "argv", args), \
                        patch.dict(os.environ, {"CURSOR_API_KEY": "private-key"}), \
                        patch.object(mod, "dispatch", side_effect=AssertionError("launch forbidden")) as launch, \
                        patch.object(mod, "repository_entitlement") as preflight, redirect_stdout(stdout):
                    if isinstance(result, Exception):
                        preflight.side_effect = result
                    else:
                        preflight.return_value = result
                    self.assertEqual(mod.main(), exit_code)
                    launch.assert_not_called()
                    if extra:
                        preflight.assert_not_called()
                    else:
                        preflight.assert_called_once_with(REPO, "private-key")
                raw = receipt_path.read_text()
                receipt = json.loads(raw)
                self.assertEqual(receipt.get("code", receipt["status"]), expected)
                self.assertFalse(receipt["can_execute"])
                self.assertFalse(receipt["production_verified"])
                self.assertEqual(receipt["terminal_authority"], "V17_TERMINAL_REDUCER")
                self.assertNotIn("private", raw)
                self.assertNotIn("private", stdout.getvalue())

    def test_preflight_missing_key_makes_no_network_call(self):
        api = FakeApi()
        with self.assertRaises(mod.HandoffBlocked) as cm:
            mod.repository_entitlement(REPO, "", api)
        self.assertEqual(cm.exception.code, "CURSOR_API_KEY_MISSING")
        self.assertEqual(api.calls, [])

    def test_stable_deterministic_agent_id(self):
        first = mod.agent_id(REPO, 1948, SHA)
        self.assertEqual(first, mod.agent_id(REPO, 1948, SHA))
        self.assertNotEqual(first, mod.agent_id(REPO, 1948, "b" * 40))
        self.assertTrue(first.startswith("bc-"))

    def test_payload_same_pr_no_auto_pr(self):
        data = mod.payload(REPO, 1948, SHA, "Fix existing tests")
        self.assertTrue(data["workOnCurrentBranch"])
        self.assertFalse(data["autoCreatePR"])
        self.assertEqual(data["repos"][0]["prUrl"], f"https://github.com/{REPO}/pull/1948")
        self.assertIn("can_execute=false", data["prompt"]["text"])

    def test_reject_invalid_task(self):
        for task in ("", " " * 5, "x" * 4001):
            with self.assertRaises(mod.HandoffBlocked):
                mod.payload(REPO, 1948, SHA, task)

    def test_reject_stale_fork_closed_wrong_base(self):
        for data, reason in [
            (pr(sha="b" * 40), "CURSOR_STALE_PR_HEAD"),
            (pr(repo="someone/other"), "CURSOR_FORK_HEAD_UNSUPPORTED"),
            (pr(state="closed"), "CURSOR_PR_NOT_OPEN_OR_MISMATCH"),
            (pr(base="feature"), "CURSOR_UNEXPECTED_BASE_BRANCH"),
        ]:
            with self.subTest(reason=reason):
                with self.assertRaises(mod.HandoffBlocked) as cm:
                    mod.validate_pr(data, repo=REPO, number=1948, sha=SHA,
                                   incident_number=INCIDENT)
                self.assertEqual(cm.exception.code, reason)

    def test_reject_pr_without_exact_incident_binding(self):
        with self.assertRaises(mod.HandoffBlocked) as cm:
            mod.validate_pr(pr(body="Incident: #2008\nIncident: #2009"),
                            repo=REPO, number=1948, sha=SHA,
                            incident_number=INCIDENT)
        self.assertEqual(cm.exception.code, "CURSOR_PR_INCIDENT_MISMATCH")

    def test_malformed_pr_shape_fails_with_typed_error(self):
        malformed = (
            {"number": 1948, "state": "open", "head": [], "base": {}},
            pr(body=[]),
        )
        for data in malformed:
            with self.subTest(data=data), self.assertRaises(mod.HandoffBlocked) as cm:
                mod.validate_pr(data, repo=REPO, number=1948, sha=SHA,
                                incident_number=INCIDENT)
            self.assertEqual(cm.exception.code, "CURSOR_GITHUB_PR_RESPONSE_INVALID")

    def test_missing_key_fails_before_network(self):
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix it", "gh", "")
        self.assertEqual(cm.exception.code, "CURSOR_API_KEY_MISSING")

    def test_invalid_cli_numbers_write_typed_receipts(self):
        for pr_number, incident_number, expected in (
            ("not-a-number", "2008", "CURSOR_PR_NUMBER_INVALID"),
            ("1948", "not-a-number", "CURSOR_INCIDENT_ID_INVALID"),
        ):
            with self.subTest(expected=expected):
                with tempfile.TemporaryDirectory() as temp:
                    receipt_path = pathlib.Path(temp) / "receipt.json"
                    args = [
                        "cursor_cloud_handoff.py", "--repo", REPO,
                        "--pr-number", pr_number, "--incident-number", incident_number,
                        "--actor", ACTOR, "--expected-head", SHA, "--task", "Fix it",
                        "--receipt", str(receipt_path),
                    ]
                    with patch.object(sys, "argv", args), \
                            patch.dict(os.environ, {"GH_TOKEN": "gh", "CURSOR_API_KEY": "cursor"}), \
                            redirect_stdout(StringIO()):
                        self.assertEqual(mod.main(), 1)
                    receipt = json.loads(receipt_path.read_text())
                    self.assertEqual(receipt["code"], expected)
                    self.assertFalse(receipt["can_execute"])

    def test_invalid_owner_fails_before_network(self):
        calls = []
        with self.assertRaises(mod.HandoffBlocked) as cm:
            mod.dispatch(REPO, 1948, SHA, "Fix it", "gh", "cursor",
                         lambda *args, **kwargs: calls.append(args),
                         incident_number=INCIDENT, actor="untrusted-user")
        self.assertEqual(cm.exception.code, "CURSOR_OWNER_NOT_AUTHORIZED")
        self.assertEqual(calls, [])

    def test_invalid_or_missing_incident_fails_before_cursor_api(self):
        api = FakeApi(issue_data=issue(state="closed"))
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix it", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_INCIDENT_NOT_OPEN_OR_MISMATCH")
        self.assertEqual(api.cursor_posts, [])
        self.assertEqual(len(api.calls), 2)

        with self.assertRaises(mod.HandoffBlocked) as cm:
            mod.dispatch(REPO, 1948, SHA, "Fix it", "gh", "cursor",
                         incident_number=None, actor=ACTOR)
        self.assertEqual(cm.exception.code, "CURSOR_INCIDENT_ID_INVALID")

    def test_active_agent_prevents_post(self):
        api = FakeApi(pr_agents=[{"id": "bc-prior", "status": "ACTIVE"}])
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix it", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_ACTIVE_PR_AGENT_EXISTS")
        self.assertEqual(api.cursor_posts, [])
        self.assertEqual(len(api.calls), 5)

    def test_incomplete_inventory_fails_closed(self):
        api = FakeApi(pr_pages={
            None: {"items": [], "nextCursor": "next"},
            "next": {"items": [], "nextCursor": "next"},
        })
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_AGENT_INVENTORY_CURSOR_REPEATED")
        self.assertEqual(api.cursor_posts, [])
        self.assertEqual(api.comments, [])

    def test_head_changes_between_checks_no_post(self):
        api = FakeApi(stale_pr_read=2)
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_STALE_PR_HEAD")
        self.assertEqual(api.cursor_posts, [])

    def test_branch_moved_after_reservation_never_posts_and_preserves_hold(self):
        api = FakeApi(moved_branch_read=3)
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_RESERVATION_BRANCH_MISMATCH")
        self.assertEqual(api.cursor_posts, [])
        reservation = remote.reservations(api.comments)[0][1]
        self.assertEqual(reservation["branch"], "fix/daily")
        self.assertTrue(reservation["hold"])

    def test_malformed_pr_recheck_fails_typed_before_lease_or_create(self):
        api = FakeApi(malformed_pr_read=2)
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_GITHUB_PR_RESPONSE_INVALID")
        self.assertEqual(api.cursor_posts, [])
        self.assertEqual(api.comments, [])

    def test_shared_remote_or_local_writer_lease_blocks_billable_dispatch(self):
        remote_hold = remote.receipt(
            "REMOTE_LAUNCH_RESERVED", provider="copilot", incident_id="99",
            main_sha=MAIN_SHA, hold=True,
        )
        api = FakeApi()
        api.comments = [{"id": 10, "body": remote._body(remote_hold)}]
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_SHARED_WRITER_LEASE_ACTIVE")
        self.assertEqual(api.cursor_posts, [])

        api = FakeApi()
        api.comments = [{"body": "<!-- WOW_DUAL_STREAM_HEARTBEAT:GLOBAL -->\n"
                                "- worker_mode: RUNNING\n- lease_expires_at: "
                                "2999-01-01T00:00:00Z"}]
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_SHARED_WRITER_LEASE_ACTIVE")
        self.assertEqual(api.cursor_posts, [])

    def test_success_returns_queued_not_production_verified(self):
        api = FakeApi()
        result = dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(result["status"], "CURSOR_AGENT_ENQUEUED")
        self.assertFalse(result["production_verified"])
        self.assertEqual(result["incident_number"], INCIDENT)
        self.assertEqual(result["stages"], {
            "TASK_DISPATCHED": "CONFIRMED",
            "CURSOR_AGENT_STARTED": "NOT_CONFIRMED",
            "CODE_VERIFIED": "NOT_VERIFIED",
            "PRODUCTION_VERIFIED": "NOT_VERIFIED",
        })
        self.assertEqual(result["writer_lease_comment_id"], 55)
        self.assertEqual(result["writer_lease_status"], "CURSOR_AGENT_ENQUEUED")
        self.assertTrue(result["cursor_inventory"]["global"]["is_complete"])
        self.assertTrue(result["cursor_inventory"]["pr"]["is_complete"])
        self.assertEqual(result["cursor_inventory"]["global"]["pages_scanned"], 1)
        self.assertEqual(result["cursor_inventory"]["pr"]["pages_scanned"], 1)
        self.assertEqual(remote.reservations(api.comments)[0][1]["branch"], "fix/daily")
        self.assertEqual(len(api.cursor_posts), 1)
        self.assertLess(
            next(i for i, (url, kwargs) in enumerate(api.calls)
                 if url.endswith(remote.LEDGER) and kwargs.get("body")),
            next(i for i, (url, kwargs) in enumerate(api.calls)
                 if "/v1/agents" in url and kwargs.get("method") == "POST"),
        )
        self.assertTrue(remote.reservations(api.comments)[0][1]["hold"])

    def test_global_active_agent_prevents_new_charge(self):
        api = FakeApi(global_agents=[{"status": "ACTIVE", "id": "bc-other"}])
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_GLOBAL_ACTIVE_AGENT_EXISTS")
        self.assertEqual(api.cursor_posts, [])
        self.assertEqual(len(api.calls), 4)

    def test_global_paginated_inventory_scans_all_pages_before_reservation(self):
        api = FakeApi(global_pages={
            None: {"items": [{"id": "agent-1", "status": "IDLE"}], "nextCursor": "page-2"},
            "page-2": {"items": [{"id": "agent-2", "status": "ACTIVE"}]},
        })
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_GLOBAL_ACTIVE_AGENT_EXISTS")
        self.assertEqual(api.cursor_posts, [])
        self.assertEqual(api.comments, [])


    def test_cursor_inventory_three_page_happy_path_and_empty_middle_page(self):
        pages = {
            None: {"items": [{"id": "agent-1", "status": "IDLE"}], "nextCursor": "opaque-A"},
            "opaque-A": {"items": [], "nextCursor": "opaque-B"},
            "opaque-B": {"items": [{"id": "agent-3", "status": "ARCHIVED"}]},
        }
        calls = []
        def api(url, **kwargs):
            calls.append(url)
            cursor = parse.parse_qs(parse.urlsplit(url).query).get("cursor", [None])[0]
            return pages[cursor]
        result = mod.cursor_agent_inventory(api, token="cursor")
        self.assertTrue(result["is_complete"])
        self.assertEqual(result["pages_scanned"], 3)
        self.assertEqual(result["items_scanned"], 2)
        self.assertEqual([x["id"] for x in result["items"]], ["agent-1", "agent-3"])
        self.assertEqual(parse.parse_qs(parse.urlsplit(calls[1]).query)["cursor"], ["opaque-A"])
        self.assertEqual(parse.parse_qs(parse.urlsplit(calls[2]).query)["cursor"], ["opaque-B"])

    def test_cursor_inventory_rejects_duplicate_id_across_pages(self):
        pages = {
            None: {"items": [{"id": "same", "status": "IDLE"}], "nextCursor": "p2"},
            "p2": {"items": [{"id": "same", "status": "ARCHIVED"}]},
        }
        def api(url, **kwargs):
            cursor = parse.parse_qs(parse.urlsplit(url).query).get("cursor", [None])[0]
            return pages[cursor]
        with self.assertRaises(mod.HandoffBlocked) as cm:
            mod.cursor_agent_inventory(api, token="cursor")
        self.assertEqual(cm.exception.code, "CURSOR_AGENT_INVENTORY_DUPLICATE_ID")
        self.assertFalse(cm.exception.details["inventory_complete"])

    def test_cursor_inventory_rejects_malformed_page_and_item(self):
        for response, expected in (
            ({"agents": []}, "CURSOR_AGENT_INVENTORY_RESPONSE_INVALID"),
            ({"items": [{}]}, "CURSOR_AGENT_INVENTORY_ITEM_INVALID"),
            ({"items": [{"id": "x", "status": "UNKNOWN"}]}, "CURSOR_AGENT_INVENTORY_ITEM_INVALID"),
            ({"items": [], "nextCursor": 42}, "CURSOR_AGENT_INVENTORY_CURSOR_INVALID"),
        ):
            with self.subTest(expected=expected):
                with self.assertRaises(mod.HandoffBlocked) as cm:
                    mod.cursor_agent_inventory(lambda *_a, **_k: response, token="cursor")
                self.assertEqual(cm.exception.code, expected)
                self.assertFalse(cm.exception.details["inventory_complete"])

    def test_cursor_inventory_rejects_max_pages_and_repeated_cursor(self):
        def repeated(url, **kwargs):
            return {"items": [], "nextCursor": "repeat"}
        with self.assertRaises(mod.HandoffBlocked) as cm:
            mod.cursor_agent_inventory(repeated, token="cursor", max_pages=2)
        self.assertEqual(cm.exception.code, "CURSOR_AGENT_INVENTORY_CURSOR_REPEATED")
        def endless(url, **kwargs):
            cursor = parse.parse_qs(parse.urlsplit(url).query).get("cursor", [None])[0]
            return {"items": [], "nextCursor": f"p{1 if cursor is None else int(cursor[1:]) + 1}"}
        with self.assertRaises(mod.HandoffBlocked) as cm:
            mod.cursor_agent_inventory(endless, token="cursor", max_pages=2)
        self.assertEqual(cm.exception.code, "CURSOR_AGENT_INVENTORY_PAGE_LIMIT_EXCEEDED")

    def test_pr_active_agent_on_later_page_blocks_reservation(self):
        api = FakeApi(pr_pages={
            None: {"items": [{"id": "pr-agent-1", "status": "IDLE"}], "nextCursor": "pr-page-2"},
            "pr-page-2": {"items": [{"id": "pr-agent-2", "status": "ACTIVE"}]},
        })
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_ACTIVE_PR_AGENT_EXISTS")
        self.assertEqual(api.comments, [])
        self.assertEqual(api.cursor_posts, [])

    def test_duplicate_dispatch_is_stopped_by_persisted_shared_lease(self):
        api = FakeApi()
        dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_SHARED_WRITER_LEASE_ACTIVE")
        self.assertEqual(len(api.cursor_posts), 1)

    def test_failed_ledger_reservation_prevents_billable_cursor_post(self):
        api = FakeApi(fail_ledger_write=True)
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_SHARED_WRITER_LEASE_UNAVAILABLE")
        self.assertEqual(api.cursor_posts, [])
        self.assertEqual(api.comments, [])

    def test_ambiguous_cursor_post_ack_retains_hold_and_blocks_retry(self):
        api = FakeApi(post_error=mod.HandoffBlocked("CURSOR_NETWORK_OR_RESPONSE_UNVERIFIED"))
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_NETWORK_OR_RESPONSE_UNVERIFIED")
        self.assertEqual(len(api.cursor_posts), 1)
        self.assertTrue(remote.reservations(api.comments)[0][1]["hold"])
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_SHARED_WRITER_LEASE_ACTIVE")
        self.assertEqual(len(api.cursor_posts), 1)

    def test_owner_comment_bridge_requires_trusted_actor_and_open_incident(self):
        path = ROOT / ".github/workflows/wow-v17-cursor-pr-handoff-bridge.yml"
        text = path.read_text()
        workflow = yaml.safe_load(text)
        triggers = workflow.get("on", workflow.get(True))
        self.assertEqual(set(triggers), {"issue_comment"})
        self.assertNotIn("pull_request_target", text)
        self.assertNotIn("wow-cursor-ready", text)
        condition = workflow["jobs"]["route-to-existing-dispatcher"]["if"]
        script = workflow["jobs"]["route-to-existing-dispatcher"]["steps"][0]["run"]
        self.assertIn("github.event_name == 'issue_comment'", condition)
        self.assertIn("github.event.issue.pull_request != null", condition)
        self.assertIn("github.event.sender.login == github.repository_owner", condition)
        self.assertIn("startsWith(github.event.comment.body, '/wow-cursor')", condition)
        self.assertNotIn("wow-engineering[bot]", condition)
        self.assertIn("CURSOR_AUTOMATIC_INCIDENT_ID_MISSING", script)
        self.assertIn("CURSOR_AUTOMATIC_INCIDENT_NOT_OPEN", script)
        self.assertNotIn("pull_request_target", script)
        self.assertNotIn("EVENT_NAME", script)
        self.assertLess(script.index("incident_json="), script.index("first_line="))
        self.assertIn("CURSOR_HANDOFF_COMMAND_INVALID", script)
        self.assertIn("CURSOR_HANDOFF_TASK_INVALID", script)
        self.assertIn('-f target_incident="$incident"', script)

    def test_cursor_enablement_without_redundant_billing_attestation(self):
        # The owner confirmed the provider-level $30 cap. GitHub requires only
        # the explicit handoff enable switch; provider API retains cost refusal.
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/wow-v17-engineering-provider-dispatcher.yml").read_text()
        )
        steps = workflow["jobs"]["independent-provider"]["steps"]
        step = next(item for item in steps if item.get("name") == "Dispatch scoped Cursor Cloud Agent")
        self.assertIn("cursor_dispatch", step["if"])
        self.assertIn("CURSOR_HANDOFF_ENABLED", step["env"])
        self.assertNotIn("CURSOR_SPEND_CAP_CONFIRMED", step["env"])
        self.assertNotIn("CURSOR_SPEND_CAP_UNCONFIRMED", step["run"])
        control = workflow["jobs"]["provider-control"]
        self.assertIn("steps.remote_fence.outcome == 'success'", control["outputs"]["cursor_dispatch"])
        self.assertEqual(
            workflow["jobs"]["independent-provider"]["concurrency"]["group"],
            "wow-v17-engineering-implementation-single-writer",
        )
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            bindir = root / "bin"
            bindir.mkdir()
            marker = root / "python-called"
            stub = bindir / "python"
            stub.write_text('#!/bin/sh\n: > "$CURSOR_PYTHON_CALL_MARKER"\n')
            stub.chmod(0o755)
            runner = root / "runner"
            runner.mkdir()
            env = os.environ | {
                "PATH": f"{bindir}:{os.environ['PATH']}",
                "RUNNER_TEMP": str(runner),
                "GITHUB_REPOSITORY": REPO,
                "CURSOR_HANDOFF_ENABLED": "",
                "CURSOR_PR_NUMBER": "1948",
                "CURSOR_INCIDENT": str(INCIDENT),
                "CURSOR_EXPECTED_HEAD": SHA,
                "CURSOR_TASK": "Fix existing tests",
                "CURSOR_ACTOR": ACTOR,
                "CURSOR_PYTHON_CALL_MARKER": str(marker),
            }
            env.pop("CURSOR_SPEND_CAP_CONFIRMED", None)
            disabled = subprocess.run(
                ["bash", "-c", step["run"]], env=env,
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(disabled.returncode, 0)
            receipt = json.loads((runner / "cursor-handoff.json").read_text())
            self.assertEqual(receipt["code"], "CURSOR_HANDOFF_DISABLED")
            self.assertFalse(receipt["can_execute"])
            self.assertFalse(marker.exists())
            env["CURSOR_HANDOFF_ENABLED"] = "true"
            enabled = subprocess.run(
                ["bash", "-c", step["run"]], env=env,
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(enabled.returncode, 0, enabled.stderr)
            self.assertTrue(marker.exists())

    def test_cursor_provider_billing_and_rate_limits_still_fail_closed(self):
        for status in (402, 429):
            with self.subTest(status=status):
                exc = error.HTTPError("https://api.cursor.com/v1/agents", status, "blocked", {}, None)
                with patch.object(mod.request, "urlopen", side_effect=exc):
                    with self.assertRaises(mod.HandoffBlocked) as cm:
                        mod.api_json("https://api.cursor.com/v1/agents",
                                     token="fake", basic=True, method="POST",
                                     body={"agentId": "test"})
                self.assertEqual(cm.exception.code, "CURSOR_BILLING_OR_RATE_LIMIT_BLOCKED")

    def test_cursor_dispatch_requires_remote_writer_fence(self):
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/wow-v17-engineering-provider-dispatcher.yml").read_text()
        )
        provider_control = workflow["jobs"]["provider-control"]
        cursor_dispatch = provider_control["outputs"]["cursor_dispatch"]
        cursor_job = workflow["jobs"]["independent-provider"]
        self.assertIn("steps.remote_fence.outcome == 'success'", cursor_dispatch)
        self.assertIn("needs.provider-control.outputs.cursor_dispatch == 'true'", cursor_job["if"])
        self.assertIn("steps.remote_fence.outcome == 'success'", provider_control["outputs"]["fallback_required"])
        self.assertNotIn("remote_fence.outcome == 'failure'", provider_control["outputs"]["fallback_required"])

    def test_invalid_agent_receipt_fails_closed(self):
        for response in (
            {"agent": {"id": "wrong"}, "run": {"id": "run"}},
            {"agent": [], "run": []},
            {"agent": {"id": mod.agent_id(REPO, 1948, SHA)}, "run": {"id": []}},
        ):
            api = FakeApi(post_result=response)
            with self.subTest(response=response), self.assertRaises(mod.HandoffBlocked) as cm:
                dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
            self.assertEqual(cm.exception.code, "CURSOR_DISPATCH_RECEIPT_UNVERIFIED")
            self.assertEqual(len(api.cursor_posts), 1)
            self.assertEqual(len(api.comments), 1)
            self.assertTrue(remote.reservations(api.comments)[0][1]["hold"])

    def test_failed_cursor_launch_preserves_reconciliation_identity_and_http_status(self):
        err = mod.HandoffBlocked(
            "CURSOR_BAD_REQUEST_OR_REPOSITORY_ACCESS", provider_http_status=400,
        )
        api = FakeApi(post_error=err)
        with self.assertRaises(mod.HandoffBlocked) as cm:
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        self.assertEqual(cm.exception.code, "CURSOR_BAD_REQUEST_OR_REPOSITORY_ACCESS")
        self.assertEqual(cm.exception.details["writer_lease_comment_id"], 55)
        self.assertEqual(cm.exception.details["writer_lease_status"], "CURSOR_LAUNCH_RESERVED")
        self.assertEqual(cm.exception.details["agent_id"], mod.agent_id(REPO, 1948, SHA))
        self.assertIsNone(cm.exception.details["run_id"])
        self.assertEqual(cm.exception.details["main_sha"], MAIN_SHA)
        self.assertTrue(cm.exception.details["reconciliation_required"])
        self.assertEqual(cm.exception.details["provider_http_status"], 400)

    def test_failed_cursor_launch_keeps_live_pr_head_branch_on_the_hold(self):
        """A failed POST must leave a hold the exact-reservation finalizer resolves."""
        api = FakeApi(post_error=mod.HandoffBlocked("CURSOR_API_HTTP_500"))
        with self.assertRaises(mod.HandoffBlocked):
            dispatch(REPO, 1948, SHA, "Fix", "gh", "cursor", api)
        held = json.loads(api.comments[0]["body"].split("\n", 1)[1])
        self.assertEqual(held["status"], "CURSOR_LAUNCH_RESERVED")
        self.assertEqual(held["branch"], "fix/daily")



class InventoryOnlyRegressionTests(unittest.TestCase):
    def test_unhashable_agent_status_is_typed_block(self):
        for status in ([], {}, None, 1):
            with self.subTest(status=status):
                with self.assertRaises(mod.HandoffBlocked) as cm:
                    mod.cursor_agent_inventory(
                        lambda *a, **k: {"items": [{"id": "ag-1", "status": status}]},
                        token="cursor",
                    )
                self.assertEqual(cm.exception.code, "CURSOR_AGENT_INVENTORY_ITEM_INVALID")

    def test_agent_inventory_total_mismatch_fails_closed(self):
        def api(url, **kwargs):
            return {"items": [], "totalCount": 1, "nextCursor": None}
        with self.assertRaises(mod.HandoffBlocked) as cm:
            mod.cursor_agent_inventory(api, token="cursor")
        self.assertEqual(cm.exception.code, "CURSOR_AGENT_TOTAL_MISMATCH")
        self.assertFalse(cm.exception.details["inventory_complete"])

    def test_inventory_probe_uses_dynamic_pr_scope_key(self):
        def api(url, **kwargs):
            self.assertEqual(kwargs.get("method", "GET"), "GET")
            if "/v1/repositories" in url:
                return {"items": [{"url": f"https://github.com/{REPO}"}], "nextCursor": None}
            query = parse.parse_qs(parse.urlsplit(url).query)
            if "prUrl" in query:
                self.assertIn("/pull/42", query["prUrl"][0])
            return {"items": [], "totalCount": 0, "nextCursor": None}
        receipt = mod.run_inventory_only_probe(
            api_key="cursor-test-key", repo=REPO,
            pr_url=f"https://github.com/{REPO}/pull/42", api=api,
        )
        self.assertIn("pr_42", receipt)
        self.assertNotIn("pr_3355", receipt)
        self.assertEqual(receipt["target"]["pr_number"], 42)
        self.assertEqual(receipt["target"]["pr_url"],
                         f"https://github.com/{REPO}/pull/42")

    def test_repository_query_keeps_sixty_second_timeout(self):
        response = BytesIO(b"{}")
        with patch.object(mod.request, "urlopen", return_value=response) as opener:
            mod.api_json(mod.CURSOR_API + "/v1/repositories?limit=100",
                         token="cursor", basic=True, method="GET")
        self.assertEqual(opener.call_args.kwargs["timeout"], 60)

    def test_repository_inventory_paginates_and_reconciles_total(self):
        calls = []
        pages = {
            None: {"items": [{"url": f"https://github.com/{REPO}"}],
                   "nextCursor": "opaque-2", "totalCount": 2},
            "opaque-2": {"items": [{"url": "https://github.com/example/other"}],
                         "nextCursor": None, "totalCount": 2},
        }
        def api(url, **kwargs):
            self.assertEqual(kwargs.get("method", "GET"), "GET")
            self.assertTrue(kwargs.get("basic"))
            cursor = parse.parse_qs(parse.urlsplit(url).query).get("cursor", [None])[0]
            calls.append(url)
            return pages[cursor]
        result = mod.cursor_repository_inventory(api, token="cursor")
        self.assertTrue(result["is_complete"])
        self.assertEqual(result["pages_scanned"], 2)
        self.assertEqual(result["items_scanned"], 2)
        self.assertEqual(result["reported_total"], 2)
        self.assertEqual(len(calls), 2)

    def test_repository_total_mismatch_fails_closed(self):
        def api(url, **kwargs):
            return {"items": [{"url": f"https://github.com/{REPO}"}],
                    "nextCursor": None, "totalCount": 2}
        with self.assertRaises(mod.HandoffBlocked) as cm:
            mod.cursor_repository_inventory(api, token="cursor")
        self.assertEqual(cm.exception.code, "CURSOR_REPOSITORY_INVENTORY_UNVERIFIED")
        self.assertEqual(cm.exception.details["reason"], "CURSOR_REPOSITORY_TOTAL_MISMATCH")
        self.assertFalse(cm.exception.details["inventory_complete"])

    def test_repository_pagination_errors_have_bounded_reasons(self):
        row = {"url": f"https://github.com/{REPO}"}
        for page, reason in (
            ({"items": [], "nextCursor": []}, "CURSOR_REPOSITORY_CURSOR_INVALID"),
            ({"items": [], "totalCount": True}, "CURSOR_REPOSITORY_TOTAL_INVALID"),
            ({"items": [row, row]}, "CURSOR_REPOSITORY_DUPLICATE_ID"),
            ({"items": [], "nextCursor": "secret"}, "CURSOR_REPOSITORY_INVENTORY_PAGE_LIMIT_EXCEEDED"),
        ):
            with self.subTest(reason=reason), self.assertRaises(mod.HandoffBlocked) as cm:
                mod.cursor_repository_inventory(lambda *a, **kw: page, token="cursor", max_pages=1)
            self.assertEqual(cm.exception.code, "CURSOR_REPOSITORY_INVENTORY_UNVERIFIED")
            self.assertEqual(cm.exception.details["reason"], reason)
            self.assertFalse(cm.exception.details["inventory_complete"])
            self.assertNotIn("secret", json.dumps(cm.exception.details))

    def test_repository_provider_failures_keep_original_code(self):
        for code in ("CURSOR_AUTH_OR_ACCESS_DENIED", "CURSOR_BILLING_OR_RATE_LIMIT_BLOCKED",
                     "CURSOR_NETWORK_OR_RESPONSE_UNVERIFIED"):
            def api(*args, **kwargs):
                raise mod.HandoffBlocked(code)
            with self.subTest(code=code), self.assertRaises(mod.HandoffBlocked) as cm:
                mod.cursor_repository_inventory(api, token="cursor")
            self.assertEqual(cm.exception.code, code)
            self.assertFalse(cm.exception.details["inventory_complete"])

    def test_agent_receipt_distinguishes_absent_and_zero_totals(self):
        for global_total, pr_total in ((None, 0), (0, None), (1, 0), (1, 1)):
            def inventory(url, **kwargs):
                if "/repositories" in url:
                    return {"items": []}
                reported = pr_total if "prUrl" in parse.parse_qs(parse.urlsplit(url).query) else global_total
                items = [{"id": "done", "status": "IDLE"}] if reported else []
                return {"items": items, **({} if reported is None else {"totalCount": reported})}

            receipt = mod.run_inventory_only_probe(
                api_key="test", repo=REPO, pr_url=f"https://github.com/{REPO}/pull/42", api=inventory,
            )
            for key, reported in (("global", global_total), ("pr_42", pr_total)):
                with self.subTest(scope=key, reported=reported):
                    self.assertEqual(receipt[key], {
                        "is_complete": True, "pages_scanned": 1, "items_scanned": reported or 0,
                        "reported_total": reported, "active_agents": [],
                        "terminal_cursor": "absent_or_empty",
                    })

    def test_inventory_probe_is_get_only_and_reports_three_scopes(self):
        calls = []
        def api(url, **kwargs):
            self.assertEqual(kwargs.get("method", "GET"), "GET")
            self.assertTrue(kwargs.get("basic"))
            calls.append(url)
            if "/v1/repositories" in url:
                return {"items": [{"url": f"https://github.com/{REPO}"}], "nextCursor": None}
            query = parse.parse_qs(parse.urlsplit(url).query)
            if "prUrl" in query:
                return {"items": [{"id": "pr-agent", "status": "ACTIVE"}], "nextCursor": None}
            return {"items": [{"id": "done-agent", "status": "ARCHIVED"}], "nextCursor": None}
        receipt = mod.run_inventory_only_probe(
            api_key="cursor-test-key", repo=REPO,
            pr_url=f"https://github.com/{REPO}/pull/3355", api=api,
        )
        self.assertEqual(len(calls), 3)
        self.assertTrue(receipt["global"]["is_complete"])
        self.assertTrue(receipt["pr_3355"]["is_complete"])
        self.assertEqual(receipt["global"]["active_agents"], [])
        self.assertEqual(receipt["pr_3355"]["active_agents"],
                         [{"id": "pr-agent", "status": "ACTIVE"}])
        self.assertTrue(receipt["repositories"]["target_repository_entitled"])
        self.assertFalse(receipt["can_execute"])

    def test_inventory_only_cli_writes_receipt_and_stdout_without_writer_import(self):
        with tempfile.TemporaryDirectory() as temp:
            receipt_path = pathlib.Path(temp) / "inventory.json"
            safe_receipt = {
                "mode": "inventory_only_readonly",
                "global": {"is_complete": True, "pages_scanned": 1,
                           "items_scanned": 0, "active_agents": [],
                           "terminal_cursor": "absent_or_empty"},
                "pr_3355": {"is_complete": True, "pages_scanned": 1,
                            "items_scanned": 0, "active_agents": [],
                            "terminal_cursor": "absent_or_empty"},
                "repositories": {"is_complete": True, "pages_scanned": 1,
                                 "items_scanned": 1, "reported_total": None,
                                 "target_repository_entitled": True,
                                 "terminal_cursor": "absent_or_empty"},
                "can_execute": False, "terminal_authority": "V17_TERMINAL_REDUCER",
            }
            with patch.dict(os.environ, {"CURSOR_API_KEY": "cursor-test-key"}), \
                    patch.object(mod, "run_inventory_only_probe", return_value=safe_receipt), \
                    patch.dict(sys.modules, {"engineering_remote_fallback": None}), \
                    patch.object(sys, "stdout", new=StringIO()) as stdout:
                self.assertEqual(mod.main(["--inventory-only", "--receipt", str(receipt_path)]), 0)
                expected_receipt = {**safe_receipt, "status": "CURSOR_INVENTORY_ONLY_COMPLETE"}
                self.assertEqual(json.loads(receipt_path.read_text()), expected_receipt)
                self.assertEqual(json.loads(stdout.getvalue()), expected_receipt)
                self.assertNotIn("status", safe_receipt)

if __name__ == "__main__":
    unittest.main()
