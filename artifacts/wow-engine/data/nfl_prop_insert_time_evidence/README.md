# Quarantined NFL props: what shows they were pregame? (#491)

**Sensitivity analysis only.** No row here is accepted, eligible or prospective
evidence. The live rule, the quarantine and every threshold are unchanged.

#3410 quarantined settled NFL props because their recorded lock is earlier than
their score. The collectors stamped the lock at run start; #3412 fixed new rows.
Two questions follow. Was the score saved before kickoff? And who asked for it?

## Result (`report.json`; one line per quarantined prop in `origins.csv`)

| | TD | Passing | Receiving | Rushing | All |
|---|---|---|---|---|---|
| Settled | 475 | 117 | 445 | 312 | 1,349 |
| Pass the live rule | 0 | 1 | 7 | 3 | 11 |
| Collector origin corroborated | 103 | 28 | 100 | 72 | 303 |
| UNKNOWN: before the request logs | 241 | 79 | 233 | 194 | 747 |
| UNKNOWN: player requested earlier | 4 | 1 | 4 | 3 | 12 |
| UNKNOWN: no single collector job | 4 | 1 | 2 | 1 | 8 |
| UNKNOWN: no direct receipt | 123 | 7 | 99 | 39 | 268 |

No market reaches the 230 settled props a calibrator candidate needs from
corroborated props alone.

## Saved before kickoff: the direct receipt
The scoring call saves its own row before it returns. For 1,070 quarantined props
that row passes the **live** rule unchanged and has the same snapshot, side,
artifact, score time, probability and kickoff. `code_versions` in the report
checks the save order in all 27 versions of the three files involved, for the
period from 11-20 to 12-30. It reads source; it does not record what ran.

## Who asked: origin
No stored column says who caused a receipt, and a match proves nothing: the ledger
id leaves out the score time, so scoring a prop again returns the existing
receipt, and the collector copies its older score time. "Corroborated" therefore
needs all of these, and anything less stays UNKNOWN:

1. The receipt is in no recorded pick request and no Daily scan.
2. It was saved after the collector's run began.
3. The run start and the save fall inside exactly one NFL collector job step in
   GitHub Actions. `origins.csv` gives the run and job ids.
4. The server's own slate discovery found the candidate (snapshot label).
5. No recorded request used that snapshot, or named that player in any market in
   the 10 days before.
6. The web request logs cover the time. A direct `POST /score-prop` leaves no
   database record. The oldest log entry is 2026-12-17T14:09:39Z.

The 747 pass checks 1 to 5 and fail only 6. The logs that would settle them are
gone. Every `/score-prop` call the logs do hold was rejected, read 2026-12-31
~16:02Z: 405 `a9cfb7f4-02f4-488e`, 401 `bf940284-a092-4cef`, 422
`7e6b0bcc-aa6a-42bb`, 422 `88134a39-5fa4-4ab8`.

## Not support
- **Transaction-id witness (withdrawn).** PostgreSQL fixes `now()` when a
  transaction starts but assigns its id at its first write (comment 8257585595,
  reproduced on PostgreSQL 16, kept as a test).
- **Next row of the run.** The columns cannot separate two runs that share a
  market and start time (comment 8258266538); a test shows them merging. In the
  590 stored groups no prop and side repeats, and every MORE is followed by its
  LESS, so no mixing is visible. That is not a run id, so it counts for nothing.

## Leakage
All 2,753 settled rows recompute from their stored snapshot alone (largest
difference 2.2e-16). No history holds the game itself or a game from the same or a
later week. Every kickoff equals nflverse's.

## Limits, for the reviewer
- Corroborated means every record we have agrees. It is not a stored run id.
- `created_at` and a receipt's `locked_at` are database defaults, and commit times
  do not exist (`track_commit_timestamp` is off). A privileged writer could supply
  other values.
- The lines are WOW's own half-points from the last ten games, not book offers.
- The method was designed after the outcomes were known. It uses times, ids and
  scores, never results.
- It says when a forecast was made, not that it is any good. MLB was not studied.

**Rerun.** Collect the inputs listed in
`scripts/nfl_prop_insert_time_evidence_export.sql`, then run
`python scripts/nfl_prop_insert_time_evidence_research.py <inputs> --out <folder>`.
The inputs are not committed; `report.json` holds their SHA-256 values.
