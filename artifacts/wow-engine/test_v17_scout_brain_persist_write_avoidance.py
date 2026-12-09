from pathlib import Path


EDGE_FUNCTION = (
    Path(__file__).resolve().parent
    / "v17"
    / "supabase"
    / "functions"
    / "wow-v17-scout-brain-persist"
    / "index.ts"
)


def test_source_snapshot_replay_avoids_unchanged_conflict_updates():
    text = EDGE_FUNCTION.read_text(encoding="utf-8")

    marker = "insert into wow_scout.source_snapshots"
    block = text.split(marker, 1)[1].split("counts.sourceSnapshots", 1)[0]

    assert "on conflict (snapshot_id) do update set" in block
    assert (
        "where wow_scout.source_snapshots.observed_at is distinct from excluded.observed_at"
        in block
    )
    assert (
        "wow_scout.source_snapshots.payload is distinct from excluded.payload"
        in block
    )
    assert (
        "wow_scout.source_snapshots.payload_hash is distinct from excluded.payload_hash"
        in block
    )
    assert (
        "wow_scout.source_snapshots.prediction_authority is distinct from false"
        in block
    )
    assert "wow_scout.source_snapshots.can_execute is distinct from false" in block


def test_candidate_source_link_replay_avoids_timestamp_only_rewrites():
    text = EDGE_FUNCTION.read_text(encoding="utf-8")

    marker = "insert into wow_scout.candidate_source_links"
    block = text.split(marker, 1)[1].split("counts.candidateSourceLinks", 1)[0]

    assert "on conflict (candidate_id,snapshot_id) do update set" in block
    assert "linked_at=now()" in block
    assert (
        "where wow_scout.candidate_source_links.link_status is distinct from excluded.link_status"
        in block
    )
    assert (
        "wow_scout.candidate_source_links.link_reason is distinct from excluded.link_reason"
        in block
    )
    # Existing historical metadata must not be cleared by a compact replay.
    assert "provider_entities=excluded.provider_entities" not in block
    assert "wow_scout.candidate_source_links.provider_entities is distinct" not in block
    assert (
        "wow_scout.candidate_source_links.prediction_authority is distinct from false"
        in block
    )
    assert "wow_scout.candidate_source_links.can_execute is distinct from false" in block


DIRECT_PERSISTENCE = Path(__file__).resolve().parent / "v17" / "scout_brain_persistence.py"


def test_candidate_metadata_is_written_only_on_first_evidence_slice():
    text = EDGE_FUNCTION.read_text(encoding="utf-8")

    marker = "Candidate metadata is slice-independent."
    block = text.split(marker, 1)[1].split("if (evidences.length)", 1)[0]

    assert "if (isFirstSlice(row)) {" in block
    assert "insert into wow_scout.candidates" in block
    assert "counts.changed += insertedRows[0]?.inserted ? 1 : 0;" in block


def test_direct_persistence_matches_edge_write_avoidance():
    text = DIRECT_PERSISTENCE.read_text(encoding="utf-8")

    assert (
        "where wow_scout.source_snapshots.observed_at is distinct from excluded.observed_at"
        in text
    )
    assert (
        "where wow_scout.candidate_source_links.link_status is distinct from excluded.link_status"
        in text
    )
    assert "provider_entities='{}'::jsonb" not in text
    assert "wow_scout.candidate_source_links.provider_entities is distinct" not in text


def test_timestampless_evidence_has_no_wall_clock_observed_at_fallback():
    edge = EDGE_FUNCTION.read_text(encoding="utf-8")
    direct = DIRECT_PERSISTENCE.read_text(encoding="utf-8")

    assert "new Date().toISOString()" not in edge
    assert "or utc_now()" not in direct
    keep = "(select x.observed_at from wow_scout.source_snapshots x where x.snapshot_id ="
    assert "coalesce(observed::timestamptz," + keep in edge
    assert "coalesce(%s::timestamptz," + keep in direct


def test_candidate_upsert_is_guarded_in_edge_and_direct_paths():
    edge = EDGE_FUNCTION.read_text(encoding="utf-8")
    direct = DIRECT_PERSISTENCE.read_text(encoding="utf-8")

    for text in (edge, direct):
        block = text.split("insert into wow_scout.candidates", 1)[1].split("returning (xmax = 0)", 1)[0]
        guard = block.split("updated_at=now()", 1)[1]
        for col in (
            "scout_team", "selection", "commence_time", "home_team", "away_team",
            "controlling_specialist", "research_status", "research_priority_score",
            "edge_classes", "contradictory_evidence", "red_team_flags",
            "data_completeness", "source_freshness_score",
        ):
            assert f"wow_scout.candidates.{col} is distinct from excluded.{col}" in guard
        assert "wow_scout.candidates.thesis is distinct from coalesce(excluded.thesis,wow_scout.candidates.thesis)" in guard
        assert "wow_scout.candidates.probability is not null" in guard
        assert "wow_scout.candidates.can_execute is distinct from false" in guard

    assert "inserted_row and inserted_row[0]" in direct

def test_edge_market_observation_text_is_compact_and_uses_source_snapshot_hash():
    edge = EDGE_FUNCTION.read_text(encoding="utf-8")
    direct = DIRECT_PERSISTENCE.read_text(encoding="utf-8")

    assert "obsText.push(JSON.stringify(summary));" in edge
    assert "obsChecksum.push(snapshot.hash);" in edge
    assert 'obsValue.push("{}");' in edge
    assert "obsValue.push(JSON.stringify(e));" not in edge
    assert 'linkEntities.push("{}");' in edge
    assert "official_event_id: row.official_event_id" not in edge
    assert "obsText.push(text);" not in edge

    assert '"MARKET_EVIDENCE", text, "{}", False, False, payload_hash' in direct



def test_edge_canonicalization_preserves_nested_evidence_and_array_order():
    import json
    import shutil
    import subprocess

    import pytest

    edge = EDGE_FUNCTION.read_text(encoding="utf-8")
    marker = "const payload = JSON.stringify(evidence,"
    expression = edge.split(marker, 1)[1].split("const hash = await sha256(payload);", 1)[0]
    assert "Object.keys(value).sort()" in expression
    assert "!Array.isArray(value)" in expression
    assert "Object.keys(evidence).sort()" not in expression

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node runtime unavailable for exact JavaScript expression test")
    program = "function canonical(evidence) { const payload = JSON.stringify(evidence," + expression + "return payload; }\n"
    program += """
const first = {market: "m", nested: {price: 1, detail: {x: 2}}, array: [{z: 1, a: 2}, 3]};
const reordered = {array: [{a: 2, z: 1}, 3], nested: {detail: {x: 2}, price: 1}, market: "m"};
const changed = {...first, nested: {price: 2, detail: {x: 2}}};
console.log(JSON.stringify([canonical(first), canonical(reordered), canonical(changed), canonical({array: [3, {z: 1, a: 2}]})]));
"""
    output = subprocess.run([node, "-e", program], check=True, capture_output=True, text=True)
    first, reordered, changed, array_reordered = json.loads(output.stdout)
    assert first == reordered
    assert first != changed
    assert json.loads(first)["nested"] == {"price": 1, "detail": {"x": 2}}
    assert json.loads(first)["array"] == [{"z": 1, "a": 2}, 3]
    assert json.loads(array_reordered)["array"] == [3, {"z": 1, "a": 2}]
