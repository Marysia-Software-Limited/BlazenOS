# T12 — dev_skel, second iteration: generate from what the models learned

Read `00-CONTEXT.md` first, including its "Iteration 2" section. Needs T03
(local coding models behind the gateway) and T05 (the project knowledge
base); gets better with T08 (the tuned model) but must not wait for it.
Use plan mode: show the owner the plan before changing how generation works.

## Why

`dev_skel` (rachel, `~/dev`; git data under `~/dev/__git`, check how it is
wired before running git commands) is the owner's project generator: 21
skeletons under `_skels/` (FastAPI, Django, Flask, Actix, Axum, Go, Spring,
Next.js, React, Flutter, their DDD variants, a wrapper), about 1,500
template files, and a CLI in `_bin/`. Today a new project is made by
**copying** a skeleton (`gen` + `merge`, rsync) and then letting a local
model overlay changes in five phases (`skel-gen-ai`, backed by
`_bin/skel_rag/`: FAISS retrieval, DSPy programs, a bounded test-and-fix
loop, `qwen3-coder:30b` through Ollama). Every generated service also ships
an `./ai` agent with `propose / apply / verify / history / undo / upgrade`,
and `./backport` pushes service edits back into the skeleton.

The owner's direction for the second iteration, in his words: "Instead of
copy the skels, learn on my code and templates." The skeletons stop being
files to copy and become **what the models know**: retrieval over the
templates and his real projects, a local model tuned on both, and the
skeleton test matrix as the proof that what was generated works.

## What to find out first (report before building)

Read `_docs/LLM-MAINTENANCE.md`, `_docs/SKELETON-DESIGN-GUIDE.md`,
`_docs/MODELS.md`, `_docs/RAG-IMPROVEMENT-PLAN.md`, `ROADMAP.md`, `TODO.md`,
and `_bin/skel_rag/` (`agent.py`, `corpus.py`, `trainset.py`, `optimize.py`,
`programs/`). Then answer, with evidence:

- What does copying give that generation must not lose? (Determinism, a
  known-good starting point, the shared contracts under `_skels/_common`,
  versioned upgrades through `VERSION` + `CHANGELOG` + `./ai upgrade`.)
- Where does the current AI overlay fail today? Run two or three of the
  existing smokes (`skel-test-react-fastapi`, a `-ddd` one, a pizza
  playbook) on the current stack and record pass rate, time and where the
  fix loop gave up. These numbers are the baseline for everything below.
- What do `trainset.py` and `optimize.py` already collect? There may be a
  training-set builder here that T07 should reuse instead of rewriting.

## What to build

A generation mode beside the existing ones (`skel-gen-static` stays as the
AI-free fallback; do not remove or change it):

1. **Model access through the proxy, with a standalone fallback.** dev_skel
   talks to Ollama directly today. Let it use paul's gateway models
   (`paul-code`, later `paul-code-tuned`) when reachable, and rachel's own
   local model when not: rachel must keep working alone. One config place
   (`_bin/skel_rag/config.py` is the single source of truth for models).
2. **Templates and projects as knowledge.** Index the skeletons (with their
   `AGENTS.md`, design guide and per-skeleton docs) and the owner's real
   projects built from them (`family_todo`, `django_orm_bridge`,
   `cityexplorer` as far as decision D3 allows) so generation retrieves
   "how he actually builds this" and not only the pristine template. Decide
   with numbers whether dev_skel's own FAISS index or the gateway's
   knowledge base (`/v1/rag/search`, filters from T05) serves this better;
   avoid running two indexes of the same files.
3. **Generate, do not copy, where it is safe.** Start with one skeleton
   pair (`python-fastapi-skel` + `ts-react-skel`). The model writes the
   service from a spec plus retrieved templates; shared contract files
   (OpenAPI, the wrapper scripts, compose and Helm templates under
   `_common`) are still taken verbatim, since a contract that is
   paraphrased is a contract that is broken. Report which files ended up
   "verbatim" and which "generated", and why.
4. **The cascade** from T11 applies: the local model generates, the
   skeleton's own `test` script and the e2e smokes judge, and only failures
   the local fix loop cannot close go up to a stronger model. Count how
   often each level was needed.
5. **Feedback as training data.** `./ai history`, `undo`, `./backport`
   records and the test-fix loop traces say which generated changes were
   kept, corrected or thrown away. Export them in the format T07 consumes
   (owner's decision D5, answered: use all logs and history).
6. **Easy skills.** The owner wants the local models to handle "easy
   skills". Propose which repeated dev_skel chores can become small,
   testable skills run by the local tier (add an entity end to end, add an
   endpoint with its test, wire a new service into the wrapper, bump and
   backport), each with a check that proves it worked.

## Verify

The existing matrix is the judge: for the chosen skeleton pair, the same
smokes as in the baseline, three runs each, old mode against new mode: pass
rate, time, escalations, and a diff review of one generated project against
the copied one (what is better, what is worse). The static path and every
skeleton you did not touch must still pass their own `test`.

## Limits

rachel is the owner's laptop and holds the only copy of this project's
working tree: work in a separate checkout or worktree, do not commit or
push, generated projects go under `_test_projects/` as the project's own
rules require. Follow `~/dev/AGENTS.md` and `_docs/JUNIE-RULES.md`.

## Done when

The investigation report, the baseline numbers and the old-against-new
comparison for one skeleton pair exist, with a recommendation: extend to
the other skeletons, or keep copying for the parts where it won.
