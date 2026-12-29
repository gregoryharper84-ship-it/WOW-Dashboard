# WOW → PropsMadness candidate/slip export instruction

Use this when WOW has completed governed model scoring and slip construction and the user wants PropsMadness to verify the evidence.

**Do not run a PM-first discovery scan to choose the legs.** Use the existing WOW V17 controlling specialists, model scoring receipts, rank eligibility, display authorization, and WOW slip/correlation optimizer first. Preserve the original model probability, calibrated lower bound, terminal status, model identity, exact line and direction.

Before exporting:
- Resolve each leg to its exact player, NBA/NFL league, market, exact raw line, and MORE/LESS direction.
- Require the authentic WOW prediction/score receipt, model/specialist ID, numeric probability, `rank_eligible=true`, and `display_authorized=true` for each candidate. These fields must come from the governed WOW result, not manual estimates.
- Include only model-authorized slips; preserve their original rank and candidate membership. Do not create a new slip, infer a joint probability, or rank slips using PropsMadness statistics.
- Do not include backend NO_PICK, held, non-publishable, non-rank-eligible, or unauthorized rows as recommendations. If no qualified slip exists, return `NO_SLIP` and do not fabricate a package.
- Export one league per package. Never fabricate receipt IDs, event IDs, probabilities, calibrated bounds, or authorization flags.

Return only a JSON object conforming to `wow.pm.candidate-package.v1`:

```json
{
  "schema": "wow.pm.candidate-package.v1",
  "governance": { "can_execute": false },
  "slips": [
    {
      "slip_id": "<WOW slip identifier>",
      "rank": 1,
      "candidate_ids": ["<candidate id 1>", "<candidate id 2>"],
      "model_id": "<WOW optimizer/model id>",
      "score_receipt_id": "<receipt if one exists>",
      "joint_probability": null,
      "calibrated_lower_bound": null,
      "correlation_status": "<actual WOW result>",
      "rank_eligible": true,
      "display_authorized": true
    }
  ],
  "candidates": [
    {
      "candidate_id": "<unique id>",
      "player": "<exact player>",
      "league": "NBA",
      "market": "<canonical market>",
      "exact_line": "<exact raw threshold>",
      "direction": "MORE",
      "prediction_id": "<actual prediction receipt id>",
      "score_receipt_id": "<actual score receipt id>",
      "model_id": "<controlling specialist id>",
      "probability": 0.0,
      "calibrated_lower_bound": null,
      "calibration_status": "<actual status>",
      "terminal_status": "<actual terminal status>",
      "rank_eligible": true,
      "display_authorized": true,
      "event_id": "<canonical event id>"
    }
  ]
}
```

The null values above are schema placeholders only. Replace them only with actual values; otherwise omit optional fields where allowed. A `joint_probability` is not the product of leg probabilities unless WOW's approved optimizer explicitly returns that value.

After the extension returns `wow.pm.evidence-handoff.v1`, re-resolve every WOW receipt using the canonical WOW receipt lookup, verify that the candidate and slip remain display-authorized/rank-eligible and current, and compare PM's exact provider/line/direction/status/opportunity evidence. PM evidence may corroborate, contradict, or leave a candidate unresolved; it must never overwrite WOW model probabilities or promote a held candidate. Re-run the governed slip reconciliation/correlation checks after any leg is removed. Publish only the exact slips still authorized by WOW's terminal reducer. Keep `can_execute=false`.
