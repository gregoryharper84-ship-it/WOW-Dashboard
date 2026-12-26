"""WNBA roster and L10 recovery from official wnba.com pages.

stats.wnba.com is the primary official stats transport. When that host is
unreachable, hydration must recover the same official identities and at least
ten prior games from wnba.com team and game pages. The ten-game minimum,
exact player identity, and injury freshness gate stay unchanged.
"""
from datetime import datetime, timedelta, timezone
import json
from urllib.parse import urlsplit

import pytest

import wnba_prop_auto_hydration as w


NOW = datetime(2026, 8, 30, 12, 0, tzinfo=timezone.utc)
EVENT = datetime(2026, 8, 31, 0, 0, tzinfo=timezone.utc)


class Response:
    def __init__(self, payload=None, status_code=200, content=b"", text=""):
        self._payload = payload
        self.status_code = status_code
        self.content = content
        self.text = text or (content.decode("utf-8") if content else "")

    def json(self):
        if self._payload is None:
            raise ValueError("JSON_NOT_OBJECT")
        return self._payload


def _next_html(page_props):
    payload = {"props": {"pageProps": page_props}}
    return (
        "<html><body><script id=\"__NEXT_DATA__\" type=\"application/json\">"
        + json.dumps(payload)
        + "</script></body></html>"
    ).encode("utf-8")


def schedule_payload(*, prior_games=12):
    games = [
        {
            "gameId": "1022600200",
            "gameDateTimeUTC": EVENT.isoformat().replace("+00:00", "Z"),
            "gameStatus": 1,
            "gameStatusText": "Scheduled",
            "homeTeam": {
                "teamId": "2",
                "teamCity": "Beta",
                "teamName": "Belles",
                "teamTricode": "BBB",
            },
            "awayTeam": {
                "teamId": "1",
                "teamCity": "Alpha",
                "teamName": "Aces",
                "teamTricode": "AAA",
            },
        }
    ]
    for i in range(prior_games):
        start = EVENT - timedelta(days=i + 1)
        games.append(
            {
                "gameId": f"10226001{i:02d}",
                "gameDateTimeUTC": start.isoformat().replace("+00:00", "Z"),
                "gameStatus": 3,
                "gameStatusText": "Final",
                "homeTeam": {
                    "teamId": "1",
                    "teamCity": "Alpha",
                    "teamName": "Aces",
                    "teamTricode": "AAA",
                },
                "awayTeam": {
                    "teamId": "9",
                    "teamCity": "Gamma",
                    "teamName": "Comets",
                    "teamTricode": "CCC",
                },
            }
        )
    return {"leagueSchedule": {"gameDates": [{"gameDate": "2026-08-30", "games": games}]}}


def team_page(team_id):
    if str(team_id) == "1":
        roster = [{"id": 1001, "name": "Test Player", "firstName": "Test", "lastName": "Player", "position": "G"}]
        tid = 1
    else:
        roster = [{"id": 2001, "name": "Opponent Player", "firstName": "Opponent", "lastName": "Player", "position": "F"}]
        tid = 2
    return _next_html({"team": {"tid": tid, "roster": roster}})


def game_page(game_id, points):
    return _next_html(
        {
            "game": {
                "gameId": game_id,
                "gameStatus": 3,
                "gameTimeUTC": "2026-08-20T00:00:00Z",
                "homeTeam": {
                    "teamId": 1,
                    "teamTricode": "AAA",
                    "players": [
                        {
                            "personId": 1001,
                            "firstName": "Test",
                            "familyName": "Player",
                            "position": "G",
                            "statistics": {
                                "minutes": "30:00",
                                "points": points,
                                "reboundsTotal": 4,
                                "assists": 3,
                                "threePointersMade": 1,
                            },
                        }
                    ],
                },
                "awayTeam": {"teamId": 9, "teamTricode": "CCC", "players": []},
            }
        }
    )


def submitted_report():
    return (
        "Injury Report: 08/30/26 08:00 AM "
        "Game Date Game Time Matchup Team Player Name Current Status Reason "
        "08/30/2026 08:00 (ET) AAA@BBB Alpha Aces "
        "Other Player Out Injury Illness Beta Belles Other Player Out Coach Decision"
    )


def http_get_stats_down(*, prior_games=12):
    calls = []

    def get(url, params=None, **kwargs):
        calls.append(url)
        if url == w.WNBA_SCHEDULE_URL:
            return Response(schedule_payload(prior_games=prior_games))
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if host == "stats.wnba.com":
            raise TimeoutError("stats.wnba.com read timed out")
        if host == "www.wnba.com" and parsed.path.startswith("/team/"):
            return Response(content=team_page(parsed.path.rsplit("/", 1)[-1]), text=team_page(parsed.path.rsplit("/", 1)[-1]).decode())
        if host == "www.wnba.com" and parsed.path.startswith("/game/"):
            game_id = parsed.path.rsplit("/", 1)[-1]
            index = int(game_id[-2:])
            if index >= prior_games:
                raise AssertionError(f"unexpected prior game {game_id}")
            html = game_page(game_id, 10 + index)
            return Response(content=html, text=html.decode())
        raise AssertionError(f"unexpected URL {url}")

    return get, calls


def test_stats_timeout_recovers_roster_and_ten_official_prior_games(monkeypatch):
    get, calls = http_get_stats_down()
    monkeypatch.setattr(
        w,
        "_latest_injury_report",
        lambda now, http_get: ("report.pdf", NOW.astimezone(w.ET), submitted_report()),
    )
    result = w.hydrate_wnba_prop_evidence(
        player="Test Player",
        stat_type="POINTS",
        event_start_time=EVENT.isoformat(),
        now=NOW,
        opponent="BBB",
        http_get=get,
    )
    assert len(result["game_log"]) == 10
    assert len(result["box_score_log"]) == 10
    assert result["role_status"]["player_id"] == "1001"
    assert result["opportunity_ledger"]["prior_games"] == 10
    assert all(float(row["minutes"]) == 30.0 for row in result["box_score_log"])
    assert any(url.startswith("https://www.wnba.com/team/") for url in calls)
    assert any(url.startswith("https://www.wnba.com/game/") for url in calls)
    assert result["hydration_provider"] == w.PROVIDER_ID


def test_official_web_recovery_still_requires_ten_prior_games(monkeypatch):
    get, _ = http_get_stats_down(prior_games=9)
    monkeypatch.setattr(
        w,
        "_latest_injury_report",
        lambda now, http_get: ("report.pdf", NOW.astimezone(w.ET), submitted_report()),
    )
    with pytest.raises(w.WNBAPropHydrationError) as exc:
        w.hydrate_wnba_prop_evidence(
            player="Test Player",
            stat_type="POINTS",
            event_start_time=EVENT.isoformat(),
            now=NOW,
            http_get=get,
        )
    assert exc.value.code == "WNBA_RECENT_GAMES_INSUFFICIENT"
    assert exc.value.detail["required"] == 10
