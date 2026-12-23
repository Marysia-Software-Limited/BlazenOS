# T06 — Evaluation harness: can a model do the owner's work?

Read `00-CONTEXT.md` first. Needs T01 (models to test) and T02 (to know
which repos are his). Build this **before** any fine-tuning: it is the gate
every later change passes through.

## Why

"Fine-tune on all my projects" only makes sense if the tuned model is
measurably better at the owner's real work than the stock model with RAG.
Without a fixed test, a tuned model that merely sounds more like him, or one
that memorised the test, would look like progress. The same harness later
decides whether a nightly retrain is promoted or thrown away (T09).

## What to build

A harness that runs a set of tasks against any model served by the gateway
(by model name), scores them automatically, and writes one comparable
result file per run.

**Tasks come from the owner's own repos, held out by time and by repo:**

- Choose held-out material first and record it in a lock file that T07 must
  respect: a few whole repos never used for training, plus, for the rest,
  everything after a cut-off date. A model must never be tested on code it
  was trained on; this is the most important property of the harness.
- **Commit reproduction**: take real commits by the owner that changed code
  and tests together, where the tests fail before and pass after. The task:
  repo at the parent commit plus the commit message as the instruction; the
  model's change passes if the commit's tests pass. Run in a sandbox with no
  network (bubblewrap or a container), per-task time limit, repo copies under
  `_test_projects/`. Expect many commits to be unusable (tests need
  services, builds too slow); report how many candidates survived per
  language and why the rest dropped.
- **Function completion**: mask the body of a held-out function that has
  tests or clear callers; score by tests where they exist, otherwise by
  compile/lint plus similarity to the original, and label the weaker metric
  as weaker.
- **Project questions** (for RAG): questions with answers verifiable from
  the repo (where is X configured, which function calls Y), scored by exact
  facts, written locally.
- **Style**: does generated code follow the conventions of the target repo
  (formatter and linter clean under that repo's own config).

Aim for a set that a full run finishes in under an hour on the fast tier,
with a 10-minute smoke subset. Fix seeds and sampling; run each
configuration three times and report the spread, since single runs of a
sampling model differ.

**Agent loop**: commit reproduction needs the model to read files and edit.
Use one fixed, simple harness loop (file view, search, edit, run tests) with
a step limit, identical for every model, so results compare models and not
agents. Do not use a different agent product per model.

## First results to deliver

Baselines, all on the same task set: `paul-code-fast` (Qwen4 4-bit),
`paul-code` (Qwen4 8-bit on rachel), each with and without the
`search_knowledge` tool; and, if the owner agrees to the cost (decision D2),
a small Claude run as a ceiling reference through the spend ledger, on
tasks from shareable repos only. Client code never goes to a cloud model.

## Where it lives

Tooling that runs on paul only, in the repo next to the nightly learning
code (follow the existing layout; propose the exact location in your plan),
with its data under `~/.local/share/blazen/eval/`. Results as JSON plus a
short generated markdown summary. A `make` target for the smoke run.

## Done when

The harness runs unattended, the lock file exists, baselines are reported
with their spread, and the report states plainly what the set can and cannot
tell (size per language, which metrics are test-based and which are weaker
proxies). If too few test-backed commits exist to measure anything, say so
and propose what would.
