from __future__ import annotations

import pytest

from v17 import spread_forward_shadow as shadow
from v17 import spread_margin_replay as replay

VIEW = "wow_ncaaf_spread_forward_feature_identity"
START = "2026-09-20T18:00:00+00:00"


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, client, table):
        self.client, self.table, self.ops = client, table, []

    def select(self, *args):
        self.ops.append(("select", args))
        return self

    def eq(self, *args):
        self.ops.append(("eq", args))
        return self

    def order(self, col, desc=False):
        self.ops.append(("order", (col, desc)))
        return self

    def limit(self, n):
        self.ops.append(("limit", n))
        return self

    def execute(self):
        self.client.calls.append((self.table, self.ops))
        if self.client.error is not None:
            raise self.client.error
        return _Result([self.client.rows[self.table]])


class _Client:
    def __init__(self, error=None):
        self.calls = []
        self.error = error
        self.rows = {
            VIEW: {"official_event_id": "f1", "event_start_time": START},
            "wow_ncaaf_training_games": {"official_event_id": "g1", "event_start_time": START},
        }

    def table(self, name):
        return _Query(self, name)


class _TimeoutError(Exception):
    code = "57014"


def _seed_expired(monkeypatch, fingerprint):
    shadow._clear_forward_context_cache()
    ctx = shadow._ForwardContext(
        artifact=object(),
        settled_events=(),
        latest_training_event=None,
        loaded_at_monotonic=0.0,
        loaded_at_utc="x",
        cache_key=shadow._forward_context_cache_key(),
        source_fingerprint=fingerprint,
    )
    shadow._FORWARD_CONTEXT_CACHE = ctx
    monkeypatch.setattr(shadow, "monotonic", lambda: shadow.FORWARD_CONTEXT_CACHE_TTL_SECONDS + 10.0)
    return ctx


def test_expired_cache_fingerprint_read_is_bounded_and_unchanged_hits(monkeypatch):
    client = _Client()
    monkeypatch.setattr(shadow, "load_ncaaf_forward_context", lambda _c: pytest.fail("rebuild"))
    ctx = _seed_expired(monkeypatch, ("f1", START, "g1", START))

    got, status, _ = shadow._cached_forward_context(client)

    assert status == "HIT_SOURCE_UNCHANGED"
    assert got.artifact is ctx.artifact
    assert [t for t, _ in client.calls] == [VIEW, "wow_ncaaf_training_games"]
    feature_ops = client.calls[0][1]
    assert ("limit", 1) in feature_ops
    assert [o[1] for o in feature_ops if o[0] == "order"] == [
        ("event_start_time", True),
        ("official_event_id", True),
    ]
    shadow._clear_forward_context_cache()


def test_expired_cache_changed_fingerprint_forces_rebuild(monkeypatch):
    client = _Client()
    built = []

    def load(_client):
        built.append(1)
        raise RuntimeError("rebuild")

    monkeypatch.setattr(shadow, "load_ncaaf_forward_context", load)
    _seed_expired(monkeypatch, ("old", "x", "g1", START))

    with pytest.raises(RuntimeError, match="rebuild"):
        shadow._cached_forward_context(client)
    assert built == [1]
    shadow._clear_forward_context_cache()


def test_persistent_57014_propagates_without_hit(monkeypatch):
    client = _Client(error=_TimeoutError("canceling statement due to statement timeout"))
    ctx = _seed_expired(monkeypatch, ("f1", START, "g1", START))
    monkeypatch.setattr(replay, "sleep", lambda _s: None)

    with pytest.raises(_TimeoutError):
        shadow._cached_forward_context(client)
    assert len(client.calls) == 1
    assert shadow._FORWARD_CONTEXT_CACHE is ctx
    shadow._clear_forward_context_cache()


def test_constants_unchanged():
    assert shadow.FORWARD_CONTEXT_CACHE_TTL_SECONDS == 300.0
    assert replay.NCAAF_PERSISTED_READ_TIMEOUT_RETRIES == 2


@pytest.mark.parametrize("stored_id,stored_start,same", [
    ("NCAAF:g1", "2026-09-20T18:00:00+00:00", True),
    ("NCAAF:g1", "2026-09-20T18:00:00Z", True),
    ("NCAAF:g2", "2026-09-20T18:00:00+00:00", False),
    ("NCAAF:g1", "2026-09-27T18:00:00+00:00", False),
])
def test_loaded_and_read_fingerprints_use_one_identity_form(stored_id, stored_start, same):
    """Production stores feature ids as "NCAAF:<id>"; the loaded context drops the prefix."""
    from types import SimpleNamespace

    client = _Client()
    client.rows[VIEW] = {"official_event_id": stored_id, "event_start_time": stored_start}
    loaded = shadow._ncaaf_loaded_source_fingerprint(
        [SimpleNamespace(event_id="g1", event_start_time=START)],
        [{"event_id": "g1", "event_start_time": START}],
    )
    assert (shadow._ncaaf_forward_source_fingerprint(client) == loaded) is same
