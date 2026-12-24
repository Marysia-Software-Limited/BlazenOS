# Claude Code Rules — `blazen_os`

This file is the entrypoint Claude Code loads automatically for this project.
[`AGENTS.md`](AGENTS.md) is the cross-agent baseline that applies to every
LLM harness (Claude, Codex, Junie, etc.); read it too. This file adds
Claude-only operational notes.

When `AGENTS.md` and this file disagree, prefer the **most restrictive**
guidance unless the user explicitly overrides it. When in doubt, ask.

## 1. Where to look

`docs/00-INDEX.md` maps the documentation; read the docs the task touches.
`docs/17-MOBILE-MONOREPO.md` is the monorepo map (Pi 5 + Android + iOS),
`README.md` the user-facing overview.

When working inside `android/` or `ios/`, also load that surface's own
`README.md`, `AGENTS.md`, `CLAUDE.md`, and `docs/architecture.md`.

Whenever the user says "rules changed" or you modify a doc, refresh these.

## 2. Project Snapshot

- **One-line:** monorepo for the **Jessica** voice-first assistant —
  Raspberry Pi 5 appliance ([`rpi5/`](rpi5/)), native Android
  ([`android/`](android/)), native iOS ([`ios/`](ios/)), and a shared
  Rust core ([`domains/jessica-core`](domains/jessica-core/),
  [`domains/jessica-ffi`](domains/jessica-ffi/), [`domains/jessica-wake`](domains/jessica-wake/), [`domains/blazend-ipc`](domains/blazend-ipc/),
  [`domains/blazend-fabric`](domains/blazend-fabric/)). Pi 5 is **16 GB
  reference**, 8 GB supported secondary; optional Hailo accelerator on
  the LLM path. Fully on-device ML across all three surfaces. SSH on
  the Pi is **on by default** (pubkey-only, no shipped credential). See
  [`docs/17-MOBILE-MONOREPO.md`](docs/17-MOBILE-MONOREPO.md).
- **Phase:** see [`docs/10-ROADMAP.md`](docs/10-ROADMAP.md) for milestone
  status (M0 done; M1 image built, QEMU boot blocked). The mobile trees
  ship Kotlin and Swift placeholders that exercise the shared Rust API
  contract; no signed mobile builds yet.
- **Monorepo layout (current, 2026-06-29):** the codebase is organized
  **by capability domain** — a domain is a **portable core library at the
  repo root** plus **per-platform adapters**. The repo root holds
  **`domains/`** (the shared Rust cores common to all three platforms:
  `blazend-ipc`, `blazend-fabric`, `jessica-core`, `jessica-ffi`,
  `jessica-wake` (wake-word pipeline, Pi + Android); the
  Python root libraries; and, since 2026-12-23, the **`domains/llm-gate`**
  git submodule — the public **llm-gate** package `llm_gate`: LLM gateway,
  knowledge base (RAG), model routing, Claude spend ledger, LLM backends,
  owner notices — see rule 6.10),
  `configs/` (shared contract + appliance config), `docs/`, `scripts/`.
  The **Raspberry Pi 5 appliance** under **`rpi5/`** holds only Pi
  adapters: Python at `rpi5/src/blazend/domains/<domain>/`, Rust at
  `rpi5/<domain>/<crate>` (`voice-input`, `voice-output`,
  `ai-orchestrator`, `systems`) whose Cargo workspace manifest stays at
  `rpi5/crates/Cargo.toml`, plus `rpi5/stage-blazen`, `rpi5/tests`. The
  `android/` and `ios/` trees consume `domains/` + `configs/`. Only
  platform-specific code lives under a platform dir; device-independent
  code is a shared root library. Canonical + full tree:
  [`docs/19-DOMAIN-ARCHITECTURE.md`](docs/19-DOMAIN-ARCHITECTURE.md),
  [`docs/14-RUST-PYTHON-SPLIT.md`](docs/14-RUST-PYTHON-SPLIT.md) §4,
  [`docs/17-MOBILE-MONOREPO.md`](docs/17-MOBILE-MONOREPO.md).
- **Things that must always be true:**
  1. The system is usable with **zero peripherals beyond a USB mic + speaker**.
     If a change forces a keyboard/monitor for daily use, reject it.
  2. ML inference runs **on-device**. No outbound calls to cloud LLMs/ASRs
     during normal operation. (Telemetry off by default; opt-in only.)
     **Owner opt-in (2026-12-21):** paul's LLM gateway may answer *plain
     conversation* with Claude → ChatGPT before Bocian, for every client;
     commands, ASR, wake, TTS and nightly learning stay on-device, with an
     on-device fallback everywhere. **Extended 2026-12-22:** shareable RAG
     passages (code, docs, system state — never private sources) may ride
     along with a cloud question, and the nightly learning ends with ONE Claude
     batch over the day's history of what was said *to* Jessica (the digest of
     everything heard is made locally, without quotes); every Claude call is
     metered against the owner's budget (`llm.yaml budget`, $200/month). The
     gateway also serves the owner's IDEs (model `paul-rag`, MCP
     `search_knowledge` — shareable passages only — and a tokenless Ollama port
     that serves private sources only to the owner's own networks,
     `private_from`: paul, its LAN, rachel), under its own daily cap
     (`budget.ide_daily_usd`). See
     [`docs/product/08-PRIVACY-AND-CLOUD.md`](docs/product/08-PRIVACY-AND-CLOUD.md)
     and [`docs/22-KNOWLEDGE-RAG.md`](docs/22-KNOWLEDGE-RAG.md).
  3. SSH is **on by default** — pubkey-only, fail-closed (no key/password
     ships; the operator provisions a key). It complements the voice path;
     it is not the daily-use surface. See
     [`docs/06-SSH-BOOTSTRAP.md`](docs/06-SSH-BOOTSTRAP.md).
  4. The **CPU path is the contract**. Any feature relying on the optional
     Hailo accelerator must degrade gracefully to CPU. The accelerator is
     a strict-improvement path, never a precondition. See
     [`docs/12-ML-ACCELERATOR.md`](docs/12-ML-ACCELERATOR.md).
  5. **Polish-only at runtime; English deferred but retained as assets.**
     The appliance currently ships **Polish-only** (`languages.enabled: [pl]`,
     `asr.language: pl`) for daily Polish use and on-device testing. English
     parity is **deferred, not deleted**: the EN assets — TTS voice, wake
     models, EN intent triggers, the EN engine path and scenarios — stay in the
     tree and keep their tests green, so re-enabling EN is a config flip
     (`enabled: [pl, en]`, `asr.language: auto`), not a rebuild. New work keeps
     PL + EN **assets** in parity (retain the EN counterpart in configs/code)
     even though only PL is enabled at runtime. Polish leads everywhere
     (default, first-listed, examples-first). See
     [`docs/13-LANGUAGES.md`](docs/13-LANGUAGES.md) (Decision 2026-06-27).
     **Owner decision 2026-12-23:** a site may run bilingual
     (`languages.enabled: [pl, en]`, as paul does); there the voice switch
     ("speak English" / "mów po polsku") changes what Jessica speaks *and*
     listens in. The shipped default stays Polish-only.
  6. **Python and Rust are the two implementation languages for the
     Pi 5 surface.** Hot loops, audio I/O, wake word, TTS, watchdog
     and the IPC wire are **Rust**. Orchestrator, ASR, LLM, bootstrap
     and config are **Python**. No third language enters the Pi 5
     stack. Cross-language calls go through the IPC contract, never
     through FFI inside a Pi 5 component. See
     [`docs/14-RUST-PYTHON-SPLIT.md`](docs/14-RUST-PYTHON-SPLIT.md).
  7. **Native per platform on mobile.** [`android/`](android/) is
     Kotlin + Compose; [`ios/`](ios/) is Swift + SwiftUI. They share
     business logic via the Rust mobile core
     ([`domains/jessica-core`](domains/jessica-core/) +
     [`domains/jessica-ffi`](domains/jessica-ffi/)), and ML is the OS's
     job (Apple Speech / Foundation Models on iOS, Google Speech /
     Gemini Nano on Android). See
     [`docs/17-MOBILE-MONOREPO.md`](docs/17-MOBILE-MONOREPO.md) and
     [`docs/product/09-MOBILE-PLATFORM-DECISION.md`](docs/product/09-MOBILE-PLATFORM-DECISION.md).

## 3. Mandatory Test Artifact Location

Any generated test projects, audio fixtures, or scratch builds go under
`rpi5/tests/fixtures/` or `_test_projects/` (gitignored). **Never** scatter test
artifacts across the repo.

## 4. Default Maintenance Workflow ("let do maintenance")

1. `make test-fast` — runs `make lint` (ruff + mypy-strict on Python,
   rustfmt `--check` + clippy `-D warnings` on both Rust workspaces) and then
   Tier 0 (unit) + Tier 1 (component integration with mocked audio/LLM).
   Should be <60 s on a developer laptop. A lint failure fails the gate before
   any test runs — fix the format/type drift, don't bypass it. `make lint`
   alone is the fast hygiene-only check.
2. `make test-vm` — runs Tier 2-3 in QEMU (boots image, plays synthetic
   audio, asserts on transcripts and TTS output). 5-15 min depending on
   model sizes.
3. Investigate every failure with **surgical** fixes — never weaken or skip
   a failing scenario without an explicit "skip with reason" annotation.
4. Re-run until green.
5. Only **after** the test pyramid is green, sync the docs:
   - `README.md`, `AGENTS.md`, this file
   - `docs/*.md` for any behaviour change
   - `configs/*.yaml` defaults if the contract changed
   - `rpi5/tests/scenarios/*.yaml` if expected behaviour shifted

For long-running maintenance, use `make test-soak` (24-hour run inside the
VM). Surface only the failures.

## 5. Claude Code Operational Notes

1. **Plan before non-trivial edits.** Anything that touches the voice pipeline,
   model selection, or VM image build must go through `EnterPlanMode` first.
2. **Subagents** cost a fresh context each. Use them for genuinely
   independent, sizeable tracks (a wide multi-file investigation, evaluating
   two LLM choices in parallel); do work you can finish in a handful of tool
   calls yourself, and don't use a subagent to re-check your own work.
3. **Confirm before risky actions:** flashing real SD cards, pushing branches,
   force-push, `git reset --hard`, deleting `rpi5/tests/fixtures/audio/` (large
   regen cost), modifying `configs/system.yaml` defaults.
4. **Dev rig.** Linux (`paul`) is the **primary rig for the whole
   monorepo** — Pi 5, Android, iOS sources, Rust core, all docs. `paul`
   is **native Arch Linux** (x86_64, bare metal) with an **NVIDIA RTX
   3090**; it is `192.168.50.102` on the LAN and hosts the GPU services
   the Pi reaches: Ollama/Bielik (`:11434`) and the remote whisper
   `blazen-whisper.service` (faster-whisper large-v3, `:8090`) that
   `blazend-asr` can offload far-field transcription to. aarch64 QEMU is
   still **TCG-only** (KVM can't accelerate a foreign arch → `make run-vm`
   is slow and the full Pi boot is blocked, see `docs/10-ROADMAP.md` M1),
   but USB (mic/HAT) and real-SD flashing attach **directly** — no
   `usbipd-win` / `wsl --mount`. The maintainer's Mac is required only for
   the final iOS xcodebuild / TestFlight cut. See
   [`docs/15-DEV-WORKFLOW.md`](docs/15-DEV-WORKFLOW.md)
   and [`docs/17-MOBILE-MONOREPO.md`](docs/17-MOBILE-MONOREPO.md) §4.

   **If you (Claude) are running on `paul`:** this is your home repo.
   Pi 5 image builds, cross-compile, Tier 2-3 tests, Android gradle
   builds + adb, Rust core changes — all yours. For iOS, you edit
   Swift / project.yml / docs and run `swift test` for `JessicaCore`,
   but flag any task that needs `xcodebuild` as "needs Mac" in the
   summary.

   **If you (Claude) are running on macOS:** drive the final iOS
   build (`xcodebuild`, signing, TestFlight). Everything else is
   already covered by paul; sync via git.
5. **Memory hygiene.** Repo structure is derivable — do not memorize file
   layouts. Persist only genuinely surprising user preferences or
   non-obvious project facts.

## 6. Editing Conventions for Claude

1. Always `Read` a file before editing it.
2. Minimal, surgical diffs. Do not refactor unrelated code.
3. Do not modify upstream-managed files in-place — wrap or override:
   - Raspberry Pi OS Lite base image artifacts (`pi-gen` outputs)
   - Whisper / Piper / llama.cpp source trees if vendored
4. Never weaken a failing test. Investigate root causes.
5. Never commit:
   - `models/` (large ML weights — git-lfs only if explicitly enabled)
   - `rpi5/tests/fixtures/audio/*.wav` (regen via `make audio-fixtures`)
   - `_test_projects/`, `.venv/`, `vm-images/*.qcow2`
   - `target/` (Cargo build output)
6. Update `AGENTS.md` and this file together when cross-agent rules change.
7. **Language choice for new code:**
   - **Pi 5 surface:** check
     [`docs/14-RUST-PYTHON-SPLIT.md`](docs/14-RUST-PYTHON-SPLIT.md) §1
     before adding a new component. If a Rust component needs to do
     "just one Python thing", that's a sign to expose it as a separate
     blazend-* unit and let the IPC contract carry the call.
   - **Mobile surfaces:** any business logic that the Pi 5 also needs,
     or that's worth sharing across iOS+Android, goes into
     `domains/jessica-core/`. UI and ML-glue go in Kotlin
     (`android/`) and Swift (`ios/`). Don't reimplement a Rust crate
     in Kotlin or Swift.
8. **When you add a new IPC event:** add the JSON Schema under
   `configs/_schema/events/` and regenerate types in both languages via
   `make gen-events`. The schema is the source of truth, not the
   hand-written Python or Rust type.
9. **When you add a new FFI function** (`domains/jessica-ffi/`): update
   the matching Kotlin `external fun` in
   `android/core/.../JessicaCoreNative.kt` AND the Swift seam in
   `ios/JessicaCore/Sources/JessicaCore/JessicaFFI.swift` in the same
   commit. The FFI is a three-way contract.
10. **`domains/llm-gate` is a public repository** (github.com/berecik/llm-gate,
    AGPL-3.0-or-later, owner decision 2026-12-23), checked out here as a git
    submodule (`git submodule update --init`). Gateway, knowledge-base,
    routing, spend-ledger, backend and owner-notice code is changed **there**,
    with its own checks (`ruff`, `mypy`, `pytest` in the submodule) and its
    own history; blazen_os then commits the new submodule pointer. Nothing
    private goes into it — no client or employer names, machine names or
    addresses, home paths, tokens or keys, household transcripts or other
    personal data; blazen's values stay in `configs/` and the site config.
    Search the diff for such content before every commit there, and **every
    push to llm-gate needs the owner's word** for that push. Voice-assistant
    code (ASR, wake, TTS, orchestrator, brain, nightly learning) stays in
    blazen_os. See [`docs/19-DOMAIN-ARCHITECTURE.md`](docs/19-DOMAIN-ARCHITECTURE.md).

## 7. Voice-First Sanity Check

Before declaring any feature done, mentally simulate the **blind user
scenario**: user has no screen, no keyboard, just a mic and a speaker.
Can they:

- Wake the system?
- Discover the new feature by asking ("what can you do?")?
- Recover from a misrecognized command?
- Reach SSH-recovery mode by voice if normal voice path breaks?

If any answer is "no" without a written justification in the design doc,
the feature is incomplete.

## 8. Verification Checklist (before declaring task done)

- [ ] `make test-fast` is green (this includes `make lint` — ruff + mypy +
      rustfmt `--check` + clippy; keep it clean rather than bypassing it).
- [ ] `make test-vm` is green for the affected scenarios.
- [ ] Updated docs match new behaviour (1:1 with `configs/` changes).
- [ ] No model weights or build artefacts staged for commit.
- [ ] Cross-agent rules (`AGENTS.md`, this file) agree.
- [ ] Any new YAML config has a default in `configs/` AND a doc entry in
      `docs/07-CONFIGURATION.md`.
- [ ] Any new voice intent has a scenario file in `rpi5/tests/scenarios/`.
- [ ] **PL + EN asset parity (runtime is Polish-only):** runtime ships PL only
      (`languages.enabled: [pl]`), but EN stays retained at the **asset** level —
      every new intent still carries both `pl:` and `en:` triggers; every new
      assistant phrase exists in both languages; every new scenario has its
      PL/EN counterpart (or a documented reason bilingual coverage is N/A — e.g.,
      a fault-injection scenario with no voice content). PL is the surface that
      must actually work end-to-end; EN must merely remain re-enableable by a
      config flip. See [`docs/13-LANGUAGES.md`](docs/13-LANGUAGES.md)
      (Decision 2026-06-27).
- [ ] The voice-first sanity check (§7) is satisfied.
