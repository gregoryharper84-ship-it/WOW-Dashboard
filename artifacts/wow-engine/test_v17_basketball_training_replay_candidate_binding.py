from __future__ import annotations


import basketball_training_replay as training
from v17 import nba_candidate_binding_producer as producer
from v17 import nba_team_event_certification_replay as replay
from v17.mtce_native_certification_bridge import extract_candidate_binding


def _candidate_binding() -> dict[str, object]:
    return {
        "model_artifact_id": "22222222-2222-4222-8222-222222222222",
        "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1",
        "artifact_checksum": "a" * 64,
        "calibrator_id": "33333333-3333-4333-8333-333333333333",
        "calibrator_version": "NBA_EMPIRICAL_PLATT_V1",
        "calibrator_digest": "b" * 64,
        "feature_schema_version": "NBA_TEAM_EVENT_V1",
        "dataset_hash": "c" * 64,
        "code_hash": "d" * 64,
        "ordered_corpus_manifest_sha256": "e" * 64,
    }


def _binding_receipt(identity: dict[str, object], **overrides: object) -> dict[str, object]:
    """The shape ``build_candidate_binding_payload`` returns for a bound model.

    ``candidate`` is nested for the certification runner; ``binding`` is the flat
    form of the same identity that the replay takes.
    """
    return {
        "status": "BINDING_COMPLETE",
        "bindings_complete": True,
        "candidate": {
            "artifact": {
                "artifact_id": identity["model_artifact_id"],
                **identity,
            },
            "evidence": {"model_artifact_version": identity["model_artifact_version"]},
        },
        "binding": dict(identity),
        "blockers": [],
        "can_execute": False,
        **overrides,
    }


def test_binding_receipt_fixture_matches_the_runner_contract():
    binding = _candidate_binding()
    receipt = _binding_receipt(binding)
    assert extract_candidate_binding(receipt["candidate"]) == binding
    assert replay.candidate_binding_complete(receipt["binding"])
    assert not replay.candidate_binding_complete(receipt["candidate"])


def _patch_training(monkeypatch, *, sport: str = "NBA") -> None:
    monkeypatch.setattr(
        training,
        "verify_training_provenance",
        lambda _client, _sport: {"provenance_complete": True},
    )
    monkeypatch.setattr(
        training,
        "verify_training_freshness",
        lambda _client, _sport: {"freshness_status": "FRESH"},
    )
    monkeypatch.setattr(
        training,
        "persist_feature_replay",
        lambda _client, _sport: {"status": "FEATURE_REPLAY_PERSISTED"},
    )
    monkeypatch.setattr(
        training,
        "fit_and_persist",
        lambda requested_sport, **_kwargs: {
            "sport": requested_sport,
            "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1",
        },
    )
    monkeypatch.setattr(
        training,
        "_persist_candidate_binding",
        lambda _client, _fit: {"status": "BINDING_PERSISTED", "persisted": True},
    )


def _successful_replay(candidate: dict[str, object]) -> dict[str, object]:
    return {
        "status": "PASS",
        "candidate_scoped_replay": True,
        "replay_scope": "CANDIDATE_BOUND",
        "model_artifact_id": candidate["model_artifact_id"],
        "model_artifact_version": candidate["model_artifact_version"],
        "artifact_checksum": candidate["artifact_checksum"],
        "calibrator_id": candidate["calibrator_id"],
        "calibrator_version": candidate["calibrator_version"],
        "calibrator_digest": candidate["calibrator_digest"],
        "feature_schema_version": candidate["feature_schema_version"],
        "training_dataset_hash": candidate["dataset_hash"],
        "training_code_sha": candidate["code_hash"],
        "ordered_corpus_manifest_sha256": candidate["ordered_corpus_manifest_sha256"],
        "can_execute": False,
    }


def test_training_replay_passes_exact_persisted_candidate_to_certification_replay(monkeypatch):
    _patch_training(monkeypatch)
    candidate = _candidate_binding()
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        producer,
        "build_candidate_binding_payload",
        lambda _client, _version: _binding_receipt(candidate),
    )

    def run_replay(_client, *, candidate_binding):
        captured["candidate_binding"] = dict(candidate_binding)
        return _successful_replay(candidate_binding)

    monkeypatch.setattr(replay, "run_nba_team_event_certification_replay", run_replay)

    result = training.run_training_replay("NBA", client=object())
    replay_receipt = result["candidate_certification_replay"]

    assert captured["candidate_binding"] == candidate
    assert replay_receipt["status"] == "PASS"
    assert replay_receipt["candidate_scoped_replay"] is True
    assert replay_receipt["replay_scope"] == "CANDIDATE_BOUND"
    assert replay_receipt["incumbent_registry_consulted"] is False
    assert replay_receipt["candidate_binding_identity"]["model_artifact_id"] == candidate["model_artifact_id"]
    assert replay_receipt["can_execute"] is False


def test_candidate_binding_requires_receipt_level_execution_guard(monkeypatch):
    _patch_training(monkeypatch)
    candidate = _candidate_binding()
    replay_calls: list[str] = []

    def forbidden_replay(*_args, **_kwargs):
        replay_calls.append("called")
        raise AssertionError("replay must not run without an explicit receipt-level false")

    monkeypatch.setattr(replay, "run_nba_team_event_certification_replay", forbidden_replay)

    for receipt_guard in (None, True):
        receipt = _binding_receipt(candidate, can_execute=receipt_guard)
        if receipt_guard is None:
            del receipt["can_execute"]
        monkeypatch.setattr(
            producer,
            "build_candidate_binding_payload",
            lambda _client, _version, value=receipt: value,
        )

        result = training.run_training_replay("NBA", client=object())
        replay_receipt = result["candidate_certification_replay"]

        assert replay_receipt["status"] == "HOLD"
        assert replay_receipt["code"] == "CANDIDATE_BINDING_EXECUTION_FLAG_INVALID"
        assert replay_receipt["can_execute"] is False

    assert replay_calls == []


def test_receipt_without_a_complete_flat_binding_holds_before_replay(monkeypatch):
    _patch_training(monkeypatch)
    candidate = _candidate_binding()

    def forbidden_replay(*_args, **_kwargs):
        raise AssertionError("replay must not run without the flat identity")

    monkeypatch.setattr(replay, "run_nba_team_event_certification_replay", forbidden_replay)

    for broken in (None, {}, {**candidate, "calibrator_id": ""}, {**candidate, "code_hash": "x"}):
        monkeypatch.setattr(
            producer,
            "build_candidate_binding_payload",
            lambda _client, _version, value=broken: _binding_receipt(candidate, binding=value),
        )
        replay_receipt = training.run_training_replay("NBA", client=object())[
            "candidate_certification_replay"
        ]
        assert replay_receipt["status"] == "HOLD"
        assert replay_receipt["candidate_binding_complete"] is False
        assert replay_receipt["blockers"] == ["CANDIDATE_BINDING_INCOMPLETE"]
        assert replay_receipt["can_execute"] is False


def test_incomplete_candidate_binding_holds_without_incumbent_fallback(monkeypatch):
    _patch_training(monkeypatch)
    monkeypatch.setattr(
        producer,
        "build_candidate_binding_payload",
        lambda _client, _version: {
            "bindings_complete": False,
            "candidate": None,
            "blockers": ["CANDIDATE_BINDING_INCOMPLETE"],
            "can_execute": False,
        },
    )

    def forbidden_replay(*_args, **_kwargs):
        raise AssertionError("candidate replay must not run without a complete binding")

    monkeypatch.setattr(replay, "run_nba_team_event_certification_replay", forbidden_replay)

    result = training.run_training_replay("NBA", client=object())
    replay_receipt = result["candidate_certification_replay"]

    assert replay_receipt["status"] == "HOLD"
    assert replay_receipt["code"] == "CANDIDATE_BINDING_INCOMPLETE"
    assert replay_receipt["candidate_scoped_replay"] is True
    assert replay_receipt["replay_scope"] == "CANDIDATE_BOUND"
    assert replay_receipt["incumbent_registry_consulted"] is False
    assert replay_receipt["can_execute"] is False


def test_candidate_replay_identity_mismatch_is_a_typed_hold(monkeypatch):
    _patch_training(monkeypatch)
    candidate = _candidate_binding()
    monkeypatch.setattr(
        producer,
        "build_candidate_binding_payload",
        lambda _client, _version: _binding_receipt(candidate),
    )

    def wrong_candidate_replay(_client, *, candidate_binding):
        result = _successful_replay(candidate_binding)
        result["model_artifact_id"] = "99999999-9999-4999-8999-999999999999"
        return result

    monkeypatch.setattr(replay, "run_nba_team_event_certification_replay", wrong_candidate_replay)

    result = training.run_training_replay("NBA", client=object())
    replay_receipt = result["candidate_certification_replay"]

    assert replay_receipt["status"] == "HOLD"
    assert replay_receipt["code"] == "CANDIDATE_BOUND_REPLAY_IDENTITY_MISMATCH"
    assert "model_artifact_id" in replay_receipt["identity_mismatch_fields"]
    assert replay_receipt["can_execute"] is False


def test_candidate_replay_is_not_invoked_for_wnba(monkeypatch):
    _patch_training(monkeypatch)
    monkeypatch.setattr(
        training,
        "fit_and_persist",
        lambda requested_sport, **_kwargs: {
            "sport": requested_sport,
            "model_artifact_version": "WNBA_TEAM_EVENT_LOGISTIC_V1",
        },
    )

    def forbidden_builder(*_args, **_kwargs):
        raise AssertionError("WNBA must not use the NBA candidate binding producer")

    monkeypatch.setattr(producer, "build_candidate_binding_payload", forbidden_builder)

    result = training.run_training_replay("WNBA", client=object())
    replay_receipt = result["candidate_certification_replay"]

    assert replay_receipt["status"] == "NOT_APPLICABLE"
    assert replay_receipt["candidate_scoped_replay"] is False
    assert replay_receipt["can_execute"] is False


def test_candidate_scoped_replay_does_not_read_incumbent_registry(monkeypatch):
    candidate = _candidate_binding()
    registry_reads: list[str] = []

    def read_one(_db, table, _fields, *, filters, order_by=None):
        if table == replay.CERTIFICATION_TABLE:
            registry_reads.append(table)
            raise AssertionError("candidate-scoped replay must not read incumbent registry")
        assert table == replay.ARTIFACT_TABLE
        assert filters["artifact_id"] == candidate["model_artifact_id"]
        assert filters["model_artifact_version"] == candidate["model_artifact_version"]
        assert filters["artifact_checksum"] == candidate["artifact_checksum"]
        assert filters["feature_schema_version"] == candidate["feature_schema_version"]
        return None

    monkeypatch.setattr(replay, "_read_one", read_one)
    result = replay.run_nba_team_event_certification_replay(
        object(),
        candidate_binding=candidate,
    )

    assert registry_reads == []
    assert result["candidate_scoped_replay"] is True
    assert result["replay_scope"] == "CANDIDATE_BOUND"
    assert result["can_execute"] is False
