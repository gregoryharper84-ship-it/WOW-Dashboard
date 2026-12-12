import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

try:
    import yaml  # type: ignore
except ImportError:
    yaml = None


def _resolve_repo_root() -> Path:
    here = Path(__file__).resolve().parent
    for candidate in (here, here.parent, here.parent.parent, here.parent.parent.parent):
        if (candidate / ".github" / "workflows" / "wow-v17-postslate-daily-grade.yml").exists():
            return candidate
        if (candidate / "wow-v17-postslate-daily-grade.yml").exists():
            return candidate
    return here


REPO_ROOT = _resolve_repo_root()
for _extra in (
    REPO_ROOT / "artifacts" / "wow-engine" / "v17" / "experiments",
    Path(__file__).resolve().parent,
):
    if (_extra / "run_pregame_stage_pipeline.py").exists():
        if str(_extra) not in sys.path:
            sys.path.insert(0, str(_extra))
        break

from run_pregame_stage_pipeline import run_pregame_stage  # noqa: E402


def _workflow_path(filename: str) -> Path:
    p = REPO_ROOT / ".github" / "workflows" / filename
    if p.exists():
        return p
    return Path(__file__).resolve().parent / filename


def _extract_run_blocks(workflow_text: str) -> list[str]:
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
            blocks.append(rhs)
        i += 1
    return blocks


def _dedent_block(blk: str) -> str:
    non_empty = [ln for ln in blk.splitlines() if ln.strip()]
    min_indent = min(len(ln) - len(ln.lstrip(" ")) for ln in non_empty)
    return "\n".join(ln[min_indent:] if len(ln) >= min_indent else "" for ln in blk.splitlines())


class TestAutomatedPregameAndPostSlateWorkflows(unittest.TestCase):
    def test_both_workflows_enforce_read_only_security_and_patch01_schedule_separation(self):
        for wf_name, expected_cron in (
            ("wow-v17-pregame-stage-rescore.yml", 'cron: "30 21 * * *"'),
            ("wow-v17-postslate-daily-grade.yml", 'cron: "30 14 * * *"'),
        ):
            wf_path = _workflow_path(wf_name)
            self.assertTrue(wf_path.exists(), f"Missing {wf_path}")
            raw = wf_path.read_text(encoding="utf-8")

            self.assertNotIn("\t", raw)
            self.assertIsNone(re.search(r"^\s{2}push\s*:", raw, flags=re.MULTILINE))
            self.assertIsNone(re.search(r"^\s{2}pull_request\s*:", raw, flags=re.MULTILINE))
            self.assertIn(expected_cron, raw)
            self.assertIn("workflow_dispatch:", raw)
            self.assertIn("contents: read", raw)
            self.assertIn("persist-credentials: false", raw)
            self.assertIn("github.repository == 'gregoryharper84-ship-it/WOW-Dashboard' && github.ref == 'refs/heads/main'", raw)
            self.assertIn("actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", raw)

            for forbidden in (
                "contents: write",
                "pull-requests: write",
                "secrets.",
                "wow-engineering-token",
                "create-github-app-token",
                "git push",
                "gh pr ",
            ):
                self.assertNotIn(forbidden, raw, f"Forbidden token {forbidden!r} in {wf_name}")

            blocks = _extract_run_blocks(raw)
            self.assertGreaterEqual(len(blocks), 4)
            for idx, blk in enumerate(blocks):
                self.assertIsNone(
                    re.search(r"\$\{\{\s*inputs\.", blk),
                    f"Direct inputs interpolation in {wf_name} block #{idx}",
                )
                script = _dedent_block(blk)
                proc = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
                self.assertEqual(proc.returncode, 0, f"bash -n failed in {wf_name} #{idx}: {proc.stderr}")

            if yaml is not None:
                doc = yaml.safe_load(raw)
                self.assertIsInstance(doc, dict)
                on_block = doc.get("on", doc.get(True))
                self.assertIn("schedule", on_block)
                self.assertIn("workflow_dispatch", on_block)

    def test_pregame_runner_produces_verified_sha256_bundle_and_postslate_stage0_verifies_or_rejects_tamper(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            incoming = root / "artifacts/wow-engine/v17/experiments/slates/incoming"
            incoming.mkdir(parents=True)
            raw_board = incoming / "PrizePicks_PRA_Review_2026-12-13.csv"
            pd.DataFrame([
                {"Player": "Player A", "League": "NBA", "Uploaded line": 24.5},
                {"Player": "Player B", "League": "CBB", "Uploaded line": 18.5},
            ]).to_csv(raw_board, index=False)

            def _fake_hydrate(df, mode="deterministic_only", reference_utc=None):
                self.assertEqual(mode, "deterministic_only")
                return df.copy(), {}, {"mode": mode, "hydrated_rows": len(df)}

            def _fake_rescore(df, n_draws=10000, seed=42):
                out = df.copy()
                out["New_Status"] = ["WATCH", "HOLD"]
                out["New_Side"] = ["MORE", "HOLD"]
                return out

            pregame_out = root / "pregame_bundle"
            ts = datetime(2026, 12, 13, 21, 30, 0, tzinfo=timezone.utc)
            manifest = run_pregame_stage(
                raw_board_csv=raw_board,
                out_dir=pregame_out,
                mode="deterministic_only",
                n_draws=2000,
                seed=7,
                reference_utc=ts,
                hydrate_fn=_fake_hydrate,
                rescore_fn=_fake_rescore,
                git_commit_sha="b" * 40,
                workflow_run_id="12345",
            )
            self.assertFalse(manifest["can_execute"])
            self.assertFalse(manifest["production_change"])
            self.assertEqual(manifest["terminal_authority"], "V17_TERMINAL_REDUCER")
            self.assertEqual(manifest["row_count"], 2)
            self.assertEqual(manifest["active_watch_count"], 1)
            self.assertEqual(manifest["hold_count"], 1)
            self.assertEqual(manifest["recorded_at_utc"], "2026-12-13T21:30:00Z")

            # Verify Recorded_At_UTC stamped on rescored CSV
            res_df = pd.read_csv(pregame_out / "pregame_rescored_slate.csv")
            self.assertTrue((res_df["Recorded_At_UTC"] == "2026-12-13T21:30:00Z").all())
            self.assertTrue((res_df["can_execute"] == False).all())  # noqa: E712

            # Now run post-slate Stage 0 script against that pregame bundle (must PASS & verify SHA-256)
            post_raw = _workflow_path("wow-v17-postslate-daily-grade.yml").read_text(encoding="utf-8")
            stage0_blk = next(b for b in _extract_run_blocks(post_raw) if "PREGAME_ARTIFACT_DIGEST_MISMATCH" in b)
            stage0_script = _dedent_block(stage0_blk)

            gh_out = root / "post_gh_out.txt"
            env_ok = {
                **os.environ,
                "GH_TOKEN": "",
                "GITHUB_REPOSITORY": "",
                "RAW_RESCORED_CSV": "",
                "RAW_BOARD_CSV": "",
                "REQUIRE_STAGED_SLATE": "true",
                "PREGAME_BUNDLE_DIR_OVERRIDE": str(pregame_out),
                "GITHUB_OUTPUT": str(gh_out),
            }
            r_ok = subprocess.run(["bash", "-c", stage0_script], cwd=str(root), env=env_ok, capture_output=True, text=True)
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
            out_txt = gh_out.read_text(encoding="utf-8")
            self.assertIn("has_slate=true", out_txt)
            self.assertIn("source_kind=pregame_artifact", out_txt)
            self.assertIn("pregame_rescored_slate.csv", out_txt)

            # Tamper with pregame_rescored_slate.csv -> Stage 0 MUST fail closed on SHA-256 mismatch!
            (pregame_out / "pregame_rescored_slate.csv").write_text("Player,Tampered\nX,999\n", encoding="utf-8")
            r_tamper = subprocess.run(["bash", "-c", stage0_script], cwd=str(root), env=env_ok, capture_output=True, text=True)
            self.assertNotEqual(r_tamper.returncode, 0)
            self.assertIn("PREGAME_ARTIFACT_DIGEST_MISMATCH", r_tamper.stderr)

    def test_pregame_stage0_discovers_incoming_board_and_blocks_traversal_or_bad_draws(self):
        pre_raw = _workflow_path("wow-v17-pregame-stage-rescore.yml").read_text(encoding="utf-8")
        stage0_blk = next(b for b in _extract_run_blocks(pre_raw) if "PREGAME_NO_INCOMING_BOARD" in b)
        stage0_script = _dedent_block(stage0_blk)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            incoming = root / "artifacts/wow-engine/v17/experiments/slates/incoming"
            incoming.mkdir(parents=True)
            (incoming / "PrizePicks_PRA_Review_2026-12-13.csv").write_text("Player\nA\n", encoding="utf-8")
            gh_out = root / "pre_gh_out.txt"

            env = {
                **os.environ,
                "RAW_BOARD_CSV": "",
                "RAW_N_DRAWS": "10000",
                "REQUIRE_BOARD": "false",
                "GITHUB_OUTPUT": str(gh_out),
            }
            r_ok = subprocess.run(["bash", "-c", stage0_script], cwd=str(root), env=env, capture_output=True, text=True)
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
            out_txt = gh_out.read_text(encoding="utf-8")
            self.assertIn("has_board=true", out_txt)
            self.assertIn("PrizePicks_PRA_Review_2026-12-13.csv", out_txt)

            # Traversal rejected
            r_trav = subprocess.run(
                ["bash", "-c", stage0_script],
                cwd=str(root),
                env={**env, "RAW_BOARD_CSV": "artifacts/wow-engine/v17/experiments/../../bad.csv"},
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r_trav.returncode, 0)
            self.assertIn("INVALID_RAW_BOARD_TRAVERSAL", r_trav.stderr)

            # Out-of-bounds n_draws rejected
            r_draws = subprocess.run(
                ["bash", "-c", stage0_script],
                cwd=str(root),
                env={**env, "RAW_N_DRAWS": "999999"},
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r_draws.returncode, 0)
            self.assertIn("INVALID_N_DRAWS", r_draws.stderr)

    def test_postslate_stage2_manifest_and_step_summary_generation(self):
        post_raw = _workflow_path("wow-v17-postslate-daily-grade.yml").read_text(encoding="utf-8")
        stage2_blk = next(b for b in _extract_run_blocks(post_raw) if "POSTSLATE_MANIFEST_WRITTEN" in b)
        stage2_script = _dedent_block(stage2_blk)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            slates = root / "artifacts/wow-engine/v17/experiments/slates"
            slates.mkdir(parents=True)
            rescored = slates / "PrizePicks_PRA_Rescored_2026-12-11_12_FINAL.csv"
            rescored.write_text("Player,Actual\nA,20\n", encoding="utf-8")

            out_dir = root / "out"
            out_dir.mkdir()
            out_rows = out_dir / "postslate_graded_rows.csv"
            out_rows.write_text("Player,Settlement\nA,WIN\n", encoding="utf-8")
            out_summary = out_dir / "postslate_benchmark_summary.json"
            out_summary.write_text(json.dumps({"wins": 1, "losses": 0, "can_execute": False}), encoding="utf-8")
            gh_summary = root / "step_summary.md"

            env = {
                **os.environ,
                "SOURCE_KIND": "pregame_artifact",
                "PREGAME_ARTIFACT_ID": "777888",
                "RESCORED_CSV": "artifacts/wow-engine/v17/experiments/slates/PrizePicks_PRA_Rescored_2026-12-11_12_FINAL.csv",
                "RAW_BOARD_CSV": "",
                "OUT_DIR": str(out_dir),
                "OUT_ROWS": str(out_rows),
                "OUT_SUMMARY": str(out_summary),
                "GITHUB_SHA": "a" * 40,
                "GITHUB_RUN_ID": "99999",
                "GITHUB_STEP_SUMMARY": str(gh_summary),
            }
            r = subprocess.run(["bash", "-c", stage2_script], cwd=str(root), env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            manifest = json.loads((out_dir / "postslate_sha256_manifest.json").read_text(encoding="utf-8"))
            self.assertFalse(manifest["can_execute"])
            self.assertEqual(manifest["pregame_artifact_id"], "777888")
            self.assertEqual(manifest["terminal_authority"], "V17_TERMINAL_REDUCER")
            self.assertEqual(len(manifest["graded_rows_csv_sha256"]), 64)
            self.assertIn("pregame_artifact", gh_summary.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
