# Shared context for every agent task (read this first)

Written 2026-12-23 after an inspection of the repo, both machines and the
archives. Everything here was observed that day unless marked "unverified".
Things drift: re-check a fact before you build on it, and say so in your
report when reality differs from this file.

> **Update 2026-12-23, evening.** The gateway, the knowledge base, the model
> router, the spend ledger, the LLM backends and the owner notices moved out of
> `rpi5/src/blazend/` into **`domains/llm-gate`**, a git submodule with the
> public project llm-gate (package `llm_gate`). T04 is done. Paths in task
> files written before this (T01–T06) that point at the old locations are
> historical; the current map is in "The repo and how it is deployed" below.

## The goal

The owner wants **his own LLM proxy on `paul`**: one front door for every
client (IDEs, Claude Code and other coding agents, Jessica, scripts) that

1. routes each request to the right model: local models on paul and rachel
   first, cloud (Claude, then ChatGPT) where the owner allowed it;
2. adds **RAG** over everything he has written: current projects and the
   whole project archive;
3. serves a model **fine-tuned on his own projects**, if tuning measurably
   beats the stock model plus RAG;
4. **keeps improving continuously**: new code is indexed nightly, the
   training set and the tuned model are refreshed on a schedule, and every
   change is gated by an evaluation and reported.

Most of the plumbing exists already (gateway, RAG store, compute pool, spend
ledger, nightly jobs). The tasks extend it; they do not start over.

## Machines

| | paul | rachel |
|---|---|---|
| Role | primary rig, hosts the proxy | most important machine, must work standalone |
| OS / CPU / RAM | Arch Linux, 16 threads, 92 GB | macOS, M3 Max, 96 GB unified |
| GPU | RTX 3090 24 GB + Radeon 780M (iGPU, Jessica's) | Metal |
| Disk | `/` NVMe 1.4 TB free; `/data` 16 TB USB HDD, 7.5 TB free | internal 667 GB free; `/Volumes/storage` external SSD, 2.3 TB free, ~2 GB/s |
| LAN | 192.168.50.102 (bond0) | 192.168.50.165 (en11), .186 (en0) |
| Thunderbolt | 10.42.42.1 | 10.42.42.2 |
| Tailscale | 100.87.206.37 | 100.81.130.35 |
| SSH from paul | (local) | `ssh 10.42.42.2` works without a password |

Other nodes: `jessica-ts` (Raspberry Pi 5, Tailscale only, release target;
do not touch it in these tasks).

## Standing rules (the owner's; they override convenience)

- **rachel: model weights live on `/Volumes/storage/models`**, never on the
  internal disk. Services there must cope with the volume not being mounted.
  rachel must never depend on paul or the HDD being reachable.
- **3090**: it is also the gaming card. GameMode stops model servers
  (`~/services/scripts/game-start.sh`); a model beside a game crashed the
  driver once. Never make a model always-on on the 3090. Long GPU jobs
  (training, bulk embedding) must check `gamemoded -s` and free VRAM, and
  yield. Do not start a multi-hour 3090 job in the daytime without the
  owner's yes.
- **780M iGPU (`:11435`) belongs to Jessica.** Do not load anything else on it.
- **Jessica's services**: never `restart blazend.target`, never restart
  `blazend-audio-in`. Restart only the unit you changed, as stop, sleep 3, start.
- **Privacy**: sources marked private (Jessica's memory, heard speech,
  `~/Documents`, the NAS) never go to a cloud model. Training data never
  leaves paul and rachel. Never print, log or commit secrets; show only
  "set / length / prefix". Do not read `~/.config/blazen/secrets.env`,
  settings files, `.mcp.json` or `~/.claude.json`.
- **Claude API budget**: $200/month, about $2/day, enforced by the spend
  ledger (`llm_gate.routing.cloud_budget`, `~/.local/share/blazen/cloud-spend.jsonl`).
  Every cloud call you add goes through the ledger.
- **Git**: commit only when the owner asks; never push without his explicit
  word for that push; never force-push. `reasume.sh` and
  `__claude_resume.sh` are his untracked files; leave them.
- **Backups**: `~/dev` and `~/Documents` flows are additive. Never add
  `--delete` or `forget` to them. Do not write to `/data` or any drive
  without asking, apart from the paths a task names.
- **Do not reboot paul.** Do not change `configs/system.yaml` defaults.
- Repo rules are in `CLAUDE.md` and `AGENTS.md` (read both). The ones that
  bite: read a file before editing it; minimal diffs; never weaken a failing
  test; `make test-fast` must be green before you call anything done; every
  new YAML key needs a default in `configs/` and an entry in
  `docs/07-CONFIGURATION.md`; plan mode before changing model selection or
  the voice pipeline; no model weights or venvs in git.

## The repo and how it is deployed

- Repo: `~/dev/blazen_os` (GitHub `Marysia-Software-Limited/BlazenOS`, branch
  `main`). Jessica's Python lives under `rpi5/src/blazend/domains/<domain>/`.
- **llm-gate** (since 2026-12-23): `domains/llm-gate`, a git submodule
  (github.com/berecik/llm-gate, **public**, AGPL), package
  `domains/llm-gate/src/llm_gate/`, installed editable in the venv. After a
  clone: `git submodule update --init`. Its own checks (`ruff`, `mypy`,
  `pytest`) and docs (`domains/llm-gate/docs/`). Nothing private goes into it;
  commit there, then commit the new pointer in blazen_os; every push to it
  needs the owner's word.
  - Gateway: `llm_gate/gateway/` (`server.py`, `passthrough.py`,
    `anthropic.py`, `owner_doors.py`; command `llm-gate`). Formerly
    `ai_orchestrator/adapters/rpi5/gateway/`.
  - Model chain: `llm_gate/routing/model_router.py`; budget:
    `llm_gate/routing/cloud_budget.py` (formerly `ai_orchestrator/core/`).
  - Backends: `llm_gate/llm/{anthropic_llm,openai,mesh_openai,ollama,localllm,ports}.py`
    (formerly `assistant/…` and `local_ai/`).
  - RAG: `llm_gate/knowledge/{sources,chunker,code_chunker,secrets,compute_pool,
    knowledge,store,embed,system_state,manifest,gitmeta,tuning,cli}.py`
    (command `llm-gate-rag`; formerly `domains/knowledge/`, `blazen-rag`).
  - blazen's wiring: `rpi5/src/blazend/llm_gate_host.py` (blazen's config
    loader and directories for the package; `python -m blazend.llm_gate_host
    rag|owner …` runs a package CLI with them).
  - Owner notices: `llm_gate/owner/{notify,cli}.py` (command
    `llm-gate-owner`; `scripts/jessica` wraps it; formerly
    `systems/adapters/rpi5/{notify,jessica_cli}.py`).
  - Design docs: `docs/22-KNOWLEDGE-RAG.md`, `docs/23-OWNER-NOTICES.md` (what
    is specific to Jessica and paul) and the package's own docs.
- Nightly learning stays in blazen: `ai_orchestrator/adapters/rpi5/learning/`.
- Config defaults: `configs/{llm,rag,notify,mesh,learning}.yaml` (blazen's
  complete files; the package reads them through `BLAZEN_CONFIG_ROOT`). paul's overrides:
  `~/.config/blazen/*.yaml` (back a file up before editing it:
  `cp x.yaml x.yaml.bak-YYYYMMDD-topic`).
- Tests: blazen's in `rpi5/tests/unit/` (`test_assistant.py`,
  `test_backend_registry.py`, ...); the gateway, knowledge and router tests
  (formerly `test_gateway_*`, `test_knowledge_*`, `test_model_router.py`) are
  in `domains/llm-gate/tests/`. Gate: `make test-fast` (it runs
  `make llm-gate-check`, the submodule's own ruff, mypy and pytest).
- Live copy on paul: `~/.local/share/blazen/` (user systemd units
  `blazend-llm-gateway`, `blazend-brain`, timers `blazen-rag-index-hourly`,
  `blazen-rag-index-nightly` 03:00, `blazend-self-improve` 02:00). Deploy:

  ```bash
  rsync -a --delete --exclude __pycache__ rpi5/src/blazend/ ~/.local/share/blazen/blazend/
  cp configs/<changed>.yaml ~/.local/share/blazen/defaults/
  systemctl --user stop blazend-llm-gateway; sleep 3; systemctl --user start blazend-llm-gateway
  ```

  After the switch to llm-gate, paul's venv carries the package installed
  editable from the submodule checkout, so a change under `domains/llm-gate`
  needs no rsync, only the restart of the unit that uses it.

- RAG CLI on paul (once the switch to the package is deployed there; until
  then the deployed copy still has the old module
  `blazend.domains.knowledge.adapters.rpi5`):

  ```bash
  cd ~/.local/share/blazen && BLAZEN_DATA_DIR=$PWD/data \
    BLAZEN_CONFIG_ROOT=$PWD/defaults:$HOME/.config/blazen \
    BLAZEN_MESH=$HOME/.config/blazen/mesh.yaml PYTHONPATH=$PWD \
    venv/bin/python -m blazend.llm_gate_host rag {plan,index,search,status,collect}
  ```

  `plan` walks every source including the NAS and takes minutes; run it in
  the background. To test dev code, run from `/tmp` with `PYTHONPATH` set to
  the repo's `rpi5/src`, or the deployed copy shadows it.

## What runs today (ports)

| Port | Where | What | State |
|---|---|---|---|
| 18100 | paul, all addresses, Bearer token | the gateway (llm-gate since 2026-12-23): `/v1/chat/completions` (models `jessica-chat`, `paul-rag`), `/v1/rag/search`, `/mcp` (tool `search_knowledge`, shareable sources only) | live |
| 11500 | paul, no token | gateway's Ollama-protocol door; private sources only for `private_from` networks | live |
| 11434 / 11435 | paul | Ollama on the 3090 / on the 780M (Jessica) | live |
| 18080 | paul | `jessica-bocian` (Jessica's command model) | live |
| 12000 | paul | socket-activated coding model, backend 127.0.0.1:12001 (`vllm-fast`, Qwen3-Coder-30B, 32K context); stops after 10 idle minutes | live, being replaced, see T01 |
| 12082 | paul | `claude-proxy` (Anthropic to OpenAI translation, third-party repo), binds 0.0.0.0 without auth | up, but its upstream is missing |
| 4000 | paul | LiteLLM router | venv rebuilt, no unit yet |
| 12000 / 4000 / 12082 | rachel | llama-server (crash-looping, model file gone) / LiteLLM / claude-proxy | see T01 |
| 11434 | rachel | Ollama 0.40.25 (bge-m3 embeddings, Bielik 11B) | live |

The gateway's allowed callers (`gateway.allow_from` on paul): loopback, LAN
192.168.50.0/24, Thunderbolt 10.42.42.0/24, tailnet 100.64.0.0/10.

Current model chains on paul (`~/.config/blazen/llm.yaml`):
`open_qa: claude, gpt-5.5, rachel-bielik-11b-tb, rachel-bielik-11b, bocian-s, ollama-11b`;
`code: claude-ide, gpt-5.5, rachel-bielik-11b-tb, rachel-bielik-11b, bocian-s`.
The `code` chain has **no local coding model** and the gateway **ignores
`tools`** in requests, so today it cannot drive a coding agent.

## Knowledge base today

Store `~/.local/share/blazen/rag` (SQLite FTS5 + bge-m3 vectors, hybrid
search, weights tuned nightly). Sources and sizes on 2026-12-23: `dev` 3,212
files / 11,545 chunks; `documents` 6,785 chunks; `nas` 65,383 chunks (128 not
embedded yet); `jessica`, `system` small; **`heard` empty** (bug: files over
512 KB are skipped silently, see T05). Embedding workers: 3090 (when idle,
about 89 chunks/s), rachel over Thunderbolt, 780M.

## Where the owner's projects are

| Place | What | Size |
|---|---|---|
| paul `~/dev` | `blazen_os`, `cityexplorer`, `opencpn-sync`, `climatology_pi`, `ink-term`, plus upstream clones (`redox`, `vllm`, ...) | 9 entries, 206 GB |
| paul `~/great_archer_scripts` | the restore-paul repo (system docs, setup modules) | 1 repo |
| rachel `~/dev` | 66 entries: `_skels` (project skeletons), `django_orm_bridge`, `family_todo`, `das_sar`, `swarm_digital_twin`, `vibe_coding_workstation`, ... | not measured |
| rachel `/Volumes/storage/archive` | the old project archive: 250 entries, 131 git repos within two levels | not measured |
| rachel `/Volumes/archive` | `cityexplorer*` working copies and a restic repo | 103 GB used |
| paul `/data/archive` | 276 entries; looks like a copy of rachel's archive (unverified) | on the HDD |
| paul `/mnt/storage/backup/restic-paul-home` | restic repo with snapshot lines `paul`, `rachel`, `archive` | read-only for you |

The archives are **mixed**: the owner's own projects, client and employer
work (`cityexplorer*`, `ai_account_asssistant_accuris`, `f1r3fly*`,
`arteunite`, ...), book and tutorial code he did not write, upstream clones
(`llama.cpp`, `OpenCPN`, `rustdesk`, `open-webui`, ...), database dumps
(`*.sql`), and at least one private key file (`private_key.pepk`). Nothing
may be indexed or trained on before T02 has classified it.

## Reporting

End every task with a short report in plain language: what you did, what you
verified and how, what failed or was skipped, what is left, and any decision
the owner has to make. State numbers you measured, not numbers you expect.
If a task turns out to be wrong or impossible as written, stop and say so
instead of bending it.

## Iteration 2 — the owner's direction (2026-12-23, afternoon)

Added after the first task files were written. Where this section and an
older task file disagree, this section wins.

**Roles he wants** (his words, tidied):

| Level | Who | Work |
|---|---|---|
| top | Claude Fable 5.2 ("good but really expensive") | planning and supervision |
| middle | Claude Opus 5.6 ("costs but good") | testing, fixing, debugging; calls the local agents |
| base | local agents, fine-tuned on his code and all his projects | processing, preparing, generating new code, easy skills |

**Cascade rule:** after a lower model has run, a higher one supervises its
result; the chain ends at the first level where the supervisor has nothing
to change. Cheap first, expensive only when needed. T11 builds this.

**Resources he wants used**, each for what it is good at: the 3090 (fast,
24 GB), rachel's GPU (96 GB shared, slower), paul's 780M (see below),
Claude Opus and Fable (paid).

**Use rachel whenever it is available** (owner, 2026-12-23): rachel is a
working node, not only a fallback. Routing, embedding, the cascade's deep
tier, batch jobs and training should all take rachel's capacity when it is
reachable (Thunderbolt first, then Tailscale) and carry on without it when
it is not. Probe, do not assume; it is a laptop that sleeps and travels, and
nothing on rachel may depend on paul.

**Logs and history: yes** (answers decision D5). "Use all logs and history
to fine tune my local agents." Sources seen on 2026-12-23, sizes only, not
read: Claude Code session logs (rachel `~/.claude/projects` 673 MB, 22
projects; paul 284 MB, 35 session files), Junie (rachel `~/.junie` 105 MB),
dev_skel's `./ai history` and `.ai/` directories, the gateway's request
log, git history. These logs hold pasted secrets, private documents and
client code: redaction and the manifest's classes apply before anything is
stored as training data, and it all stays on paul and rachel.

**RAG that learns from feedback:** he wants the local knowledge base tuned
by use (which passages helped), not only the generator. T05 and T09 carry it.

**dev_skel second iteration:** "Instead of copy the skels, learn on my code
and templates." See T12.

**The 780M iGPU:** paul's iGPU can address about 49 GB of shared system
memory (2 GB dedicated), so it can load models the 3090 cannot, slowly. It
is also Jessica's card (her command model and embeddings run there), and
paul's RAM is 92 GB with about half in use. Whether coding work may share it
is decision D8; until he answers, the rule "the 780M belongs to Jessica"
stands.

**Claude subscription:** see the README's "Subscription and API key"
section for what was checked and what is allowed.
