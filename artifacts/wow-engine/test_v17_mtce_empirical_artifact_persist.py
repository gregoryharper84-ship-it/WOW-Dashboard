"""Regressions for inert MTCE empirical / Elo candidate persistence."""
from __future__ import annotations

import copy
import json
from hashlib import sha256
from typing import Any

import pytest

from v17.mtce_empirical_artifact_persist import (
    EMPIRICAL_VERSION,
    ELO_VERSION,
    EmpiricalPersistError,
    attach_persistence_to_training_receipt,
    persist_nba_elo_challenger_candidate,
    persist_nba_empirical_logistic_artifact,
    verify_training_receipt_integrity,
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


def _digest(body: MappingLike) -> str:
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(encoded.encode()).hexdigest()


ARTIFACT_CHECKSUM_FIELDS = (
    "sport", "model_family", "model_artifact_version", "feature_schema_version",
    "feature_names", "intercept", "coefficients", "means", "scales",
)


def _artifact_checksum(payload: MappingLike) -> str:
    body = {field: payload[field] for field in ARTIFACT_CHECKSUM_FIELDS}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(encoded).hexdigest()


def _reseal_artifact_checksum(receipt: dict[str, Any]) -> None:
    payload = receipt["artifact"]["artifact_payload"]
    checksum = _artifact_checksum(payload)
    payload["artifact_checksum"] = checksum
    receipt["artifact"]["artifact_sha256"] = checksum


MappingLike = dict[str, Any]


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
        self._limit: int | None = None

    def select(self, cols: str = "*") -> "_FakeQuery":
        self._op = "select"
        return self

    def insert(self, row: dict[str, Any]) -> "_FakeQuery":
        self._op = "insert"
        self._payload = copy.deepcopy(row)
        return self

    def eq(self, key: str, value: Any) -> "_FakeQuery":
        self._filters[key] = value
        return self

    def limit(self, n: int) -> "_FakeQuery":
        self._limit = n
        return self

    def execute(self) -> _FakeResult:
        rows = self._table.rows.setdefault(self._name, [])
        if self._op == "select":
            matched = [
                row
                for row in rows
                if all(row.get(k) == v for k, v in self._filters.items())
            ]
            if (
                self._table.tamper_readback
                and self._name == "wow_basketball_team_event_model_artifacts"
                and self._table.writes
                and matched
            ):
                matched[0]["artifact_payload"]["coefficients"][0] = 0.987654
            if self._limit is not None:
                matched = matched[: self._limit]
            return _FakeResult(matched)
        assert self._payload is not None
        if self._table.suppress_artifact_id:
            stored = copy.deepcopy(self._payload)
        else:
            stored = copy.deepcopy(self._payload)
            stored.setdefault("artifact_id", f"art-{len(rows)+1}")
            stored.setdefault("candidate_id", f"cand-{len(rows)+1}")
        rows.append(stored)
        self._table.writes.append((self._name, copy.deepcopy(stored)))
        return _FakeResult([copy.deepcopy(stored)])


class _FakeDb:
    def __init__(
        self,
        *,
        suppress_artifact_id: bool = False,
        tamper_readback: bool = False,
    ) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {}
        self.writes: list[tuple[str, dict[str, Any]]] = []
        self.suppress_artifact_id = suppress_artifact_id
        self.tamper_readback = tamper_readback

    def table(self, name: str) -> _FakeQuery:
        return _FakeQuery(self, name)


def _seal(receipt: dict[str, Any]) -> dict[str, Any]:
    body = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
    receipt["receipt_sha256"] = _digest(body)
    return receipt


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


def _minimal_empirical_receipt(**overrides: Any) -> dict[str, Any]:
    receipt = {
        "status": "EMPIRICAL_CANDIDATE_TRAINED",
        "route_key": "NBA.TEAM_EVENT.WINNER",
        "can_execute": False,
        "probability_publishable": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "prospective_certification_eligible": False,
        "artifact": {
            "model_family": "NBA_TEAM_EVENT_LOGISTIC_V1",
            "model_artifact_version": EMPIRICAL_VERSION,
            "feature_schema_version": "NBA_TEAM_EVENT_FEATURES_V1",
            "dataset_hash": "b" * 64,
            "code_hash": "c" * 64,
            "artifact_payload": {
                "sport": "NBA",
                "model_family": "NBA_TEAM_EVENT_LOGISTIC_V1",
                "model_artifact_version": EMPIRICAL_VERSION,
                "feature_schema_version": "NBA_TEAM_EVENT_FEATURES_V1",
                "feature_names": ["a"],
                "intercept": 0.1,
                "coefficients": [0.2],
                "means": [0.0],
                "scales": [1.0],
                "training_row_count": 10,
                "holdout_row_count": 5,
                "train_start_date": "2024-10-22",
                "train_end_date": "2025-12-31",
                "holdout_brier": 0.2,
                "holdout_log_loss": 0.5,
                "holdout_accuracy": 0.6,
                "artifact_checksum": "a" * 64,
            },
            "artifact_sha256": "a" * 64,
            "metrics": {"train_n": 10, "test_n": 5, "raw_brier": 0.2, "log_loss": 0.5, "accuracy": 0.6},
        },
        "evidence": {
            "dataset_hash": "b" * 64,
            "code_hash": "c" * 64,
            "train_start_date": "2024-10-22",
            "train_end_date": "2025-12-31",
            "train_n": 10,
            "holdout_n": 5,
        },
    }
    _reseal_artifact_checksum(receipt)
    receipt.update(overrides)
    return _seal(receipt)


def _minimal_elo_receipt(**overrides: Any) -> dict[str, Any]:
    receipt = {
        "status": "ELO_CHALLENGER_TRAINED",
        "route_key": "NBA.TEAM_EVENT.WINNER",
        "can_execute": False,
        "probability_publishable": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "prospective_certification_eligible": False,
        "source_head_sha": SHA,
        "artifact": {
            "model_family": "NBA_TEAM_EVENT_ELO_CHALLENGER_V1",
            "model_artifact_version": ELO_VERSION,
            "feature_schema_version": "NBA_TEAM_EVENT_ELO_FEATURES_V1",
            "dataset_hash": "b" * 64,
            "code_hash": "d" * 64,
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
    return _seal(receipt)


def test_empirical_persist_writes_inert_basketball_artifact_with_provenance_binders():
    receipt = _empirical_receipt()
    assert receipt["status"] == "EMPIRICAL_CANDIDATE_TRAINED"
    db = _FakeDb()
    result = persist_nba_empirical_logistic_artifact(db, receipt)
    assert result["status"] == "EMPIRICAL_ARTIFACT_REGISTERED"
    assert result["model_artifact_version"] == EMPIRICAL_VERSION
    assert result["training_dataset_hash"] == receipt["evidence"]["dataset_hash"]
    assert result["training_code_sha"] == receipt["evidence"]["code_hash"]
    assert result["calibrator_persisted"] is False
    assert result["corpus_manifest_bound"] is False
    assert result["certification_mutated"] is False
    assert result["artifact_id"]
    table, row = db.writes[0]
    assert table == "wow_basketball_team_event_model_artifacts"
    assert row["promoted"] is False and row["active"] is False
    assert row["artifact_payload"]["training_dataset_hash"] == receipt["evidence"]["dataset_hash"]
    assert row["artifact_payload"]["training_code_sha"] == receipt["evidence"]["code_hash"]
    assert row["artifact_checksum"] == receipt["artifact"]["artifact_sha256"]
    assert "wow_basketball_team_event_calibrators" not in {name for name, _ in db.writes}


def test_empirical_persist_is_idempotent_on_identical_checksum_and_provenance():
    receipt = _empirical_receipt()
    db = _FakeDb()
    first = persist_nba_empirical_logistic_artifact(db, receipt)
    second = persist_nba_empirical_logistic_artifact(db, receipt)
    assert first["status"] == "EMPIRICAL_ARTIFACT_REGISTERED"
    assert second["status"] == "ALREADY_REGISTERED_IDENTICAL"
    assert len(db.writes) == 1


def test_empirical_persist_rejects_existing_payload_coefficient_tamper():
    receipt = _minimal_empirical_receipt()
    db = _FakeDb()
    persist_nba_empirical_logistic_artifact(db, receipt)
    db.rows["wow_basketball_team_event_model_artifacts"][0]["artifact_payload"]["coefficients"][0] = 0.987654
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_empirical_logistic_artifact(db, receipt)
    assert exc.value.code == "EMPIRICAL_PERSIST_EXISTING_ARTIFACT_CHECKSUM_MISMATCH"


def test_empirical_persist_rejects_readback_payload_coefficient_tamper():
    receipt = _minimal_empirical_receipt()
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_empirical_logistic_artifact(_FakeDb(tamper_readback=True), receipt)
    assert exc.value.code == "EMPIRICAL_PERSIST_READBACK_ARTIFACT_CHECKSUM_MISMATCH"


def test_empirical_persist_rejects_publication_or_execute_claims():
    receipt = _minimal_empirical_receipt()
    receipt["can_execute"] = True
    receipt = _seal(receipt)
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_empirical_logistic_artifact(_FakeDb(), receipt)
    assert exc.value.code == "EMPIRICAL_PERSIST_CAN_EXECUTE_FORBIDDEN"


def test_empirical_persist_rejects_null_artifact_id_insert_response():
    receipt = _minimal_empirical_receipt()
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_empirical_logistic_artifact(_FakeDb(suppress_artifact_id=True), receipt)
    assert exc.value.code == "EMPIRICAL_PERSIST_ARTIFACT_ID_MISSING"


def test_empirical_persist_rejects_provenance_collision_on_same_version():
    receipt = _minimal_empirical_receipt()
    db = _FakeDb()
    persist_nba_empirical_logistic_artifact(db, receipt)
    db.rows["wow_basketball_team_event_model_artifacts"][0]["artifact_payload"][
        "training_dataset_hash"
    ] = "e" * 64
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_empirical_logistic_artifact(db, receipt)
    assert exc.value.code == "EMPIRICAL_PERSIST_PROVENANCE_COLLISION"


def test_empirical_persist_rejects_ambiguous_concurrent_versions():
    receipt = _minimal_empirical_receipt()
    db = _FakeDb()
    row = {
        "artifact_id": "one",
        "sport": "NBA",
        "model_artifact_version": EMPIRICAL_VERSION,
        "artifact_checksum": "a" * 64,
        "artifact_payload": {
            "training_dataset_hash": "b" * 64,
            "training_code_sha": "c" * 64,
            "artifact_checksum": "a" * 64,
        },
        "promoted": False,
        "active": False,
    }
    db.rows["wow_basketball_team_event_model_artifacts"] = [dict(row), {**row, "artifact_id": "two"}]
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_empirical_logistic_artifact(db, receipt)
    assert exc.value.code == "EMPIRICAL_PERSIST_VERSION_AMBIGUOUS"


def test_run_training_skips_persist_without_db_and_persists_with_db():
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
    assert offline["receipt_sha256"] == _digest(body)

    db = _FakeDb()
    online = run_training(request, db=db)
    assert online["persistence"]["status"] == "EMPIRICAL_ARTIFACT_REGISTERED"
    assert online["persistence"]["source_receipt_verified"] is True
    assert online["persistence"]["training_dataset_hash"]
    assert online["persistence"]["calibrator_persisted"] is False
    assert online["can_execute"] is False


def test_elo_challenger_persist_registers_inert_d1_candidate_with_true_code_digest():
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
    assert result["training_code_sha"] == receipt["evidence"]["code_hash"]
    assert result["training_code_sha"] != SHA
    assert result["candidate_id"]
    table, row = db.writes[0]
    assert table == "wow_d1_candidate_artifacts"
    assert row["research_screen_pass"] is True
    assert row["training_code_sha"] == receipt["evidence"]["code_hash"]


def test_elo_persist_rejects_missing_research_screen_pass():
    receipt = _minimal_elo_receipt()
    del receipt["artifact"]["research_screen_pass"]
    receipt = _seal(receipt)
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_elo_challenger_candidate(_FakeDb(), receipt)
    assert exc.value.code == "ELO_PERSIST_RESEARCH_SCREEN_REQUIRED"


def test_attach_persistence_holds_on_collision_without_mutating_certification():
    receipt = _empirical_receipt()
    db = _FakeDb()
    persist_nba_empirical_logistic_artifact(db, receipt)
    db.rows["wow_basketball_team_event_model_artifacts"][0]["artifact_checksum"] = "0" * 64
    attached = attach_persistence_to_training_receipt(receipt, db=db)
    assert attached["persistence"]["status"] == "HOLD"
    assert attached["persistence"]["code"] == "EMPIRICAL_PERSIST_VERSION_COLLISION"
    assert attached["persistence"]["certification_mutated"] is False


def test_verify_training_receipt_rejects_tampered_digest():
    receipt = _minimal_empirical_receipt()
    receipt["receipt_sha256"] = "0" * 64
    with pytest.raises(EmpiricalPersistError) as exc:
        verify_training_receipt_integrity(receipt)
    assert exc.value.code == "EMPIRICAL_PERSIST_RECEIPT_DIGEST_MISMATCH"


def test_empirical_persist_rejects_tampered_receipt_before_any_write():
    receipt = _minimal_empirical_receipt()
    receipt["artifact"]["artifact_payload"]["coefficients"][0] = 0.987654
    receipt = _seal(receipt)
    db = _FakeDb()
    with pytest.raises(EmpiricalPersistError) as exc:
        persist_nba_empirical_logistic_artifact(db, receipt)
    assert exc.value.code == "EMPIRICAL_PERSIST_ARTIFACT_CHECKSUM_MISMATCH"
    assert db.writes == []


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
                r["evidence"].__setitem__("dataset_hash", ""),
                r["artifact"].__setitem__("dataset_hash", ""),
            ),
            "EMPIRICAL_PERSIST_DATASET_HASH_REQUIRED",
        ),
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
                _reseal_artifact_checksum(r),
            ),
            "EMPIRICAL_PERSIST_ARTIFACT_IDENTITY_INCOMPLETE",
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
    receipt = _seal(receipt)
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
            "artifact_payload": {
                "training_dataset_hash": "b" * 64,
                "training_code_sha": "c" * 64,
            },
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
        (lambda r: r.__setitem__("status", "HOLD"), "EMPIRICAL_PERSIST_STATUS_INVALID"),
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
                r["artifact"].__setitem__("code_hash", ""),
            ),
            "ELO_PERSIST_CODE_SHA_REQUIRED",
        ),
    ],
)
def test_elo_persist_fail_closed_guards(mutate, code):
    receipt = _minimal_elo_receipt()
    mutate(receipt)
    receipt = _seal(receipt)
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
        _seal({"status": "RESEARCH_CANDIDATE_TRAINED", "can_execute": False}),
        db=_FakeDb(),
    )
    assert skipped["persistence"]["status"] == "SKIPPED_STATUS"

    elo = attach_persistence_to_training_receipt(_minimal_elo_receipt(), db=_FakeDb())
    assert elo["persistence"]["status"] == "CANDIDATE_REGISTERED"
    assert elo["persistence"]["source_receipt_verified"] is True
    assert elo["can_execute"] is False
