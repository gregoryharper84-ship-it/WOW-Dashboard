import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from types import SimpleNamespace

import v17.pick_request_state_hooks as hooks
import v17.pick_request_state_runtime as state


def test_validate_hook_forwards_normalized_payload_to_readiness_recorder(monkeypatch):
    calls = {}

    def original_validate(row, canonical_stat):
        calls["original"] = (row, canonical_stat)
        return {"event_id": "evt-1", "sport": "NFL", "player": "Player 1"}

    def record(row, normalized):
        calls["record"] = (row, normalized)

    monkeypatch.setattr(hooks, "_INSTALLED", False)
    monkeypatch.setattr(hooks.pick_runtime, "_validate_evidence", original_validate)
    monkeypatch.setattr(hooks.pick_runtime, "_terminal", lambda *a, **k: {"row_key": "row-1"})
    monkeypatch.setattr(
        hooks.pick_runtime,
        "_completed_scored_outcome",
        lambda *a, **k: {"row_key": "row-1", "model_evaluated": True},
    )
    monkeypatch.setattr(hooks, "record_inputs_ready", record)
    monkeypatch.setattr(hooks, "record_terminal_outcome", lambda outcome: None)
    monkeypatch.setattr(hooks, "record_model_outcome", lambda outcome: None)

    hooks.install_pick_request_state_hooks()

    row = SimpleNamespace(row_key="row-1")
    normalized = hooks.pick_runtime._validate_evidence(row, "RECEIVING_YARDS")

    assert normalized["event_id"] == "evt-1"
    assert calls["record"] == (row, normalized)
    assert getattr(hooks.pick_runtime._validate_evidence, "_v17_pick_state_hook") is True


def test_distinct_run_contexts_use_distinct_persist_locks():
    first = state.RunContext(
        db=object(), request_id="run-a", run_id="run-a", batch=object()
    )
    second = state.RunContext(
        db=object(), request_id="run-b", run_id="run-b", batch=object()
    )
    assert hooks._get_persist_lock(first) is not hooks._get_persist_lock(second)


def test_persist_serializes_calls_for_shared_run_context():
    ctx = state.RunContext(
        db=object(),
        request_id="shared-run-request",
        run_id="shared-run",
        batch=object(),
    )
    first_entered = threading.Event()
    second_entered = threading.Event()
    release_first = threading.Event()

    def operation(entered, release):
        entered.set()
        if release is not None:
            release.wait(timeout=1.0)
        return "ok"

    token = state._ACTIVE.set(ctx)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(
                copy_context().run,
                hooks._persist,
                lambda: operation(first_entered, release_first),
            )
            assert first_entered.wait(timeout=1.0)
            second = pool.submit(
                copy_context().run,
                hooks._persist,
                lambda: operation(second_entered, None),
            )
            assert not second_entered.wait(timeout=0.1)
            release_first.set()
            assert first.result(timeout=1.0) == "ok"
            assert second.result(timeout=1.0) == "ok"
    finally:
        release_first.set()
        state._ACTIVE.reset(token)

    assert second_entered.is_set()
