"""Historical W3STD NBA source archive manifest, backfill and receipt tests.

These tests prove deterministic manifest derivation and idempotent,
fail-closed backfill/verification mechanics against a synthetic source set and
in-memory client. They do not invent a real receipt, provision storage or claim
certification. The committed real manifest pins are checked read-only.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
import sys
import types

import pytest

from v17 import nba_w3std_historical_archive as archive
from v17.nba_w3std_historical_source_manifest import (
    DATASET,
    EXTRACTOR_CODE_SHA256,
    EXTRACTOR_VERSION,
    MAX_RAW_SOURCE_BYTES,
    PROVIDER,
    SOURCE_URL_TEMPLATE,
    TERMINAL_AUTHORITY,
    NbaHistoricalSourceManifestError,
    build_manifest,
    canonical_json,
    canonical_sha256,
    derive_season_games,
    load_manifest,
    manifest_bytes,
    row_payload_sha256,
    verify_manifest_against_raw,
)

ENGINE_ROOT = Path(__file__).resolve().parent.parent
COMMITTED_MANIFEST = (
    ENGINE_ROOT
    / "v17"
    / "datasets"
    / "nba_w3std_historical_source_manifest_2024_2026.json"
)
COMMITTED_MANIFEST_SHA256 = (
    "44c9b4b62445ca9eb5241b44fef3aa59991808319e67fa89a0f9e1b3485e48fc"
)
COMMIT_SHA = "a" * 40
VERIFIED_AT = "2026-12-19T00:00:00Z"


# --------------------------------------------------------------------------
# Synthetic source builder
# --------------------------------------------------------------------------

def _csv_bytes(rows: list[dict[str, str]]) -> bytes:
    fieldnames = [
        "game_id",
        "season",
        "game_date",
        "game_date_time",
        "home_id",
        "away_id",
        "home_score",
        "away_score",
        "status_type_completed",
        "status_type_description",
        "season_type",
        "type_abbreviation",
        "venue",
    ]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames)
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue().encode("utf-8")


def _row(
    game_id: str,
    *,
    season: str = "2024",
    home_score: str = "101",
    away_score: str = "99",
    completed: str = "1",
    season_type: str = "2",
    type_abbreviation: str = "STD",
) -> dict[str, str]:
    return {
        "game_id": game_id,
        "season": season,
        "game_date": "2023-10-24",
        "game_date_time": "2023-10-25T00:00Z",
        "home_id": "13",
        "away_id": "14",
        "home_score": home_score,
        "away_score": away_score,
        "status_type_completed": completed,
        "status_type_description": "Final" if completed == "1" else "Scheduled",
        "season_type": season_type,
        "type_abbreviation": type_abbreviation,
        "venue": "Test Arena",
    }


def _default_rows() -> list[dict[str, str]]:
    return [
        _row("101"),
        _row("102", home_score="95", away_score="100"),
        _row("103", season_type="3", type_abbreviation="STD"),
        _row("104", completed="0", home_score="0", away_score="0"),
    ]


def _event_manifest_for(raw: bytes, *, excluded: list[str] | None = None) -> dict:
    games = derive_season_games(raw, 2024)
    return {
        "sport": "NBA",
        "schema": "SYNTHETIC_EVENT_MANIFEST_V1",
        "seasons": {
            "2024": {
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                "completed_games": len(games["completed"]),
                "standings_games": len(games["standings"]),
                "excluded_count": len(games["excluded_event_ids"]),
                "excluded_event_ids": (
                    list(games["excluded_event_ids"])
                    if excluded is None
                    else excluded
                ),
            }
        },
    }


def _build_synthetic_manifest(
    raw: bytes, *, excluded: list[str] | None = None, mutate_event=None
) -> tuple[dict, bytes]:
    event = _event_manifest_for(raw, excluded=excluded)
    if mutate_event is not None:
        mutate_event(event)
    event_bytes = canonical_json(event).encode("utf-8")
    manifest = build_manifest(
        {2024: raw},
        event_bytes,
        seasons=[2024],
        corpus_manifest_bytes=None,
        expected_event_manifest_sha256=None,
        expected_corpus_manifest_sha256=None,
        expected_corpus_dataset_sha256=None,
        event_manifest_path="synthetic/event_manifest.json",
        corpus_manifest_path="synthetic/corpus_manifest.json",
    )
    return manifest, event_bytes


@pytest.fixture
def synthetic(tmp_path: Path) -> dict:
    raw = _csv_bytes(_default_rows())
    manifest, _ = _build_synthetic_manifest(raw)
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "nba_schedule_2024.csv").write_bytes(raw)
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_bytes(manifest_bytes(manifest))
    plan = archive.build_plan(
        manifest_path, source_dir, expected_manifest_sha256=None
    )
    return {
        "tmp_path": tmp_path,
        "raw": raw,
        "manifest": manifest,
        "manifest_path": manifest_path,
        "source_dir": source_dir,
        "plan": plan,
    }


# --------------------------------------------------------------------------
# In-memory fake Supabase client
# --------------------------------------------------------------------------

class FakeDbError(Exception):
    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


class FakeStorageError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class FakeResult:
    def __init__(self, data):
        self.data = data


class FakeStorageBucket:
    def __init__(self, client: "FakeClient", name: str) -> None:
        self.client = client
        self.name = name

    def upload(self, path: str, file: bytes, file_options=None):
        self.client.upload_calls.append(
            (self.name, path, bytes(file), dict(file_options or {}))
        )
        store = self.client.storage_objects.setdefault(self.name, {})
        if path in store:
            raise FakeStorageError("The resource already exists", status_code=409)
        store[path] = bytes(file)
        return {"path": path}

    def download(self, path: str) -> bytes:
        self.client.download_calls.append((self.name, path))
        store = self.client.storage_objects.get(self.name, {})
        if path not in store:
            raise FakeStorageError("Object not found", status_code=404)
        return store[path]


class FakeStorage:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client

    def from_(self, name: str) -> FakeStorageBucket:
        return FakeStorageBucket(self.client, name)


class FakeQuery:
    def __init__(self, client: "FakeClient", table_name: str) -> None:
        self.client = client
        self.table_name = table_name
        self.mode = "select"
        self.fields = None
        self.filters: list[tuple[str, object]] = []
        self.in_filter: tuple[str, list] | None = None
        self.order_by: str | None = None
        self.range_bounds: tuple[int, int] | None = None
        self.insert_rows = None

    def select(self, fields: str):
        self.mode = "select"
        self.fields = fields
        return self

    def insert(self, rows):
        self.mode = "insert"
        self.insert_rows = rows
        return self

    def eq(self, column: str, value):
        self.filters.append((column, value))
        return self

    def in_(self, column: str, values):
        self.in_filter = (column, list(values))
        return self

    def order(self, column: str):
        self.order_by = column
        return self

    def range(self, start: int, end: int):
        self.range_bounds = (start, end)
        return self

    def _insert(self):
        rows = self.insert_rows if isinstance(self.insert_rows, list) else [self.insert_rows]
        table = self.client.tables.setdefault(self.table_name, [])
        prepared = []
        for row in rows:
            item = dict(row)
            if self.table_name == archive.SNAPSHOT_TABLE:
                key = (
                    item.get("provider"),
                    item.get("dataset"),
                    item.get("season"),
                    item.get("source_raw_sha256"),
                )
                if any(
                    (
                        existing.get("provider"),
                        existing.get("dataset"),
                        existing.get("season"),
                        existing.get("source_raw_sha256"),
                    )
                    == key
                    for existing in table
                ):
                    raise FakeDbError(
                        "duplicate key value violates unique constraint", "23505"
                    )
                self.client.snapshot_seq += 1
                item.setdefault("snapshot_id", f"snap-{self.client.snapshot_seq}")
            elif self.table_name == archive.BINDING_TABLE:
                if any(
                    existing.get("game_id") == item.get("game_id")
                    for existing in table
                ):
                    raise FakeDbError(
                        "duplicate key value violates unique constraint", "23505"
                    )
            prepared.append(item)
        table.extend(prepared)
        self.client.insert_calls.append((self.table_name, len(prepared)))
        return FakeResult([dict(item) for item in prepared])

    def execute(self):
        if self.mode == "insert":
            return self._insert()
        table = self.client.tables.setdefault(self.table_name, [])
        out = []
        for row in table:
            if any(row.get(column) != value for column, value in self.filters):
                continue
            if self.in_filter is not None:
                column, values = self.in_filter
                if row.get(column) not in values:
                    continue
            out.append(dict(row))
        if self.order_by is not None:
            out.sort(key=lambda item: str(item.get(self.order_by)))
        if self.range_bounds is not None:
            start, end = self.range_bounds
            out = out[start : end + 1]
        if self.fields:
            projected = [field.strip() for field in self.fields.split(",") if field.strip()]
            out = [{field: row.get(field) for field in projected} for row in out]
        return FakeResult(out)


class FakeClient:
    def __init__(self) -> None:
        self.tables = {
            archive.SNAPSHOT_TABLE: [],
            archive.BINDING_TABLE: [],
            archive.TRAINING_TABLE: [],
        }
        self.storage_objects: dict[str, dict[str, bytes]] = {}
        self.upload_calls: list[tuple] = []
        self.download_calls: list[tuple] = []
        self.insert_calls: list[tuple[str, int]] = []
        self.snapshot_seq = 0
        self.storage = FakeStorage(self)

    def table(self, name: str) -> FakeQuery:
        return FakeQuery(self, name)


def _install_contract(
    monkeypatch,
    *,
    extractor_code: str = EXTRACTOR_CODE_SHA256,
    bucket: str = archive.RAW_BUCKET,
) -> None:
    extractor = types.ModuleType("v17.nba_raw_source_extractor")
    extractor.EXTRACTOR_VERSION = EXTRACTOR_VERSION
    extractor.PROVIDER = PROVIDER
    extractor.DATASET = DATASET
    extractor.MAX_RAW_SOURCE_BYTES = MAX_RAW_SOURCE_BYTES
    extractor.extractor_code_sha256 = lambda: extractor_code
    extractor.source_payload_sha256 = lambda row: row_payload_sha256(row)
    storage = types.ModuleType("v17.nba_raw_source_storage")
    storage.RAW_BUCKET = bucket
    storage.SNAPSHOT_TABLE = archive.SNAPSHOT_TABLE
    storage.BINDING_TABLE = archive.BINDING_TABLE
    storage.EXTRACTOR_CODE_SHA256 = EXTRACTOR_CODE_SHA256
    storage.object_key = (
        lambda season, sha: f"nba/sportsdataverse/schedules/{season}/{sha}.csv"
    )
    storage.canonical_source_url = lambda season: SOURCE_URL_TEMPLATE.format(
        season=season
    )
    monkeypatch.setitem(sys.modules, "v17.nba_raw_source_extractor", extractor)
    monkeypatch.setitem(sys.modules, "v17.nba_raw_source_storage", storage)


def _seed_training_rows(client: FakeClient, plan: dict) -> None:
    rows = []
    for season, season_plan in plan["seasons"].items():
        for game in season_plan["completed_games"]:
            expected = archive._training_expected(
                game["row"], season, season_plan["source_url"]
            )
            expected["source_payload_sha256"] = game["source_payload_sha256"]
            expected["source_retrieved_at"] = VERIFIED_AT
            rows.append(expected)
    client.tables[archive.TRAINING_TABLE].extend(rows)


# --------------------------------------------------------------------------
# Committed manifest pins
# --------------------------------------------------------------------------

def test_committed_manifest_matches_reconciled_counts_and_pins():
    raw = COMMITTED_MANIFEST.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == COMMITTED_MANIFEST_SHA256
    manifest, digest = load_manifest(COMMITTED_MANIFEST)
    assert digest == COMMITTED_MANIFEST_SHA256
    assert manifest["expected_standings_game_count"] == 3690
    assert manifest["expected_completed_game_count"] == 3970
    assert manifest["excluded_nonstandings_count"] == 280
    assert manifest["expected_completed_game_count"] == 3690 + 280
    assert manifest["can_execute"] is False
    assert manifest["probability_publishable"] is False
    assert manifest["terminal_authority"] == TERMINAL_AUTHORITY
    assert manifest["extractor_code_sha256"] == EXTRACTOR_CODE_SHA256
    assert manifest["extractor_version"] == EXTRACTOR_VERSION
    assert manifest["dataset"] == DATASET
    assert manifest["provider"] == PROVIDER
    assert sorted(manifest["seasons"]) == ["2024", "2025", "2026"]
    expected_season_counts = {
        "2024": (1320, 1230, 90),
        "2025": (1324, 1230, 94),
        "2026": (1326, 1230, 96),
    }
    for season, (completed, standings, nonstandings) in expected_season_counts.items():
        entry = manifest["seasons"][season]
        assert entry["completed_game_count"] == completed
        assert entry["standings_game_count"] == standings
        assert entry["nonstandings_count"] == nonstandings
        assert completed == standings + nonstandings
        assert len(entry["source_raw_sha256"]) == 64
        assert len(entry["completed_games_sha256"]) == 64
        assert len(entry["standings_games_sha256"]) == 64
    assert manifest["event_manifest"]["sha256"] == (
        "fea72c8bc149d4703a1cdf760dbb39d7e13b190fa80bb746120e314c43a31127"
    )
    assert manifest["fixed_window_corpus_manifest"]["sha256"] == (
        "f4be186836bddd37705090ee03dae602a3a5add4e11b4cecef1516a6b1c2b44d"
    )
    assert manifest["fixed_window_corpus_manifest"]["row_count"] == 3970


# --------------------------------------------------------------------------
# Manifest derivation and tamper rejection
# --------------------------------------------------------------------------

def test_synthetic_manifest_derives_counts_and_deterministic_hash():
    raw = _csv_bytes(_default_rows())
    manifest, _ = _build_synthetic_manifest(raw)
    assert manifest["expected_completed_game_count"] == 3
    assert manifest["expected_standings_game_count"] == 2
    assert manifest["excluded_nonstandings_count"] == 1
    assert manifest["seasons"]["2024"]["source_raw_sha256"] == hashlib.sha256(
        raw
    ).hexdigest()
    assert manifest["can_execute"] is False
    verified = verify_manifest_against_raw(manifest, {2024: raw})
    assert verified["expected_standings_game_count"] == 2
    assert [g["game_id"] for g in verified["seasons"][2024]["standings"]] == [
        "espn-101",
        "espn-102",
    ]
    assert verified["seasons"][2024]["excluded_event_ids"] == ["103"]
    assert manifest_bytes(manifest) == manifest_bytes(build_manifest(
        {2024: raw},
        canonical_json(_event_manifest_for(raw)).encode("utf-8"),
        seasons=[2024],
        corpus_manifest_bytes=None,
        expected_event_manifest_sha256=None,
        expected_corpus_manifest_sha256=None,
        expected_corpus_dataset_sha256=None,
        event_manifest_path="synthetic/event_manifest.json",
        corpus_manifest_path="synthetic/corpus_manifest.json",
    ))


def test_manifest_rejects_tampered_raw_and_counts():
    raw = _csv_bytes(_default_rows())
    manifest, _ = _build_synthetic_manifest(raw)
    with pytest.raises(NbaHistoricalSourceManifestError) as exc:
        verify_manifest_against_raw(manifest, {2024: raw + b"\n"})
    assert exc.value.code == "NBA_SOURCE_MANIFEST_ENTRY_MISMATCH"

    bad = json.loads(json.dumps(manifest))
    bad["expected_standings_game_count"] = 3690
    with pytest.raises(NbaHistoricalSourceManifestError) as exc:
        verify_manifest_against_raw(bad, {2024: raw})
    assert exc.value.code == "NBA_SOURCE_MANIFEST_COUNT_MISMATCH"

    bad = json.loads(json.dumps(manifest))
    bad["excluded_nonstandings_count"] = 0
    with pytest.raises(NbaHistoricalSourceManifestError) as exc:
        verify_manifest_against_raw(bad, {2024: raw})
    assert exc.value.code == "NBA_SOURCE_MANIFEST_COUNT_MISMATCH"


def test_manifest_rejects_duplicate_event_and_excluded_mismatch():
    rows = _default_rows() + [_row("101", home_score="88")]
    raw = _csv_bytes(rows)
    with pytest.raises(NbaHistoricalSourceManifestError) as exc:
        _build_synthetic_manifest(raw)
    assert exc.value.code == "NBA_SOURCE_DUPLICATE_EVENT"

    raw = _csv_bytes(_default_rows())
    with pytest.raises(NbaHistoricalSourceManifestError) as exc:
        _build_synthetic_manifest(raw, excluded=["103", "999"])
    assert exc.value.code == "NBA_SOURCE_MANIFEST_EXCLUDED_IDS_MISMATCH"

    def wrong_standings(event):
        event["seasons"]["2024"]["standings_games"] = 3

    with pytest.raises(NbaHistoricalSourceManifestError) as exc:
        _build_synthetic_manifest(raw, mutate_event=wrong_standings)
    assert exc.value.code == "NBA_SOURCE_MANIFEST_STANDINGS_COUNT_MISMATCH"

    def wrong_source_sha(event):
        event["seasons"]["2024"]["source_sha256"] = "0" * 64

    with pytest.raises(NbaHistoricalSourceManifestError) as exc:
        _build_synthetic_manifest(raw, mutate_event=wrong_source_sha)
    assert exc.value.code == "NBA_SOURCE_MANIFEST_HASH_MISMATCH"


def test_build_plan_rejects_modified_local_source(synthetic):
    (synthetic["source_dir"] / "nba_schedule_2024.csv").write_bytes(
        synthetic["raw"] + b"\n"
    )
    synthetic_sha = hashlib.sha256(synthetic["manifest_path"].read_bytes()).hexdigest()
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.build_plan(
            synthetic["manifest_path"],
            synthetic["source_dir"],
            expected_manifest_sha256=synthetic_sha,
        )
    assert exc.value.code == "NBA_SOURCE_MANIFEST_ENTRY_MISMATCH"


def test_build_plan_requires_canonical_manifest_pin(synthetic):
    from v17.nba_w3std_historical_source_manifest import (
        CANONICAL_MANIFEST_RELATIVE_PATH,
        CANONICAL_MANIFEST_SHA256,
    )

    assert CANONICAL_MANIFEST_SHA256 == COMMITTED_MANIFEST_SHA256
    assert ENGINE_ROOT / CANONICAL_MANIFEST_RELATIVE_PATH == COMMITTED_MANIFEST
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.build_plan(synthetic["manifest_path"], synthetic["source_dir"])
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_SOURCE_MANIFEST_PIN_MISMATCH"
    synthetic_sha = hashlib.sha256(synthetic["manifest_path"].read_bytes()).hexdigest()
    plan = archive.build_plan(
        synthetic["manifest_path"],
        synthetic["source_dir"],
        expected_manifest_sha256=synthetic_sha,
    )
    assert plan["expected_standings_game_count"] == 2
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.build_plan(
            synthetic["manifest_path"],
            synthetic["source_dir"],
            expected_manifest_sha256="not-a-sha",
        )
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_SOURCE_MANIFEST_PIN_INVALID"


# --------------------------------------------------------------------------
# Helpers and storage contract
# --------------------------------------------------------------------------

def test_object_key_and_source_url_follow_storage_contract():
    sha = "b" * 64
    assert archive.object_key(2024, sha) == (
        f"nba/sportsdataverse/schedules/2024/{sha}.csv"
    )
    assert archive.canonical_source_url(2025) == (
        "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/"
        "espn_nba_schedules/nba_schedule_2025.csv"
    )
    with pytest.raises(archive.NbaHistoricalArchiveError):
        archive.object_key(0, sha)
    with pytest.raises(archive.NbaHistoricalArchiveError):
        archive.object_key(2024, "not-a-sha")


def test_storage_contract_matches_stub_and_fails_closed(monkeypatch):
    for name in ("v17.nba_raw_source_extractor", "v17.nba_raw_source_storage"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.verify_storage_contract()
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_STORAGE_CONTRACT_ABSENT"

    _install_contract(monkeypatch)
    summary = archive.verify_storage_contract()
    assert summary["raw_bucket"] == archive.RAW_BUCKET
    assert summary["extractor_code_sha256"] == EXTRACTOR_CODE_SHA256
    assert summary["can_execute"] is False


def test_storage_contract_drift_fails_closed(monkeypatch):
    _install_contract(monkeypatch, extractor_code="0" * 64)
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.verify_storage_contract()
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_STORAGE_CONTRACT_INVALID"

    _install_contract(monkeypatch, bucket="wrong-bucket")
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.verify_storage_contract()
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_STORAGE_CONTRACT_INVALID"


def test_apply_fails_closed_without_storage_contract(monkeypatch, synthetic):
    for name in ("v17.nba_raw_source_extractor", "v17.nba_raw_source_storage"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    client = FakeClient()
    _seed_training_rows(client, synthetic["plan"])
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.apply_historical_archive(client, synthetic["plan"])
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_STORAGE_CONTRACT_ABSENT"
    assert client.upload_calls == []
    assert client.insert_calls == []
    assert client.storage_objects == {}


# --------------------------------------------------------------------------
# Apply, idempotency, verification and receipt
# --------------------------------------------------------------------------

def test_verify_before_apply_is_incomplete(monkeypatch, synthetic):
    client = FakeClient()
    _seed_training_rows(client, synthetic["plan"])
    receipt = archive.verify_archive_completeness(
        client, synthetic["plan"], git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "INCOMPLETE"
    assert receipt["expected_game_count"] == 2
    assert receipt["archived_game_count"] == 0
    assert receipt["expected_completed_game_count"] == 3
    assert receipt["archived_completed_game_count"] == 0
    assert receipt["missing_objects"] == 1
    assert receipt["missing_game_bindings"] == 3
    assert receipt["sha256_mismatches"] == 0
    assert "NBA_HISTORICAL_ARCHIVE_OBJECT_MISSING" in receipt["blockers"]
    assert "NBA_HISTORICAL_ARCHIVE_SNAPSHOT_MISSING" in receipt["blockers"]
    assert "NBA_HISTORICAL_ARCHIVE_BINDING_MISSING" in receipt["blockers"]
    assert receipt["can_execute"] is False
    assert receipt["probability_publishable"] is False
    assert receipt["terminal_authority"] == TERMINAL_AUTHORITY


def test_apply_is_idempotent_and_verify_emits_complete_receipt(
    monkeypatch, synthetic
):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)

    first = archive.apply_historical_archive(client, plan)
    assert first["applied"] is True
    assert first["objects_uploaded"] == 1
    assert first["snapshots_ensured"] == 1
    assert first["bindings_inserted"] == 3
    assert first["can_execute"] is False
    season_summary = first["seasons"]["2024"]
    assert season_summary["object_key"] == plan["seasons"][2024]["object_key"]
    assert len(client.storage_objects[archive.RAW_BUCKET]) == 1
    assert len(client.tables[archive.SNAPSHOT_TABLE]) == 1
    assert len(client.tables[archive.BINDING_TABLE]) == 3

    uploads_before = len(client.upload_calls)
    inserts_before = len(client.insert_calls)
    second = archive.apply_historical_archive(client, plan)
    assert second["objects_uploaded"] == 0
    assert second["bindings_inserted"] == 0
    assert second["snapshots_ensured"] == 1
    assert len(client.upload_calls) == uploads_before
    assert len(client.insert_calls) == inserts_before
    assert len(client.tables[archive.SNAPSHOT_TABLE]) == 1
    assert len(client.tables[archive.BINDING_TABLE]) == 3

    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "COMPLETE"
    assert receipt["blockers"] == []
    assert receipt["expected_game_count"] == 2
    assert receipt["archived_game_count"] == 2
    assert receipt["expected_completed_game_count"] == 3
    assert receipt["archived_completed_game_count"] == 3
    assert receipt["excluded_nonstandings_game_count"] == 1
    assert receipt["missing_objects"] == 0
    assert receipt["sha256_mismatches"] == 0
    assert receipt["duplicate_or_unaccounted_records"] == 0
    assert receipt["missing_game_bindings"] == 0
    assert receipt["binding_mismatches"] == 0
    assert receipt["missing_training_rows"] == 0
    assert receipt["training_row_mismatches"] == 0
    assert receipt["bucket_uri"] == "supabase://wow-nba-raw"
    assert receipt["source_manifest_sha256"] == hashlib.sha256(
        synthetic["manifest_path"].read_bytes()
    ).hexdigest()
    assert len(receipt["historical_archive_manifest_sha256"]) == 64
    assert (
        receipt["historical_archive_manifest_sha256"]
        == canonical_sha256(receipt["archive_manifest"])
    )
    assert receipt["archive_manifest"]["binding_count"] == 3
    assert receipt["git_commit_sha"] == COMMIT_SHA
    assert receipt["can_execute"] is False
    assert receipt["probability_publishable"] is False
    assert receipt["terminal_authority"] == TERMINAL_AUTHORITY
    assert receipt["receipt_sha256"] == archive.compute_receipt_sha256(receipt)
    season_result = receipt["season_results"][0]
    assert season_result["object_verified"] is True
    assert season_result["archived_standings_game_count"] == 2
    assert season_result["archived_completed_game_count"] == 3

    runner = archive.run_historical_archive_backfill(
        client,
        manifest_path=synthetic["manifest_path"],
        source_dir=synthetic["source_dir"],
        git_commit_sha=COMMIT_SHA,
        apply=False,
        verified_at=VERIFIED_AT,
        expected_manifest_sha256=None,
    )
    assert runner["applied"] is None
    assert runner["receipt"]["status"] == "COMPLETE"
    assert runner["receipt"]["receipt_sha256"] == receipt["receipt_sha256"]


def test_verify_rejects_invalid_git_commit_sha(monkeypatch, synthetic):
    client = FakeClient()
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.verify_archive_completeness(
            client, synthetic["plan"], git_commit_sha="not-a-sha"
        )
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_GIT_COMMIT_SHA_INVALID"


# --------------------------------------------------------------------------
# Tamper, duplicates and conflicts
# --------------------------------------------------------------------------

def test_tampered_object_bytes_fail_verification(monkeypatch, synthetic):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    archive.apply_historical_archive(client, plan)
    key = plan["seasons"][2024]["object_key"]
    stored = client.storage_objects[archive.RAW_BUCKET][key]
    client.storage_objects[archive.RAW_BUCKET][key] = stored.replace(b"Test Arena", b"Test AreNA")

    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "INCOMPLETE"
    assert receipt["missing_objects"] == 0
    assert receipt["sha256_mismatches"] >= 1
    assert receipt["archived_game_count"] == 0
    assert "NBA_HISTORICAL_ARCHIVE_OBJECT_DIGEST_MISMATCH" in receipt["blockers"]

    del client.storage_objects[archive.RAW_BUCKET][key]
    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "INCOMPLETE"
    assert receipt["missing_objects"] == 1
    assert receipt["archived_game_count"] == 0
    assert "NBA_HISTORICAL_ARCHIVE_OBJECT_MISSING" in receipt["blockers"]


def test_tampered_binding_fails_verification(monkeypatch, synthetic):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    archive.apply_historical_archive(client, plan)
    client.tables[archive.BINDING_TABLE][0]["source_payload_sha256"] = "0" * 64

    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "INCOMPLETE"
    assert receipt["binding_mismatches"] == 1
    assert receipt["sha256_mismatches"] == 1
    assert receipt["archived_game_count"] < 2
    assert "NBA_HISTORICAL_ARCHIVE_BINDING_MISMATCH" in receipt["blockers"]


def test_tampered_training_row_fails_verification(monkeypatch, synthetic):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    archive.apply_historical_archive(client, plan)
    client.tables[archive.TRAINING_TABLE][0]["home_score"] += 1

    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "INCOMPLETE"
    assert receipt["training_row_mismatches"] == 1
    assert receipt["archived_game_count"] < 2
    assert "NBA_HISTORICAL_ARCHIVE_TRAINING_ROW_MISMATCH" in receipt["blockers"]

    # Missing training row for a completed game is a hard gap.
    client.tables[archive.TRAINING_TABLE][0]["home_score"] -= 1
    client.tables[archive.TRAINING_TABLE].pop()
    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "INCOMPLETE"
    assert receipt["missing_training_rows"] == 1
    assert receipt["archived_completed_game_count"] == 2
    assert "NBA_HISTORICAL_ARCHIVE_TRAINING_ROW_MISSING" in receipt["blockers"]


def test_duplicate_and_unaccounted_rows_fail_verification(monkeypatch, synthetic):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    archive.apply_historical_archive(client, plan)

    snapshot = dict(client.tables[archive.SNAPSHOT_TABLE][0])
    snapshot["snapshot_id"] = "snap-extra-duplicate"
    client.tables[archive.SNAPSHOT_TABLE].append(snapshot)
    extra_snapshot = dict(client.tables[archive.SNAPSHOT_TABLE][0])
    extra_snapshot["snapshot_id"] = "snap-unaccounted"
    extra_snapshot["source_raw_sha256"] = "1" * 64
    client.tables[archive.SNAPSHOT_TABLE].append(extra_snapshot)

    extra_binding = dict(client.tables[archive.BINDING_TABLE][0])
    extra_binding["game_id"] = "espn-999"
    client.tables[archive.BINDING_TABLE].append(extra_binding)
    duplicate_binding = dict(client.tables[archive.BINDING_TABLE][0])
    client.tables[archive.BINDING_TABLE].append(duplicate_binding)

    extra_training = dict(client.tables[archive.TRAINING_TABLE][0])
    extra_training["game_id"] = "espn-999"
    client.tables[archive.TRAINING_TABLE].append(extra_training)

    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "INCOMPLETE"
    assert receipt["duplicate_or_unaccounted_records"] >= 5
    blockers = set(receipt["blockers"])
    assert "NBA_HISTORICAL_ARCHIVE_SNAPSHOT_DUPLICATE" in blockers
    assert "NBA_HISTORICAL_ARCHIVE_SNAPSHOT_UNACCOUNTED" in blockers
    assert "NBA_HISTORICAL_ARCHIVE_BINDING_UNACCOUNTED" in blockers
    assert "NBA_HISTORICAL_ARCHIVE_BINDING_DUPLICATE" in blockers
    assert "NBA_HISTORICAL_ARCHIVE_TRAINING_UNACCOUNTED" in blockers


def test_binding_conflict_blocks_apply_before_any_write(monkeypatch, synthetic):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    first_game = plan["seasons"][2024]["completed_games"][0]
    client.tables[archive.BINDING_TABLE].append(
        {
            "game_id": first_game["game_id"],
            "snapshot_id": "snap-preexisting",
            "source_payload_sha256": "0" * 64,
            "extractor_version": EXTRACTOR_VERSION,
            "extractor_code_sha256": EXTRACTOR_CODE_SHA256,
            "can_execute": False,
        }
    )
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.apply_historical_archive(client, plan)
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_BINDING_CONFLICT"
    assert client.upload_calls == []
    assert client.insert_calls == []
    assert client.storage_objects == {}
    assert len(client.tables[archive.SNAPSHOT_TABLE]) == 0
    assert len(client.tables[archive.BINDING_TABLE]) == 1


def test_object_conflict_does_not_overwrite_existing_bytes(monkeypatch, synthetic):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    key = plan["seasons"][2024]["object_key"]
    client.storage_objects[archive.RAW_BUCKET] = {key: b"different bytes"}
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.apply_historical_archive(client, plan)
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_OBJECT_CONFLICT"
    assert client.upload_calls == []
    assert client.storage_objects[archive.RAW_BUCKET][key] == b"different bytes"
    assert client.insert_calls == []


def test_immutable_receipt_write_is_idempotent_and_rejects_conflict(
    monkeypatch, synthetic, tmp_path
):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    archive.apply_historical_archive(client, plan)
    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    path = tmp_path / "receipt.json"
    archive.write_immutable_receipt(path, receipt)
    first_bytes = path.read_bytes()
    archive.write_immutable_receipt(path, receipt)
    assert path.read_bytes() == first_bytes

    mutated = json.loads(json.dumps(receipt))
    mutated["archived_game_count"] = 999
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.write_immutable_receipt(path, mutated)
    assert exc.value.code in {
        "NBA_HISTORICAL_ARCHIVE_RECEIPT_DIGEST_MISMATCH",
        "NBA_HISTORICAL_ARCHIVE_RECEIPT_CONFLICT",
    }
    mutated["receipt_sha256"] = archive.compute_receipt_sha256(mutated)
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.write_immutable_receipt(path, mutated)
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_RECEIPT_CONFLICT"
    assert path.read_bytes() == first_bytes


def test_legacy_calendar_year_endpoint_is_accepted_only_for_prior_year_games(
    monkeypatch, synthetic
):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    archive.apply_historical_archive(client, plan)
    legacy_url = archive.SOURCE_URL_TEMPLATE.format(season=2023)
    client.tables[archive.TRAINING_TABLE][0]["source_endpoint"] = legacy_url

    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "COMPLETE"
    assert receipt["legacy_calendar_year_endpoint_rows"] == 1
    assert receipt["season_results"][0]["legacy_calendar_year_endpoint_rows"] == 1
    assert receipt["training_row_mismatches"] == 0

    # A wrong year is never accepted.
    client.tables[archive.TRAINING_TABLE][0]["source_endpoint"] = (
        archive.SOURCE_URL_TEMPLATE.format(season=2022)
    )
    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "INCOMPLETE"
    assert receipt["training_row_mismatches"] == 1

    # The legacy label is only valid for games in the prior calendar year.
    client.tables[archive.TRAINING_TABLE][0]["source_endpoint"] = legacy_url
    client.tables[archive.TRAINING_TABLE][0]["game_date"] = "2024-01-15"
    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "INCOMPLETE"
    assert receipt["training_row_mismatches"] == 1
    assert receipt["legacy_calendar_year_endpoint_rows"] == 0


def test_out_of_scope_forward_capture_rows_do_not_break_completeness(
    monkeypatch, synthetic
):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    archive.apply_historical_archive(client, plan)

    client.tables[archive.SNAPSHOT_TABLE].append(
        {
            "snapshot_id": "snap-forward-2027",
            "provider": PROVIDER,
            "dataset": DATASET,
            "season": 2027,
            "source_url": SOURCE_URL_TEMPLATE.format(season=2027),
            "source_raw_sha256": "2" * 64,
            "raw_byte_count": 10,
            "can_execute": False,
        }
    )
    client.tables[archive.BINDING_TABLE].append(
        {
            "game_id": "espn-9999",
            "snapshot_id": "snap-forward-2027",
            "source_payload_sha256": "3" * 64,
            "extractor_version": EXTRACTOR_VERSION,
            "extractor_code_sha256": EXTRACTOR_CODE_SHA256,
            "can_execute": False,
        }
    )
    client.tables[archive.TRAINING_TABLE].append(
        {
            "game_id": "espn-9999",
            "season": 2027,
            "game_date": "2026-10-20",
            "status": "Final",
            "home_team_id": "espn-1",
            "away_team_id": "espn-2",
            "home_score": 100,
            "away_score": 99,
            "home_win": True,
            "source_provider": PROVIDER,
            "source_endpoint": SOURCE_URL_TEMPLATE.format(season=2027),
            "source_payload_sha256": "3" * 64,
            "settled": True,
        }
    )

    receipt = archive.verify_archive_completeness(
        client, plan, git_commit_sha=COMMIT_SHA, verified_at=VERIFIED_AT
    )
    assert receipt["status"] == "COMPLETE"
    assert receipt["duplicate_or_unaccounted_records"] == 0
    assert receipt["blockers"] == []
    assert receipt["archived_game_count"] == 2


def test_snapshot_conflict_blocks_apply_before_any_write(monkeypatch, synthetic):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    sp = plan["seasons"][2024]
    client.tables[archive.SNAPSHOT_TABLE].append(
        {
            "snapshot_id": "snap-existing",
            "provider": PROVIDER,
            "dataset": DATASET,
            "season": 2024,
            "source_url": sp["source_url"],
            "source_raw_sha256": sp["raw_sha256"],
            "raw_byte_count": sp["raw_byte_count"] + 1,
            "can_execute": False,
        }
    )
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.apply_historical_archive(client, plan)
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_SNAPSHOT_CONFLICT"
    assert client.upload_calls == []
    assert client.insert_calls == []
    assert len(client.tables[archive.SNAPSHOT_TABLE]) == 1


def test_binding_snapshot_mismatch_blocks_apply_before_any_write(
    monkeypatch, synthetic
):
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    sp = plan["seasons"][2024]
    client.tables[archive.SNAPSHOT_TABLE].append(
        {
            "snapshot_id": "snap-good",
            "provider": PROVIDER,
            "dataset": DATASET,
            "season": 2024,
            "source_url": sp["source_url"],
            "source_raw_sha256": sp["raw_sha256"],
            "raw_byte_count": sp["raw_byte_count"],
            "can_execute": False,
        }
    )
    first_game = sp["completed_games"][0]
    client.tables[archive.BINDING_TABLE].append(
        {
            "game_id": first_game["game_id"],
            "snapshot_id": "snap-other",
            "source_payload_sha256": first_game["source_payload_sha256"],
            "extractor_version": EXTRACTOR_VERSION,
            "extractor_code_sha256": EXTRACTOR_CODE_SHA256,
            "can_execute": False,
        }
    )
    with pytest.raises(archive.NbaHistoricalArchiveError) as exc:
        archive.apply_historical_archive(client, plan)
    assert exc.value.code == "NBA_HISTORICAL_ARCHIVE_BINDING_CONFLICT"
    assert client.upload_calls == []
    assert client.insert_calls == []
    assert len(client.tables[archive.SNAPSHOT_TABLE]) == 1
    assert len(client.tables[archive.BINDING_TABLE]) == 1


def _load_cli():
    import importlib.util

    path = ENGINE_ROOT / "scripts" / "backfill_nba_w3std_historical_archive.py"
    spec = importlib.util.spec_from_file_location(
        "backfill_nba_w3std_historical_archive_cli", path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_pins_manifest_and_persists_only_complete_receipt(
    monkeypatch, synthetic, tmp_path, capsys
):
    cli = _load_cli()
    assert cli.DEFAULT_MANIFEST == COMMITTED_MANIFEST
    _install_contract(monkeypatch)
    client = FakeClient()
    plan = synthetic["plan"]
    _seed_training_rows(client, plan)
    monkeypatch.setattr(cli, "_client", lambda: client)
    original = cli.run_historical_archive_backfill

    def unpinned(*args, **kwargs):
        kwargs["expected_manifest_sha256"] = None
        return original(*args, **kwargs)

    monkeypatch.setattr(cli, "run_historical_archive_backfill", unpinned)
    out = tmp_path / "final_receipt.json"
    base_args = [
        "--source-dir",
        str(synthetic["source_dir"]),
        "--manifest",
        str(synthetic["manifest_path"]),
        "--git-commit-sha",
        COMMIT_SHA,
        "--verified-at",
        VERIFIED_AT,
        "--receipt-out",
        str(out),
    ]

    # Incomplete run returns 2, prints the receipt JSON, and leaves the final
    # immutable receipt path untouched so a later COMPLETE run is not blocked.
    assert cli.main(base_args) == 2
    assert not out.exists()
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "INCOMPLETE"
    assert "RECEIPT_NOT_PERSISTED" in captured.err

    assert cli.main(base_args + ["--apply"]) == 0
    assert out.exists()
    first_bytes = out.read_bytes()
    capsys.readouterr()
    assert cli.main(base_args + ["--apply"]) == 0
    assert out.read_bytes() == first_bytes
