"""Regression coverage from independently measured Scout persist artifacts.

Measured shapes (owner readback, 2026-12-15):
- Run 45411370646 (2026-11-24): sanitized APPEND envelope 282,837+ bytes,
  above the 262,144 ceiling. Must fail closed before BEGIN/APPEND and preserve
  a BLOCKED_WITH_EXACT_REASON / NOT_APPLICABLE receipt. Do not retry as success.
- Run 49454503344 (2026-12-15): sanitized header ~112,034 bytes; 60 team-event
  candidates / 0 props; offline packing predicts 15 APPEND requests with max
  serialized body 250,478 bytes. Must preserve all 60 finals under the ceiling.

These fixtures are representative measured shapes, not a new Scout discovery
and not betting-model restoration evidence.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from v17 import scout_brain_edge_sync as sync_mod

FIXTURES = Path(__file__).resolve().parent / "tests" / "fixtures" / "scout_persist"
CEILING = 256 * 1024
EVIDENCE_ROWS = 25
TARGET_ENTRY_BYTES = 34600


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, url, payload):
        self.calls.append(payload)
        if payload.get("persist_phase") == "FINALIZE":
            finals = sum(
                1
                for c in self.calls
                if c.get("persist_phase") == "APPEND"
                for e in c["candidates"]
                if e["evidence_slice"]["final"]
            )
            return {
                "ok": True,
                "can_execute": False,
                "research_run_id": payload.get("research_run_id"),
                "candidate_count": finals,
            }
        return {"ok": True, "can_execute": False, "research_run_id": payload.get("research_run_id")}

    def appends(self):
        return [c for c in self.calls if c.get("persist_phase") == "APPEND"]


@pytest.fixture
def recorder(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(sync_mod, "_post", rec)
    return rec


def _pad_header_to_envelope(header: dict, target: int) -> dict:
    """Restore the measured APPEND envelope after bulky fields were omitted."""
    padded = dict(header)
    padded["measured_envelope_pad"] = ""
    envelope = sync_mod.envelope_bytes(sync_mod.handoff_header(padded))
    if envelope > target:
        raise AssertionError(f"reduced header envelope {envelope} already exceeds {target}")
    padded["measured_envelope_pad"] = "P" * (target - envelope)
    envelope = sync_mod.envelope_bytes(sync_mod.handoff_header(padded))
    while envelope < target:
        padded["measured_envelope_pad"] += "P"
        envelope = sync_mod.envelope_bytes(sync_mod.handoff_header(padded))
    while envelope > target and padded["measured_envelope_pad"]:
        padded["measured_envelope_pad"] = padded["measured_envelope_pad"][:-1]
        envelope = sync_mod.envelope_bytes(sync_mod.handoff_header(padded))
    if envelope != target:
        raise AssertionError(f"padded envelope {envelope} != measured {target}")
    return padded


def _measured_header(fixture_name: str, meta_name: str) -> dict:
    meta = json.loads((FIXTURES / meta_name).read_text())
    header = json.loads((FIXTURES / fixture_name).read_text())
    return _pad_header_to_envelope(header, int(meta["measured_envelope_bytes"]))


def _dec15_like_handoff() -> dict:
    header = _measured_header(
        "dec15_49454503344_valid_envelope_header.json",
        "dec15_49454503344_valid_envelope_handoff.meta.json",
    )
    candidates = []
    for i in range(60):
        row = {
            "can_execute": False,
            "sport_key": "basketball_nba",
            "official_event_id": f"dec15-evt-{i}",
            "canonical_event_id": f"dec15-evt-{i}",
            "route": "LLP_TEAM_BETTING_ENGINE",
            "controlling_specialist_route": "LLP_TEAM_BETTING_ENGINE",
            "home_team": f"Home{i}",
            "away_team": f"Away{i}",
            "research_status": "WATCH",
            "market_evidence": [],
            "probability": None,
            "research_worker_briefs": "",
        }
        probe = dict(row)
        probe["evidence_slice"] = {
            "index": 0, "final": True, "offset": 0, "count": 0, "total": 0,
        }
        actual = sync_mod._size(probe)
        pad = max(0, TARGET_ENTRY_BYTES - actual)
        row["research_worker_briefs"] = "B" * pad
        probe = dict(row)
        probe["evidence_slice"] = {
            "index": 0, "final": True, "offset": 0, "count": 0, "total": 0,
        }
        actual = sync_mod._size(probe)
        if actual < TARGET_ENTRY_BYTES:
            row["research_worker_briefs"] += "B" * (TARGET_ENTRY_BYTES - actual)
        elif actual > TARGET_ENTRY_BYTES:
            row["research_worker_briefs"] = row["research_worker_briefs"][: -(actual - TARGET_ENTRY_BYTES)]
        candidates.append(row)
    handoff = dict(header)
    handoff["model_handoff"] = {
        "team_event_candidates": candidates,
        "prop_candidates": [],
    }
    handoff["can_execute"] = False
    return handoff


def test_measured_envelope_fixtures_are_source_review_patchable() -> None:
    """GitHub omits files-API patches above ~100 KiB, which HOLDs Independent QA."""
    for name in (
        "nov24_45411370646_oversized_envelope_header.json",
        "dec15_49454503344_valid_envelope_header.json",
    ):
        path = FIXTURES / name
        text = path.read_text()
        lines = text.splitlines()
        assert path.stat().st_size < 60_000
        assert len(lines) > 1
        assert max(len(line) for line in lines) <= 240
        assert isinstance(json.loads(text), dict)


def test_nov24_oversized_envelope_fails_closed_before_begin(tmp_path, recorder, monkeypatch):
    monkeypatch.setenv("WOW_SCOUT_PERSIST_REQUEST_BYTES", str(CEILING))
    monkeypatch.setenv("WOW_SCOUT_PERSIST_EVIDENCE_ROWS", str(EVIDENCE_ROWS))
    monkeypatch.setenv("SOURCE_RUN_ID", "45411370646")
    monkeypatch.setenv(
        "ARTIFACT_NAME",
        "wow-v17-multiscout-wow-scout-mlb-discovery",
    )
    monkeypatch.setenv("DISCOVERY_ARTIFACT_ID", "45411370646-artifact")
    monkeypatch.setenv("ORIGINAL_HANDOFF_SHA256", "b" * 64)
    handoff = _measured_header(
        "nov24_45411370646_oversized_envelope_header.json",
        "nov24_45411370646_oversized_envelope_header.meta.json",
    )
    header = sync_mod.handoff_header(handoff)
    envelope = sync_mod.envelope_bytes(header)
    assert envelope == 282878
    assert envelope > CEILING
    assert envelope - CEILING >= 20000
    src = tmp_path / "model-handoff.json"
    src.write_text(json.dumps(handoff, separators=(",", ":")))
    sanitized_sha = sync_mod.file_sha256(str(src))

    receipt_path = tmp_path / "persistence-receipt.json"
    with pytest.raises(RuntimeError, match="SCOUT_PERSIST_ENVELOPE_EXCEEDS_REQUEST_BUDGET"):
        sync_mod.sync(str(src), str(receipt_path))

    assert recorder.calls == [], "BEGIN/APPEND must not run for an oversized envelope"
    receipt = json.loads(receipt_path.read_text())
    assert receipt["ok"] is False
    assert receipt["status"] == "BLOCKED_WITH_EXACT_REASON"
    assert receipt["recovery_class"] == "NOT_APPLICABLE"
    assert receipt["candidate_count"] == 0
    assert receipt["upload_requests"] == 0
    assert receipt["can_execute"] is False
    assert receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert receipt["envelope_bytes"] == envelope
    assert receipt["request_bytes_ceiling"] == CEILING
    assert receipt["research_run_id"] == header.get("research_run_id") or header.get("run_id")
    assert receipt["source_workflow_run_id"] == "45411370646"
    assert receipt["discovery_artifact_name"] == (
        "wow-v17-multiscout-wow-scout-mlb-discovery"
    )
    assert receipt["discovery_artifact_id"] == "45411370646-artifact"
    assert receipt["original_handoff_sha256"] == "b" * 64
    assert receipt["sanitized_handoff_sha256"] == sanitized_sha
    assert "source_artifact_sha256" not in receipt


def test_dec15_valid_envelope_preserves_sixty_candidates_under_ceiling(tmp_path, recorder, monkeypatch):
    monkeypatch.setenv("WOW_SCOUT_PERSIST_REQUEST_BYTES", str(CEILING))
    monkeypatch.setenv("WOW_SCOUT_PERSIST_EVIDENCE_ROWS", str(EVIDENCE_ROWS))
    handoff = _dec15_like_handoff()
    header = sync_mod.handoff_header(handoff)
    envelope = sync_mod.envelope_bytes(header)
    assert envelope == 112075
    assert 100_000 <= envelope <= 120_000

    src = tmp_path / "model-handoff.json"
    src.write_text(json.dumps(handoff, separators=(",", ":")))
    receipt = sync_mod.sync(str(src), str(tmp_path / "persistence-receipt.json"))

    assert receipt["uploaded_candidate_rows"] == 60
    assert receipt["can_execute"] is False
    appends = recorder.appends()
    assert len(appends) == 15
    sizes = [len(json.dumps(c, separators=(",", ":")).encode()) for c in appends]
    assert max(sizes) <= CEILING
    assert max(sizes) == 250478
    finals = [
        e for c in appends for e in c["candidates"]
        if e["evidence_slice"]["final"] is True
    ]
    assert len(finals) == 60
    assert all(e.get("can_execute") is False for e in finals)
    assert all(e.get("probability") is None for e in finals)
    assert [c.get("persist_phase") for c in recorder.calls][0] == "BEGIN"
    assert [c.get("persist_phase") for c in recorder.calls][-1] == "FINALIZE"
