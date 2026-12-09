from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from v17.prediction_keyset_pagination import paginate_by_prediction_id


class FakeQuery:
    def __init__(self, rows, request_log, *, server_cap=None, ignore_gt=False):
        self.rows = rows
        self.request_log = request_log
        self.server_cap = server_cap
        self.ignore_gt = ignore_gt
        self.cursor = None
        self.order_column = None
        self.limit_value = None

    def select(self, _fields):
        return self

    def gt(self, column, value):
        assert column == "prediction_id"
        self.cursor = str(value)
        return self

    def order(self, column):
        self.order_column = column
        return self

    def limit(self, value):
        self.limit_value = value
        return self

    def execute(self):
        assert self.order_column == "prediction_id"
        assert self.limit_value is not None
        rows = sorted(self.rows, key=lambda row: str(row.get("prediction_id") or ""))
        if self.cursor is not None and not self.ignore_gt:
            rows = [row for row in rows if str(row.get("prediction_id") or "") > self.cursor]
        cap = self.limit_value if self.server_cap is None else min(self.limit_value, self.server_cap)
        self.request_log.append({
            "cursor": self.cursor,
            "limit": self.limit_value,
            "order": self.order_column,
        })
        return SimpleNamespace(data=rows[:cap])


class FakeDB:
    def __init__(self, rows, *, server_cap=None, ignore_gt=False):
        self.rows = rows
        self.server_cap = server_cap
        self.ignore_gt = ignore_gt
        self.request_log = []

    def table(self, _table):
        return FakeQuery(
            self.rows,
            self.request_log,
            server_cap=self.server_cap,
            ignore_gt=self.ignore_gt,
        )


def _rows(count=5):
    return [{"prediction_id": f"00000000-0000-0000-0000-{index:012d}", "value": index}
            for index in range(1, count + 1)]


def _build(db):
    return lambda: db.table("wow_predictions").select("prediction_id,value")


def test_prediction_reader_uses_advancing_primary_key_cursor_without_offset():
    db = FakeDB(_rows(5))

    result = paginate_by_prediction_id(_build(db), page_size=2)

    assert [row["value"] for row in result] == [1, 2, 3, 4, 5]
    assert [request["cursor"] for request in db.request_log] == [
        None,
        "00000000-0000-0000-0000-000000000002",
        "00000000-0000-0000-0000-000000000004",
        "00000000-0000-0000-0000-000000000005",
    ]
    assert all(request["order"] == "prediction_id" for request in db.request_log)
    assert all(request["limit"] == 2 for request in db.request_log)


def test_short_nonempty_server_capped_page_does_not_truncate_the_cohort():
    db = FakeDB(_rows(4), server_cap=1)

    result = paginate_by_prediction_id(_build(db), page_size=3)

    assert [row["value"] for row in result] == [1, 2, 3, 4]
    assert len(db.request_log) == 5
    assert db.request_log[-1]["cursor"] == "00000000-0000-0000-0000-000000000004"


def test_stalled_cursor_fails_closed_instead_of_repeating_a_page():
    db = FakeDB(_rows(3), ignore_gt=True)

    with pytest.raises(ValueError, match="PREDICTION_KEYSET_CURSOR_STALLED"):
        paginate_by_prediction_id(_build(db), page_size=2)


def test_missing_prediction_identity_fails_closed():
    db = FakeDB([{"value": 1}])

    with pytest.raises(ValueError, match="PREDICTION_KEYSET_CURSOR_MISSING"):
        paginate_by_prediction_id(_build(db), page_size=2)


def test_invalid_page_size_fails_closed():
    db = FakeDB(_rows(1))

    with pytest.raises(ValueError, match="PREDICTION_KEYSET_PAGE_SIZE_INVALID"):
        paginate_by_prediction_id(_build(db), page_size=0)


def test_high_timeout_prediction_readers_use_the_shared_keyset_helper():
    root = Path(__file__).resolve().parent
    cases = {
        "prop_priority_lifecycle_runtime.py": (
            "def _durable_route_readiness",
            "def _captured_theses_for_active_artifact",
        ),
        "prop_certification_runtime.py": ("def _prediction_rows",),
        "prop_calibrator_candidate_runtime.py": ("def _prediction_rows",),
        "prop_exact_route_settlement_scope_guard.py": ("def _eligible_forward_predictions",),
    }
    for filename, functions in cases.items():
        source = (root / filename).read_text(encoding="utf-8")
        assert "from v17.prediction_keyset_pagination import paginate_by_prediction_id" in source
        for function_name in functions:
            start = source.index(function_name)
            following = source.find("\ndef ", start + len(function_name))
            block = source[start:] if following < 0 else source[start:following]
            assert "paginate_by_prediction_id(" in block, f"{filename}:{function_name}"
