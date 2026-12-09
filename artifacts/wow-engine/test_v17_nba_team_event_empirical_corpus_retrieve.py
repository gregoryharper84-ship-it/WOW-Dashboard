"""Tests for durable NBA TEAM_EVENT empirical corpus retrieval."""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest

from v17.nba_team_event_empirical_corpus_retrieve import (
    CORPUS_NAME,
    ensure_corpus,
    file_sha256,
    find_local_corpus,
    load_manifest,
    retrieval_urls,
)

EXPECTED = "b4b104bf50fd65c11055bcd50be7066df2389f829e68b03247caa2c17f71899e"


def test_manifest_binds_checksum_schema_provenance_and_retrieval():
    manifest = load_manifest()
    assert manifest["dataset_sha256"] == EXPECTED
    assert manifest["row_count"] == 3970
    assert manifest["can_execute"] is False
    assert manifest["provenance"]["objective_issue"] == 433
    assert manifest["provenance"]["issue_comment_id"] == 7444686798
    assert "game_id" in manifest["schema"]["row_fields"]
    urls = retrieval_urls(manifest)
    assert urls
    assert any("data/nba-team-event-fixed-window-2024-2026" in url for url in urls)
    assert any("corpus/nba-team-event-fixed-window-2024-2026-b4b104bf" in url for url in urls)


def test_ensure_corpus_reuses_matching_local_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    manifest = load_manifest()
    source = ensure_corpus()
    assert file_sha256(source) == EXPECTED

    dest = tmp_path / CORPUS_NAME
    dest.write_bytes(source.read_bytes())
    monkeypatch.setenv("WOW_NBA_TEAM_EVENT_CORPUS_PATH", str(dest))

    found = find_local_corpus(manifest)
    assert found is not None
    assert found.resolve() == dest.resolve()
    assert ensure_corpus(destination=tmp_path / "ignored.json", allow_network=False) == found


def test_ensure_corpus_rejects_checksum_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "v17.nba_team_event_empirical_corpus_retrieve.find_local_corpus",
        lambda manifest=None: None,
    )
    calls: list[str] = []

    def _fake_download(url: str, timeout: float = 60.0) -> bytes:
        calls.append(url)
        payload = b'{"kind":"BAD","rows":[1]}'
        assert sha256(payload).hexdigest() != EXPECTED
        return payload

    monkeypatch.setattr(
        "v17.nba_team_event_empirical_corpus_retrieve._download",
        _fake_download,
    )
    with pytest.raises(FileNotFoundError, match="retrieval failed"):
        ensure_corpus(destination=tmp_path / "out.json", allow_network=True)
    assert calls
