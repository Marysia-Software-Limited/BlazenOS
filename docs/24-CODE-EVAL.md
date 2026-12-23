# 24 — Code eval harness on paul (private companion)

Agent task T06 (2026-12-23). The gate every later change to the coding models
passes through: fine-tuning (T08), nightly retrains (T09), the cascade (T11).

**The code is public** and lives in llm-gate: package `llm_gate.eval`, command
`llm-gate-eval` (`python -m llm_gate.eval`), generic documentation in
[`domains/llm-gate/docs/EVAL.md`](../domains/llm-gate/docs/EVAL.md) (the
held-out lock, task kinds, the fixed loop, the sandbox, result files,
`agent.yaml eval`). It was written in blazen_os and moved to llm-gate the same
day before it was ever committed here; blazen_os keeps no copy of the code or
its tests. This page holds only what is specific to the owner and paul.

> **Until the llm-gate `eval` branch is merged** and the `domains/llm-gate`
> submodule moves to that commit, `llm_gate.eval` is not installed in
> blazen's `.venv` and `make eval-smoke` fails with "No module named
> llm_gate.eval". The target calls `python -m llm_gate.eval`, so the editable
> install picks the module up without reinstalling.

## Where the data is

Everything stays where the first runs put it, read by llm-gate through the
legacy state rule (state = the parent of `BLAZEN_DATA_DIR`, so
`BLAZEN_DATA_DIR=~/.local/share/blazen/data` gives `<state>/eval` =
`~/.local/share/blazen/eval/`):

| file | what |
|---|---|
| `heldout.lock.json` | the lock (below) |
| `repos.json` | the repositories to mine: manifest id, short name, git source, test interpreter, read-only paths, `PYTHONPATH`, `extra.rag_indexed` |
| `tasks/v1.json` | task set v1 (merged from `tasks/part-*.json`, one per repo) |
| `runs/<run>.json`, `.md` | one file per run |
| `reports/2026-12-23-baseline-smoke.md` | the first baseline (below) |

The manifest is T02's `~/.local/share/blazen/corpus/manifest.jsonl` (the
default `<state>/corpus/manifest.jsonl`). Scratch (repo mirrors, task copies):
`BLAZEN_EVAL_WORK`, `_test_projects/eval/` in this repo when run through
`make eval-smoke`.

## The lock (`b5a8cd58a7dc`, 2026-12-23)

Cut-off **2026-12-15T00:00+01:00**: for every other repo, and every copy of
it, nothing committed after it may be trained on. Chosen so blazen_os
December 20–23 work and great_archer_scripts December 15–23 are eval material,
while opencpn-sync (all before December 7) stays trainable.

Whole repositories held out (with every copy the T02 manifest links to them):

| repo | why | copies |
|---|---|---|
| `rachel-dev:swarm_digital_twin` | the largest test-backed Python+Rust project outside blazen_os | — |
| `rachel-dev:beret_utils` | small Python utility library with tests, long history (older style) | 6 |
| `rachel-archive:flet/flet-django` | Flet+Django UI framework code, a domain not covered elsewhere | 1 |

T07 must call `HeldOutLock.allows_training(repo_id, commit_time)` for every
commit and file it takes. Client and employer code (D3) can never become eval
material: `build_lock` refuses anything that is not `class: own` with high or
medium confidence.

## Task set v1 (sha `1051fd51f01083fc`, 162 tasks, 22 smoke)

| repo | commit (tests) | function (tests) | function (similarity) | question |
|---|---|---|---|---|
| blazen_os | 11 | 19 | 6 | 30 |
| swarm_digital_twin | 15 | 16 | 9 | — |
| beret_utils | 6 | 5 | 20 | — |
| flet-django | — | — | 25 | — |
| great_archer_scripts | — | — | — | — |

Questions come only from blazen_os, the one mined repo the RAG on paul
indexes. Smoke subset: 6 commit, 6 function (tests), 2 function (similarity),
8 question tasks.

## Site values

| | value |
|---|---|
| models a run may measure | `paul-code`, `paul-code-fast` (llm-gate's defaults are `gate-code`, `gate-code-fast`; set `LLM_GATE_EVAL_MODELS` or `eval.models`) |
| pause on GameMode | `paul-code-fast` — the 3090 yields to games: runs do not start, and stop between tasks, while GameMode is active |
| gate | `http://127.0.0.1:18100/v1`, token `BLAZEN_GATEWAY_TOKEN` from `~/.config/blazen/secrets.env` |

## Running it here

```bash
set -a; . ~/.config/blazen/secrets.env; set +a          # BLAZEN_GATEWAY_TOKEN
make eval-smoke                                          # paul-code-fast, smoke subset, one repeat
make eval-smoke EVAL_MODEL=paul-code EVAL_ARGS=--rag     # the deep tier with search_knowledge
```

By hand (the same environment the target sets):

```bash
export BLAZEN_DATA_DIR=~/.local/share/blazen/data BLAZEN_EVAL_WORK=$PWD/_test_projects/eval
export LLM_GATE_EVAL_MODELS=paul-code,paul-code-fast LLM_GATE_EVAL_PAUSE_ON_GAMEMODE=paul-code-fast
.venv/bin/llm-gate-eval run --taskset v1 --model paul-code-fast [--rag] --repeats 3 --subset full
.venv/bin/llm-gate-eval report ~/.local/share/blazen/eval/runs/*.json \
    --out ~/.local/share/blazen/eval/reports/<date>-<what>.md
.venv/bin/llm-gate-eval estimate-cloud ~/.local/share/blazen/eval/runs/<run>.json
```

## Baseline (2026-12-23, smoke subset, lock `b5a8cd58a7dc`, task set v1)

Pass rate, mean over repeats [min–max]; n = tasks per run. `commit/tests`,
`function/tests` are test-based; `function/similarity` is a weaker proxy
(compiles in place and ≥ 0.6 token similarity to the original);
`question/facts` are exact facts.

| group | paul-code-fast | paul-code-fast+rag | paul-code | paul-code+rag |
|---|---|---|---|---|
| all | 0.24 [0.23–0.27] (n=22, runs=3) | 0.53 [0.50–0.55] (n=22, runs=3) | 0.27 (n=22) | 0.55 (n=22) |
| commit/tests | 0.22 [0.17–0.33] (n=6, runs=3) | 0.17 [0.17–0.17] (n=6, runs=3) | 0.17 (n=6) | 0.17 (n=6) |
| function/similarity | 0.50 [0.50–0.50] (n=2, runs=3) | 0.50 [0.50–0.50] (n=2, runs=3) | 0.50 (n=2) | 0.50 (n=2) |
| function/tests | 0.50 [0.33–0.67] (n=6, runs=3) | 0.61 [0.50–0.67] (n=6, runs=3) | 0.67 (n=6) | 0.67 (n=6) |
| lang/python | 0.24 [0.23–0.27] (n=22, runs=3) | 0.53 [0.50–0.55] (n=22, runs=3) | 0.27 (n=22) | 0.55 (n=22) |
| question/facts | 0.00 [0.00–0.00] (n=8, runs=3) | 0.75 [0.75–0.75] (n=8, runs=3) | 0.00 (n=8) | 0.75 (n=8) |

| arm | repeats | wall s per run | style ok | completion tokens/run |
|---|---|---|---|---|
| paul-code-fast | 3 | 1183 | 0.90 | 39849 |
| paul-code-fast+rag | 3 | 1203 | 0.91 | 44562 |
| paul-code | 1 | 3068 | 0.92 | 58647 |
| paul-code+rag | 1 | 3291 | 0.92 | 48201 |

(`reports/2026-12-23-baseline-smoke.md`; `llm-gate-eval report` over the same
eight run files reproduces it byte for byte.) In short: the gain of `+rag` is
almost all in questions (0.00 → 0.75); commit tasks are hard for both tiers; the test-based sets
are small, so differences of one task are within noise.

## Open (owner decisions)

- **Held-out repositories and cut-off.** The first lock was chosen by the
  agent; confirm or change it before T07 builds a dataset (changing it later
  invalidates comparisons with the runs above).
- **Full-set runtime.** Only the smoke subset (22 tasks, ~20 min per run on
  paul-code-fast, ~50 min on paul-code) has been run; the full set is 162
  tasks, i.e. several hours per arm and repeat. Decide when (night, 3090 idle)
  and how many repeats.
- **A cloud reference run (D2).** The harness runs local models only. A Claude
  ceiling needs the owner's yes to D2, a gateway route that books every call
  in the spend ledger, and tasks from shareable repos only (never client
  code). `estimate-cloud` prices one run from the local token counts (about
  $15 per smoke run on Opus 5.5 without caching — an upper bound).
