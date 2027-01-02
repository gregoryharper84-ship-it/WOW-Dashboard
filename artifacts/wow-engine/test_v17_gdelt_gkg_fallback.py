"""Offline contract tests for GDELT GKG dump fallback (#2749)."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from v17 import gdelt_gkg_fallback as gkg
from v17 import news_feed_research_adapter as news
from v17 import public_gdelt_discovery as runner

NOW = datetime(2026, 11, 24, 16, 15, tzinfo=timezone.utc)


def _gkg_row(*, url: str, title: str, stamp: str = "20261124161500") -> str:
    extras = f"<PAGE_TITLE>{title}</PAGE_TITLE><PAGE_PRECISEPUBTIMESTAMP>{stamp}</PAGE_PRECISEPUBTIMESTAMP>"
    cols = [""] * 27
    cols[0] = f"{stamp}-1"
    cols[1] = stamp
    cols[2] = "1"
    cols[3] = "example.org"
    cols[4] = url
    cols[7] = "SPORT"
    cols[26] = extras
    return "\t".join(cols)


def _zip_bytes(csv_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("20261124161500.gkg.csv", csv_text)
    return buf.getvalue()


NBA_ROW = _gkg_row(
    url="https://www.espn.com/nba/story/_/id/1/spurs-wembanyama-out",
    title="Spurs rule Wembanyama out vs Kings",
)
NFL_NOISE = _gkg_row(
    url="https://www.example.org/world/politics/story",
    title="Diplomacy talks continue amid regional tension",
)
NHL_ROW = _gkg_row(
    url="https://www.tsn.ca/nhl/article/jets-vilardi",
    title="Winnipeg Jets' Gabriel Vilardi scores again",
)


def test_parse_gkg_keeps_sport_title_or_url_and_requires_page_title():
    csv = "\n".join([NBA_ROW, NFL_NOISE, NHL_ROW, "not-a-row"]) + "\n"
    articles = gkg.parse_gkg_articles(csv.encode(), sport_key="basketball_nba",
                                      observed_at=NOW)
    assert len(articles) == 1
    assert articles[0]["title"].startswith("Spurs rule")
    assert articles[0]["source_url"].startswith("https://www.espn.com/nba/")
    assert articles[0]["publisher_claim_verified"] is False
    assert articles[0]["historical_pregame_eligible"] is False


def test_parse_rejects_titleless_gkg_rows():
    cols = NBA_ROW.split("\t")
    cols[-1] = ""  # no PAGE_TITLE
    articles = gkg.parse_gkg_articles(("\t".join(cols) + "\n").encode(),
                                      sport_key="basketball_nba",
                                      observed_at=NOW)
    assert articles == []


# Stored wow-v17-gdelt-public-news receipt examples (Dec 7-31, 2026) that
# matched soccer or MMA only through title markers.
STORED_TITLE_FALSE_POSITIVES = (
    (
        "soccer",
        "https://www.hawaiilife.com/listings/4000-wailea-alanui-dr-12021204-kihei-hi-96753",
        "4000 Wailea Alanui Dr, Kihei, HI 96753 | MLS# 411978",
    ),
    (
        "soccer",
        "https://www.hawaiilife.com/listings/120-hui-rd-f-i16-unit-i16-lahaina-hi-96761",
        "120 Hui Rd F I16 #Unit I16, Lahaina, HI 96761 | MLS# 411979",
    ),
    (
        "mma",
        "https://www.15rounds.com/2026/12/09/not-id-enjoys-popular-observe-a-bit-straight-down-betting-conditions-affixed/",
        "not, I'd enjoys popular observe a bit straight down betting conditions affixed Boxing News - Boxing, UFC and MMA News, Fight Results, Schedule, Rankings, Videos and More",
    ),
    (
        "mma",
        "https://www.15rounds.com/2026/12/09/are-you-searching-for-a-miraculous-red-colored-promo-code-so-youre-able-to-discover-even-more-rewards/",
        "Are you searching for a miraculous Red-colored promo code so you're able to discover even more rewards? Boxing News - Boxing, UFC and MMA News, Fight Results, Schedule, Rankings, Videos and More",
    ),
)

SITE_SUFFIX_TITLE_TRUE_POSITIVES = (
    (
        "soccer",
        "https://www.example.org/story/1",
        "Whitecaps win 1-0 | MLS Soccer",
    ),
    (
        "mma",
        "https://www.example.org/story/2",
        "Fighter signs new deal - UFC News",
    ),
    (
        "basketball_nba",
        "https://www.example.org/story/3",
        "Lakers beat Celtics | NBA News",
    ),
    (
        "icehockey_nhl",
        "https://www.example.org/story/4",
        "Rangers win - NHL News",
    ),
)

STORED_TITLE_TRUE_POSITIVES = (
    (
        "soccer",
        "https://www.aol.co.uk/articles/mls-cup-fallout-martinez-official-203327000.html",
        "MLS Cup Fallout + Martinez Official + Bad Holiday Gifts",
    ),
    (
        "soccer",
        "https://www.clickorlando.com/news/2026/12/19/laborda-scores-and-the-whitecaps-defeat-the-revolution-1-0-for-the-mls-cup/",
        "Laborda scores and the Whitecaps defeat the Revolution 1-0 for the MLS Cup",
    ),
    (
        "soccer",
        "https://interior-news.com/2026/12/18/vancouver-whitecaps-beat-new-england-1-0-to-capture-mls-cup-crown/",
        "Vancouver Whitecaps beat New England 1-0 to capture MLS Cup crown | The Interior News",
    ),
    (
        "mma",
        "https://thesource.com/2026/12/09/dana-white-reveals-he-apologized-to-the-obamas-for-ufc-fighter-who-made-inappropriate-joke-about-michelle-obama/",
        "Dana White Reveals He Apologized to the Obamas for UFC Fighter Who Made Inappropriate Joke About Michelle Obama",
    ),
)


@pytest.mark.parametrize("sport_key,url,title", STORED_TITLE_FALSE_POSITIVES)
def test_title_markers_reject_stored_real_estate_and_spam_examples(sport_key, url, title):
    assert gkg._row_matches_sport(sport_key, url, title) is False


def test_parse_drops_stored_real_estate_and_spam_boilerplate_rows():
    for sport_key, url, title in STORED_TITLE_FALSE_POSITIVES:
        csv = _gkg_row(url=url, title=title) + "\n"
        articles = gkg.parse_gkg_articles(csv.encode(), sport_key=sport_key,
                                          observed_at=NOW)
        assert articles == []


def test_mls_listing_number_guard_does_not_need_a_title_separator():
    assert gkg._row_matches_sport(
        "soccer", "https://www.example.org/listing/411978",
        "42 Lake View Rd, MLS# 411978",
    ) is False


@pytest.mark.parametrize("sport_key,url,title", STORED_TITLE_TRUE_POSITIVES)
def test_title_markers_keep_stored_true_sport_examples(sport_key, url, title):
    assert gkg._row_matches_sport(sport_key, url, title) is True


@pytest.mark.parametrize("sport_key,url,title", SITE_SUFFIX_TITLE_TRUE_POSITIVES)
def test_title_markers_keep_true_titles_in_site_suffix(sport_key, url, title):
    assert gkg._row_matches_sport(sport_key, url, title) is True


def test_fetch_gkg_fallback_from_dump(monkeypatch):
    monkeypatch.setattr(gkg, "_now", lambda: NOW)
    zip_payload = _zip_bytes(NBA_ROW + "\n" + NHL_ROW + "\n")
    lastupdate = (
        "100 aaa http://data.gdeltproject.org/gdeltv2/20261124161500.export.CSV.zip\n"
        "200 bbb http://data.gdeltproject.org/gdeltv2/20261124161500.gkg.csv.zip\n"
    ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert request.url.host == gkg.GDELT_DATA_HOST
        assert request.headers.get("Authorization") is None
        if path.endswith("lastupdate.txt"):
            return httpx.Response(200, headers={"Content-Type": "text/plain"},
                                  stream=httpx.ByteStream(lastupdate))
        if path.endswith(".gkg.csv.zip"):
            return httpx.Response(200, headers={"Content-Type": "application/zip"},
                                  stream=httpx.ByteStream(zip_payload))
        return httpx.Response(404, stream=httpx.ByteStream(b""))

    with httpx.Client(transport=httpx.MockTransport(handler),
                      follow_redirects=False) as client:
        result = gkg.fetch_gdelt_gkg_news("basketball_nba", client=client, at=NOW)
    assert result.ok and result.code == "SOURCE_FETCH_OK"
    assert result.data["acquisition_path"] == "GDELT_GKG_DUMP_FALLBACK"
    assert result.data["articles"][0]["title"].startswith("Spurs rule")
    assert result.can_execute is False and result.prediction_authority is False


def test_fetch_gkg_walks_back_when_listed_slice_404(monkeypatch):
    monkeypatch.setattr(gkg, "_now", lambda: NOW)
    zip_payload = _zip_bytes(NBA_ROW + "\n")
    # Stale pointer (same failure mode observed 2026-11-24).
    lastupdate = (
        "200 bbb http://data.gdeltproject.org/gdeltv2/20261124170000.gkg.csv.zip\n"
    ).encode()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen.append(path)
        if path.endswith("lastupdate.txt"):
            return httpx.Response(200, stream=httpx.ByteStream(lastupdate))
        if path.endswith("20261124170000.gkg.csv.zip"):
            return httpx.Response(404, stream=httpx.ByteStream(b""))
        if path.endswith("20261124161500.gkg.csv.zip"):
            return httpx.Response(200, stream=httpx.ByteStream(zip_payload))
        return httpx.Response(404, stream=httpx.ByteStream(b""))

    with httpx.Client(transport=httpx.MockTransport(handler),
                      follow_redirects=False) as client:
        result = gkg.fetch_gdelt_gkg_news("basketball_nba", client=client, at=NOW)
    assert result.ok
    assert any(p.endswith("20261124170000.gkg.csv.zip") for p in seen)
    assert any(p.endswith("20261124161500.gkg.csv.zip") for p in seen)


def test_discover_uses_gkg_when_doc_rate_limited(monkeypatch):
    monkeypatch.setattr(news, "_now", lambda: NOW)
    monkeypatch.setattr(gkg, "_now", lambda: NOW)
    zip_payload = _zip_bytes(NHL_ROW + "\n")
    lastupdate = (
        "200 bbb http://data.gdeltproject.org/gdeltv2/20261124161500.gkg.csv.zip\n"
    ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "api.gdeltproject.org":
            return httpx.Response(
                429, headers={"Content-Type": "text/plain"},
                stream=httpx.ByteStream(b"rate limited"))
        if host == gkg.GDELT_DATA_HOST:
            if request.url.path.endswith("lastupdate.txt"):
                return httpx.Response(200, stream=httpx.ByteStream(lastupdate))
            return httpx.Response(200, stream=httpx.ByteStream(zip_payload))
        raise AssertionError(f"unexpected host {host}")

    with httpx.Client(transport=httpx.MockTransport(handler),
                      follow_redirects=False) as client:
        receipt = runner.discover(NOW, sport="icehockey_nhl", client=client)
    assert receipt["source_status"] == "OK"
    assert receipt["source_code"] == "SOURCE_FETCH_OK"
    assert receipt["acquisition_path"] == "GDELT_GKG_DUMP_FALLBACK"
    assert receipt["fallback_status"] == "RECOVERED"
    assert receipt["attempt_count"] == 2
    assert receipt["articles"][0]["title"].startswith("Winnipeg Jets")
    assert receipt["retry_deferred"] is False
    assert receipt["can_execute"] is False


def test_discover_preserves_doc_failure_when_gkg_also_empty(monkeypatch):
    monkeypatch.setattr(news, "_now", lambda: NOW)
    monkeypatch.setattr(gkg, "_now", lambda: NOW)
    lastupdate = (
        "200 bbb http://data.gdeltproject.org/gdeltv2/20261124161500.gkg.csv.zip\n"
    ).encode()
    empty_zip = _zip_bytes(NFL_NOISE + "\n")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.gdeltproject.org":
            return httpx.Response(429, stream=httpx.ByteStream(b"nope"))
        if request.url.path.endswith("lastupdate.txt"):
            return httpx.Response(200, stream=httpx.ByteStream(lastupdate))
        return httpx.Response(200, stream=httpx.ByteStream(empty_zip))

    with httpx.Client(transport=httpx.MockTransport(handler),
                      follow_redirects=False) as client:
        receipt = runner.discover(NOW, sport="basketball_nba", client=client)
    assert receipt["source_status"] == "BLOCKED"
    # DOC native failure remains the authoritative source_code; GKG outcome is
    # recorded separately so operators do not lose the 429/timeout evidence.
    assert receipt["source_code"] == "SOURCE_RATE_LIMITED"
    assert receipt["acquisition_path"] == "GDELT_DOC"
    assert receipt["fallback_status"] == "SOURCE_NO_VALID_NEWS"
    assert receipt["retry_deferred"] is True
    assert receipt["attempt_count"] == 2
    assert receipt["articles"] == []


def test_november_active_season_prioritizes_live_leagues():
    active = runner.active_sport_keys(NOW)
    assert "basketball_nba" in active
    assert "americanfootball_nfl" in active
    assert "icehockey_nhl" in active
    assert "baseball_mlb" not in active
    assert "basketball_wnba" not in active
    # Four daily slots over two days sample active sports, not the full 13.
    start = datetime(2026, 11, 24, 0, 30, tzinfo=timezone.utc)
    sampled = [runner.selection(start + timedelta(hours=6 * i))[0] for i in range(8)]
    assert set(sampled).issubset(set(active))
    assert "basketball_nba" in sampled or "americanfootball_nfl" in sampled


def test_all_inventory_sports_still_have_queries():
    assert len(runner.SPORT_QUERIES) == 13
    assert {news.normalize_sport(key) for key in runner.SPORT_QUERY_MAP} == set(
        news.WEIGHT_PROFILES)
    for month in range(1, 13):
        keys = runner.active_sport_keys(NOW.replace(month=month, day=15))
        assert keys
        assert set(keys).issubset(set(runner.SPORT_QUERY_MAP))


def test_http_candidates_do_not_starve_later_https_headlines():
    # Codex P2: normalize_articles used to inspect only the first 30 raw rows.
    http_rows = [
        _gkg_row(
            url=f"http://www.espn.com/nba/story/_/id/{i}/http-only",
            title=f"NBA http placeholder {i}",
            stamp="20261124161500",
        )
        for i in range(news.MAX_NEWS_ITEMS)
    ]
    https_row = _gkg_row(
        url="https://www.espn.com/nba/story/_/id/999/valid-https",
        title="NBA valid https after http noise",
    )
    csv = "\n".join(http_rows + [https_row]) + "\n"
    articles = gkg.parse_gkg_articles(csv.encode(), sport_key="basketball_nba",
                                      observed_at=NOW)
    assert len(articles) == 1
    assert articles[0]["source_url"].startswith("https://")
    assert "valid-https" in articles[0]["source_url"]


def test_nba_host_match_does_not_accept_wnba_domain():
    wnba = _gkg_row(
        url="https://www.wnba.com/news/injury-report",
        title="Injury report posted for tonight",
    )
    nba = _gkg_row(
        url="https://www.nba.com/news/injury-report",
        title="Injury report posted for tonight",
    )
    assert gkg.parse_gkg_articles(wnba.encode() + b"\n", sport_key="basketball_nba",
                                  observed_at=NOW) == []
    kept = gkg.parse_gkg_articles(nba.encode() + b"\n", sport_key="basketball_nba",
                                  observed_at=NOW)
    assert len(kept) == 1
    assert kept[0]["source_url"].startswith("https://www.nba.com/")


NCAA_TITLE = "Selection committee releases the latest bracket preview"


@pytest.mark.parametrize("url", [
    "https://www.ncaa.com/news/basketball-men/article/2026-11-24/bracket-preview",
    "https://data.ncaa.com/news/basketball-men/article/x",
    "https://ncaa.com/news/basketball-men/article/x",
    "https://WWW.NCAA.COM/News/Basketball-Men/Article/x",
])
def test_ncaa_com_mens_basketball_path_matches_ncaab(url):
    assert gkg._row_matches_sport("basketball_ncaab", url, NCAA_TITLE)
    kept = gkg.parse_gkg_articles(
        _gkg_row(url=url, title=NCAA_TITLE).encode() + b"\n",
        sport_key="basketball_ncaab", observed_at=NOW)
    assert len(kept) == 1


@pytest.mark.parametrize("url", [
    "https://www.notncaa.com/news/basketball-men/article/x",
    "https://evilncaa.com/news/basketball-men/article/x",
    "https://ncaa.com.evil.com/news/basketball-men/article/x",
    "https://example.org/other?u=ncaa.com/news/basketball-men/article/x",
    "https://example.org/ncaa.com/news/basketball-men/article/x",
    "https://www.ncaa.com/news/basketball-women/article/x",
    "https://www.ncaa.com/news/football/article/x",
    "https://www.ncaa.com/news/basketballmen-x",
    "https://www.ncaa.com/news/basketball-men",
    "https://www.ncaa.com/news/basketball-men/",
    "https://www.ncaa.com/x/news/basketball-men/article/x",
])
def test_ncaa_com_rule_rejects_lookalikes_and_other_paths(url):
    assert not gkg._row_matches_sport("basketball_ncaab", url, NCAA_TITLE)


@pytest.mark.parametrize("sport_key", [
    "americanfootball_ncaaf", "americanfootball_nfl", "basketball_nba",
    "basketball_wnba", "icehockey_nhl", "baseball_mlb", "soccer",
])
def test_ncaa_com_mens_basketball_path_does_not_widen_other_sports(sport_key):
    url = "https://www.ncaa.com/news/basketball-men/article/x"
    assert not gkg._row_matches_sport(sport_key, url, NCAA_TITLE)


@pytest.mark.parametrize("url", [
    "https://www.ncaa.com/news/football/article/2026-11-24/rankings",
    "https://data.ncaa.com/news/football/article/x",
    "https://ncaa.com/news/football/article/x",
    "https://WWW.NCAA.COM/News/Football/Article/x",
])
def test_ncaa_com_football_path_matches_ncaaf(url):
    assert gkg._row_matches_sport("americanfootball_ncaaf", url, NCAA_TITLE)
    kept = gkg.parse_gkg_articles(
        _gkg_row(url=url, title=NCAA_TITLE).encode() + b"\n",
        sport_key="americanfootball_ncaaf", observed_at=NOW)
    assert len(kept) == 1


@pytest.mark.parametrize("url", [
    "https://www.notncaa.com/news/football/article/x",
    "https://evilncaa.com/news/football/article/x",
    "https://ncaa.com.evil.com/news/football/article/x",
    "https://example.org/other?u=ncaa.com/news/football/article/x",
    "https://example.org/ncaa.com/news/football/article/x",
    "https://www.ncaa.com/news/basketball-men/article/x",
    "https://www.ncaa.com/news/basketball-women/article/x",
    "https://www.ncaa.com/news/footballx-x",
    "https://www.ncaa.com/news/football",
    "https://www.ncaa.com/news/football/",
    "https://www.ncaa.com/x/news/football/article/x",
])
def test_ncaa_com_football_rule_rejects_lookalikes_and_other_paths(url):
    assert not gkg._row_matches_sport("americanfootball_ncaaf", url, NCAA_TITLE)


@pytest.mark.parametrize("url", [
    "https://www.ncaa.com/news/football/article/2026-12-17/everything-know-about-2026-fcs-semifinals",
    "https://data.ncaa.com/news/football/article/x",
    "https://www.ncaa.com/news/basketball-men/article/x",
])
def test_ncaa_com_paths_do_not_match_soccer(url):
    assert not gkg._row_matches_sport("soccer", url, NCAA_TITLE)


def test_soccer_generic_football_path_still_matches():
    assert gkg._row_matches_sport("soccer", "https://www.example.org/football/story", NCAA_TITLE)


@pytest.mark.parametrize("sport_key", [
    "basketball_ncaab", "americanfootball_nfl", "basketball_nba",
    "basketball_wnba", "icehockey_nhl", "baseball_mlb",
])
def test_ncaa_com_football_path_does_not_widen_other_sports(sport_key):
    url = "https://www.ncaa.com/news/football/article/x"
    assert not gkg._row_matches_sport(sport_key, url, NCAA_TITLE)


NEUTRAL_TITLE = "Week 12 preview"


@pytest.mark.parametrize("sport_key,url", [
    ("soccer", "https://www.nfl.com/football/story/nfl-week-12-preview"),
    ("soccer", "https://data.nfl.com/football/story/x"),
    ("soccer", "https://www.nba.com/football/story/x"),
    ("soccer", "https://www.espncricinfo.com/soccer/story/x"),
    ("boxing", "https://www.ufc.com/boxing/story/x"),
])
def test_host_owned_sport_rejects_another_sport_path_only_match(sport_key, url):
    assert not gkg._row_matches_sport(sport_key, url, NEUTRAL_TITLE)


def test_host_owned_nfl_path_still_matches_nfl_and_is_not_a_soccer_receipt():
    url = "https://www.nfl.com/football/story/nfl-week-12-preview"
    assert gkg._row_matches_sport("americanfootball_nfl", url, NEUTRAL_TITLE)
    kept = gkg.parse_gkg_articles(
        _gkg_row(url=url, title=NEUTRAL_TITLE).encode() + b"\n",
        sport_key="soccer", observed_at=NOW)
    assert kept == []


def test_generic_host_path_still_matches_and_title_rule_is_unchanged():
    assert gkg._row_matches_sport(
        "soccer", "https://www.example.org/football/story", NEUTRAL_TITLE)
    assert gkg._row_matches_sport(
        "soccer", "https://www.nfl.com/news/story", "Soccer club signs striker")


def test_stream_error_is_not_shadowed_by_http_error(monkeypatch):
    monkeypatch.setattr(gkg, "_now", lambda: NOW)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.StreamError("disconnect")

    with httpx.Client(transport=httpx.MockTransport(handler),
                      follow_redirects=False) as client:
        result = gkg.fetch_gdelt_gkg_news("basketball_nba", client=client, at=NOW)
    assert not result.ok
    assert result.code == "SOURCE_STREAM_ERROR"


def test_discover_timeout_keeps_native_code_and_records_gkg_fallback(monkeypatch):
    monkeypatch.setattr(news, "_now", lambda: NOW)
    monkeypatch.setattr(gkg, "_now", lambda: NOW)
    lastupdate = (
        "200 bbb http://data.gdeltproject.org/gdeltv2/20261124161500.gkg.csv.zip\n"
    ).encode()
    empty_zip = _zip_bytes(NFL_NOISE + "\n")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.gdeltproject.org":
            raise httpx.TimeoutException("doc timeout", request=request)
        if request.url.path.endswith("lastupdate.txt"):
            return httpx.Response(200, stream=httpx.ByteStream(lastupdate))
        return httpx.Response(200, stream=httpx.ByteStream(empty_zip))

    with httpx.Client(transport=httpx.MockTransport(handler),
                      follow_redirects=False) as client:
        receipt = runner.discover(NOW, sport="americanfootball_nfl", client=client)
    assert receipt["source_status"] == "BLOCKED"
    assert receipt["source_code"] == "SOURCE_TIMEOUT"
    assert receipt["article_count"] == 0
    assert receipt["attempt_count"] == 2
    assert receipt["attempts"][1]["source_code"] == "SOURCE_NO_VALID_NEWS"
    assert receipt["fallback_status"] == "SOURCE_NO_VALID_NEWS"
    assert receipt["retry_deferred"] is False
    assert receipt["can_execute"] is False


def test_discover_doc_http_200_with_zero_articles_is_blocked(monkeypatch):
    monkeypatch.setattr(news, "_now", lambda: NOW)
    seen_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        return httpx.Response(
            200, headers={"Content-Type": "application/json"},
            stream=httpx.ByteStream(b'{"articles": []}'))

    with httpx.Client(transport=httpx.MockTransport(handler),
                      follow_redirects=False) as client:
        receipt = runner.discover(NOW, sport="basketball_nba", client=client)
    assert seen_hosts == ["api.gdeltproject.org"]
    assert receipt["source_status"] == "BLOCKED"
    assert receipt["source_code"] == "SOURCE_NO_VALID_NEWS"
    assert receipt["article_count"] == 0
    assert receipt["attempt_count"] == 1
    assert receipt["acquisition_path"] == "GDELT_DOC"
    assert receipt["retry_deferred"] is False
    assert receipt["can_execute"] is False


def test_discover_rejects_ok_result_with_zero_articles(monkeypatch):
    monkeypatch.setattr(news, "_now", lambda: NOW)
    fake = SimpleNamespace(
        ok=True, code="SOURCE_FETCH_OK", data={"articles": []},
        observed_at=NOW.isoformat(), status=200, retry_after_seconds=None,
    )
    monkeypatch.setattr(runner, "fetch_gdelt_news", lambda *a, **k: fake)
    receipt = runner.discover(NOW, sport="basketball_nba")
    assert receipt["source_status"] == "BLOCKED"
    assert receipt["source_code"] == "SOURCE_NO_VALID_NEWS"
    assert receipt["article_count"] == 0
    assert receipt["attempt_count"] == 1


_HEALTH_STEPS = {
    "wow-v17-scout-source-refresh.yml": (
        "refresh", "Report public news acquisition health (nonblocking)",
        "gdelt-public-news/receipt.json"),
    "wow-v17-nightly-multiscout.yml": (
        "nightly-discovery", "Report same-run news acquisition health (nonblocking)",
        "wow-multiscout/public-gdelt-receipt.json"),
}


def _health_step(workflow_name: str):
    import yaml
    job, name, _ = _HEALTH_STEPS[workflow_name]
    path = Path(__file__).resolve().parents[2] / ".github/workflows" / workflow_name
    steps = yaml.safe_load(path.read_text())["jobs"][job]["steps"]
    return next(step for step in steps if step.get("name") == name)


@pytest.mark.parametrize("workflow_name", list(_HEALTH_STEPS))
def test_workflow_health_step_makes_source_failure_visible(tmp_path, workflow_name):
    step = _health_step(workflow_name)
    assert step["continue-on-error"] is True
    script = step["run"].split("python - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    receipt_path = tmp_path / _HEALTH_STEPS[workflow_name][2]
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    base = {"sport_key": "basketball_nba",
            "selection_policy": "ACTIVE_SEASON_ROTATION"}

    def run(receipt: dict) -> subprocess.CompletedProcess[str]:
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        env = {**os.environ, "RUNNER_TEMP": str(tmp_path)}
        return subprocess.run(
            [sys.executable, "-c", script], env=env,
            capture_output=True, text=True, timeout=20, check=False,
        )

    for status, code in (("BLOCKED", "SOURCE_RATE_LIMITED"),
                         ("BLOCKED", "SOURCE_TIMEOUT"),
                         ("OK", "SOURCE_FETCH_OK")):
        result = run({**base, "source_status": status, "source_code": code,
                      "articles": []})
        assert result.returncode == 1
        assert f"WOW_NEWS_SOURCE_STATUS={status} code={code}" in result.stdout
        assert "articles=0" in result.stdout
        assert "::warning title=WOW News Feed Degraded" in result.stdout

    healthy = run({**base, "source_status": "OK", "source_code": "SOURCE_FETCH_OK",
                   "articles": [{"title": "ok"}]})
    assert healthy.returncode == 0
    assert "::warning" not in healthy.stdout



@pytest.mark.parametrize("malformed_articles", [None, "not-an-article-list", {"title": "fake"}, 7])
def test_discover_rejects_malformed_truthy_article_payload(monkeypatch, malformed_articles):
    monkeypatch.setattr(news, "_now", lambda: NOW)
    fake = SimpleNamespace(
        ok=True, code="SOURCE_FETCH_OK", data={"articles": malformed_articles},
        observed_at=NOW.isoformat(), status=200, retry_after_seconds=None,
    )
    monkeypatch.setattr(runner, "fetch_gdelt_news", lambda *a, **k: fake)
    receipt = runner.discover(NOW, sport="basketball_nba")
    assert receipt["source_status"] == "BLOCKED"
    assert receipt["source_code"] == "SOURCE_NO_VALID_NEWS"
    assert receipt["articles"] == []
    assert receipt["article_count"] == 0
    assert receipt["attempt_count"] == 1
    assert receipt["can_execute"] is False


def test_discover_rejects_malformed_gkg_fallback_article_payload(monkeypatch):
    monkeypatch.setattr(news, "_now", lambda: NOW)
    doc = SimpleNamespace(
        ok=False, code="SOURCE_TIMEOUT", data={},
        observed_at=NOW.isoformat(), status=None, retry_after_seconds=None,
    )
    fallback = SimpleNamespace(
        ok=True, code="SOURCE_FETCH_OK", data={"articles": "not-a-list"},
        observed_at=NOW.isoformat(), status=200, retry_after_seconds=None,
    )
    monkeypatch.setattr(runner, "fetch_gdelt_news", lambda *a, **k: doc)
    monkeypatch.setattr(runner, "fetch_gdelt_gkg_news", lambda *a, **k: fallback)
    receipt = runner.discover(NOW, sport="basketball_nba")
    assert receipt["source_status"] == "BLOCKED"
    assert receipt["source_code"] == "SOURCE_NO_VALID_NEWS"
    assert receipt["articles"] == []
    assert receipt["article_count"] == 0
    assert receipt["attempt_count"] == 2
    assert receipt["attempts"][0]["source_code"] == "SOURCE_TIMEOUT"
    assert receipt["attempts"][1]["source_code"] == "SOURCE_FETCH_OK"
    assert receipt["acquisition_path"] == "GDELT_GKG_DUMP_FALLBACK"
    assert receipt["fallback_status"] == "SOURCE_NO_VALID_NEWS"
    assert receipt["can_execute"] is False

def test_partial_gkg_recovery_survives_later_slice_timeout(monkeypatch):
    monkeypatch.setattr(gkg, "_now", lambda: NOW)
    zip_payload = _zip_bytes(NBA_ROW + "\n")
    lastupdate = (
        "200 bbb http://data.gdeltproject.org/gdeltv2/20261124161500.gkg.csv.zip\n"
        "200 ccc http://data.gdeltproject.org/gdeltv2/20261124160000.gkg.csv.zip\n"
    ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("lastupdate.txt"):
            return httpx.Response(200, stream=httpx.ByteStream(lastupdate))
        if path.endswith("20261124161500.gkg.csv.zip"):
            return httpx.Response(200, stream=httpx.ByteStream(zip_payload))
        if path.endswith("20261124160000.gkg.csv.zip"):
            raise httpx.TimeoutException("slice timeout", request=request)
        return httpx.Response(404, stream=httpx.ByteStream(b""))

    with httpx.Client(transport=httpx.MockTransport(handler),
                      follow_redirects=False) as client:
        result = gkg.fetch_gdelt_gkg_news("basketball_nba", client=client, at=NOW)
    assert result.ok and result.code == "SOURCE_FETCH_OK"
    assert result.data["articles"][0]["title"].startswith("Spurs rule")
    assert "SOURCE_TIMEOUT" in (result.data.get("later_slice_errors") or [])
