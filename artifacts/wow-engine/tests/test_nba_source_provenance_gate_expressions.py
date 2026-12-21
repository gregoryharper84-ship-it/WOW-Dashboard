"""Exact source-gate counterexamples for #3200 / #1950 (fail-closed).

These tests pin the readiness expression only. They do not invent authentic
archives, flip production flags to True, or certify a candidate.
"""
from __future__ import annotations


def _ready(
    *,
    corpus_integrity_valid: bool = True,
    artifact_corpus_hash_bound: bool = True,
    source_payload_raw_bytes_persisted: bool = False,
    source_payload_hash_independently_recomputable: bool = False,
    event_start_timestamp_persisted: bool = True,
    event_start_independently_attested: bool = True,
    official_settlement_attestation_persisted: bool = True,
) -> bool:
    return bool(
        corpus_integrity_valid
        and artifact_corpus_hash_bound
        and source_payload_raw_bytes_persisted
        and source_payload_hash_independently_recomputable
        and event_start_timestamp_persisted
        and event_start_independently_attested
        and official_settlement_attestation_persisted
    )


def _provenance_hold(
    *,
    event_start_timestamp_persisted: bool = True,
    event_start_independently_attested: bool = True,
    official_settlement_attestation_persisted: bool = True,
    source_payload_raw_bytes_persisted: bool = False,
    source_payload_hash_independently_recomputable: bool = False,
) -> bool:
    return (
        not event_start_timestamp_persisted
        or not event_start_independently_attested
        or not official_settlement_attestation_persisted
        or not source_payload_raw_bytes_persisted
        or not source_payload_hash_independently_recomputable
    )


def test_recomputable_false_with_otherwise_complete_evidence_is_not_ready_and_holds():
    assert _ready(source_payload_hash_independently_recomputable=False) is False
    assert _provenance_hold(source_payload_hash_independently_recomputable=False) is True


def test_inconsistent_hash_true_raw_false_cannot_pass_readiness():
    """Counterexample: hash=True/raw=False must not clear pregame corpus readiness."""
    assert (
        _ready(
            source_payload_raw_bytes_persisted=False,
            source_payload_hash_independently_recomputable=True,
        )
        is False
    )
    assert (
        _provenance_hold(
            source_payload_raw_bytes_persisted=False,
            source_payload_hash_independently_recomputable=True,
        )
        is True
    )


def test_both_source_flags_true_can_clear_expression_only():
    """Synthetic both-true clears the expression; not a production certification claim."""
    assert (
        _ready(
            source_payload_raw_bytes_persisted=True,
            source_payload_hash_independently_recomputable=True,
        )
        is True
    )
    assert (
        _provenance_hold(
            source_payload_raw_bytes_persisted=True,
            source_payload_hash_independently_recomputable=True,
        )
        is False
    )
