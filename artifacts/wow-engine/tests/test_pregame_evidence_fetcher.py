import io
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Tuple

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

from gemini_evidence_pipe import GeminiCircuitBreaker  # noqa: E402
from pregame_evidence_fetcher import (  # noqa: E402
    build_espn_scoreboard_url,
    build_espn_summary_url,
    build_nba_15min_pdf_candidates,
    build_nhl_landing_url,
    extract_text_from_pdf_bytes,
    fetch_espn_pregame_summary,
    fetch_espn_upcoming_slate,
    fetch_latest_nba_official_pdf,
    fetch_nhl_pregame_goalies_from_espn_scoreboard,
    fetch_nhl_pregame_goalies_from_nhl_api,
    hydrate_board_with_live_pregame_sources,
    validate_allowed_https_url,
)
from wow_multisport_prop_rescorer import rescore_prop_board  # noqa: E402


def _build_synthetic_nba_injury_pdf(lines: list[str]) -> bytes:
    """Generate genuine binary PDF 1.4 bytes in pure stdlib Python (zero reportlab/network)."""
    def _esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    content_ops = ["BT", "/F1 11 Tf", "40 760 Td", "15 TL"]
    for idx, ln in enumerate(lines):
        content_ops.append(f"({_esc(ln)}) Tj" if idx == 0 else f"T* ({_esc(ln)}) Tj")
    content_ops.append("ET")
    stream_bytes = ("\n".join(content_ops) + "\n").encode("latin-1", errors="replace")

    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        b"5 0 obj\n<< /Length " + str(len(stream_bytes)).encode("ascii") + b" >>\nstream\n" + stream_bytes + b"endstream\nendobj\n",
    ]
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return buf.getvalue()


class _FakeHttpClient:
    def __init__(self, routes: Dict[str, Tuple[int, bytes]]):
        self.routes = routes
        self.requested_urls: list[str] = []

    def get_bytes(self, url: str, timeout: float = 15.0) -> Tuple[int, bytes]:
        # Enforce the same SSRF host allowlist as StdlibHttpClient
        safe = validate_allowed_https_url(url)
        self.requested_urls.append(safe)
        return self.routes.get(safe, (404, b""))


class _FakeGeminiTransport:
    def __init__(self, responses: list[str]):
        self._responses = list(responses)
        self.calls = 0

    def generate_structured_json(self, model: str, prompt: str, schema_cls: type[BaseModel]) -> str:
        self.calls += 1
        return self._responses.pop(0)


class TestPregameEvidenceFetcher(unittest.TestCase):
    def setUp(self) -> None:
        # Friday Dec 11, 2026 at 5:22 PM ET -> 22:22 UTC
        self.now_utc = datetime(2026, 12, 11, 22, 22, 0, tzinfo=timezone.utc)
        self.tip_utc = datetime(2026, 12, 12, 1, 0, 0, tzinfo=timezone.utc)  # 7:00 PM CT / 8:00 PM ET

    def test_nba_15min_pdf_candidate_urls_follow_post_dec2025_et_cadence(self):
        cands = build_nba_15min_pdf_candidates(self.now_utc, max_lookback_slots=4)
        urls = [u for u, _ in cands]
        self.assertEqual(
            urls,
            [
                "https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-12-11_05_15PM.pdf",
                "https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-12-11_05_00PM.pdf",
                "https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-12-11_04_45PM.pdf",
                "https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-12-11_04_30PM.pdf",
            ],
        )

    def test_ssrf_allowlist_blocks_untrusted_hosts_and_http_schemes(self):
        for bad_url in (
            "http://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-12-11_05_00PM.pdf",
            "https://169.254.169.254/latest/meta-data/",
            "https://evil.example.com/summary?event=401918963",
            "file:///etc/passwd",
        ):
            with self.assertRaises(ValueError):
                validate_allowed_https_url(bad_url)

        self.assertTrue(
            validate_allowed_https_url(
                "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event=401918963"
            ).startswith("https://site.api.espn.com/")
        )

    def test_real_nba_pdf_bytes_parsed_including_not_yet_submitted_team(self):
        pdf_bytes = _build_synthetic_nba_injury_pdf([
            "Injury Report: 12/11/26 05:00 PM",
            "12/11/2026 08:00 (ET) SAS@BOS San Antonio Spurs Wembanyama, Victor Questionable Injury/Illness - Left Knee",
            "Harper, Dylan Questionable Injury/Illness - Right Ankle Sprain",
            "Boston Celtics Porzingis, Kristaps Out Injury/Illness - Rest",
            "12/12/2026 05:00 (ET) MIL@MEM Milwaukee Bucks Turner, Myles Out Injury/Illness - Calf",
            "Kuzma, Kyle Out Injury/Illness - Hip",
            "Memphis Grizzlies NOT YET SUBMITTED",
        ])

        url_515 = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-12-11_05_15PM.pdf"
        url_500 = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-12-11_05_00PM.pdf"
        http = _FakeHttpClient({
            url_515: (403, b""),       # 5:15 PM not published yet -> falls back cleanly to 5:00 PM
            url_500: (200, pdf_bytes),
        })

        snap = fetch_latest_nba_official_pdf(http_client=http, reference_utc=self.now_utc, max_lookback_slots=4)
        self.assertTrue(snap.ok)
        self.assertEqual(snap.source_url, url_500)
        self.assertEqual(len(snap.raw_pdf_sha256), 64)
        self.assertIn("MEM", snap.teams_not_yet_submitted)
        self.assertIn("BOS", snap.teams_submitted)
        self.assertIn("SAS", snap.teams_submitted)
        self.assertIn("MIL", snap.teams_submitted)
        self.assertNotIn("MEM", snap.teams_submitted)

        by_player = {p.player_name: p for p in snap.player_statuses}
        self.assertEqual(by_player["Victor Wembanyama"].status, "QUESTIONABLE")
        self.assertEqual(by_player["Dylan Harper"].status, "QUESTIONABLE")
        self.assertEqual(by_player["Myles Turner"].status, "OUT")
        self.assertEqual(by_player["Kyle Kuzma"].status, "OUT")

    def test_espn_summary_separates_injuries_from_confirmed_starters_and_blocks_post_tip(self):
        espn_url = build_espn_summary_url("NBA", "401999001")
        payload = {
            "header": {
                "competitions": [{"date": self.tip_utc.isoformat().replace("+00:00", "Z")}],
            },
            "injuries": [
                {
                    "team": {"abbreviation": "SA"},
                    "injuries": [
                        {"athlete": {"displayName": "Victor Wembanyama"}, "status": "Questionable", "shortComment": "Knee"}
                    ],
                },
                {
                    "team": {"abbreviation": "BOS"},
                    "injuries": [],
                },
            ],
            "rosters": [
                {
                    "team": {"abbreviation": "BOS"},
                    "roster": [
                        {"athlete": {"displayName": "Jayson Tatum"}, "starter": True, "confirmed": True},
                        {"athlete": {"displayName": "Paul George"}, "starter": True, "confirmed": True},
                        {"athlete": {"displayName": "Derrick White"}, "starter": True, "confirmed": True},
                        {"athlete": {"displayName": "Payton Pritchard"}, "starter": True, "confirmed": True},
                        {"athlete": {"displayName": "Neemias Queta"}, "starter": True, "confirmed": True},
                        {"athlete": {"displayName": "Baylor Scheierman"}, "starter": False, "confirmed": True},
                    ],
                }
            ],
        }
        http = _FakeHttpClient({espn_url: (200, json.dumps(payload).encode("utf-8"))})

        # Pregame fetch passes
        snap = fetch_espn_pregame_summary(
            sport="NBA", event_id="401999001", http_client=http, reference_utc=self.now_utc
        )
        self.assertTrue(snap.ok)
        self.assertTrue(snap.injury_report_verified)
        self.assertTrue(snap.confirmed_starters_verified)
        self.assertIn("SAS", snap.injuries_by_team)  # SA normalized -> SAS
        self.assertIn("BOS", snap.confirmed_starters_by_team)
        self.assertNotIn("SAS", snap.confirmed_starters_by_team)

        # Post-tipoff fetch fails closed (anti-leakage!)
        snap_late = fetch_espn_pregame_summary(
            sport="NBA",
            event_id="401999001",
            http_client=http,
            reference_utc=self.tip_utc + timedelta(minutes=5),
        )
        self.assertFalse(snap_late.ok)
        self.assertEqual(snap_late.failure_code, "EVIDENCE_POST_START_LEAKAGE")

    def test_end_to_end_live_fetch_to_rescorer_deterministic_and_gemini_modes(self):
        csv_path = _HERE / "PrizePicks_PRA_Review_2026-12-11_12.csv"
        if not csv_path.exists():
            self.skipTest("Sample CSV not present")

        raw_df = pd.read_csv(csv_path)
        subset = raw_df[
            raw_df["Player"].isin(["Baylor Scheierman", "Victor Wembanyama", "Cedric Coward"])
        ].copy()

        # Deliberately strip Coward's original "Memphis report pending" text to prove
        # the LIVE NBA PDF ("Memphis Grizzlies NOT YET SUBMITTED") re-enforces the HOLD!
        subset.loc[subset["Player"] == "Cedric Coward", "Review and conditions"] = "Clean pregame row before live fetch."
        subset.loc[subset["Player"] == "Cedric Coward", "Review status"] = "WATCH"
        subset.loc[subset["Player"] == "Victor Wembanyama", "Review and conditions"] = "Clean pregame row before live fetch."
        subset.loc[subset["Player"] == "Victor Wembanyama", "Review status"] = "WATCH"

        pdf_bytes = _build_synthetic_nba_injury_pdf([
            "Injury Report: 12/11/26 05:00 PM",
            "12/11/2026 08:00 (ET) SAS@BOS San Antonio Spurs Wembanyama, Victor Questionable Injury/Illness - Left Knee",
            "Boston Celtics Available",
            "12/12/2026 05:00 (ET) MIL@MEM Memphis Grizzlies NOT YET SUBMITTED",
        ])

        url_500 = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-12-11_05_00PM.pdf"
        routes: Dict[str, Tuple[int, bytes]] = {url_500: (200, pdf_bytes)}

        # Map ESPN game summary URLs present in subset
        for _, r in subset[["ESPN game summary", "Tip CT"]].drop_duplicates().iterrows():
            u = str(r["ESPN game summary"]).strip()
            espn_body = json.dumps({
                "header": {"competitions": [{"date": self.tip_utc.isoformat().replace("+00:00", "Z")}]},
                "injuries": [],
                "rosters": [],
            }).encode("utf-8")
            routes[u] = (200, espn_body)

        http = _FakeHttpClient(routes)

        # --- Mode A: Zero-credit deterministic_only mode ($0) ---
        hydrated_det, _, receipt_det = hydrate_board_with_live_pregame_sources(
            subset,
            http_client=http,
            mode="deterministic_only",
            reference_utc=self.now_utc,
        )
        rescored_det = rescore_prop_board(hydrated_det, n_draws=5000, seed=42)

        bos = rescored_det[rescored_det["Player"] == "Baylor Scheierman"].iloc[0]
        sas = rescored_det[rescored_det["Player"] == "Victor Wembanyama"].iloc[0]
        mem = rescored_det[rescored_det["Player"] == "Cedric Coward"].iloc[0]

        self.assertEqual(bos["New_Side"], "LESS")
        self.assertNotEqual(bos["New_Status"], "HOLD")
        self.assertEqual(sas["New_Status"], "HOLD")
        self.assertIn("AVAILABILITY_OR_ROTATION_UNCONFIRMED", sas["Hold_Reasons"])
        self.assertEqual(mem["New_Status"], "HOLD")
        self.assertIn("SYMMETRIC_TEAM_INJURY_REPORT_PENDING", mem["Hold_Reasons"])
        self.assertFalse(receipt_det["can_execute"])
        self.assertEqual(receipt_det["terminal_authority"], "V17_TERMINAL_REDUCER")
        self.assertEqual(receipt_det["nba_official_pdf"]["teams_not_yet_submitted"], ["MEM"])

        # --- Mode B: Gemini guarded structured-output mode ---
        gem_responses = [
            json.dumps({
                "sport": "NBA", "matchup": "Spurs at Celtics", "team_code": "SAS",
                "player_name": "Victor Wembanyama", "availability_status": "QUESTIONABLE",
                "confirmed_role": "PROJECTED_STARTER", "official_team_report_filed": True,
                "key_teammates_out": [], "goalie_or_qb_confirmed": None,
                "source_url": url_500, "captured_at_utc": self.now_utc.isoformat(),
                "notes": "Questionable knee per official 5:00 PM ET PDF.",
                "evidence_only_no_probability_authority": True, "runtime_generation": "V17_ACTIVE",
                "terminal_authority": "V17_TERMINAL_REDUCER", "can_execute": False,
            }),
            json.dumps({
                "sport": "NBA", "matchup": "Spurs at Celtics", "team_code": "BOS",
                "player_name": "Baylor Scheierman", "availability_status": "ACTIVE",
                "confirmed_role": "PROJECTED_BENCH", "official_team_report_filed": True,
                "key_teammates_out": [], "goalie_or_qb_confirmed": None,
                "source_url": url_500, "captured_at_utc": self.now_utc.isoformat(),
                "notes": "Active bench role per official 5:00 PM ET PDF.",
                "evidence_only_no_probability_authority": True, "runtime_generation": "V17_ACTIVE",
                "terminal_authority": "V17_TERMINAL_REDUCER", "can_execute": False,
            }),
            json.dumps({
                "sport": "NBA", "matchup": "Bucks at Grizzlies", "team_code": "MEM",
                "player_name": "Cedric Coward", "availability_status": "UNKNOWN",
                "confirmed_role": "UNKNOWN", "official_team_report_filed": False,
                "key_teammates_out": [], "goalie_or_qb_confirmed": None,
                "source_url": url_500, "captured_at_utc": self.now_utc.isoformat(),
                "notes": "Memphis Grizzlies NOT YET SUBMITTED.",
                "evidence_only_no_probability_authority": True, "runtime_generation": "V17_ACTIVE",
                "terminal_authority": "V17_TERMINAL_REDUCER", "can_execute": False,
            }),
        ]
        gem_transport = _FakeGeminiTransport(gem_responses)
        breaker = GeminiCircuitBreaker(max_calls_per_run=10)
        hydrated_gem, _, receipt_gem = hydrate_board_with_live_pregame_sources(
            subset,
            http_client=http,
            mode="gemini",
            gemini_transport=gem_transport,
            breaker=breaker,
            reference_utc=self.now_utc,
        )
        rescored_gem = rescore_prop_board(hydrated_gem, n_draws=5000, seed=42)
        self.assertEqual(gem_transport.calls, 3)
        self.assertEqual(rescored_gem[rescored_gem["Player"] == "Baylor Scheierman"].iloc[0]["New_Side"], "LESS")
        self.assertEqual(rescored_gem[rescored_gem["Player"] == "Victor Wembanyama"].iloc[0]["New_Status"], "HOLD")
        self.assertEqual(rescored_gem[rescored_gem["Player"] == "Cedric Coward"].iloc[0]["New_Status"], "HOLD")
        self.assertFalse(receipt_gem["can_execute"])


    def test_schedule_driven_upcoming_slate_skips_empty_days_for_nfl(self):
        # Simulate Mon/Tue empty NFL days followed by Thu night game
        day0_url = build_espn_scoreboard_url("NFL", "20261211")
        day1_url = build_espn_scoreboard_url("NFL", "20261212")
        day2_url = build_espn_scoreboard_url("NFL", "20261213")
        sun_kick = datetime(2026, 12, 13, 18, 0, 0, tzinfo=timezone.utc)
        http = _FakeHttpClient({
            day0_url: (200, json.dumps({"events": []}).encode("utf-8")),
            day1_url: (200, json.dumps({"events": []}).encode("utf-8")),
            day2_url: (200, json.dumps({
                "events": [{
                    "id": "401772901",
                    "name": "Kansas City Chiefs at Buffalo Bills",
                    "date": sun_kick.isoformat().replace("+00:00", "Z"),
                    "competitions": [{
                        "competitors": [
                            {"homeAway": "away", "team": {"abbreviation": "KC"}},
                            {"homeAway": "home", "team": {"abbreviation": "BUF"}},
                        ]
                    }],
                }]
            }).encode("utf-8")),
        })
        events = fetch_espn_upcoming_slate(
            sport="NFL", http_client=http, reference_utc=self.now_utc, lookahead_days=3
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_id, "401772901")
        self.assertEqual(events[0].away_team, "KC")
        self.assertEqual(events[0].home_team, "BUF")

    def test_nfl_weather_qb_unresolved_and_ol_attrition_force_hold_on_affected_team(self):
        espn_url = build_espn_summary_url("NFL", "401772901")
        sun_kick = datetime(2026, 12, 13, 18, 0, 0, tzinfo=timezone.utc)
        payload = {
            "header": {"competitions": [{"date": sun_kick.isoformat().replace("+00:00", "Z")}]},
            "gameInfo": {
                "venue": {"indoor": False},
                "weather": {"temperature": 28, "windSpeed": 22, "displayValue": "Snow Showers 22 mph"},
            },
            "injuries": [
                {
                    "team": {"abbreviation": "KC"},
                    "injuries": [
                        {"athlete": {"displayName": "Patrick Mahomes", "position": {"abbreviation": "QB"}}, "status": "Questionable", "shortComment": "Ankle"},
                        {"athlete": {"displayName": "Left Tackle A", "position": {"abbreviation": "OT"}}, "status": "Out", "shortComment": "Knee"},
                        {"athlete": {"displayName": "Guard B", "position": {"abbreviation": "OG"}}, "status": "Out", "shortComment": "Shoulder"},
                    ],
                },
                {"team": {"abbreviation": "BUF"}, "injuries": []},
            ],
        }
        http = _FakeHttpClient({espn_url: (200, json.dumps(payload).encode("utf-8"))})
        snap = fetch_espn_pregame_summary(
            sport="NFL", event_id="401772901", http_client=http, reference_utc=self.now_utc
        )
        self.assertTrue(snap.ok)
        self.assertFalse(snap.venue_indoor)
        self.assertTrue(snap.high_wind_or_precip_flag)
        self.assertEqual(snap.weather_wind_mph, 22.0)
        self.assertIn("KC", snap.qb_unresolved_teams)
        self.assertEqual(snap.ol_out_count_by_team.get("KC"), 2)

        # Hydrate + rescore: KC WR must HOLD on unresolved QB; BUF QB/WR passes
        nfl_board = pd.DataFrame([
            {
                "League": "NFL", "Tip CT": "2026-12-13 12:00 PM", "Matchup": "Chiefs at Bills",
                "Board team": "KC", "Board opponent": "BUF", "Player": "KC WR1", "Market": "RECEPTIONS",
                "Uploaded line": 4.5, "Recommended side": "MORE", "Review status": "WATCH",
                "Review and conditions": "Clean pregame row.", "Last 10 sample size": 8, "Last 10 starts": 8,
                "Last 5 avg minutes": 58.0, "Last 10 avg minutes": 56.0, "Last 10 mean PRA": 7.5,
                "Last 10 median PRA": 7.5, "Last 10 PRA, newest first": "8 / 7 / 9 / 6 / 8 / 7 / 8 / 7",
                "Opponent historical points allowed per game (unadjusted)": 24.5,
                "DraftKings game spread via ESPN": "BUF -2.5", "DraftKings game total via ESPN": 48.5,
                "ESPN target event ID": "401772901",
            },
            {
                "League": "NFL", "Tip CT": "2026-12-13 12:00 PM", "Matchup": "Chiefs at Bills",
                "Board team": "BUF", "Board opponent": "KC", "Player": "BUF WR1", "Market": "RECEPTIONS",
                "Uploaded line": 4.5, "Recommended side": "MORE", "Review status": "WATCH",
                "Review and conditions": "Clean pregame row.", "Last 10 sample size": 8, "Last 10 starts": 8,
                "Last 5 avg minutes": 58.0, "Last 10 avg minutes": 56.0, "Last 10 mean PRA": 7.5,
                "Last 10 median PRA": 7.5, "Last 10 PRA, newest first": "8 / 7 / 9 / 6 / 8 / 7 / 8 / 7",
                "Opponent historical points allowed per game (unadjusted)": 24.5,
                "DraftKings game spread via ESPN": "BUF -2.5", "DraftKings game total via ESPN": 48.5,
                "ESPN target event ID": "401772901",
            },
        ])
        hyd, _, rec = hydrate_board_with_live_pregame_sources(
            nfl_board, http_client=http, mode="deterministic_only", reference_utc=self.now_utc
        )
        rescored = rescore_prop_board(hyd, n_draws=4000, seed=19)
        kc_row = rescored[rescored["Board_Team"] == "KC"].iloc[0]
        buf_row = rescored[rescored["Board_Team"] == "BUF"].iloc[0]
        self.assertEqual(kc_row["New_Status"], "HOLD")
        self.assertIn("SYMMETRIC_TEAM_INJURY_REPORT_PENDING", kc_row["Hold_Reasons"])
        self.assertNotEqual(buf_row["New_Status"], "HOLD")
        self.assertIn("401772901", rec["nfl_high_weather_events"])

    def test_nhl_goalie_probable_fails_closed_while_both_confirmed_passes(self):
        # 1. Official NHL Web API landing: away CONFIRMED, home PROBABLE -> MUST HOLD!
        nhl_url = build_nhl_landing_url("2026020455")
        nhl_payload_unconfirmed = {
            "startTimeUTC": self.tip_utc.isoformat().replace("+00:00", "Z"),
            "awayTeam": {"abbrev": "DAL"},
            "homeTeam": {"abbrev": "EDM"},
            "matchup": {
                "goalieComparison": {
                    "awayTeam": {"leaders": [{"name": {"default": "Jake Oettinger"}, "confirmedStarter": True}]},
                    "homeTeam": {"leaders": [{"name": {"default": "Stuart Skinner"}, "confirmedStarter": False}]},
                }
            },
        }
        http_unconf = _FakeHttpClient({nhl_url: (200, json.dumps(nhl_payload_unconfirmed).encode("utf-8"))})
        g_snap = fetch_nhl_pregame_goalies_from_nhl_api(
            nhl_game_id="2026020455", http_client=http_unconf, reference_utc=self.now_utc
        )
        self.assertTrue(g_snap.ok)
        self.assertEqual(g_snap.goalies_by_team["DAL"].confirmation_state, "CONFIRMED")
        self.assertEqual(g_snap.goalies_by_team["EDM"].confirmation_state, "PROBABLE")

        nhl_board = pd.DataFrame([{
            "League": "NHL", "Tip CT": "2026-12-11 07:00 PM", "Matchup": "Stars at Oilers",
            "Board team": "EDM", "Board opponent": "DAL", "Player": "Connor McDavid", "Market": "SOG",
            "Uploaded line": 2.5, "Recommended side": "MORE", "Review status": "WATCH",
            "Review and conditions": "Clean pregame row.", "Last 10 sample size": 10, "Last 10 starts": 10,
            "Last 5 avg minutes": 22.0, "Last 10 avg minutes": 21.8, "Last 10 mean PRA": 4.8,
            "Last 10 median PRA": 5.0, "Last 10 PRA, newest first": "5 / 4 / 6 / 5 / 4 / 5 / 6 / 4 / 5 / 4",
            "Opponent historical points allowed per game (unadjusted)": 3.2,
            "DraftKings game spread via ESPN": "EDM -1.5", "DraftKings game total via ESPN": 6.5,
            "NHL game ID": "2026020455",
        }])
        hyd_hold, _, _ = hydrate_board_with_live_pregame_sources(
            nhl_board, http_client=http_unconf, mode="deterministic_only",
            nhl_goalie_source="nhl_api", reference_utc=self.now_utc
        )
        res_hold = rescore_prop_board(hyd_hold, n_draws=4000, seed=21)
        self.assertEqual(res_hold.iloc[0]["New_Status"], "HOLD")
        self.assertIn("SYMMETRIC_TEAM_INJURY_REPORT_PENDING", res_hold.iloc[0]["Hold_Reasons"])

        # 2. ESPN NHL Scoreboard with BOTH goalies explicitly CONFIRMED -> clears goalie gate!
        espn_nhl_url = build_espn_scoreboard_url("NHL", "20261211")
        espn_nhl_body = {
            "events": [{
                "competitions": [{
                    "competitors": [
                        {"team": {"abbreviation": "DAL"}, "probables": [{"athlete": {"displayName": "Jake Oettinger"}, "status": {"name": "Confirmed"}}]},
                        {"team": {"abbreviation": "EDM"}, "probables": [{"athlete": {"displayName": "Stuart Skinner"}, "status": {"name": "Confirmed"}}]},
                    ]
                }]
            }]
        }
        http_conf = _FakeHttpClient({espn_nhl_url: (200, json.dumps(espn_nhl_body).encode("utf-8"))})
        g_espn = fetch_nhl_pregame_goalies_from_espn_scoreboard(
            date_yyyymmdd="20261211", http_client=http_conf, reference_utc=self.now_utc
        )
        self.assertEqual(g_espn.goalies_by_team["DAL"].confirmation_state, "CONFIRMED")
        self.assertEqual(g_espn.goalies_by_team["EDM"].confirmation_state, "CONFIRMED")

        hyd_ok, _, _ = hydrate_board_with_live_pregame_sources(
            nhl_board, http_client=http_conf, mode="deterministic_only",
            nhl_goalie_source="espn_scoreboard", reference_utc=self.now_utc
        )
        res_ok = rescore_prop_board(hyd_ok, n_draws=4000, seed=21)
        self.assertNotEqual(res_ok.iloc[0]["New_Status"], "HOLD")
        self.assertEqual(res_ok.iloc[0]["New_Side"], "MORE")

if __name__ == "__main__":
    unittest.main(verbosity=2)
