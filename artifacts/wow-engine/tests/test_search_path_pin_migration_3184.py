"""Incident #3184 -- static guards for the search_path pin migration."""
from __future__ import annotations

import re
from pathlib import Path

MIG = Path(__file__).resolve().parents[1] / "migrations"
UP = (MIG / "20261224_pin_search_path_quota_key_and_kalshi_research_trigger.sql").read_text()
DOWN = (MIG / "20261224_pin_search_path_quota_key_and_kalshi_research_trigger_rollback.sql").read_text()


def _code(sql: str) -> str:
    return "\n".join(l for l in sql.splitlines() if not l.strip().startswith("--"))


def test_both_functions_are_pinned():
    code = _code(UP)
    assert re.search(r"fn_canonical_request_key\([^)]*\)\s*SET search_path = pg_catalog, pg_temp", code)
    assert re.search(r"wow_kalshi_slip_research_immutable\(\) SET search_path = ''", code)


def test_no_grant_broadening_or_function_rewrite():
    for sql in (_code(UP), _code(DOWN)):
        low = sql.lower()
        assert "grant " not in low
        assert "create or replace" not in low
        assert "drop " not in low


def test_absent_function_is_reported_not_silent():
    assert UP.count("RAISE NOTICE") == 2


def test_rollback_only_resets_search_path():
    assert _code(DOWN).count("RESET search_path") == 2
    assert "SET search_path" not in _code(DOWN).replace("RESET search_path", "")
