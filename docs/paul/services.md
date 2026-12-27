# paul — the model gate: services, ports, restore

What runs so that Jessica, the IDEs and the coding agents get their models, who
can reach it, and how to build it again. State read from the running machines on
**2026-12-23** (T10). How to use it: [`../25-USING-THE-GATE.md`](../25-USING-THE-GATE.md).
The machine as a whole (disks, desktop, backups) is documented in
`~/great_archer_scripts/docs/paul/`; this page does not repeat it.

## 1. Services

| Unit (user unit unless marked) | What | Listens on | Starts |
|---|---|---|---|
| `blazend-llm-gateway` | the gate (llm-gate) | `0.0.0.0:18100` (token), `0.0.0.0:11500` (Ollama protocol, no token) | at login (linger) |
| `blazend-textdoor` | typed commands for Jessica ([`../04-VOICE-PIPELINE.md`](../04-VOICE-PIPELINE.md)); **not enabled yet** (2026-12-27) | port 18110 (full token only), addresses in the site's `textdoor.yaml` | with `blazend.target` once enabled |
| `jessica-bocian` | Bocian-S, Jessica's own model, 780M | `127.0.0.1:18080` | at login |
| `vllm-fast-proxy.socket` → `vllm-fast` | `qwen-fast`, coding, RTX 3090 (llama.cpp in spite of the name) | `0.0.0.0:12000` → `127.0.0.1:12001` | **on any connection**; stops 10 min after the last one |
| `ollama` (system) | bge-m3, Bielik 11B on the 3090 | `*:11434` | at boot, models on demand |
| `ollama-cpu` (system) | the same on the 780M | `127.0.0.1:11435` | at boot |
| `tb-expose@11435.socket` (system) | hands `:11435` to rachel over the cable | `10.42.42.1:11435` | at boot |
| `litellm-router` | name router for the two coding models | `127.0.0.1:4000` | at login |
| `claude-proxy` | older Anthropic translation, replaced by the gate | `127.0.0.1:12082` | at login |
| `blazend-fabric-snapshot` | notes and reminders for the other Jessicas | `0.0.0.0:7475` | **stopped and disabled 2026-12-23** (no auth) |
| `jessica-fleet` | GPU service states | `0.0.0.0:7476` | at login |
| `blazen-rag-index-hourly.timer`, `-nightly.timer` | knowledge index: hourly, and 03:00–07:00 (the nightly one waits for `blazend-self-improve` to end: drop-in `after-learning.conf`) | — | timer |

rachel (LaunchAgents): `com.vibe.llama-big` (`qwen-big`, `*:12000`),
`pl.blazen.ollama` (`*:11434`), `com.vibe.litellm-router` (`*:4000`),
`com.vibe.claude-proxy` (`*:12082`). Weights only on `/Volumes/storage`.

**The live gate runs from this checkout.** Its venv holds `llm-gate` as an
editable install of `domains/llm-gate`, so switching or merging the submodule
changes the gate at its next restart.

Do not probe port 12000 to see whether it is alive: any connection loads 21 GB
into the 3090. `scripts/llm-gate-health` knows this.

## 2. Who can reach what

paul has no host firewall (the INPUT policy accepts); rachel's is off. The gate's
two ports drop callers outside `gateway.allow_from`; the others have only their
bind address. paul also has an address on a second Wi-Fi network,
`192.168.68.1`, which is not in `allow_from`.

| Port | LAN | Tailscale | Cable | `192.168.68.x` | Protection |
|---|---|---|---|---|---|
| paul 18100 | yes | yes | yes | no | token |
| paul 11500 | yes | yes | yes | no | address only; private passages for the LAN, the cable, paul and rachel |
| paul 12000 | yes | yes | yes | yes | **none** |
| paul 11434 | yes | yes | yes | yes | **none** (also accepts pull and delete) |
| paul 7475 | yes | yes | yes | yes | **none: serves notes, reminders, the owner's name and voice memos** |
| paul 7476 | yes | yes | yes | yes | none (service states) |
| paul 11435 | no | no | yes | no | bind address |
| paul 18080, 12082, 4000 | no | no | no | no | loopback |
| rachel 12000, 11434, 4000, 12082 | yes | yes | yes | — | **none** |

### Proposed, not applied

Each is the owner's decision. Undo = remove the drop-in, reload, restart.

**7475, the notes.** Peers pull it over the LAN and Tailscale, and it has no
notion of a caller. The owner had it stopped and disabled on 2026-12-23; it stays
off until it checks a token:

```sh
systemctl --user disable --now blazend-fabric-snapshot.service
```

**12000, the 3090 model.** Keep loopback, the cable and Tailscale (rachel's
router uses the last two):

```sh
systemctl --user edit vllm-fast-proxy.socket
#   [Socket]
#   ListenStream=
#   ListenStream=127.0.0.1:12000
#   ListenStream=10.42.42.1:12000
#   ListenStream=100.87.206.37:12000
#   FreeBind=yes
systemctl --user stop vllm-fast-proxy.service
systemctl --user restart vllm-fast-proxy.socket
```

**11434, Ollama.** Loopback, plus the cable through the existing `tb-expose`:

```sh
sudoedit /etc/systemd/system/ollama.service.d/override.conf   # OLLAMA_HOST=127.0.0.1:11434
sudo systemctl daemon-reload && sudo systemctl restart ollama
sudo systemctl enable --now tb-expose@11434.socket            # only if rachel uses it
```

**rachel 4000 and 12082.** Used on rachel itself: `--host 127.0.0.1` in the two
LaunchAgents (for the proxy, its host setting), then
`launchctl kickstart -k gui/$(id -u)/com.vibe.litellm-router` (and `claude-proxy`).

**rachel 12000 and 11434** must stay reachable from paul on two addresses, and
both programs bind one address or all. llama-server can ask for a key:
`--api-key-file` in `run-big.sh`, and `token_env: <VARIABLE>` on `qwen-big` in
`mesh.yaml` (rachel's own LiteLLM entry needs the key too). Ollama has no such
option; macOS `pf` would have to limit it.

## 3. Is it all right?

```sh
scripts/llm-gate-health                       # ten lines; exit 1 = something needs you
scripts/llm-gate-health --json
scripts/llm-gate-health --sentence --lang pl  # one sentence to say aloud
```

It needs an llm-gate that has the `health` command (branch `ops`, 2026-12-23).
Add to `~/.config/blazen/llm.yaml` what it should insist on:

```yaml
health:
  mounts: [/data]
  units: [blazend-llm-gateway.service, jessica-bocian.service,
          vllm-fast-proxy.socket, blazen-rag-index-nightly.timer]
```

`~/services/scripts/health-check.sh` is out of date: it asks for a model that is
gone and wakes the 3090.

## 4. Token and keys

One file, `~/.config/blazen/secrets.env`, mode 600. The gateway unit reads it as
an `EnvironmentFile`; `llm-gate code` reads the token from it (`agent.yaml
token_file`). Names: [`site/secrets.env.example`](site/secrets.env.example).
Copies of the gate token are in the client configurations: jessica-ts, the
JetBrains IDEs, Claude Code, rachel.

**Change the token without breaking the clients** (needs the `ops` work deployed):

```sh
cd ~/.config/blazen
( umask 077; f=secrets.env; cp -p $f $f.before-rotation
  old=$(sed -n 's/^BLAZEN_GATEWAY_TOKEN=//p' $f.before-rotation)
  { grep -vE '^BLAZEN_GATEWAY_TOKEN(_PREVIOUS)?=' $f.before-rotation
    printf 'BLAZEN_GATEWAY_TOKEN_PREVIOUS=%s\nBLAZEN_GATEWAY_TOKEN=%s\n' "$old" "$(openssl rand -hex 32)"
  } > $f )
systemctl --user restart blazend-llm-gateway
journalctl --user -u blazend-llm-gateway -f | grep 'previous token'   # who still has the old one
```

Both tokens work. Update the clients one at a time; when no line has appeared for
a day, delete the `_PREVIOUS` line and `secrets.env.before-rotation`, and restart.

**A token for cloud agents and for the Pi.** `BLAZEN_GATEWAY_TOKEN_SHAREABLE`
opens the same doors but never gives a private passage, not even with
`include_private`. The trade-off for jessica-ts: with it, a question about the
owner's notes is not answered from paul's private sources.

## 5. Restore from nothing

On a machine that already has the system, the NVIDIA and Vulkan drivers, Ollama
and Tailscale (that part is `~/great_archer_scripts`):

1. **Code.** `git clone --recurse-submodules` of this repository into
   `~/dev/blazen_os`.
2. **Secrets.** Write `~/.config/blazen/secrets.env` from the example; `chmod 600`.
   Keys come from the Anthropic and OpenAI consoles, the token from
   `openssl rand -hex 32`.
3. **Installer.** `installer/install.sh --mode desktop --profile cuda` makes the
   venv, the units and default configs. It **overwrites** `llm.yaml`, `asr.yaml`
   and `mesh.yaml` in `~/.config/blazen`, so it comes before step 4, and on a
   working machine those three need a copy first.
4. **Site configuration.** Copy [`site/`](site/)`*.yaml` to `~/.config/blazen/`.
   Set `git_authors` in `rag.yaml` (the template has a placeholder). Check the
   addresses in `mesh.yaml` and in `llm.yaml gateway`: Tailscale gives a new
   machine a new one.
5. **What the installer leaves out.**
   `~/.local/share/blazen/venv/bin/pip install -e 'domains/llm-gate[cloud]'`
   (the Anthropic SDK), and [`site/jessica-bocian.service`](site/jessica-bocian.service)
   into `~/.config/systemd/user/`.
6. **Models.** `scripts/fetch-paul-models.sh paul` (32 GB), on rachel
   `… rachel` (60 GB, onto `/Volumes/storage`); `ollama pull bge-m3` and
   `ollama pull SpeakLeash/bielik-11b-v2.3-instruct:Q8_0`. Then `… check`
   compares everything with the recorded hashes.
7. **Model servers.** Bocian: llama.cpp at commit
   `c873d177e151c955207439730fa5b6664d7ad5e0` with `nvfp4_act_sat.patch`
   (`-DGGML_VULKAN=ON -DCMAKE_BUILD_TYPE=Release`, in `~/src/llama.cpp-bocian`).
   3090: llama.cpp release `b13649` for CUDA 12 in `~/services/llama-cuda/b13649`
   with the link `current`, `run-fast.sh`, and the `vllm-fast*` units with their
   two drop-ins, from `~/dev/vibe_coding_workstation` on rachel (`paul/`).
8. **Start**, in this order:
   `systemctl --user enable --now jessica-bocian vllm-fast-proxy.socket`, then
   `blazend-llm-gateway`, then `scripts/llm-gate-health`.
9. **Knowledge base.** Restore `~/.local/share/blazen/rag` from restic, or build
   it: `llm-gate-rag index` (about 84,000 passages, more than one night), then
   `systemctl --user enable --now blazen-rag-index-hourly.timer blazen-rag-index-nightly.timer`.
   `/data` must be mounted for the `nas` source.
10. **GameMode hooks**: `~/.config/gamemode.ini` with `game-start.sh` and
    `game-end.sh`.

**How far this was checked (2026-12-23).** In an empty home directory: the
installer as a dry run; llm-gate installed into a new venv; the gate started from
`site/` on loopback ports, refused to start without a token, listed its models and
answered through rachel. The hashes match the files on paul. **Not** tried: a
real installer run, the llama.cpp builds, any unit on another machine.

**Gaps**

* **Bocian cannot be downloaded again from what is written down**: the address and
  revision of its files, and of the patch, are recorded nowhere. Until they are,
  `~/models/bocian-gguf` in the restic backup is the only copy.
* **`~/dev/vibe_coding_workstation` exists only on rachel**, has no git remote and
  19 uncommitted changes. It holds the 3090 and LiteLLM files.
* `~/great_archer_scripts` still restores the vLLM version of `vllm-fast`. It
  needs: the drop-ins `qwen4-llama.conf` and `gpu-condition.conf`, `run-fast.sh`,
  `litellm-router.service`, `jessica-bocian.service`, and a pointer to this page.
* The installer does not pin `faster-whisper-large-v3-turbo` to a revision.
* `site/` is a copy made by hand. After changing `~/.config/blazen`, copy again.

## 6. When things collide

| Event | What happens |
|---|---|
| A game starts (GameMode) | the hook stops port 12000 and unloads the 3090's Ollama models. A coding answer in progress ends with an error event; the next request goes to rachel |
| … during bulk embedding | the pool notices within about 5 s and leaves the 3090; the rest is done elsewhere or next time (since the `ops` work; before it, up to 2048 passages went on and could reload the model beside the game) |
| Embedding and `qwen-fast` together | the model holds over 12 GB, so the 3090 counts as busy and embedding stays off it |
| A coding request while Jessica answers | no shared lock; Jessica's model is on the 780M, coding on the 3090 or rachel |
| rachel falls asleep mid-answer | the stream ends with an error after 300 s of silence; nothing is replayed. Before the first byte: refused at once, or 3 s, then paul's 3090 |
| `/Volumes/storage` not mounted | `run-big.sh` waits quietly; the gate uses paul's 3090 |
| `/data` not mounted | the `nas` passages stay in the index, with a warning (since the `ops` work; **before it, a nightly run removed them all**) |
| paul restarts | user units come back by themselves (linger) |

Training on the 3090 has no guard of its own yet: it counts as a foreign process
above 12 GB for embedding, but a coding request on port 12000 would still try to
load beside it. Stop `vllm-fast-proxy.socket` first, as the game hook does.
