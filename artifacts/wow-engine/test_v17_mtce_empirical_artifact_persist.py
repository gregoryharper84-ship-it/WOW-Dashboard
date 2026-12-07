"""Regressions for inert MTCE empirical / Elo candidate persistence."""
from __future__ import annotations

from typing import Any

import pytest

from v17.mtce_empirical_artifact_persist import (
    EMPIRICAL_VERSION,
    EmpiricalPersistError,
    attach_persistence_to_training_receipt,
    persist_nba_elo_challenger_candidate,
    persist_nba_empirical_logistic_artifact,
)
from v17.universal_inhouse_trainer import (
    DEFAULT_SEED,
    RouteIdentity,
    TrainRequest,
    file_sha256,
    nba_team_event_empirical_corpus_path,
    run_training,
)

SHA = "a" * 40


class _FakeResult:
    def __init__(self, data: list[dict[str, Any]] | None = None):
        self.data = data or []


class _FakeQuery:
    def __init__(self, table: "_FakeDb", name: str):
        self._table = table
        self._name = name
        self._filters: dict[str, Any] = {}
        self._payload: dict[str, Any] | None = None
        self._op = "select"
        self._cols = "*"

    def select(self, cols: str = "*") -> "_FakeQuery":
        self._op = "select"
        self._cols = cols
        return self

    def insert(self, row: dict[str, Any]) -> "_FakeQuery":
        self._op = "insert"
        self._payload = dict(row)
        return self

    def eq(self, key: str, value: Any) -> "_FakeQuery":
        self._filters[key] = value
        return self

    def limit(self, _n: int) -> "_FakeQuery":
        return self

    def execute(self) -> _FakeResult:
        rows = self._table.rows.setdefault(self._name, [])
        if self._op == "select":
            matched = [
                row
                for row in rows
                if all(row.get(k) == v for k, v in self._filters.items())
            ]
            return _FakeResult(matched[:1])
        assert self._payload is not None
        stored = dict(self._payload)
        stored.setdefault("artifact_id", f"art-{len(rows)+1}")
        stored.setdefault("candidate_id", f"cand-{len(rows)+1}")
        rows.append(stored)
        self._table.writes.append((self._name, stored))
        return _FakeResult([stored])


class _FakeDb:
    def __init__(self) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {}
        self.writes: list[tuple[str, dict[str, Any]]] = []

    def table(self, name: str) -> _FakeQuery:
        return _FakeQuery(self, name)


def _empirical_receipt() -> dict[str, Any]:
    corpus = nba_team_event_empirical_corpus_path()
    return run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=DEFAULT_SEED,
            seasons=(2024, 2025, 2026),
            mode="EMPIRICAL_HISTORICAL",
            dataset_pin_sha256=file_sha256(corpus),
        )
    )


def test_empirical_persist_writes_inert_basketball_artifact_only():
    receipt = _empirical_receipt()
    assert receipt["status"] == "EMPIRICAL_CANDIDATE_TRAINED"
    db = _FakeDb()
    result = persist_nba_empirical_logistic_artifact(db, receipt)
    assert result["status"] == "EMPIRICAL_ARTIFACT_REGISTERED"
    assert result["model_artifact_version"] == EMPIRICAL_VERSION
    assert result["calibrator_persisted"] is False
    assert result["certification_mutated"] is False
    assert result["promoted"] is False
    assert result["active"] is False
    assert result["can_execute"] is False
    assert len(db.writes) == 1
    table, row = db.writes[0]
    assert table == "wow_basketball_team_event_model_artifacts"
    assert row["promoted"] is False
    assert row["active"] is False
    assert row["model_artifact_version"] == EMPIRICAL_VERSION
    assert row["artifact_checksum"] == receipt["artifact"]["artifact_sha256"]
    assert "wow_basketball_team_event_calibrators" not in {name for name, _ in db.writes}
    assert "wow_basketball_team_event_certification" not in {name for name, _ in db.writes}


def test_empirical_persist_is_idempotent_on_identical_checksum():
    receipt = _empirical_receipt()
    db = _FakeDb()
    first = persist_nba_empirical_logistic_artifact(db, receipt)
    second = persist_nba_empirical_logistic_artifact(db, receipt)
    assert first["status"] == "EMPIRICAL_ARTIFACT_REGISTERED"
    assert second["status"] == "ALREADY_REGISTERED_IDENTICAL"
    assert len(db.writes) == 1


def test_empirical_persist_rejects_publication_or_execute_claims():
    receipt = _empirical_receipt()
    receipt["can_execute"] = True
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_empirical_logistic_artifact(_FakeDb(), receipt)
    assert exc.value.code == "EMPIRICAL_PERSIST_CAN_EXECUTE_FORBIDDEN"


def test_run_training_skips_persist_without_db_and_persists_with_db():
    import json
    from hashlib import sha256

    corpus = nba_team_event_empirical_corpus_path()
    request = TrainRequest(
        route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
        source_head_sha=SHA,
        seed=DEFAULT_SEED,
        seasons=(2024, 2025, 2026),
        mode="EMPIRICAL_HISTORICAL",
        dataset_pin_sha256=file_sha256(corpus),
    )
    offline = run_training(request)
    assert offline["status"] == "EMPIRICAL_CANDIDATE_TRAINED"
    assert offline["persistence"]["status"] == "SKIPPED_NO_DB"
    body = {k: v for k, v in offline.items() if k != "receipt_sha256"}
    expected = sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()
    assert offline["receipt_sha256"] == expected

    db = _FakeDb()
    online = run_training(request, db=db)
    assert online["status"] == "EMPIRICAL_CANDIDATE_TRAINED"
    assert online["persistence"]["status"] == "EMPIRICAL_ARTIFACT_REGISTERED"
    assert online["persistence"]["calibrator_persisted"] is False
    assert online["can_execute"] is False


def test_elo_challenger_persist_registers_inert_d1_candidate():
    receipt = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=DEFAULT_SEED,
            mode="ELO_CHALLENGER",
        )
    )
    assert receipt["status"] == "ELO_CHALLENGER_TRAINED"
    db = _FakeDb()
    result = persist_nba_elo_challenger_candidate(db, receipt)
    assert result["status"] == "CANDIDATE_REGISTERED"
    assert result["can_execute"] is False
    table, row = db.writes[0]
    assert table == "wow_d1_candidate_artifacts"
    assert row["lifecycle_state"] == "CANDIDATE"
    assert row["promoted"] is False
    assert row["active"] is False
    assert row["model_artifact_version"] == "NBA_TEAM_EVENT_ELO_CHALLENGER_FIXED_WINDOW_V1"


def test_attach_persistence_holds_on_collision_without_mutating_certification():
    receipt = _empirical_receipt()
    db = _FakeDb()
    persist_nba_empirical_logistic_artifact(db, receipt)
    # Corrupt checksum on stored row to force collision.
    db.rows["wow_basketball_team_event_model_artifacts"][0]["artifact_checksum"] = "0" * 64
    attached = attach_persistence_to_training_receipt(receipt, db=db)
    assert attached["persistence"]["status"] == "HOLD"
    assert attached["persistence"]["code"] == "EMPIRICAL_PERSIST_VERSION_COLLISION"
    assert attached["persistence"]["certification_mutated"] is False
    assert attached["can_execute"] is False


def _minimal_empirical_receipt(**overrides: Any) -> dict[str, Any]:
    receipt = {
        "status": "EMPIRICAL_CANDIDATE_TRAINED",
        "can_execute": False,
        "probability_publishable": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "prospective_certification_eligible": False,
        "artifact": {
            "model_family": "NBA_TEAM_EVENT_LOGISTIC_V1",
            "model_artifact_version": EMPIRICAL_VERSION,
            "feature_schema_version": "NBA_TEAM_EVENT_FEATURES_V1",
            "artifact_payload": {
                "model_family": "NBA_TEAM_EVENT_LOGISTIC_V1",
                "feature_schema_version": "NBA_TEAM_EVENT_FEATURES_V1",
                "train_start_date": "2024-10-22",
                "train_end_date": "2025-12-31",
            },
            "artifact_sha256": "a" * 64,
            "metrics": {"train_n": 10, "test_n": 5, "raw_brier": 0.2, "log_loss": 0.5, "accuracy": 0.6},
        },
        "evidence": {
            "train_start_date": "2024-10-22",
            "train_end_date": "2025-12-31",
            "train_n": 10,
            "holdout_n": 5,
        },
    }
    receipt.update(overrides)
    return receipt


def _minimal_elo_receipt(**overrides: Any) -> dict[str, Any]:
    receipt = {
        "status": "ELO_CHALLENGER_TRAINED",
        "can_execute": False,
        "probability_publishable": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "prospective_certification_eligible": False,
        "source_head_sha": SHA,
        "artifact": {
            "model_family": "NBA_TEAM_EVENT_ELO_CHALLENGER_V1",
            "model_artifact_version": "NBA_TEAM_EVENT_ELO_CHALLENGER_FIXED_WINDOW_V1",
            "feature_schema_version": "NBA_TEAM_EVENT_ELO_FEATURES_V1",
            "dataset_hash": "b" * 64,
            "artifact_sha256": "c" * 64,
            "research_screen_pass": True,
            "metrics": {"train_n": 100, "test_n": 20},
        },
        "evidence": {
            "dataset_hash": "b" * 64,
            "code_hash": "d" * 64,
            "train_n": 100,
            "holdout_n": 20,
        },
    }
    receipt.update(overrides)
    return receipt


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda r: r.__setitem__("probability_publishable", True), "EMPIRICAL_PERSIST_PUBLICATION_FORBIDDEN"),
        (lambda r: r.__setitem__("automatic_certification", True), "EMPIRICAL_PERSIST_AUTO_GOVERNANCE_FORBIDDEN"),
        (lambda r: r.__setitem__("prospective_certification_eligible", True), "EMPIRICAL_PERSIST_PROSPECTIVE_SELF_GRANT_FORBIDDEN"),
        (lambda r: r.__setitem__("status", "HOLD"), "EMPIRICAL_PERSIST_STATUS_INVALID"),
        (lambda r: r.__setitem__("artifact", None), "EMPIRICAL_PERSIST_RECEIPT_INCOMPLETE"),
        (
            lambda r: r["artifact"].__setitem__("model_artifact_version", "OTHER_V1"),
            "EMPIRICAL_PERSIST_VERSION_MISMATCH",
        ),
        (lambda r: r["artifact"].__setitem__("artifact_payload", {}), "EMPIRICAL_PERSIST_PAYLOAD_MISSING"),
        (lambda r: r["artifact"].__setitem__("artifact_sha256", "deadbeef"), "EMPIRICAL_PERSIST_CHECKSUM_INVALID"),
        (
            lambda r: (
                r["evidence"].__setitem__("train_start_date", None),
                r["artifact"]["artifact_payload"].__setitem__("train_start_date", None),
            ),
            "EMPIRICAL_PERSIST_TRAIN_WINDOW_MISSING",
        ),
        (
            lambda r: (
                r["artifact"].__setitem__("model_family", ""),
                r["artifact"]["artifact_payload"].__setitem__("model_family", ""),
            ),
            "EMPIRICAL_PERSIST_IDENTITY_INCOMPLETE",
        ),
        (
            lambda r: (
                r["artifact"]["metrics"].__setitem__("train_n", 0),
                r["evidence"].__setitem__("train_n", 0),
            ),
            "EMPIRICAL_PERSIST_ROW_COUNTS_INVALID",
        ),
    ],
)
def test_empirical_persist_fail_closed_guards(mutate, code):
    receipt = _minimal_empirical_receipt()
    mutate(receipt)
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_empirical_logistic_artifact(_FakeDb(), receipt)
    assert exc.value.code == code


def test_empirical_persist_rejects_existing_promoted_row():
    receipt = _minimal_empirical_receipt()
    db = _FakeDb()
    db.rows["wow_basketball_team_event_model_artifacts"] = [
        {
            "artifact_id": "existing",
            "sport": "NBA",
            "model_artifact_version": EMPIRICAL_VERSION,
            "artifact_checksum": "a" * 64,
            "promoted": True,
            "active": False,
        }
    ]
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_empirical_logistic_artifact(db, receipt)
    assert exc.value.code == "EMPIRICAL_PERSIST_EXISTING_NOT_INERT"


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda r: r.__setitem__("status", "HOLD"), "ELO_PERSIST_STATUS_INVALID"),
        (lambda r: r.__setitem__("evidence", "bad"), "ELO_PERSIST_RECEIPT_INCOMPLETE"),
        (
            lambda r: (
                r["evidence"].__setitem__("dataset_hash", ""),
                r["artifact"].__setitem__("dataset_hash", "short"),
            ),
            "ELO_PERSIST_DATASET_HASH_REQUIRED",
        ),
        (
            lambda r: (
                r["evidence"].__setitem__("code_hash", ""),
                r.__setitem__("source_head_sha", ""),
            ),
            "ELO_PERSIST_CODE_SHA_REQUIRED",
        ),
    ],
)
def test_elo_persist_fail_closed_guards(mutate, code):
    receipt = _minimal_elo_receipt()
    mutate(receipt)
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_elo_challenger_candidate(_FakeDb(), receipt)
    assert exc.value.code == code


def test_elo_persist_wraps_d1_registry_errors(monkeypatch):
    from v17.d1_candidate_registry import D1RegistryError
    import v17.d1_candidate_registry as d1

    receipt = _minimal_elo_receipt()

    def _boom(_db, _candidate):
        raise D1RegistryError("D1_CANDIDATE_IDENTITY_INVALID", "boom")

    monkeypatch.setattr(d1, "persist_candidate", _boom)
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_elo_challenger_candidate(_FakeDb(), receipt)
    assert exc.value.code == "D1_CANDIDATE_IDENTITY_INVALID"


def test_attach_persistence_skips_non_empirical_status_and_wires_elo():
    skipped = attach_persistence_to_training_receipt(
        {"status": "RESEARCH_CANDIDATE_TRAINED", "can_execute": False},
        db=_FakeDb(),
    )
    assert skipped["persistence"]["status"] == "SKIPPED_STATUS"
    assert skipped["persistence"]["training_status"] == "RESEARCH_CANDIDATE_TRAINED"

    elo = attach_persistence_to_training_receipt(_minimal_elo_receipt(), db=_FakeDb())
    assert elo["persistence"]["status"] == "CANDIDATE_REGISTERED"
    assert elo["persistence"]["calibrator_persisted"] is False
    assert elo["can_execute"] is False
