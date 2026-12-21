"""One-time evidence for #1391 / #3214. DO NOT MERGE: it downloads about 36 MB of public files.

Does the registered NCAAB candidate reproduce from its recorded inputs, on the Python version production uses?
It runs the unmodified adapter and fitter from `main`. It reads no database, uses no outcome from the #3214 blind
test and cannot register, certify, publish or execute anything.

The public season files were re-released after the model was fitted, so their digests differ from the ones on the
stored rows. The recorded digests are put back below. That does not show the old files were byte-identical. The
dataset hash covers every feature, outcome and start time, so a changed value would still break it (last test).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from hashlib import md5
import platform
import sys
import warnings

import numpy
import pytest
import sklearn

from v17 import binary_candidate_lifecycle as binary
from v17 import ncaab_sportsdataverse_candidate as ncaab

# From wow_d1_training_rows, latest row per event with created_at <= 2026-11-25T16:30:24.176312Z:
# file -> (recorded source_sha256, rows, md5 of the comma-joined "event_id|source_manifest_sha256" in event order).
STORED = {
    "2022": ("1b498227c26a40e2793c906fd293c070081d9d8a9308d0247cda537388d268b7", 4637, "b022ab3702041456d5abee9a929da309"),
    "2023": ("eaf4772791f86eb8bc3b9df30e5260d5d6deec319928eca7daada86b68e7383a", 5740, "49d2d2d573c61015f7dd10a77c12c08a"),
    "2024": ("817917bf2424ad91021ce4b09a98244b5fdb6dae821c9d385607cfda70aca0ae", 5834, "ed52b8e266003b9f92a8ff25f062f8cf"),
    "2025": ("790b3fa4387870a13f6f9bbb9841a43ca94a4d96c2a33dc50708f54b428d7172", 5938, "394c0f1198f9770c53079d32920d8a6b"),
    "2026": ("14fe7c7b1617c1ba2fc8fe555cc0123403fc229e2afc8bf537fe36615ae6ff7e", 5993, "79d2168728b9fd28a691f4ff01fe26c4"),
}
# From wow_d1_candidate_artifacts, NCAAB_RESULT_FORM_LOGIT_V1_c5e99b10dbb4b676_b465c930454f.
DATASET_HASH = "c5e99b10dbb4b676670feb3af943fa4666349fb396ec5ef344f966ec04239033"
ARTIFACT_CHECKSUM = "c86e11cf76f07deca94b6e3fe539071487d052b2e4587f2a9ce9547805b07801"
TEST_BRIER = 0.19414882129646888


def _say(text):
    warnings.warn(f"NCAAB_FROZEN_REPLAY {text}", stacklevel=2)  # shown in the CI log even when the test passes


@pytest.fixture(scope="module")
def replay():
    games, sources = ncaab.fetch_games(seasons=tuple(int(year) for year in STORED))
    season = {}
    for game in games:
        year = game["source_url"][-8:-4]
        season[f"NCAAB:{game['game_id']}"] = year
        game["source_sha256"] = STORED[year][0]
    rows, _ = ncaab.build_training_rows(games)
    _say(f"python={platform.python_version()} numpy={numpy.__version__} sklearn={sklearn.__version__} rows={len(rows)}")
    return rows, season


def test_production_python_version():
    assert sys.version_info[:2] == (3, 11)


def test_every_stored_row_manifest_is_rebuilt(replay):
    rows, season = replay
    parts = defaultdict(list)
    for row in rows:
        parts[season[row.event_id]].append(f"{row.event_id}|{row.source_manifest_sha256}")
    got = {year: (len(items), md5(",".join(sorted(items)).encode()).hexdigest()) for year, items in parts.items()}
    _say(f"manifests={got}")
    assert got == {year: stored[1:] for year, stored in STORED.items()}


def test_dataset_hash_is_the_registered_one(replay):
    got = binary._dataset_hash(replay[0], tuple(ncaab.FEATURE_NAMES), ncaab.MODEL_FAMILY)
    _say(f"dataset_hash={got}")
    assert got == DATASET_HASH


def test_refitted_model_is_the_registered_one(replay):
    fitted = binary.train_binary_candidate(
        replay[0], model_family=ncaab.MODEL_FAMILY, feature_names=ncaab.FEATURE_NAMES, min_rows=500)
    checksum = ncaab._json_hash(dict(fitted.artifact_payload))
    _say(f"artifact_checksum={checksum} test_brier={fitted.metrics.raw_brier!r} "
         f"calibrator={fitted.calibrator_payload['method']}")
    assert fitted.dataset_hash == DATASET_HASH
    assert fitted.metrics.raw_brier == pytest.approx(TEST_BRIER, abs=1e-12)
    assert checksum == ARTIFACT_CHECKSUM


def test_one_changed_value_breaks_the_hash(replay):
    rows = list(replay[0])
    name = ncaab.FEATURE_NAMES[0]
    for changed in (
        replace(rows[100], features={**rows[100].features, name: rows[100].features[name] + 1e-12}),
        replace(rows[100], positive_outcome=not rows[100].positive_outcome),
    ):
        altered = [*rows[:100], changed, *rows[101:]]
        assert binary._dataset_hash(altered, tuple(ncaab.FEATURE_NAMES), ncaab.MODEL_FAMILY) != DATASET_HASH
