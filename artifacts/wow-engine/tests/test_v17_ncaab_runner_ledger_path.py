"""NCAAB ledger reads must respect the runner's write-capture client.

NCAAB team-state training is runner-only. The runner uses ``CaptureClient``,
which refuses every database read, so a ledger lookup on that path blocks the
whole NCAAB scope. These tests drive the real runner entry point.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import random
from types import SimpleNamespace

import pytest

from v17 import team_state_challenger_training as training
from v17 import team_state_runner_rescue as rescue
from v17 import team_state_scoped_maintenance as scoped
from v17.binary_candidate_lifecycle import BinaryTrainingRow, _dataset_hash
from v17.ncaab_training_row_identity import (
    DYNAMIC_FAMILY,
    DYNAMIC_SCHEMA,
    NCAABTrainingRowIdentityError,
    canonicalize_fit_rows_to_persisted_ledger,
)


def _events() -> list[dict]:
    """Deterministic synthetic season, large enough to fit (test data only)."""
    rng = random.Random(7)
    teams = [f"T{index}" for index in range(24)]
    strength = {team: rng.gauss(0, 8) for team in teams}
    start = datetime(2025, 11, 5, tzinfo=timezone.utc)
    events: list[dict] = []
    for day in range(110):
        order = teams[:]
        rng.shuffle(order)
        for home, away in zip(order[::2], order[1::2]):
            margin = strength[home] - strength[away] + 3 + rng.gauss(0, 10)
            home_score, away_score = round(70 + margin / 2), round(70 - margin / 2)
            home_score += home_score == away_score
            events.append({
                "event_id": f"NCAAB:{len(events) + 1}",
                "event_start_time": (start + timedelta(days=day, hours=rng.randint(0, 5))).isoformat(),
                "season": 2026, "home_team": home, "away_team": away,
                "home_score": float(home_score), "away_score": float(away_score),
                "source_manifest": {"source": "SYNTHETIC_TEST_FIXTURE", "sha256": "a" * 64},
            })
    return events


def test_runner_capture_client_still_produces_an_ncaab_candidate(monkeypatch):
    monkeypatch.setattr(scoped, "_ncaab_events", _events)
    package = rescue.prepare_source_heavy_scope(scope="NCAAB", training_code_sha="1" * 40)

    assert package["result"]["candidate_rows_blocked"] == 0, package["result"]["rows"]
    assert package["result"]["candidate_rows_updated"] == 1
    assert {batch["table"] for batch in package["batches"]} == {
        "wow_d1_training_rows", "wow_d1_candidate_artifacts",
    }
    assert package["can_execute"] is False


def test_runner_candidate_hash_matches_the_rows_it_hands_to_persistence(monkeypatch):
    monkeypatch.setattr(scoped, "_ncaab_events", _events)
    package = rescue.prepare_source_heavy_scope(scope="NCAAB", training_code_sha="1" * 40)
    captured = [row for batch in package["batches"] if batch["table"] == "wow_d1_training_rows" for row in batch["rows"]]
    artifact = next(
        row for batch in package["batches"] if batch["table"] == "wow_d1_candidate_artifacts" for row in batch["rows"]
    )
    rebuilt = [
        BinaryTrainingRow(
            row["official_event_id"], row["event_start_time"], row["feature_as_of"],
            row["outcome_json"]["home_win"], row["features"], row["source_manifest_sha256"],
        )
        for row in captured
    ]
    names = tuple(artifact["artifact_payload"]["feature_names"])
    assert _dataset_hash(rebuilt, names, DYNAMIC_FAMILY) == artifact["training_dataset_hash"]


class _TieQuery:
    """PostgREST-like paging: rows tied on every ORDER BY key have no stable order."""

    def __init__(self, db):
        self.db = db
        self.keys: list[str] = []
        self.bounds = (0, 999)

    def select(self, *_a):
        return self

    def eq(self, *_a):
        return self

    def order(self, key, **_k):
        self.keys.append(key)
        return self

    def range(self, start, end):
        self.bounds = (start, end)
        return self

    def execute(self):
        self.db.calls += 1
        rows = list(self.db.rows)
        random.Random(self.db.calls).shuffle(rows)
        rows.sort(key=lambda row: tuple(str(row[key]) for key in self.keys))
        return SimpleNamespace(data=rows[self.bounds[0]:self.bounds[1] + 1])


class _TieDB:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def table(self, name):
        assert name == "wow_d1_training_rows"
        return _TieQuery(self)


def test_ledger_scan_neither_drops_nor_repeats_rows_that_share_created_at():
    rows = [
        {"training_row_id": f"{index:05d}", "created_at": "2026-09-17T21:51:24+00:00",
         "official_event_id": f"NCAAB:{index}"}
        for index in range(2500)
    ]
    scanned = training._existing_family_rows(
        _TieDB(rows), sport="NCAAB", schema=DYNAMIC_SCHEMA, model_family=DYNAMIC_FAMILY,
    )
    assert sorted(row["official_event_id"] for row in scanned) == sorted(row["official_event_id"] for row in rows)


@pytest.mark.parametrize("row_count,meta_count", [(2, 1), (1, 2)])
def test_unpaired_rows_and_metadata_fail_closed_before_a_fit(row_count, meta_count):
    row = BinaryTrainingRow(
        "NCAAB:1", "2026-01-02T00:00:00+00:00", "2026-01-01T23:59:59+00:00", True, {"home_x": 1.0}, "a" * 64,
    )
    with pytest.raises(NCAABTrainingRowIdentityError) as caught:
        canonicalize_fit_rows_to_persisted_ledger(
            [], [row] * row_count, [{"source_manifest": {}}] * meta_count,
            sport="NCAAB", league="NCAAB", schema=DYNAMIC_SCHEMA, model_family=DYNAMIC_FAMILY,
        )
    assert caught.value.code == "NCAAB_TRAINING_ROW_INPUT_ALIGNMENT_INVALID"
