# blazen_os — Personal assistant for the blind

**Voice-first Linux distribution for Raspberry Pi 5.** The appliance twin of **Jessica**, a voice-first personal assistant designed specifically for **blind and visually impaired users**.

No keyboard, no monitor. The user speaks; Jessica listens, thinks, answers, reads things aloud, drafts replies, takes long-form titled notes and recalls them in context on later questions (on-device semantic memory), surfaces the morning briefing, plays podcasts, integrates with Gemini for deep-research questions, and learns the user's voice over time.

The LLM runs on the Pi 5 CPU by default; an optional Raspberry Pi AI HAT+ (Hailo) accelerates it. The product is **bilingual PL + EN from M1** — Polish-first, English co-equal — and Jessica responds to **"hej Jessico" / "Jess" / "hey Jessica"**. SSH is on by default for administration (pubkey-only; no credential ships — you provision your own key).

> **Jessica and llm-gate:** Jessica is the voice interface; on a household
> hub the models behind her are served by
> [llm-gate](https://github.com/berecik/llm-gate), a public project that was
> split out of this one and is checked out here as the
> [`domains/llm-gate`](domains/llm-gate/) submodule. The gate gives every
> client one endpoint with model routing and failover, the knowledge base
> (RAG), the Claude budget and owner notices, which Jessica speaks. The
> nightly self-improve run uses it too: its health check, its budget line,
> and `llm-gate code --ladder` for the night workshop. All of this is
> optional and off on the appliance, which keeps a working on-device path:
> wake word, ASR, voice commands, TTS and the nightly learning stay on the
> device. See [`docs/22-KNOWLEDGE-RAG.md`](docs/22-KNOWLEDGE-RAG.md),
> [`docs/23-OWNER-NOTICES.md`](docs/23-OWNER-NOTICES.md) and
> [`docs/26-NIGHT-WORKSHOP.md`](docs/26-NIGHT-WORKSHOP.md).

> **Monorepo mobile twins:** native iOS ([`ios/`](ios/), SwiftUI) and
> Android ([`android/`](android/), Jetpack Compose) live alongside the
> Pi 5 appliance in this repo. They share the Rust mobile core
> ([`domains/jessica-core`](domains/jessica-core/),
> [`domains/jessica-ffi`](domains/jessica-ffi/)). The Flutter prototype at
> [`../rachel/`](../rachel/) is a **reference implementation of the
> cross-platform contract**, not the shipping product. See
> [`docs/17-MOBILE-MONOREPO.md`](docs/17-MOBILE-MONOREPO.md) and
> [`docs/product/09-MOBILE-PLATFORM-DECISION.md`](docs/product/09-MOBILE-PLATFORM-DECISION.md).

> **Status:** **M0 done, M1 partial.** Bilingual Python + Rust
> skeleton runs end-to-end. **Linux** (Arch on `paul`) is the primary
> dev rig — handles `make vm-image`, `make rust-aarch64`, and the full
> test pyramid. **macOS** is the secondary inner-loop rig
> (`make dev`, `make test-fast`, `make qemu-smoke`). See
> [`docs/15-DEV-WORKFLOW.md`](docs/15-DEV-WORKFLOW.md) and
> [`docs/10-ROADMAP.md`](docs/10-ROADMAP.md).

> **Target hardware:** Raspberry Pi 5 — **16 GB reference**, 8 GB supported
> secondary. Optional accelerators: AI HAT+ 13T / 26T / 10H. See
> [`docs/02-HARDWARE.md`](docs/02-HARDWARE.md) and
> [`docs/12-ML-ACCELERATOR.md`](docs/12-ML-ACCELERATOR.md).

> **Spoken languages:** Polish is the primary language; English is
> co-equal (parity required). Auto-detection per utterance; voice-pinnable.
> See [`docs/13-LANGUAGES.md`](docs/13-LANGUAGES.md).

> **Implementation languages:** **Python + Rust**. Audio I/O, wake word,
> TTS, watchdog and IPC live in Rust; the orchestrator, ASR, LLM,
> bootstrap and config layer live in Python. The boundary is the IPC
> wire format. See [`docs/14-RUST-PYTHON-SPLIT.md`](docs/14-RUST-PYTHON-SPLIT.md).

---

## TL;DR (PL)

System operacyjny `blazen_os` to zbudowana na Raspberry Pi OS Lite
(Bookworm 64-bit) dystrybucja dla **Raspberry Pi 5**, w której
**całe codzienne UI to głos**, a głównym celem jest pomoc osobom
niewidomym i słabowidzącym:

1. Mikrofon ciągle nasłuchuje słowa wybudzającego (wake word).
2. Po wybudzeniu lokalny model ASR (Whisper przez `faster-whisper`)
   zamienia mowę na tekst.
3. Lokalny LLM (domyślnie **Bielik 4.5B** — polski model SpeakLeash — na
   llama.cpp; bogatszy polski, ~2 tok/s na CPU 8 GB, snappy fallback to
   **Bielik 1.5B**; opcjonalnie wariant `.hef` na akceleratorze Hailo) decyduje
   o intencji i generuje odpowiedź — bez internetu.
4. Lokalny silnik TTS (Piper) odpowiada syntezą mowy.
5. SSH jest **domyślnie włączony** do administracji (np. zmiana sieci
   Wi-Fi, przywrócenie systemu) — tylko z kluczem publicznym, bez żadnych
   wbudowanych haseł: to operator wgrywa własny klucz (fail-closed).

Opcjonalny akcelerator ML (Raspberry Pi AI HAT+, najlepiej **Hailo-10H**)
przyspiesza konwersację LLM-em: **TTFT spada z ~350 ms (CPU) do ~120 ms
(Hailo-10H)** a tempo generacji rośnie z ~12 do ~35 tokenów/s. Cały
kontrakt funkcjonalny działa bez akceleratora — to tylko strict-improvement
ścieżka wydajnościowa, opisana w
[`docs/12-ML-ACCELERATOR.md`](docs/12-ML-ACCELERATOR.md).

Testy wszystkich iteracji odbywają się w **QEMU** (machine `raspi4b` z
mnożnikiem latencji aż upstream QEMU obsłuży `raspi5b`), z syntetyzowanymi
plikami audio jako wejściem i nagrywanym wyjściem TTS jako oczekiwanym
artefaktem. Pozwala to uruchamiać E2E testy w CI bez dostępu do fizycznego
sprzętu. Weryfikacja ścieżki akceleratora wymaga prawdziwego Pi 5 +
AI HAT+ (Tier 4 — patrz [`docs/08-TESTING.md`](docs/08-TESTING.md)).

---

## What you actually get

| Layer | Component | Notes |
|---|---|---|
| Base OS | Raspberry Pi OS Lite 64-bit (Bookworm) | No GUI. Read-only `/usr` (overlayfs) by default. |
| Audio HAL | ALSA + PipeWire | Reference: ReSpeaker 2-Mics Pi HAT V2.0; USB mic fallback. |
| Wake word | [openWakeWord](https://github.com/dscripka/openWakeWord) | Two models loop in parallel: `hey jessica` (EN) + `hej jessico` (PL). |
| ASR | [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | Multilingual `small` default — PL + EN out of the box. |
| VAD | [silero-vad](https://github.com/snakers4/silero-vad) | End-of-utterance detection. |
| LLM (CPU) | [llama.cpp](https://github.com/ggml-org/llama.cpp) | **Bielik 4.5B** Q6_K default (Polish-first, SpeakLeash; built on Qwen2.5 so EN is retained) — richer Polish, ~2 tok/s on 8 GB CPU; **Bielik 1.5B** = snappy fallback (9.6 tok/s). See [docs/05-MODELS.md](docs/05-MODELS.md). |
| LLM (accel) | [HailoRT](https://github.com/hailo-ai/hailort) | Optional `.hef` runtime on AI HAT+ — see [docs/12-ML-ACCELERATOR.md](docs/12-ML-ACCELERATOR.md). |
| TTS | [Piper](https://github.com/rhasspy/piper) | Two voices warm: `pl_PL-darkman-medium` + `en_US-lessac-medium`. <100 ms first audio. |
| Orchestrator | `blazend` (Python systemd service) | See [docs/01-ARCHITECTURE.md](docs/01-ARCHITECTURE.md). |
| LLM gateway, knowledge base (hub) | [llm-gate](domains/llm-gate/) (submodule, Python package `llm_gate`) | The hub's gateway, RAG, model routing, Claude budget and owner notices; off on the appliance. See [docs/22-KNOWLEDGE-RAG.md](docs/22-KNOWLEDGE-RAG.md). |
| Config | YAML under `/etc/blazen/` | Voice-mutable subset + SSH-only subset. Language-tagged intents. |
| Test rig | QEMU `aarch64` + virtual ALSA | See [docs/09-VM-TESTING.md](docs/09-VM-TESTING.md). |

---

## Repository layout

Monorepo: the **shared core** (common to iOS, Android and the Pi 5
appliance) lives at the top level; the **Raspberry Pi 5 appliance** is a
self-contained project under `rpi5/`.

```
blazen_os/
├── README.md                # this file
├── CLAUDE.md                # entrypoint for Claude Code
├── AGENTS.md                # cross-agent baseline (Codex, Junie, etc.)
├── Makefile                 # root: cross-host git sync + build/test orchestration
├── rust-toolchain.toml      # pins Rust channel for reproducibility
├── docs/                    # design docs (incl. docs/product/ — shared spec)
├── configs/                 # SHARED contract + appliance config (YAML)
│   ├── intents/system.yaml  #   shared intent vocabulary (mobile reads it too)
│   ├── vm/                  #   QEMU/VM-specific configs
│   └── _schema/events/      #   JSON Schemas for IPC events (cross-language contract)
├── scripts/                 # shared tooling: flash, bootstrap, run-vm, mobile FFI build
├── domains/                 # SHARED CORE Cargo workspace — portable domain libs (all 3 platforms)
│   ├── blazend-ipc/         #   IPC wire / event envelope (lib) — contract
│   ├── blazend-fabric/      #   CRDT sync log (lib + appliance binary) — context
│   ├── jessica-core/        #   intent + routing + memory model — mind
│   ├── jessica-ffi/         #   C ABI + JNI over jessica-core (iOS/Android)
│   ├── mesh-registry/ …     #   Python root libraries (mesh, audiobook catalog, context sync)
│   └── llm-gate/            #   git SUBMODULE — public llm-gate: LLM gateway, RAG, routing, spend ledger, owner notices
├── android/                 # ── Native Android app (Kotlin + Jetpack Compose) + domain adapters
├── ios/                     # ── Native iOS app (SwiftUI + JessicaCore Swift Package) + domain adapters
└── rpi5/                    # ── Raspberry Pi 5 APPLIANCE — Pi domain adapters ──
    ├── Makefile             #   forwards to the root orchestrator
    ├── pyproject.toml       #   Python project metadata + tooling
    ├── src/blazend/domains/ #   Python adapters by domain (orchestrator, asr, brain, ...)
    ├── voice-input/         #   Rust adapters: blazend-audio-in, blazend-wake, blazend-audioring
    ├── voice-output/        #   Rust adapters: blazend-audio-out, blazend-tts, blazend-player
    ├── ai-orchestrator/     #   Rust adapter: blazend-nlu
    ├── systems/             #   Rust adapter: blazend-health
    ├── crates/              #   appliance Cargo workspace manifest (members under the dirs above)
    ├── stage-blazen/        #   pi-gen overlay (installs everything into the image)
    └── tests/               #   scenarios, harness, audio fixtures (Tier 0-3)
```

The in-repo `ios/` and `android/` trees consume `domains/` (Rust core via
`jessica-ffi`) and `configs/` (shared contract); they never touch `rpi5/`.

`domains/llm-gate` is a **git submodule** pointing at the public project
[llm-gate](https://github.com/berecik/llm-gate) (AGPL-3.0-or-later). After a
clone run `git submodule update --init` (or clone with `--recurse-submodules`);
`make build` installs it editable into the venv like the other Python root
libraries. Work on the gate happens inside that checkout, with its own checks
and its own public history: nothing private goes into it, and every push to it
needs the owner's word (see `AGENTS.md` §5).

> **Organized by capability domain** (see
> [`docs/19-DOMAIN-ARCHITECTURE.md`](docs/19-DOMAIN-ARCHITECTURE.md)): a domain
> is a **portable core library at the repo root** (`domains/`) plus
> **per-platform adapters** under `rpi5/` / `android/` / `ios/`. Only
> platform-specific code lives under a platform dir.

---

## Quick start (developer machine, no Pi needed)

```bash
make install-deps           # host tools: qemu, python venv, rust toolchain, piper, whisper
make build                  # python venv + cargo build for blazend-* binaries
make models                 # downloads & verifies all local ML models
make dev                    # NEW: runs the full stack on the dev host (no VM, fastest iteration)
make vm-image               # builds blazen_os SD image (qcow2 for QEMU)
make run-vm                 # boots blazen_os in QEMU, exposes SSH on :2222
make test-fast              # cargo test + pytest unit/component (<2 min)
make test                   # full Tier 0..3 pyramid
make test-scenario S=01-wake-word
```

On a real Raspberry Pi 5:

```bash
make flash DEVICE=/dev/disk4    # writes the same image to SD card
# Insert SD, power on. Headless WiFi via wpa_supplicant.conf injected into boot.
# Speak the wake word once the LED indicator turns green.
# (Optional) Connect the Raspberry Pi AI HAT+ via PCIe FFC before powering on
# and blazen_os auto-detects + uses it for the LLM. See docs/12-ML-ACCELERATOR.md.
```

---

## Mobile twins (in this monorepo)

| Tree                       | Purpose                                              |
|----------------------------|------------------------------------------------------|
| [`android/`](android/)     | Native Android app — Kotlin 2.0, Compose, AGP 8.7, minSdk 30, target 35. Two modules: `:app`, `:core`. |
| [`ios/`](ios/)             | Native iOS app — Swift 6.0, SwiftUI strict concurrency, iOS 17.0+, XcodeGen-driven project. Two targets: `Jessica`, `JessicaCore` (Swift Package). |
| [`domains/jessica-core`](domains/jessica-core/) | Shared business logic — intent router, sync log (CRDT), adapter contracts. Pure Rust, no platform deps. |
| [`domains/jessica-ffi`](domains/jessica-ffi/) | C ABI (cbindgen → `jessica_ffi.h` → `JessicaFFI.xcframework`) + JNI (`libjessica_ffi.so`). |

Mobile dev rig is **paul** (Linux) — see
[`docs/15-DEV-WORKFLOW.md`](docs/15-DEV-WORKFLOW.md). iOS final build /
signing / TestFlight still needs a Mac; Android builds end-to-end on
paul.

```bash
cd android/ && make build         # ./gradlew assembleDebug
cd ios/     && make test          # JessicaCoreTests via swift test
```

---

## Where to read next

1. [`docs/01-ARCHITECTURE.md`](docs/01-ARCHITECTURE.md) — high-level diagram + processes.
2. [`docs/02-HARDWARE.md`](docs/02-HARDWARE.md) — exact BOM and tested microphones.
3. [`docs/04-VOICE-PIPELINE.md`](docs/04-VOICE-PIPELINE.md) — wake → ASR → LLM → TTS flow.
4. [`docs/12-ML-ACCELERATOR.md`](docs/12-ML-ACCELERATOR.md) — optional Hailo accelerator for LLM.
5. [`docs/13-LANGUAGES.md`](docs/13-LANGUAGES.md) — PL + EN spoken contract.
6. [`docs/14-RUST-PYTHON-SPLIT.md`](docs/14-RUST-PYTHON-SPLIT.md) — implementation language boundary.
7. [`docs/15-DEV-WORKFLOW.md`](docs/15-DEV-WORKFLOW.md) — paul (Linux) primary rig + monorepo workflow.
8. [`docs/17-MOBILE-MONOREPO.md`](docs/17-MOBILE-MONOREPO.md) — how Pi5, Android, and iOS share the Rust core in this repo.
9. [`docs/product/09-MOBILE-PLATFORM-DECISION.md`](docs/product/09-MOBILE-PLATFORM-DECISION.md) — why native, why shared Rust core.
10. [`docs/10-ROADMAP.md`](docs/10-ROADMAP.md) — milestone plan M0..M10.
11. [`docs/11-CLAUDE-PLAYBOOK.md`](docs/11-CLAUDE-PLAYBOOK.md) — how Claude works on this repo.

---

## License

TBD — likely Apache-2.0 for the orchestrator, with model weights under their
respective upstream licenses (Whisper: MIT, Piper: MIT, Llama 3.2: Llama
Community License, Qwen2.5: Apache-2.0).
