"""NBA POINTS forward capture attempt proofs — no invented book lines."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from v17.nba_points_forward_capture_attempt import (
    CANDIDATE_VERSION,
    attempt_nba_points_forward_capture,
)


def test_capture_attempt_preserves_rights_and_absence_blockers_without_live_net():
    body = attempt_nba_points_forward_capture(
        source_head_sha="a" * 40,
        prop_evidence_snapshots_nba=0,
        forward_evidence_captures_nba=0,
        live_probe=False,
    )
    assert body["fitted_artifact"]["model_artifact_version"] == CANDIDATE_VERSION
    assert body["authentic_historical_offers_invented"] is False
    assert body["prospective_certification_eligible"] is False
    assert body["can_execute"] is False
    blockers = body["typed_blockers"]
    assert "NBA_PROP_EVIDENCE_SNAPSHOTS_ABSENT" in blockers
    assert "NBA_FORWARD_EVIDENCE_CAPTURES_ABSENT" in blockers
    assert "NBA_AUTHENTIC_BOOK_LINE_FEED_ABSENT" in blockers
    assert body["capture_attempt"]["discovery_half_point_lines_are_not_authentic_offers"] is True
    assert len(body["receipt_sha256"]) == 64


def test_nonzero_counts_drop_absence_blockers():
    body = attempt_nba_points_forward_capture(
        source_head_sha="b" * 40,
        prop_evidence_snapshots_nba=3,
        forward_evidence_captures_nba=2,
        live_probe=False,
    )
    assert "NBA_PROP_EVIDENCE_SNAPSHOTS_ABSENT" not in body["typed_blockers"]
    assert "NBA_FORWARD_EVIDENCE_CAPTURES_ABSENT" not in body["typed_blockers"]
    assert "NBA_AUTHENTIC_BOOK_LINE_FEED_ABSENT" in body["typed_blockers"]
