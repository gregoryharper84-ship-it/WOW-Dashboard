from __future__ import annotations

import unittest

from v17.propsmadness_intelligence_guard import (
    calculate_no_vig_clv, classify_material_status_change,
    reconcile_sport_coverage, validate_exact_offer,
    validate_temporal_holdout, validate_optimizer_dependence,
)


class PropsMadnessIntelligenceGuardTests(unittest.TestCase):
    def test_exact_offer_requires_all_identity_fields_and_fresh_timestamp(self):
        candidate = {"player_id":"nba:player:1","event_id":"nba:event:9","market":"POINTS","period":"FULL_GAME","line":24.5,"direction":"MORE","platform":"PrizePicks","settlement_rule":"official_box_score"}
        offer = {**candidate,"status":"AVAILABLE","observed_at":"2026-12-20T18:00:00Z","chart_verified":True}
        self.assertEqual(validate_exact_offer(candidate,offer,"2026-12-20T18:01:00Z")["state"],"VERIFIED")

    def test_exact_offer_stale_or_wrong_platform_is_held(self):
        candidate = {"player_id":"p1","event_id":"e1","market":"POINTS","period":"FULL_GAME","line":20.5,"direction":"MORE","platform":"PrizePicks","settlement_rule":"official"}
        offer = {**candidate,"platform":"FanDuel","status":"AVAILABLE","observed_at":"2026-12-20T17:50:00Z","chart_verified":True}
        result = validate_exact_offer(candidate,offer,"2026-12-20T18:01:00Z")
        self.assertEqual(result["state"],"HELD")
        self.assertIn("PLATFORM_MISMATCH",result["reasons"])
        self.assertIn("OFFER_STALE",result["reasons"])

    def test_missing_identity_or_chart_never_verifies(self):
        candidate = {"player_id":"p1","event_id":"e1","market":"POINTS","period":"FULL_GAME","line":20.5,"direction":"MORE","platform":"PrizePicks","settlement_rule":"official"}
        offer = {k:v for k,v in candidate.items() if k!="settlement_rule"}
        offer.update(status="AVAILABLE",observed_at="2026-12-20T18:00:00Z")
        result = validate_exact_offer(candidate,offer,"2026-12-20T18:01:00Z")
        self.assertEqual(result["state"],"HELD")
        self.assertIn("OFFER_SETTLEMENT_RULE_MISSING",result["reasons"])
        self.assertIn("CHART_NOT_VERIFIED",result["reasons"])

    def test_material_injury_or_role_change_forces_revalidation(self):
        before={"availability":"AVAILABLE","minutes_role":"STARTER","status_source":"official","source_verified":True,"athlete_id":"p1","event_id":"e1","observed_at":"2026-12-20T17:00:00Z"}
        after={"availability":"QUESTIONABLE","minutes_role":"STARTER","status_source":"official","source_verified":True,"athlete_id":"p1","event_id":"e1","observed_at":"2026-12-20T17:30:00Z"}
        result=classify_material_status_change(before,after,"2026-12-20T17:31:00Z")
        self.assertEqual(result["state"],"REVALIDATE")
        self.assertIn("AVAILABILITY_CHANGED",result["reasons"])

    def test_stale_or_unproven_status_feed_forces_hold(self):
        before={"availability":"AVAILABLE","minutes_role":"STARTER","status_source":"official","source_verified":True,"athlete_id":"p1","event_id":"e1","observed_at":"2026-12-20T15:00:00Z"}
        result=classify_material_status_change(before,before,"2026-12-20T18:00:00Z")
        self.assertEqual(result["state"],"HELD")
        self.assertIn("STATUS_EVIDENCE_STALE",result["reasons"])

    def test_coverage_requires_all_requested_sports_terminal_and_balanced(self):
        coverage={"NBA":{"eligible":15,"scored":12,"unscored":3,"terminal":True},"NFL":{"eligible":8,"scored":8,"unscored":0,"terminal":True}}
        result=reconcile_sport_coverage(["NBA","NFL"],coverage)
        self.assertEqual(result["state"],"COMPLETE")
        self.assertTrue(result["full_requested_scope_reconciled"])

    def test_missing_sport_or_unbalanced_counts_blocks_full_coverage(self):
        coverage={"NBA":{"eligible":15,"scored":12,"unscored":2,"terminal":True}}
        result=reconcile_sport_coverage(["NBA","NFL"],coverage)
        self.assertEqual(result["state"],"HELD")
        self.assertFalse(result["full_requested_scope_reconciled"])

    def test_optimizer_dependence_requires_explicit_resolved_receipt(self):
        good={"optimizer_approved":True,"dependence_status":"RESOLVED","dependence_method":"specialist_joint_model_v1","optimizer_receipt_id":"opt-1"}
        self.assertEqual(validate_optimizer_dependence(good)["state"],"PASS")
        self.assertEqual(validate_optimizer_dependence({"optimizer_approved":True,"dependence_status":"UNKNOWN"})["state"],"HELD")

    def test_no_vig_clv_uses_matched_two_sided_prices(self):
        result=calculate_no_vig_clv(entry_decimal_over=1.91,entry_decimal_under=1.91,close_decimal_over=1.80,close_decimal_under=2.05,selected_side="OVER")
        self.assertEqual(result["state"],"CALCULATED")
        self.assertGreater(result["clv_probability_points"],0)

    def test_no_vig_clv_rejects_unmatched_or_invalid_prices(self):
        result=calculate_no_vig_clv(entry_decimal_over=1.91,entry_decimal_under=None,close_decimal_over=1.80,close_decimal_under=2.05,selected_side="OVER")
        self.assertEqual(result["state"],"HELD")

    def test_temporal_holdout_rejects_training_data_after_cutoff(self):
        result=validate_temporal_holdout(train_rows=[{"prediction_id":"a","source_snapshot_id":"train-snap","predicted_at":"2026-12-01T00:00:00Z","settled_at":"2026-12-01T23:00:00Z"}],test_rows=[{"prediction_id":"b","source_snapshot_id":"test-snap","predicted_at":"2026-12-03T00:00:00Z","settled_at":"2026-12-04T00:00:00Z"}],cutoff="2026-12-02T00:00:00Z",model_trained_at="2026-12-02T00:00:00Z")
        self.assertEqual(result["state"],"PASS")

    def test_temporal_holdout_rejects_leakage_and_duplicate_ids(self):
        result=validate_temporal_holdout(train_rows=[{"prediction_id":"a","predicted_at":"2026-12-03T00:00:00Z"}],test_rows=[{"prediction_id":"a","predicted_at":"2026-12-03T00:00:00Z","settled_at":"2026-12-04T00:00:00Z"}],cutoff="2026-12-02T00:00:00Z",model_trained_at="2026-12-03T00:00:00Z")
        self.assertEqual(result["state"],"HELD")
        self.assertTrue(result["reasons"])



    def test_temporal_holdout_rejects_training_labels_after_fit_and_missing_sources(self):
        base_train = {"prediction_id":"a","source_snapshot_id":"train","predicted_at":"2026-12-01T00:00:00Z","settled_at":"2026-12-01T23:00:00Z"}
        base_test = {"prediction_id":"b","source_snapshot_id":"test","predicted_at":"2026-12-03T00:00:00Z","settled_at":"2026-12-04T00:00:00Z"}
        late_fit = validate_temporal_holdout(
            train_rows=[base_train], test_rows=[base_test],
            cutoff="2026-12-02T00:00:00Z", model_trained_at="2026-12-01T12:00:00Z")
        self.assertEqual(late_fit["state"], "HELD")
        self.assertIn("TRAIN_SETTLEMENT_AFTER_MODEL_FIT", late_fit["reasons"])
        missing_source = validate_temporal_holdout(
            train_rows=[{**base_train, "source_snapshot_id": None}], test_rows=[base_test],
            cutoff="2026-12-02T00:00:00Z", model_trained_at="2026-12-02T00:00:00Z")
        self.assertIn("SOURCE_SNAPSHOT_ID_MISSING", missing_source["reasons"])

    def test_temporal_holdout_requires_full_24_hour_embargo(self):
        train = {"prediction_id":"a","source_snapshot_id":"train","predicted_at":"2026-12-01T00:00:00Z","settled_at":"2026-12-01T23:00:00Z"}
        test = {"prediction_id":"b","source_snapshot_id":"test","predicted_at":"2026-12-02T22:59:59Z","settled_at":"2026-12-03T00:00:00Z"}
        result = validate_temporal_holdout(
            train_rows=[train], test_rows=[test],
            cutoff="2026-12-02T00:00:00Z", model_trained_at="2026-12-02T00:00:00Z")
        self.assertEqual(result["state"], "HELD")
        self.assertIn("TEMPORAL_EMBARGO_24H_NOT_MET", result["reasons"])

    def test_coverage_rejects_fractional_and_missing_counts(self):
        fractional = reconcile_sport_coverage(["NBA"], {"NBA":{"eligible":2.5,"scored":2,"unscored":0,"terminal":True}})
        missing = reconcile_sport_coverage(["NBA"], {"NBA":{"eligible":2,"scored":2,"terminal":True}})
        self.assertEqual(fractional["state"], "HELD")
        self.assertEqual(missing["state"], "HELD")

    def test_offer_identity_rejects_whitespace_and_nonfinite_lines(self):
        candidate = {"player_id":" ","event_id":"e1","market":"POINTS","period":"FULL_GAME","line":20.5,"direction":"MORE","platform":"PrizePicks","settlement_rule":"official"}
        offer = {**candidate,"player_id":"","status":"AVAILABLE","observed_at":"2026-12-20T18:00:00Z","chart_verified":True}
        result = validate_exact_offer(candidate,offer,"2026-12-20T18:01:00Z")
        self.assertEqual(result["state"],"HELD")
        candidate["player_id"]="p1"
        candidate["line"]=float("nan")
        offer["player_id"]="p1"
        result = validate_exact_offer(candidate,offer,"2026-12-20T18:01:00Z")
        self.assertEqual(result["state"],"HELD")

    def test_status_comparison_requires_symmetric_applicable_fields(self):
        before={"availability":"AVAILABLE","minutes_role":"STARTER","status_source":"official","source_verified":True,"athlete_id":"p1","event_id":"e1","observed_at":"2026-12-20T17:00:00Z"}
        after={**before}
        after.pop("minutes_role")
        result=classify_material_status_change(before,after,"2026-12-20T17:01:00Z")
        self.assertEqual(result["state"],"HELD")
        self.assertIn("MINUTES_ROLE_MISSING",result["reasons"])


    def test_complete_matching_status_snapshots_can_be_current(self):
        snapshot={"availability":"ACTIVE","lineup_status":"CONFIRMED","minutes_role":"STARTER","role":"PRIMARY","expected_minutes_band":"34-38","status_source":"official","source_verified":True,"athlete_id":"p1","event_id":"e1","observed_at":"2026-12-20T17:00:00Z"}
        result=classify_material_status_change(snapshot,dict(snapshot),"2026-12-20T17:01:00Z")
        self.assertEqual(result["state"],"CURRENT")
        self.assertEqual(result["reasons"],[])


    def test_temporal_holdout_missing_timestamp_fails_closed_without_exception(self):
        train={"prediction_id":"a","source_snapshot_id":"train","predicted_at":"2026-12-01T00:00:00Z","settled_at":None}
        test={"prediction_id":"b","source_snapshot_id":"test","predicted_at":"2026-12-03T00:00:00Z","settled_at":"2026-12-04T00:00:00Z"}
        result=validate_temporal_holdout(
            train_rows=[train], test_rows=[test],
            cutoff="2026-12-02T00:00:00Z", model_trained_at="2026-12-02T00:00:00Z")
        self.assertEqual(result["state"],"HELD")
        self.assertIn("TEMPORAL_EMBARGO_24H_NOT_MET",result["reasons"])


if __name__ == "__main__":
    unittest.main()
