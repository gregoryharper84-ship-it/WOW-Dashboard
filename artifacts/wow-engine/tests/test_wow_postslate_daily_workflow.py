import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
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
            self.assertIn("actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9", raw)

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
                {"Player": "Player A", "League": "NBA", "Uploaded line": 24.5, "ESPN target event ID": "401001"},
                {"Player": "Player B", "League": "CBB", "Uploaded line": 18.5, "ESPN target event ID": "401002"},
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
            grader_dst = root / "artifacts/wow-engine/v17/experiments/wow_postslate_grader.py"
            shutil.copy2(REPO_ROOT / "artifacts/wow-engine/v17/experiments/wow_postslate_grader.py", grader_dst)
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


FAKE_GH = """#!/usr/bin/env bash
echo "$*" >> "$FAKE_GH_DIR/calls.log"
[ "$1" = "api" ] || exit 2
p="$2"
case "$p" in
  */actions/workflows/*/runs*) cat "$FAKE_GH_DIR/runs.json" ;;
  */actions/runs/*/artifacts*)
    id="$(echo "$p" | sed -E 's#.*/runs/([0-9]+)/artifacts.*#\\1#')"
    cat "$FAKE_GH_DIR/artifacts_${id}.json" ;;
  */actions/artifacts/*/zip)
    id="$(echo "$p" | sed -E 's#.*/artifacts/([0-9]+)/zip#\\1#')"
    cat "$FAKE_GH_DIR/zip_${id}.zip" ;;
  *) exit 1 ;;
esac
"""

SLATES_REL = "artifacts/wow-engine/v17/experiments/slates"
GRADER_REL = "artifacts/wow-engine/v17/experiments/wow_postslate_grader.py"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _board_csv(leagues, with_event_id=True, market=None) -> str:
    rows = []
    for i, lg in enumerate(leagues):
        row = {"Matchup": f"A@B{i}", "Player": f"P{i}", "League": lg}
        if with_event_id:
            row["ESPN target event ID"] = f"4010{i}"
        if market:
            row["Market"] = market
        rows.append(row)
    return pd.DataFrame(rows).to_csv(index=False)


class TestPostSlateReviewFindingFixes(unittest.TestCase):
    """Regression tests for Codex/TestDriver findings on PR #3155 (Stage 0 hardening)."""

    @classmethod
    def setUpClass(cls):
        raw = _workflow_path("wow-v17-postslate-daily-grade.yml").read_text(encoding="utf-8")
        cls.raw = raw
        cls.stage0 = _dedent_block(next(b for b in _extract_run_blocks(raw) if "PREGAME_ARTIFACT_DIGEST_MISMATCH" in b))

    def _root(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        (root / SLATES_REL).mkdir(parents=True)
        grader_dst = root / GRADER_REL
        grader_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / GRADER_REL, grader_dst)
        fake = root / "fakebin"
        fake.mkdir()
        gh = fake / "gh"
        gh.write_text(FAKE_GH, encoding="utf-8")
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        py = fake / "python"
        py.symlink_to(sys.executable)
        (root / "gh_state").mkdir()
        (root / "runner_temp").mkdir()
        return root

    def _run(self, root, *, rescored="", raw_board="", require="false", max_age=None, with_gh=True):
        env = {
            **os.environ,
            "PATH": f"{root / 'fakebin'}{os.pathsep}{os.environ.get('PATH', '')}",
            "GH_TOKEN": "tok" if with_gh else "",
            "GITHUB_REPOSITORY": "gregoryharper84-ship-it/WOW-Dashboard" if with_gh else "",
            "FAKE_GH_DIR": str(root / "gh_state"),
            "RUNNER_TEMP": str(root / "runner_temp"),
            "RAW_RESCORED_CSV": rescored,
            "RAW_BOARD_CSV": raw_board,
            "REQUIRE_STAGED_SLATE": require,
            "GITHUB_OUTPUT": str(root / "gh_out.txt"),
            "GITHUB_STEP_SUMMARY": str(root / "gh_summary.md"),
        }
        env.pop("PREGAME_BUNDLE_DIR_OVERRIDE", None)
        if max_age is not None:
            env["MAX_ARTIFACT_AGE_HOURS"] = max_age
        else:
            env.pop("MAX_ARTIFACT_AGE_HOURS", None)
        (root / "gh_out.txt").write_text("", encoding="utf-8")
        return subprocess.run(["bash", "-c", self.stage0], cwd=str(root), env=env, capture_output=True, text=True)

    def _out(self, root) -> str:
        return (root / "gh_out.txt").read_text(encoding="utf-8")

    def _stage_gh_artifact(self, root, *, run_age_h=1.0, art_age_h=1.0, recorded_age_h=1.0,
                           extra_members=None, leagues=("NBA",), run_id=555, art_id=777):
        now = datetime.now(timezone.utc)
        rescored = ("Player,New_Status\n" + "".join(f"P{i},WATCH\n" for i in range(len(leagues)))).encode()
        board = _board_csv(leagues).encode()
        manifest = {
            "can_execute": False,
            "production_change": False,
            "terminal_authority": "V17_TERMINAL_REDUCER",
            "recorded_at_utc": _iso(now - timedelta(hours=recorded_age_h)),
            "rescored_csv_sha256": _sha(rescored),
            "raw_board_csv_sha256": _sha(board),
        }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for info in (extra_members or []):
                zf.writestr(info[0], info[1])
            zf.writestr("pregame_rescored_slate.csv", rescored)
            zf.writestr("pregame_raw_board.csv", board)
            zf.writestr("pregame_sha256_manifest.json", json.dumps(manifest))
        gs = root / "gh_state"
        (gs / f"zip_{art_id}.zip").write_bytes(buf.getvalue())
        (gs / "runs.json").write_text(json.dumps({"workflow_runs": [
            {"id": run_id, "created_at": _iso(now - timedelta(hours=run_age_h)),
             "updated_at": _iso(now - timedelta(hours=run_age_h))}]}), encoding="utf-8")
        (gs / f"artifacts_{run_id}.json").write_text(json.dumps({"artifacts": [
            {"id": art_id, "name": "wow-v17-pregame-rescored-2026-12-12", "expired": False,
             "created_at": _iso(now - timedelta(hours=art_age_h))}]}), encoding="utf-8")

    # --- finding (b): ZIP directory entries / symlinks ---------------------------------
    def test_zip_directory_entry_extracts_cleanly(self):
        root = self._root()
        self._stage_gh_artifact(root, extra_members=[("nested/", b""), ("nested/sub/", b"")])
        r = self._run(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self._out(root)
        self.assertIn("has_slate=true", out)
        self.assertIn("source_kind=pregame_artifact", out)
        self.assertIn("pregame_artifact_id=777", out)
        self.assertTrue((root / "runner_temp" / "pregame_artifact_777" / "nested" / "sub").is_dir())

    def test_zip_symlink_absolute_and_traversal_members_rejected(self):
        for name, attr in (("link.csv", 0o120777 << 16), ("/abs.csv", None), ("../evil.csv", None)):
            with self.subTest(member=name):
                root = self._root()
                self._stage_gh_artifact(root)
                gs = root / "gh_state"
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as zf:
                    zi = zipfile.ZipInfo(name)
                    if attr:
                        zi.external_attr = attr
                    zf.writestr(zi, "x")
                (gs / "zip_777.zip").write_bytes(buf.getvalue())
                r = self._run(root)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("PREGAME_ARTIFACT_UNSAFE_ZIP_MEMBER", r.stderr)

    # --- finding (c): workflow-scoped lookup ---------------------------------------------
    def test_artifact_lookup_is_workflow_scoped(self):
        root = self._root()
        self._stage_gh_artifact(root)
        r = self._run(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = (root / "gh_state" / "calls.log").read_text(encoding="utf-8")
        repo = "repos/gregoryharper84-ship-it/WOW-Dashboard"
        self.assertIn(
            f"api {repo}/actions/workflows/wow-v17-pregame-stage-rescore.yml/runs?branch=main&status=success&per_page=10",
            calls,
        )
        self.assertIn(f"api {repo}/actions/runs/555/artifacts?per_page=100", calls)
        self.assertIn(f"api {repo}/actions/artifacts/777/zip", calls)
        self.assertNotIn("actions/artifacts?per_page=30", calls)
        self.assertNotIn("actions/artifacts?per_page=30", self.raw)

    # --- finding (d): freshness gate -------------------------------------------------------
    def test_stale_run_artifact_and_manifest_are_skipped(self):
        for label, kwargs in (
            ("run", {"run_age_h": 48.0}),
            ("artifact", {"art_age_h": 48.0}),
            ("manifest", {"recorded_age_h": 48.0}),
        ):
            with self.subTest(stale=label):
                root = self._root()
                self._stage_gh_artifact(root, **kwargs)
                r = self._run(root)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("PREGAME_ARTIFACT_STALE_SKIPPED", r.stdout)
                self.assertIn("has_slate=false", self._out(root))

    def test_stale_artifact_fails_closed_when_staged_slate_required(self):
        root = self._root()
        self._stage_gh_artifact(root, run_age_h=48.0)
        r = self._run(root, require="true")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("POSTSLATE_SLATE_CSV_MISSING", r.stderr)

    def test_max_artifact_age_hours_is_configurable_and_validated(self):
        root = self._root()
        self._stage_gh_artifact(root, run_age_h=48.0, art_age_h=48.0, recorded_age_h=48.0)
        r = self._run(root, max_age="72")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("has_slate=true", self._out(root))
        for bad in ("0", "337", "abc", "1.5", "-4", "99999"):
            with self.subTest(bad=bad):
                rb = self._run(self._root(), max_age=bad)
                self.assertNotEqual(rb.returncode, 0)
                self.assertIn("INVALID_MAX_ARTIFACT_AGE_HOURS", rb.stderr)

    # --- finding (a): raw board required ---------------------------------------------------
    def test_missing_raw_board_fails_closed_or_skips(self):
        root = self._root()
        rescored = f"{SLATES_REL}/PrizePicks_PRA_Rescored_2026-12-11_12_FINAL.csv"
        (root / rescored).write_text("Player,New_Status\nA,WATCH\n", encoding="utf-8")

        # manual rescored without a matching raw board -> fail closed even when staged slate not required
        r_manual = self._run(root, rescored=rescored, with_gh=False)
        self.assertNotEqual(r_manual.returncode, 0)
        self.assertIn("POSTSLATE_NO_MATCHING_RAW_BOARD", r_manual.stderr)

        # repo-staged rescored, no raw board, not required -> clean skip
        r_skip = self._run(root, with_gh=False)
        self.assertEqual(r_skip.returncode, 0, r_skip.stderr)
        self.assertIn("POSTSLATE_NO_MATCHING_RAW_BOARD", r_skip.stdout)
        self.assertIn("has_slate=false", self._out(root))
        self.assertIn("raw_board_csv=\n", self._out(root))

        # repo-staged rescored, no raw board, require_staged_slate=true -> fail closed
        r_req = self._run(root, require="true", with_gh=False)
        self.assertNotEqual(r_req.returncode, 0)
        self.assertIn("POSTSLATE_NO_MATCHING_RAW_BOARD", r_req.stderr)

    def test_staged_slate_with_matching_review_board_is_graded(self):
        root = self._root()
        (root / SLATES_REL / "PrizePicks_PRA_Rescored_2026-12-11_12_FINAL.csv").write_text("Player\nP0\n", encoding="utf-8")
        (root / SLATES_REL / "PrizePicks_PRA_Review_2026-12-11_12_FINAL.csv".replace("_FINAL", "")).write_text(_board_csv(["NBA"]), encoding="utf-8")
        r = self._run(root, with_gh=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self._out(root)
        self.assertIn("has_slate=true", out)
        self.assertIn(f"raw_board_csv={SLATES_REL}/PrizePicks_PRA_Review_2026-12-11_12.csv", out)

    def test_stage1_always_passes_raw_board_and_rejects_empty(self):
        stage1 = _dedent_block(next(b for b in _extract_run_blocks(self.raw) if "--fetch-espn-actuals" in b and "CMD=(" in b))
        self.assertIn('--raw-board "${RAW_BOARD_CSV}"', stage1)
        self.assertNotIn('if [ -n "${RAW_BOARD_CSV}" ]', stage1)
        self.assertIn("POSTSLATE_NO_MATCHING_RAW_BOARD", stage1)
        self.assertLess(stage1.index("POSTSLATE_NO_MATCHING_RAW_BOARD"), stage1.index("CMD=("))

    # --- finding (e): unsupported sport/market --------------------------------------------
    def test_nfl_nhl_only_board_is_skipped_or_fails_closed(self):
        root = self._root()
        self._stage_gh_artifact(root, leagues=("NHL", "NFL"))
        r = self._run(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("POSTSLATE_UNSUPPORTED_SPORT_MARKET_SKIPPED", r.stdout)
        self.assertIn("has_slate=false", self._out(root))

        r_req = self._run(root, require="true")
        self.assertNotEqual(r_req.returncode, 0)
        self.assertIn("POSTSLATE_UNSUPPORTED_SPORT_MARKET", r_req.stderr)

    def test_board_without_event_ids_or_non_pra_market_is_unsupported(self):
        for label, csv in (
            ("no_event_id", _board_csv(["NBA"], with_event_id=False)),
            ("non_pra", _board_csv(["NBA"], market="POINTS")),
        ):
            with self.subTest(case=label):
                root = self._root()
                rescored = f"{SLATES_REL}/PrizePicks_PRA_Rescored_2026-12-11_12_FINAL.csv"
                board = f"{SLATES_REL}/PrizePicks_PRA_Review_2026-12-11_12.csv"
                (root / rescored).write_text("Player\nA\n", encoding="utf-8")
                (root / board).write_text(csv, encoding="utf-8")
                r = self._run(root, with_gh=False)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("POSTSLATE_UNSUPPORTED_SPORT_MARKET_SKIPPED", r.stdout)
                self.assertIn("has_slate=false", self._out(root))
                # manual input on the same unsupported board fails closed
                rm = self._run(root, rescored=rescored, raw_board=board, with_gh=False)
                self.assertNotEqual(rm.returncode, 0)
                self.assertIn("POSTSLATE_UNSUPPORTED_SPORT_MARKET", rm.stderr)

    def test_mixed_board_with_one_supported_row_passes(self):
        root = self._root()
        self._stage_gh_artifact(root, leagues=("NHL", "NCAAB"))
        r = self._run(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("has_slate=true", self._out(root))

    # --- mixed-board filter (Codex P2 comment 4900803114) ------------------------------------
    def test_mixed_board_filters_unsupported_rows_and_records_accounting(self):
        root = self._root()
        rescored_rel = f"{SLATES_REL}/PrizePicks_PRA_Rescored_2026-12-11_12_FINAL.csv"
        board_rel = f"{SLATES_REL}/PrizePicks_PRA_Review_2026-12-11_12.csv"
        board_csv = (
            "Matchup,Player,League,Market,ESPN target event ID\n"
            "A@B,Keep NBA PRA,NBA,PRA,401001\n"
            "A@B,Drop NBA Points,NBA,POINTS,401001\n"
            "C@D,Drop NFL Rec,NFL,RECEPTIONS,501002\n"
        )
        rescored_csv = (
            "Matchup,Player,Market,New_Status\n"
            "A@B,Keep NBA PRA,PRA,WATCH\n"
            "A@B,Drop NBA Points,POINTS,WATCH\n"
            "C@D,Drop NFL Rec,RECEPTIONS,HOLD\n"
        )
        (root / board_rel).write_text(board_csv, encoding="utf-8")
        (root / rescored_rel).write_text(rescored_csv, encoding="utf-8")
        orig_board_sha, orig_res_sha = _sha(board_csv.encode()), _sha(rescored_csv.encode())

        r = self._run(root, with_gh=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = dict(line.split("=", 1) for line in self._out(root).splitlines() if "=" in line)
        self.assertEqual(out["has_slate"], "true")
        f_res, f_raw = Path(out["rescored_csv"]), Path(out["raw_board_csv"])
        filt_dir = (root / "runner_temp" / "postslate_filtered").resolve()
        self.assertEqual(f_res.resolve().parent, filt_dir)
        self.assertEqual(f_raw.resolve().parent, filt_dir)
        self.assertEqual(out["original_rescored_csv"], rescored_rel)
        self.assertEqual(out["original_raw_board_csv"], board_rel)

        fr = pd.read_csv(f_raw, dtype=str)
        fs = pd.read_csv(f_res, dtype=str)
        self.assertEqual(fr["Player"].tolist(), ["Keep NBA PRA"])
        self.assertEqual(fs["Player"].tolist(), ["Keep NBA PRA"])
        self.assertEqual(fr["ESPN target event ID"].tolist(), ["401001"])
        # originals never mutated
        self.assertEqual(_sha((root / board_rel).read_bytes()), orig_board_sha)
        self.assertEqual(_sha((root / rescored_rel).read_bytes()), orig_res_sha)

        acct = json.loads(Path(out["filter_accounting_json"]).read_text(encoding="utf-8"))
        self.assertEqual(acct["kept_supported_rows"], 1)
        self.assertEqual(acct["dropped_unsupported_rows"], 2)
        self.assertEqual(acct["dropped_breakdown"]["by_league_market"], {"NBA/POINTS": 1, "NFL/RECEPTIONS": 1})
        self.assertEqual(acct["dropped_breakdown"]["missing_event_id"], 0)
        self.assertEqual(acct["rescored_kept_rows"], 1)
        self.assertEqual(acct["rescored_dropped_rows"], 2)

        # Stage 2 records BOTH original digests, filtered digests and accounting in manifest + step summary
        stage2 = _dedent_block(next(b for b in _extract_run_blocks(self.raw) if "POSTSLATE_MANIFEST_WRITTEN" in b))
        od = root / "out"
        od.mkdir()
        (od / "rows.csv").write_text("Player,Settlement\nA,WIN\n", encoding="utf-8")
        (od / "summary.json").write_text(json.dumps({"can_execute": False}), encoding="utf-8")
        env = {
            **os.environ,
            "SOURCE_KIND": "repo_staged_slate",
            "PREGAME_ARTIFACT_ID": "",
            "RESCORED_CSV": out["rescored_csv"],
            "RAW_BOARD_CSV": out["raw_board_csv"],
            "ORIGINAL_RESCORED_CSV": out["original_rescored_csv"],
            "ORIGINAL_RAW_BOARD_CSV": out["original_raw_board_csv"],
            "FILTER_ACCOUNTING_JSON": out["filter_accounting_json"],
            "OUT_DIR": str(od),
            "OUT_ROWS": str(od / "rows.csv"),
            "OUT_SUMMARY": str(od / "summary.json"),
            "GITHUB_STEP_SUMMARY": str(root / "s2_summary.md"),
        }
        r2 = subprocess.run(["bash", "-c", stage2], cwd=str(root), env=env, capture_output=True, text=True)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        man = json.loads((od / "postslate_sha256_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(man["rescored_csv_sha256"], orig_res_sha)
        self.assertEqual(man["raw_board_csv_sha256"], orig_board_sha)
        self.assertEqual(man["filtered_rescored_csv_sha256"], _sha(f_res.read_bytes()))
        self.assertEqual(man["filtered_raw_board_csv_sha256"], _sha(f_raw.read_bytes()))
        self.assertNotEqual(man["filtered_raw_board_csv_sha256"], man["raw_board_csv_sha256"])
        self.assertEqual(man["filter_accounting"]["kept_supported_rows"], 1)
        self.assertEqual(man["filter_accounting"]["dropped_unsupported_rows"], 2)
        self.assertFalse(man["can_execute"])
        self.assertFalse(man["production_change"])
        summ = (root / "s2_summary.md").read_text(encoding="utf-8")
        self.assertIn("kept `1`, dropped `2`", summ)
        self.assertIn("NBA/POINTS", summ)
        self.assertIn("NFL/RECEPTIONS", summ)

    def test_filter_counts_missing_event_id_and_zero_kept_after_filter_skips(self):
        root = self._root()
        (root / SLATES_REL / "PrizePicks_PRA_Rescored_2026-12-11_12_FINAL.csv").write_text("Player\nP0\nP1\n", encoding="utf-8")
        (root / SLATES_REL / "PrizePicks_PRA_Review_2026-12-11_12.csv").write_text(
            "Player,League,Market,ESPN target event ID\nP0,NBA,PRA,\nP1,NHL,PRA,9\n", encoding="utf-8")
        r = self._run(root, with_gh=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("POSTSLATE_UNSUPPORTED_SPORT_MARKET_SKIPPED", r.stdout)
        self.assertIn("has_slate=false", self._out(root))
        rq = self._run(root, require="true", with_gh=False)
        self.assertNotEqual(rq.returncode, 0)
        self.assertIn("POSTSLATE_UNSUPPORTED_SPORT_MARKET", rq.stderr)
        # missing-event-id breakdown recorded when at least one row survives
        (root / SLATES_REL / "PrizePicks_PRA_Review_2026-12-11_12.csv").write_text(
            "Player,League,Market,ESPN target event ID\nP0,NBA,PRA,\nP1,CBB,PRA,9\n", encoding="utf-8")
        r2 = self._run(root, with_gh=False)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        acct_path = next(l.split("=", 1)[1] for l in self._out(root).splitlines() if l.startswith("filter_accounting_json="))
        acct = json.loads(Path(acct_path).read_text(encoding="utf-8"))
        self.assertEqual(acct["kept_supported_rows"], 1)
        self.assertEqual(acct["dropped_breakdown"], {"by_league_market": {"NBA/PRA": 1}, "missing_event_id": 1})

    # --- static contract ------------------------------------------------------------------
    def test_workflow_contract_static_checks(self):
        self.assertIn("max_artifact_age_hours:", self.raw)
        self.assertIn("MAX_ARTIFACT_AGE_HOURS: ${{ inputs.max_artifact_age_hours || '36' }}", self.raw)
        self.assertIn("actions: read", self.raw)
        self.assertIn("contents: read", self.raw)
        self.assertNotIn("secrets.", self.raw)
        self.assertNotIn("is_dir() or", self.raw)
        for wf in ("wow-v17-pregame-stage-rescore.yml", "wow-v17-postslate-daily-grade.yml"):
            text = _workflow_path(wf).read_text(encoding="utf-8")
            for blk in _extract_run_blocks(text):
                self.assertIsNone(re.search(r"\$\{\{\s*inputs\.", blk))
                proc = subprocess.run(["bash", "-n"], input=_dedent_block(blk), text=True, capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
            if yaml is not None:
                doc = yaml.safe_load(text)
                perms = doc.get("permissions", {})
                self.assertEqual(perms.get("contents"), "read")
                self.assertNotIn("write", set(perms.values()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
