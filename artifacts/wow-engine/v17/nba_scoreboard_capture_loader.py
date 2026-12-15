"""Server-owned live capture of the ESPN NBA scoreboard partition (#1950).

Supplies ``load_capture`` for ``v17.nba_server_hydration``: the exact response
bytes, their sha256, the provider's HTTP ``Date`` and the host capture time.
It never parses, filters or projects the body; ``replay_scoreboard`` verifies
event identity, pregame state and chronology from these bytes. Nothing here
comes from a request. Evidence only; no probability authority. can_execute=false.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from v17.nba_server_hydration import MAX_CAPTURE_BYTES

ESPN_BASE = os.environ.get("WOW_SCOUT_ESPN_BASE_URL", "https://site.api.espn.com/apis/site/v2/sports").rstrip("/")
NBA_SCOREBOARD_URL = f"{ESPN_BASE}/basketball/nba/scoreboard"
TIMEOUT_SECONDS = 10.0
_EASTERN = ZoneInfo("America/New_York")

Fetch = Callable[[str, float], tuple[int, Mapping[str, str], bytes]]


class NbaScoreboardCaptureError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _utc(value: Any) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise NbaScoreboardCaptureError("NBA_FROZEN_SOURCE_NOT_PREGAME")
    return parsed.astimezone(timezone.utc)


def scoreboard_date_key(event_start_time_utc: Any) -> str:
    """ESPN partitions the NBA scoreboard by US/Eastern calendar date."""
    return _utc(event_start_time_utc).astimezone(_EASTERN).strftime("%Y%m%d")


def _http_fetch(url: str, timeout: float) -> tuple[int, Mapping[str, str], bytes]:
    req = Request(url, headers={"Accept": "application/json", "User-Agent": "WOW-V17-NBA-Capture/1.0"})
    try:
        with urlopen(req, timeout=timeout) as response:
            body = response.read(MAX_CAPTURE_BYTES + 1)
            return int(response.status), dict(response.headers.items()), body
    except HTTPError as exc:
        return int(exc.code), {}, b""
    except (URLError, TimeoutError, OSError) as exc:
        raise NbaScoreboardCaptureError(f"NBA_SCOREBOARD_{type(exc).__name__.upper()}") from exc


def load_nba_scoreboard_capture(
    package: Mapping[str, Any],
    *,
    fetch: Fetch = _http_fetch,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> dict[str, Any]:
    """Capture the scoreboard partition holding ``package``'s tip, now, pregame."""
    tip = _utc(package["event_start_time_utc"])
    url = f"{NBA_SCOREBOARD_URL}?{urlencode({'dates': scoreboard_date_key(tip)})}"
    status, headers, body = fetch(url, TIMEOUT_SECONDS)
    capture_time = _utc(clock())
    if status != 200:
        raise NbaScoreboardCaptureError(f"NBA_SCOREBOARD_HTTP_{status}")
    if not isinstance(body, bytes) or not 0 < len(body) <= MAX_CAPTURE_BYTES:
        raise NbaScoreboardCaptureError("NBA_RAW_SOURCE_CAPTURE_INVALID")
    date_header = next((v for k, v in headers.items() if str(k).lower() == "date"), None)
    try:
        source_date = parsedate_to_datetime(str(date_header)) if date_header else None
    except (TypeError, ValueError):
        source_date = None
    if source_date is None or source_date.utcoffset() is None:
        raise NbaScoreboardCaptureError("NBA_SCOREBOARD_HTTP_DATE_MISSING")
    if capture_time >= tip:
        raise NbaScoreboardCaptureError("NBA_FROZEN_SOURCE_NOT_PREGAME")
    return {
        "body": body,
        "sha256": sha256(body).hexdigest(),
        "source_http_date": source_date.astimezone(timezone.utc).isoformat(),
        "capture_time": capture_time.isoformat(),
        "source_url": url,
    }


__all__ = ["NbaScoreboardCaptureError", "load_nba_scoreboard_capture", "scoreboard_date_key"]
