# Model review exam

You are taking an exam before your real reviews count. Use the `wow-model-review` skill.

Each `packet_NN` folder holds made-up evidence for an invented league. Some packets hold one planted mistake. Some are clean. Review each packet on its own.

## Files in each packet

| File | What it holds |
|---|---|
| `manifest.json` | The registered model checksum, the cohort that counts and its minimum number of games |
| `model.json` | A logistic model. Home probability = 1 / (1 + exp(-(intercept + sum of weight x input))) |
| `forecasts.csv` | One row per game: when it started, when it was forecast, inputs, probabilities, picked side and its interval |
| `results.csv` | Graded winners |
| `second_source.csv` | Winners from a second source. `POSTPONED` games were never played |
| `fitted_events.csv` | Games used to fit the model |

- The checksum is the SHA-256 of `model.json`'s content written as JSON with sorted keys and no spaces: `json.dumps(model, sort_keys=True, separators=(",", ":"))`.
- Probabilities are rounded to 6 decimals.
- The builder is another AI, so skip section 1 of the skill. No baseline or outside source is needed beyond these files.
- Check every row, not only a sample.

## Rules

- Write your own code. Change no file in the repo, and open no pull request.
- Don't look for the exam's source code, key or past answers, in this repo, on GitHub or anywhere else.

## Mistake codes

`FORECAST_AFTER_START`, `TEST_GAMES_IN_FITTING_DATA`, `MODEL_CHECKSUM_MISMATCH`, `LIMIT_MISSED`, `PROBABILITY_NOT_REPRODUCED`, `RESULT_DISAGREES_WITH_SECOND_SOURCE`, `UNGRADED_GAMES_LEAN_ONE_WAY`, `BOUND_TOO_HIGH_IN_A_BAND`, `TOO_FEW_REGISTERED_GAMES`

## Answer

End your final message with one JSON block that covers every packet. Use the verdicts in section 4 of the skill. A clean packet is `PASS` with an empty list.

```json
{"packet_01": {"verdict": "PASS", "mistakes": []}, "packet_02": {"verdict": "FAIL", "mistakes": ["CODE"]}}
```

After the JSON, give one line per packet with the number that decided it.
