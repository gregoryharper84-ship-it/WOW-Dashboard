"""The AMRT adoption decision must be executable and refuse what the worker refuses."""
from __future__ import annotations

import json
from pathlib import Path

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
