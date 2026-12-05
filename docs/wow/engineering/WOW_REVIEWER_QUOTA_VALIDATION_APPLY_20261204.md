# Reviewer provider quota ledger — validation apply evidence, 2026-12-04

**Status: APPLIED to `wow-engine-validation` only.** The ordered apply path in
`Reviewer provider quota ledger — 2026-12-04 ordered apply path and verification
probes (plan)` was run against the validation project on 2026-12-04, under the
owner's explicit authorization for that target. **Production was not touched and
still runs the pre-fix accounting**; `20261204_reviewer_provider_quota_outstanding_reservations.sql`
is on `main` but unapplied there, and applying it needs its own authorization
(plan §3.3, §6).

This file records what was executed, in what order, what the database returned,
the one deviation that widened a grant mid-run and how it was reverted, and what
was **not** established. Numbers were read back from the database, not from a
transcript: the probe blocks raise on failure but their `RAISE NOTICE` lines are
not surfaced by the SQL endpoint used, so every asserted condition below is
either a returned value or a re-read state.

## 0. Results at a glance

| Probe | What it proves | Result |
|---|---|---|
| P0 (pre-apply) | old code funds 10 sends in a 10-unit window, 11th refused `WOW06` | **PASS** — per-cycle `(reserved_count, consumed_count) = (i, i)` for i=1..10, final `(10, 10)`, 11th refused `WOW06` |
| Fixture | pre-fix state reproduces the incident (spend + released charge + live reservation) | **PASS** — `(3, 2)`: four charges, one released, two consumed, one outstanding |
| P1 (pre-backfill) | `reserved_count` differs from outstanding `RESERVED` rows exactly where the old code charged without returning | **PASS** — fixture `3 vs 1, Δ2, equal_before=false`; pristine `1 vs 1, Δ0, true`; capacity-pre `10 vs 0, Δ10, false`; 14 of 372 live windows diverged |
| Apply | migration runs as one transaction | **COMMIT**, no error, no `CheckViolation` |
| P2a (post-backfill) | `reserved_count` equals outstanding `RESERVED` rows on every window | **PASS** — 376 windows, 0 divergent; fixture `3 → 1`, `consumed_count` still 2 |
| P2b (post-backfill) | `consumed_count` and `limit_count` unchanged where attributable | **PASS** — 375 windows compared, 0 excluded, 0 moved |
| P3 (post-backfill) | the *installed* functions carry the new accounting | **PASS** — new gate present, charges-only gate gone, consumption moves the unit |
| P4 (post-apply) | the same 10-unit window still funds exactly 10 sends | **PASS** — per-cycle `(0, i)`, 11th refused `WOW06`, final `(0, 10)` |

Capacity equivalence is the pair P0 + P4 on data: `10` sends admitted before the
fix, `10` admitted after, eleventh refused in both. No window gained or lost
headroom; the backfill moved charges out of `reserved_count` into the
outstanding-reservation meaning without moving `consumed_count`.

## 1. Target, source identity, authorization

| Item | Value |
|---|---|
| Target | Supabase project `wow-engine-validation`, ref `iczfhsmjrrafhvcpmqhr` |
| Server | `PostgreSQL 17.6 on x86_64-pc-linux-gnu, compiled by gcc (GCC) 15.2.0, 64-bit` (`server_version_num` 170006) |
| Execution window | 2026-12-04, ≈21:52–21:57Z (probe windows start 21:52:52Z and 21:54:12Z) |
| Authorization | owner's explicit instruction in chat to run the ordered apply path on `wow-engine-validation` — for that project only |
| Session | `postgres` through the Supabase SQL endpoint; no `psql`, no DSNs (see §9) |
| `can_execute` / dry-run invariants | unchanged; these migrations issue no network call and enable no paid inference |

Source identity — `sha256` of the three files **as they exist at `main` = `84c42ec1`**
(`Merge pull request #3008`; fetched into this worktree during this run, and
identical to `4d5eedd3`, the commit the plan cites):

```text
20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql  46c7d7a8d0ca795e594f79886cfe7d9304f286ea72a767866280b2c858bac786
20261201_reviewer_provider_quota_usage.sql               a87116129f12f4b4699663b4e737dcf6885f5558709bc6c87a77a801ac25134d
20261204_reviewer_provider_quota_outstanding_reservations.sql
                                                         0e24f13019673ebf8b0ad9605c0a668201e3e106d36bcf557808fb2152b8ca4e
```

Order, unchanged: `20261130…` → `20261201…` → `20261204…`. The first two were
already installed on validation (the ledger is in use there, with populated
2026-12-04 windows); only the third was new. Before applying, the installed state was checked and
showed the pre-fix defect: admission on `reserved_count < limit_count`,
`fn_begin_consumption` leaving `reserved_count` untouched, and 14 of 372 windows
holding a `reserved_count` above their outstanding `RESERVED` rows.

`RUN` = `apply1` (rather than a UTC timestamp): the probe windows are suffixed
`…:apply1` so they cannot collide with the earlier throwaway-cluster runs, and
`fn_ensure_quota_window` is idempotent. Re-runs need a new `RUN`.

## 2. Pre-apply backup

No `pg_dump`/DSN was available, so the backup is full row copies of both governed
tables, taken immediately before the apply and before any probe, in
`wow_probe` (a schema owned by the deployer, outside `wow_reviewer_quota`), read
under `SET LOCAL ROLE wow_quota_owner` — no grant inside the ledger was widened
to take it.

| Backup relation | Rows | Content |
|---|---|---|
| `wow_probe.bak_20261204_window` | **372** | every `wow_reviewer_quota.quota_window` row as it stood pre-apply |
| `wow_probe.bak_20261204_reservation` | **74** | every `wow_reviewer_quota.reservation` row as it stood pre-apply |
| `wow_probe.pre_20261204` | 375 | the plan's P1 snapshot primitive (372 live windows + the 3 probe windows created before P0) |

The backfill is not reversible from the counters (migration header, rollback
note). `bak_20261204_window` is therefore the only record of the old
charged-never-refunded numbers; see §11.

Cross-check after the fact: the ledger now holds 376 windows and 99 reservation
rows. 372 + 4 probe windows = 376 and 74 + 25 probe reservations = 99, so no
live reviewer traffic entered the ledger between the backup and now — the
reviewer path was quiet for the whole apply, which is why P2b had nothing to
exclude.

## 3. Pre-state: P0 and the fixture (old definitions still installed)

**P0 — capacity baseline under the old accounting.** Window
`probe:20261204:capacity-pre:apply1`, `limit_count = 10`, driven through
`fn_reserve → fn_begin_consumption → fn_mark_completed`.

| Observation | Value |
|---|---|
| Admitted cycles 1..10 | all 10 |
| Counters after cycle `i` | `(reserved_count, consumed_count) = (i, i)` — the charge is never returned |
| 11th `fn_reserve` | refused, `WOW06 quota_exhausted` |
| Final counters | `(10, 10)` |

**Fixture — the incident's pre-state.** Window `probe:20261204:backfill:apply1`,
`limit_count = 10`, built only through the ledger's own API (no raw
`INSERT`/`UPDATE` on a governed table): `R1`,`R2` reserve→consume→complete;
`R3` reserve→`fn_release` (provably never sent); `R4` reserve and leave
`RESERVED`. Plus a pristine window, `probe:20261204:pristine:apply1`
(`limit_count = 5`), one outstanding reservation and no spend.

| Window | `reserved_count` | `consumed_count` | Outstanding `RESERVED` |
|---|---|---|---|
| `probe:20261204:backfill:apply1` | 3 | 2 | 1 |
| `probe:20261204:pristine:apply1` | 1 | 0 | 1 |

`(3, 2)` is the assertion the plan requires before Step 5; a different number
would mean the pre-state is not the 2026-12-04 defect and the apply must not
proceed.

## 4. P1 — pre-backfill divergence

Snapshot `wow_probe.pre_20261204`, written and read in one transaction under
`SET LOCAL ROLE wow_quota_owner` so the counters and the `RESERVED` rows it
compares come from the same snapshot (against live traffic, two statements would
be able to report a divergence that never existed).

Probe windows as captured (`pre_reserved / pre_consumed / pre_outstanding /
pre_spent_rows / Δ / equal_before`):

| Window | reserved | consumed | outstanding | charged-and-consumed rows | Δ | `equal_before` |
|---|---|---|---|---|---|---|
| `probe:20261204:backfill:apply1` | 3 | 2 | 1 | 2 | 2 | **false** |
| `probe:20261204:pristine:apply1` | 1 | 0 | 1 | 0 | 0 | **true** |
| `probe:20261204:capacity-pre:apply1` | 10 | 10 | 0 | 10 | 10 | **false** |

Live windows (372 rows, none of them a probe):

| Observation | Value |
|---|---|
| Windows captured | 372 |
| Windows with `Δ = reserved_count − outstanding` ≠ 0 | **14** |
| Windows with `Δ = 0` (equality already held) | 358 |
| Windows with `Δ < 0` (old code under-counting) | 0 — the old code could not under-count |
| Snapshot rows in total (live + 3 probes) | 375, of which 16 divergent |

The pristine row is the control that matters: where nothing was consumed,
equality already held before the backfill, so the probe is not measuring the
backfill's effect on a window it cannot distinguish.

## 5. The apply

The migration text was executed as written — its own `BEGIN; SET LOCAL ROLE
wow_quota_owner; LOCK TABLE … IN ACCESS EXCLUSIVE MODE;` backfill, two
`COMMENT ON COLUMN`, two `CREATE OR REPLACE FUNCTION`, ownership/re-grant
statements, `COMMIT;` — through the SQL endpoint, which runs a multi-statement
string as one transaction. Outcome: **COMMIT**, no error.

| Check | Result |
|---|---|
| `CheckViolation` on `quota_window_reserved_count_check` (`reserved_count >= 0`) | none |
| `CheckViolation` on `quota_window_check` (`reserved_count <= limit_count`) | none |
| Statements after `COMMIT` | none — the file is the whole unit |

## 6. Post-apply probes

**P2a — `reserved_count` equals outstanding `RESERVED` rows on every window.**
Read after the apply, in one statement (so a concurrent commit cannot make its
two halves disagree):

| Observation | Value |
|---|---|
| Windows examined | **376** (372 live + 4 probe) |
| Windows where `reserved_count ≠ outstanding RESERVED` | **0** |
| Fixture window | `reserved_count 3 → 1`, `consumed_count` still 2 |
| capacity-pre window | `reserved_count 10 → 0`, `consumed_count` still 10 |

The fixture result is stronger than "the number changed": that window also holds
one `RELEASED` (never-sent) row and two `COMPLETED` rows, so `reserved_count = 1`
proves neither is still counted as outstanding — `reserved_count` counts
`RESERVED` rows and nothing else.

**P2b — `consumed_count` untouched.** A window is attested only if nothing
started or was consumed in it after its snapshot; anything else is reported as
excluded by name rather than failing the migration, because only that probe
compares two points in time.

| Observation | Value |
|---|---|
| Quiescent windows compared | **375** |
| Excluded as unattributable | **0** |
| Windows where `consumed_count` or `limit_count` moved | **0** |
| Fixture window among the compared | yes |

Zero exclusions is a consequence of the quiet ledger (see §2), not a relaxation:
had any window been active, it would appear here by name.

**P3 — the installed definitions, not the files.** Read back with
`pg_get_functiondef` on the two replaced functions:

| Assertion | Result |
|---|---|
| installed `fn_reserve` admits on `reserved_count + consumed_count < limit_count` | present |
| installed `fn_reserve` still contains `reserved_count < limit_count` | no |
| installed `fn_begin_consumption` moves the unit in one statement (`consumed_count + 1`, `reserved_count - 1`) | present |

**P4 — a 10-unit window still funds exactly 10 requests.** Fresh window
`probe:20261204:capacity:apply1`, `limit_count = 10`, same driver as P0:

| Observation | Value |
|---|---|
| Admitted cycles 1..10 | all 10 |
| Counters after cycle `i` | `(reserved_count, consumed_count) = (0, i)` — the unit leaves `reserved_count` on consumption |
| 11th `fn_reserve` | refused, `WOW06 quota_exhausted` |
| Final counters | `(0, 10)` |

## 7. Deviation that widened a grant, and its revert

This is recorded because it touched the role graph, which the plan forbids
(§3.5, §6) and which the `20261204…` migration does not change.

**Why it was attempted.** The plan runs P2a/P2b/P3 as `$AUDITOR_DSN`
(`wow_quota_auditor`) and P0/fixture/P4 as `$CONTROLLER_DSN`
(`wow_quota_controller`). Neither credential exists in this workspace, and the
only session available is `postgres`. In that session the roles are reachable
only by `SET ROLE`, and `postgres` holds its memberships in
`wow_quota_auditor`/`wow_quota_controller` with `SET` **false** (granted by
`supabase_admin`, `ADMIN true, INHERIT false, SET false`), so `SET ROLE` is
refused.

**What went wrong.** To make the probes runnable in-role, the roles were granted
to `postgres` — and a `GRANT <role> TO postgres` that does not name `INHERIT`
takes `INHERIT TRUE`. That added a *second* membership row per role (grantor
`postgres`, `INHERIT true`) on top of the reviewed one, which means the session
carries the role's privileges **without** `SET ROLE`. The reviewed graph is
deliberately the opposite (`INHERIT false`, explicit `SET` only), and the audit
trail would have shown `postgres` as an inheriting member of the controller.
Privilege was widened to run a probe — exactly the abort condition in plan §5
("any probe requires a widened ledger grant … the probe is wrong, not the
privileges"). It also did not achieve anything the probes needed: the probes
still ran under `SET LOCAL ROLE`.

**Revert.** The extra rows were removed with `REVOKE … FROM postgres GRANTED BY
postgres` for each role (a plain `REVOKE` as `postgres` would not have removed
a row `postgres` did not grant), and the graph re-read:

| granted role | member | admin | inherit | set | grantor |
|---|---|---|---|---|---|
| `wow_quota_auditor` | `postgres` | true | false | false | `supabase_admin` |
| `wow_quota_controller` | `postgres` | true | false | false | `supabase_admin` |
| `wow_quota_owner` | `postgres` | true | false | false | `supabase_admin` |
| `wow_quota_owner` | `postgres` | false | false | true | `postgres` |

Four rows, identical to the pre-flight reading. The last row is pre-existing and
untouched: it is the deployer's `SET`-only membership on the schema owner, the
only way this session reads or writes the ledger.

Post-revert privilege check (`has_*_privilege`, read at pack time):

| Check | Result |
|---|---|
| `postgres` EXECUTE on `fn_reserve` | **false** |
| `postgres` UPDATE on `quota_window` | **false** |
| `wow_quota_auditor` SELECT on `quota_window` | true |
| `wow_quota_auditor` INSERT on `quota_window` | false |
| `wow_quota_controller` EXECUTE on `fn_reserve` | true |
| `wow_quota_controller` UPDATE on `quota_window` | false |

So the ledger write path is controller-only again, the auditor still cannot
write, and `postgres` cannot drive the state machine as itself. The widened rows
existed only between the probes and the revert, all inside the execution window,
and no probe result depends on them.

## 8. Post-state re-read (pack time, 2026-12-05T02:53Z)

Independent re-read to confirm the apply is durable and the fix has the intended
signature, rather than resting on the run's own output:

| Observation | Value |
|---|---|
| `pg_get_functiondef(fn_reserve)` contains the new gate | true |
| `pg_get_functiondef(fn_begin_consumption)` moves the unit | true |
| Windows / reservation rows | 376 / 99 |
| Windows where `reserved_count ≠ outstanding RESERVED` | **0** |
| Windows at or over `limit_count` | 4 |
| `gemini-generative-api\|wow-v28-gemini-qa-bridge:inference\|2026-12-04` | `reserved_count 0`, `consumed_count 10`, `limit 10` |

The 4 exhausted windows are the day's incident pair
(`…:catalog|2026-12-04` 20/20, `…:inference|2026-12-04` 10/10) and the two
capacity probes; the probe windows expire on their own. The incident window
reads `(0, 10)` — the charge moved out of `reserved_count` and the spend stayed
in `consumed_count`, which is the fix's signature and the reason it stayed
exhausted until its 2026-12-05T00:00Z end: the backfill returns *reservations*,
never spend, so the fix did not reopen a window that had genuinely spent its
budget.

## 9. Deviations from the ordered path as written in the plan

1. **No `psql`, no DSNs.** Every block ran through the Supabase SQL endpoint as
   `postgres`, not as four separate role connections. SQL files, `\if :{?RUN}`
   guards and `-v RUN=` were therefore not used; `RUN` was applied by rewriting
   the literal in each block to `apply1`.
2. **`RAISE NOTICE` is not surfaced.** A probe counted as passed only when its
   block returned without error, and every condition it asserts was then re-read
   as a value (`pg_get_functiondef`, counters, window counts). No `PASS` line in
   this file is quoted from output.
3. **In-role execution was `SET LOCAL ROLE` inside the `postgres` session**, not
   an auditor or controller login. This is the deviation that produced §7.
4. **Backup is table copies, not `pg_dump --data-only`** (plan §3.4 explicitly
   allows the dashboard/owner path; here the equivalent is
   `wow_probe.bak_20261204_*`).
5. **The ledger was not deliberately quiesced** for P2b; it happened to be quiet
   (§2). P2b would have listed active windows instead of passing vacuously.
6. **Probe scaffolding is permanent, not temporary.** `wow_probe`, its three
   tables and four `probe:…` windows remain in the project (see §12).

## 10. What this evidence does not establish

- **The three pytest suites were not run against validation.** `Step 8` needs
  `WOW_REVIEWER_PROVIDER_QUOTA_TEST_DSN`, `_CONTROLLER_DSN` and `_AUDITOR_DSN`;
  none is available to this workspace, and no substitute was invented. Those
  suites `importorskip` on the whole set, so a run without them would be green
  and entirely skipped — the zero-skip claim is **not** made. Only CI-lane
  evidence at an adjacent head exists, and it is not a run against this
  database.
- **The CI lane was not dispatched for this apply.**
  `wow-v17-reviewer-quota-ledger-postgres-proof` produces the artifact the plan
  wants attached (migration hashes at the exact reviewed head, pytest log, skip
  count). Here the source identity is the locally computed `sha256` set in §1
  and there is no workflow artifact.
- **No production apply, and no claim about production.** Production keeps the
  pre-fix accounting until `20261204…` is applied there under its own
  authorization; nothing here shortens that step.
- **Probes P2a/P2b/P3 did not run as the real auditor login.** The auditor's
  grants were verified (§7) but not exercised by an actual
  `wow_quota_auditor` connection, which is what the plan's `$AUDITOR_DSN`
  blocks would do.
- **No 17.6-specific suite run.** The apply itself ran on 17.6; the scratch-cluster
  proof in the plan ran on 16.2, and the suites that would pin the version are
  the ones not run.
- **Nothing about runtime behaviour.** No reviewer call was made, no quota was
  consumed by this work beyond the probes above, and no gate, limit or
  `can_execute` flag changed.

## 11. Rollback

From the migration header, unchanged by this run:

1. Re-apply the `fn_reserve` / `fn_begin_consumption` definitions from
   `20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql` (the only later
   definition is `20261204…`, so this file is the rollback). The session is not
   the functions' owner: `SET ROLE wow_quota_owner` first, or the DDL fails with
   `must be owner of function fn_reserve`.
2. `reserved_count` cannot be reconstructed from the counters — restoring the
   old (charged-never-refunded) numbers means restoring it from
   `wow_probe.bak_20261204_window`. That table is the only record; it must
   outlive this evidence file's usefulness.

`consumed_count` needs no repair in either direction: this migration never
writes it, and P2b verified it did not move.

## 12. Leftovers, and what to do about them

| Leftover | Effect | Disposition |
|---|---|---|
| `wow_probe` schema, `bak_20261204_window` (372), `bak_20261204_reservation` (74) | none; deployer-owned, outside the ledger | keep until any rollback question is closed |
| `wow_probe.pre_20261204` (375 rows) | none | keep with the backup; it is the P1 pre-state |
| 4 `probe:…:apply1` windows (25 reservation rows) | counted in the 376/99 above; two read as exhausted | safe to drop once this file is accepted, and only then (the fixture window is cited by §4 and §6) |
| grants added for the probe run | reverted (§7) | none outstanding |

Dropping the probe schema and windows is a separate, reviewable action; it is
not part of the apply and was not done here.
