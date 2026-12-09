from __future__ import annotations

import json
import re
from types import SimpleNamespace

import httpx
from postgrest import SyncPostgrestClient

import v17.spread_margin_replay as replay
from v17.spread_margin_challenger import SpreadChallengerUnavailable


class _FakeQuery:
    def __init__(self, table: str, rows: list[dict], order_log: list[tuple[str, str]], request_log: list[dict] | None = None):
        self._table = table
        self._rows = list(rows)
        self._order_log = order_log
        self._request_log = request_log
        self._order_columns: list[str] = []
        self._start = 0
        self._end = None
        self._gte: tuple[str, object] | None = None
        self._limit: int | None = None
        self._api_cap = 1000
        self._cursor: tuple[str, str] | None = None

    def select(self, _fields: str):
        return self

    def eq(self, _column: str, _value):
        return self

    def order(self, column: str):
        self._order_columns.append(column)
        self._order_log.append((self._table, column))
        return self

    def gte(self, column: str, value):
        self._gte = (column, value)
        return self

    def or_(self, filters: str):
        match = re.fullmatch(
            r'official_event_id\.gt\.("(?:[^"\\]|\\.)*"),and\(official_event_id\.eq\.("(?:[^"\\]|\\.)*"),training_row_id\.gt\.("(?:[^"\\]|\\.)*")\)',
            filters,
        )
        assert match is not None
        event_after, event_equal, identity_after = map(json.loads, match.groups())
        assert event_after == event_equal
        self._cursor = (event_equal, identity_after)
        return self

    def limit(self, count: int):
        self._limit = count
        return self

    def range(self, start: int, end: int):
        self._start = start
        self._end = end
        return self

    def execute(self):
        assert self._order_columns
        ordered = sorted(self._rows, key=lambda row: tuple(str(row.get(c) or "") for c in self._order_columns))
        if self._request_log is not None:
            self._request_log.append({
                "table": self._table,
                "gte": self._gte,
                "cursor": self._cursor,
                "limit": self._limit,
                "range": None if self._end is None else (self._start, self._end),
            })
        if self._gte is not None:
            column, value = self._gte
            ordered = [row for row in ordered if str(row.get(column) or "") >= str(value)]
        if self._cursor is not None:
            ordered = [
                row for row in ordered
                if (str(row.get("official_event_id") or ""), str(row.get("training_row_id") or "")) > self._cursor
            ]
        if self._limit is not None:
            return SimpleNamespace(data=ordered[self._start : self._start + min(self._api_cap, self._limit)])
        end = len(ordered) - 1 if self._end is None else self._end
        return SimpleNamespace(data=ordered[self._start : end + 1])


class _FakeClient:
    def __init__(self, rows_by_table: dict[str, list[dict]]):
        self._rows_by_table = rows_by_table
        self.order_log: list[tuple[str, str]] = []
        self.request_log: list[dict] = []

    def table(self, name: str):
        return _FakeQuery(name, self._rows_by_table[name], self.order_log, self.request_log)


def test_persisted_ncaaf_loaders_page_by_unique_official_event_id(monkeypatch):
    monkeypatch.setattr(replay, "NCAAF_PERSISTED_PAGE_SIZE", 2)
    same_kickoff = "2023-09-09T16:00:00+00:00"
    games = [
        {"official_event_id": event_id, "event_start_time": same_kickoff}
        for event_id in ["401523999", "401523995", "401523998", "401523996", "401523997"]
    ]
    features = [
        {"training_row_id": f"row-{event_id}", "official_event_id": f"NCAAF:{event_id}", "event_start_time": same_kickoff}
        for event_id in ["401523999", "401523995", "401523998", "401523996", "401523997"]
    ]
    client = _FakeClient({
        "wow_ncaaf_training_games": games,
        "wow_d1_training_rows": features,
    })

    loaded_games = replay._load_ncaaf_persisted_game_rows(client)
    loaded_features = replay._load_ncaaf_persisted_feature_rows(client)

    assert [row["official_event_id"] for row in loaded_games] == sorted(row["official_event_id"] for row in games)
    assert [row["official_event_id"] for row in loaded_features] == sorted(row["official_event_id"] for row in features)
    assert len(loaded_games) == len(games)
    assert len(loaded_features) == len(features)
    assert set(client.order_log) == {
        ("wow_ncaaf_training_games", "official_event_id"),
        ("wow_d1_training_rows", "official_event_id"),
        ("wow_d1_training_rows", "training_row_id"),
    }


def test_reference_ncaaf_replay_keeps_chronological_loader_order(monkeypatch):
    monkeypatch.setattr(replay, "PAGE_SIZE", 2)
    client = _FakeClient({
        "wow_ncaaf_training_games": [
            {"official_event_id": "2", "event_start_time": "2024-09-07T18:00:00+00:00"},
            {"official_event_id": "1", "event_start_time": "2024-08-31T18:00:00+00:00"},
        ]
    })

    rows = replay._load_ncaaf_game_rows(client)

    assert [row["official_event_id"] for row in rows] == ["1", "2"]
    assert set(client.order_log) == {("wow_ncaaf_training_games", "event_start_time")}



class ReadTimeout(Exception):
    pass


class _FlakyQuery(_FakeQuery):
    def __init__(self, table, rows, order_log, attempts, request_log=None):
        super().__init__(table, rows, order_log, request_log)
        self._attempts = attempts

    def execute(self):
        self._attempts[self._table] = self._attempts.get(self._table, 0) + 1
        if self._attempts[self._table] == 1:
            raise ReadTimeout("transient")
        return super().execute()


class _FlakyClient(_FakeClient):
    def __init__(self, rows_by_table):
        super().__init__(rows_by_table)
        self.attempts = {}

    def table(self, name: str):
        return _FlakyQuery(name, self._rows_by_table[name], self.order_log, self.attempts, self.request_log)


def test_persisted_ncaaf_loaders_retry_one_transient_read_timeout(monkeypatch):
    monkeypatch.setattr(replay, "NCAAF_PERSISTED_READ_TIMEOUT_BACKOFF_SECONDS", 0.0)
    games = [{"official_event_id": "401", "event_start_time": "2026-09-01T00:00:00+00:00"}]
    features = [{"training_row_id": "row-401", "official_event_id": "NCAAF:401", "event_start_time": "2026-09-01T00:00:00+00:00"}]
    client = _FlakyClient({
        "wow_ncaaf_training_games": games,
        "wow_d1_training_rows": features,
    })

    assert replay._load_ncaaf_persisted_game_rows(client) == games
    assert replay._load_ncaaf_persisted_feature_rows(client) == features
    assert client.attempts == {
        "wow_ncaaf_training_games": 2,
        "wow_d1_training_rows": 3,
    }


def test_read_retry_preserves_non_timeout_failures(monkeypatch):
    monkeypatch.setattr(replay, "NCAAF_PERSISTED_READ_TIMEOUT_BACKOFF_SECONDS", 0.0)

    class OtherFailure(Exception):
        pass

    class BrokenQuery:
        def execute(self):
            raise OtherFailure("no retry")

    try:
        replay._execute_read_with_retry(lambda: BrokenQuery(), retries=2)
    except OtherFailure:
        pass
    else:
        raise AssertionError("non-ReadTimeout failure must propagate unchanged")



def test_persisted_ncaaf_loaders_use_smaller_page_budget_than_shared_replay_default():
    assert replay.NCAAF_PERSISTED_PAGE_SIZE < replay.PAGE_SIZE
    assert replay.NCAAF_PERSISTED_PAGE_SIZE <= 200


def _feature(event_id: str, row_id: str) -> dict:
    return {"training_row_id": row_id, "official_event_id": event_id}


def test_persisted_ncaaf_feature_loader_pages_with_forward_keyset_not_offset(monkeypatch):
    monkeypatch.setattr(replay, "NCAAF_PERSISTED_PAGE_SIZE", 2)
    features = [_feature(f"NCAAF:{1000 + index}", f"row-{index}") for index in range(5)]
    client = _FakeClient({"wow_d1_training_rows": features})

    rows = replay._load_ncaaf_persisted_feature_rows(client)

    assert [row["official_event_id"] for row in rows] == [f"NCAAF:{1000 + index}" for index in range(5)]
    requests = client.request_log
    # No deep OFFSET is ever issued for the feature ledger.
    assert all(request["range"] is None for request in requests)
    assert all(request["limit"] == 2 for request in requests)
    assert requests[0]["gte"] is None
    assert [request["cursor"] for request in requests] == [
        None,
        ("NCAAF:1001", "row-1"),
        ("NCAAF:1003", "row-3"),
        ("NCAAF:1004", "row-4"),
    ]


def test_persisted_ncaaf_feature_loader_reads_a_duplicate_event_run_exactly_once(monkeypatch):
    monkeypatch.setattr(replay, "NCAAF_PERSISTED_PAGE_SIZE", 2)
    features = [
        _feature("NCAAF:1", "row-1"),
        _feature("NCAAF:1", "row-2"),
        _feature("NCAAF:1", "row-3"),
        _feature("NCAAF:2", "row-4"),
        _feature("NCAAF:2", "row-5"),
    ]
    client = _FakeClient({"wow_d1_training_rows": features})

    rows = replay._load_ncaaf_persisted_feature_rows(client)

    assert [row["training_row_id"] for row in rows] == ["row-1", "row-2", "row-3", "row-4", "row-5"]
    assert all(request["limit"] == 2 for request in client.request_log)
    assert client.request_log[1]["cursor"] == ("NCAAF:1", "row-2")


def test_persisted_ncaaf_feature_loader_fails_closed_if_cursor_repeats(monkeypatch):
    monkeypatch.setattr(_FakeQuery, "or_", lambda self, _filters: self)
    features = [_feature("NCAAF:1", f"row-{index}") for index in range(5)]
    client = _FakeClient({"wow_d1_training_rows": features})

    try:
        replay._load_ncaaf_persisted_feature_rows(client)
    except SpreadChallengerUnavailable as exc:
        assert exc.code == "SPREAD_REPLAY_PAGE_CURSOR_STALLED"
    else:
        raise AssertionError("a repeated cursor row must fail closed")


def test_persisted_ncaaf_game_rows_keep_offset_pagination(monkeypatch):
    monkeypatch.setattr(replay, "NCAAF_PERSISTED_PAGE_SIZE", 2)
    games = [
        {"training_game_id": f"g-{index}", "official_event_id": f"{1000 + index}"}
        for index in range(3)
    ]
    client = _FakeClient({"wow_ncaaf_training_games": games})

    rows = replay._load_ncaaf_persisted_game_rows(client)

    assert [row["official_event_id"] for row in rows] == ["1000", "1001", "1002"]
    assert [request["range"] for request in client.request_log] == [(0, 1), (2, 3)]
    assert all(request["gte"] is None for request in client.request_log)

def test_persisted_ncaaf_cursor_crosses_duplicate_run_beyond_api_cap():
    features = [_feature("NCAAF:1", f"row-{idx:05d}") for idx in range(1601)]
    features.append(_feature("NCAAF:2", "row-final"))
    client = _FakeClient({"wow_d1_training_rows": features})

    assert replay._load_ncaaf_persisted_feature_rows(client) == features
    assert all(request["range"] is None for request in client.request_log)
    assert all(request["limit"] == replay.NCAAF_PERSISTED_PAGE_SIZE for request in client.request_log)


def test_persisted_ncaaf_cursor_continues_after_short_nonempty_pages(monkeypatch):
    monkeypatch.setattr(replay, "NCAAF_PERSISTED_PAGE_SIZE", 4)

    class ClampedClient(_FakeClient):
        def table(self, name):
            query = super().table(name)
            query._api_cap = 2
            return query

    features = [_feature("NCAAF:1", f"row-{idx}") for idx in range(5)]
    features.append(_feature("NCAAF:2", "row-final"))
    client = ClampedClient({"wow_d1_training_rows": list(reversed(features))})

    assert replay._load_ncaaf_persisted_feature_rows(client) == features
    assert [request["cursor"] for request in client.request_log] == [
        None, ("NCAAF:1", "row-1"), ("NCAAF:1", "row-3"), ("NCAAF:2", "row-final"),
    ]


def test_persisted_ncaaf_keyset_renders_the_documented_postgrest_logic_tree(monkeypatch):
    """Pin the exact wire form PostgREST is asked to parse for a cursor page.

    The fake client asserts the shape of the logic tree it is handed, but it
    never renders a request, so only the real request builder can prove the
    two-column order and the exact quoted ``or`` expression that reaches
    PostgREST.
    """
    monkeypatch.setattr(replay, "NCAAF_PERSISTED_PAGE_SIZE", 2)
    first_page = [
        {"training_row_id": "869d0037-5ea7-4231-a05c-a329ae01f0be", "official_event_id": "NCAAF:401752665"},
        {"training_row_id": "26486a5f-7878-435e-b30e-45e6a76701be", "official_event_id": "NCAAF:401752665"},
    ]
    pages = [first_page, []]
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=pages[len(sent) - 1])

    client = SyncPostgrestClient(
        "https://example.supabase.co/rest/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    rows = replay._load_ncaaf_persisted_feature_rows(client)

    assert [row["training_row_id"] for row in rows] == [row["training_row_id"] for row in first_page]
    assert len(sent) == 2

    opening, cursor = sent[0].url.params, sent[1].url.params
    # Event key first, immutable row id as the tiebreak, never an OFFSET range.
    assert opening["order"] == "official_event_id.asc,training_row_id.asc"
    assert cursor["order"] == "official_event_id.asc,training_row_id.asc"
    assert opening["limit"] == cursor["limit"] == "2"
    assert "range" not in sent[0].headers and "range" not in sent[1].headers
    assert "or" not in opening

    # Reserved characters are quoted the way PostgREST's URL grammar requires.
    assert cursor["official_event_id"] == "gte.NCAAF:401752665"
    # .or_() supplies the outer parentheses, so the filter text itself must not.
    assert cursor["or"] == (
        '(official_event_id.gt."NCAAF:401752665",'
        'and(official_event_id.eq."NCAAF:401752665",'
        'training_row_id.gt."26486a5f-7878-435e-b30e-45e6a76701be"))'
    )
