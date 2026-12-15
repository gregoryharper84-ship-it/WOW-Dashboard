"""Re-fitting unchanged data must not register another candidate (#1252).

Production on 2026-12-15: 1,299 of 1,868 candidates repeated an earlier fit,
because the version embeds the training commit. Fits of the same data also flip
between two checksums (likely host floating point); that noise never exceeded 4.4e-07, while
genuine refits differed by whole units.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from v17 import d1_bulk_candidate_registry as bulk
from v17 import first_six_open_data_maintenance as maintenance
from v17.d1_candidate_dedupe import newest_equivalent_candidate, register_candidate_row
from v17.team_state_runner_rescue import CaptureClient

TABLE = "wow_d1_candidate_artifacts"
ENGINE = Path(__file__).resolve().parents[1]


class _Query:
    def __init__(self, db, name):
        self._db, self._name = db, name
        self._filters, self._order, self._limit, self._write = [], None, None, None

    def select(self, *_a):
        return self

    def eq(self, key, value):
        self._filters.append((key, value))
        return self

    def order(self, key, desc=False):
        self._order = (key, desc)
        return self

    def limit(self, value):
        self._limit = value
        return self

    def upsert(self, rows, *, on_conflict, ignore_duplicates=False):
        assert ignore_duplicates is True
        self._write = (rows if isinstance(rows, list) else [rows], on_conflict)
        return self

    def insert(self, row):
        self._write = ([row], None)
        return self

    def execute(self):
        rows = self._db.rows.setdefault(self._name, [])
        if self._write is not None:
            new, key = self._write
            for row in new:
                if key == "model_artifact_version" and any(r[key] == row[key] for r in rows):
                    continue
                self._db.clock += 1
                rows.append({**copy.deepcopy(row), "candidate_id": f"id-{self._db.clock}",
                             "created_at": f"2026-12-15T00:00:{self._db.clock:02d}Z"})
            return SimpleNamespace(data=rows[-len(new):])
        out = [r for r in rows if all(r.get(k) == v for k, v in self._filters)]
        if self._order:
            out = sorted(out, key=lambda r: r[self._order[0]], reverse=self._order[1])
        return SimpleNamespace(data=out[: self._limit] if self._limit else out)


class _Db:
    def __init__(self):
        self.rows, self.clock = {}, 0

    def table(self, name):
        return _Query(self, name)

    def versions(self):
        return [r["model_artifact_version"] for r in self.rows.get(TABLE, [])]


def _row(sha="aaaaaaaaaaaa", **overrides):
    return {
        "sport": "MLB", "league": "MLB", "market_family": "OUTRIGHT_WINNER",
        "model_family": "MLB_DYNAMIC_TEAM_STATE_LOGIT_V2",
        "model_artifact_version": f"MLB_V2_1ff1ae0a_{sha}",
        "feature_schema_version": "MLB_DYNAMIC_TEAM_STATE_FEATURES_V2",
        "source_policy_id": "TEAM_STATE_DYNAMIC_PRIOR_ONLY_V1",
        "training_dataset_hash": "1" * 64, "training_code_sha": sha, "artifact_checksum": "c" * 64,
        "artifact_payload": {"coefficients": [0.25, -0.5], "intercept": 0.1, "feature_names": ["a", "b"], "n": 6.0},
        "calibrator_payload": {"method": "IDENTITY_RAW_PROBABILITY_V1", "bins": []},
        "validation_metrics": {"calibrated_brier": 0.2505754191974846, "test_n": 1928, "research_screen_pass": False},
        "training_rows": 5784, "calibration_rows": 1928, "test_rows": 1928,
        "research_screen_pass": False, "source_review_status": "REQUIRED", "lifecycle_state": "CANDIDATE",
        "promoted": False, "active": False, "automatic_certification": False,
        "automatic_promotion": False, "probability_publishable": False, "can_execute": False,
        **overrides,
    }


def _with(path, value, sha="bbbbbbbbbbbb"):
    row = _row(sha)
    target = row
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return row


def test_same_fit_under_a_new_commit_is_not_registered_again():
    db = _Db()
    first = register_candidate_row(db, _row("aaaaaaaaaaaa"))
    second = register_candidate_row(db, _row("bbbbbbbbbbbb"))

    assert db.versions() == ["MLB_V2_1ff1ae0a_aaaaaaaaaaaa"]
    assert first == second == "MLB_V2_1ff1ae0a_aaaaaaaaaaaa"


def test_rounding_noise_is_the_same_fit_even_though_the_checksum_differs():
    db = _Db()
    register_candidate_row(db, _row())
    noisy = _with(("artifact_payload", "coefficients"), [0.25 + 4.4e-07, -0.5])
    noisy["artifact_checksum"] = "d" * 64

    assert register_candidate_row(db, noisy) == "MLB_V2_1ff1ae0a_aaaaaaaaaaaa"
    assert len(db.versions()) == 1


def test_json_round_trip_types_do_not_look_like_a_change():
    db = _Db()
    register_candidate_row(db, _row())
    row = _with(("artifact_payload", "n"), 6)
    row["artifact_payload"]["feature_names"] = ("a", "b")

    register_candidate_row(db, row)
    assert len(db.versions()) == 1


@pytest.mark.parametrize("path,value", [
    (("training_dataset_hash",), "2" * 64),
    (("feature_schema_version",), "OTHER"),
    (("source_policy_id",), "OTHER"),
    (("source_review_status",), "CC_BY_4_0_PROVENANCE_READY"),
    (("research_screen_pass",), True),
    (("training_rows",), 5785),
    (("calibration_rows",), 1929),
    (("test_rows",), 1929),
    (("artifact_payload", "coefficients"), [0.25001, -0.5]),
    (("artifact_payload", "coefficients"), [0.25, -0.5, 0.0]),
    (("artifact_payload", "feature_names"), ["b", "a"]),
    (("artifact_payload", "extra"), 1),
    (("calibrator_payload", "method"), "PLATT"),
    (("validation_metrics", "test_n"), 1929),
    (("validation_metrics", "research_screen_pass"), 0),
    (("validation_metrics", "calibrated_brier"), float("nan")),
    (("validation_metrics", "calibrated_brier"), None),
])
def test_any_real_difference_registers_a_new_candidate(path, value):
    db = _Db()
    register_candidate_row(db, _row())
    register_candidate_row(db, _with(path, value))

    assert len(db.versions()) == 2


@pytest.mark.parametrize("lane", ["sport", "league", "market_family", "model_family"])
def test_another_lane_is_never_a_duplicate(lane):
    db = _Db()
    register_candidate_row(db, _row())
    register_candidate_row(db, _with((lane,), "OTHER"))

    assert len(db.versions()) == 2


def test_returning_to_an_older_fit_registers_so_the_newest_row_is_the_current_fit():
    db = _Db()
    register_candidate_row(db, _row("aaaaaaaaaaaa"))
    register_candidate_row(db, _with(("artifact_payload", "intercept"), 0.9, sha="bbbbbbbbbbbb"))
    register_candidate_row(db, _row("cccccccccccc"))

    assert [v[-12:] for v in db.versions()] == ["aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc"]


def test_registration_outcome_is_logged_because_a_quiet_table_no_longer_means_no_training(caplog):
    db = _Db()
    with caplog.at_level("WARNING"):  # production does not emit INFO
        register_candidate_row(db, _row("aaaaaaaaaaaa"))
        register_candidate_row(db, _row("bbbbbbbbbbbb"))

    lines = [r.getMessage() for r in caplog.records if "WOW_D1_CANDIDATE_REGISTRATION" in r.getMessage()]
    assert "status=CANDIDATE_REGISTERED" in lines[0]
    assert "status=ALREADY_REGISTERED_EQUIVALENT" in lines[1]
    assert "training_code_sha=bbbbbbbbbbbb" in lines[1]


# --- write paths ----------------------------------------------------------

def test_runner_capture_stays_write_only_and_the_backend_decides():
    client = CaptureClient()
    register_candidate_row(client, _row())
    assert [b["table"] for b in client.batches] == [TABLE]

    db = _Db()
    payload = {k: client.batches[0][k] for k in ("table", "rows", "on_conflict", "ignore_duplicates")}
    first = maintenance._persist_team_state_batch(db, copy.deepcopy(payload))
    payload["rows"][0]["model_artifact_version"] = "MLB_V2_1ff1ae0a_bbbbbbbbbbbb"
    second = maintenance._persist_team_state_batch(db, payload)

    # The runner asserts status and row_count; both contracts are unchanged.
    assert first["status"] == second["status"] == "PERSISTED"
    assert first["row_count"] == second["row_count"] == 1
    assert (first["already_registered_n"], second["already_registered_n"]) == (0, 1)
    assert len(db.versions()) == 1


def test_bulk_package_returns_the_existing_candidate(monkeypatch):
    db = _Db()
    package = {"can_execute": False, "probability_publishable": False, "games": [], "feature_rows": []}
    first = bulk.persist_candidate_package_bulk(db, {**package, "candidate": _row("aaaaaaaaaaaa")})
    second = bulk.persist_candidate_package_bulk(db, {**package, "candidate": _row("bbbbbbbbbbbb")})

    assert first["candidate"]["status"] == "CANDIDATE_REGISTERED"
    assert second["candidate"] == {
        "status": "ALREADY_REGISTERED_EQUIVALENT",
        "candidate_id": "id-1",
        "model_artifact_version": "MLB_V2_1ff1ae0a_aaaaaaaaaaaa",
        "lifecycle_state": "CANDIDATE",
    }
    assert len(db.versions()) == 1


def test_bulk_package_governance_still_runs_before_the_duplicate_check():
    db = _Db()
    package = {"can_execute": False, "probability_publishable": False, "games": [], "feature_rows": []}
    bulk.persist_candidate_package_bulk(db, {**package, "candidate": _row()})

    with pytest.raises(bulk.D1RegistryError) as error:
        bulk.persist_candidate_package_bulk(db, {**package, "candidate": _row("bbbbbbbbbbbb", promoted=True)})
    assert error.value.code == "D1_CANDIDATE_GOVERNANCE_FLAGS_INVALID"


def test_no_trainer_writes_candidates_around_the_shared_helper():
    direct = re.compile(r'table\(\s*"wow_d1_candidate_artifacts"\s*\)\s*\.\s*(upsert|insert)\(')
    offenders = [
        path.name for path in (ENGINE / "v17").glob("*.py")
        if path.name != "d1_candidate_dedupe.py" and not path.name.startswith("test_")
        and direct.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_empty_registry_has_no_equivalent():
    assert newest_equivalent_candidate(_Db(), _row()) is None
