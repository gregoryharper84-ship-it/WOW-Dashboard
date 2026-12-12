import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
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
    parse_git_status_porcelain_z,
    sanitize_inputs,
    validate_provenance_manifest,
    validate_repair_pr_target,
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
    # --- 1. Input Sanitization Tests (CodeQL / Shell Injection Defense) ---
    def test_sanitize_inputs_accepts_valid_sport_and_market(self):
        out = sanitize_inputs(sport="NBA", market="player_pra", dataset_key="nba_box_v1", model="auto")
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

        with self.assertRaises(GuardViolation) as ctx4:
            sanitize_inputs(sport="nba", market="pra", dataset_key="../secret")
        self.assertEqual(ctx4.exception.code, "INVALID_DATASET_KEY")

        with self.assertRaises(GuardViolation) as ctx5:
            sanitize_inputs(sport="nba", market="pra", model="bad;model")
        self.assertEqual(ctx5.exception.code, "INVALID_MODEL_NAME")

    # --- 2. Repair-PR Security Boundary Tests (Prevents Arbitrary Branch Push) ---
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
        with self.assertRaises(GuardViolation) as c1:
            validate_repair_pr_target(
                branch="feat/some-other-pr",
                base_ref="main",
                state="OPEN",
                is_cross_repo=False,
                author_login="wow-engineering[bot]",
            )
        self.assertEqual(c1.exception.code, "REPAIR_PR_BRANCH_NOT_GOVERNED_GEMINI_EXPERIMENT")

        with self.assertRaises(GuardViolation) as c2:
            validate_repair_pr_target(
                branch="wow-v17/gemini-experiment-nfl_receptions-1-1",
                base_ref="main",
                state="CLOSED",
                is_cross_repo=False,
                author_login="wow-engineering[bot]",
            )
        self.assertEqual(c2.exception.code, "REPAIR_PR_NOT_OPEN")

        with self.assertRaises(GuardViolation) as c3:
            validate_repair_pr_target(
                branch="wow-v17/gemini-experiment-nfl_receptions-1-1",
                base_ref="develop",
                state="OPEN",
                is_cross_repo=False,
                author_login="wow-engineering[bot]",
            )
        self.assertEqual(c3.exception.code, "REPAIR_PR_INVALID_BASE")

        with self.assertRaises(GuardViolation) as c4:
            validate_repair_pr_target(
                branch="wow-v17/gemini-experiment-nfl_receptions-1-1",
                base_ref="main",
                state="OPEN",
                is_cross_repo=True,
                author_login="wow-engineering[bot]",
            )
        self.assertEqual(c4.exception.code, "REPAIR_PR_CROSS_REPO_FORBIDDEN")

        with self.assertRaises(GuardViolation) as c5:
            validate_repair_pr_target(
                branch="wow-v17/gemini-experiment-nfl_receptions-1-1",
                base_ref="main",
                state="OPEN",
                is_cross_repo=False,
                author_login="random-user",
            )
        self.assertEqual(c5.exception.code, "REPAIR_PR_AUTHOR_NOT_ENGINEERING_APP")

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

    # --- 4. Write Boundary, Mandatory Manifest, Trust-Root & Symlink Escape Tests ---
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

    def test_verify_workspace_fails_closed_when_provenance_manifest_omitted(self):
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
            m.write_text(json.dumps({
                "can_execute": True,
                "production_change": False,
                "terminal_authority": "V17_TERMINAL_REDUCER",
            }), encoding="utf-8")
            with self.assertRaises(GuardViolation) as ctx:
                validate_provenance_manifest(m)
            self.assertEqual(ctx.exception.code, "INVARIANT_CAN_EXECUTE_VIOLATION")

            m.write_text(json.dumps({
                "can_execute": False,
                "production_change": True,
                "terminal_authority": "V17_TERMINAL_REDUCER",
            }), encoding="utf-8")
            with self.assertRaises(GuardViolation) as ctx_p:
                validate_provenance_manifest(m)
            self.assertEqual(ctx_p.exception.code, "INVARIANT_PRODUCTION_CHANGE_VIOLATION")

            m.write_text(json.dumps({
                "can_execute": False,
                "production_change": False,
                "terminal_authority": "OTHER_REDUCER",
            }), encoding="utf-8")
            with self.assertRaises(GuardViolation) as ctx_a:
                validate_provenance_manifest(m)
            self.assertEqual(ctx_a.exception.code, "INVARIANT_TERMINAL_AUTHORITY_VIOLATION")

            m.write_text(json.dumps({
                "can_execute": False,
                "production_change": False,
                "terminal_authority": "V17_TERMINAL_REDUCER",
                "dataset_sha256": "not-a-64-hex-hash",
            }), encoding="utf-8")
            with self.assertRaises(GuardViolation) as ctx2:
                validate_provenance_manifest(m)
            self.assertEqual(ctx2.exception.code, "INVALID_SHA256_DIGEST")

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

            rc_bad = guard_main(["sanitize-inputs", "--sport", "invalid", "--market", "x"])
            self.assertEqual(rc_bad, 1)

            rc_rep_ok = guard_main([
                "validate-repair-pr",
                "--branch", "wow-v17/gemini-experiment-nba_pra-10-1",
                "--base-ref", "main",
                "--state", "OPEN",
                "--is-cross-repo", "false",
                "--author", "wow-engineering[bot]",
            ])
            self.assertEqual(rc_rep_ok, 0)

            rc_rep_bad = guard_main([
                "validate-repair-pr",
                "--branch", "main",
                "--base-ref", "main",
                "--state", "OPEN",
                "--is-cross-repo", "false",
                "--author", "wow-engineering[bot]",
            ])
            self.assertEqual(rc_rep_bad, 1)

            rec = Path(td) / "receipt.json"
            rec.write_text('{"response": "ok", "stats": {}}', encoding="utf-8")
            self.assertEqual(guard_main(["inspect-receipt", "--receipt", str(rec), "--exit-code", "0"]), 0)

    # --- 7. Workflow YAML Static Security & Governance Audit ---
    def test_workflow_yaml_passes_static_security_audit(self):
        wf_path = _resolve_workflow_path()
        self.assertTrue(wf_path.exists(), f"Workflow missing at {wf_path}")
        raw = wf_path.read_text(encoding="utf-8")

        self.assertNotIn("\t", raw)
        self.assertIsNone(re.search(r"^\s{2}push\s*:", raw, flags=re.MULTILINE))
        self.assertIsNotNone(re.search(r"^\s{2}workflow_dispatch\s*:", raw, flags=re.MULTILINE))

        for forbidden_token in ("--yolo", "--approval-mode=yolo", "gemini-2.5-pro", "gemini-2.5-flash", "gemini-4-argon"):
            self.assertNotIn(forbidden_token, raw)

        # Verify all hardened controls & TestDriver review fixes are present
        self.assertIn("--approval-mode auto_edit", raw)
        self.assertIn("--output-format json", raw)
        self.assertIn('GEMINI_CLI_TRUST_WORKSPACE: "true"', raw)
        self.assertIn('PYTHONPATH="artifacts/wow-engine" python -m pytest', raw)
        self.assertIn("PREFETCH_CORPUS_SCRIPT_MISSING", raw)
        self.assertIn("validate-repair-pr", raw)
        self.assertIn("actions/create-github-app-token@v3", raw)
        self.assertIn("permission-checks: read", raw)
        self.assertIn("permission-contents: write", raw)
        self.assertIn("permission-pull-requests: write", raw)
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
