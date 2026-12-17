"""Regression tests for the three-state V17 artifact chain.

Declaration, runtime resolution and governed promotion are separate facts.  The
probe is bounded to the HTTP health boundary, so these tests also pin the call
budget: scoring-path health must never touch the database.
"""
from __future__ import annotations

import sys
import threading
import time
import types
from datetime import timedelta

import pytest

from v17 import team_event_artifact_chain as chain
from v17.team_event_artifact_chain import (
    DECLARED,
    NOT_DECLARED,
    PROMOTION_PROVEN,
    PROBE_BUDGET_EXHAUSTED,
    PROBE_CLIENT_UNAVAILABLE,
    PROBE_DISABLED,
    PROBE_FAILED,
    PROBE_NOT_PROBED,
    PROBE_PROBED,
    PROBE_WORKER_STUCK,
    RESOLVED_AT_RUNTIME,
)
from v17.team_event_capability_manifest import EXPECTED_TEAM_EVENT_SPORTS


class _Executable:
    def __init__(self, data):
        self._data = data

    def execute(self):
        return types.SimpleNamespace(data=self._data)


class _RpcClient:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def rpc(self, name, params=None):
        self.calls.append((name, params))
        value = self.routes[name]
        return _Executable(value(params) if callable(value) else value)


class _ExplodingClient:
    def rpc(self, *args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("artifact chain performed IO where none is allowed")

    def table(self, *args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("artifact chain performed IO where none is allowed")


@pytest.fixture(autouse=True)
def _isolated_chain_cache(monkeypatch):
    monkeypatch.delenv(chain.ENV_PROBE_ENABLED, raising=False)
    monkeypatch.delenv(chain.ENV_TTL_SECONDS, raising=False)
    monkeypatch.delenv(chain.ENV_PROBE_BUDGET_SECONDS, raising=False)
    monkeypatch.delenv(chain.ENV_STUCK_AFTER_SECONDS, raising=False)
    chain.reset_artifact_chain_cache()
    chain._PROBE_STATE["workers"] = []
    yield
    for worker in list(chain._PROBE_STATE["workers"]):
        worker["thread"].join(2.0)
    chain._PROBE_STATE["workers"] = []
    chain.reset_artifact_chain_cache()


def test_declared_chains_are_reported_without_probing():
    snapshot = chain.artifact_chain_snapshot()

    assert set(snapshot) == set(EXPECTED_TEAM_EVENT_SPORTS)
    for sport in ("MLB", "NFL", "NBA", "NCAAF"):
        assert snapshot[sport]["status"] == DECLARED
        assert snapshot[sport]["probe_state"] == PROBE_NOT_PROBED
        assert snapshot[sport]["resolver"]
    for sport in ("WNBA", "NHL", "SOCCER", "TENNIS", "MMA"):
        assert snapshot[sport]["status"] == NOT_DECLARED
    assert all(row["can_execute"] is False for row in snapshot.values())


def test_scoring_path_snapshot_never_touches_the_database(monkeypatch):
    def _forbidden():
        raise AssertionError("scoring path requested a database client")

    monkeypatch.setattr(chain, "_production_client", _forbidden)

    snapshot = chain.artifact_chain_snapshot(refresh=False)

    assert snapshot["MLB"]["probe_state"] == PROBE_NOT_PROBED
    assert snapshot["NFL"]["status"] == DECLARED


def test_mlb_resolver_reads_the_governed_registry_row(monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "mlb_event_specialist_v16",
        types.SimpleNamespace(FEATURE_SCHEMA_VERSION="MLB_PREGAME_FEATURES_V1"),
    )
    from v17.mlb_event_bridge_repair import resolve_mlb_certified_artifact

    client = _RpcClient(
        {
            "wow_mlb_event_certified_model_artifact": {
                "ok": True,
                "lifecycle_state": "CHAMPION",
                "model_artifact_version": "MLB_V16_CHAMPION",
            }
        }
    )

    artifact = resolve_mlb_certified_artifact(client)

    assert artifact["model_artifact_version"] == "MLB_V16_CHAMPION"
    assert client.calls == [
        (
            "wow_mlb_event_certified_model_artifact",
            {"p_feature_schema_version": "MLB_PREGAME_FEATURES_V1"},
        )
    ]
    assert resolve_mlb_certified_artifact(
        _RpcClient({"wow_mlb_event_certified_model_artifact": {"ok": True, "lifecycle_state": "RETIRED"}})
    ) is None
    assert resolve_mlb_certified_artifact(
        _RpcClient({"wow_mlb_event_certified_model_artifact": {"ok": False}})
    ) is None


def test_mlb_champion_is_promotion_proven_and_prospective_is_resolved(monkeypatch):
    monkeypatch.setattr(
        "v17.mlb_event_bridge_repair.resolve_mlb_certified_artifact",
        lambda client: {
            "lifecycle_state": "CHAMPION",
            "model_artifact_version": "MLB_V16_CHAMPION",
        },
    )
    promoted = chain.artifact_chain_snapshot(refresh=True, client=object(), ttl_seconds=60)
    assert promoted["MLB"]["status"] == PROMOTION_PROVEN
    assert promoted["MLB"]["probe_state"] == PROBE_PROBED
    assert promoted["MLB"]["artifact_version"] == "MLB_V16_CHAMPION"

    chain.reset_artifact_chain_cache()
    monkeypatch.setattr(
        "v17.mlb_event_bridge_repair.resolve_mlb_certified_artifact",
        lambda client: {
            "lifecycle_state": "PROSPECTIVE_CERTIFIED",
            "model_artifact_version": "MLB_V16_PROSPECTIVE",
        },
    )
    resolved = chain.artifact_chain_snapshot(refresh=True, client=object(), ttl_seconds=60)
    assert resolved["MLB"]["status"] == RESOLVED_AT_RUNTIME
    assert resolved["MLB"]["lifecycle_state"] == "PROSPECTIVE_CERTIFIED"


def test_ncaaf_distinguishes_resolved_artifact_from_promoted_champion(monkeypatch):
    import ncaaf_fitted_provider

    monkeypatch.setattr(
        ncaaf_fitted_provider,
        "resolve_certified_artifact",
        lambda client, *, feature_schema_version: types.SimpleNamespace(
            lifecycle_state="PROSPECTIVE_CERTIFIED",
            model_artifact_version="NCAAF_V1_PROSPECTIVE",
        ),
    )
    resolved = chain.artifact_chain_snapshot(refresh=True, client=object(), ttl_seconds=60)
    assert resolved["NCAAF"]["status"] == RESOLVED_AT_RUNTIME

    chain.reset_artifact_chain_cache()
    monkeypatch.setattr(
        ncaaf_fitted_provider,
        "resolve_certified_artifact",
        lambda client, *, feature_schema_version: types.SimpleNamespace(
            lifecycle_state="CHAMPION",
            model_artifact_version="NCAAF_V1_CHAMPION",
        ),
    )
    promoted = chain.artifact_chain_snapshot(refresh=True, client=object(), ttl_seconds=60)
    assert promoted["NCAAF"]["status"] == PROMOTION_PROVEN
    assert promoted["NCAAF"]["lifecycle_state"] == "CHAMPION"


def test_nfl_and_nba_champion_resolvers_prove_promotion(monkeypatch):
    import nfl_event_model_v17
    import v17.fitted_team_event_certification as certification
    import v17.nba_current_pregame_scorer as nba

    monkeypatch.setattr(
        nfl_event_model_v17,
        "load_champion_model",
        lambda client: types.SimpleNamespace(model_artifact_version="NFL_V17_CHAMPION"),
    )
    monkeypatch.setattr(
        certification,
        "resolve_certification",
        lambda client, *, sport, league_scope=None: types.SimpleNamespace(
            sport=sport, model_version="NBA_V1"
        ),
    )
    monkeypatch.setattr(
        nba,
        "resolve_nba_champion_artifact",
        lambda client, cert: {"model_artifact_version": "NBA_V1_CHAMPION"},
    )

    snapshot = chain.artifact_chain_snapshot(refresh=True, client=object(), ttl_seconds=60)

    assert snapshot["NFL"]["status"] == PROMOTION_PROVEN
    assert snapshot["NFL"]["artifact_version"] == "NFL_V17_CHAMPION"
    assert snapshot["NBA"]["status"] == PROMOTION_PROVEN
    assert snapshot["NBA"]["artifact_version"] == "NBA_V1_CHAMPION"


def test_probe_budget_is_one_call_per_sport_per_ttl():
    calls = []

    def _counting(sport):
        def probe(client):
            calls.append(sport)
            return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

        return probe

    probes = {"MLB": _counting("MLB"), "NFL": _counting("NFL")}
    now = [1000.0]

    chain.artifact_chain_snapshot(
        refresh=True, client=object(), probes=probes, ttl_seconds=300, clock=lambda: now[0]
    )
    assert calls == ["MLB", "NFL"]

    chain.artifact_chain_snapshot(
        refresh=True, client=object(), probes=probes, ttl_seconds=300, clock=lambda: now[0] + 299
    )
    assert calls == ["MLB", "NFL"]

    now[0] += 301
    snapshot = chain.artifact_chain_snapshot(
        refresh=True, client=object(), probes=probes, ttl_seconds=300, clock=lambda: now[0]
    )
    assert calls == ["MLB", "NFL", "MLB", "NFL"]
    assert snapshot["MLB"]["status"] == PROMOTION_PROVEN


def test_failed_probe_stays_declared_and_never_raises():
    def _broken(client):
        raise RuntimeError("registry down")

    snapshot = chain.artifact_chain_snapshot(
        refresh=True, client=object(), probes={"NBA": _broken}, ttl_seconds=60
    )

    assert snapshot["NBA"]["status"] == DECLARED
    assert snapshot["NBA"]["probe_state"] == PROBE_FAILED
    assert snapshot["NBA"]["probe_error"] == "RuntimeError"
    assert snapshot["NBA"]["can_execute"] is False
    assert snapshot["MLB"]["status"] == DECLARED


def test_missing_client_is_reported_without_probing(monkeypatch):
    monkeypatch.setattr(chain, "_production_client", lambda: None)

    snapshot = chain.artifact_chain_snapshot(refresh=True, ttl_seconds=300)

    assert snapshot["MLB"]["status"] == DECLARED
    assert snapshot["MLB"]["probe_state"] == PROBE_CLIENT_UNAVAILABLE


def test_probing_can_be_disabled(monkeypatch):
    def _forbidden(*args, **kwargs):
        raise AssertionError("probing was disabled but a probe ran")

    snapshot = chain.artifact_chain_snapshot(
        refresh=True, client=object(), probes={"MLB": _forbidden}, ttl_seconds=0
    )

    assert snapshot["MLB"]["status"] == DECLARED
    assert snapshot["MLB"]["probe_state"] == PROBE_DISABLED

    monkeypatch.setenv(chain.ENV_PROBE_ENABLED, "0")
    chain.reset_artifact_chain_cache()
    disabled = chain.artifact_chain_snapshot(refresh=True, client=object(), ttl_seconds=300)
    assert disabled["NFL"]["probe_state"] == PROBE_DISABLED


def test_probe_budget_stops_probing_and_keeps_the_last_good_snapshot():
    chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={
            "MLB": lambda client: chain._evidence(PROMOTION_PROVEN, PROBE_PROBED),
            "NFL": lambda client: chain._evidence(PROMOTION_PROVEN, PROBE_PROBED),
        },
        ttl_seconds=300,
        clock=lambda: 1000.0,
    )

    release = threading.Event()
    started = threading.Event()
    calls = []

    def _overrunning(client):
        calls.append("MLB")
        started.set()
        release.wait(10)
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    def _second(client):
        calls.append("NFL")
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    began = time.monotonic()
    snapshot = chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={"MLB": _overrunning, "NFL": _second},
        ttl_seconds=300,
        probe_budget_seconds=0.2,
        clock=lambda: 1301.0,
    )
    elapsed = time.monotonic() - began
    release.set()

    assert started.is_set()
    # Health waited for the budget, not for the stuck resolver.
    assert elapsed < 2.0
    # Probing stopped: the second sport was never called.
    assert "NFL" not in calls
    # The last good resolution is kept and labelled honestly.
    assert snapshot["MLB"]["status"] == PROMOTION_PROVEN
    assert snapshot["MLB"]["probe_state"] == PROBE_BUDGET_EXHAUSTED
    assert snapshot["MLB"]["stale"] is True
    assert snapshot["NFL"]["status"] == PROMOTION_PROVEN
    assert snapshot["NFL"]["probe_state"] == PROBE_BUDGET_EXHAUSTED
    assert snapshot["NFL"]["stale"] is True


def test_budget_exhaustion_without_prior_snapshot_reports_declared():
    release = threading.Event()

    def _overrunning(client):
        release.wait(10)
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    began = time.monotonic()
    snapshot = chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={"MLB": _overrunning},
        ttl_seconds=60,
        probe_budget_seconds=0.1,
    )
    elapsed = time.monotonic() - began
    release.set()

    assert elapsed < 2.0
    assert snapshot["MLB"]["status"] == DECLARED
    assert snapshot["MLB"]["probe_state"] == PROBE_BUDGET_EXHAUSTED
    assert snapshot["MLB"]["stale"] is False
    assert snapshot["MLB"]["can_execute"] is False


def test_inflight_worker_is_not_stacked_by_the_next_refresh():
    release = threading.Event()

    def _overrunning(client):
        release.wait(10)
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={"MLB": _overrunning},
        ttl_seconds=300,
        probe_budget_seconds=0.1,
        clock=lambda: 1000.0,
    )

    calls = []

    def _second(client):
        calls.append("called")
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    snapshot = chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={"MLB": _second},
        ttl_seconds=300,
        probe_budget_seconds=1.0,
        clock=lambda: 2000.0,
    )
    release.set()

    assert calls == []
    assert snapshot["MLB"]["probe_state"] == PROBE_BUDGET_EXHAUSTED


def test_freshness_is_derived_from_probe_state_and_probed_at(monkeypatch):
    def _proven(client):
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    snapshot = chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={sport: _proven for sport in ("MLB", "NFL", "NBA", "NCAAF")},
        ttl_seconds=300,
        clock=lambda: 1000.0,
    )

    assert snapshot["MLB"]["probe_state"] == PROBE_PROBED
    assert snapshot["MLB"]["fresh"] is True
    assert snapshot["MLB"]["probe_age_seconds"] is not None
    # Never probed: neither fresh nor stale.
    assert snapshot["WNBA"]["fresh"] is False
    assert snapshot["WNBA"]["probe_age_seconds"] is None
    assert snapshot["WNBA"]["stale"] is False

    # Inside the TTL window but past it: the derived flag, not the raw state,
    # is what a consumer reads.
    later = chain._utcnow() + timedelta(seconds=301)
    monkeypatch.setattr(chain, "_utcnow", lambda: later)
    aged = chain.artifact_chain_snapshot()

    assert aged["MLB"]["probe_state"] == PROBE_PROBED
    assert aged["MLB"]["fresh"] is False
    assert aged["MLB"]["probe_age_seconds"] >= 300

    summary = chain.artifact_chain_probe_summary(aged)
    assert summary["fresh_count"] == 0
    assert summary["all_fresh"] is False
    assert summary["can_execute"] is False


def test_health_carries_freshness_and_a_probe_summary():
    def _proven(client):
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={sport: _proven for sport in ("MLB", "NFL", "NBA", "NCAAF")},
        ttl_seconds=300,
        clock=lambda: 1000.0,
    )

    from v17.team_event_bridge_runtime import team_event_bridge_health

    health = team_event_bridge_health()
    assert health["MLB"]["artifact_chain_resolution"]["fresh"] is True
    assert health["MLB"]["artifact_chain_resolution"]["probe_age_seconds"] is not None
    assert health["WNBA"]["artifact_chain_resolution"]["fresh"] is False
    assert health["MLB"]["artifact_chain_resolution"]["can_execute"] is False

    summary = chain.artifact_chain_probe_summary()
    assert summary["fresh_count"] == 4
    # The snapshot size is already team_event_bridge_summary.cataloged; the
    # summary must not restate it.
    assert "sports" not in summary
    assert summary["all_fresh"] is True
    assert summary["probe_counts"][PROBE_PROBED] == 4
    assert summary["ttl_seconds"] == 300
    assert summary["oldest_probe_age_seconds"] is not None
    assert summary["can_execute"] is False


def test_stuck_probe_worker_is_reported_as_stuck_not_as_a_budget_expiry():
    chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={"MLB": lambda client: chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)},
        ttl_seconds=300,
        clock=lambda: 1000.0,
    )

    first_release = threading.Event()
    first_started = threading.Event()

    def _hangs(client):
        first_started.set()
        first_release.wait(10)
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    # One overrun is an ordinary budget expiry, not a hang.
    transient = chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={"MLB": _hangs},
        ttl_seconds=300,
        probe_budget_seconds=0.1,
        clock=lambda: 1301.0,
    )
    assert first_started.wait(2.0)
    assert transient["MLB"]["probe_state"] == PROBE_BUDGET_EXHAUSTED
    assert transient["MLB"]["probe_worker_age_seconds"] is None

    # The worker is still alive past the stuck threshold: that is a hang, and
    # the row must say so instead of repeating the transient state forever.
    time.sleep(0.02)
    second_release = threading.Event()
    replacement_calls = []

    def _also_hangs(client):
        replacement_calls.append("MLB")
        second_release.wait(10)
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    stuck = chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={"MLB": _also_hangs},
        ttl_seconds=300,
        probe_budget_seconds=0.1,
        stuck_after_seconds=0.01,
        clock=lambda: 1600.0,
    )
    first_release.set()
    second_release.set()

    assert stuck["MLB"]["status"] == PROMOTION_PROVEN
    assert stuck["MLB"]["probe_state"] == PROBE_WORKER_STUCK
    assert stuck["MLB"]["stale"] is True
    assert stuck["MLB"]["probe_worker_age_seconds"] >= 0.01
    assert stuck["MLB"]["can_execute"] is False
    # Reporting the hang does not end probing: a replacement was started.
    assert replacement_calls == ["MLB"]


def test_stuck_probe_worker_is_replaced_so_probing_recovers():
    release = threading.Event()

    def _hangs(client):
        release.wait(10)
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={"MLB": _hangs},
        ttl_seconds=300,
        probe_budget_seconds=0.1,
        clock=lambda: 1000.0,
    )
    time.sleep(0.02)
    calls = []

    def _recovers(client):
        calls.append("MLB")
        return chain._evidence(
            PROMOTION_PROVEN, PROBE_PROBED, lifecycle_state="CHAMPION"
        )

    snapshot = chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={"MLB": _recovers},
        ttl_seconds=300,
        probe_budget_seconds=1.0,
        stuck_after_seconds=0.01,
        clock=lambda: 1301.0,
    )
    release.set()

    assert calls == ["MLB"]
    assert snapshot["MLB"]["status"] == PROMOTION_PROVEN
    assert snapshot["MLB"]["probe_state"] == PROBE_PROBED
    assert snapshot["MLB"]["stale"] is False
    assert snapshot["MLB"]["probe_worker_age_seconds"] is None
    assert snapshot["MLB"]["can_execute"] is False


def test_stuck_probe_workers_never_accumulate_past_the_cap():
    release = threading.Event()

    def _hangs(client):
        release.wait(10)
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    snapshot = {}
    for tick in range(6):
        snapshot = chain.artifact_chain_snapshot(
            refresh=True,
            client=object(),
            probes={"MLB": _hangs},
            ttl_seconds=60,
            probe_budget_seconds=0.05,
            stuck_after_seconds=0.0,
            clock=lambda: 1000.0 + tick * 100,
        )
        time.sleep(0.01)

    alive = [
        worker
        for worker in chain._PROBE_STATE["workers"]
        if worker["thread"].is_alive()
    ]
    release.set()

    assert len(alive) <= chain.MAX_LIVE_PROBE_WORKERS
    assert snapshot["MLB"]["probe_state"] == PROBE_WORKER_STUCK
    assert all(row["can_execute"] is False for row in snapshot.values())


def test_health_rows_expose_the_chain_and_stay_non_executable():
    from v17.team_event_bridge_runtime import team_event_bridge_health

    health = team_event_bridge_health()

    for sport in EXPECTED_TEAM_EVENT_SPORTS:
        row = health[sport]
        assert row["artifact_chain_status"] in {NOT_DECLARED, DECLARED}
        assert row["artifact_chain_resolution"]["stale"] is False
        assert row["artifact_chain_resolution"]["can_execute"] is False
        assert row["can_execute"] is False
        assert row["probability_publishable"] is False


def test_health_and_readiness_carry_stale_for_a_reused_snapshot():
    chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={"MLB": lambda client: chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)},
        ttl_seconds=300,
        clock=lambda: 1000.0,
    )

    release = threading.Event()

    def _overrunning(client):
        release.wait(10)
        return chain._evidence(PROMOTION_PROVEN, PROBE_PROBED)

    exhausted = chain.artifact_chain_snapshot(
        refresh=True,
        client=object(),
        probes={"MLB": _overrunning},
        ttl_seconds=300,
        probe_budget_seconds=0.1,
        clock=lambda: 1301.0,
    )
    release.set()

    assert exhausted["MLB"]["stale"] is True

    from v17.all_sport_capability_readiness import _readiness
    from v17.team_event_bridge_runtime import team_event_bridge_health

    health = team_event_bridge_health()["MLB"]
    assert health["artifact_chain_status"] == PROMOTION_PROVEN
    assert health["artifact_chain_resolution"]["probe_state"] == PROBE_BUDGET_EXHAUSTED
    assert health["artifact_chain_resolution"]["stale"] is True

    readiness = _readiness("MLB", health)
    assert readiness["artifact_chain_status"] == PROMOTION_PROVEN
    assert readiness["artifact_chain_resolution"]["probe_state"] == PROBE_BUDGET_EXHAUSTED
    assert readiness["artifact_chain_resolution"]["stale"] is True
    assert readiness["can_execute"] is False


def test_readiness_reports_chain_state_without_changing_outcomes():
    from v17.all_sport_capability_readiness import _readiness

    base = {
        "registered": True,
        "scorer_resolvable": True,
        "model_artifact_present": True,
        "certification_status": "CERTIFIED",
    }
    declared = _readiness("MLB", {**base, "artifact_chain_status": DECLARED})
    proven = _readiness(
        "MLB",
        {
            **base,
            "artifact_chain_status": PROMOTION_PROVEN,
            "artifact_chain_resolution": {
                "probe_state": PROBE_PROBED,
                "artifact_version": "MLB_V16_CHAMPION",
                "can_execute": False,
            },
        },
    )
    absent = _readiness("WNBA", {"registered": False})

    assert declared["artifact_chain_status"] == DECLARED
    assert proven["artifact_chain_status"] == PROMOTION_PROVEN
    assert proven["artifact_chain_resolution"]["probe_state"] == PROBE_PROBED
    assert absent["artifact_chain_status"] == NOT_DECLARED
    # Chain state is diagnostic: outcomes and execution are unchanged.
    assert proven["model_capability_ready"] == declared["model_capability_ready"]
    assert proven["readiness_blockers"] == declared["readiness_blockers"]
    assert proven["can_execute"] is False
