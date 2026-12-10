from __future__ import annotations

from types import SimpleNamespace

import pytest

from v17.d1_training_row_pagination import paginate_by_training_row_id


class _Query:
    def __init__(self, rows, page_cap, log):
        self.rows = list(rows)
        self.page_cap = page_cap
        self.log = log
        self.limit_n = None
        self.order_field = None
        self.cursor = None

    def gt(self, field, value):
        assert field == "training_row_id"
        self.cursor = str(value)
        self.rows = [row for row in self.rows if str(row.get(field) or "") > self.cursor]
        return self

    def order(self, field):
        self.order_field = field
        self.rows.sort(key=lambda row: str(row.get(field) or ""))
        return self

    def limit(self, value):
        self.limit_n = int(value)
        return self

    def execute(self):
        assert self.order_field == "training_row_id"
        assert self.limit_n is not None
        self.log.append({"cursor": self.cursor, "limit": self.limit_n})
        return SimpleNamespace(data=self.rows[: min(self.limit_n, self.page_cap)])


class _DB:
    def __init__(self, rows, *, page_cap=1000):
        self.rows = list(rows)
        self.page_cap = page_cap
        self.log = []

    def query(self):
        return _Query(self.rows, self.page_cap, self.log)


def _row(i: int) -> dict:
    return {"training_row_id": f"00000000-0000-0000-0000-{i:012d}", "value": i}


def test_short_nonempty_pages_continue_until_empty_without_offset():
    db = _DB([_row(i) for i in range(1, 6)], page_cap=2)

    rows = paginate_by_training_row_id(db.query, page_size=4)

    assert [row["value"] for row in rows] == [1, 2, 3, 4, 5]
    assert [call["cursor"] for call in db.log] == [
        None,
        "00000000-0000-0000-0000-000000000002",
        "00000000-0000-0000-0000-000000000004",
        "00000000-0000-0000-0000-000000000005",
    ]
    assert all(call["limit"] == 4 for call in db.log)


def test_missing_primary_key_cursor_fails_closed():
    db = _DB([{"value": 1}])

    with pytest.raises(ValueError, match="D1_TRAINING_ROW_CURSOR_MISSING"):
        paginate_by_training_row_id(db.query)


def test_repeated_identity_within_page_fails_closed():
    duplicate = _row(1)
    db = _DB([duplicate, dict(duplicate)])

    with pytest.raises(ValueError, match="D1_TRAINING_ROW_CURSOR_STALLED"):
        paginate_by_training_row_id(db.query)


def test_nonpositive_page_size_fails_closed():
    db = _DB([_row(1)])

    with pytest.raises(ValueError, match="D1_TRAINING_ROW_PAGE_SIZE_INVALID"):
        paginate_by_training_row_id(db.query, page_size=0)
