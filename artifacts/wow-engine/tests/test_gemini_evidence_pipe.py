import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
from pydantic import BaseModel

# Zero-edit path resolution whether run in artifacts/wow-engine/tests/ or flat local dir
_HERE = Path(__file__).resolve().parent
for _cand in (
    _HERE,
    _HERE.parent / "v17" / "evidence",
    _HERE.parent / "v17" / "experiments",
    _HERE.parent / "v17" / "factory",
):
    if _cand.exists() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from gemini_evidence_pipe import (  # noqa: E402
    DEFAULT_EVIDENCE_MODEL,
    GeminiCircuitBreaker,
    PregameRoleEvidence,
    apply_evidence_to_prop_board,
    extract_pregame_evidence_guarded,
)
from wow_multisport_prop_rescorer import rescore_prop_board  # noqa: E402


class _FakeTransport:
    def __init__(self, responses):
        self._responses = list(responses)
        self.call_count = 0

    def generate_structured_json(self, model: str, prompt: str, schema_cls: type[BaseModel]) -> str:
        self.call_count += 1
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _FakeAPIError(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code = code


class TestGeminiEvidencePipe(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 11, 22, 0, 0, tzinfo=timezone.utc)
        self.tip = self.now + timedelta(hours=3)

    def _valid_payload(self, **overrides) -> str:
        data = {
            "sport": "NBA",
            "matchup": "Spurs at Celtics",
            "team_code": "BOS",
            "player_name": "Baylor Scheierman",
            "availability_status": "ACTIVE",
            "confirmed_role": "CONFIRMED_BENCH",
            "official_team_report_filed": True,
            "key_teammates_out": [],
            "goalie_or_qb_confirmed": None,
            "source_url": "https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-12-11_05_00PM.pdf",
            "captured_at_utc": (self.now - timedelta(minutes=10)).isoformat(),
            "notes": "Official NBA report confirms active bench role.",
            "evidence_only_no_probability_authority": True,
            "runtime_generation": "V17_ACTIVE",
            "terminal_authority": "V17_TERMINAL_REDUCER",
            "can_execute": False,
        }
        data.update(overrides)
        return json.dumps(data)

    def test_valid_pregame_evidence_passes_and_emits_sha256(self):
        breaker = GeminiCircuitBreaker(max_calls_per_run=5)
        transport = _FakeTransport([self._valid_payload()])
        res = extract_pregame_evidence_guarded(
            sport="NBA",
            matchup="Spurs at Celtics",
            team_code="BOS",
            player_name="Baylor Scheierman",
            raw_report_text="Official starting lineup announced; Scheierman active off the bench.",
            source_url="https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-12-11_05_00PM.pdf",
            event_start_utc=self.tip,
            breaker=breaker,
            transport=transport,
            now_utc=self.now,
        )
        self.assertTrue(res.ok)
        self.assertFalse(res.force_hold)
        self.assertFalse(res.team_pending_hold)
        self.assertEqual(res.model_used, DEFAULT_EVIDENCE_MODEL)
        self.assertEqual(len(res.evidence_sha256), 64)
        self.assertFalse(res.can_execute)
        self.assertEqual(res.terminal_authority, "V17_TERMINAL_REDUCER")

    def test_http_402_trips_durable_breaker_with_zero_retry_and_blocks_next_call(self):
        with tempfile.TemporaryDirectory() as td:
            state_file = Path(td) / "breaker.json"
            breaker = GeminiCircuitBreaker(state_path=state_file, max_calls_per_run=10)
            transport = _FakeTransport([
                _FakeAPIError(402, "HTTP 402 Payment Required: billing credit exhausted"),
                self._valid_payload(),  # Must NEVER be reached!
            ])
            res1 = extract_pregame_evidence_guarded(
                sport="NBA",
                matchup="Bucks at Grizzlies",
                team_code="MEM",
                player_name="Cedric Coward",
                raw_report_text="Pending report.",
                source_url="https://example.com/report",
                event_start_utc=self.tip,
                breaker=breaker,
                transport=transport,
                max_transient_retries=2,
                now_utc=self.now,
            )
            self.assertFalse(res1.ok)
            self.assertEqual(res1.failure_code, "GEMINI_PROVIDER_HTTP_402_BLOCKED")
            self.assertTrue(res1.force_hold)
            self.assertTrue(res1.team_pending_hold)
            # Zero retries on 402
            self.assertEqual(transport.call_count, 1)

            # Reload durable breaker from disk (simulating a new worker tick)
            breaker2 = GeminiCircuitBreaker(state_path=state_file, max_calls_per_run=10)
            res2 = extract_pregame_evidence_guarded(
                sport="NBA",
                matchup="Spurs at Celtics",
                team_code="BOS",
                player_name="Baylor Scheierman",
                raw_report_text="Official report.",
                source_url="https://example.com/report",
                event_start_utc=self.tip,
                breaker=breaker2,
                transport=transport,
                now_utc=self.now + timedelta(minutes=5),
            )
            self.assertFalse(res2.ok)
            self.assertEqual(res2.failure_code, "GEMINI_PROVIDER_HTTP_402_BLOCKED")
            # Transport was NOT invoked again because breaker stayed tripped
            self.assertEqual(transport.call_count, 1)

    def test_call_budget_exhaustion_fails_closed(self):
        breaker = GeminiCircuitBreaker(max_calls_per_run=1)
        transport = _FakeTransport([self._valid_payload(), self._valid_payload()])
        r1 = extract_pregame_evidence_guarded(
            sport="NBA", matchup="Spurs at Celtics", team_code="BOS", player_name="Baylor Scheierman",
            raw_report_text="Confirmed active.", source_url="https://example.com/a",
            event_start_utc=self.tip, breaker=breaker, transport=transport, now_utc=self.now,
        )
        r2 = extract_pregame_evidence_guarded(
            sport="NBA", matchup="Spurs at Celtics", team_code="BOS", player_name="Derrick White",
            raw_report_text="Confirmed active.", source_url="https://example.com/b",
            event_start_utc=self.tip, breaker=breaker, transport=transport, now_utc=self.now,
        )
        self.assertTrue(r1.ok)
        self.assertFalse(r2.ok)
        self.assertEqual(r2.failure_code, "GEMINI_CALL_BUDGET_EXCEEDED")
        self.assertEqual(transport.call_count, 1)

    def test_schema_rejects_smuggled_probability_or_can_execute_true(self):
        breaker = GeminiCircuitBreaker(max_calls_per_run=5)
        smuggled_prob = json.loads(self._valid_payload())
        smuggled_prob["p_more"] = 0.88  # Forbidden extra field!
        transport = _FakeTransport([json.dumps(smuggled_prob)])
        res = extract_pregame_evidence_guarded(
            sport="NBA", matchup="Spurs at Celtics", team_code="BOS", player_name="Baylor Scheierman",
            raw_report_text="Confirmed active.", source_url="https://example.com/a",
            event_start_utc=self.tip, breaker=breaker, transport=transport, now_utc=self.now,
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.failure_code, "GEMINI_SCHEMA_VALIDATION_FAILED")
        self.assertTrue(res.force_hold)

        bad_exec = json.loads(self._valid_payload())
        bad_exec["can_execute"] = True
        transport2 = _FakeTransport([json.dumps(bad_exec)])
        res2 = extract_pregame_evidence_guarded(
            sport="NBA", matchup="Spurs at Celtics", team_code="BOS", player_name="Baylor Scheierman",
            raw_report_text="Confirmed active.", source_url="https://example.com/a",
            event_start_utc=self.tip, breaker=breaker, transport=transport2, now_utc=self.now,
        )
        self.assertFalse(res2.ok)
        self.assertEqual(res2.failure_code, "GEMINI_SCHEMA_VALIDATION_FAILED")

    def test_post_start_timestamp_rejected_as_leakage(self):
        breaker = GeminiCircuitBreaker(max_calls_per_run=5)
        post_tip = self._valid_payload(captured_at_utc=(self.tip + timedelta(minutes=2)).isoformat())
        transport = _FakeTransport([post_tip])
        res = extract_pregame_evidence_guarded(
            sport="NBA", matchup="Spurs at Celtics", team_code="BOS", player_name="Baylor Scheierman",
            raw_report_text="Confirmed active.", source_url="https://example.com/a",
            event_start_utc=self.tip, breaker=breaker, transport=transport, now_utc=self.now,
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.failure_code, "EVIDENCE_POST_START_LEAKAGE")
        self.assertTrue(res.force_hold)

    def test_projected_lineup_text_downgrades_confirmed_starter_claim(self):
        breaker = GeminiCircuitBreaker(max_calls_per_run=5)
        claimed_confirmed = self._valid_payload(confirmed_role="CONFIRMED_STARTER")
        transport = _FakeTransport([claimed_confirmed])
        res = extract_pregame_evidence_guarded(
            sport="NBA", matchup="Spurs at Celtics", team_code="BOS", player_name="Baylor Scheierman",
            raw_report_text="RotoWire projected lineup lists Scheierman as expected starter.",
            source_url="https://www.rotowire.com/basketball/nba-lineups.php",
            event_start_utc=self.tip, breaker=breaker, transport=transport, now_utc=self.now,
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.downgraded_projected_role)
        assert res.evidence is not None
        self.assertEqual(res.evidence.confirmed_role, "PROJECTED_STARTER")

    def test_deprecated_model_blocked_before_network_call(self):
        breaker = GeminiCircuitBreaker(max_calls_per_run=5)
        transport = _FakeTransport([self._valid_payload()])
        for bad_model in ("gemini-2.5-flash", "gemini-2.5-pro", "gemini-4-argon"):
            res = extract_pregame_evidence_guarded(
                sport="NBA", matchup="Spurs at Celtics", team_code="BOS", player_name="Baylor Scheierman",
                raw_report_text="Confirmed.", source_url="https://example.com/a",
                event_start_utc=self.tip, breaker=breaker, transport=transport,
                model_name=bad_model, now_utc=self.now,
            )
            self.assertFalse(res.ok)
            self.assertEqual(res.failure_code, "DEPRECATED_GEMINI_MODEL_BLOCKED")
        self.assertEqual(transport.call_count, 0)

    def test_end_to_end_pipe1_wiring_into_multisport_rescorer(self):
        """
        Proves Pipe 1 evidence cleanly wires into wow_multisport_prop_rescorer.py:
          - Unfiled team report (or 402 breaker) forces symmetric HOLD for a clean prop
          - Verified active bench report preserves Baylor Scheierman LESS 14.5 qualification
        """
        csv_path = _HERE / "PrizePicks_PRA_Review_2026-12-11_12.csv"
        if not csv_path.exists():
            self.skipTest("Sample CSV not present in test dir")

        raw_df = pd.read_csv(csv_path)
        subset = raw_df[raw_df["Player"].isin(["Baylor Scheierman", "William Berg"])].copy()

        breaker = GeminiCircuitBreaker(max_calls_per_run=5)
        # Scheierman confirmed active bench; Wichita St report unfiled (forces fail-closed HOLD on Berg!)
        transport = _FakeTransport([
            self._valid_payload(
                sport="NBA", matchup="Spurs at Celtics", team_code="BOS",
                player_name="Baylor Scheierman", official_team_report_filed=True,
                confirmed_role="CONFIRMED_BENCH",
            ),
            self._valid_payload(
                sport="NCAAB", matchup="Wichita St at Kansas St", team_code="WICH",
                player_name="William Berg", official_team_report_filed=False,
                confirmed_role="PROJECTED_STARTER",
            ),
        ])

        ev_bos = extract_pregame_evidence_guarded(
            sport="NBA", matchup="Spurs at Celtics", team_code="BOS", player_name="Baylor Scheierman",
            raw_report_text="Official starting lineup announced; Scheierman active bench.",
            source_url="https://ak-static.cms.nba.com/report", event_start_utc=self.tip,
            breaker=breaker, transport=transport, now_utc=self.now,
        )
        ev_wich = extract_pregame_evidence_guarded(
            sport="NCAAB", matchup="Wichita St at Kansas St", team_code="WICH", player_name="William Berg",
            raw_report_text="Official availability report not yet filed.",
            source_url="https://goshockers.com/preview", event_start_utc=self.tip,
            breaker=breaker, transport=transport, now_utc=self.now,
        )

        hydrated = apply_evidence_to_prop_board(subset, [ev_bos, ev_wich])
        rescored = rescore_prop_board(hydrated, n_draws=5000, seed=42)

        bos_row = rescored[rescored["Player"] == "Baylor Scheierman"].iloc[0]
        wich_row = rescored[rescored["Player"] == "William Berg"].iloc[0]

        self.assertEqual(bos_row["New_Side"], "LESS")
        self.assertNotEqual(bos_row["New_Status"], "HOLD")
        self.assertEqual(wich_row["New_Status"], "HOLD")
        self.assertIn("SYMMETRIC_TEAM_INJURY_REPORT_PENDING", wich_row["Hold_Reasons"])
        self.assertFalse(bool(bos_row["can_execute"]))
        self.assertFalse(bool(wich_row["can_execute"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
