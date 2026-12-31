# Current-evidence input audit

Research note for the isolated NBA challenger. Not a certification.
`can_execute=false`.

## What production snapshots already store

On 2026-12-31, NBA `wow_prop_evidence_snapshots` rows include:

- official player id in `role_status.player_id`
- ten prior games in `box_score_log`, each with date, game id, minutes, and
  PTS/REB/AST components
- `opportunity_ledger.l10_minutes`
- target-player lineup status only

The same official id is stored under display-name variants, including
`A.J. Green` / `AJ Green` (`1631260`) and `Kel'el Ware` / `Kelel Ware`
(`1642276`). Team-tag suffixes such as `Derrick White (BOS)` share the untagged
player's id. Those pairs are verified aliases. They are not separate players.

## What the held scorer does with that evidence

`simulate_exact_line` does not read the box-score log, minutes, role, or official
id. It looks up a frozen display name. A punctuation miss falls through to the
single NBA cohort mean. That is the frozen-means defect.

## Minutes, rotation, teammate availability, role

| Input | Present on the snapshot? | Used by this frozen challenger? |
|---|---|---|
| Player minutes, last 10 | Yes, `box_score_log.minutes` and `l10_minutes` | Yes. Projected minutes are the mean of the three most recent games. |
| Recent rotation | Only as the player's own recent minutes | Partially. Own minutes move the mean. Teammate rotation does not. |
| Target role / starter status | Yes, target player only | Recorded when present. Does not move this frozen mean. |
| Teammate availability | Not stored on the snapshot | No. Missing teammate context is not imputed. |
| Ten confirmed starters | Separate table `wow_v17_nba_confirmed_lineups` | Not an input to this minutes-rate method. |

A later family that uses teammate availability needs those inputs stored before
tip, a new artifact hash, and a new protocol. This audit does not authorize that
family.

## Ten-confirmed-starter coverage

Checked 2026-12-31 after 17:39Z:

- 84 NBA snapshots that day; 12 had target status `PROPLINE_LINEUP_CONFIRMED_STARTER`
  and 65 had `PROPLINE_LINEUP_EXPECTED_STARTER`.
- `wow_v17_nba_confirmed_lineups` had confirmed ten-starter rows for
  `NBA:0022600477` and held rows with reason `TEAM_LINEUP_NOT_CONFIRMED` before
  that confirmation.
- Target-player confirmation is not the same fact as ten confirmed starters.

The ten-starter requirement restricts forward coverage while lineups are still
expected. It also blocks a role-aware model from treating an unconfirmed slate
as known. This note does not change that requirement. Any waiver needs approval.
The existing #3430 opening condition stays in force.

## Training status

This challenger has no fitted coefficients. The method is deterministic from the
stored prior games. No Brier score is claimed. December 2026 offers are already
used and are not an untouched validation set.
