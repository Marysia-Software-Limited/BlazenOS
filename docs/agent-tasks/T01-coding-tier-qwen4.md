# T01 — Finish the local coding tier (Qwen4 on rachel and paul)

Read `00-CONTEXT.md` first. This task continues work that was stopped
half-way on 2026-12-23; nothing was switched over yet.

## Why

The owner's "distributed vibe coding" setup from September broke: rachel's
big-model server crash-loops because its GLM-4.5-Air file is gone, and paul's
`claude-proxy` points at a LiteLLM router that never existed on paul. The fix
chosen: one modern model on both machines, routed from paul.

| Tier | Machine | Model file | Server |
|---|---|---|---|
| deep (`qwen-big`) | rachel | Qwen4-35B-A3B **Q8_0** | llama-server :12000 (Homebrew llama.cpp 1.2.0, knows `qwen4exp`) |
| fast (`qwen-fast`) | paul 3090 | Qwen4-35B-A3B **UD-IQ4_XS** | llama-server behind the existing socket on :12000 |

Qwen4-35B-A3B is Apache-2.0, December 2026, 35B MoE with 3B active plus a 20B
n-gram table that can stay on disk. One independent benchmark (18 coding
tasks, 4-bit) scored it 99.9/100; treat that as a lead, not proof.

## State left behind (verify each)

- Downloads, pinned to revision `3260a77d6f04ad2a5b227b1915b6a1d148140fad`
  of `unsloth/Qwen4-35B-A3B-GGUF`, resumable and sha256-checked by
  `~/services/staged-qwen4/fetch.sh` (rename `.part` only on a good hash):
  - rachel: `/Volumes/storage/models/gguf/qwen4-35b-a3b/` (two Q8_0 parts,
    38.2 GB + 21.8 GB), log `/tmp/vibe-fetch.log` (ends with `DONE rc=0`).
  - paul: `~/models/gguf/qwen4-35b-a3b/` (two UD-IQ4_XS parts, 20.5 GB +
    11.5 GB), list in `~/services/staged-qwen4/paul-list`.
  If a download died, rerun the same script; it resumes.
- paul `~/services/llama-cuda/dl/`: llama.cpp `b13649` CUDA 12.8 tarballs.
  Expected sha256: `llama-…` `5bba26154333cf120bcd2072881c62a5c0945a2d3f88308124df5adff1a09595`,
  `cudart-…` `46fbc70d27921b76d29a6c12e0fb21b30b323ea37c0f1df104d8dae72cf06578`.
  Not unpacked. Unpack to `~/services/llama-cuda/b13649/`, symlink `current`.
- paul `~/services/litellm-router/.venv`: rebuilt for Linux (litellm 1.99.0);
  the unusable macOS copy is `.venv-mac-copy` (delete it once the new one works).
- Drafts in `~/services/staged-qwen4/`, **untested**: `run-fast.sh` (3090
  launcher), `qwen4-llama.conf` (drop-in that swaps `vllm-fast.service`'s
  ExecStart), `router.yaml` and `litellm-router.service` for paul. Flags such
  as `--load-mode`, `--lazy-mode`, `--kv-unified` came from articles written
  for other builds: check each against `llama-server --help` of the build you
  run before trusting it.
- The old path is intact: `vllm-fast.service` + Qwen3-Coder-30B AWQ in the HF
  cache. Rollback must stay one step (remove the drop-in, `daemon-reload`).

## What to do

1. **paul, fast tier.** Before touching the service, run the launcher by
   hand on a spare port (`PORT=12011`) while GameMode is inactive and the
   3090 is otherwise idle. Find the largest context that keeps at least
   1.5 GB of VRAM free with the desktop running (start at 131072, step down);
   measure decode speed, 32K-prompt prefill time and time to first token on a
   cached follow-up; confirm native tool calls (`tools` in, `tool_calls` out)
   and that thinking lands in `reasoning_content`. Then install the drop-in,
   keep `ExecStartPre` (evicts Ollama models), `ExecStartPost` (readiness
   wait), `StopWhenUnneeded` and the GameMode hooks working, and prove:
   cold start through the socket, idle stop after 10 minutes frees VRAM,
   `game-start.sh` stops it. The RAG's `nvidia_busy` treats a foreign process
   holding 12 GiB or more as "busy", so bulk embedding will wait while the
   coding model is loaded: confirm that still behaves.
2. **rachel, deep tier.** Point `~/Library/LaunchAgents/com.vibe.llama-big.plist`
   at the Q8_0 file on `/Volumes/storage` (back the plist up first). Settings
   to start from: 131072 context, Qwen4 thinking sampling (temp 1.0, top-p
   0.95, top-k 20), `--jinja`, alias `qwen-big`. The old plist used temp 0.0
   for GLM; that is wrong for this model. Make the agent wait for the volume
   instead of crash-looping when it is not mounted (today's crash loop wrote a
   156 MB error log: truncate it, and stop the loop from recurring). Measure
   memory, decode speed, prefill. The owner uses this laptop: report resident
   memory honestly and consider `--sleep-idle-seconds` so the model unloads
   when unused.
3. **Routing.** On paul, install the LiteLLM unit (bind 127.0.0.1): `qwen-big`
   tries rachel over Thunderbolt, then Tailscale, then falls back to
   `qwen-fast`. Point paul's `claude-proxy` at it and set `HOST=127.0.0.1` in
   its `.env` unless the owner wants it on the LAN (it has no auth; ask).
   Update rachel's own router so `qwen-fast` still reaches paul. Prove the
   fallback by stopping rachel's server and sending a `qwen-big` request.
4. **End to end.** Run one real coding task through Claude Code against the
   proxy (`ANTHROPIC_BASE_URL=http://127.0.0.1:12082`), in a scratch checkout
   under `_test_projects/`: a multi-file change with tests. Record whether
   tool calls stayed well-formed over a long session.
5. **Docs.** Update the runbook in rachel's `~/dev/vibe_coding_workstation`
   (it is the source for both machines' service files; keep it the source)
   and `~/great_archer_scripts/docs/paul/services.md`. Do not commit; list
   the changed files.

T03 and T04 later replace LiteLLM and `claude-proxy` with the gateway. Keep
this task small: get the tier working and measured, do not redesign.

## Done when

Both tiers answer with measured numbers in the report; fallback proven;
GameMode and idle-stop proven; rollback step written down; no always-on
model on the 3090; nothing on rachel's internal disk.
