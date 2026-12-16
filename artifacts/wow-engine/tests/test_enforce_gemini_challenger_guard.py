import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

try:
    import yaml  # type: ignore
except ImportError:
    yaml = None


def _resolve_repo_root() -> Path:
    """Resolve repo root whether run from artifacts/wow-engine/tests/ or a flat local dir."""
    here = Path(__file__).resolve().parent
    for candidate in (here, here.parent, here.parent.parent, here.parent.parent.parent):
        if (candidate / ".github" / "workflows" / "wow-v17-gemini-challenger.yml").exists():
            return candidate
        if (candidate / "wow-v17-gemini-challenger.yml").exists():
            return candidate
    return here


REPO_ROOT = _resolve_repo_root()
for _candidate_factory in (
    REPO_ROOT / "artifacts" / "wow-engine" / "v17" / "factory",
    Path(__file__).resolve().parent,
):
    if (_candidate_factory / "enforce_gemini_challenger_guard.py").exists():
        if str(_candidate_factory) not in sys.path:
            sys.path.insert(0, str(_candidate_factory))
        break


def _resolve_workflow_path() -> Path:
    repo_wf = REPO_ROOT / ".github" / "workflows" / "wow-v17-gemini-challenger.yml"
    if repo_wf.exists():
        return repo_wf
    return Path(__file__).resolve().parent / "wow-v17-gemini-challenger.yml"


from enforce_gemini_challenger_guard import (  # noqa: E402
    GuardViolation,
    inspect_gemini_receipt,
    is_path_within_experiments,
    main as guard_main,
    parse_git_diff_name_status_z,
    parse_git_status_porcelain_z,
    resolve_experiment_slug_dir,
    sanitize_inputs,
    validate_provenance_manifest,
    validate_repair_pr_target,
    verify_committed_branch_diff,
    verify_workspace,
)


def _extract_run_blocks(workflow_text: str) -> list[str]:
    """Stdlib extractor for GitHub Actions `run:` blocks for CodeQL injection checks."""
    lines = workflow_text.splitlines()
    blocks: list[str] = []
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)run:\s*(.*)$", lines[i])
        if m:
            indent = len(m.group(1))
            rhs = m.group(2).strip()
            if rhs in ("|", ">", "|-", ">-"):
                buf = []
                i += 1
                while i < len(lines):
                    if lines[i].strip() == "":
                        buf.append("")
                        i += 1
                        continue
                    curr_indent = len(lines[i]) - len(lines[i].lstrip(" "))
                    if curr_indent <= indent:
                        break
                    buf.append(lines[i])
                    i += 1
                blocks.append("\n".join(buf))
                continue
            else:
                blocks.append(rhs)
        i += 1
    return blocks


class TestGeminiChallengerGuard(unittest.TestCase):
    # --- 1. Input Sanitization Tests ---
    def test_sanitize_inputs_accepts_valid_sport_and_market(self):
        out = sanitize_inputs(sport="NBA", market="player_pra", model="auto")
        self.assertEqual(out["sport"], "nba")
        self.assertEqual(out["market"], "player_pra")
        self.assertEqual(out["experiment_slug"], "nba_player_pra")

    def test_sanitize_inputs_rejects_injection_and_unknown_sport(self):
        with self.assertRaises(GuardViolation) as ctx:
            sanitize_inputs(sport="nfl; rm -rf /", market="receptions")
        self.assertEqual(ctx.exception.code, "INVALID_SPORT")

        with self.assertRaises(GuardViolation) as ctx2:
            sanitize_inputs(sport="nfl", market="../../.github/workflows")
        self.assertEqual(ctx2.exception.code, "INVALID_MARKET")

        with self.assertRaises(GuardViolation) as ctx3:
            sanitize_inputs(sport="", market="", repair_pr="123; echo pwn")
        self.assertEqual(ctx3.exception.code, "INVALID_REPAIR_PR")

        with self.assertRaises(GuardViolation) as ctx5:
            sanitize_inputs(sport="nba", market="pra", model="bad;model")
        self.assertEqual(ctx5.exception.code, "INVALID_MODEL_NAME")

    # --- 2. Repair-PR Target & Committed Branch-Diff Security Tests (Codex P1 Fix) ---
    def test_validate_repair_pr_accepts_governed_gemini_experiment_branch(self):
        res = validate_repair_pr_target(
            branch="wow-v17/gemini-experiment-nfl_receptions-48898184498-1",
            base_ref="main",
            state="OPEN",
            is_cross_repo=False,
            author_login="wow-engineering[bot]",
        )
        self.assertEqual(res["status"], "REPAIR_PR_VERIFIED")
        self.assertFalse(res["can_execute"])
        self.assertEqual(res["terminal_authority"], "V17_TERMINAL_REDUCER")

    def test_validate_repair_pr_blocks_arbitrary_branch_fork_closed_and_wrong_author(self):
        for kwargs, expected_code in [
            (dict(branch="feat/some-other-pr", base_ref="main", state="OPEN", is_cross_repo=False, author_login="wow-engineering[bot]"), "REPAIR_PR_BRANCH_NOT_GOVERNED_GEMINI_EXPERIMENT"),
            (dict(branch="wow-v17/gemini-experiment-nfl_receptions-1-1", base_ref="main", state="CLOSED", is_cross_repo=False, author_login="wow-engineering[bot]"), "REPAIR_PR_NOT_OPEN"),
            (dict(branch="wow-v17/gemini-experiment-nfl_receptions-1-1", base_ref="develop", state="OPEN", is_cross_repo=False, author_login="wow-engineering[bot]"), "REPAIR_PR_INVALID_BASE"),
            (dict(branch="wow-v17/gemini-experiment-nfl_receptions-1-1", base_ref="main", state="OPEN", is_cross_repo=True, author_login="wow-engineering[bot]"), "REPAIR_PR_CROSS_REPO_FORBIDDEN"),
            (dict(branch="wow-v17/gemini-experiment-nfl_receptions-1-1", base_ref="main", state="OPEN", is_cross_repo=False, author_login="random-user"), "REPAIR_PR_AUTHOR_NOT_ENGINEERING_APP"),
        ]:
            with self.assertRaises(GuardViolation) as ctx:
                validate_repair_pr_target(**kwargs)
            self.assertEqual(ctx.exception.code, expected_code)

    def test_committed_branch_diff_blocks_prior_commits_outside_experiments(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Clean committed branch diff passes
            ok_res = verify_committed_branch_diff(
                repo_root=root,
                base_ref="origin/main",
                committed_paths=["artifacts/wow-engine/v17/experiments/nba_pra/model.py"],
            )
            self.assertEqual(ok_res["status"], "BRANCH_DIFF_VERIFIED")

            # Prior commit touching workflow or production file fails closed!
            with self.assertRaises(GuardViolation) as ctx:
                verify_committed_branch_diff(
                    repo_root=root,
                    base_ref="origin/main",
                    committed_paths=[
                        "artifacts/wow-engine/v17/experiments/nba_pra/model.py",
                        ".github/workflows/wow-v17-gemini-challenger.yml",
                    ],
                )
            self.assertEqual(ctx.exception.code, "BRANCH_DIFF_BOUNDARY_VIOLATION")

    def test_verify_workspace_catches_committed_escape_even_when_worktree_is_clean(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exp_dir = root / "artifacts/wow-engine/v17/experiments/nba_pra"
            exp_dir.mkdir(parents=True)
            (exp_dir / "model.py").write_text("x = 1\n", encoding="utf-8")
            (exp_dir / "provenance_manifest.json").write_text(json.dumps({
                "can_execute": False,
                "production_change": False,
                "terminal_authority": "V17_TERMINAL_REDUCER",
                "model_sha256": "a" * 64,
            }), encoding="utf-8")
            with self.assertRaises(GuardViolation) as ctx:
                verify_workspace(
                    repo_root=root,
                    changed_paths=[
                        "artifacts/wow-engine/v17/experiments/nba_pra/model.py",
                        "artifacts/wow-engine/v17/experiments/nba_pra/provenance_manifest.json",
                    ],
                    committed_paths=["artifacts/wow-engine/v17/factory/enforce_gemini_challenger_guard.py"],
                )
            self.assertEqual(ctx.exception.code, "WRITE_BOUNDARY_VIOLATION")

    def test_parse_git_diff_name_status_z_captures_renames_and_modifications(self):
        raw = b"M\x00artifacts/wow-engine/v17/experiments/a/x.py\x00R100\x00.github/workflows/p.yml\x00artifacts/wow-engine/v17/experiments/a/p.yml\x00"
        paths = parse_git_diff_name_status_z(raw)
        self.assertIn(".github/workflows/p.yml", paths)
        self.assertIn("artifacts/wow-engine/v17/experiments/a/x.py", paths)
        self.assertEqual(parse_git_diff_name_status_z(b""), [])

    # --- 3. HTTP 402 & Receipt Inspection Tests ---
    def test_inspect_receipt_halts_on_http_402(self):
        with tempfile.TemporaryDirectory() as td:
            rec = Path(td) / "receipt.json"
            err = Path(td) / "stderr.log"
            rec.write_text("", encoding="utf-8")
            err.write_text("APIError: HTTP 402 Payment Required — credits exhausted", encoding="utf-8")
            with self.assertRaises(GuardViolation) as ctx:
                inspect_gemini_receipt(rec, err, exit_code=1)
            self.assertEqual(ctx.exception.code, "GEMINI_PROVIDER_HTTP_402_BLOCKED")

    def test_inspect_receipt_halts_on_quota_429_nonzero_and_malformed_json(self):
        with tempfile.TemporaryDirectory() as td:
            rec = Path(td) / "receipt.json"
            rec.write_text('{"error": {"status": "RESOURCE_EXHAUSTED"}}', encoding="utf-8")
            with self.assertRaises(GuardViolation) as ctx:
                inspect_gemini_receipt(rec, None, exit_code=1)
            self.assertEqual(ctx.exception.code, "GEMINI_PROVIDER_QUOTA_BLOCKED")

            rec.write_text("not json at all", encoding="utf-8")
            with self.assertRaises(GuardViolation) as ctx2:
                inspect_gemini_receipt(rec, None, exit_code=0)
            self.assertEqual(ctx2.exception.code, "GEMINI_RECEIPT_MALFORMED_JSON")

            rec.write_text('{"error": "generic failure"}', encoding="utf-8")
            with self.assertRaises(GuardViolation) as ctx3:
                inspect_gemini_receipt(rec, None, exit_code=0)
            self.assertEqual(ctx3.exception.code, "GEMINI_CLI_REPORTED_ERROR")

    def test_inspect_receipt_accepts_valid_json_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            rec = Path(td) / "receipt.json"
            rec.write_text('{"response": "Built challenger", "stats": {"tokens": 420}}', encoding="utf-8")
            res = inspect_gemini_receipt(rec, None, exit_code=0)
            self.assertEqual(res["status"], "RECEIPT_OK")
            self.assertFalse(res["can_execute"])
            self.assertEqual(res["terminal_authority"], "V17_TERMINAL_REDUCER")

    # --- 4. Write Boundary, Mandatory/Deleted Manifest, Trust-Root & Symlink Escape Tests ---
    def test_verify_workspace_passes_clean_experiment_and_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exp_dir = root / "artifacts/wow-engine/v17/experiments/nba_player_pra"
            exp_dir.mkdir(parents=True)
            (exp_dir / "model.py").write_text("# challenger\n", encoding="utf-8")
            manifest = {
                "can_execute": False,
                "production_change": False,
                "terminal_authority": "V17_TERMINAL_REDUCER",
                "dataset_sha256": "a" * 64,
                "model_sha256": "b" * 64,
            }
            (exp_dir / "provenance_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            res = verify_workspace(
                repo_root=root,
                changed_paths=[
                    "artifacts/wow-engine/v17/experiments/nba_player_pra/model.py",
                    "artifacts/wow-engine/v17/experiments/nba_player_pra/provenance_manifest.json",
                ],
            )
            self.assertEqual(res["status"], "WORKSPACE_VERIFIED")
            self.assertEqual(len(res["verified_manifests"]), 1)

    def test_verify_workspace_fails_closed_when_provenance_manifest_omitted_or_deleted(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exp_dir = root / "artifacts/wow-engine/v17/experiments/nba_player_pra"
            exp_dir.mkdir(parents=True)
            (exp_dir / "model.py").write_text("# challenger without manifest\n", encoding="utf-8")
            with self.assertRaises(GuardViolation) as ctx:
                verify_workspace(
                    repo_root=root,
                    changed_paths=["artifacts/wow-engine/v17/experiments/nba_player_pra/model.py"],
                )
            self.assertEqual(ctx.exception.code, "PROVENANCE_MANIFEST_MISSING")

            # Deleted manifest in diff must also fail closed
            with self.assertRaises(GuardViolation) as ctx2:
                verify_workspace(
                    repo_root=root,
                    changed_paths=["artifacts/wow-engine/v17/experiments/nba_player_pra/provenance_manifest.json"],
                )
            self.assertEqual(ctx2.exception.code, "WRITE_BOUNDARY_VIOLATION")

    def test_verify_workspace_rejects_empty_diff(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(GuardViolation) as ctx:
                verify_workspace(repo_root=Path(td), changed_paths=[])
            self.assertEqual(ctx.exception.code, "EXPERIMENT_NO_CHANGES_PRODUCED")

    def test_verify_workspace_blocks_trust_roots_and_production_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            forbidden_paths = [
                "",
                "/etc/passwd",
                "./artifacts/wow-engine/v17/experiments/x.py",
                ".github/workflows/wow-v17-gemini-challenger.yml",
                ".agents/skills/wow-v17-specialist-factory/SKILL.md",
                "CODEOWNERS",
                "GEMINI.md",
                "artifacts/wow-engine/v17/nba_server_hydration.py",
                "artifacts/wow-engine/v17/experiments/../../api_g11.py",
            ]
            for fp in forbidden_paths:
                ok, _ = is_path_within_experiments(fp, repo_root=root)
                self.assertFalse(ok, f"Expected forbidden path to be rejected: {fp}")

    def test_verify_workspace_blocks_symlink_escape(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exp_dir = root / "artifacts/wow-engine/v17/experiments/nfl_receptions"
            exp_dir.mkdir(parents=True)
            secret_target = root / "CODEOWNERS"
            secret_target.write_text("* @owner\n", encoding="utf-8")
            link = exp_dir / "escape_link.txt"
            os.symlink(secret_target, link)
            with self.assertRaises(GuardViolation) as ctx:
                verify_workspace(
                    repo_root=root,
                    changed_paths=["artifacts/wow-engine/v17/experiments/nfl_receptions/escape_link.txt"],
                )
            self.assertEqual(ctx.exception.code, "WRITE_BOUNDARY_VIOLATION")

    def test_git_porcelain_z_rename_catches_source_outside_experiments(self):
        raw = b"R  artifacts/wow-engine/v17/experiments/x/a.py\x00.github/workflows/prod.yml\x00"
        paths = parse_git_status_porcelain_z(raw)
        self.assertIn(".github/workflows/prod.yml", paths)
        self.assertEqual(parse_git_status_porcelain_z(b""), [])

    # --- 5. Provenance Manifest Invariant Negative Tests ---
    def test_manifest_rejects_can_execute_true_bad_authority_or_bad_sha256(self):
        with tempfile.TemporaryDirectory() as td:
            m = Path(td) / "provenance_manifest.json"
            for payload, code in [
                ({"can_execute": True, "production_change": False, "terminal_authority": "V17_TERMINAL_REDUCER"}, "INVARIANT_CAN_EXECUTE_VIOLATION"),
                ({"can_execute": False, "production_change": True, "terminal_authority": "V17_TERMINAL_REDUCER"}, "INVARIANT_PRODUCTION_CHANGE_VIOLATION"),
                ({"can_execute": False, "production_change": False, "terminal_authority": "OTHER_REDUCER"}, "INVARIANT_TERMINAL_AUTHORITY_VIOLATION"),
                ({"can_execute": False, "production_change": False, "terminal_authority": "V17_TERMINAL_REDUCER", "dataset_sha256": "bad"}, "INVALID_SHA256_DIGEST"),
            ]:
                m.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaises(GuardViolation) as ctx:
                    validate_provenance_manifest(m)
                self.assertEqual(ctx.exception.code, code)

    # --- 6. CLI Entrypoint (`main`) Coverage Tests ---
    def test_cli_main_subcommands_pass_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            gh_out = Path(td) / "github_output.txt"
            old_env = os.environ.get("GITHUB_OUTPUT")
            os.environ["GITHUB_OUTPUT"] = str(gh_out)
            try:
                rc = guard_main(["sanitize-inputs", "--sport", "NBA", "--market", "player_pra", "--model", "auto"])
                self.assertEqual(rc, 0)
                self.assertIn("experiment_slug=nba_player_pra", gh_out.read_text(encoding="utf-8"))
            finally:
                if old_env is None:
                    os.environ.pop("GITHUB_OUTPUT", None)
                else:
                    os.environ["GITHUB_OUTPUT"] = old_env

            self.assertEqual(guard_main(["sanitize-inputs", "--sport", "invalid", "--market", "x"]), 1)
            self.assertEqual(guard_main([
                "validate-repair-pr",
                "--branch", "wow-v17/gemini-experiment-nba_pra-10-1",
                "--base-ref", "main",
                "--state", "OPEN",
                "--is-cross-repo", "false",
                "--author", "wow-engineering[bot]",
            ]), 0)
            self.assertEqual(guard_main([
                "validate-repair-pr",
                "--branch", "main",
                "--base-ref", "main",
                "--state", "OPEN",
                "--is-cross-repo", "false",
                "--author", "wow-engineering[bot]",
            ]), 1)

            rec = Path(td) / "receipt.json"
            rec.write_text('{"response": "ok", "stats": {}}', encoding="utf-8")
            self.assertEqual(guard_main(["inspect-receipt", "--receipt", str(rec), "--exit-code", "0"]), 0)


    def test_resolve_experiment_slug_dir_strips_experiments_prefix(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            slug_dir = resolve_experiment_slug_dir(
                "artifacts/wow-engine/v17/experiments/nba_pra/model.py",
                repo_root=root,
            )
            self.assertEqual(slug_dir, root / "artifacts/wow-engine/v17/experiments/nba_pra")
            self.assertEqual(slug_dir.name, "nba_pra")
            self.assertNotEqual(slug_dir.name, "artifacts")
            self.assertIsNone(
                resolve_experiment_slug_dir("artifacts/wow-engine/v17/experiments/top_level.py", repo_root=root)
            )
            self.assertIsNone(
                resolve_experiment_slug_dir("artifacts/wow-engine/v17/other.py", repo_root=root)
            )

    def test_cli_verify_branch_diff_and_verify_workspace_with_mocked_git(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exp_dir = root / "artifacts/wow-engine/v17/experiments/nba_pra"
            exp_dir.mkdir(parents=True)
            (exp_dir / "model.py").write_text("x = 1\n", encoding="utf-8")
            (exp_dir / "provenance_manifest.json").write_text(json.dumps({
                "can_execute": False,
                "production_change": False,
                "terminal_authority": "V17_TERMINAL_REDUCER",
                "model_sha256": "a" * 64,
            }), encoding="utf-8")

            def _fake_run_clean(cmd, **kwargs):
                if "diff" in cmd:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=b"A\x00artifacts/wow-engine/v17/experiments/nba_pra/model.py\x00"
                    )
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=b"?? artifacts/wow-engine/v17/experiments/nba_pra/provenance_manifest.json\x00"
                )

            with mock.patch("enforce_gemini_challenger_guard.subprocess.run", side_effect=_fake_run_clean):
                self.assertEqual(guard_main(["verify-branch-diff", "--repo-root", str(root), "--base-ref", "main"]), 0)
                self.assertEqual(guard_main(["verify-workspace", "--repo-root", str(root), "--base-ref", "main"]), 0)

            def _fake_run_escape(cmd, **kwargs):
                if "diff" in cmd:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=b"M\x00.github/workflows/wow-v17-gemini-challenger.yml\x00"
                    )
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=b"?? artifacts/wow-engine/v17/experiments/nba_pra/model.py\x00"
                )

            with mock.patch("enforce_gemini_challenger_guard.subprocess.run", side_effect=_fake_run_escape):
                self.assertEqual(guard_main(["verify-branch-diff", "--repo-root", str(root), "--base-ref", "main"]), 1)
                self.assertEqual(guard_main(["verify-workspace", "--repo-root", str(root), "--base-ref", "main"]), 1)

    @unittest.skipUnless(shutil.which("git"), "git binary not available")
    def test_real_git_repo_cli_verify_branch_diff_and_verify_workspace(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "WOW Test",
                "GIT_AUTHOR_EMAIL": "wow-test@example.com",
                "GIT_COMMITTER_NAME": "WOW Test",
                "GIT_COMMITTER_EMAIL": "wow-test@example.com",
            }
            subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True, env=env)
            (root / "README.md").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=str(root), check=True, capture_output=True, env=env)
            subprocess.run(["git", "commit", "-m", "base"], cwd=str(root), check=True, capture_output=True, env=env)
            base_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=str(root), check=True, capture_output=True, text=True, env=env
            ).stdout.strip()

            subprocess.run(
                ["git", "switch", "-c", "wow-v17/gemini-experiment-nba_pra-1-1"],
                cwd=str(root), check=True, capture_output=True, env=env,
            )
            exp_dir = root / "artifacts/wow-engine/v17/experiments/nba_pra"
            exp_dir.mkdir(parents=True)
            (exp_dir / "model.py").write_text("x = 1\n", encoding="utf-8")
            (exp_dir / "provenance_manifest.json").write_text(json.dumps({
                "can_execute": False,
                "production_change": False,
                "terminal_authority": "V17_TERMINAL_REDUCER",
                "model_sha256": "a" * 64,
            }), encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(root), check=True, capture_output=True, env=env)
            subprocess.run(["git", "commit", "-m", "exp commit"], cwd=str(root), check=True, capture_output=True, env=env)

            self.assertEqual(guard_main(["verify-branch-diff", "--repo-root", str(root), "--base-ref", base_sha]), 0)

            (exp_dir / "test_model.py").write_text("assert True\n", encoding="utf-8")
            self.assertEqual(guard_main(["verify-workspace", "--repo-root", str(root), "--base-ref", base_sha]), 0)

            (root / "README.md").write_text("tampered\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=str(root), check=True, capture_output=True, env=env)
            subprocess.run(["git", "commit", "-m", "escape"], cwd=str(root), check=True, capture_output=True, env=env)
            self.assertEqual(guard_main(["verify-branch-diff", "--repo-root", str(root), "--base-ref", base_sha]), 1)
            self.assertEqual(guard_main(["verify-workspace", "--repo-root", str(root), "--base-ref", base_sha]), 1)

    # --- 7. Workflow YAML Static Security & Governance Audit ---
    def test_workflow_yaml_passes_static_security_audit(self):
        wf_path = _resolve_workflow_path()
        self.assertTrue(wf_path.exists(), f"Workflow missing at {wf_path}")
        raw = wf_path.read_text(encoding="utf-8")

        self.assertNotIn("\t", raw)
        self.assertIsNone(re.search(r"^\s{2}push\s*:", raw, flags=re.MULTILINE))
        self.assertIsNotNone(re.search(r"^\s{2}workflow_dispatch\s*:", raw, flags=re.MULTILINE))

        # Block unsafe flags, deprecated models, broken bot key, and nonexistent prefetch_corpus.py
        for forbidden_token in (
            "--yolo",
            "--approval-mode=yolo",
            "gemini-2.5-pro",
            "gemini-2.5-flash",
            "gemini-4-argon",
            "prefetch_corpus.py",
            "WOW_ENGINEERING_BOT_PRIVATE_KEY",
        ):
            self.assertNotIn(forbidden_token, raw)

        # Verify repo-native wow-engineering environment + composite token action + pinned CLI + P1 guards
        self.assertIn("environment: wow-engineering", raw)
        self.assertIn("github.repository == 'gregoryharper84-ship-it/WOW-Dashboard' && github.ref == 'refs/heads/main'", raw)
        self.assertIn("uses: ./.github/actions/wow-engineering-token", raw)
        self.assertIn("app-id: ${{ vars.WOW_ENGINEERING_APP_ID }}", raw)
        self.assertIn("app-private-key: ${{ secrets.WOW_ENGINEERING_APP_PRIVATE_KEY }}", raw)
        self.assertIn("ENGINEERING_APP_CREDENTIAL_MISSING", raw)
        self.assertIn("@google/gemini-cli@0.64.0", raw)
        self.assertIn("timeout 900s env GEMINI_CLI_TRUST_WORKSPACE=true gemini -e none", raw)
        self.assertIn("trusted_gemini_challenger_guard.py", raw)
        self.assertIn("verify-branch-diff", raw)
        self.assertIn('--base-ref "${TRUSTED_MAIN_SHA}"', raw)
        self.assertIn("--approval-mode auto_edit", raw)
        self.assertIn("--output-format json", raw)
        self.assertIn('GEMINI_CLI_TRUST_WORKSPACE: "true"', raw)
        self.assertIn('PYTHONPATH="artifacts/wow-engine" python -m pytest', raw)
        self.assertIn("validate-repair-pr", raw)
        self.assertIn("persist-credentials: false", raw)

        run_blocks = _extract_run_blocks(raw)
        self.assertGreaterEqual(len(run_blocks), 6)
        for blk in run_blocks:
            self.assertIsNone(
                re.search(r"\$\{\{\s*inputs\.", blk),
                f"Direct inputs interpolation found inside run block:\n{blk}",
            )

        if yaml is not None:
            doc = yaml.safe_load(raw)
            self.assertIsInstance(doc, dict)
            on_block = doc.get("on", doc.get(True))
            self.assertNotIn("push", on_block)
            self.assertEqual(doc["permissions"]["contents"], "read")
            job = doc["jobs"]["gemini-challenger"]
            self.assertEqual(job["environment"], "wow-engineering")
            steps = job["steps"]
            self.assertTrue(steps[0]["uses"].startswith("actions/checkout@"))
            self.assertEqual(steps[1]["uses"], "./.github/actions/wow-engineering-token")

    def test_workflow_run_blocks_pass_bash_syntax_check(self):
        wf_path = _resolve_workflow_path()
        raw = wf_path.read_text(encoding="utf-8")
        blocks = _extract_run_blocks(raw)
        self.assertGreaterEqual(len(blocks), 6)
        for idx, blk in enumerate(blocks):
            non_empty = [ln for ln in blk.splitlines() if ln.strip()]
            min_indent = min(len(ln) - len(ln.lstrip(" ")) for ln in non_empty)
            script = "\n".join(ln[min_indent:] if len(ln) >= min_indent else "" for ln in blk.splitlines())
            self.assertNotIn("--yolo", script)
            self.assertNotIn("--approval-mode=yolo", script)
            proc = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, f"bash -n failed on run block #{idx}:\n{proc.stderr}\n{script}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
