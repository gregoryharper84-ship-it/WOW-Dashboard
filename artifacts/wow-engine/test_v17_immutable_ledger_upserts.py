"""Regression: writers of the immutable D1 ledgers must never request ON CONFLICT DO UPDATE.

wow_d1_training_rows and wow_d1_candidate_artifacts carry BEFORE UPDATE
triggers (wow_reject_immutable_mutation). A PostgREST upsert without
ignore_duplicates turns a re-run over already-persisted identities into an
UPDATE, which the trigger rejects; on 2026-10-10 that blocked the NCAAF
result-form, NCAAB and TENNIS maintenance lanes every run.
"""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from v17 import soccer_openfootball_candidate as soccer
from test_v17_soccer_openfootball_row_order import _season_matches

IMMUTABLE_TABLES = {"wow_d1_training_rows", "wow_d1_candidate_artifacts"}
V17 = Path(__file__).resolve().parent / "v17"


def _immutable_upserts():
    for path in sorted(V17.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "upsert"):
                continue
            receiver = node.func.value
            if (
                isinstance(receiver, ast.Call)
                and isinstance(receiver.func, ast.Attribute)
                and receiver.func.attr == "table"
                and receiver.args
                and isinstance(receiver.args[0], ast.Constant)
                and receiver.args[0].value in IMMUTABLE_TABLES
            ):
                yield path, node


def test_every_immutable_ledger_upsert_ignores_duplicates():
    found = list(_immutable_upserts())
    # Every trainer registers candidates through v17.d1_candidate_dedupe, so the
    # candidate ledger has exactly one upsert site.
    tables = [node.func.value.args[0].value for _, node in found]
    assert tables.count("wow_d1_candidate_artifacts") == 1
    assert tables.count("wow_d1_training_rows") >= 5
    offenders = []
    for path, node in found:
        kwargs = {kw.arg: kw.value for kw in node.keywords}
        value = kwargs.get("ignore_duplicates")
        if not (isinstance(value, ast.Constant) and value.value is True):
            offenders.append(f"{path.name}:{node.lineno}")
    assert not offenders, offenders


class _ImmutableTable:
    def __init__(self, store, name):
        self.store, self.name, self._pending = store, name, None

    def upsert(self, payload, *, on_conflict, ignore_duplicates=False):
        self._pending = (payload if isinstance(payload, list) else [payload], on_conflict, ignore_duplicates)
        return self

    def select(self, *_columns):
        self._filters = {}
        self._limit = None
        self._range = None
        self._after = None
        self._orders = []
        return self

    def eq(self, key, value):
        self._filters[key] = value
        return self

    def gt(self, key, value):
        self._after = (key, value)
        return self

    def order(self, key, desc=False):
        self._orders.append((key, desc))
        return self

    def limit(self, value):
        self._limit = value
        return self

    def range(self, start, end):
        self._range = (start, end)
        return self

    def execute(self):
        if self._pending is None:
            rows = [r for r in self.store.get(self.name, {}).values()
                    if all(r.get(k) == v for k, v in self._filters.items())
                    and (self._after is None or r[self._after[0]] > self._after[1])]
            for key, desc in reversed(self._orders):
                rows = sorted(rows, key=lambda row, key=key: str(row.get(key) or ""), reverse=desc)
            if not self._orders and self._limit is not None:
                rows = rows[::-1]
            if self._range is not None:
                start, end = self._range
                rows = rows[start:end + 1]
            if self._limit is not None:
                rows = rows[: self._limit]
            return SimpleNamespace(data=rows)
        rows, on_conflict, ignore = self._pending
        keys = on_conflict.split(",")
        existing = self.store.setdefault(self.name, {})
        for row in rows:
            key = tuple(row[k] for k in keys)
            if key in existing:
                if not ignore:
                    raise RuntimeError("immutable ledger row cannot be updated or deleted")
                continue
            stored = dict(row)
            stored.setdefault("created_at", f"2026-12-21T00:00:{len(existing):02d}+00:00")
            stored.setdefault("training_row_id", f"{len(existing):08d}")
            existing[key] = stored
        return self


class _ImmutableDB:
    def __init__(self):
        self.store = {}

    def table(self, name):
        if name == "wow_d1_training_rows_latest":
            # View semantics: only rows at an event's newest created_at.
            rows = self.store.get("wow_d1_training_rows", {})
            key = lambda r: (r["sport"], r["model_family"], r["feature_schema_version"], r["official_event_id"])  # noqa: E731
            newest = {}
            for row in rows.values():
                newest[key(row)] = max(newest.get(key(row), ""), row["created_at"])
            return _ImmutableTable({name: {k: r for k, r in rows.items() if r["created_at"] == newest[key(r)]}}, name)
        return _ImmutableTable(self.store, name)


def test_soccer_lane_rerun_is_idempotent_against_immutable_ledgers(monkeypatch):
    matches = _season_matches()
    monkeypatch.setattr(soccer, "fetch_competition", lambda code: (matches, [{"url": "fixture"}]))
    db = _ImmutableDB()
    first = soccer.train_and_persist_competition(db, competition="EPL", code="en.1", training_code_sha="abcdef123456")
    counts = {name: len(rows) for name, rows in db.store.items()}
    second = soccer.train_and_persist_competition(db, competition="EPL", code="en.1", training_code_sha="abcdef123456")
    assert first["model_artifact_version"] == second["model_artifact_version"]
    assert {name: len(rows) for name, rows in db.store.items()} == counts
    assert counts["wow_d1_candidate_artifacts"] == 1
    assert counts["wow_d1_training_rows"] == first["eligible_rows"]
    assert second["probability_publishable"] is False and second["can_execute"] is False
    # Unchanged data fitted at a later commit reports the registered version.
    third = soccer.train_and_persist_competition(db, competition="EPL", code="en.1", training_code_sha="fedcba654321")
    assert third["model_artifact_version"] == first["model_artifact_version"]
    assert {name: len(rows) for name, rows in db.store.items()} == counts


def test_fake_immutable_db_rejects_update_path():
    db = _ImmutableDB()
    db.table("wow_d1_candidate_artifacts").upsert({"model_artifact_version": "v"}, on_conflict="model_artifact_version").execute()
    with pytest.raises(RuntimeError, match="immutable"):
        db.table("wow_d1_candidate_artifacts").upsert({"model_artifact_version": "v"}, on_conflict="model_artifact_version").execute()
