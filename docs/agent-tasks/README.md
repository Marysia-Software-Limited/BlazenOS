# Agent tasks — own LLM proxy with RAG and a model tuned on the owner's projects

Prepared 2026-12-23 (inspection by Fable 5.2) for agents running on
Opus 5.6. Each `T*.md` file is a complete prompt for one agent session.
`00-CONTEXT.md` holds the facts and rules every task shares.

## Target

```
 clients: JetBrains, Claude Code, other agents, Jessica, scripts
                         │  OpenAI / Anthropic / Ollama / MCP
                         ▼
        ┌──────────────── paul gateway :18100 ────────────────┐
        │ auth + allowed networks · routing with failover     │
        │ RAG (hybrid search, privacy classes) · spend ledger │
        └──┬──────────────┬───────────────┬───────────────────┘
           ▼              ▼               ▼
   rachel: deep tier   paul 3090:      cloud: Claude, ChatGPT
   Qwen4 8-bit         fast tier +     (shareable context only,
   (Thunderbolt)       tuned adapter    within the budget)

 nightly: index new code → refresh dataset → retrain → eval gate → report
```

## Tasks and order

| Task | What | Needs | Owner decisions |
|---|---|---|---|
| [T01](T01-coding-tier-qwen4.md) | Finish the local coding tier (Qwen4 on both machines) | — | — |
| [T02](T02-archive-inventory.md) | Inventory and classify every project (read-only) | — | — |
| [T03](T03-gateway-coding-models.md) | Gateway: tools, streaming, failover, RAG for coding models | T01 | D1 |
| [T04](T04-gateway-anthropic-endpoint.md) | Gateway: Anthropic endpoint; retire LiteLLM and claude-proxy | T03 | D1, D2 |
| [T05](T05-rag-projects-and-archive.md) | RAG over all projects, code-aware retrieval | T02 | D3, D6 |
| [T06](T06-eval-harness.md) | Evaluation harness and baselines | T01, T02 | D2 |
| [T07](T07-training-dataset.md) | Training dataset from the owner's projects | T02, T06 | D3, D5 |
| [T08](T08-fine-tune.md) | Fine-tune: feasibility, one adapter, gate | T06, T07 | D4 |
| [T09](T09-continuous-loop.md) | The continuous loop | T05–T08 | D5, D7 |
| [T10](T10-operations-and-docs.md) | Operations, security review, docs | T04, then T09 | — |
| [T11](T11-cascade-orchestration.md) | The cascade: local agents, Opus above, Fable on top | T01, T03 (T06 to measure) | D3, D8, D9, D10 |
| [T12](T12-dev-skel-second-iteration.md) | dev_skel second iteration: generate from learned code and templates | T03, T05 | D3 |

T01 and T02 can start now, in parallel (T02 is read-only). T03 and T05 can
run in parallel after them, but both edit the repo: give each its own git
worktree, or run them one after the other. T06 can start as soon as T01 and
T02 are done.

## Decisions only the owner can make

Recommended answers first. A task that needs an unanswered decision builds
up to that point and stops.

- **D1 — One proxy.** Make the blazen gateway the only front door and
  retire LiteLLM and the third-party `claude-proxy`. *Recommended: yes.* The
  gateway already has auth, network rules, RAG and the budget; the other two
  have none.
- **D2 — Cloud models for coding.** May `paul-code` fall back to Claude when
  no local model answers, and may the eval use Claude as a reference?
  *Recommended: no automatic fallback for agent sessions (cost is
  unpredictable); a small capped eval run on shareable repos only.*
- **D3 — Client and employer code** (`cityexplorer*`, `accuris`,
  `f1r3fly*`, `arteunite`, others T02 finds). Index it for local models
  only? Train on it? *Recommended: index as private; do not train until you
  have checked what your contracts allow, since a model trained on it carries
  that code wherever the model goes.* **Commit part ANSWERED 2026-12-23:** the
  owner's commit messages are indexed as passages, shareable like the rest of
  the `dev` source (which includes `cityexplorer`). Training stays open.
- **D4 — Fine-tune base and machine.** Which base model, and whether
  training may use the 3090 at night, rachel, or both. *Decide after T08's
  feasibility numbers.*
- **D5 — Keeping what passes through the proxy. ANSWERED 2026-12-23: yes.**
  "Use all logs and history to fine tune my local agents." Content is kept
  on paul only, redacted, with an opt-out header and a retention limit.
- **D6 — Deploy the `heard` index fix** (transcripts over 512 KB are skipped
  today, so nothing Jessica heard is searchable). *Recommended: yes; the
  source stays private.* **ANSWERED 2026-12-23: yes** ("turn on both", with the
  commit passages of D3) — heard transcripts are indexed on paul, private,
  local models only.
- **D7 — Retrain cadence and auto-promotion.** *Recommended: weekly at
  night, promoted automatically only through the eval gate, previous version
  kept, daily report.*

- **D8 — Coding models on paul's 780M.** The iGPU can address about 49 GB
  of shared memory, so it can hold models the 3090 cannot, slowly. It is
  also Jessica's card. *Recommended: no for interactive work (rachel is the
  big-memory tier); at most a batch role at night, after T11 has measured
  what Jessica loses.*
- **D9 — Claude's own answers as training targets.** Your logs contain
  what Claude wrote as well as what you wrote. Anthropic's terms restrict
  using its models' output to train competing models; whether a private
  model for your own use falls under that is for you to check. *Until you
  decide: train on your instructions, your corrections and the code that
  survived in git; use assistant text as context only.*
- **D10 — API key as automatic backup for Claude Code.** *Recommended: opt
  in per run, not always on, so a plan limit never turns into silent API
  spend.*

## Subscription and API key (checked against the docs, 2026-12-23)

- **Claude Code may run on your subscription**, including scripted runs
  (`claude -p`); those draw from the plan's limits. So the Fable and Opus
  levels of the cascade can run on the plan when Claude Code is the
  conductor (T11, way A).
- **Your own proxy may not use the subscription login.** Anthropic's policy
  reserves it for Claude Code and its own apps, and tells developers of
  anything else to use an API key. The gateway keeps using the API key.
- **No automatic fallback.** If `ANTHROPIC_API_KEY` is set in Claude Code's
  environment, the key wins over the subscription. Keep it unset there and
  switch on purpose (T11 builds a wrapper).
- **Plans with API credits.** Max, Ultra and Team include monthly API
  credits that are claimed on claude.ai (Settings, Billing) and spent with
  an API key from the linked Console organisation; Pro does not. If your
  plan is one of those, the credits can fund the gateway's key.
- **Claude Code cannot use a local model as a subagent**, and its docs do
  not support routing it to non-Claude models through a gateway. Local
  agents are reached through an MCP tool or a command (T11). The Anthropic
  endpoint of T04 keeps working for running Claude Code *entirely* on local
  models, as `claude-proxy` did, but that is outside what the docs support.

Sources: code.claude.com/docs/en/authentication, /legal-and-compliance,
/headless, /sub-agents, /llm-gateway;
platform.claude.com/docs/en/about-claude/api-credits-for-subscribers.

## How to run a task

In `~/dev/blazen_os`, start a session on Opus 5.6 and give it:

```
Read docs/agent-tasks/00-CONTEXT.md, then carry out
docs/agent-tasks/T0X-<name>.md. Decisions already made: <D-numbers and answers>.
```

One task per session. Each ends with a report; paste the relevant parts of
earlier reports (or their file paths) into later sessions, since an agent
starts without memory of the others.

## State on 2026-12-23

- T01 is half done: model downloads were running on both machines and
  drafts sit in `~/services/staged-qwen4/` on paul. Nothing live was changed
  except two virtualenv rebuilds (`claude-proxy` on 2026-12-22,
  `litellm-router` on 2026-12-23).
- T01 and T02 were started with Opus agents on 2026-12-23, about 11:50.
- Iteration 2 (afternoon): T11 and T12 added, D5 answered, D8 to D10 added,
  after the owner described the cascade he wants.
- 2026-12-23, 12:45: **T01 done** (both tiers live: `qwen-fast` on the 3090,
  96K context; `qwen-big` on rachel, 131K). **T02 done** (manifest and summary
  in `~/.local/share/blazen/corpus/`; client code is index no / train no until
  D3). **T03 done, merged (7a6c027) and deployed on paul**: `paul-code` and
  `paul-code-fast` are served on :18100; still to verify live: a 40-turn agent
  session, failover with rachel stopped, a real IDE client. T05 is running.
- Also live since 2026-12-23: owner notices and questions through Jessica
  (`docs/23-OWNER-NOTICES.md`); the cascade of T11 should use `notify_owner`
  and `ask_owner` for escalations and decisions.

## State after the move to llm-gate (2026-12-23, evening)

- **T04 done** (032f212): the Anthropic Messages endpoint onto the local
  coding models. T05's code is merged (4da78e6); its deploy on paul goes with
  the switch below.
- **The gateway, RAG, routing, spend ledger, LLM backends and owner notices
  now live in `domains/llm-gate`**, a git submodule with the public project
  llm-gate (package `llm_gate`, commands `llm-gate`, `llm-gate-rag`,
  `llm-gate-owner`). blazen_os imports it and has no copies left. Paths in the
  task prompts that point at the old locations (`ai_orchestrator/adapters/rpi5/gateway/`,
  `core/model_router.py`, `core/cloud_budget.py`, `knowledge/…`,
  `systems/adapters/rpi5/notify.py`, `jessica_cli.py`, `blazen-rag`) are
  **historical**: they describe where the code was when T01–T06 were written.
  The map from old to new is in `00-CONTEXT.md` ("The repo and how it is
  deployed").
- Work on that code is done inside `domains/llm-gate`, with its own checks;
  it is **public**: nothing private goes into it, and every push needs the
  owner's word (`AGENTS.md` §5 rule 8). Site values (served model names,
  sources, machines) stay in blazen's `configs/` and paul's site config.
- **The coding CLI is built** (2026-12-23, in llm-gate): `llm-gate code`
  (a terminal coding agent on the local models), `llm-gate code --claude`
  (Claude Code against the gate) and `llm-gate code --cascade` (T11's
  cascade: checks, local levels, Claude on the subscription to supervise).
  Docs: `domains/llm-gate/docs/CODING-AGENT.md`, `CLAUDE-CODE.md`, `CASCADE.md`.
- **T06 done** (2026-12-23): the eval harness is built and the first smoke
  baselines are in (`docs/24-CODE-EVAL.md`). Its code moved to llm-gate
  before it was committed here: package `llm_gate.eval`, command
  `llm-gate-eval`, generic doc `domains/llm-gate/docs/EVAL.md`; merged
  into llm-gate's main and pushed the same day (dfad5e5), so
  `make eval-smoke` works. blazen_os keeps only the private companion doc
  and the `eval-smoke` target with this site's values. The data (lock
  `b5a8cd58a7dc`, task set v1, runs, the baseline report) stays in
  `~/.local/share/blazen/eval/`. Open for the owner: confirm the held-out
  repos and cut-off before T07, when to run the full set, and D2 for a
  cloud reference run.
