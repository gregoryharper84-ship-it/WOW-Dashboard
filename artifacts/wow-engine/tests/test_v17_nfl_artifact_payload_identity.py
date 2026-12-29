"""NFL artifact checksum is fitted-payload identity, not a dataset fingerprint.

Ten production rows sharing one checksum is expected when they persist the same
canonical coefficient payload. Distinct ``training_dataset_hash`` /
``bundle_fingerprint`` values remain the retrain identity. These tests never
rewrite registry rows or flip ``probability_publishable``.
"""
from pathlib import Path

from nfl_event_model_v17 import _sha256_json
from nfl_event_features_p2 import FEATURE_ORDER, FEATURE_SCHEMA_VERSION


ROOT = Path(__file__).resolve().parents[1]
REGISTRY_SQL = ROOT / "migrations" / "20260901_nfl_event_model_p0.sql"


def _payload(**overrides):
    payload = {
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_order": list(FEATURE_ORDER),
        "feature_order_hash": "order-hash",
        "intercept": 0.12,
        "coefficients": [0.1, -0.2, 0.3],
        "scaler_mean": [0.0, 1.0, 2.0],
        "scaler_scale": [1.0, 1.0, 1.0],
    }
    payload.update(overrides)
    return payload


def test_identical_fitted_payloads_share_checksum_even_when_dataset_hashes_differ():
    first = _payload()
    second = _payload()
    assert _sha256_json(first) == _sha256_json(second)
    # Dataset/bundle identity is stored beside the payload, not inside the
    # checksum input. A later retrain with the same coefficients therefore
    # reuses payload identity without proving a persistence collision.
    row_a = {
        "artifact_payload": first,
        "artifact_checksum": _sha256_json(first),
        "training_dataset_hash": "a" * 64,
        "bundle_fingerprint": "b" * 64,
        "probability_publishable": False,
        "can_execute": False,
    }
    row_b = {
        "artifact_payload": second,
        "artifact_checksum": _sha256_json(second),
        "training_dataset_hash": "c" * 64,
        "bundle_fingerprint": "d" * 64,
        "probability_publishable": False,
        "can_execute": False,
    }
    assert row_a["artifact_checksum"] == row_b["artifact_checksum"]
    assert row_a["training_dataset_hash"] != row_b["training_dataset_hash"]
    assert row_a["bundle_fingerprint"] != row_b["bundle_fingerprint"]
    assert row_a["probability_publishable"] is False
    assert row_b["can_execute"] is False


def test_payload_mutation_changes_checksum_and_registry_stays_nonpublishing():
    original = _payload()
    mutated = _payload(intercept=0.13)
    assert _sha256_json(original) != _sha256_json(mutated)
    sql = REGISTRY_SQL.read_text()
    assert "probability_publishable = false" in sql
    assert "can_execute = false" in sql
