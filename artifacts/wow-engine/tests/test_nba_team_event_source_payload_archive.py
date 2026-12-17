"""Prospective NBA source-payload archive capture (#1950 / #3200).

These tests prove fail-closed flag computation and authentic byte+hash proof.
They do not invent historical receipts or claim certification.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from v17.nba_team_event_source_payload_archive import (
    HASH_SCOPE,
    INVENTORY_ABSENT,
    PREIMAGE_ROW_KEY,
    NbaSourcePayloadArchiveError,
    attach_preimage_to_normalized_row,
    build_archive_insert_row,
    canonical_source_row_preimage_utf8,
    evaluate_corpus_source_payload_provenance,
    persist_source_payload_archives,
    source_payload_sha256_from_raw_row,
    strip_transient_archive_fields,
    verify_archive_against_training_row,
)


def _raw_row(**overrides):
    row = {
        "game_id": "401585601",
        "home_id": "1",
        "away_id": "2",
        "home_score": 110,
        "away_score": 108,
        "game_date": "2024-10-22",
        "_wow_source_observed_at": "2024-10-23T04:00:00+00:00",
    }
    row.update(overrides)
    return row


def _training_row(raw=None, **overrides):
    raw = raw or _raw_row()
    digest = source_payload_sha256_from_raw_row(raw)
    row = {
        "game_id": "espn-401585601",
        "source_provider": "SPORTSDATAVERSE_ESPN",
        "source_endpoint": "https://example.test/nba_schedule_2025.csv",
        "source_retrieved_at": "2024-10-23T04:00:00+00:00",
        "source_payload_sha256": digest,
    }
    row.update(overrides)
    return row


def test_preimage_excludes_observed_at_and_matches_hydration_hash():
    raw = _raw_row()
    preimage = canonical_source_row_preimage_utf8(raw)
    assert "_wow_source_observed_at" not in preimage
    assert json.loads(preimage)["game_id"] == "401585601"
    assert source_payload_sha256_from_raw_row(raw) == hashlib.sha256(
        preimage.encode("utf-8")
    ).hexdigest()


def test_attach_and_strip_transient_preimage():
    raw = _raw_row()
    normalized = _training_row(raw)
    attached = attach_preimage_to_normalized_row(normalized, raw)
    assert PREIMAGE_ROW_KEY in attached
    stripped = strip_transient_archive_fields(attached)
    assert PREIMAGE_ROW_KEY not in stripped
    assert stripped["source_payload_sha256"] == attached["source_payload_sha256"]


def test_attach_rejects_hash_mismatch():
    raw = _raw_row()
    normalized = _training_row(raw, source_payload_sha256="a" * 64)
    with pytest.raises(NbaSourcePayloadArchiveError) as exc:
        attach_preimage_to_normalized_row(normalized, raw)
    assert exc.value.code == "SOURCE_PAYLOAD_HASH_MISMATCH"


def test_evaluate_empty_archives_keeps_both_flags_false():
    rows = [_training_row()]
    summary = evaluate_corpus_source_payload_provenance(rows, [])
    assert summary["source_payload_raw_bytes_persisted"] is False
    assert summary["source_payload_hash_independently_recomputable"] is False
    assert summary["source_payload_archive_rows_matched"] == 0
    assert summary["can_execute"] is False


def test_evaluate_partial_coverage_keeps_both_flags_false():
    raw_a = _raw_row(game_id="1")
    raw_b = _raw_row(game_id="2")
    row_a = _training_row(raw_a, game_id="espn-1")
    row_b = _training_row(raw_b, game_id="espn-2")
    archive_a = build_archive_insert_row(
        attach_preimage_to_normalized_row(row_a, raw_a)
    )
    summary = evaluate_corpus_source_payload_provenance(
        [row_a, row_b], [archive_a]
    )
    assert summary["source_payload_raw_bytes_persisted"] is False
    assert summary["source_payload_hash_independently_recomputable"] is False
    assert summary["source_payload_archive_rows_matched"] == 1


def test_evaluate_full_authentic_coverage_sets_both_flags_true():
    """Synthetic complete archives clear flags only; not a certification claim."""
    raw_a = _raw_row(game_id="1")
    raw_b = _raw_row(game_id="2", home_score=99)
    row_a = _training_row(raw_a, game_id="espn-1")
    row_b = _training_row(raw_b, game_id="espn-2")
    archives = [
        build_archive_insert_row(attach_preimage_to_normalized_row(row_a, raw_a)),
        build_archive_insert_row(attach_preimage_to_normalized_row(row_b, raw_b)),
    ]
    summary = evaluate_corpus_source_payload_provenance([row_a, row_b], archives)
    assert summary["source_payload_raw_bytes_persisted"] is True
    assert summary["source_payload_hash_independently_recomputable"] is True
    assert summary["source_payload_archive_rows_matched"] == 2
    assert summary["can_execute"] is False


def test_tampered_preimage_fails_verification():
    raw = _raw_row()
    row = _training_row(raw)
    archive = build_archive_insert_row(attach_preimage_to_normalized_row(row, raw))
    archive["payload_preimage_utf8"] = archive["payload_preimage_utf8"] + " "
    assert verify_archive_against_training_row(row, archive) is False
    summary = evaluate_corpus_source_payload_provenance([row], [archive])
    assert summary["source_payload_raw_bytes_persisted"] is False
    assert summary["source_payload_hash_independently_recomputable"] is False


def test_odd_duplicate_archives_fail_closed_and_do_not_readmit():
    """Three identical archives must not re-admit the ambiguous key."""
    raw = _raw_row()
    row = _training_row(raw)
    archive = build_archive_insert_row(attach_preimage_to_normalized_row(row, raw))
    summary = evaluate_corpus_source_payload_provenance(
        [row], [archive, archive, archive]
    )
    assert summary["source_payload_archive_rows_loaded"] == 0
    assert summary["source_payload_archive_rows_matched"] == 0
    assert summary["source_payload_raw_bytes_persisted"] is False
    assert summary["source_payload_hash_independently_recomputable"] is False
    assert summary["can_execute"] is False


def test_malformed_declared_bytes_returns_false_not_raise():
    raw = _raw_row()
    row = _training_row(raw)
    archive = build_archive_insert_row(attach_preimage_to_normalized_row(row, raw))
    archive["payload_preimage_bytes"] = "not-an-int"
    assert verify_archive_against_training_row(row, archive) is False
    archive["payload_preimage_bytes"] = {"nested": True}
    assert verify_archive_against_training_row(row, archive) is False


def test_persist_skips_when_archive_table_absent():
    class _MissingTable:
        def table(self, name):
            raise RuntimeError('relation "wow_nba_team_event_source_payload_archives" does not exist')

    raw = _raw_row()
    row = attach_preimage_to_normalized_row(_training_row(raw), raw)
    result = persist_source_payload_archives(_MissingTable(), [row])
    assert result["status"] == INVENTORY_ABSENT
    assert result["persisted"] == 0
    assert result["can_execute"] is False


def test_build_archive_insert_row_scope_and_hash():
    raw = _raw_row()
    row = attach_preimage_to_normalized_row(_training_row(raw), raw)
    insert = build_archive_insert_row(row)
    assert insert["hash_scope"] == HASH_SCOPE
    assert insert["sport"] == "NBA"
    assert insert["can_execute"] is False
    assert insert["source_payload_sha256"] == hashlib.sha256(
        insert["payload_preimage_utf8"].encode("utf-8")
    ).hexdigest()
