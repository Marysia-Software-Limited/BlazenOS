# 27 — Continuous improvement by a local coding agent (Hermes)

Owner decision 2026-12-28. Besides the night workshop
([`26-NIGHT-WORKSHOP.md`](26-NIGHT-WORKSHOP.md)), a local coding agent
(Hermes Agent, run by the llm-gate project against the local gateway and local
coding models only — no cloud calls) works through a backlog of tasks kept in
this repository and offers each finished task as a branch.

## The flow

1. **Backlog** — [`hermes/backlog/`](../hermes/backlog/), one Markdown file per
   task, numbered. A task says what to build, where, how it is checked and what
   is out of scope. Tasks are written by the maintainers; the agent never edits
   or deletes a task file. It reports the result in its branch's commit message.
2. **Worktree** — the agent works in a detached git worktree of `main` outside
   the owner's checkout, with its own virtualenv and Cargo target directory. It
   never checks out, moves or commits on `main`. It does not run while the
   nightly learning job runs (02:00–05:30) or while GameMode is active.
3. **Branch** — `hermes/<day>-<n>`, one task per branch.
4. **Checks** — `make check-night` after each round; the whole `make test-fast`
   must be green before a branch is offered. One gate at a time on the machine.
5. **Push** — only a branch whose `make test-fast` is green is pushed
   (branches only; never `main`, never force, never tags).
6. **Going live** — the agent installs and restarts nothing. A green branch
   whose changes are Python and configuration only may be installed
   automatically by the same guarded mechanism as the night workshop (back-up,
   install, restart of brain and orchestrator, health check, automatic
   roll-back). Anything else (Rust, units, new services, new dependencies)
   waits for a maintainer.

## Rules for the agent

[`AGENTS.md`](../AGENTS.md) applies in full. Above all:

- First add a test that fails without the change, then make it pass. Existing
  tests and scenarios are never changed or removed; they may gain cases.
- Polish and English stay in parity: every trigger, phrase, scenario and
  example exists in both `pl` and `en`, Polish first.
- Every new intent has PL and EN scenarios in `rpi5/tests/scenarios/`; every
  new YAML key has a default in `configs/` and an entry in
  [`07-CONFIGURATION.md`](07-CONFIGURATION.md).
- The paths in [`.llm-gate/protected.yaml`](../.llm-gate/protected.yaml) are
  never changed. A task that cannot be done without them stops and says so.
- No secrets, tokens, chat ids, phone numbers, names of real people, heard
  speech or message text in code, tests, logs at INFO level, or commits. Tests
  use made-up values.
- Smallest change that does the task. No refactoring of unrelated code.
- No `systemctl`, no audio devices, no `adb`, no network beyond the local
  gateway. Tests never talk to a real external service: they use fakes.

## What the agent must not read

The site configuration and secrets, the deployed copy and its learning data,
runtime spools, the journals of the voice units, wake samples, backups, the
owner's documents and every other project. Its sandbox makes them unreadable;
everything it needs is in its worktree.
