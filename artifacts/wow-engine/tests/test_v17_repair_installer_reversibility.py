"""Import-time repair overlays can be removed and reinstalled without leaks.

Audit result (2026-12-26): the module-level installers reached from production
imports are ``initialize_observability`` (which installs the sep21 Daily and
Rundown repairs) in ``api_ncaaf_acceptance.py`` and
``install_nfl_event_aware_player_identity`` in
``v17/nfl_prop_evidence_control_plane.py``.  Each repair now has an explicit
uninstaller so tests or repeated app factories can restore the originals.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_daily_acquisition_repair_installer_is_reversible_and_idempotent():
    from v17 import daily_snapshot_runtime as daily
    from v17.sep21_orchestration_integrity_repair import (
        install_daily_current_acquisition_repair,
        uninstall_daily_current_acquisition_repair,
    )

    flag = "_v17_sep21_current_acquisition_repair_installed"
    attrs = (
        "acquire_daily_prop_snapshots",
        "_prop_manifest_rows",
        "classify_stage_status",
        "run_daily_snapshot",
    )
    was_installed = bool(getattr(daily, flag, False))
    if was_installed:
        assert uninstall_daily_current_acquisition_repair() is True
    try:
        clean = {name: getattr(daily, name) for name in attrs}
        assert install_daily_current_acquisition_repair() is True
        assert install_daily_current_acquisition_repair() is True
        assert bool(getattr(daily, flag, False)) is True
        wrapped = {name: getattr(daily, name) for name in attrs}
        assert all(wrapped[name] is not clean[name] for name in attrs)
        assert uninstall_daily_current_acquisition_repair() is True
        assert uninstall_daily_current_acquisition_repair() is False
        assert all(getattr(daily, name) is clean[name] for name in attrs)
        assert bool(getattr(daily, flag, False)) is False
    finally:
        if bool(getattr(daily, flag, False)):
            uninstall_daily_current_acquisition_repair()
        if was_installed:
            install_daily_current_acquisition_repair()


def test_rundown_quota_repair_installer_is_reversible_and_idempotent(monkeypatch):
    from v17 import cross_sport_discovery_feed as feed
    from v17 import sep21_orchestration_integrity_repair as repair

    flag = "_v17_sep21_rundown_quota_circuit_installed"
    had_flag = hasattr(feed, flag)
    old_flag = getattr(feed, flag, None)

    def isolated_factory(*_args, **_kwargs):
        raise AssertionError("isolated factory must not run")

    # Production observability installs this repair before the quota-aware
    # outer wrapper, so another test can leave the repair installed underneath
    # an outer wrapper that the uninstaller must not clobber. Isolate the
    # installer's own layer here and restore the process state afterward.
    monkeypatch.setattr(feed, "rundown_board_feed", isolated_factory)
    monkeypatch.setattr(repair, "_RUNDOWN_REPAIR_ORIGINAL", None)
    monkeypatch.setattr(repair, "_RUNDOWN_REPAIR_WRAPPER", None)
    setattr(feed, flag, False)

    try:
        original = feed.rundown_board_feed
        assert repair.install_rundown_quota_circuit_repair() is True
        assert repair.install_rundown_quota_circuit_repair() is True
        assert bool(getattr(feed, flag, False)) is True
        assert feed.rundown_board_feed is not original
        assert repair.uninstall_rundown_quota_circuit_repair() is True
        assert repair.uninstall_rundown_quota_circuit_repair() is False
        assert feed.rundown_board_feed is original
        assert bool(getattr(feed, flag, False)) is False
    finally:
        if had_flag:
            setattr(feed, flag, old_flag)
        elif hasattr(feed, flag):
            delattr(feed, flag)


def test_daily_uninstaller_refuses_to_clobber_an_outer_wrapper():
    from v17 import daily_snapshot_runtime as daily
    from v17.sep21_orchestration_integrity_repair import (
        install_daily_current_acquisition_repair,
        uninstall_daily_current_acquisition_repair,
    )

    flag = "_v17_sep21_current_acquisition_repair_installed"
    was_installed = bool(getattr(daily, flag, False))
    if was_installed:
        assert uninstall_daily_current_acquisition_repair() is True
    try:
        assert install_daily_current_acquisition_repair() is True
        wrapped_run = daily.run_daily_snapshot
        wrapped_manifest = daily._prop_manifest_rows

        def outer_wrapper(*args, **kwargs):
            return wrapped_run(*args, **kwargs)

        daily.run_daily_snapshot = outer_wrapper
        try:
            assert uninstall_daily_current_acquisition_repair() is False
            assert daily.run_daily_snapshot is outer_wrapper
            assert daily._prop_manifest_rows is wrapped_manifest
            assert bool(getattr(daily, flag, False)) is True
        finally:
            daily.run_daily_snapshot = wrapped_run
        assert uninstall_daily_current_acquisition_repair() is True
    finally:
        if bool(getattr(daily, flag, False)):
            uninstall_daily_current_acquisition_repair()
        if was_installed:
            install_daily_current_acquisition_repair()


def test_production_import_uninstaller_preserves_outer_rundown_wrapper():
    code = r'''
import json
import api_ncaaf_acceptance
from v17 import daily_snapshot_runtime as daily
from v17 import cross_sport_discovery_feed as feed
from v17.sep21_orchestration_integrity_repair import (
    uninstall_daily_current_acquisition_repair,
    uninstall_rundown_quota_circuit_repair,
)
before_run = daily.run_daily_snapshot
before_feed = feed.rundown_board_feed
daily_removed = uninstall_daily_current_acquisition_repair()
feed_removed = uninstall_rundown_quota_circuit_repair()
print(json.dumps({
    "daily_removed": daily_removed,
    "daily_changed": daily.run_daily_snapshot is not before_run,
    "feed_removed": feed_removed,
    "feed_changed": feed.rundown_board_feed is not before_feed,
    "feed_factory_module": getattr(feed.rundown_board_feed, "__module__", ""),
}))
'''
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["feed_removed"] is False
    assert payload["feed_changed"] is False
    assert payload["feed_factory_module"] == "v17.quota_aware_degraded_discovery"
    assert payload["daily_removed"] is True
    assert payload["daily_changed"] is True


def test_nfl_event_aware_identity_installer_is_reversible_and_idempotent():
    import nfl_prop_auto_hydration as nfl
    from v17 import nfl_prop_boundary_integrity as boundary
    from v17 import nfl_prop_event_aware_player_identity as identity

    flag = "_wow_nfl_event_aware_player_identity_installed"
    was_installed = bool(getattr(nfl, flag, False))
    if was_installed:
        assert identity.uninstall_nfl_event_aware_player_identity() is True
    try:
        originals = (
            nfl._resolve_espn_athlete,
            nfl.hydrate_nfl_prop_evidence,
            boundary.resolve_nfl_event_identity,
        )
        assert identity.install_nfl_event_aware_player_identity() is True
        assert identity.install_nfl_event_aware_player_identity() is True
        assert bool(getattr(nfl, flag, False)) is True
        installed = (
            nfl._resolve_espn_athlete,
            nfl.hydrate_nfl_prop_evidence,
            boundary.resolve_nfl_event_identity,
        )
        assert all(installed[i] is not originals[i] for i in range(len(originals)))
        assert identity.uninstall_nfl_event_aware_player_identity() is True
        assert identity.uninstall_nfl_event_aware_player_identity() is False
        restored = (
            nfl._resolve_espn_athlete,
            nfl.hydrate_nfl_prop_evidence,
            boundary.resolve_nfl_event_identity,
        )
        assert restored == originals
        assert bool(getattr(nfl, flag, False)) is False
    finally:
        if bool(getattr(nfl, flag, False)):
            identity.uninstall_nfl_event_aware_player_identity()
        if was_installed:
            identity.install_nfl_event_aware_player_identity()
