"""Read-only, bounded cohort identity; no issuer verification or model authority."""
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re

COLUMNS = (
    'record_id', 'source_id', 'mapping_version', 'slip_id', 'leg_id', 'revision',
    'platform', 'sport', 'event_id', 'player_id', 'market', 'period', 'game_date',
    'posted_at', 'captured_at', 'event_start_at', 'line', 'direction', 'comparator',
    'posted_implied_prob', 'pricing_drag', 'provenance_digest',
    'research_scope_digest', 'training_scope_digest', 'official_evidence_digest',
    'actual_value', 'minutes_played', 'graded_at', 'margin_to_line', 'sporting_grade',
    'can_execute', 'probability_publishable',
)
MAX_ROWS = 10_000
ID = re.compile(r'rec_[a-f0-9]{16,64}\Z')


class CohortHold(ValueError):
    """Only fixed reason codes; never include payloads in exceptions."""


@dataclass(frozen=True)
class Snapshot:
    cohort_digest: str
    row_count: int
    unique_source_theses: int
    unique_events: int
    can_execute: bool = field(default=False, init=False)
    probability_publishable: bool = field(default=False, init=False)
    promotion_authorized: bool = field(default=False, init=False)
    terminal_reducer: str = field(default='V17_TERMINAL_REDUCER', init=False)


def canonical(value):
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is str and len(value) <= 96:
        return value
    if type(value) is Decimal:
        if (not value.is_finite() or abs(value) > 10**9
                or value.as_tuple().exponent < -12):
            raise CohortHold('INVALID_COHORT_NUMERIC')
        s = format(value, 'f')
        return (s.rstrip('0').rstrip('.') if '.' in s else s) if value else '0'
    if type(value) is datetime and value.utcoffset() is not None:
        return value.astimezone(timezone.utc).isoformat()
    if type(value) is date:
        return value.isoformat()
    raise CohortHold('INVALID_COHORT_VALUE')


def fingerprint(rows):
    if len(rows) > MAX_ROWS:
        raise CohortHold('COHORT_LIMIT_EXCEEDED')
    h = sha256(b'WOW-CAPPER-COHORT-V1\n')
    previous = None
    theses, events = set(), set()
    for row in rows:
        if (type(row) not in (tuple, list) or len(row) != len(COLUMNS)
                or type(row[0]) is not str or not ID.fullmatch(row[0])
                or row[-2] is not False or row[-1] is not False or row[5] != 0):
            raise CohortHold('INVALID_COHORT_ROW')
        if previous is not None and row[0] <= previous:
            raise CohortHold('COHORT_ORDER_OR_DUPLICATE')
        previous = row[0]
        values = tuple(canonical(v) for v in row)
        h.update(json.dumps(values, ensure_ascii=True, separators=(',', ':'),
                            allow_nan=False).encode('ascii') + b'\n')
        theses.add(tuple(values[i] for i in (1, 7, 8, 9, 10, 11, 16, 17, 18)))
        events.add((values[7], values[8]))
    return Snapshot(h.hexdigest(), len(rows), len(theses), len(events))


def read_snapshot(conn):
    """Caller supplies a trusted DB connection in a fresh read-only transaction.

    READ COMMITTED ensures each new statement sees committed revocations.
    Check again before any use; this is not an atomic fit/promotion lock.
    """
    try:
        role = conn.execute(
            "select current_user, rolsuper, rolbypassrls, "
            "current_setting('transaction_read_only'), "
            "current_setting('transaction_isolation') "
            "from pg_catalog.pg_roles where rolname=current_user"
        ).fetchone()
        if role != ('wow_capper_research_reader', False, False, 'on', 'read committed'):
            raise CohortHold('COHORT_READER_REQUIRED')
        # Constant column list, no caller-controlled SQL. Fail on oversize rather
        # than silently fit a truncated dataset. No raw rows are returned.
        rows = conn.execute(
            'select ' + ','.join(COLUMNS) +
            ' from capper_research.eligible_graded order by record_id collate "C" limit %s',
            (MAX_ROWS + 1,),
        ).fetchall()
        return fingerprint(rows)
    except CohortHold:
        raise
    except Exception:
        raise CohortHold('COHORT_READ_FAILED') from None


def require_current_snapshot(conn, expected):
    if type(expected) is not Snapshot or expected.row_count < 1:
        raise CohortHold('NONEMPTY_SNAPSHOT_REQUIRED')
    current = read_snapshot(conn)
    if current != expected:
        raise CohortHold('COHORT_CHANGED')
    return current
