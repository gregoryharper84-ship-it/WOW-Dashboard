"""Which prediction rows must carry an arithmetic audit (#1920).

`wow_predictions` holds two kinds of row, told apart by `evidence_source_kind`:

* NULL: a scored prediction saved by `ledger.insert_prediction`. The live
  `/score-prop` route audits each one. Audit coverage counts only these rows.
* `IMMUTABLE_PREGAME_SETTLED`: forward evidence, saved for later grading and
  not audited. Some repeat a scored row. Others are the only record of a
  research output that the scorer held (NBA props), so they are not all copies.

One forward lane, MLB pitcher strikeouts, saves its rows without the label.
Leave that lane out of any count that relies on NULL until it is labelled.

A new writer, or a new caller of the scored writer, fails here until it is
placed in one of the two groups.
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parents[1]
SCORED_WRITERS = {"ledger.py"}
FORWARD_WRITERS = {
    "v17/fantasy_score_forward_cohort_runtime.py",
    "v17/prop_forward_cohort_runtime.py",
    "v17/prop_universal_forward_evidence.py",
}
UNLABELLED_FORWARD_WRITERS = {"v17/prop_forward_cohort_runtime.py"}
# api.score_prop is the legacy route; api_prod removes it from the live app.
SCORED_WRITER_CALLERS = {("api.py", "score_prop"), ("api_prod_market.py", "score_prop")}
SKIPPED_DIRS = {"tests", "scripts", "learning", "node_modules", ".venv", "venv"}


def _name(node: ast.AST) -> str | None:
    return getattr(node, "attr", None) or getattr(node, "id", None)


def _production_trees():
    for path in sorted(ENGINE.rglob("*.py")):
        relative = path.relative_to(ENGINE)
        if SKIPPED_DIRS & set(relative.parts) or path.name.startswith("test_") or path.name.endswith("_tests.py"):
            continue
        source = path.read_text(encoding="utf-8")
        if any(word in source for word in ("wow_predictions", "_persist_fn", "insert_prediction")):
            yield relative.as_posix(), ast.parse(source)


def _writes_predictions(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and _name(node.func) in {"insert", "upsert"}):
        return False
    target = getattr(node.func, "value", None)
    return (
        isinstance(target, ast.Call)
        and _name(target.func) in {"table", "from_"}
        and bool(target.args)
        and isinstance(target.args[0], ast.Constant)
        and target.args[0].value == "wow_predictions"
    )


def _function(tree: ast.AST, name: str) -> ast.FunctionDef:
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def _calls(tree: ast.AST, *names: str) -> list[ast.Call]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _name(n.func) in names]


def test_every_prediction_writer_is_classified():
    writers = {p for p, tree in _production_trees() if any(map(_writes_predictions, ast.walk(tree)))}
    assert writers == SCORED_WRITERS | FORWARD_WRITERS


def test_every_caller_of_the_scored_writer_is_known():
    callers = {
        (path, function.name)
        for path, tree in _production_trees()
        for function in ast.walk(tree)
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        and _calls(function, "_persist_fn", "insert_prediction")
    }
    assert callers == SCORED_WRITER_CALLERS


def test_live_scoring_audits_the_saved_prediction_before_it_returns():
    tree = ast.parse((ENGINE / "api_prod_market.py").read_text(encoding="utf-8"))
    route = _function(tree, "score_prop")
    (persist,) = _calls(route, "_persist_fn")
    (audit,) = _calls(route, "_apply_wolfram_arithmetic_gate")
    assert persist.lineno < audit.lineno
    assert "persisted" in ast.unparse(next(k.value for k in audit.keywords if k.arg == "prediction_id"))
    returns = [n.lineno for n in ast.walk(route) if isinstance(n, ast.Return)]
    assert not [line for line in returns if persist.lineno < line < audit.lineno]


def test_live_app_serves_only_the_audited_scoring_route():
    app = importlib.import_module("api_prod_market").app
    endpoints = [
        route.endpoint.__module__
        for route in app.router.routes
        if getattr(route, "path", None) == "/score-prop" and "POST" in (route.methods or set())
    ]
    assert endpoints == ["api_prod_market"]


@pytest.mark.parametrize("path", sorted(FORWARD_WRITERS))
def test_forward_rows_are_labelled_as_evidence(path):
    tree = ast.parse((ENGINE / path).read_text(encoding="utf-8"))
    labels = [
        value
        for node in ast.walk(tree) if isinstance(node, ast.Dict)
        for key, value in zip(node.keys, node.values)
        if isinstance(key, ast.Constant) and key.value == "evidence_source_kind"
    ]
    if path in UNLABELLED_FORWARD_WRITERS:
        assert not labels, "now labelled: remove it from UNLABELLED_FORWARD_WRITERS"
        return
    module = importlib.import_module(path[:-3].replace("/", "."))
    assert module.EVIDENCE_SOURCE_KIND == "IMMUTABLE_PREGAME_SETTLED"
    assert labels and all(_name(value) == "EVIDENCE_SOURCE_KIND" for value in labels)
