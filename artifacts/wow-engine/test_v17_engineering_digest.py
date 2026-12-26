from v17 import engineering_digest as digest


def base_kwargs(**overrides):
    kwargs = dict(
        generated_at="2026-10-12T00:00:00Z",
        merged_last_24h=[],
        hold_prs=[],
        waiting_on_owner=[],
        stale_or_conflicted=[],
        last_main_sha="deadbeef",
        last_render_deployed_sha="cafef00d",
    )
    kwargs.update(overrides)
    return kwargs


def test_title_and_can_execute_marker_present():
    body = digest.render_digest(**base_kwargs())
    assert body.startswith(f"# {digest.DIGEST_TITLE}")
    assert "can_execute=false" in body


def test_empty_sections_render_none():
    body = digest.render_digest(**base_kwargs())
    assert "## Merged in the last 24h\n- none" in body
    assert "## On HOLD\n- none" in body
    assert "## Independent handoff or CODEOWNER decision (release scoped; other lanes continue)\n- none" in body
    assert "## Owner-held incidents (excluded from AUTO selection)\n- none" in body
    assert "## Stale or conflicted\n- none" in body


def test_owner_held_incidents_include_reason_and_evidence_timestamp():
    body = digest.render_digest(
        **base_kwargs(
            owner_held_incidents=[
                {
                    "number": 1021,
                    "title": "Persistent closure controller",
                    "reason": "needs-owner",
                    "evidence_at": "2026-12-15T14:30:00Z",
                }
            ]
        )
    )
    assert "## Owner-held incidents (excluded from AUTO selection)" in body
    assert (
        "- #1021 Persistent closure controller — `needs-owner` "
        "(evidence: 2026-12-15T14:30:00Z)"
    ) in body


def test_owner_held_incident_defaults_reason_and_accepts_updated_at_alias():
    body = digest.render_digest(
        **base_kwargs(
            owner_held_incidents=[
                {"number": 7, "title": "Held repair", "updated_at": "2026-12-15T10:00:00Z"}
            ]
        )
    )
    assert "- #7 Held repair — `needs-owner` (evidence: 2026-12-15T10:00:00Z)" in body


def test_digest_workflow_queries_all_owner_held_issue_pages_and_excludes_prs():
    import json
    import subprocess
    from pathlib import Path

    workflow = (Path(__file__).resolve().parents[2]
                / ".github/workflows/wow-v17-engineering-digest.yml").read_text()
    assert "/issues?state=open&labels=needs-owner&per_page=100" in workflow
    assert "--paginate --slurp" in workflow
    assert "select(.pull_request == null)" in workflow
    assert "--argjson owner_held_incidents" in workflow
    assert "owner_held_incidents:$owner_held_incidents" in workflow
    expression = workflow.split("owner_held_incidents=$(jq -c '", 1)[1].split(
        "' \"$owner_held_raw\")", 1
    )[0]
    pages = [
        [
            {"number": 1021, "title": "Held incident", "updated_at": "2026-12-15T14:30:00Z"},
            {"number": 9, "title": "PR record", "updated_at": "2026-12-15T14:00:00Z",
             "pull_request": {"url": "https://api.github.com/repos/x/y/pulls/9"}},
        ],
        [{"number": 12, "title": "Second page", "updated_at": "2026-12-15T13:00:00Z"}],
    ]
    proc = subprocess.run(
        ["jq", "-c", expression], input=json.dumps(pages),
        capture_output=True, text=True, check=True,
    )
    assert json.loads(proc.stdout) == [
        {"number": 1021, "title": "Held incident", "reason": "needs-owner",
         "evidence_at": "2026-12-15T14:30:00Z"},
        {"number": 12, "title": "Second page", "reason": "needs-owner",
         "evidence_at": "2026-12-15T13:00:00Z"},
    ]


def test_merged_prs_are_listed_without_reason():
    body = digest.render_digest(
        **base_kwargs(merged_last_24h=[{"number": 42, "title": "Fix thing"}])
    )
    assert "- #42 Fix thing" in body


def test_hold_prs_include_reason():
    body = digest.render_digest(
        **base_kwargs(hold_prs=[{"number": 7, "title": "Repair", "reason": "QA_REGRESSION_FAILED"}])
    )
    assert "- #7 Repair — `QA_REGRESSION_FAILED`" in body


def test_waiting_on_owner_includes_reason():
    body = digest.render_digest(
        **base_kwargs(
            waiting_on_owner=[
                {"number": 3, "title": "Trust root", "reason": "QA_TRUST_ROOT_OWNER_APPROVAL_MISSING"}
            ]
        )
    )
    assert "## Independent handoff or CODEOWNER decision (release scoped; other lanes continue)" in body
    assert "QA_TRUST_ROOT_OWNER_APPROVAL_MISSING" in body


def test_stale_or_conflicted_includes_reason():
    body = digest.render_digest(
        **base_kwargs(stale_or_conflicted=[{"number": 5, "title": "Old", "reason": "PR_UPDATE_CONFLICT"}])
    )
    assert "PR_UPDATE_CONFLICT" in body


def test_state_section_has_shas():
    body = digest.render_digest(**base_kwargs(last_main_sha="abc123", last_render_deployed_sha="def456"))
    assert "last main SHA: `abc123`" in body
    assert "last Render deployed SHA: `def456`" in body


def test_multiple_prs_each_rendered_once():
    body = digest.render_digest(
        **base_kwargs(
            merged_last_24h=[
                {"number": 1, "title": "A"},
                {"number": 2, "title": "B"},
            ]
        )
    )
    assert "- #1 A" in body
    assert "- #2 B" in body
    assert body.count("- #") == 2


def test_main_cli_reads_json_evidence_file(tmp_path, capsys):
    import json

    evidence = base_kwargs()
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(evidence))
    rc = digest.main(["--evidence-json", str(path)])
    out = capsys.readouterr().out
    assert rc == 0
    assert f"# {digest.DIGEST_TITLE}" in out
