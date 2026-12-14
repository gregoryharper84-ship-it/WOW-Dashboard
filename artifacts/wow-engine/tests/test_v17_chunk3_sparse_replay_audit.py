"""Sparse repository replay input must not suppress a different sport's audit."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from v17.chunk2_multisport.registered_sports_inventory import audit_real_holdout_replays
from v17.nba_chunk2.chronological_validator import ChronologicalValidationError


def _rows(n):
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    rows = []
    for i in range(n):
        dt = start + timedelta(days=i)
        home = 0.45 + 0.02 * (i % 6)
        rows.append({
            "official_event_id": f"E{i}",
            "event_start_time_utc": dt.isoformat(),
            "settlement_final_available_at_utc": (dt + timedelta(hours=3)).isoformat(),
            "probabilities": {"HOME": home, "AWAY": 1.0 - home},
            "outcome": "AWAY" if i % 3 == 0 else "HOME",
        })
    return rows


class TestSparseReplayAudit(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "data/forward_holdout_replays").mkdir(parents=True)

    def _write(self, sport, rows):
        path = self.root / f"data/forward_holdout_replays/{sport}_holdout_replay_v1.json"
        path.write_text(json.dumps({"rows": rows}), encoding="utf-8")

    def test_sparse_sport_does_not_suppress_full_sport(self):
        self._write("nhl", _rows(160))
        full = audit_real_holdout_replays(self.root)["NHL"]
        self.assertEqual(full["status"], "REAL_HOLDOUT_REPLAY_AUDITED")

        for count, reason in (
            (20, "INSUFFICIENT_SETTLEMENT_AS_OF_ROWS"),
            (60, "INSUFFICIENT_CHALLENGER_ROWS"),
            (79, "INSUFFICIENT_CHALLENGER_ROWS"),
        ):
            with self.subTest(count=count):
                self._write("ncaaf", _rows(count))
                audits = audit_real_holdout_replays(self.root)
                self.assertEqual(audits["NCAAF"]["status"], "INSUFFICIENT_REPLAY_EVIDENCE")
                self.assertEqual(audits["NCAAF"]["reason_code"], reason)
                self.assertEqual(audits["NCAAF"]["total_replay_rows"], count)
                self.assertEqual(audits["NHL"], full)

    def test_duplicate_identity_still_fails_closed(self):
        rows = _rows(60)
        rows[-1]["official_event_id"] = rows[0]["official_event_id"]
        self._write("ncaaf", rows)
        with self.assertRaises(ChronologicalValidationError) as err:
            audit_real_holdout_replays(self.root)
        self.assertEqual(err.exception.code, "DUPLICATE_EVENT_IDENTITY")
