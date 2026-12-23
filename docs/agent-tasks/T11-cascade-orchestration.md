# T11 — The cascade: local agents first, Opus above them, Fable on top

Read `00-CONTEXT.md` first, including "Iteration 2", and the README's
"Subscription and API key" section. Needs T01 and T03 (local coding models
behind the gateway); T06 gives it a way to be measured. Use plan mode.

> **Code location (2026-12-23):** the gateway, knowledge base, router, spend
> ledger and owner notices are in `domains/llm-gate` (package `llm_gate`, a
> **public** git submodule), not under `rpi5/src/blazend/`. The MCP tools, the
> served cascade model and its ledger purpose (way B) are gateway code and go
> there, with its own checks. The coding CLI planned for llm-gate is meant to
> use this cascade as its engine. Nothing private goes into llm-gate (client
> names, machine names or addresses, home paths, secrets, transcripts); paul's
> values go into blazen's `configs/` or paul's site config. Every push to
> llm-gate needs the owner's word. See `00-CONTEXT.md`, "The repo and how it
> is deployed".

## Why

The owner has five kinds of compute and wants each used for what it is
good at: a fast 24 GB card, a slow machine with a lot of memory, and two
paid Claude models of different price. His rule: the cheapest level does
the work, the next level up supervises it, and the chain stops at the first
level where the supervisor has nothing to change.

| Level | Model | Runs on | Does |
|---|---|---|---|
| 0 | checks without a model: tests, linters, type checkers, the build | paul | judge every result first; free |
| 1 | local agents (`paul-code-fast`, later `paul-code-tuned`) | 3090 | preparing context, generating code, easy skills, first fix attempts |
| 1b | local deep tier (`paul-code`) | rachel | what needs more context or a better local answer; slower |
| 2 | Claude Opus 5.6 | subscription, API key as backup | testing, fixing, debugging; calls and reviews the local agents |
| 3 | Claude Fable 5.2 | subscription, API key as backup | planning at the start, supervision at the end |

## Two ways in, one policy

**A. Claude Code as the conductor (uses the subscription).** Claude Code
is the official client, so it may run on the owner's plan, including
non-interactively (`claude -p`). It cannot use a local model as a subagent
(no per-subagent endpoint; routing Claude Code to non-Claude models through
a gateway is not supported by its docs). The documented ways to delegate
are an MCP tool and a command run through Bash. So:

- The gateway's MCP server gains tools that run a **local agent** to
  completion and return a compact result, for example `local_generate`
  (spec and target files in; a diff, the checks it ran and their output
  back), `local_fix` (failing check in; diff back), `local_prepare`
  (question in; the relevant files, symbols and passages back). The local
  agent loop runs on paul inside a checkout or worktree the caller names,
  with the same simple tool set as T06's harness, a step limit and a time
  limit. It never pushes, never leaves the worktree, and returns a diff
  for the caller to apply or reject. A CLI with the same functions
  (`blazen-local-agent …`) covers the Bash route and scripts.
- Project agent definitions (`.claude/agents/*.md`, shipped as templates the
  owner can copy into any repo): a planner and a supervisor with
  `model: fable`, a builder with `model: opus` whose instructions are "give
  generation and first fixes to the local tools, run the checks, fix what
  they could not". Which model is the main loop is a cost question: Fable
  reading every tool result is the expensive arrangement, Opus as the main
  loop with Fable called only to plan and to review is the cheap one.
  Measure both on the same three tasks and recommend one.

**B. The gateway's own cascade (uses the API key, inside the budget).** For
clients that are not Claude Code (IDE chat, scripts, Jessica's code
questions): a served model, say `paul-cascade`, that answers with level 1,
runs what level-0 checks apply, and escalates only on the rules below. Every
cloud call goes through the spend ledger with its own purpose and daily
cap; when the cap is reached the cascade ends at the local answer and says
so in the response. Subscription credentials must never be used here: the
gateway calls Claude with the API key only.

## The escalation policy (one implementation, used by A and B)

- Level 0 passes and the change is small and low-risk → stop. No model
  above level 1 sees it. This must be the common case, or the design fails
  on cost.
- Level 0 fails → level 1 fixes, up to N attempts with the failure output;
  still failing → level 1b if reachable; still failing → level 2 with the
  whole trail (spec, attempts, outputs), so Opus does not repeat them.
- Supervision samples and risk: a higher level reviews a passing result
  when the change touches listed risk areas (auth, money, migrations,
  deletion, concurrency, public interfaces), when it is large, or at a
  sampling rate, so quality is measured even when nothing fails.
- A supervisor answers in a fixed shape: `approve`, or a list of concrete
  changes. `approve` ends the chain. Its changes go back **down** to the
  lowest level that can make them, and the result comes up again; a bound
  on rounds prevents ping-pong.
- Private and client material: what a cloud level may see follows the
  manifest and the RAG privacy classes. A task on a `client` or private
  project ends at the local levels unless the owner has allowed otherwise
  (decision D3), and the result says the chain was cut for that reason.
- Every hop is recorded (level, model, tokens, cost, verdict, time) in a
  trace the nightly report can summarise: how often each level was needed,
  what it cost, where chains ended. These traces are also training data:
  a supervisor's correction of a local result is exactly the example the
  local model should learn from (T07; decision D9 covers whether the
  correction text itself may be a training target).

Thresholds (N, sampling rate, size limits, risk areas, caps) live in config
with documented defaults. Do not tune them by feel: run T06's set through
the cascade and report quality against cost for a few settings.

## Subscription first, API key as backup

Claude Code picks an API key over the subscription login whenever the key is
in its environment, and has no automatic fallback. So: keep
`ANTHROPIC_API_KEY` out of the shells Claude Code starts in; provide a small
wrapper that runs `claude` on the subscription and, when a run fails for a
plan limit or an expired login, tells the owner and (only if he opted in by
flag or config) reruns that step with the key from the gateway's secret
store through `apiKeyHelper`-style indirection, recording the spend. Never
copy the key into a repo, an agent definition or a log.

## The 780M (decision D8)

Do not put coding models on paul's iGPU unless the owner has answered D8.
If he says yes: measure first what Jessica loses (her reply time with a
large model loaded beside hers, and with one generating), and what the
iGPU gives (tokens per second for a model too big for the 3090, against
rachel doing the same job). Bring the numbers; a batch-only night role is
the most it is likely to earn.

## Verify

Unit tests for the policy (each stop and escalation rule, the round bound,
the privacy cut, the budget cut). Then live, on scratch repos under
`_test_projects/`: an easy task that must end at level 1 with zero cloud
tokens; a task with a planted bug the local model cannot find, which must
reach Opus and stop there; a risky change that must be supervised although
its tests pass; a private-project task that must stay local. Report tokens
and cost per level for each, and the same tasks done by Opus alone, so the
owner sees what the cascade saves and what it loses.

## Done when

Both ways in work, the four live cases behave as stated, T06's numbers for
cascade against single-model runs are in the report, and the docs say how
to start a cascaded session from the IDE and from the terminal.
