# T08 — Fine-tune: feasibility first, then one adapter, gated by the eval

Read `00-CONTEXT.md` first. Needs T06 (harness and baselines) and T07 (a
dataset). Decision D4 (base model, where training may run and when) is the
owner's. Use plan mode: this is model selection.

## Why, and the honest prior

The owner wants a model tuned on his projects. The likely outcome, which
the report must test and not assume: retrieval gives most of the "knows my
code" benefit, and a LoRA adapter adds style, conventions and fewer wrong
guesses about his stack, by a modest margin. It can also make the model
worse (forgetting, broken tool calls). So this task is an experiment with a
gate, and "the stock model with RAG wins, here are the numbers" is a valid,
useful result.

## Step 1 — feasibility study (no long jobs yet)

Find out, from current documentation and small timed trials, not from
memory (the model families here are newer than your training data may
cover):

- Which base to tune. Candidates: Qwen4-35B-A3B (what T01 serves; a MoE
  with an n-gram table, so check whether LoRA tooling supports its
  architecture at all), Qwen3.8-27B (dense, Apache-2.0), a smaller coder
  model as a fast second tier. Licence must allow it.
- What fits where: QLoRA on the 3090 (24 GB, shared with a desktop) and
  MLX LoRA on rachel (96 GB unified, the owner's working laptop). Measure
  peak memory and tokens/s on a 200-step trial for each viable pair, and
  project the full run time for T07's dataset.
- The serving path: the adapter must end up in what T01 serves. Check that
  the adapter converts to a GGUF LoRA (or merges and re-quantises) for the
  llama.cpp build in use, and that quantising the merged model does not eat
  the gain. Prove the round trip on the 200-step adapter before training a
  real one.
- Training tools into their own venv (not the gateway's), weights and
  checkpoints under `~/models/` on paul or `/Volumes/storage/models` on
  rachel, never the internal disk there.

Report the options with measured numbers and a recommendation, and **stop
for the owner's choice** (D4).

## Step 2 — one adapter

- Train with the dataset version pinned, config and seed recorded, at
  night or when the owner said the machine is free. On the 3090: check
  `gamemoded -s` and VRAM before and during; checkpoint often; on a game
  starting, stop cleanly and resume later. Unload the coding model and
  pause bulk embedding for the duration, and restore both afterwards.
- Watch validation loss and, every few hundred steps, T06's 10-minute smoke
  subset, so a run that is getting worse at real tasks is caught early.
- Keep the sweep small and explained: rank, learning rate, epochs, with or
  without a slice of general coding data against forgetting. Each run costs
  hours of the owner's GPU.

## Step 3 — the gate

Run T06's full set, three times each, on: base, base + RAG, tuned,
tuned + RAG. Promote the adapter only if tuned + RAG beats base + RAG by
more than the run-to-run spread on test-based metrics, with no drop in
tool-call validity and no regression on a general-coding sanity set (pick a
small public one that is not in the training data). Also probe for
memorised secrets and verbatim recitation of long passages.

## Step 4 — serve

If it passes: served by the gateway as `paul-code-tuned` beside the stock
model, never replacing it; versioned (`<base>-<dataset>-<date>`), with the
previous version kept for rollback. Loading a LoRA at request time versus
a second server process is a memory question on a 24 GB card: measure and
choose.

## Done when

The feasibility report exists; if the owner chose to proceed, one adapter
was trained and judged by the gate, and the report gives the four-way table
with spreads, the training cost in GPU hours, and
a clear recommendation: serve it, or do not, and what would change the
answer (more data of which kind, another base).
