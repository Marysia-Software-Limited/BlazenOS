# 26 — The night workshop

After the nightly learning, Jessica can work on her own code: she takes the
change proposals of that night's review, lets local models write them with
Claude as the reviewer, tests the result, and leaves a git branch. If you allow
it, a branch that passes everything also goes live before morning.

It is **off by default** and has two switches: `enabled` (make branches) and
`apply` (install them). Start with the first one alone.

Code: `rpi5/src/blazend/domains/ai_orchestrator/adapters/rpi5/learning/workshop.py`.
Settings: `learning.yaml`, `nightly.workshop` ([07-CONFIGURATION.md](07-CONFIGURATION.md)).

## What happens in a night

1. **Tasks.** Up to `max_tasks` (3), small ones first, from two sources only: the
   proposals Claude itself wrote in the nightly review, and the scorecard's counts
   of known commands that stopped working. A proposal that is not a code change
   ("ask the owner…"), or that needs a place the night may not touch, is left out.
   Every task ends with the house rules: a failing test first, Polish and English
   together, no protected paths.
2. **Workspace.** A new git worktree of the deployed branch (`ref`) under
   `<state>/learning/workshop/<day>/tree`, with its own virtualenv in the package
   versions of your checkout's `.venv`. Your checkout is not used for work.
3. **The work.** `llm-gate code --ladder` ([its docs](../domains/llm-gate/docs/LADDER.md)):
   local models write, `make check-night` judges every round, Claude reviews what
   looks risky. The result is the branch `night/<day>`. When you need the GPU, the
   ladder gives it back; at `deadline` it stops.
   Before the ladder starts, `make check-night` runs once on the untouched tree:
   a gate that is already red ends the night as `failed` and no model is called.
   The agent may also run single test files (`cd`, `../.venv/bin/python -m pytest`).
   A ladder that ends with green checks and no change is run once more for those
   tasks, started on the deep local model (task size `large`, `tasks-deep.json`,
   `result-deep.json`), when at least half an hour is left before `deadline`.
4. **The verdict.** `make test-fast` on the branch, then the scorecard's replay of
   all known commands, run by the branch's code and compared with tonight's card.
5. **Going live**, only with `apply: true` (next section).
6. **The report.** A section "Warsztat" in `learning/reports/<day>.md` and
   `workshop` in the `.json`: tasks offered and done, checks, cost by route,
   verdict, branch. The morning summary gets one clause: changes made, a branch to
   look at, or tried and rolled back. When nothing happened she says nothing.

A busy GPU, a missing tool, a failed run or a time limit is a line in the report.
It never fails the nightly learning.

## When a branch goes live

All of these must hold; otherwise the branch waits for you and the report says why.

- The ladder finished every task and any review it wanted was given. A night that
  was cut short is still tested and reported, but never installed.
- `make test-fast` is green and the replay is not worse than tonight's card. A
  replay that could not be measured counts as "no".
- The change touches only `rpi5/src/blazend` and `configs/*.yaml`. Tests and docs
  may come with it. Rust, schemas, scripts and `configs/intents/` need you, and so
  do `configs/learning.yaml`, `configs/system.yaml` and the workshop's own code:
  she does not change her own limits. **New voice triggers live in
  `configs/intents/system.yaml`, so such a branch always waits for you.**
- The live code is exactly what `ref` holds, and is an install, not a git checkout.
- `restart_units` names at least one unit and no forbidden one.
- The units are active and `health_cmd` succeeds **before** the change.

Then: back up the live package and the defaults, copy the new ones as
`installer/install.sh` does, import every entry point in a separate process,
restart the named units one at a time (stop, 3 s, start), wait, and check units and
health again. If any step fails, the backup goes back, the same units are restarted
the same way, and the night is marked "rolled back".

On success your checkout is moved forward to the night's commit if it is on `ref`,
has no changes to tracked files and has not moved. If not, the branch stays and the
report says that the live code is ahead of the checkout. Until you merge it, later
nights only propose.

## What it never does

- Push, force, or delete a branch.
- Restart `blazend.target`, `blazend-audio-in` (whoever listens to it goes deaf),
  `blazend-env` or the learning job. After `blazend-asr` it always starts
  `blazend-nlu`, which stops with it and does not come back by itself.
- Put anything made from heard speech into a task. The local digest's own ideas,
  ids that start with `learned:` and text that repeats the digest are refused,
  because Claude reads the tasks.
- Give keys or tokens to git, make or the tests. llm-gate gets its token, and the
  Anthropic key only when `max_usd` is above 0.
- Install packages for a branch: the virtualenv is made from the deployed commit.

## Turning it on

1. Give the budget line `selfimprove` a cap in the site config. Without one
   llm-gate refuses to start:

   ```yaml
   # ~/.config/blazen/agent.yaml
   cascade:
     purposes: { selfimprove: { subscription_daily_calls: 10 } }
   worktree:
     link: [.venv]          # each task needs the workspace's tools; keep other entries
   ```

   For API dollars as well, set `budget.daily_caps.selfimprove` in `llm.yaml` and
   `max_usd` below.
2. Turn on the stage:

   ```yaml
   # ~/.config/blazen/learning.yaml
   nightly:
     workshop:
       enabled: true
       repo: ~/dev/blazen_os
       slot: gpu-3090
   ```
3. See what it would do, then run it once by hand:

   ```bash
   L="python -m blazend.domains.ai_orchestrator.adapters.rpi5.learning"
   $L --workshop-dry-run [--day 2026-12-23]    # print the tasks, run nothing
   $L --workshop [--day 2026-12-23]            # only this stage, with your settings
   ```

   Run them with the environment of `blazend-self-improve.service`. By day the
   deadline is the next 05:30, and the ladder's own limit (4 h) ends it first.
4. After some good branches, set `apply: true` and
   `restart_units: [blazend-brain]`.

`scripts/llm-gate-health` also fails on a *warning*. If your system usually has
one, nothing will ever be installed; choose another `health_cmd` then.

Preparing the workspace needs the network (`make venv`), and the first full test
builds the Rust code; later nights reuse `<state>/learning/workshop/cargo-target`.
The deadline, the final checks and `gate_timeout_s` together should end before the
service's limit of five hours (07:00).

## Rolling back

```bash
$L --workshop-rollback 2026-12-23
```

This restores the package and the defaults from before that night and restarts the
same units. It refuses when the live code has changed since (a later deploy or
night); `--force` restores anyway. Your checkout is not changed: if it had moved
forward, `git revert` the night's commits, or the next deploy brings them back.
Backups are deleted with their workspace after `keep_days` (7); branches stay until
you delete them.
