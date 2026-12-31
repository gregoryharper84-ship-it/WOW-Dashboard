# Quarantined NFL props: what shows they were pregame? (#491)

**Sensitivity analysis only.** No row here is accepted, eligible or prospective
evidence. The live rule, the quarantine and every threshold are unchanged.

**Question.** #3410 quarantined settled NFL props because their recorded lock is
earlier than their score. The collectors stamped the lock at run start; #3412
fixed new rows. Does anything else show the old ones were saved before kickoff?

## Withdrawn: transaction-id witness
The first version (`fcfbb9f9`) trusted another transaction with a higher id that
started before kickoff. **That proves nothing.** PostgreSQL fixes `now()` when a
transaction starts but assigns its id at its first write. Both transactions can
start before kickoff and write after it. The reviewer gave this counterexample
(comment 8257585595); it reproduces on PostgreSQL 16, and a test keeps it.

## What is counted instead (`report.json`, settled props)

| | Settled | Pass live rule | Direct receipt | Next row only | No support |
|---|---|---|---|---|---|
| Anytime TD | 475 | 0 | 352 | 123 | 0 |
| Passing yards | 117 | 1 | 109 | 7 | 0 |
| Receiving yards | 445 | 7 | 339 | 99 | 0 |
| Rushing yards | 312 | 3 | 270 | 39 | 0 |
| All | 1,349 | 11 | 1,070 | 268 | 0 |

- **Direct receipt (stronger).** The scoring call saves its own row before it
  returns. That row passes the **live** rule unchanged and holds the same
  snapshot, side, artifact, score time, probability and kickoff. The collector's
  row began afterwards and before kickoff, so the receipt had been saved by then.
- **Next row (weaker).** The collector saves one row at a time within a market.
  It began the next row of the same run before kickoff, so this one was done.

#3414 keeps direct rows out of the cohorts because people choose which bets to
ask about. These receipts came from the collector's own slate runs. Whether that
reason still applies to them is a decision for the owner and the reviewer.

**Leakage.** All 2,753 settled rows recompute from their stored snapshot alone
(largest difference 2.2e-16). No history holds the game itself or a game from the
same or a later week. Every kickoff equals nflverse's. This shows what the score
used, not when the row became visible.

## Limits, for the reviewer
- Both kinds of support rest on one client sending its requests in order. The
  code shows that (`ledger.insert_prediction`; the loop in
  `run_generic_forward_route`, also read at seven commits from 09-20 to 12-25).
  The database does not record it.
- Commit times do not exist: `track_commit_timestamp` is off.
- `created_at` and a direct receipt's `locked_at` are database defaults. A
  privileged writer could supply other values.
- Transaction ids wrap at 2^32 and give no commit time. They are used only to
  confirm row order; all are below 12 million.
- The method was designed after the outcomes were known. It uses times, ids and
  scores, never results.
- It says when a forecast was made, not that it is any good. MLB was not studied.

**Rerun.** Save the queries in
`scripts/nfl_prop_insert_time_evidence_export.sql` as JSON, then run
`python scripts/nfl_prop_insert_time_evidence_research.py <folder> --out <file>`.
The exports are not committed; `report.json` holds their SHA-256 values.
