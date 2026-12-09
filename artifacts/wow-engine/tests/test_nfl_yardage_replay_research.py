"""Research-only NFL yardage replay: fixtures, not operational evidence."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_nfl_yardage_replay_research as yardage  # noqa: E402


def test_original_artifacts_remain_bound_to_each_exact_route():
    rows = yardage.original_artifacts()
    assert set(rows) == {"PASSING_YARDS", "RUSHING_YARDS"}
    assert rows["PASSING_YARDS"]["artifact_checksum"] == (
        "b0178abe250d52bbdd6923056a524121d10b91ab744d7e60a351a7223eebdc2c")
    assert rows["RUSHING_YARDS"]["artifact_checksum"] == (
        "e6e93c84f6de079c01922ba3e0fddbadac355d959975f712855965aa7e6331fb")
    assert all(r["can_execute"] is False and r["probability_publishable"] is False for r in rows.values())


def test_missing_or_changed_original_source_fails_before_parse(tmp_path):
    read = yardage.verified_download(tmp_path, {"2024": {"sha256": "0" * 64, "rows": 1}})
    with pytest.raises(yardage.ResearchHold, match="ORIGINAL_SOURCE_MISSING"):
        read(2024)
    (tmp_path / "stats_player_week_2024.csv").write_text("fake,data\n1,2\n")
    with pytest.raises(yardage.ResearchHold, match="ORIGINAL_SOURCE_HASH_MISMATCH"):
        read(2024)
    with pytest.raises(yardage.ResearchHold, match="UNAPPROVED_SOURCE_SEASON"):
        read(2026)


def test_verified_bytes_only(tmp_path):
    data = b"fixture,value\n1,2\n"
    (tmp_path / "stats_player_week_2024.csv").write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    frame, actual, _ = yardage.verified_download(
        tmp_path, {"2024": {"sha256": digest, "rows": 1}})(2024)
    assert len(frame) == 1 and actual == digest
    with pytest.raises(yardage.ResearchHold, match="READBACK_MISMATCH"):
        yardage.verified_download(tmp_path, {"2024": {"sha256": digest, "rows": 2}})(2024)


def _cohort(season=2024):
    rows = []
    for week in range(1, 9):
        for i in range(40):
            more = i < 20
            raw = .75 if more else .25
            y = int(i % 20 < (16 if more else 4))
            rows.append({"season": season, "week": week, "game_id": f"{season}-{week}",
                         "player_id": str(i), "line": 224.5 if more else 200.5,
                         "raw": raw, "y": y})
    return pd.DataFrame(rows)


def test_fit_uses_2024_only_and_2025_is_evaluation_only():
    cal = _cohort()
    hold = _cohort(2025)
    fit = yardage.fit_policy(cal, ())
    assert fit["eligible"] and fit["buckets"][0]["n"] == 320
    assert fit["buckets"][0]["folds"] == 8
    scores = yardage.evaluate_holdout(hold, fit)
    assert scores["all"]["challenger"]["brier"] < scores["all"]["phase_a"]["brier"]
    assert scores["all"]["challenger"]["n"] == 320
    with pytest.raises(yardage.ResearchHold, match="CALIBRATION_SEASON_INVALID"):
        yardage.fit_policy(hold, ())
    with pytest.raises(yardage.ResearchHold, match="HOLDOUT_OR_FIT_INVALID"):
        yardage.evaluate_holdout(cal, fit)


def test_thin_bucket_cannot_be_made_eligible_by_other_bucket():
    fit = yardage.fit_policy(_cohort(), (210.5,))
    assert not fit["eligible"]
    assert [b["n"] for b in fit["buckets"]] == [160, 160]
    assert all(b["status"] == "INSUFFICIENT_CALIBRATION_SUPPORT" for b in fit["buckets"])
    with pytest.raises(yardage.ResearchHold, match="HOLDOUT_OR_FIT_INVALID"):
        yardage.evaluate_holdout(_cohort(2025), fit)


def test_wrong_artifact_identity_blocks_before_replay(monkeypatch):
    original = yardage.original_artifacts()["PASSING_YARDS"]
    monkeypatch.setattr(yardage.T, "_featured_rows", lambda *a, **kw: object())
    wrong = dict(original, training_dataset_hash="wrong")
    monkeypatch.setattr(yardage.T, "_artifact", lambda *a: (wrong, {}))
    with pytest.raises(yardage.ResearchHold, match="EXACT_MODEL_REFIT_MISMATCH"):
        yardage.replay_route("PASSING_YARDS", None, None, original)
