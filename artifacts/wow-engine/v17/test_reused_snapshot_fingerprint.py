"""Exact original digest for a stored snapshot; no provider/DB writes."""
from types import SimpleNamespace
from v17.reused_snapshot_binding import original_fingerprint_for_reuse

SNAPSHOT = "176e4786-6044-5132-850a-a77c20f09fe9"
ORIGINAL = "385fbf4d613f223a00d8949d5187af318f2f12482c449a0449909d044d18bf44"
MARKER = "8daf563e634881485ab3e953cdb9601106cfd08a654250825a095aa4dfca8ce6"

class ReadOnly:
    def __init__(self, rows, *, fail=False):
        self.rows, self.fail = rows, fail
        self.called = []
    def table(self, name):
        self.called.append(("table", name)); return self
    def select(self, fields):
        self.called.append(("select", fields)); return self
    def eq(self, field, value):
        self.called.append(("eq", field, value)); return self
    def order(self, field):
        self.called.append(("order", field)); return self
    def limit(self, count):
        self.called.append(("limit", count)); return self
    def execute(self):
        if self.fail:
            raise RuntimeError("receipt unavailable")
        return SimpleNamespace(data=self.rows)

def record(digest, source=SNAPSHOT):
    return {"source_snapshot_id": source, "outcome": {"evidence_fingerprint": digest}}

def test_recovers_original_ignoring_repeat_marker():
    db = ReadOnly([record(MARKER), record(ORIGINAL), record(ORIGINAL)])
    assert original_fingerprint_for_reuse(db, snapshot_id=SNAPSHOT) == ORIGINAL
    assert ("eq", "source_snapshot_id", SNAPSHOT) in db.called
    assert ("limit", 17) in db.called

def test_missing_or_unbound_original_returns_none():
    for rows in ([], [record(MARKER)], [record(None)], [record("a" * 64)], [record(ORIGINAL, "other")], [{"source_snapshot_id": SNAPSHOT, "outcome": "malformed"}]):
        assert original_fingerprint_for_reuse(ReadOnly(rows), snapshot_id=SNAPSHOT) is None

def test_unreadable_or_oversized_history_is_unproven():
    assert original_fingerprint_for_reuse(ReadOnly([], fail=True), snapshot_id=SNAPSHOT) is None
    assert original_fingerprint_for_reuse(ReadOnly([record(ORIGINAL)] * 17), snapshot_id=SNAPSHOT) is None
    assert original_fingerprint_for_reuse(ReadOnly([record(ORIGINAL)]), snapshot_id="not-uuid") is None
