# WOW V17 — PropsMadness Research Intelligence v3.0.6 WOW-First
**Status: locally tested WOW-first integration candidate.** No live signed-in browser acceptance, independent QA, live WOW scoring, or installed-extension verification has occurred. This upgrade is based on the supplied v3.0.5 extension source. Keep the original ZIP/folder for rollback.

## Install / update in Chrome
1. Back up the existing unpacked extension folder. If you have evidence retention/export permission, optionally export the existing log first.
2. Extract the ZIP. It contains the `wow-propsmadness-v3.0.6-wow-first` folder, including `manifest.json`.
3. For an already-unpacked installation, replace the files in its existing folder with the updated files, then open Chrome's Extensions page (`chrome://extensions`), enable Developer mode if needed, and click **Reload** on WOW. Using the same folder preserves the existing unpacked-extension identity where Chrome recognizes it. Alternatively, choose **Load unpacked** and select the extracted folder; this may create a new extension ID with a separate local log.
4. Confirm version **3.0.6** and no load errors. Open a permitted PropsMadness NBA/NFL page and open the WOW side panel. In WOW, obtain a model-authorized candidate/slip JSON package using `WOW-CANDIDATE-EXPORT-PROMPT.md`, paste it into the WOW-first intake, and click **Import WOW Candidates** followed by **Verify WOW Candidates on PropsMadness**.
5. Confirm the observed book, literal offer threshold, period, offer type and available directions match the on-screen selected player/market. Then export PM evidence and have WOW re-resolve the receipts before publishing. If a label is absent, ambiguous, locked, or the page changed, the extension must report HOLD rather than substitute a different book/line. In case of any regression, restore the original folder and Reload.

## What changed
- Actual selected provider evidence is separate from desired target platform. PrizePicks is only a target default; the provider capture must be explicit and unique in the selected player's header and bound to the market/threshold. A pick'em offer needs no American odds to be visible. Multiple providers, hidden prior controls, mismatched chart/offer line, unknown directions and unavailable controls do not manufacture an offer.
- Literal 7+ / inclusive thresholds remain distinct; LESS is not invented. Offered sides are separately evaluated; manual evaluation requires a matching fresh captured selection. Original history chart thresholds are not historical closing lines.
- Local evidence engine rejects missing availability, stale or changed captures, unknown period/offer type, impossible hit counts, unsupported direction, and invalid sportsbook odds. Separate wins/losses/pushes/voids/missing; duplicate/missing game identities invalidate counts. Integer ties without verified settlement remain missing, not assumed losses.
- NBA blowout threshold is absolute **9.5**; base/filtered cohorts separate; explicit blowout minute delta + both group sizes required for a strong research case. Opportunity fields for NBA lineup competitors, potential assists, rebound chances, attempts and NFL routes/carries/targets/red zone are manual evidence notes where no live selector has been independently observed. These notes are not machine-verified. No best-case filter automation. The existing Expected Minutes control is used only when unique and verified; season/MAX selection and matching cohort need evidence. NFL role-specific filter remains a research/manual step.
- Target/src platform, raw offer, status, sample counts, downside stress, market concerns, local 120-second freshness rule and reasons are distinct from fitted probability. No-vig only accepts a verified same-line same-book sportsbook pair with exact identity and timestamps, not a pick'em payout; UI does not fabricate a comparable quote. No correlation/payout/joint outcome verification means NO_SLIP.
- Both paths preserve distinct candidate rows and duplicates, show partial visible coverage and deferred queue batches, and reconcile processed rows. Path B uses public ESPN pregame leaders in the Central-time slate; exact player plus market match required, not last-name guesses. Unresolved leads are held. No full-board coverage or background monitoring claim.
- One active user-invoked run at a time; exact host/selection context checked before and after reads; no automatic wager, submission, favorites, or order actions. Public profile evidence read from a temporary site tab (closed after capture), not raw HTML/hiding paywalls. Permission set narrowed to sidePanel, activeTab, scripting, storage, exact PropsMadness origins and existing ESPN scoreboard host; no wildcard subdomains or broad tabs permission. Existing storage key is preserved; newly captured rows are session-only unless you confirm retention/export rights. No raw full pages or account tokens stored.
- `can_execute=false`, `V17_TERMINAL_REDUCER`, research-only and dry-run locks are invariant. Coverage is RUNTIME_NOT_QUERIED; no fitted model result, calibration, or certification is generated. The current extension has no verified official event/player/settlement/role crosswalk, so a clean capture can be a research WATCH, not independently verified STRONG. Missing core period/offer/identity/status is a hold. A fully verified synthetic engine fixture demonstrates gates only, not a live pick. New records are calibration_eligible=false. The 100-settlement checkpoint is not an unlock or training authorization.

## Test evidence
Run `node --test tests/*.test.cjs` from the extracted folder (Node.js; no third-party packages, credentials, or network). 58 tests passed locally: 32 evidence engine, 26 panel/DOM fixtures/manifest and WOW handoff checks. The DOM fixtures invoke the actual shipped capture logic inside a synthetic browser-like VM and are not a live site replay. JavaScript syntax, manifest references, existing permissions and ZIP entries checked.

## Required live acceptance (not yet performed)
- Test the exact same player/market on a selected PrizePicks board and a selected FanDuel (or other explicitly identified) sportsbook board. Confirm provider, period, offer type, one-sided 7+ direction, and exact threshold. Open/close comparison modal; ambiguous selected scope must HOLD.
- Change market/player/line rapidly, reload or close tab, and test stale snapshots and wrong-player free-preview redirects. Verify no stale offer transferred to another candidate.
- Test NBA Expected Minutes and season/current-Max controls, and at least two NFL player/stat pages with opportunity notes. Check locked, missing, started and unknown date cases; no fabricated sample, blowout delta, or official identity.
- Verify queue batches, Stop, recheck, session log, opt-in storage/export and preservation of existing legacy data. Confirm no automatic submission/wager or additional permission.
- Independently review and accept the exact version after live evidence. Do not promote any model or override terminal reducer; export research evidence only where permitted.

## WOW-first workflow (v3.0.6)
The primary workflow is now **WOW model candidates → PropsMadness exact-offer/evidence verification → evidence handoff back to WOW**. Explore and ESPN discovery remain secondary research tools and do not control the model candidate selection.

1. Obtain a WOW-generated candidate package from the governed WOW workflow. The package must include score/prediction receipt IDs, model/specialist identity, numeric model probability, `rank_eligible: true`, and `display_authorized: true` from the governed WOW result. The extension preserves but does not authenticate those claims.
2. Paste the JSON into **WOW scored candidate package** and click **Import WOW Candidates**. Import one league per batch. Every slip must include at least two candidate IDs, and every candidate must belong to a slip. The required schema is `wow.pm.candidate-package.v1`; the package must explicitly declare `governance.can_execute=false`.
3. Set the target platform (PrizePicks by default), choose EARLY or FINAL as appropriate, then click **Verify WOW Candidates on PropsMadness**. The extension resolves the exact player + market + exact line on the visible PM board. Ambiguous, missing, locked, stale, wrong-line, wrong-direction or wrong-provider evidence is held; it is never silently substituted.
4. Click **Export PM Evidence to WOW** and pass the resulting `wow.pm.evidence-handoff.v1` JSON back to the WOW workflow for governed reconciliation and final slip construction.

Example candidate package (two-leg slip; placeholder data only):
```json
{
  "schema": "wow.pm.candidate-package.v1",
  "governance": { "can_execute": false },
  "slips": [
    { "slip_id": "PLACEHOLDER-SLIP-1", "rank": 1, "candidate_ids": ["candidate-1", "candidate-2"], "rank_eligible": true, "display_authorized": true }
  ],
  "candidates": [
    {
      "candidate_id": "candidate-1",
      "player": "Example Player",
      "league": "NBA",
      "market": "POINTS",
      "exact_line": "24.5",
      "direction": "MORE",
      "prediction_id": "PLACEHOLDER-PREDICTION-1",
      "score_receipt_id": "PLACEHOLDER-SCORE-1",
      "model_id": "nba-points-specialist-v17",
      "probability": 0.64,
      "rank_eligible": true,
      "display_authorized": true,
      "event_id": "PLACEHOLDER-CANONICAL-EVENT-ID"
    },
    {
      "candidate_id": "candidate-2",
      "player": "Example Teammate",
      "league": "NBA",
      "market": "REBOUNDS",
      "exact_line": "7.5",
      "direction": "LESS",
      "prediction_id": "PLACEHOLDER-PREDICTION-2",
      "score_receipt_id": "PLACEHOLDER-SCORE-2",
      "model_id": "nba-rebounds-specialist-v17",
      "probability": 0.61,
      "rank_eligible": true,
      "display_authorized": true
    }
  ]
}
```
The example values are placeholders, not real picks. Use `WOW-CANDIDATE-EXPORT-PROMPT.md` to request the exact package from WOW after governed scoring and slip construction. The importer does not generate model probabilities or receipts. It requires every candidate and slip to belong to an explicitly authorized WOW-generated slip. PropsMadness hit rates, sportsbook odds and local research statuses never replace or modify WOW's probability, calibrated lower bound, rank status or terminal status. A PM match is evidence capture, not independent proof of a model result. The extension only checks receipt/authorization fields are present; it cannot authenticate backend receipts or caller-supplied flags. WOW must re-resolve each receipt and recheck current rank/display authorization and terminal status before final publication.

The evidence handoff includes original WOW candidate identity/receipt fields and PM-observed offer, provider, period, directions, capture time and research evidence. It does not submit wagers, write to WOW, or invoke the WOW scoring API; this is a governed file handoff, not a live API integration. `can_execute=false` remains invariant.


## v3.1.0 — simplified all-sport one-click shell

User-facing design is intentionally reduced to one `SCAN ALL SPORTS` action. Intended workflow:
1. Obtain all eligible WOW V17 specialist candidates and slips with authentic score receipts and terminal display/rank authorization.
2. Use PropsMadness as an independent evidence verifier for NFL, NBA, WNBA and MLB only.
3. Retain WOW-only results for all other model-supported sports, subject to their own V17 publication gates.
4. Reconcile PM evidence without changing WOW probabilities, then present a consolidated results set.

**Important release limitation (not hidden):** this ZIP does not yet perform the automatic end-to-end scan. The installed WOW connection currently exposes backend health only, not the authenticated daily scoring operation/candidate handoff. The current DOM extraction adapters also do not have live-accepted WNBA and MLB coverage. The one-click action therefore runs a preflight and explicitly reports BLOCKED rather than inventing picks or claiming a scan succeeded. The hidden legacy research UI remains in the DOM only for regression compatibility and is not shown to the user.

Required completion before calling this production-ready:
- expose a read-only WOW daily candidate/slip handoff with score receipt IDs, model identity, calibrated probability/bounds, terminal status, rank eligibility and display authorization;
- implement and test PM adapters for WNBA and MLB;
- automate per-sport candidate routing, PM verification for the four supported leagues, and WOW-only handling for all other sports;
- live browser acceptance on current pages and exact package/receipt reconciliation.

Governance remains `can_execute=false`, `V17_TERMINAL_REDUCER`; no wagering actions.
