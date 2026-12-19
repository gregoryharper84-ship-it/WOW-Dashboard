"""Focused tests for opt-in raw NBA source storage, extractor and replay."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from hashlib import sha256
import io
from types import SimpleNamespace
import uuid

import pytest

import basketball_event_hydration_runtime as hydration
from v17 import nba_raw_source_extractor as extractor
from v17 import nba_raw_source_storage as storage
from v17 import nba_team_event_certification_replay as replay
from v17.nba_raw_source_storage import (
    BINDING_TABLE,
    EXTRACTOR_CODE_SHA256,
    EXTRACTOR_VERSION,
    MAX_RAW_SOURCE_BYTES,
    NbaRawSourceStorageError,
    SNAPSHOT_TABLE,
    canonical_source_url,
    object_key,
    preserve_new_nba_source_rows,
    resolve_allowlisted_extractor,
)
from v17.nba_raw_source_storage_gate import RAW_SOURCE_STORAGE_ENABLED_ENV

SEASON = 2027
URL = canonical_source_url(SEASON)
OBSERVED = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
OBSERVED_ISO = OBSERVED.isoformat()
CLOCK = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
CSV_FIELDS = (
    "game_id",
    "game_date",
    "game_date_time",
    "home_id",
    "away_id",
    "home_score",
    "away_score",
    "status_type_completed",
    "status_type_name",
    "status_type_description",
    "status_type_state",
    "season",
    "season_type",
    "type_abbreviation",
)


@pytest.fixture(autouse=True)
def _flags_off_by_default(monkeypatch):
    monkeypatch.delenv(RAW_SOURCE_STORAGE_ENABLED_ENV, raising=False)
    monkeypatch.delenv("WOW_NBA_TRAINING_ATTESTATION_RECEIPTS_ENABLED", raising=False)


def _raw_row(**overrides):
    row = {
        "game_id": "401000001",
        "game_date": "2026-11-08",
        "game_date_time": "2026-11-08T19:00:00-05:00",
        "home_id": "10",
        "away_id": "20",
        "home_score": "110",
        "away_score": "100",
        "status_type_completed": "True",
        "status_type_name": "STATUS_FINAL",
        "status_type_description": "Final",
        "status_type_state": "post",
        "season": "2027",
        "season_type": "2",
        "type_abbreviation": "STD",
    }
    row.update(overrides)
    return row


def _csv_bytes(rows=None, *, bom=False, crlf=False):
    rows = [_raw_row()] if rows is None else rows
    out = io.StringIO()
    writer = csv.DictWriter(
        out,
        fieldnames=list(CSV_FIELDS),
        lineterminator="\r\n" if crlf else "\n",
    )
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    payload = out.getvalue().encode("utf-8")
    return b"\xef\xbb\xbf" + payload if bom else payload


def _normalized_rows(raw_bytes, *, observed_at=OBSERVED_ISO):
    normalized = []
    for raw_rows in extractor.index_raw_rows_by_game_id(raw_bytes).values():
        for _raw, row in extractor.admit_schedule_rows(
            raw_rows, sport="NBA", season=SEASON, observed_at=observed_at
        ):
            normalized.append(row)
    return normalized


def _capture(raw_bytes, *, observed_at=OBSERVED_ISO):
    parsed = extractor.parse_schedule_rows(raw_bytes)
    rows = [dict(row, _wow_source_observed_at=observed_at) for row in parsed]
    return {
        "sport": "NBA",
        "season": SEASON,
        "source_url": URL,
        "body": raw_bytes,
        "source_raw_sha256": sha256(raw_bytes).hexdigest(),
        "raw_byte_count": len(raw_bytes),
        "observed_at": observed_at,
        "rows": rows,
    }


class FakeDbError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class FakeStorageError(Exception):
    def __init__(self, message, *, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class _FakeStorage:
    def __init__(self, client):
        self.client = client

    def from_(self, bucket):
        assert bucket == storage.RAW_BUCKET
        return self

    def upload(self, *, path, file, file_options):
        self.client.events.append(("storage_upload", path))
        self.client.upload_options[path] = dict(file_options)
        if self.client.fail_upload:
            raise FakeStorageError("upload unavailable")
        if path in self.client.objects:
            raise FakeStorageError("The resource already exists", status_code=409)
        self.client.objects[path] = bytes(file)
        return {"Key": path}

    def download(self, path):
        self.client.events.append(("storage_download", path))
        if path in self.client.download_overrides:
            value = self.client.download_overrides[path]
            if isinstance(value, Exception):
                raise value
            return value
        if self.client.fail_download:
            raise FakeStorageError("download unavailable")
        if path not in self.client.objects:
            raise FakeStorageError("Object not found", status_code=404)
        return self.client.objects[path]


class _FakeQuery:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.op = None
        self.filters = []
        self.orders = []
        self.maximum = None
        self.range_bounds = None
        self.incoming = None
        self.ignore_duplicates = False

    def select(self, *_args, **_kwargs):
        self.op = "select"
        return self

    def eq(self, key, value):
        self.filters.append(lambda row: row.get(key) == value)
        return self

    def in_(self, key, values):
        wanted = set(values)
        self.filters.append(lambda row: row.get(key) in wanted)
        return self

    def order(self, key, desc=False):
        self.orders.append((key, desc))
        return self

    def limit(self, count):
        self.maximum = count
        return self

    def range(self, start, end):
        self.range_bounds = (start, end)
        return self

    def insert(self, row):
        self.op = "insert"
        self.incoming = dict(row)
        return self

    def upsert(self, rows, on_conflict, ignore_duplicates=False):
        self.op = "upsert"
        self.incoming = [dict(row) for row in rows]
        self.ignore_duplicates = ignore_duplicates
        return self

    def update(self, values):
        self.op = "update"
        self.incoming = dict(values)
        return self

    def execute(self):
        client = self.client
        rows = client.tables.setdefault(self.table, [])
        if self.op == "select":
            if (
                self.table == storage.TRAINING_TABLE
                and client.fail_existing_read
                and self.filters
            ):
                raise FakeDbError("08006", "read failed")
            selected = [dict(row) for row in rows if all(check(row) for check in self.filters)]
            for key, desc in reversed(self.orders):
                selected.sort(key=lambda row: str(row.get(key) or ""), reverse=desc)
            if self.range_bounds is not None:
                start, end = self.range_bounds
                selected = selected[start:end + 1]
            elif self.maximum is not None:
                selected = selected[:self.maximum]
            return SimpleNamespace(data=selected)
        if self.op == "insert":
            record = dict(self.incoming)
            if self.table == SNAPSHOT_TABLE:
                client.events.append(("snapshot_insert", dict(record)))
                if client.fail_snapshot_insert:
                    raise RuntimeError("snapshot write unavailable")
                if any(
                    row.get("provider") == record.get("provider")
                    and row.get("dataset") == record.get("dataset")
                    and row.get("season") == record.get("season")
                    and row.get("source_raw_sha256") == record.get("source_raw_sha256")
                    for row in rows
                ):
                    raise FakeDbError("23505", "duplicate key value violates unique constraint")
                record["snapshot_id"] = str(uuid.uuid4())
            elif self.table == BINDING_TABLE:
                client.events.append(("binding_insert", dict(record)))
                if client.fail_binding_insert:
                    raise RuntimeError("binding write unavailable")
                if any(row.get("game_id") == record.get("game_id") for row in rows):
                    raise FakeDbError("23505", "duplicate key value violates unique constraint")
            rows.append(record)
            return SimpleNamespace(data=[dict(record)])
        if self.op == "upsert":
            client.events.append(
                ("training_upsert", self.table, [dict(row) for row in self.incoming])
            )
            written = []
            for row in self.incoming:
                existing = next(
                    (old for old in rows if old.get("game_id") == row.get("game_id")),
                    None,
                )
                if existing is None:
                    rows.append(dict(row))
                    written.append(dict(row))
                elif not self.ignore_duplicates:
                    existing.update(row)
                    written.append(dict(row))
            return SimpleNamespace(data=written)
        if self.op == "update":
            matched = [row for row in rows if all(check(row) for check in self.filters)]
            for row in matched:
                row.update(self.incoming)
            client.events.append(("training_update", matched))
            return SimpleNamespace(data=[dict(row) for row in matched])
        raise AssertionError(f"unexpected op {self.op}")


class FakeRawSourceClient:
    def __init__(self):
        self.tables = {
            SNAPSHOT_TABLE: [],
            BINDING_TABLE: [],
            storage.TRAINING_TABLE: [],
        }
        self.objects = {}
        self.events = []
        self.upload_options = {}
        self.download_overrides = {}
        self.fail_upload = False
        self.fail_download = False
        self.fail_existing_read = False
        self.fail_snapshot_insert = False
        self.fail_binding_insert = False
        self.storage = _FakeStorage(self)

    def table(self, name):
        return _FakeQuery(self, name)


def _seed_evidence(client, raw_bytes, *, observed_at=OBSERVED_ISO):
    normalized = _normalized_rows(raw_bytes, observed_at=observed_at)
    raw_sha = sha256(raw_bytes).hexdigest()
    snapshot_id = str(uuid.uuid4())
    snapshots = [
        {
            "snapshot_id": snapshot_id,
            "provider": "SPORTSDATAVERSE_ESPN",
            "dataset": "SCHEDULES",
            "season": SEASON,
            "source_url": URL,
            "source_raw_sha256": raw_sha,
            "raw_byte_count": len(raw_bytes),
            "can_execute": False,
        }
    ]
    bindings = [
        {
            "game_id": row["game_id"],
            "snapshot_id": snapshot_id,
            "source_payload_sha256": row["source_payload_sha256"],
            "extractor_version": EXTRACTOR_VERSION,
            "extractor_code_sha256": EXTRACTOR_CODE_SHA256,
            "can_execute": False,
        }
        for row in normalized
    ]
    client.tables[SNAPSHOT_TABLE].extend(snapshots)
    client.tables[BINDING_TABLE].extend(bindings)
    client.objects[object_key(SEASON, raw_sha)] = raw_bytes
    return snapshots, bindings, normalized


def _verify(client, games):
    snapshots, bindings, inventory = replay._read_raw_source_inventory(client)
    return replay._verify_raw_source_evidence(
        client, games, snapshots, bindings, inventory
    )


# --- Extractor -------------------------------------------------------------


def test_extractor_parses_exact_bytes_with_bom_crlf_and_untrimmed_digest():
    raw = _csv_bytes(
        [_raw_row(home_score=" 110 ", status_type_description=" Final ")],
        bom=True,
        crlf=True,
    )
    index = extractor.index_raw_rows_by_game_id(raw)
    assert list(index) == ["espn-401000001"]
    admitted = extractor.admit_schedule_rows(
        index["espn-401000001"], sport="NBA", season=SEASON, observed_at=OBSERVED_ISO
    )
    assert len(admitted) == 1
    raw_row, normalized = admitted[0]
    assert raw_row["home_score"] == " 110 "
    assert normalized["home_score"] == 110
    assert normalized["source_payload_sha256"] == extractor.source_payload_sha256(raw_row)
    plain = _csv_bytes([_raw_row()])
    plain_row = extractor.index_raw_rows_by_game_id(plain)["espn-401000001"][0]
    assert extractor.source_payload_sha256(raw_row) != extractor.source_payload_sha256(plain_row)


def test_extractor_rejects_invalid_bytes_and_schema_drift():
    with pytest.raises(extractor.NbaRawSourceExtractorError) as err:
        extractor.parse_schedule_rows(b"\xff\xfe\x00")
    assert err.value.code == "SPORTSDATAVERSE_ESPN_RAW_DECODE_FAILED"
    with pytest.raises(extractor.NbaRawSourceExtractorError) as err:
        extractor.parse_schedule_rows(b"game_id,game_date\n1,2026-11-08\n")
    assert "SPORTSDATAVERSE_ESPN_SCHEMA_DRIFT" in err.value.code
    header = ",".join(CSV_FIELDS)
    extra_cell = ",".join(_raw_row()[field] for field in CSV_FIELDS) + ",extra"
    with pytest.raises(extractor.NbaRawSourceExtractorError) as err:
        extractor.parse_schedule_rows((header + "\n" + extra_cell + "\n").encode())
    assert "SPORTSDATAVERSE_ESPN_SCHEMA_DRIFT" in err.value.code
    oversized_field = (
        '"' + "x" * 200000 + '",' + ",".join("0" for _ in CSV_FIELDS[1:])
    )
    with pytest.raises(extractor.NbaRawSourceExtractorError) as err:
        extractor.parse_schedule_rows((header + "\n" + oversized_field + "\n").encode())
    assert err.value.code == "SPORTSDATAVERSE_ESPN_PARSE_FAILED"


def test_extractor_allowlist_matches_frozen_code_hash(monkeypatch):
    assert resolve_allowlisted_extractor(EXTRACTOR_VERSION) == EXTRACTOR_CODE_SHA256
    assert extractor.extractor_code_sha256() == EXTRACTOR_CODE_SHA256
    with pytest.raises(NbaRawSourceStorageError) as err:
        resolve_allowlisted_extractor("OTHER")
    assert err.value.code == "NBA_RAW_SOURCE_EXTRACTOR_NOT_ALLOWED"
    monkeypatch.setattr(storage, "extractor_code_sha256", lambda: "f" * 64)
    with pytest.raises(NbaRawSourceStorageError) as err:
        resolve_allowlisted_extractor(EXTRACTOR_VERSION)
    assert err.value.code == "NBA_RAW_SOURCE_EXTRACTOR_CODE_HASH_MISMATCH"


# --- Storage writer --------------------------------------------------------


def test_preserve_new_rows_uploads_exact_bytes_and_writes_metadata():
    raw = _csv_bytes(
        [
            _raw_row(),
            _raw_row(
                game_id="401000002",
                game_date="2026-11-09",
                game_date_time="2026-11-09T19:00:00-05:00",
                home_id="11",
                away_id="21",
                home_score="99",
                away_score="101",
            ),
        ],
        bom=True,
    )
    candidates = _normalized_rows(raw)
    client = FakeRawSourceClient()

    result = preserve_new_nba_source_rows(
        client,
        season=SEASON,
        source_url=URL,
        raw_bytes=raw,
        observed_at=OBSERVED_ISO,
        candidates=candidates,
    )

    raw_sha = sha256(raw).hexdigest()
    key = f"nba/sportsdataverse/schedules/{SEASON}/{raw_sha}.csv"
    assert result == {
        "stored": True,
        "snapshot_id": client.tables[SNAPSHOT_TABLE][0]["snapshot_id"],
        "binding_game_ids": ["espn-401000001", "espn-401000002"],
    }
    assert client.objects[key] == raw
    assert client.upload_options[key] == {
        "content-type": "text/csv",
        "upsert": "false",
    }
    snapshot = client.tables[SNAPSHOT_TABLE][0]
    assert snapshot.keys() >= {
        "snapshot_id", "provider", "dataset", "season", "source_url",
        "source_raw_sha256", "raw_byte_count", "can_execute",
    }
    assert snapshot["provider"] == "SPORTSDATAVERSE_ESPN"
    assert snapshot["dataset"] == "SCHEDULES"
    assert snapshot["season"] == SEASON
    assert snapshot["source_url"] == URL
    assert snapshot["source_raw_sha256"] == raw_sha
    assert snapshot["raw_byte_count"] == len(raw)
    assert snapshot["can_execute"] is False
    bindings = client.tables[BINDING_TABLE]
    assert [row["game_id"] for row in bindings] == [
        "espn-401000001", "espn-401000002",
    ]
    for binding, candidate in zip(bindings, sorted(candidates, key=lambda r: r["game_id"])):
        assert binding["snapshot_id"] == snapshot["snapshot_id"]
        assert binding["source_payload_sha256"] == candidate["source_payload_sha256"]
        assert binding["extractor_version"] == EXTRACTOR_VERSION
        assert binding["extractor_code_sha256"] == EXTRACTOR_CODE_SHA256
        assert binding["can_execute"] is False
    event_names = [
        event[0] for event in client.events
        if event[0] in {"storage_upload", "snapshot_insert", "binding_insert"}
    ]
    assert event_names[0] == "storage_upload"
    assert event_names[1] == "snapshot_insert"
    assert event_names[2:] == ["binding_insert", "binding_insert"]
    assert not any(event[0].endswith("_update") for event in client.events)


def test_preserve_skips_existing_rows_and_noncanonical_providers_without_writes():
    raw = _csv_bytes([_raw_row()])
    candidates = _normalized_rows(raw)
    client = FakeRawSourceClient()
    client.tables[storage.TRAINING_TABLE].append({"game_id": "espn-401000001"})

    result = preserve_new_nba_source_rows(
        client,
        season=SEASON,
        source_url=URL,
        raw_bytes=raw,
        observed_at=OBSERVED_ISO,
        candidates=candidates,
    )

    assert result == {"stored": False, "snapshot_id": None, "binding_game_ids": []}
    assert client.objects == {}
    assert client.tables[SNAPSHOT_TABLE] == []
    assert client.tables[BINDING_TABLE] == []
    assert not any(event[0] in {"storage_upload", "snapshot_insert", "binding_insert"} for event in client.events)

    noncanonical = dict(candidates[0], game_id="espn-999", source_provider="ESPN_SCOREBOARD")
    client = FakeRawSourceClient()
    result = preserve_new_nba_source_rows(
        client,
        season=SEASON,
        source_url=URL,
        raw_bytes=raw,
        observed_at=OBSERVED_ISO,
        candidates=[noncanonical],
    )
    assert result["stored"] is False
    assert client.objects == {}
    assert client.tables[SNAPSHOT_TABLE] == []
    assert client.tables[BINDING_TABLE] == []


@pytest.mark.parametrize(
    "mutate,expected",
    [
        (lambda c, raw: raw[:0], "NBA_RAW_SOURCE_RAW_EMPTY"),
        (lambda c, raw: b"x" * (MAX_RAW_SOURCE_BYTES + 1), "NBA_RAW_SOURCE_RAW_TOO_LARGE"),
        (lambda c, raw: raw, "NBA_RAW_SOURCE_URL_INVALID"),
        (lambda c, raw: raw, "NBA_RAW_SOURCE_EXISTING_IDS_READ_FAILED"),
        (lambda c, raw: b"\xff\xfe", "NBA_RAW_SOURCE_EXTRACTOR_FAILED"),
    ],
)
def test_preserve_fails_before_storage_writes(mutate, expected):
    raw = _csv_bytes([_raw_row()])
    candidates = _normalized_rows(raw)
    client = FakeRawSourceClient()
    kwargs = {
        "season": SEASON,
        "source_url": URL,
        "raw_bytes": mutate(client, raw),
        "observed_at": OBSERVED_ISO,
        "candidates": candidates,
    }
    if expected == "NBA_RAW_SOURCE_URL_INVALID":
        kwargs["source_url"] = "https://example.test/wrong.csv"
    if expected == "NBA_RAW_SOURCE_EXISTING_IDS_READ_FAILED":
        client.fail_existing_read = True

    with pytest.raises(NbaRawSourceStorageError) as err:
        preserve_new_nba_source_rows(client, **kwargs)

    assert err.value.code == expected
    assert client.objects == {}
    assert client.tables[SNAPSHOT_TABLE] == []
    assert client.tables[BINDING_TABLE] == []


def test_preserve_rejects_row_mismatch_admission_failure_and_duplicates_before_writes():
    raw = _csv_bytes([_raw_row()])
    candidate = dict(_normalized_rows(raw)[0], home_score=111)
    client = FakeRawSourceClient()
    with pytest.raises(NbaRawSourceStorageError) as err:
        preserve_new_nba_source_rows(
            client,
            season=SEASON,
            source_url=URL,
            raw_bytes=raw,
            observed_at=OBSERVED_ISO,
            candidates=[candidate],
        )
    assert err.value.code == "NBA_RAW_SOURCE_ROW_MISMATCH"
    assert client.objects == {}

    client = FakeRawSourceClient()
    with pytest.raises(NbaRawSourceStorageError) as err:
        preserve_new_nba_source_rows(
            client,
            season=SEASON,
            source_url=URL,
            raw_bytes=raw,
            observed_at="2026-11-01T12:00:00+00:00",
            candidates=[_normalized_rows(raw)[0]],
        )
    assert err.value.code == "NBA_RAW_SOURCE_ROW_MISMATCH"
    assert client.objects == {}
    assert client.tables[SNAPSHOT_TABLE] == []
    assert client.tables[BINDING_TABLE] == []

    duplicate_bytes = _csv_bytes([_raw_row(), _raw_row()])
    duplicate_candidate = _normalized_rows(duplicate_bytes)[0]
    client = FakeRawSourceClient()
    with pytest.raises(NbaRawSourceStorageError) as err:
        preserve_new_nba_source_rows(
            client,
            season=SEASON,
            source_url=URL,
            raw_bytes=duplicate_bytes,
            observed_at=OBSERVED_ISO,
            candidates=[duplicate_candidate],
        )
    assert err.value.code == "NBA_RAW_SOURCE_ROW_NOT_UNIQUE"
    assert client.objects == {}
    assert client.tables[SNAPSHOT_TABLE] == []
    assert client.tables[BINDING_TABLE] == []


def test_preserve_duplicate_retry_is_idempotent_and_conflicts_fail_closed():
    raw = _csv_bytes([_raw_row()])
    candidates = _normalized_rows(raw)
    client = FakeRawSourceClient()
    first = preserve_new_nba_source_rows(
        client,
        season=SEASON,
        source_url=URL,
        raw_bytes=raw,
        observed_at=OBSERVED_ISO,
        candidates=candidates,
    )
    second = preserve_new_nba_source_rows(
        client,
        season=SEASON,
        source_url=URL,
        raw_bytes=raw,
        observed_at=OBSERVED_ISO,
        candidates=candidates,
    )
    assert first == second
    assert len(client.tables[SNAPSHOT_TABLE]) == 1
    assert len(client.tables[BINDING_TABLE]) == 1

    client.tables[BINDING_TABLE][0]["source_payload_sha256"] = "f" * 64
    with pytest.raises(NbaRawSourceStorageError) as err:
        preserve_new_nba_source_rows(
            client,
            season=SEASON,
            source_url=URL,
            raw_bytes=raw,
            observed_at=OBSERVED_ISO,
            candidates=candidates,
        )
    assert err.value.code == "NBA_RAW_SOURCE_BINDING_CONFLICT"

    bad_object = b"different bytes"
    key = next(iter(client.objects))
    client2 = FakeRawSourceClient()
    client2.objects[key] = bad_object
    with pytest.raises(NbaRawSourceStorageError) as err:
        preserve_new_nba_source_rows(
            client2,
            season=SEASON,
            source_url=URL,
            raw_bytes=raw,
            observed_at=OBSERVED_ISO,
            candidates=candidates,
        )
    assert err.value.code in {
        "NBA_RAW_SOURCE_OBJECT_LENGTH_MISMATCH",
        "NBA_RAW_SOURCE_OBJECT_DIGEST_MISMATCH",
    }
    assert client2.tables[SNAPSHOT_TABLE] == []

    conflict_snapshot = FakeRawSourceClient()
    raw_sha = sha256(raw).hexdigest()
    conflict_snapshot.tables[SNAPSHOT_TABLE].append({
        "snapshot_id": str(uuid.uuid4()),
        "provider": "SPORTSDATAVERSE_ESPN",
        "dataset": "SCHEDULES",
        "season": SEASON,
        "source_url": "https://example.test/wrong.csv",
        "source_raw_sha256": raw_sha,
        "raw_byte_count": len(raw),
        "can_execute": False,
    })
    with pytest.raises(NbaRawSourceStorageError) as err:
        preserve_new_nba_source_rows(
            conflict_snapshot,
            season=SEASON,
            source_url=URL,
            raw_bytes=raw,
            observed_at=OBSERVED_ISO,
            candidates=candidates,
        )
    assert err.value.code == "NBA_RAW_SOURCE_SNAPSHOT_CONFLICT"
    assert conflict_snapshot.tables[BINDING_TABLE] == []


@pytest.mark.parametrize("partial_binding", [True, False])
def test_retry_reuses_verified_bindings_when_csv_bytes_change(monkeypatch, partial_binding):
    rows = [_raw_row(), _raw_row(game_id="401000002", home_id="11", away_id="21")]
    original = _csv_bytes(rows)
    changed = _csv_bytes(rows, bom=True, crlf=True)
    client = FakeRawSourceClient()
    candidates = _normalized_rows(original)
    kwargs = dict(season=SEASON, source_url=URL, observed_at=OBSERVED_ISO)

    if partial_binding:
        original_execute = _FakeQuery.execute

        def fail_second_binding(query):
            if (
                query.op == "insert"
                and query.table == BINDING_TABLE
                and len(client.tables[BINDING_TABLE]) == 1
            ):
                raise RuntimeError("interrupted binding write")
            return original_execute(query)

        with monkeypatch.context() as patch:
            patch.setattr(_FakeQuery, "execute", fail_second_binding)
            with pytest.raises(NbaRawSourceStorageError, match="NBA_RAW_SOURCE_BINDING_WRITE_FAILED"):
                preserve_new_nba_source_rows(client, raw_bytes=original, candidates=candidates, **kwargs)
    else:
        preserve_new_nba_source_rows(client, raw_bytes=original, candidates=candidates, **kwargs)
        # Training admission has not committed, so all rows remain candidates.

    retained = [dict(row) for row in client.tables[BINDING_TABLE]]
    result = preserve_new_nba_source_rows(
        client, raw_bytes=changed, candidates=_normalized_rows(changed), **kwargs
    )
    assert result["binding_game_ids"] == sorted(row["game_id"] for row in candidates)
    assert all(row in client.tables[BINDING_TABLE] for row in retained)
    assert len(client.tables[BINDING_TABLE]) == 2
    assert _verify(client, candidates)["raw_source_blockers"] == []
    assert len(client.tables[SNAPSHOT_TABLE]) == (2 if partial_binding else 1)


def test_retry_rejects_damaged_retained_object_before_new_writes():
    rows = [_raw_row(), _raw_row(game_id="401000002", home_id="11", away_id="21")]
    original = _csv_bytes(rows)
    client = FakeRawSourceClient()
    kwargs = dict(season=SEASON, source_url=URL, observed_at=OBSERVED_ISO)
    preserve_new_nba_source_rows(
        client, raw_bytes=original, candidates=_normalized_rows(original)[:1], **kwargs
    )
    client.objects[next(iter(client.objects))] = b"corrupted"
    changed = _csv_bytes(rows, bom=True)
    with pytest.raises(NbaRawSourceStorageError, match="NBA_RAW_SOURCE_OBJECT_LENGTH_MISMATCH"):
        preserve_new_nba_source_rows(
            client, raw_bytes=changed, candidates=_normalized_rows(changed), **kwargs
        )
    assert len(client.tables[BINDING_TABLE]) == 1
    assert len(client.tables[SNAPSHOT_TABLE]) == 1
    assert len(client.objects) == 1


def test_verified_source_commitments_bind_rows_and_extractor_and_ignore_order(monkeypatch):
    rows = [_raw_row(), _raw_row(game_id="401000002", home_id="11", away_id="21")]
    client = FakeRawSourceClient()
    _, bindings, games = _seed_evidence(client, _csv_bytes(rows))
    first = _verify(client, games)
    evidence = first["raw_source_scope_evidence"]
    assert first["raw_source_blockers"] == []
    assert evidence["verified_source_commitment_rows"] == 2
    assert _verify(client, list(reversed(games)))["raw_source_scope_evidence"] == evidence

    changed_client = FakeRawSourceClient()
    changed_rows = [dict(rows[0], home_score="111"), rows[1]]
    _, _, changed_games = _seed_evidence(changed_client, _csv_bytes(changed_rows))
    changed = _verify(changed_client, changed_games)
    assert changed["raw_source_blockers"] == []
    assert changed["raw_source_scope_evidence"]["verified_source_commitments_sha256"] != evidence["verified_source_commitments_sha256"]

    alternate_hash = "a" * 64
    for binding in bindings:
        binding["extractor_version"] = "alternate"
        binding["extractor_code_sha256"] = alternate_hash
    monkeypatch.setattr(replay, "resolve_allowlisted_extractor", lambda version: alternate_hash)
    alternate = _verify(client, games)
    assert alternate["raw_source_blockers"] == []
    assert alternate["raw_source_scope_evidence"]["verified_source_commitments_sha256"] != evidence["verified_source_commitments_sha256"]


def test_preserve_upload_readback_failure_writes_no_metadata():
    raw = _csv_bytes([_raw_row()])
    candidates = _normalized_rows(raw)
    for attribute, expected in (
        ("fail_upload", "NBA_RAW_SOURCE_OBJECT_UPLOAD_FAILED"),
        ("fail_download", "NBA_RAW_SOURCE_OBJECT_READBACK_FAILED"),
    ):
        client = FakeRawSourceClient()
        setattr(client, attribute, True)
        with pytest.raises(NbaRawSourceStorageError) as err:
            preserve_new_nba_source_rows(
                client,
                season=SEASON,
                source_url=URL,
                raw_bytes=raw,
                observed_at=OBSERVED_ISO,
                candidates=candidates,
            )
        assert err.value.code == expected
        assert client.tables[SNAPSHOT_TABLE] == []
        assert client.tables[BINDING_TABLE] == []


# --- Hydration hook --------------------------------------------------------


def test_hydrate_flag_on_stores_raw_source_before_training_upsert(monkeypatch):
    monkeypatch.setenv(RAW_SOURCE_STORAGE_ENABLED_ENV, "true")
    raw = _csv_bytes([_raw_row()], bom=True)
    monkeypatch.setattr(
        hydration,
        "fetch_sportsdataverse_source_capture",
        lambda *_args, **_kwargs: _capture(raw),
    )
    monkeypatch.setattr(
        hydration,
        "fetch_sportsdataverse_games",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("flag-off fetch must not run")
        ),
    )
    client = FakeRawSourceClient()

    result = hydration.hydrate("NBA", [SEASON], client=client, now=CLOCK)

    assert result["fresh_acquisition_new_settled_games"] == 1
    assert client.objects[object_key(SEASON, sha256(raw).hexdigest())] == raw
    assert len(client.tables[SNAPSHOT_TABLE]) == 1
    assert len(client.tables[BINDING_TABLE]) == 1
    assert len(client.tables[storage.TRAINING_TABLE]) == 1
    events = [
        event[0] for event in client.events
        if event[0] in {"storage_upload", "snapshot_insert", "binding_insert", "training_upsert"}
    ]
    assert events[0] == "storage_upload"
    assert events[-1] == "training_upsert"


def test_hydrate_flag_off_keeps_existing_fetch_and_writes_no_raw_evidence(monkeypatch):
    raw = _csv_bytes([_raw_row()])
    rows = [dict(row, _wow_source_observed_at=OBSERVED_ISO) for row in extractor.parse_schedule_rows(raw)]
    monkeypatch.setattr(hydration, "fetch_sportsdataverse_games", lambda *_args, **_kwargs: rows)
    monkeypatch.setattr(
        hydration,
        "fetch_sportsdataverse_source_capture",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("raw capture must stay off")),
    )
    client = FakeRawSourceClient()

    result = hydration.hydrate("NBA", [SEASON], client=client, now=CLOCK)

    assert result["fresh_acquisition_new_settled_games"] == 1
    assert client.objects == {}
    assert client.tables[SNAPSHOT_TABLE] == []
    assert client.tables[BINDING_TABLE] == []
    assert not any(event[0] == "storage_upload" for event in client.events)


def test_hydrate_flag_on_storage_failure_admits_no_training_row(monkeypatch):
    monkeypatch.setenv(RAW_SOURCE_STORAGE_ENABLED_ENV, "true")
    raw = _csv_bytes([_raw_row()])
    monkeypatch.setattr(
        hydration,
        "fetch_sportsdataverse_source_capture",
        lambda *_args, **_kwargs: _capture(raw),
    )
    client = FakeRawSourceClient()
    client.fail_upload = True

    with pytest.raises(hydration.BasketballHydrationError) as err:
        hydration.hydrate("NBA", [SEASON], client=client, now=CLOCK)

    assert "NBA_RAW_SOURCE_OBJECT_UPLOAD_FAILED" in str(err.value)
    assert isinstance(err.value.__cause__, NbaRawSourceStorageError)
    assert client.tables[storage.TRAINING_TABLE] == []
    assert client.tables[SNAPSHOT_TABLE] == []
    assert client.tables[BINDING_TABLE] == []


def test_hydrate_flag_on_with_no_new_rows_writes_no_object_or_metadata(monkeypatch):
    monkeypatch.setenv(RAW_SOURCE_STORAGE_ENABLED_ENV, "true")
    raw = _csv_bytes([_raw_row()])
    monkeypatch.setattr(
        hydration,
        "fetch_sportsdataverse_source_capture",
        lambda *_args, **_kwargs: _capture(raw),
    )
    client = FakeRawSourceClient()
    client.tables[storage.TRAINING_TABLE].append({"game_id": "espn-401000001"})

    result = hydration.hydrate("NBA", [SEASON], client=client, now=CLOCK)

    assert result["fresh_acquisition_new_settled_games"] == 0
    assert client.objects == {}
    assert client.tables[SNAPSHOT_TABLE] == []
    assert client.tables[BINDING_TABLE] == []
    assert not any(
        event[0] == "training_upsert" and event[1] == storage.TRAINING_TABLE
        for event in client.events
    )


def test_fetch_source_capture_uses_exact_bytes_and_rejects_bad_payloads(monkeypatch):
    monkeypatch.setattr(
        hydration,
        "source_readiness",
        lambda *_args: SimpleNamespace(ready_for_candidate_training=True, blockers=()),
    )
    raw = _csv_bytes([_raw_row()], bom=True, crlf=True)

    class Response:
        status_code = 200
        text = None
        content = raw

    class Session:
        @staticmethod
        def get(*_args, **_kwargs):
            return Response()

    capture = hydration.fetch_sportsdataverse_source_capture(
        "NBA", SEASON, session=Session()
    )
    assert capture["body"] == raw
    assert capture["source_url"] == URL
    assert capture["season"] == SEASON
    assert capture["rows"][0]["game_id"] == "401000001"

    bad_payloads = (
        (b"", "SPORTSDATAVERSE_ESPN_RAW_EMPTY"),
        (b"\xff\xfe", "SPORTSDATAVERSE_ESPN_RAW_DECODE_FAILED"),
        (b"game_id,game_date\n1,2026-11-08\n", "SPORTSDATAVERSE_ESPN_SCHEMA_DRIFT"),
        (b"x" * (MAX_RAW_SOURCE_BYTES + 1), "SPORTSDATAVERSE_ESPN_RAW_TOO_LARGE"),
    )
    for payload, expected in bad_payloads:
        Response.content = payload
        with pytest.raises(hydration.BasketballHydrationError) as err:
            hydration.fetch_sportsdataverse_source_capture(
                "NBA", SEASON, session=Session()
            )
        assert expected in str(err.value)


# --- Replay verification ---------------------------------------------------


def test_corpus_replay_takes_both_flags_only_from_raw_evidence():
    _rows, raw_summary, _ok = replay._corpus_replay(
        [],
        [],
        None,
        source_payload_archives=[],
        raw_source_evidence={
            "source_payload_raw_bytes_persisted": True,
            "source_payload_hash_independently_recomputable": True,
        },
    )
    assert raw_summary["source_payload_raw_bytes_persisted"] is True
    assert raw_summary["source_payload_hash_independently_recomputable"] is True
    assert raw_summary["source_payload_archive_rows_matched"] == 0

    _rows, partial_summary, _ok = replay._corpus_replay(
        [],
        [],
        None,
        raw_source_evidence={"source_payload_raw_bytes_persisted": True},
    )
    assert partial_summary["source_payload_raw_bytes_persisted"] is False
    assert partial_summary["source_payload_hash_independently_recomputable"] is False
    assert partial_summary["raw_source_proof_kind"] == replay.RAW_SOURCE_PROOF_NONE

    # #3200 counterexample: recomputable hash alone cannot clear either flag.
    _rows, hash_only_summary, _ok = replay._corpus_replay(
        [],
        [],
        None,
        raw_source_evidence={
            "source_payload_hash_independently_recomputable": True
        },
    )
    assert hash_only_summary["source_payload_raw_bytes_persisted"] is False
    assert (
        hash_only_summary["source_payload_hash_independently_recomputable"]
        is False
    )
    assert hash_only_summary["raw_source_proof_kind"] == (
        replay.RAW_SOURCE_PROOF_NONE
    )


def test_replay_verifies_raw_bytes_recomputed_digest_and_ignores_start_backfill():
    raw = _csv_bytes([_raw_row()], bom=True, crlf=True)
    client = FakeRawSourceClient()
    _snapshots, _bindings, normalized = _seed_evidence(client, raw)
    training_row = dict(normalized[0], scheduled_start_utc=None)
    training_row["scheduled_start_utc"] = "2020-01-01T00:00:00+00:00"
    training_row["source_retrieved_at"] = "2026-11-11T12:00:00+00:00"

    result = _verify(client, [training_row])

    assert result["source_payload_raw_bytes_persisted"] is True
    assert result["source_payload_hash_independently_recomputable"] is True
    assert result["raw_source_blockers"] == []
    assert result["raw_source_evaluated_game_rows"] == 1
    assert result["raw_source_raw_object_verified_rows"] == 1
    assert result["raw_source_digest_recomputed_rows"] == 1
    assert result["raw_source_snapshot_inventory_status"] == replay.RAW_SOURCE_SNAPSHOT_INVENTORY_READY
    assert result["raw_source_binding_inventory_status"] == replay.RAW_SOURCE_BINDING_INVENTORY_READY


def test_replay_empty_corpus_never_sets_either_flag():
    raw = _csv_bytes([_raw_row()])
    client = FakeRawSourceClient()
    _seed_evidence(client, raw)

    result = _verify(client, [])

    assert result["source_payload_raw_bytes_persisted"] is False
    assert result["source_payload_hash_independently_recomputable"] is False
    assert "RAW_SOURCE_EVIDENCE_EMPTY" in result["raw_source_blockers"]
    assert result["raw_source_proof_kind"] == replay.RAW_SOURCE_PROOF_NONE
    assert result["raw_source_prospective_cohort_proven"] is False
    assert result["raw_source_historical_corpus_proven"] is False


def test_replay_scope_counts_reconcile_and_distinguish_proof_kinds():
    raw = _csv_bytes([_raw_row()])
    client = FakeRawSourceClient()
    _snapshots, _bindings, normalized = _seed_evidence(client, raw)
    current_row = dict(normalized[0])

    full_corpus = _verify(client, [current_row])
    assert full_corpus["raw_source_scope_min_season"] == 2027
    assert full_corpus["raw_source_full_corpus_game_rows"] == 1
    assert full_corpus["raw_source_evaluated_game_rows"] == 1
    assert full_corpus["raw_source_excluded_game_rows"] == 0
    assert full_corpus["raw_source_out_of_scope_game_rows"] == 0
    assert (
        full_corpus["raw_source_evaluated_game_rows"]
        + full_corpus["raw_source_excluded_game_rows"]
        == full_corpus["raw_source_full_corpus_game_rows"]
    )
    assert full_corpus["raw_source_cohort_reconciliation_valid"] is True
    assert full_corpus["raw_source_proof_kind"] == (
        replay.RAW_SOURCE_PROOF_HISTORICAL
    )
    assert full_corpus["raw_source_prospective_cohort_proven"] is True
    assert full_corpus["raw_source_historical_corpus_proven"] is True
    assert len(full_corpus["raw_source_evaluated_cohort_sha256"]) == 64
    assert len(full_corpus["raw_source_excluded_cohort_sha256"]) == 64

    old_row = dict(current_row)
    old_row.update({
        "game_id": "espn-history-2026-0",
        "season": 2026,
        "game_date": "2025-12-01",
    })
    prospective = _verify(client, [old_row, current_row])
    assert prospective["raw_source_full_corpus_game_rows"] == 2
    assert prospective["raw_source_evaluated_game_rows"] == 1
    assert prospective["raw_source_excluded_game_rows"] == 1
    assert prospective["raw_source_out_of_scope_game_rows"] == 1
    assert (
        prospective["raw_source_evaluated_game_rows"]
        + prospective["raw_source_excluded_game_rows"]
        == prospective["raw_source_full_corpus_game_rows"]
    )
    assert prospective["raw_source_cohort_reconciliation_valid"] is True
    assert prospective["raw_source_proof_kind"] == (
        replay.RAW_SOURCE_PROOF_PROSPECTIVE
    )
    assert prospective["raw_source_prospective_cohort_proven"] is True
    assert prospective["raw_source_historical_corpus_proven"] is False
    assert prospective["source_payload_raw_bytes_persisted"] is True
    assert prospective["source_payload_hash_independently_recomputable"] is True
    assert (
        prospective["raw_source_evaluated_cohort_sha256"]
        == full_corpus["raw_source_evaluated_cohort_sha256"]
    )
    assert (
        prospective["raw_source_excluded_cohort_sha256"]
        != full_corpus["raw_source_excluded_cohort_sha256"]
    )


@pytest.mark.parametrize(
    "tamper,expected",
    [
        (lambda c, snapshots, bindings, games, key: c.objects.__setitem__(key, c.objects[key].replace(b"110", b"111", 1)), "RAW_SOURCE_OBJECT_DIGEST_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: c.objects.__setitem__(key, c.objects[key][:-1]), "RAW_SOURCE_OBJECT_LENGTH_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: c.objects.__setitem__(key, b""), "RAW_SOURCE_OBJECT_EMPTY"),
        (lambda c, snapshots, bindings, games, key: c.objects.__setitem__(key, b"x" * (MAX_RAW_SOURCE_BYTES + 1)), "RAW_SOURCE_OBJECT_OVERSIZE"),
        (lambda c, snapshots, bindings, games, key: c.objects.pop(key), "RAW_SOURCE_OBJECT_MISSING"),
        (lambda c, snapshots, bindings, games, key: c.download_overrides.__setitem__(key, FakeStorageError("timeout")), "RAW_SOURCE_OBJECT_READ_ERROR"),
        (lambda c, snapshots, bindings, games, key: games[0].__setitem__("home_score", 111), "RAW_SOURCE_ROW_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: games[0].__setitem__("source_endpoint", "https://example.test/wrong.csv"), "RAW_SOURCE_ROW_IDENTITY_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: games[0].__setitem__("source_provider", "ESPN_SCOREBOARD"), "RAW_SOURCE_ROW_IDENTITY_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: games[0].__setitem__("season", 2028), "RAW_SOURCE_ROW_IDENTITY_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: games[0].__setitem__("source_retrieved_at", "2026-11-01T12:00:00+00:00"), "RAW_SOURCE_ROW_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: games[0].__setitem__("source_retrieved_at", "not-a-time"), "RAW_SOURCE_ROW_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: snapshots[0].__setitem__("raw_byte_count", snapshots[0]["raw_byte_count"] + 1), "RAW_SOURCE_OBJECT_LENGTH_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: snapshots[0].__setitem__("source_raw_sha256", "c" * 64), "RAW_SOURCE_OBJECT_MISSING"),
        (lambda c, snapshots, bindings, games, key: games[0].__setitem__("source_payload_sha256", "b" * 64), "RAW_SOURCE_DIGEST_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: bindings[0].__setitem__("source_payload_sha256", "b" * 64), "RAW_SOURCE_DIGEST_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: bindings[0].__setitem__("extractor_version", "OTHER"), "RAW_SOURCE_EXTRACTOR_NOT_ALLOWLISTED"),
        (lambda c, snapshots, bindings, games, key: bindings[0].__setitem__("extractor_code_sha256", "f" * 64), "RAW_SOURCE_EXTRACTOR_CODE_HASH_MISMATCH"),
        (lambda c, snapshots, bindings, games, key: snapshots[0].__setitem__("season", 2028), "RAW_SOURCE_SNAPSHOT_MALFORMED"),
        (lambda c, snapshots, bindings, games, key: c.tables[replay.RAW_SOURCE_SNAPSHOT_TABLE].clear(), "RAW_SOURCE_SNAPSHOT_MISSING"),
        (lambda c, snapshots, bindings, games, key: c.tables[replay.RAW_SOURCE_BINDING_TABLE].clear(), "RAW_SOURCE_BINDING_MISSING"),
        (lambda c, snapshots, bindings, games, key: c.tables[replay.RAW_SOURCE_BINDING_TABLE].append(dict(bindings[0])), "RAW_SOURCE_BINDINGS_DUPLICATE"),
        (lambda c, snapshots, bindings, games, key: c.tables[replay.RAW_SOURCE_SNAPSHOT_TABLE].append(dict(snapshots[0], snapshot_id=str(uuid.uuid4()))), "RAW_SOURCE_SNAPSHOTS_DUPLICATE"),
        (lambda c, snapshots, bindings, games, key: bindings[0].__setitem__("can_execute", True), "RAW_SOURCE_BINDING_MALFORMED"),
    ],
)
def test_replay_tampered_or_missing_evidence_sets_both_flags_false(tamper, expected):
    raw = _csv_bytes([_raw_row()])
    client = FakeRawSourceClient()
    snapshots, bindings, normalized = _seed_evidence(client, raw)
    training_row = dict(normalized[0])
    key = next(iter(client.objects))
    tamper(client, snapshots, bindings, [training_row], key)

    result = _verify(client, [training_row])

    assert result["source_payload_raw_bytes_persisted"] is False
    assert result["source_payload_hash_independently_recomputable"] is False
    assert expected in result["raw_source_blockers"]


def test_replay_duplicate_admitted_csv_rows_fail_closed():
    raw = _csv_bytes([_raw_row(), _raw_row()])
    client = FakeRawSourceClient()
    snapshots, bindings, normalized = _seed_evidence(client, raw)
    del client.tables[BINDING_TABLE][1:]
    training_row = dict(normalized[0])

    result = _verify(client, [training_row])

    assert result["source_payload_raw_bytes_persisted"] is False
    assert result["source_payload_hash_independently_recomputable"] is False
    assert "RAW_SOURCE_ROW_NOT_UNIQUE" in result["raw_source_blockers"]


def test_replay_extractor_failure_on_invalid_stored_bytes():
    bad = b"\xff\xfe\x00"
    client = FakeRawSourceClient()
    snapshots, bindings, normalized = _seed_evidence(client, _csv_bytes([_raw_row()]))
    old_key = next(iter(client.objects))
    new_key = object_key(SEASON, sha256(bad).hexdigest())
    client.objects.pop(old_key)
    client.objects[new_key] = bad
    snapshots[0]["source_raw_sha256"] = sha256(bad).hexdigest()
    snapshots[0]["raw_byte_count"] = len(bad)
    training_row = dict(normalized[0])

    result = _verify(client, [training_row])

    assert result["source_payload_raw_bytes_persisted"] is False
    assert result["source_payload_hash_independently_recomputable"] is False
    assert "RAW_SOURCE_EXTRACTOR_FAILED" in result["raw_source_blockers"]


def test_replay_inventory_types_absent_read_error_and_empty():
    class _AbsentDb:
        def table(self, name):
            class _Q:
                def select(self, *_args, **_kwargs):
                    return self

                def order(self, *_args, **_kwargs):
                    return self

                def range(self, *_args, **_kwargs):
                    return self

                def execute(self):
                    raise RuntimeError(f'relation "{name}" does not exist')

            return _Q()

    snapshots, bindings, inventory = replay._read_raw_source_inventory(_AbsentDb())
    assert snapshots == [] and bindings == []
    assert inventory["raw_source_snapshot_inventory_status"] == replay.RAW_SOURCE_SNAPSHOT_INVENTORY_ABSENT
    assert inventory["raw_source_binding_inventory_status"] == replay.RAW_SOURCE_BINDING_INVENTORY_ABSENT
    games = [dict(_normalized_rows(_csv_bytes([_raw_row()]))[0])]
    result = replay._verify_raw_source_evidence(_AbsentDb(), games, [], [], inventory)
    assert result["source_payload_raw_bytes_persisted"] is False
    assert replay.RAW_SOURCE_SNAPSHOT_INVENTORY_ABSENT in result["raw_source_blockers"]
    assert replay.RAW_SOURCE_BINDING_INVENTORY_ABSENT in result["raw_source_blockers"]

    class _ReadErrorDb:
        def table(self, name):
            class _Q:
                def select(self, *_args, **_kwargs):
                    return self

                def order(self, *_args, **_kwargs):
                    return self

                def range(self, *_args, **_kwargs):
                    return self

                def execute(self):
                    raise RuntimeError(f"timeout reading {name}")

            return _Q()

    _, _, inventory = replay._read_raw_source_inventory(_ReadErrorDb())
    assert inventory["raw_source_snapshot_inventory_status"] == replay.RAW_SOURCE_SNAPSHOT_INVENTORY_READ_ERROR
    assert inventory["raw_source_binding_inventory_status"] == replay.RAW_SOURCE_BINDING_INVENTORY_READ_ERROR
    result = replay._verify_raw_source_evidence(_ReadErrorDb(), games, [], [], inventory)
    assert result["source_payload_raw_bytes_persisted"] is False
    assert replay.RAW_SOURCE_SNAPSHOT_INVENTORY_READ_ERROR in result["raw_source_blockers"]
    assert replay.RAW_SOURCE_BINDING_INVENTORY_READ_ERROR in result["raw_source_blockers"]

    empty = FakeRawSourceClient()
    _, _, inventory = replay._read_raw_source_inventory(empty)
    assert inventory["raw_source_snapshot_inventory_status"] == replay.RAW_SOURCE_SNAPSHOT_INVENTORY_EMPTY
    assert inventory["raw_source_binding_inventory_status"] == replay.RAW_SOURCE_BINDING_INVENTORY_EMPTY
