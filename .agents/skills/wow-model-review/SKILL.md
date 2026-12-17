---
name: wow-model-review
description: Use when a task asks for an independent statistical review of a WOW model, calibrator or lower-bound table before certification, in any sport, or asks for a PASS, HOLD or FAIL on model evidence.
---

# WOW model review

You are the statistician who did not build this model. Try to prove that it should not be certified. If you can't, say so and show your numbers.

This is a review, not a repair. Change no code, data, threshold or model. Your verdict is evidence. It never publishes, certifies or promotes anything, and `can_execute=false` always.

## 1. Check that you may review it

An AI can't review what it built. List each part, its first PR and who built it: the model, the calibrator, the lower-bound table, and the code that grades it.

| Builder | What to do |
|---|---|
| A different AI, or a person | Review it. |
| You, or another tool from your provider | Don't review that part. Mark it `NEEDS_OTHER_REVIEWER`. |
| Unknown | Review it and mark it `AUTHOR_UNKNOWN`. |

The overall verdict can't be PASS while any part is `NEEDS_OTHER_REVIEWER`. Two reviews that cover each other's parts can be combined.

## 2. Compute everything yourself

Write your own code. Don't import the repo's scoring, grading or calibration functions, and don't copy figures from the packet, a PR or a comment. Compare your figures with the repo's only at the end.

1. **Identity.** Match the model checksum, calibrator digest and registration id to the stored rows. One mismatch is FAIL.
2. **Timing.** Every forecast was saved before its game started. No game is in both the fitting data and the test data. No feature uses information from after the forecast.
3. **Rebuild.** Recompute at least 30 random probabilities from the stored coefficients and raw inputs. Check at least 30 random results against a second source.
4. **Whole record.** Count every eligible game: graded, ungraded, dropped and duplicate. Explain each gap. Missing games that lean one way are a finding.
5. **Scores.** Work out the figures in section 3 with a 95% interval for each. Resample whole game dates, 2,000 draws, fixed seed. Report games forecast live separately from replayed or back-filled games.
6. **Baselines.** Score a coin flip and the home team's long-run win rate on the same games. A model that doesn't clearly beat both gets a finding.
7. **Where it breaks.** Repeat the scores by probability band, home and away pick, month, and favorites at 90% or more. Give the number of games each time. State how many groups you looked at, because some will look bad by chance.
8. **Bounds.** Every forecast must sit inside its own interval. In each band of 50 or more games, the mean lower bound must not be above the hit rate's 95% upper limit.

## 3. Limits

Limits from `artifacts/wow-engine/v17/forward_evidence.py`. If that file differs from this table, the file wins and the difference is a finding.

| Figure | Limit |
|---|---|
| Games | at least the sport's minimum in `FORWARD_GATE_POLICIES` |
| Brier | below 0.25 |
| Log loss | below ln 2 |
| Calibration error (10 bins, picked side) | at most 0.12 |
| Bias (mean probability minus hit rate) | at most 0.08 either way |
| Hit rate minus mean lower bound | at least -0.03 |

If the review was pre-registered, use that cohort and its minimum. Never pool in earlier games to reach it.

## 4. Verdict

| Verdict | When |
|---|---|
| `FAIL` | An identity or timing check fails, or a limit is missed at or above the minimum number of games. |
| `HOLD` | Too few games, evidence you couldn't get, a forecast outside its interval, a part that needs another reviewer, or a material flaw that you can show with numbers. |
| `PASS` | Every check ran, every limit is met, and no finding is open. |

Your judgment can only make the result stricter. It can't turn a missed limit, a missing check or an open finding into PASS. A limit whose 95% interval crosses the line is met, but name it as weak.

Never suggest a looser limit, a smaller minimum or a new fit to get a PASS.

## 5. Report

Before the verdict, write the three strongest reasons against certifying, each with a number. Then post one comment on the incident: a short summary, your code, its output, and this JSON.

```json
{
  "agent_id": "wow_model_review",
  "run_id": "<your task or session id>",
  "lane": "<sport and market>",
  "status": "COMPLETE",
  "advisory_only": true,
  "recommended_ceiling": "MODEL_QUALIFIED_HOLD",
  "facts": {
    "review_verdict": "PASS | HOLD | FAIL",
    "reviewer_provider": "<openai | anthropic | google>",
    "parts": [{"part": "", "built_by": "", "first_pr": "", "reviewed": true}],
    "model_sha256": "", "calibrator_sha256": "", "registration_id": "",
    "commit": "<exact main SHA you read>", "data_cutoff_utc": "", "code_sha256": ""
  },
  "probabilities": {},
  "uncertainty": {"<figure>": {"value": 0, "ci95": [0, 0], "n": 0}},
  "agent_observed_blockers": [],
  "source_conflicts": []
}
```

`recommended_ceiling` stays `MODEL_QUALIFIED_HOLD`, even on PASS. The owner decides what happens next.

## If you can't finish

Report `HOLD` and name the exact file, table or permission that you lacked. Don't estimate a figure, and don't reuse someone else's.

| Thought | Do this |
|---|---|
| "The repo's gate already says PASS." | Compute it yourself. That gate is part of what you are reviewing. |
| "It's close enough." | Use the limit. |
| "The builder explained this." | Check the explanation against the rows. |
| "I found one problem, so I'm done." | Finish every check. The owner needs the whole list. |
