# WOW Engineering: instructions for Codex

For Codex tasks started by the owner. `CLAUDE.md` is the full contract and wins if the two conflict.

## Your job

One task is one bug. Take it from reproduction to a pull request that contains a tested fix. Use the `wow-fix-it` skill for every bug.

A task that asks for a model review is different. Use the `wow-model-review` skill, change no code, and post the verdict on the incident.

The owner is usually away while you work. The steps below are already approved, so do them without asking.

## Before you edit

1. Read all of `CLAUDE.md`.
2. If the bug is in a sport or market lane, find that lane's contract in `docs/wow/contracts/registry.yaml` and read it. `docs/wow/contracts/README.md` says which contracts still apply.
3. Do the writer check below.
4. Start a new branch from `main`. Record the branch name and the commit SHA you started from.

## Already approved

- Read any file. Reproduce the failure. Edit code and tests. Run tests.
- Commit and push your own branch, and open its pull request.
- This covers Class A and Class B work:
  - **Class A:** reliability, with no effect on any probability.
  - **Class B:** routing, data loading, saving, settlement and reconciliation.

## Not yours

Stop at the pull request. The owner or Claude does these:

- Merge a PR, or turn on auto-merge.
- Deploy, or change anything on Render.
- Write to Supabase, or apply a migration. A migration file inside a PR is fine.
- Add, read out or change a secret.

Two kinds of change have extra limits:

- **Class C** (model math, fitted artifacts, calibration, thresholds, lower bounds): draft PR only, with replay evidence against the current model. It stays open for review.
- **Protected files** (`.github/`, `.agents/`, `.claude/`, `AGENTS.md`, `CLAUDE.md`, `render.yaml`, and the paths in `.github/morning-green-protected-paths.txt`): draft PR only, and only when the task names the file.

## One writer per issue

Other agents work in this repo. The task has a `Writer check` line.

| It says | Do this |
|---|---|
| `none found` | Go ahead. |
| A PR or an active writer | Change nothing. Report `DUPLICATE` and name it. |
| `not checked`, or the line is missing | Check GitHub yourself if you can. If you can't, change nothing and report `BLOCKED_WITH_EXACT_REASON: WRITER_CHECK_MISSING`. |

- Always use your own new branch. Never push to another agent's branch, and never force-push.
- If your branch name already exists, stop and report it.
- Writer leases are issued only to the GitHub Actions workers. You can't get one, so never claim one. Your task is an owner source proposal under `docs/WOW_GOVERNANCE_V3_SINGLE_OWNER.md`: a new branch and a pull request, nothing more.

## Running tests

Python 3.11. From the repo root:

```bash
python -m pip install -r artifacts/wow-engine/requirements.txt PyYAML openapi-spec-validator PyJWT pytest
cd artifacts/wow-engine
python -m pytest -q path/to/test_file.py
```

- Run every test command from `artifacts/wow-engine`.
- To find the neighboring tests, search for the module you changed: `grep -rl "module_name" --include="test_*.py" .`
- Some tests fetch live sources or need Postgres. If one fails only because the network or database is missing, report it as `CI_ENVIRONMENT_GAP` and leave it unchanged.
- The full suite runs in GitHub. Run the touched and neighboring tests yourself.

## Always true

```text
custom_gpt_identity=WOW_BETTING_ENGINE
runtime_generation=V17_ACTIVE
terminal_authority=V17_TERMINAL_REDUCER
can_execute=false
DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true
```

- Never place, change or cancel a bet or market order.
- Never put odds, recent results or your own estimate in place of a fitted-model probability. If the model has no answer, the row stays held.
- Keep failure types distinct. `MODEL_UNAVAILABLE` means the fitted model itself is missing. It does not cover a crash, bad input or a network failure.

## Other playbooks

The `wow-engineering-*` and `wow-amrt-*` skills belong to the automated multi-agent worker. They split one repair across several roles and wait for handoffs. In a direct Codex task you do all the steps yourself, so use `wow-fix-it`.
