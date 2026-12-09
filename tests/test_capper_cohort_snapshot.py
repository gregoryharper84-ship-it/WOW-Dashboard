import sys
import unittest
from decimal import Decimal
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'contracts'))
from capper_cohort_snapshot import COLUMNS, CohortHold, fingerprint, MAX_ROWS, read_snapshot, require_current_snapshot


def row(record='a', **changes):
    values = dict.fromkeys(COLUMNS, 'fixture')
    values.update(record_id='rec_' + record*16, revision=0, line=Decimal('40.00'),
                  can_execute=False, probability_publishable=False)
    values.update(changes)
    return tuple(values[k] for k in COLUMNS)


class FakeResult:
    def __init__(self, rows): self.rows = rows
    def fetchone(self): return self.rows[0]
    def fetchall(self): return self.rows


class FakeConnection:
    def __init__(self, rows, role=None):
        self.rows = rows
        self.role = role or ('wow_capper_research_reader', False, False, 'on', 'read committed')
    def execute(self, sql, params=()):
        if 'pg_roles' in sql:
            return FakeResult([self.role])
        return FakeResult(self.rows)


class SnapshotTests(unittest.TestCase):
    def test_canonical_decimal_and_repeated_thesis(self):
        a, b = row(), row('b', line=Decimal('40'))
        self.assertEqual(fingerprint([a]), fingerprint([row(line=Decimal('40'))]))
        s = fingerprint([a,b])
        self.assertEqual((s.row_count, s.unique_source_theses, s.unique_events), (2,1,1))
        self.assertFalse(s.can_execute)
        self.assertFalse(s.promotion_authorized)
    def test_authority_revision_and_order_fail_closed(self):
        for rows in ([row(can_execute=True)], [row(revision=1)], [row(),row()], [row('b'),row()]):
            with self.subTest(rows=len(rows)), self.assertRaises(CohortHold):
                fingerprint(rows)
    def test_limit_and_nonfinite(self):
        with self.assertRaisesRegex(CohortHold, 'COHORT_LIMIT_EXCEEDED'):
            fingerprint([row()]*(MAX_ROWS+1))
        with self.assertRaisesRegex(CohortHold, 'INVALID_COHORT_NUMERIC'):
            fingerprint([row(line=Decimal('NaN'))])
    def test_reader_role_and_revoked_snapshot(self):
        conn = FakeConnection([row()])
        s = read_snapshot(conn)
        self.assertEqual(require_current_snapshot(conn,s), s)
        conn.rows = []
        with self.assertRaisesRegex(CohortHold, 'COHORT_CHANGED'):
            require_current_snapshot(conn,s)
        with self.assertRaisesRegex(CohortHold, 'NONEMPTY_SNAPSHOT_REQUIRED'):
            require_current_snapshot(conn,read_snapshot(conn))
        with self.assertRaisesRegex(CohortHold, 'COHORT_READER_REQUIRED'):
            read_snapshot(FakeConnection([row()],role=('owner', True, True, 'off', 'read committed')))
