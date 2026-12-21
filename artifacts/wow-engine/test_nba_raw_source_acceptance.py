"""Boundary regressions: synthetic receipt fixtures, never certification evidence."""
import copy
import hashlib
import json
import unittest
from v17.mtce_native_certification_bridge import normalize_native_replay_for_cert
from v17.independent_certification_runner import bind_independent_replay, REPLAY_READY

def digest(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

def fixture(excluded=0):
    kind = "PROSPECTIVE_COHORT_PROOF" if excluded else "HISTORICAL_CORPUS_PROOF"
    candidate = {"route": {"sport":"NBA","surface":"TEAM_EVENT","market":"WINNER"},
        "artifact":{"model_artifact_version":"fixture_v1","artifact_checksum":"a"*64,
                    "dataset_hash":"b"*64,"code_hash":"c"*64}}
    scope = {"schema_version":"NBA_RAW_SOURCE_RELEASE_EVIDENCE_V2","scope_policy":"EXPLICIT_CUTOVER_SEASON_V1",
        "cutover_season":2027,"full_corpus_game_rows":10+excluded,"evaluated_game_rows":10,
        "excluded_game_rows":excluded,"cohort_reconciliation_valid":True,
        "evaluated_cohort_sha256":"d"*64,"excluded_cohort_sha256":"e"*64,
        "verified_source_commitment_rows":10,"verified_source_commitments_sha256":"0"*64,
        "proof_kind":kind,"prospective_cohort_proven":True,"historical_corpus_proven":not excluded,
        "artifact_id":"fixture-artifact","model_artifact_version":"fixture_v1",
        "artifact_checksum":"a"*64,"training_dataset_hash":"b"*64,"training_code_sha":"c"*64,
        "ordered_corpus_manifest_sha256":"f"*64,"observed_corpus_manifest_sha256":"f"*64}
    identity = {"sport":"NBA","artifact_id":"fixture-artifact","model_artifact_version":"fixture_v1",
        "artifact_checksum":"a"*64,"calibrator_version":"fixture-cal","calibrator_sha256_observed":"1"*64,
        "raw_source_release_evidence":scope,"raw_source_release_evidence_sha256":digest(scope),
        "raw_source_proof_kind":kind,"raw_source_historical_corpus_proven":not excluded,
        "artifact_ordered_corpus_manifest_sha256":"f"*64,"observed_corpus_manifest_sha256":"f"*64,
        "raw_source_prospective_cohort_proven":True,"exact_bundle_match":True,"numerical_replay_status":"PASS"}
    replay={"status":REPLAY_READY,"numerical_replay_status":"PASS","exact_bundle_match":True,
        "model_artifact_id":"fixture-artifact","model_artifact_version":"fixture_v1",
        "artifact_checksum":"a"*64,"training_dataset_hash":"b"*64,"training_code_sha":"c"*64,
        "calibrator_version":"fixture-cal","calibrator_digest":"1"*64,
        "route_key":"NBA.TEAM_EVENT.WINNER","feature_schema_version":"fixture-schema",
        "raw_source_proof_kind":kind,"raw_source_release_evidence":scope,
        "raw_source_release_evidence_sha256":digest(scope),"replay_evidence_identity":identity,
        "replay_evidence_sha256":digest(identity),"independent_receipt_sha256":digest(identity)}
    return candidate,replay

class Acceptance(unittest.TestCase):
    def bind(self,c,r): return bind_independent_replay(candidate=c,replay=r)
    def test_full_corpus_bound(self):
        c,r=fixture(); self.assertTrue(self.bind(c,r)["ok"])
    def test_valid_prospective_separate_from_historical(self):
        c,r=fixture(8); got=self.bind(c,r)
        self.assertFalse(got["ok"])
        self.assertIn("CERT_NBA_HISTORICAL_CORPUS_PROOF_REQUIRED",got["blockers"])
        self.assertTrue(got["nba_raw_source_proof_valid"])
    def test_missing_raw_scope(self):
        c,r=fixture()
        for key in ("raw_source_proof_kind","raw_source_release_evidence","raw_source_release_evidence_sha256","replay_evidence_identity"): r.pop(key)
        self.assertFalse(self.bind(c,r)["ok"])
    def test_tampered_scope(self):
        c,r=fixture(); r["raw_source_release_evidence"]=copy.deepcopy(r["raw_source_release_evidence"]); r["raw_source_release_evidence"]["excluded_game_rows"]=9
        self.assertFalse(self.bind(c,r)["ok"])
    def test_tampered_replay_digest(self):
        c,r=fixture(); r["replay_evidence_sha256"]="2"*64
        self.assertFalse(self.bind(c,r)["ok"])
    def test_self_consistent_but_wrong_artifact(self):
        c,r=fixture(); s=r["raw_source_release_evidence"]; s["artifact_checksum"]="9"*64
        r["raw_source_release_evidence_sha256"]=digest(s); r["replay_evidence_identity"]["raw_source_release_evidence_sha256"]=digest(s)
        r["replay_evidence_sha256"]=r["independent_receipt_sha256"]=digest(r["replay_evidence_identity"])
        self.assertFalse(self.bind(c,r)["ok"])
    def test_rehashed_false_historical(self):
        c,r=fixture(8); s=r["raw_source_release_evidence"]; i=r["replay_evidence_identity"]
        s["proof_kind"]=r["raw_source_proof_kind"]=i["raw_source_proof_kind"]="HISTORICAL_CORPUS_PROOF"
        s["historical_corpus_proven"]=i["raw_source_historical_corpus_proven"]=True
        r["raw_source_release_evidence_sha256"]=i["raw_source_release_evidence_sha256"]=digest(s)
        r["replay_evidence_sha256"]=r["independent_receipt_sha256"]=digest(i)
        self.assertFalse(self.bind(c,r)["ok"])
    def test_candidate_route_case_does_not_bypass(self):
        c,r=fixture(8); c["route"]["sport"]="nba"; r["route_key"]="nba.TEAM_EVENT.WINNER"
        self.assertFalse(self.bind(c,r)["ok"])
    def test_rehashed_manifest_mismatch(self):
        c,r=fixture(); s=r["raw_source_release_evidence"]; i=r["replay_evidence_identity"]
        s["ordered_corpus_manifest_sha256"]=s["observed_corpus_manifest_sha256"]="4"*64
        r["raw_source_release_evidence_sha256"]=i["raw_source_release_evidence_sha256"]=digest(s)
        r["replay_evidence_sha256"]=r["independent_receipt_sha256"]=digest(i)
        self.assertFalse(self.bind(c,r)["ok"])
    def test_v1_receipt_rejected_even_self_consistent(self):
        c,r=fixture(); r["raw_source_release_evidence"]["schema_version"]="NBA_RAW_SOURCE_RELEASE_EVIDENCE_V1"
        self.rehash(r); self.assertFalse(self.bind(c,r)["ok"])
    def test_v2_missing_wrong_or_bool_commitment_count(self):
        for value in (None, 9, 11, True, 10.0):
            with self.subTest(value=value):
                c,r=fixture(); r["raw_source_release_evidence"]["verified_source_commitment_rows"]=value
                self.rehash(r); self.assertFalse(self.bind(c,r)["ok"])
    def test_v2_missing_or_invalid_commitment_digest(self):
        for value in (None, "", "z"*64, "0"*63):
            with self.subTest(value=value):
                c,r=fixture(); r["raw_source_release_evidence"]["verified_source_commitments_sha256"]=value
                self.rehash(r); self.assertFalse(self.bind(c,r)["ok"])
    def test_v2_commitment_digest_tamper(self):
        c,r=fixture(); r["raw_source_release_evidence"]["verified_source_commitments_sha256"]="2"*64
        self.assertFalse(self.bind(c,r)["ok"])
    def test_native_bridge_preserves_v2_and_binds(self):
        c,r=fixture(); normalized=normalize_native_replay_for_cert(r, candidate=c)
        for field in ("replay_evidence_identity","raw_source_proof_kind","raw_source_release_evidence","raw_source_release_evidence_sha256"):
            self.assertEqual(normalized[field],r[field])
        self.assertTrue(self.bind(c,normalized)["ok"])
        self.assertFalse(normalized["can_execute"])
    def test_bridge_does_not_fill_missing_native_evidence(self):
        c,r=fixture(); del r["raw_source_release_evidence"]
        normalized=normalize_native_replay_for_cert(r,candidate=c)
        self.assertFalse(self.bind(c,normalized)["ok"])
    @staticmethod
    def rehash(r):
        scope=r["raw_source_release_evidence"]; identity=r["replay_evidence_identity"]
        identity["raw_source_release_evidence_sha256"]=r["raw_source_release_evidence_sha256"]=digest(scope)
        r["replay_evidence_sha256"]=r["independent_receipt_sha256"]=digest(identity)
    def test_non_nba_unchanged(self):
        c,r=fixture(); c["route"]["sport"]="NHL"; r["route_key"]="NHL.TEAM_EVENT.WINNER"
        for key in ("raw_source_proof_kind","raw_source_release_evidence","raw_source_release_evidence_sha256","replay_evidence_identity"): r.pop(key)
        self.assertTrue(self.bind(c,r)["ok"])

if __name__ == "__main__": unittest.main()
