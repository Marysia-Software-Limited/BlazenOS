# 22 — Knowledge base (RAG), compute pool, nightly Claude review

> Status: live on `paul` since 2026-12-22 (owner decision). Off in the
> appliance default (`configs/rag.yaml enabled: false`) — the Pi has no
> compute pool; jessica-ts reaches the knowledge base through paul's gateway.
>
> **Code location (2026-12-23):** the gateway, the knowledge base, the model
> router, the spend ledger and the LLM backends are the public project
> **llm-gate** (Python package `llm_gate`), a git submodule at
> [`domains/llm-gate`](../domains/llm-gate/). How they work in general is
> documented there; this page keeps what is specific to Jessica and `paul`:
> the sources and their privacy, the owner's decisions, the machines, ports and
> doors, the voice path and the nightly review.

| Topic | llm-gate doc |
|---|---|
| Chunking, code-aware chunks, filters, git history, transcripts, manifest sources, system snapshot, schema, tuning | [`KNOWLEDGE.md`](../domains/llm-gate/docs/KNOWLEDGE.md) §1–2 |
| Compute pool (`when` policies, failover, work-stealing) | [`KNOWLEDGE.md`](../domains/llm-gate/docs/KNOWLEDGE.md) §3 |
| CLI, `/v1/rag/search`, MCP, Ollama door, coding models, Anthropic door | [`KNOWLEDGE.md`](../domains/llm-gate/docs/KNOWLEDGE.md) §4 |
| Every door and what it may return | [`PRIVACY.md`](../domains/llm-gate/docs/PRIVACY.md) |
| Config keys, environment, layering | [`CONFIGURATION.md`](../domains/llm-gate/docs/CONFIGURATION.md); blazen's values in [`07-CONFIGURATION.md`](07-CONFIGURATION.md) |
| Old names (CLI and gateway modules, `BLAZEN_*` variables, response headers) | [`MIGRATING.md`](../domains/llm-gate/docs/MIGRATING.md) |

blazen keeps its config files in `configs/` (`llm.yaml`, `rag.yaml`,
`notify.yaml`, `phrases.yaml`, complete files with blazen's values) and its
`BLAZEN_*` variables. Inside blazen's processes `blazend.llm_gate_host` hands the
package blazen's config loader and directories; the package's own programs
read `LLM_GATE_*` first and fall back to `BLAZEN_*` (including
`BLAZEN_CONFIG_ROOT`), so the services on paul see the same files as before
([`07-CONFIGURATION.md`](07-CONFIGURATION.md)). The store format did not change.

## 1. Sources on paul

Every resource of `paul` (and later of other nodes) becomes one searchable
knowledge base for Jessica **and any other project**:

| Source | What | Private | Refresh |
|---|---|---|---|
| `dev` | `~/dev` code + docs (upstream clones such as `vllm`, `redox` excluded), plus the owner's commit messages | no | nightly |
| `jessica` | Jessica's memory: notes, voice memos, conversations, learning reports | **yes** | hourly |
| `heard` | transcripts of everything heard (rolling 30 days) | **yes** | nightly |
| `documents` | `~/Documents` (text, PDF via `pdftotext`, DOCX/ODT) | **yes** | nightly |
| `nas` | `/data` (the archive disk) when mounted | **yes** | nightly |
| `system` | hourly snapshot: failed units, Jessica units, journal error summary, k3s pods, disks, GPUs, night-job reports | no (redacted) | hourly |
| `archive`, `archive_private` | projects of T02's manifest (`rag: yes` / `rag: private`), §1.2; off by default | no / **yes** | nightly |

**Private = local models only.** A private passage never reaches Claude or
ChatGPT. When the best passage for a question is private, the turn skips the
cloud backends entirely and is answered by the local chain
(rachel's Bielik 11B → Bocian → Bielik on the 780M).

**Secrets are never indexed** — hard-excluded paths and redaction of
token-shaped strings before storage, not configurable
([`KNOWLEDGE.md`](../domains/llm-gate/docs/KNOWLEDGE.md) §1). `~/.config`
(where `secrets.env` lives) and `~/.claude*` are among the excluded paths.

**Jessica's learning reports never enter the shareable `system` snapshot**: they
carry the digest of heard speech and stay in the private `jessica` source
(the `system` source's `private_dirs`).

### 1.1 Owner decisions of 2026-12-23

* **Heard transcripts are indexed** (decision D6). Until 2026-12-23 `heard` was
  empty: files over `max_kb` (512 KB) were dropped without a word, and a day's
  `transcripts.jsonl` is ~1 MB. `heard` now allows 16 MB and every skip for
  size is one warning per run. The source stays **private** — local models
  only. `heard` is a transcript source (`format: transcripts`): passages of
  consecutive segments, one line each as
  `HH:MM:SS [owner|other|media] text` (owner = speaker-ID ≥ `owner_sim` 0.45,
  media = something was playing); a 10-minute pause starts a new passage.
* **The owner's commit messages are passages** (`git_history: true` on `dev`,
  the commit part of D3): every owner commit (`git_authors`, else
  `git config --global user.email`) is one `commit` chunk — subject, body,
  date, short hash, touched files — answering "when and why did I change X".
  They are **shareable** like the rest of `dev`, which includes `cityexplorer`.
  Training on client code is still not decided (D3).
* **Code-aware chunks** (T05) are on for `dev` and the archive sources. Measured
  on blazen_os + cityexplorer: 98–100 % of definitions land whole in one chunk
  (old splitter 87–95 %); tree-sitter scored the same, so it is not a
  dependency. The schema change was tested on a copy of paul's store
  (83,737 rows, vectors byte-identical, 0.3 s).

### 1.2 The project archive (manifest-driven sources)

T02's `~/.local/share/blazen/corpus/manifest.jsonl` drives the `archive`
(`rag: yes`, shareable) and `archive_private` (`rag: private`, local models only)
sources. Duplicates are skipped, files with a secret finding are never read, an
`own-fork` contributes only the files the owner touched. The index lives on
paul; a project on rachel is read from a **local read-only copy** mapped by
`host_roots` — never from a mount (rachel sleeps and travels) and never by
writing to rachel. `llm-gate-rag archive-plan --host rachel` prints what such
a pull would copy; copying itself is a separate, owner-approved step.

### 1.3 Learning from use (groundwork)

`search.log_usage: true` writes a metadata-only line per search (salted
question hash, filters, offered chunk ids with ranks and scores — never text) to
`<rag>/usage/<day>.jsonl`. Joined later with "this passage was used" signals it
yields the pairs for reweighting and, later, a small local reranker (T09).

## 2. Store and commands on paul

* Store: `~/.local/share/blazen/rag/` (`rag.db`, `vectors/`, `system/`,
  `eval/questions.jsonl`, `tuning.json`, `last-index.json`); the spend ledger
  `~/.local/share/blazen/cloud-spend.jsonl`; notices under
  `~/.local/share/blazen/proxy/`. The package finds them through
  `BLAZEN_DATA_DIR` (its state directory is that variable's parent).
* The knowledge CLI is **`llm-gate-rag`** (= `python -m llm_gate.knowledge`;
  with blazen's wiring `python -m blazend.llm_gate_host rag …`; until
  2026-12-23 it was `blazen-rag` = `python -m
  blazend.domains.knowledge.adapters.rpi5`). Run it with the same `BLAZEN_*`
  environment as the services (`BLAZEN_DATA_DIR`, `BLAZEN_CONFIG_ROOT`,
  `BLAZEN_MESH`) so it sees paul's store and site config:

```sh
llm-gate-rag plan                          # files/chunks/time per source (dry run)
llm-gate-rag index [--source dev] [--refresh hourly]
llm-gate-rag search "jak działa bramka LLM" [--no-private] [--json] \
           [--project blazen_os] [--lang python] [--path 'rpi5/src/*'] [--kind commit]
llm-gate-rag archive-plan [--host rachel]  # what a read-only archive pull would copy
llm-gate-rag code-eval [--rebuild]         # local code retrieval test
llm-gate-rag status                        # sizes + which workers are allowed now
llm-gate-rag collect                       # system-state snapshot only
```

Index timers: `blazen-rag-index-hourly.timer` (jessica, system — on the 780M
or rachel) and `blazen-rag-index-nightly.timer` at 03:00 (all sources,
3090 + 780M + rachel together; stops cleanly at 07:00 with `--until`; on paul a
drop-in makes it wait until the nightly learning job has ended, since
2026-12-24, so the two do not fight for the embed workers). Both
skip themselves (`ExecCondition`) while `rag.yaml enabled` is false. Their unit
names did not change with the move to the package.

## 3. Compute pool on paul

Workers are mesh resources (`mesh.yaml`, category `embed`) with a `when` policy
([`KNOWLEDGE.md`](../domains/llm-gate/docs/KNOWLEDGE.md) §3):

| Worker | `when` | Meaning |
|---|---|---|
| RTX 3090 (`rtx3090-bge-m3`) | `idle` | day and night while nothing else needs it (owner, 2026-12-22): off it while **GameMode** is active (a model beside a game once crashed the GPU, Xid 109), while a foreign process holds ≥ 12 GiB (vLLM), or while it works ≥ 20 % with no Ollama on it. Our own embedding load never counts as busy |
| 780M iGPU (`igpu-bge-m3`) | `always` | Jessica's dedicated GPU |
| rachel M3 Max (`rachel-bge-m3`, `rachel-bielik-11b[-tb]`) | `reachable` | used whenever the Mac is awake (1.5 s probe, cached 60 s) — over the **Thunderbolt** cable (`10.42.42.2`) first, Tailscale when it's out |

For the LLM chains the same rachel server appears twice
(`rachel-bielik-11b-tb`, then `rachel-bielik-11b`), since a chain entry has one
URL.

rachel: **one** Ollama in `~/Applications/ollama`, LaunchAgent
`pl.blazen.ollama`, on every address (`0.0.0.0:11434`: Thunderbolt `10.42.42.2`,
Tailscale `100.81.130.35`, LAN), flash attention + q8_0 KV cache. The Homebrew
Ollama and its `local.ollama-env` helper were switched off on 2026-12-22 (two
servers loaded the same models twice into the shared 96 GB); backups in
`~/Library/LaunchAgents/backup-20261222-ollama/`.

## 4. Jessica and paul's gateway

### 4.1 The voice path

* `jessica-chat` (jessica-ts, mobile clients, paul's own brain) gets passages
  automatically, with the private/cloud split above; answers carry
  `x_sources`. A voice turn waits at most `search.budget_ms` (400 ms) for the
  RAG, then answers without it. **Commands and the fast path never query it.**
* `jessica-command` serves the command chain (Bocian-S on paul); it is not
  offered on the Ollama door.
* Both names, and `paul-rag`, are set in blazen's `llm.yaml gateway.models`
  (the package's own defaults are `gate-*`).

### 4.2 Doors on paul (IDEs and agents)

The owner's one-page guide to connecting a client is
[`25-USING-THE-GATE.md`](25-USING-THE-GATE.md); units, ports, token rotation and
restore are in [`paul/services.md`](paul/services.md). This section keeps the
decisions behind the doors.

Owner decision 2026-12-22: paul's knowledge base in the owner's IDEs, reachable
from any tailnet device, the home LAN (`192.168.50.102`) and rachel over
Thunderbolt (`10.42.42.1`) — paul listens on every address and `gateway.allow_from`
drops anyone else. Addresses below are paul's Tailscale address (the LAN and
Thunderbolt addresses work the same); `T` is `BLAZEN_GATEWAY_TOKEN` from paul's
`secrets.env`.

| Door | For | Auth | Private sources |
|------|-----|------|-----------------|
| MCP `http://100.87.206.37:18100/mcp` | Air agents, Claude Code, any MCP client | Bearer `T` | **never** (results go into a cloud agent) |
| OpenAI `http://100.87.206.37:18100/v1`, model `paul-rag` | AI Assistant "OpenAI-compatible" | API key = `T` | local-only rule |
| Ollama `http://100.87.206.37:11500`, model `paul-rag` | AI Assistant "Ollama", any Ollama client | none | to paul, the home LAN and rachel (`private_from`); other tailnet devices get shareable sources only |
| OpenAI `/v1`, models `paul-code`, `paul-code-fast`, `<name>+rag` | coding agents (tools, streaming) | API key = `T` | only with `rag_private` **and** a `private_from` caller (off on paul) |
| Anthropic `http://100.87.206.37:18100/v1/messages` | Claude Code and other Anthropic clients | `x-api-key` or Bearer `T` | as the coding models |
| `POST /v1/rag/search` | scripts, other projects | Bearer `T` | only with `"include_private": true` |

**Air** (`~/.jetbrains/mcp/mcp.json`, then restart the IDE):

```json
{ "mcpServers": { "paul-knowledge": {
    "type": "http", "url": "http://100.87.206.37:18100/mcp",
    "headers": { "Authorization": "Bearer <T>" } } } }
```

Claude Code: `claude mcp add --transport http paul-knowledge
http://100.87.206.37:18100/mcp --header "Authorization: Bearer <T>"`.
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

**Coding models (T03, 2026-12-23).** `paul-code` = rachel's `qwen-big`
(Thunderbolt, then Tailscale), then paul's `qwen-fast` on the 3090;
`paul-code-fast` = paul first, then rachel. Requests go to them untouched
(tools, streaming), failover only before the first byte, RAG opt-in, no cloud
model on this path, no locks shared with Jessica (coding requests never wait
for her turns, she never waits for them). Mechanics and the prompt-cache
measurement: [`KNOWLEDGE.md`](../domains/llm-gate/docs/KNOWLEDGE.md) §4.2.
Private passages on this path are off on paul: a cloud agent (the Opus/Fable
cascade) may be the caller and would read the answer.

**Anthropic door (T04, 2026-12-23).** `POST /v1/messages` puts the same coding
models behind the Anthropic Messages API for Claude Code; it replaces the
third-party `claude-proxy` + LiteLLM pair (decision D1). It maps names only onto
code models (`gateway.anthropic.models`), so there is no route from it to
Anthropic's cloud. Use: `ANTHROPIC_BASE_URL=http://<paul>:18100`,
`ANTHROPIC_API_KEY=<gateway token>`. Claude Code's docs do not support routing
it to non-Claude models through a gateway: a convenience an update may break
(tested with Claude Code 2.1.357, 2026-12-23). Translation details:
[`KNOWLEDGE.md`](../domains/llm-gate/docs/KNOWLEDGE.md) §4.3.

Owner notices and questions on the same gateway:
[`23-OWNER-NOTICES.md`](23-OWNER-NOTICES.md).

## 5. Nightly: local first, Claude last

`blazend-self-improve` (02:00, blazen's own learning job) after its existing
steps:

1. **Local digest** — the first *local* backend of the open_qa chain reads
   everything heard (owner voice) in batches and writes
   `learning/digest/<day>.json`: topics (with how many earlier days the `heard`
   index saw them), unmet requests, ideas. No quotes: any entry repeating 5+
   consecutive words of a transcript is dropped. Unmet requests are asked for
   separately and only from what was put to Jessica (2026-12-24): owner-voiced,
   naming her or within 30 s of her last turn with nothing playing, and not
   followed by an executed command. "Owner voice" is one definition for the
   report and the digest: a speaker score ≥ `nightly.owner_sim`; unscored is
   not the owner.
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

## 6. Claude budget

`llm.yaml budget` (paul): **$200/month, about $2/day on average.**
Before a gateway or brain call its highest possible cost is reserved, so parallel
calls cannot pass a cap together (2026-12-23); ChatGPT calls through the gateway
are recorded with tokens only and have no cap.
Every Claude call (gateway, brain, night) records its tokens and dollars in
`~/.local/share/blazen/cloud-spend.jsonl` (the ledger is `llm_gate.routing.cloud_budget`).
Month-to-date spend may not pass `daily_avg_usd × day + headroom_usd` (never
`monthly_usd`); daytime calls keep `night_reserve_usd` ($0.60) for the nightly
review. Over the allowance, Claude is skipped — ChatGPT and the local models
answer — and the night shrinks its request (fewer output tokens, then fewer
successful turns; failures stay) or skips it, saying so in the report and the
morning summary. Ask Jessica „ile wydałaś na Claude'a?" for the numbers.
