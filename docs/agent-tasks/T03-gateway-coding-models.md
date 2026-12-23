# T03 — Gateway: serve the coding models properly (tools, streaming, RAG)

Read `00-CONTEXT.md` first. Needs T01 (a working local coding model).
This changes model routing: use plan mode and show the owner the plan before
editing.

## Why

The gateway on :18100 is meant to be the one proxy, but for coding it falls
short in three ways (verify each in `gateway/server.py` and
`core/model_router.py`):

1. It **drops `tools`** and other request fields, and rebuilds the request as
   plain text messages. A coding agent cannot work through it.
2. Local backends answer in **one chunk**; only cloud backends stream.
3. The `code` chain has **no local coding model**; after Claude and ChatGPT
   it falls to Bielik and Bocian, which are Polish conversation models.

Meanwhile a second proxy stack (LiteLLM on :4000, `claude-proxy` on :12082)
does routing without RAG, budget or access control. The aim is one front
door with all of it.

## What to build

A **pass-through path** for coding models, next to the existing
conversation path (which must keep working unchanged for Jessica):

- New served models, names to confirm with the owner: `paul-code` (deep tier
  first: rachel's `qwen-big`, then paul's `qwen-fast`), `paul-code-fast`
  (paul only), and later `paul-code-tuned` (T08). Keep `paul-rag` and
  `jessica-chat` as they are.
- For these models the gateway forwards the OpenAI chat-completions request
  to the upstream llama-server **without rewriting it**: `tools`,
  `tool_choice`, tool-call and tool-result messages, sampling fields,
  `reasoning_content`, usage, and true SSE streaming in both directions
  (flush as chunks arrive; propagate client disconnects upstream so a
  cancelled request stops generating).
- Upstream selection with failover reuses what exists: mesh entries with
  `fallback_urls` and reachability probes (`knowledge/core/compute_pool.py`
  has the pattern; `mesh.yaml` already has `rachel-bielik-11b-tb` as an
  example). Fail over only before the first byte has been sent.
- **RAG as an option, not a default rewrite.** Injecting passages into every
  turn of an agent session breaks the model server's prompt cache (the cache
  needs an unchanged prefix) and wastes context. Design for: (a) retrieval
  only on the first user turn or when asked for via a request field or model
  suffix, placed so earlier messages stay byte-identical; (b) the existing MCP
  tool `search_knowledge` as the main route for agents, which can call it
  when they need it. Measure cache hits on a multi-turn session with and
  without injection and report the numbers.
- **Privacy rule for local models**: private passages may go to local
  upstreams, but only for callers the gateway already trusts with private
  sources (`private_from`). The MCP tool stays shareable-only, as decided.
  Cloud models in a chain keep the existing "private hit means local only"
  rule. Write tests for each case.
- **The one-at-a-time lock** today serialises local engines to protect
  Jessica. Coding upstreams are separate servers on other hardware: they must
  not block Jessica's turns, and Jessica must not block them. Check how the
  lock is scoped and fix it if needed.
- Request logging stays metadata-only (route, model, upstream, tokens,
  duration, client address). Content logging is T09's question, not this
  task's.

`http.server` threads may or may not be good enough for long streaming
sessions with several clients. Measure before replacing anything; if you
propose a different server, say what it costs (the gateway must keep running
on the Pi-shaped appliance default, where it is off).

## Config and docs

New keys get defaults in `configs/llm.yaml` and `configs/mesh.yaml` (the
appliance default stays "no coding models"), paul's values go in
`~/.config/blazen/`, and `docs/07-CONFIGURATION.md`, `docs/22-KNOWLEDGE-RAG.md`
and `docs/product/08-PRIVACY-AND-CLOUD.md` are updated to match.

## Verify

- Unit tests beside `test_gateway_ide.py`: field pass-through, SSE framing,
  failover before first byte, no failover after, privacy cases, lock scope.
- `make test-fast` green.
- Live on paul after deploy: a streamed tool-calling exchange through
  :18100 with `paul-code`; rachel's server stopped → answered by paul; a
  40-turn scripted agent session without malformed tool calls; Jessica
  answers a question while a long coding stream runs.
- Point one real client at it (JetBrains AI Assistant "OpenAI-compatible"
  or any coding agent that speaks OpenAI) and do a small real task.

## Done when

All of the above is measured and reported, Jessica's path is untouched in
behaviour, and the report says whether LiteLLM is now redundant (T04 removes
the second proxy stack; do not remove it here).
