"""The AMRT adoption decision must be executable and refuse what the worker refuses."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys

import pytest

from v17 import amrt_repair_binding as binding

INCIDENT = 1021
SHA = "579c2d4f0eb7c12c6df5b4f358d5b2a76d0a346c"
ROOT = Path(__file__).resolve().parent.parent.parent


def pr(
    number: int = 2940,
    *,
    body: str | None = None,
    login: str = "wow-engineering[bot]",
    head_sha: str = SHA,
    branch: str = "engineering/app-2940",
    base: str = "main",
    draft: bool = False,
    state: str = "open",
    changed_files: int = 4,
    head_repo: str = "gregoryharper84-ship-it/WOW-Dashboard",
) -> dict:
    return {
        "number": number,
        "state": state,
        "draft": draft,
        "body": body if body is not None else f"Incident: #{INCIDENT}\n\nintegration",
        "changed_files": changed_files,
        "user": {"login": login},
        "base": {"ref": base, "repo": {"full_name": "gregoryharper84-ship-it/WOW-Dashboard"}},
        "head": {"sha": head_sha, "ref": branch, "repo": {"full_name": head_repo}},
    }


def candidate(paths=("artifacts/wow-engine/v17/thing.py",), **kwargs) -> dict:
    return {"pr": pr(**kwargs), "files": list(paths)}


def select(candidates, incident: int = INCIDENT) -> binding.RepairBinding:
    return binding.select_repair_target(incident, candidates, root=ROOT)


def test_one_eligible_pr_is_selected_with_its_exact_head():
    result = select([candidate()])
    assert result.state == binding.SELECTED
    assert result.pr_number == 2940
    assert result.head_sha == SHA
    assert result.branch == "engineering/app-2940"
    assert result.outputs() == {"repair_pr": "2940", "repair_head_sha": SHA}


def test_trust_root_pr_is_refused_not_bound():
    # #2940 and #2953, the only App-authored PRs for #1021/#2136, are exactly this.
    result = select([candidate([".github/workflows/wow-engineering-24x7.yml"])])
    assert result.state == binding.NONE
    assert result.referencing == 1
    assert any(r.startswith("PR_PROTECTED_PATH:") for r in result.reasons)
    assert result.outputs() == {"repair_pr": "", "repair_head_sha": ""}


def test_render_yaml_only_pr_is_not_repairable():
    """Deploy topology and env declarations are a declared trust root."""
    guards = binding._guards(str(ROOT.resolve()))
    assert guards is not None and "render.yaml" in guards
    result = select([candidate(["render.yaml"])])
    assert result.state == binding.NONE
    assert result.reasons == ("PR_PROTECTED_PATH:render.yaml",)
    assert result.outputs() == {"repair_pr": "", "repair_head_sha": ""}


def test_owner_authored_pr_is_refused_because_the_worker_requires_the_app():
    result = select([candidate(login="gregoryharper84-ship-it")])
    assert result.state == binding.NONE
    assert "PR_NOT_ENGINEERING_APP" in result.reasons


def test_two_eligible_prs_are_ambiguous_and_bind_nothing():
    result = select([candidate(), candidate(number=2941)])
    assert result.state == binding.AMBIGUOUS
    assert result.pr_number is None
    assert "AMRT_REPAIR_TARGET_AMBIGUOUS:2940,2941" in result.reasons


@pytest.mark.parametrize("kwargs, reason", [
    ({"state": "closed"}, "PR_NOT_OPEN"),
    ({"draft": True}, "PR_DRAFT"),
    ({"base": "staging"}, "PR_BASE_NOT_MAIN"),
    ({"branch": "main"}, "PR_BRANCH_INVALID"),
    ({"branch": "-bad"}, "PR_BRANCH_INVALID"),
    ({"head_sha": "abc"}, "PR_HEAD_SHA_INVALID"),
    ({"body": "Incident: #2136"}, "INCIDENT_MARKER_MISSING"),
    ({"body": "Incident: #1021\nIncident: #1021"}, "INCIDENT_MARKER_AMBIGUOUS"),
    ({"body": "Incident: #1021\nIncident: #2136"}, "INCIDENT_MARKER_AMBIGUOUS"),
    ({"changed_files": 101}, "PR_SCOPE_UNBOUNDED"),
    ({"head_repo": "someone/WOW-Dashboard"}, "PR_FORK"),
])
def test_each_worker_binding_condition_is_mirrored(kwargs, reason):
    result = select([candidate(**kwargs)])
    assert result.state == binding.NONE
    assert reason in result.reasons


def test_scripts_and_symlink_like_paths_are_refused():
    for path in ("scripts/run.sh", "../escape.py", "/etc/passwd"):
        result = select([candidate([path])])
        assert result.state == binding.NONE, path


def test_declared_trust_root_is_refused_from_a_non_root_working_directory(monkeypatch):
    """The policy comes from the repo root, never the process working directory."""
    from v17 import amrt_repair_binding as module

    # Running the cycle inside artifacts/wow-engine used to resolve an empty
    # guard list, making declared roots look repairable.
    monkeypatch.chdir(ROOT / "artifacts" / "wow-engine")
    assert module._guards(str(ROOT.resolve())) is not None
    result = binding.select_repair_target(
        INCIDENT,
        [candidate(["artifacts/wow-engine/github_actions_oidc.py"])],
        root=ROOT,
    )
    assert result.state == binding.NONE
    assert (
        "PR_PROTECTED_PATH:artifacts/wow-engine/github_actions_oidc.py"
        in result.reasons
    )


def test_unresolvable_trust_root_policy_fails_closed(tmp_path):
    # No .github/workflows here: the policy cannot be resolved, so every path is
    # refused rather than treated as unguarded.
    assert binding._guards(str(tmp_path.resolve())) is None
    assert binding.file_refusals(["docs/release-notes.md"], root=tmp_path) == (
        "PR_TRUST_ROOT_POLICY_UNAVAILABLE",
    )
    # Even an unguarded path is refused when the policy itself is unreadable.
    assert binding.select_repair_target(
        INCIDENT, [candidate(["docs/release-notes.md"])], root=tmp_path,
    ).state == binding.NONE


def test_no_referencing_pr_means_a_first_repair_is_allowed():
    result = select([candidate(body="unrelated work")])
    assert result.state == binding.NONE
    assert result.referencing == 0


def test_manifest_ownership_is_required_before_any_binding(tmp_path):
    manifest = {"restoration": [{"issue_number": INCIDENT, "amrt_owned": False}]}
    result = binding.resolve(
        repo="gregoryharper84-ship-it/WOW-Dashboard", incident=INCIDENT,
        manifest=manifest, root=ROOT, candidates=[candidate()],
    )
    assert result.state == binding.NOT_AMRT_OWNED
    assert result.pr_number is None


def test_manifest_amrt_row_enables_selection():
    manifest = {"restoration": [{"issue_number": INCIDENT, "amrt_owned": True}]}
    result = binding.resolve(
        repo="gregoryharper84-ship-it/WOW-Dashboard", incident=INCIDENT,
        manifest=manifest, root=ROOT, candidates=[candidate()],
    )
    assert result.state == binding.SELECTED


def test_inventory_pages_and_reads_files_only_for_referencing_prs():
    reads: list[str] = []

    def fetch(path: str):
        reads.append(path)
        if "/pulls?" in path:
            page = int(path.rsplit("page=", 1)[1])
            if page == 1:
                rows = [pr(number=1000 + i, body="unrelated") for i in range(99)]
                rows.append(pr(number=2940))
                return rows
            return []
        return [{"filename": "docs/note.md"}]

    candidates = binding.load_candidates(
        "gregoryharper84-ship-it/WOW-Dashboard", INCIDENT, fetch=fetch,
    )
    assert [c["pr"]["number"] for c in candidates] == [2940]
    assert not any("1000/files" in path for path in reads)


def test_inventory_refuses_a_truncated_window():
    def fetch(path: str):
        page = int(path.rsplit("page=", 1)[1].split("&")[0])
        return [pr(number=1000 * page + i, body="unrelated") for i in range(100)]

    with pytest.raises(RuntimeError, match="AMRT_OPEN_PR_INVENTORY_NOT_EXHAUSTIVE"):
        binding.load_candidates("gregoryharper84-ship-it/WOW-Dashboard", INCIDENT, fetch=fetch)


def _manifest_file(tmp_path: Path, owned: bool = True) -> Path:
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({
        "restoration": [{"issue_number": INCIDENT, "amrt_owned": owned}],
    }), encoding="utf-8")
    return path


def test_cli_selects_and_writes_worker_outputs(tmp_path, capsys):
    out = tmp_path / "gh_output"
    payload = tmp_path / "candidates.json"
    payload.write_text(json.dumps([candidate()]), encoding="utf-8")

    code = binding.main([
        "resolve", "--repo", "gregoryharper84-ship-it/WOW-Dashboard",
        "--incident", str(INCIDENT), "--root", str(ROOT),
        "--manifest", str(_manifest_file(tmp_path)),
        "--candidates", str(payload), "--output", str(out),
    ])

    assert code == 0
    assert "AMRT_REPAIR_BINDING:SELECTED:pr=2940" in capsys.readouterr().out
    lines = out.read_text(encoding="utf-8").splitlines()
    assert "repair_pr=2940" in lines
    assert f"repair_head_sha={SHA}" in lines


def test_cli_holds_instead_of_allowing_a_duplicate_pr(tmp_path):
    payload = tmp_path / "candidates.json"
    payload.write_text(
        json.dumps([candidate([".github/workflows/wow-engineering-24x7.yml"])]),
        encoding="utf-8",
    )
    code = binding.main([
        "resolve", "--repo", "gregoryharper84-ship-it/WOW-Dashboard",
        "--incident", str(INCIDENT), "--root", str(ROOT),
        "--manifest", str(_manifest_file(tmp_path)),
        "--candidates", str(payload),
    ])
    assert code == 1


def test_cli_is_a_no_op_for_a_non_amrt_incident(tmp_path, capsys):
    payload = tmp_path / "candidates.json"
    payload.write_text(json.dumps([candidate()]), encoding="utf-8")
    code = binding.main([
        "resolve", "--repo", "gregoryharper84-ship-it/WOW-Dashboard",
        "--incident", "1388", "--root", str(ROOT),
        "--manifest", str(_manifest_file(tmp_path)),
        "--candidates", str(payload),
    ])
    assert code == 0
    assert "NOT_AMRT_OWNED" in capsys.readouterr().out


def test_real_manifest_marks_both_gateway_incidents_amrt_owned():
    manifest = json.loads(
        (ROOT / "artifacts/wow-engine/v17/engineering_dispatch_manifest.json").read_text()
    )
    assert binding.amrt_owned(manifest, 1021) is True
    assert binding.amrt_owned(manifest, 2136) is True


def _evidence_payload(rollup, *, number: int = 2940, head: str = SHA, **overrides):
    payload = {
        "number": number, "headRefOid": head, "statusCheckRollup": rollup,
        "state": "OPEN", "isDraft": False, "baseRefName": "main",
        "author": {"login": "wow-engineering[bot]"},
    }
    payload.update(overrides)
    return payload


def test_verify_repair_evidence_accepts_current_failed_check_or_status():
    failed = {
        "__typename": "CheckRun", "name": "WOW required-three regression",
        "workflowName": "verify", "status": "completed", "conclusion": "failure",
    }
    evidence = binding.verify_repair_evidence(
        _evidence_payload([failed]), pr_number=2940, head_sha=SHA,
    )
    assert evidence["failed_checks"] == ["WOW required-three regression"]
    status_context = {
        "__typename": "StatusContext", "context": "ci/build", "state": "error",
    }
    evidence = binding.verify_repair_evidence(
        _evidence_payload([status_context]), pr_number=2940, head_sha=SHA,
    )
    assert evidence["failed_checks"] == ["ci/build"]


@pytest.mark.parametrize(
    "rollup, head, code",
    [
        ([{"__typename": "CheckRun", "name": "ci", "status": "completed",
           "conclusion": "success"}], SHA, "REPAIR_TARGET_NO_REPAIR_EVIDENCE"),
        ([{"__typename": "CheckRun", "name": "ci", "status": "in_progress",
           "conclusion": None}], SHA, "REPAIR_TARGET_NO_REPAIR_EVIDENCE"),
        ([], SHA, "REPAIR_TARGET_NO_REPAIR_EVIDENCE"),
        ([
            {"__typename": "CheckRun", "name": "ci", "workflowName": "verify",
             "status": "completed", "conclusion": "failure",
             "completedAt": "2026-12-18T11:40:00Z"},
            {"__typename": "CheckRun", "name": "ci", "workflowName": "verify",
             "status": "completed", "conclusion": "success",
             "completedAt": "2026-12-18T11:50:00Z"},
        ], SHA, "REPAIR_TARGET_NO_REPAIR_EVIDENCE"),
        ([{"__typename": "CheckRun", "name": "ci", "status": "completed",
           "conclusion": "failure"}], "b" * 40, "REPAIR_TARGET_HEAD_MOVED"),
        (None, SHA, "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"),
        (["not-a-row"], SHA, "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"),
        ([{"__typename": "CheckRun", "name": "ci", "status": "mystery",
           "conclusion": "failure"}], SHA,
         "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"),
        # Malformed CheckRun rows and rows without an explicit kind fail closed.
        ([{"name": "ci", "status": "completed", "conclusion": "failure"}], SHA,
         "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"),
        ([{"__typename": "CheckRun", "name": "ci", "conclusion": "failure"}], SHA,
         "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"),
        ([{"__typename": "CheckRun", "name": "ci", "status": "completed",
           "conclusion": None}], SHA,
         "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"),
        ([{"__typename": "CheckRun", "name": "ci", "status": "completed",
           "conclusion": "mystery"}], SHA,
         "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"),
        ([{"__typename": "StatusContext", "context": "ci", "state": "mystery"}],
         SHA, "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"),
        # A newer queued rerun with no timestamps cannot be ordered against an
        # older timestamped failure, so the failure must not authorize resume.
        ([
            {"__typename": "CheckRun", "name": "ci", "workflowName": "verify",
             "status": "completed", "conclusion": "failure",
             "completedAt": "2026-12-18T11:40:00Z"},
            {"__typename": "CheckRun", "name": "ci", "workflowName": "verify",
             "status": "queued", "conclusion": None},
        ], SHA, "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"),
        ([
            {"__typename": "CheckRun", "name": "ci", "workflowName": "verify",
             "status": "completed", "conclusion": "failure"},
            {"__typename": "CheckRun", "name": "ci", "workflowName": "verify",
             "status": "completed", "conclusion": "success"},
        ], SHA, "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"),
        ([
            {"__typename": "CheckRun", "name": "ci", "workflowName": "verify",
             "status": "completed", "conclusion": "failure",
             "completedAt": "2026-12-18T11:40:00Z"},
            {"__typename": "CheckRun", "name": "ci", "workflowName": "verify",
             "status": "completed", "conclusion": "success",
             "completedAt": "2026-12-18T11:40:00Z"},
        ], SHA, "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"),
        # A timestamped newer queued rerun supersedes the old failure.
        ([
            {"__typename": "CheckRun", "name": "ci", "workflowName": "verify",
             "status": "completed", "conclusion": "failure",
             "completedAt": "2026-12-18T11:40:00Z"},
            {"__typename": "CheckRun", "name": "ci", "workflowName": "verify",
             "status": "queued", "conclusion": None,
             "startedAt": "2026-12-18T11:50:00Z"},
        ], SHA, "REPAIR_TARGET_NO_REPAIR_EVIDENCE"),
    ],
)
def test_verify_repair_evidence_refuses_stale_or_missing_evidence(rollup, head, code):
    with pytest.raises(binding.RepairEvidenceError) as excinfo:
        binding.verify_repair_evidence(
            _evidence_payload(rollup, head=head), pr_number=2940, head_sha=SHA,
        )
    assert excinfo.value.code == code


def test_verify_repair_evidence_refuses_wrong_or_malformed_pr_payload():
    failed = [{"__typename": "CheckRun", "name": "ci", "status": "completed",
               "conclusion": "failure"}]
    cases = (
        _evidence_payload(failed, number=2941),
        _evidence_payload(failed, head="not-a-sha"),
        {"number": 2940, "headRefOid": SHA},
    )
    for payload in cases:
        with pytest.raises(binding.RepairEvidenceError) as excinfo:
            binding.verify_repair_evidence(payload, pr_number=2940, head_sha=SHA)
        assert excinfo.value.code == "REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED"


def test_verify_repair_evidence_refuses_stale_trust_state():
    failed = [{"__typename": "CheckRun", "name": "ci", "status": "completed",
               "conclusion": "failure"}]
    cases = (
        {"state": "CLOSED"},
        {"state": "MERGED"},
        {"isDraft": True},
        {"isDraft": "false"},
        {"baseRefName": "staging"},
        {"author": {"login": "owner"}},
        {"author": None},
        {"state": None},
    )
    for overrides in cases:
        payload = _evidence_payload(failed, **overrides)
        with pytest.raises(binding.RepairEvidenceError) as excinfo:
            binding.verify_repair_evidence(payload, pr_number=2940, head_sha=SHA)
        assert excinfo.value.code == "REPAIR_TARGET_STALE_OR_UNTRUSTED", overrides
    missing = _evidence_payload(failed)
    for key in ("state", "isDraft", "baseRefName", "author"):
        payload = dict(missing)
        payload.pop(key)
        with pytest.raises(binding.RepairEvidenceError) as excinfo:
            binding.verify_repair_evidence(payload, pr_number=2940, head_sha=SHA)
        assert excinfo.value.code == "REPAIR_TARGET_STALE_OR_UNTRUSTED", key


def test_verify_evidence_cli_checks_exact_head_with_gh(tmp_path, monkeypatch, capsys):
    payload = tmp_path / "pr.json"
    failed = [{"__typename": "CheckRun", "name": "ci", "status": "completed",
               "conclusion": "failure"}]
    payload.write_text(json.dumps(_evidence_payload(failed)), encoding="utf-8")
    gh = tmp_path / "gh"
    gh.write_text(
        f"#!{sys.executable}\nimport sys\n"
        "if sys.argv[1:3] == ['pr', 'view']:\n"
        f"    print(open({str(payload)!r}, encoding='utf-8').read())\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(9)\n"
    )
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")

    code = binding.main([
        "verify-evidence", "--repo", "gregoryharper84-ship-it/WOW-Dashboard",
        "--pr", "2940", "--head-sha", SHA,
    ])
    assert code == 0
    assert "REPAIR_EVIDENCE_VERIFIED:ci" in capsys.readouterr().out

    payload.write_text(json.dumps(_evidence_payload([
        {"__typename": "CheckRun", "name": "ci", "status": "completed",
         "conclusion": "success"},
    ])), encoding="utf-8")
    code = binding.main([
        "verify-evidence", "--repo", "gregoryharper84-ship-it/WOW-Dashboard",
        "--pr", "2940", "--head-sha", SHA,
    ])
    assert code == 1
    assert "REPAIR_TARGET_NO_REPAIR_EVIDENCE" in capsys.readouterr().err


GH_APP_AUTHOR = {"is_bot": True, "login": "app/wow-engineering"}


def test_gh_cli_app_author_is_the_same_identity_as_the_rest_login():
    # gh prints App authors as app/<slug> with is_bot; REST prints <slug>[bot].
    failed = {"__typename": "CheckRun", "name": "ci", "status": "COMPLETED",
              "conclusion": "FAILURE"}
    evidence = binding.verify_repair_evidence(
        _evidence_payload([failed], author=GH_APP_AUTHOR), pr_number=2940, head_sha=SHA)
    assert evidence["failed_checks"] == ["ci"]
    for author in ({"is_bot": False, "login": "app/wow-engineering"},
                   {"is_bot": True, "login": "app/another-app"},
                   {"is_bot": False, "login": "wow-engineering"}, None):
        with pytest.raises(binding.RepairEvidenceError, match="STALE_OR_UNTRUSTED"):
            binding.verify_repair_evidence(
                _evidence_payload([failed], author=author), pr_number=2940, head_sha=SHA)


def test_running_rerun_with_go_zero_completion_time_beats_the_older_failure():
    older = {"__typename": "CheckRun", "name": "ci", "status": "COMPLETED",
             "conclusion": "FAILURE", "startedAt": "2026-12-26T10:00:00Z",
             "completedAt": "2026-12-26T10:05:00Z"}
    rerun = {"__typename": "CheckRun", "name": "ci", "status": "IN_PROGRESS",
             "conclusion": "", "startedAt": "2026-12-26T11:00:00Z",
             "completedAt": "0001-01-01T00:00:00Z"}
    assert binding.repair_evidence([older, rerun])["failed_checks"] == []
