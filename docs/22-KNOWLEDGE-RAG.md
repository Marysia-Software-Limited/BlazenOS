# 22 — Knowledge base (RAG), compute pool, nightly Claude review

> Status: live on `paul` since 2026-12-22 (owner decision). Off in the
> appliance default (`configs/rag.yaml enabled: false`) — the Pi has no
> compute pool; jessica-ts reaches the knowledge base through paul's gateway.

## 1. What it is

Every resource of `paul` (and later of other nodes) becomes one searchable
knowledge base for Jessica **and any other project**:

| Source | What | Private | Refresh |
|---|---|---|---|
| `dev` | `~/dev` code + docs (upstream clones such as `vllm`, `redox` excluded) | no | nightly |
| `jessica` | Jessica's memory: notes, voice memos, conversations, learning reports | **yes** | hourly |
| `heard` | transcripts of everything heard (rolling 30 days) | **yes** | nightly |
| `documents` | `~/Documents` (text, PDF via `pdftotext`, DOCX/ODT) | **yes** | nightly |
| `nas` | `/data` (the archive disk) when mounted | **yes** | nightly |
| `system` | hourly snapshot: failed units, Jessica units, journal error summary, k3s pods, disks, GPUs, night-job reports | no (redacted) | hourly |

**Private = local models only.** A private passage never reaches Claude or
ChatGPT. When the best passage for a question is private, the turn skips the
cloud backends entirely and is answered by the local chain
(rachel's Bielik 11B → Bocian → Bielik on the 780M).

**Secrets are never indexed.** `.ssh`, `.gnupg`, `secrets.env`, `*.env`,
`*.pem`, `*.key`, kubeconfigs, `~/.config`, `~/.claude*`, browser profiles …
are hard-excluded (`knowledge/core/secrets.py`, not configurable), and
token-shaped strings in indexed text are replaced by `[REDACTED]` *before*
storage.

## 2. How it works

```
files ─▶ read (text/PDF/office) ─▶ redact ─▶ chunk (~600 tok, heading-aware)
      ─▶ SQLite rag.db (chunks + FTS5) ─▶ bge-m3 vectors via the compute pool
      ─▶ vectors/<source>.npy (memory-mapped by every reader)

question ─▶ BM25 (FTS5) + cosine ─▶ reciprocal-rank fusion ─▶ floor ─▶ top-k
         ─▶ local prompt block (all) / cloud prompt block (shareable only)
```

* Store: `~/.local/share/blazen/rag/` (`rag.db`, `vectors/`, `system/`,
  `eval/questions.jsonl`, `tuning.json`, `last-index.json`).
* `heard` transcripts (`heard/<day>/transcripts.jsonl`, one JSON line per
  segment) are cut into passages of consecutive segments, one line each as
  `HH:MM:SS [owner|other|media] text` (owner = speaker-ID ≥ `owner_sim`, media =
  something was playing); a 10-minute pause starts a new passage. Until
  2026-12-23 they were skipped: files over `max_kb` (512 KB) were dropped without
  a word; now `heard` allows 16 MB and every skip for size is one warning per run.
* Indexing is incremental (mtime/size); an unchanged chunk keeps its vector;
  a huge first index spreads over nights (`index.max_chunks_per_run`).
* A voice turn waits at most `search.budget_ms` (400 ms) for the RAG, then
  answers without it. Commands and the fast path never query it.

### 2.1 Code-aware chunks, filters, git history (2026-12-23, T05)

* **Code files** of a source with `code: true` (`dev`, the archive sources) are
  cut on their **definitions** — functions, methods, classes, impls, … found by
  per-language heuristics (Python by indentation; Rust, Go, Dart, TypeScript /
  JavaScript, Java, Kotlin, Swift, C/C++, shell by a definition pattern and brace
  counting). Small neighbours are merged up to `chunk_chars`, a big class is
  split into its members (`Class.method`), comments / doc comments / decorators
  stay with their definition. Each chunk starts with
  `project/path:12-40 symbol` (so BM25 and the vectors both see where it lives)
  and carries `project`, `relpath`, `lang`, `symbol`, `kind` and the file's
  last-commit date. Prose (Markdown, text, config) keeps the heading-aware
  splitter and its vectors; it only gains `project`/`relpath`.
  Measured on blazen_os + cityexplorer: 98–100 % of definitions land whole in one
  chunk (old splitter 87–95 %); tree-sitter scored the same, so it is not a
  dependency.
* **Search filters**: `project`, `language`, `path` (glob or prefix of the
  project-relative path) and `kind` (`code`, `text`, `commit`, `transcript`) —
  in `Knowledge.search()`, `blazen-rag search --project/--lang/--path/--kind`,
  `POST /v1/rag/search` and the MCP tool `search_knowledge`. They are applied
  inside SQL / as an id mask on the vectors, so a narrow filter still gets a
  full candidate pool. Without filters nothing changes.
* **Git history** (`git_history: true`): every owner commit (`git_authors`, else
  `git config --global user.email`) of every repository of the source is one
  `commit` chunk — subject, body, date, short hash, touched files — answering
  "when and why did I change X". Tracked per repository; unchanged commits keep
  their vectors.
* **Schema v2**: `chunks` gained `project, relpath, lang, symbol, kind,
  commit_date` by `ALTER TABLE … ADD COLUMN` on first open — existing rows and
  vectors stay (tested on a copy of paul's store: 83,737 rows, vectors
  byte-identical, 0.3 s). A changed way of cutting a source
  (`CHUNKER_VERSION`, `code`, `project_from`, `git_history`, `chunk_chars`)
  re-cuts each of its files once; chunks whose title+text did not change keep
  their vectors (prose), code chunks are re-embedded.

### 2.2 The project archive (manifest-driven sources)

T02's `~/.local/share/blazen/corpus/manifest.jsonl` (one line per project:
`host`, `path`, origin class, canonical copy, secret findings, `rag: yes |
private | no`) drives the `archive` (`rag: yes`, shareable) and
`archive_private` (`rag: private`, local models only) sources. Duplicates are
skipped, files with a secret finding are never read, an `own-fork` contributes
only the files the owner touched. The index lives on paul; a project on rachel
is read from a **local read-only copy** mapped by `host_roots` — never from a
mount (rachel sleeps and travels) and never by writing to rachel.
`blazen-rag archive-plan --host rachel` prints what such a pull would copy
(canonical, rag-allowed projects with the manifest's sizes); copying itself is
a separate, owner-approved step.

### 2.3 Learning from use (groundwork)

`search.log_usage: true` writes one metadata-only line per search to
`<rag>/usage/<day>.jsonl`: time, caller, a salted hash and the length of the
question, filters, and the offered chunk ids with rank, fused score, cosine and
BM25 rank. Joined later with "this passage was used" signals (cited in the
answer, followed by a tool call on its file, task outcome), it yields the pairs
for reweighting and, later, a small local reranker (T09).

## 3. Compute pool

`knowledge/core/compute_pool.py` — workers are mesh resources (`mesh.yaml`,
category `embed` for embeddings, `llm` for models) with a `when` policy:

| Worker | `when` | Meaning |
|---|---|---|
| RTX 3090 (`rtx3090-bge-m3`) | `idle` | day and night while nothing else needs it (owner, 2026-12-22): off it while **GameMode** is active (a model beside a game once crashed the GPU, Xid 109), while a foreign process holds ≥ 12 GiB (vLLM), or while it works ≥ 20 % with no Ollama on it. Our own embedding load never counts as busy |
| 780M iGPU (`igpu-bge-m3`) | `always` | Jessica's dedicated GPU |
| rachel M3 Max (`rachel-bge-m3`, `rachel-bielik-11b[-tb]`) | `reachable` | used whenever the Mac is awake (1.5 s probe, cached 60 s) — over the **Thunderbolt** cable (`10.42.42.2`) first, Tailscale when it's out |

`night` (23:00–07:00 **and** idle) is still available for a GPU that should
only work overnight. A worker's `fallback_urls` are tried in order when `url`
doesn't answer; the pool re-checks the choice every minute (`blazen-rag status`
shows the URL in use). For the LLM chains the same server appears twice
(`rachel-bielik-11b-tb`, then `rachel-bielik-11b`), since a chain entry has one URL.

Bulk embedding is spread over **all** allowed workers at once (work-stealing
threads; a failed batch moves to another worker). A new machine joins with one
mesh entry — install Ollama, pull `bge-m3`, add:

```yaml
  newnode:
    host: 100.x.y.z
    resources:
      embed:
        newnode-bge-m3: { kind: ollama, url: "http://100.x.y.z:11434", model: bge-m3, when: reachable }
```

rachel: **one** Ollama in `~/Applications/ollama`, LaunchAgent
`pl.blazen.ollama`, on every address (`0.0.0.0:11434`: Thunderbolt `10.42.42.2`,
Tailscale `100.81.130.35`, LAN), flash attention + q8_0 KV cache. The Homebrew
Ollama and its `local.ollama-env` helper were switched off on 2026-12-22 (two
servers loaded the same models twice into the shared 96 GB); backups in
`~/Library/LaunchAgents/backup-20261222-ollama/`.

## 4. Using it

```sh
blazen-rag plan                          # files/chunks/time per source (dry run)
blazen-rag index [--source dev] [--refresh hourly]
blazen-rag search "jak działa bramka LLM" [--no-private] [--json] \
           [--project blazen_os] [--lang python] [--path 'rpi5/src/*'] [--kind commit]
blazen-rag archive-plan [--host rachel]  # what a read-only archive pull would copy
blazen-rag code-eval [--rebuild]         # local code retrieval test (recall@5, MRR@10 per language)
blazen-rag status                        # sizes + which workers are allowed now
```

(`blazen-rag` = `python -m blazend.domains.knowledge.adapters.rpi5`.)

Other projects call the gateway (Bearer `BLAZEN_GATEWAY_TOKEN`):

```sh
curl -s http://100.87.206.37:18100/v1/rag/search -H "Authorization: Bearer $T" \
  -d '{"query": "k3s certificate rotation", "top_k": 5}'
```

Private sources are returned only with `"include_private": true`.
`jessica-chat` (jessica-ts, mobile clients) gets the same passages
automatically, with the same private/cloud split.

### 4.1 In the IDE (JetBrains Air, AI Assistant, any OpenAI/Ollama/MCP client)

Owner decision 2026-12-22: paul's knowledge base in the owner's IDEs, reachable
from any tailnet device, the home LAN (`192.168.50.102`) and rachel over
Thunderbolt (`10.42.42.1`) — paul listens on every address and `gateway.allow_from`
drops anyone else. Three doors on paul's gateway (below with the Tailscale
address; the LAN and Thunderbolt addresses work the same); `T` is
`BLAZEN_GATEWAY_TOKEN` from paul's `secrets.env`.

| Door | For | Auth | Private sources |
|------|-----|------|-----------------|
| MCP `http://100.87.206.37:18100/mcp` | Air agents, Claude Code, any MCP client | Bearer `T` | **never** (results go into a cloud agent) |
| OpenAI `http://100.87.206.37:18100/v1`, model `paul-rag` | AI Assistant "OpenAI-compatible" | API key = `T` | local-only rule |
| Ollama `http://100.87.206.37:11500`, model `paul-rag` | AI Assistant "Ollama", any Ollama client | none | to paul, the home LAN and rachel (`private_from`); other tailnet devices get shareable sources only |

**Air** (`~/.jetbrains/mcp/mcp.json`, then restart the IDE; Air passes the
server to every MCP-capable agent session):

```json
{ "mcpServers": { "paul-knowledge": {
    "type": "http", "url": "http://100.87.206.37:18100/mcp",
    "headers": { "Authorization": "Bearer <T>" } } } }
```

Tools: `search_knowledge(query, top_k?, sources?, project?, language?, path?,
kind?)` (passages with path, line range, project, language and symbol) and `knowledge_status()`. Claude Code: `claude mcp add --transport http
paul-knowledge http://100.87.206.37:18100/mcp --header "Authorization: Bearer <T>"`.

**AI Assistant**: Settings → Tools → AI Assistant → Providers & API keys →
OpenAI-compatible, URL `http://100.87.206.37:18100/v1`, key `T`, model
`paul-rag` (or the Ollama provider with `http://100.87.206.37:11500`).

`paul-rag` answers on the `code` chain — on paul `[claude-ide, gpt-5.5,
rachel-bielik-11b, bocian-s]` — with up to 8 passages (8000 chars) retrieved
for the **last 1500 characters** of the message (IDEs put the files first and
the question last). A private best passage keeps the turn on the local
models. `claude-ide` is Claude Opus 5.5 at effort medium, 8192 output tokens,
streamed, metered under its own `budget.ide_daily_usd` (default $1/day) inside
the same $200 month. Over the cap the chain moves on to ChatGPT and local
models; Jessica's conversation money is untouched.

### 4.2 Coding models for agents (`paul-code`, 2026-12-23)

A coding agent (tool calls, long sessions) needs the request to reach the model
as it was sent, so `llm.yaml gateway.code_models` serves models on a second
path (`gateway/passthrough.py`), next to the conversation path:

- **Untouched**: `tools`, `tool_choice`, tool-call and tool-result messages,
  sampling fields, `stream_options`; the answer's `tool_calls`,
  `reasoning_content`, `usage` and every SSE line come back byte for byte. Only
  `model` becomes the upstream's alias, and `x_rag` is dropped. A stream is
  relayed line by line as it is made; a client that disconnects closes the
  upstream connection, which stops generation.
- **Upstreams**: mesh `llm` resources of `kind: openai` (llama-server), in the
  model's order: on paul `paul-code` = rachel's `qwen-big` (Thunderbolt, then
  Tailscale), then paul's `qwen-fast`; `paul-code-fast` = paul first, then
  rachel. A `cloud: true` resource is refused: no cloud model on this path.
- **Failover only before the first byte**: a refused or timed-out connection
  (`connect_timeout_s` 3), an HTTP 404/408/429/5xx, or a stream that ends
  before its first line moves on. A URL whose connection failed is skipped for
  `down_ttl_s` (30 s), so a sleeping rachel costs one timeout. Once the client
  has a byte, a break becomes an SSE `error` event, also when the stream closes
  without `data: [DONE]`; it is never re-asked elsewhere. There is no separate
  probe: a socket-activated server accepts the connection and answers once it
  has loaded (`first_byte_timeout_s` 600).
- **No locks shared with Jessica**: coding requests never wait for her turns
  and she never waits for them.
- **RAG is opt-in**. The main route for agents is the MCP tool
  `search_knowledge`, which they call when they need it. Passages are injected
  only with the model name `<model>+rag`, the request field `x_rag: true`, or
  `rag: first` in the model's config (`x_rag: false` switches it off). They are
  appended to the **first** user message, retrieved for its last 1500
  characters, and remembered for the session (12 h, sliding), so every turn
  sends the same bytes and the model server's prompt cache keeps its prefix.
  Measured on rachel's `qwen-big`, 3 turns, 12 passages (≈ 515 tokens):

  | Injection | turn 1 computed | turn 2 computed | turn 3 computed |
  |-----------|-----------------|-----------------|-----------------|
  | none | 749 | 25 | 22 |
  | first message (this design) | 1264 | 25 | 22 |
  | latest message each turn (naive) | 1263 | 549 | 547 |

  Naive injection recomputes everything after the previous user message on
  every turn, and that grows with the session's history.
- **Privacy**: upstreams are the owner's machines. Private passages are added
  only when the model has `rag_private: true` **and** the caller is in
  `gateway.private_from` (default loopback). The default is off because a cloud
  agent (the Opus/Fable cascade) may be the caller and would read the answer.
- Logged per request: client, model, upstream and host, status, prompt /
  completion / cached tokens, time to first byte, duration, passages,
  failovers. Never text.

Use: OpenAI-compatible URL `http://100.87.206.37:18100/v1`, key `T`, model
`paul-code` (or `paul-code-fast`, `paul-code+rag`). The Ollama door does not
serve coding models.

**Anthropic protocol (T04, `gateway/anthropic.py`).** `POST /v1/messages` and
`/v1/messages/count_tokens` put the same coding models behind the Anthropic
Messages API, for Claude Code and other Anthropic clients; it replaces the
third-party `claude-proxy` + LiteLLM pair. The request is translated to OpenAI
chat-completions and sent down the path above (same upstreams, failover, RAG
opt-in, cancellation); the answer comes back as Anthropic content blocks or the
full event sequence (`message_start`, `content_block_start/delta/stop` with
`text_delta`, `thinking_delta` + `signature_delta`, `input_json_delta`,
`message_delta` with `stop_reason` and usage, `message_stop`; errors as
`{"type":"error",...}`, in-stream as an `error` event).

- Model names map in config (`gateway.anthropic.models`, globs allowed) and only
  onto code models: there is no route from this door to Anthropic's cloud. An
  unmapped name is a 404 listing the valid ones.
- System prompts (string, blocks, and `system` messages mid-conversation, which
  go in as wrapped user text because some chat templates allow a system turn
  only first), `tool_use` / `tool_result` (with `is_error`), `tool_choice`
  (`auto`/`any`/`tool`/`none`, `disable_parallel_tool_use`), `stop_sequences`,
  `temperature`/`top_p`/`top_k`, `output_config.format` (JSON schema) are
  translated. `cache_control`, `metadata`, `context_management`, effort,
  server tools and `defer_loading` tools are dropped; images and binary
  documents become a one-line note (the local models read text only);
  `max_tokens` is clamped to `max_tokens_cap`.
- The upstream's `reasoning_content` becomes a `thinking` block. With
  `display: omitted` (Claude Code's default) the text is hidden but carried in
  the opaque `signature`, so the next turn gives the model its own reasoning
  back. A custom stop sequence is reported as `end_turn` (llama-server does not
  say which stop matched).
- Usage: `input_tokens` = prompt − cached, `cache_read_input_tokens` = the
  server's cached tokens, `output_tokens` = completion tokens.
- Claude Code's docs do not support routing it to non-Claude models through a
  gateway: this is a convenience an update may break. Tested with Claude Code
  2.1.357 (2026-12-23). Use: `ANTHROPIC_BASE_URL=http://<paul>:18100`,
  `ANTHROPIC_API_KEY=<gateway token>`.

## 5. Nightly: local first, Claude last

`blazend-self-improve` (02:00) after its existing steps:

1. **Local digest** — the first *local* backend of the open_qa chain reads
   everything heard (owner voice) in batches and writes
   `learning/digest/<day>.json`: topics (with how many earlier days the `heard`
   index saw them), unmet requests, ideas. No quotes: any entry repeating 5+
   consecutive words of a transcript is dropped.
2. **Claude** (`learning.yaml nightly.claude`) — one **Message Batches**
   request (half price; the batch is deleted right after reading) with the
   day's history of what was said **to** Jessica, the Bocian verdicts, the
   digest, the night report and up to 10 **shareable** passages relevant to
   the failures. Structured JSON back:
   * command examples — kept only if the real regex triggers accept Claude's
     sentence (same gate as the Bocian review), snapshotted, `--rollback`-able;
   * retrieval test questions for ~12 random shareable chunks;
   * proposals for the owner (report only, never applied).
3. **RAG tuning** — MRR@10 / hit@5 over the accumulated test questions for a
   small grid of fusion weights; the best is kept only if it beats the
   current one; the cosine floor is set to pass 90 % of correct hits
   (bounded). Written to `rag/tuning.json`, rolled back with the night.

Index timers: `blazen-rag-index-hourly.timer` (jessica, system — on the 780M
or rachel) and `blazen-rag-index-nightly.timer` at 03:00 (all sources,
3090 + 780M + rachel together; stops cleanly at 07:00 with `--until`). Both
skip themselves (`ExecCondition`) while `rag.yaml enabled` is false.

## 6. Claude budget

`llm.yaml budget` (paul): **$200/month, about $2/day on average.**
Every Claude call (gateway, brain, night) records its tokens and dollars in
`~/.local/share/blazen/cloud-spend.jsonl`. Month-to-date spend may not pass
`daily_avg_usd × day + headroom_usd` (never `monthly_usd`); daytime calls keep
`night_reserve_usd` ($0.60) for the nightly review. Over the allowance, Claude
is skipped — ChatGPT and the local models answer — and the night shrinks its
request (fewer output tokens, then fewer successful turns; failures stay) or
skips it, saying so in the report and the morning summary. Ask Jessica
„ile wydałaś na Claude'a?" for the numbers.
