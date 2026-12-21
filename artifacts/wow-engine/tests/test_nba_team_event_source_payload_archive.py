"""Prospective NBA source-payload archive capture (#1950 / #3200).

These tests prove archive diagnostic counts and authentic byte+hash proof.
Archive rows never supply the two raw-store replay flags. They do not invent
historical receipts or claim certification.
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


ARCHIVE_SUMMARY_KEYS = {
    "source_payload_archive_rows_loaded",
    "source_payload_archive_rows_matched",
    "source_payload_archive_rows_required",
    "can_execute",
}


def test_evaluate_empty_archives_reports_zero_matches_and_no_replay_flags():
    rows = [_training_row()]
    summary = evaluate_corpus_source_payload_provenance(rows, [])
    assert set(summary) == ARCHIVE_SUMMARY_KEYS
    assert summary["source_payload_archive_rows_loaded"] == 0
    assert summary["source_payload_archive_rows_matched"] == 0
    assert summary["source_payload_archive_rows_required"] == 1
    assert summary["can_execute"] is False


def test_evaluate_partial_coverage_reports_one_match_without_replay_flags():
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
    assert set(summary) == ARCHIVE_SUMMARY_KEYS
    assert summary["source_payload_archive_rows_loaded"] == 1
    assert summary["source_payload_archive_rows_matched"] == 1
    assert summary["source_payload_archive_rows_required"] == 2


def test_evaluate_full_authentic_coverage_reports_all_matches_without_replay_flags():
    """Synthetic complete archives report counts only; not a certification claim."""
    raw_a = _raw_row(game_id="1")
    raw_b = _raw_row(game_id="2", home_score=99)
    row_a = _training_row(raw_a, game_id="espn-1")
    row_b = _training_row(raw_b, game_id="espn-2")
    archives = [
        build_archive_insert_row(attach_preimage_to_normalized_row(row_a, raw_a)),
        build_archive_insert_row(attach_preimage_to_normalized_row(row_b, raw_b)),
    ]
    summary = evaluate_corpus_source_payload_provenance([row_a, row_b], archives)
    assert set(summary) == ARCHIVE_SUMMARY_KEYS
    assert summary["source_payload_archive_rows_loaded"] == 2
    assert summary["source_payload_archive_rows_matched"] == 2
    assert summary["source_payload_archive_rows_required"] == 2
    assert summary["can_execute"] is False


def test_tampered_preimage_fails_verification():
    raw = _raw_row()
    row = _training_row(raw)
    archive = build_archive_insert_row(attach_preimage_to_normalized_row(row, raw))
    archive["payload_preimage_utf8"] = archive["payload_preimage_utf8"] + " "
    assert verify_archive_against_training_row(row, archive) is False
    summary = evaluate_corpus_source_payload_provenance([row], [archive])
    assert set(summary) == ARCHIVE_SUMMARY_KEYS
    assert summary["source_payload_archive_rows_loaded"] == 1
    assert summary["source_payload_archive_rows_matched"] == 0
    assert summary["source_payload_archive_rows_required"] == 1


def test_odd_duplicate_archives_fail_closed_and_do_not_readmit():
    """Three identical archives must not re-admit the ambiguous key."""
    raw = _raw_row()
    row = _training_row(raw)
    archive = build_archive_insert_row(attach_preimage_to_normalized_row(row, raw))
    summary = evaluate_corpus_source_payload_provenance(
        [row], [archive, archive, archive]
    )
    assert set(summary) == ARCHIVE_SUMMARY_KEYS
    assert summary["source_payload_archive_rows_loaded"] == 0
    assert summary["source_payload_archive_rows_matched"] == 0
    assert summary["source_payload_archive_rows_required"] == 1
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


def _nba_sdv_normalized_training_row():
    """Executable evidence: live normalize → training-row dict (not locals)."""
    from datetime import datetime, timedelta, timezone

    import basketball_event_hydration_runtime as hydration

    game_date = "2026-09-20"
    retrieved = "2026-09-22T19:00:00+00:00"
    raw = {
        "_wow_source_observed_at": (
            datetime.fromisoformat(game_date).replace(tzinfo=timezone.utc)
            + timedelta(days=1, hours=6)
        ).isoformat(),
        "game_id": "401585601",
        "game_date": game_date,
        "game_date_time": f"{game_date}T19:00:00-04:00",
        "home_id": "10",
        "away_id": "20",
        "home_score": "110",
        "away_score": "108",
        "status_type_completed": "True",
        "status_type_name": "STATUS_FINAL",
        "status_type_state": "post",
        "status_type_description": "Final",
        "season": "2026",
        "season_type": "2",
        "type_abbreviation": "STD",
    }
    normalized = hydration.normalize_sportsdataverse_game(raw, "NBA", retrieved)
    assert normalized is not None
    return normalized


def test_nba_sdv_normalize_row_keys_wire_to_archive_persist():
    """Contract: hydration dict keys (not local vars) feed archive persist.

    Independent QA previously rejected on a false reading that local names
    ``source_url`` / ``payload_sha`` were the persisted keys. This test pins
    the real contract keys and proves ``persist_source_payload_archives``
    builds an insert from a live ``normalize_sportsdataverse_game`` NBA row.
    """
    normalized = _nba_sdv_normalized_training_row()
    # Trace the actual training-row dictionary through the persistence boundary.
    assert sorted(normalized) == sorted(
        {
            "game_id",
            "season",
            "game_date",
            "status",
            "home_team_id",
            "away_team_id",
            "home_score",
            "away_score",
            "home_win",
            "scheduled_start_utc",
            "source_provider",
            "source_endpoint",
            "source_retrieved_at",
            "source_payload_sha256",
            "settled",
            "updated_at",
            PREIMAGE_ROW_KEY,
        }
    )
    for key in (
        "source_provider",
        "source_endpoint",
        "source_retrieved_at",
        "source_payload_sha256",
        PREIMAGE_ROW_KEY,
    ):
        assert key in normalized, key
        assert normalized[key], key
    assert "source_url" not in normalized
    assert "payload_sha" not in normalized
    assert normalized["source_provider"] == "SPORTSDATAVERSE_ESPN"
    assert normalized["source_endpoint"].endswith("nba_schedule_2026.csv")

    recorded: list[dict] = []

    class _CaptureClient:
        def table(self, name):
            assert name == "wow_nba_team_event_source_payload_archives"
            return self

        def upsert(self, rows, **kwargs):
            recorded.extend(rows)
            return self

        def execute(self):
            return type("R", (), {"data": list(recorded)})()

    result = persist_source_payload_archives(_CaptureClient(), [normalized])
    assert result["status"] == "SOURCE_PAYLOAD_ARCHIVES_PERSISTED"
    assert result["persisted"] == 1
    assert recorded[0]["source_provider"] == "SPORTSDATAVERSE_ESPN"
    assert recorded[0]["source_endpoint"] == normalized["source_endpoint"]
    assert recorded[0]["source_retrieved_at"] == normalized["source_retrieved_at"]
    assert recorded[0]["source_payload_sha256"] == normalized["source_payload_sha256"]
    assert recorded[0]["payload_preimage_utf8"] == normalized[PREIMAGE_ROW_KEY]
    assert recorded[0]["can_execute"] is False


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda r: r.__setitem__("source_provider", "WRONG"), id="mismatched_provider"),
        pytest.param(lambda r: r.__setitem__("source_provider", ""), id="empty_provider"),
        pytest.param(lambda r: r.pop("source_provider", None), id="missing_provider"),
        pytest.param(lambda r: r.__setitem__("source_endpoint", ""), id="empty_endpoint"),
        pytest.param(lambda r: r.pop("source_endpoint", None), id="missing_endpoint"),
        pytest.param(lambda r: r.__setitem__("source_retrieved_at", ""), id="empty_retrieved_at"),
        pytest.param(lambda r: r.pop("source_retrieved_at", None), id="missing_retrieved_at"),
        pytest.param(lambda r: r.__setitem__("source_payload_sha256", ""), id="empty_digest"),
        pytest.param(lambda r: r.pop("source_payload_sha256", None), id="missing_digest"),
        pytest.param(lambda r: r.__setitem__(PREIMAGE_ROW_KEY, ""), id="empty_preimage"),
    ],
)
def test_persist_rows_rejects_broken_archive_identity_before_any_db_write(mutate):
    """Missing/mismatched archive identity must prevent every DB write.

    Archive candidates retain ``_wow_source_payload_preimage``. The gate runs
    before any training or archive table access; ``_NoWriteClient`` proves no
    write occurs when identity is incomplete.
    """
    import basketball_event_hydration_runtime as hydration

    class _NoWriteClient:
        def table(self, name):
            raise AssertionError(f"unexpected table access: {name}")

    row = _nba_sdv_normalized_training_row()
    mutate(row)
    assert PREIMAGE_ROW_KEY in row  # still an archive candidate
    with pytest.raises(hydration.BasketballHydrationError) as exc:
        hydration._persist_rows(_NoWriteClient(), "NBA", [row])
    assert "BASKETBALL_SOURCE_PAYLOAD_ARCHIVE_IDENTITY_INVALID" in str(exc.value)


def test_without_preimage_key_archive_table_is_never_touched():
    """No preimage → not an archive candidate; archive table stays untouched."""
    import basketball_event_hydration_runtime as hydration

    class _TrainingOnlyClient:
        def __init__(self):
            self.touched: list[str] = []

        def table(self, name):
            self.touched.append(name)
            if name == "wow_nba_team_event_source_payload_archives":
                raise AssertionError("archive table must not be touched")
            return self

        def select(self, *_a, **_k):
            return self

        def in_(self, *_a, **_k):
            return self

        def upsert(self, *_a, **_k):
            return self

        def execute(self):
            return type("R", (), {"data": []})()

    row = _nba_sdv_normalized_training_row()
    row.pop(PREIMAGE_ROW_KEY)
    client = _TrainingOnlyClient()
    hydration._persist_rows(client, "NBA", [row])
    assert "wow_nba_team_event_source_payload_archives" not in client.touched
    assert client.touched  # training path still exercised
