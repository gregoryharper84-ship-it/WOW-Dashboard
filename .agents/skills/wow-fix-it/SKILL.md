---
name: wow-fix-it
description: Use when a Codex task in this repo names a bug, failing test, error message, log line or GitHub issue to repair, or when you are about to end a turn with only a diagnosis or a question such as "Want me to proceed?"
---

# WOW fix it

Take one bug from reproduction to a pull request with a tested fix, in one run.

**Diagnosis without a fix attempt is a failed task.** Every step here is already approved in `AGENTS.md`. `can_execute=false` always.

## Steps

First do the `Before you edit` list in `AGENTS.md`.

1. **Reproduce.** Run the failing command, or write a test that shows the wrong behavior. Watch it fail, and keep the exact error.
2. **Find the cause.** Trace from the error to the first line that does the wrong thing. State it in one sentence with the file and function.
3. **Fix.** Make the smallest change that removes the cause. Leave unrelated code alone.
4. **Test.** Run the new test, then the touched test file, then the neighboring tests.
5. **Retry by type of failure.** Use the table below. You have three attempts at the fix.
6. **Open the PR.** Commit, push your branch, and open the pull request with the receipt below. Do not merge.

| Failure | What to do |
|---|---|
| Network or service error, such as a timeout or a 5xx | Run the same command once more. If it fails again, report `CI_ENVIRONMENT_GAP`. |
| The same failure every time | Don't rerun it unchanged. Read it and change something first. |
| The fix is wrong | Go back to step 2 and correct the cause. Each new attempt needs new evidence and a different change. |

Never delete, skip or loosen a test to get a pass. If a test itself is wrong, explain why in the PR and correct what it asserts.

## When you can't finish

| Situation | What to do |
|---|---|
| It doesn't reproduce | Report `NOT_REPRODUCIBLE` with the commands you ran and their output. |
| Three attempts failed | Push the best attempt as a draft PR. Name the test that still fails and what you learned. |
| The fix needs a secret, a deploy or a database write | Finish the code and tests, open the PR, and name the one action left for the owner. |
| You can't push or open the PR | Keep the commit. Report the exact error and what refused it. Don't try another route around a refusal. |
| The fix would change a probability | Stop editing the model. Open a draft PR with the evidence and mark it Class C. |
| You found a second bug | Finish this one. List the other in the receipt. |

## Thoughts that mean keep going

| Thought | Do this |
|---|---|
| "I'll report the cause and wait." | Write the fix. The report goes in the PR. |
| "Should I proceed?" | Yes. Take the next step. |
| "I'll suggest a patch in my reply." | Commit it to the branch. |
| "The tests probably pass." | Run them and paste the result. |

## Receipt

Put this in the PR description and in your final message. Fill in every line.

```text
Incident: #<issue>
Status: PR_CREATED | DUPLICATE | NOT_REPRODUCIBLE | BLOCKED_WITH_EXACT_REASON
Started from: <branch and commit SHA>
Class: A | B | C
Cause: <one sentence, with file and function>
Fix attempted: <what changed, or the attempts and why each failed>
Tests: <commands and results, failing before and passing after>
Writer check: <none found | the PR or writer you found>
Left for the owner: <one action, or "review and merge">
```

`FIXED_AND_VERIFIED` is not yours to use. It needs a merge and a check of the live service.
