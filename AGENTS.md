# AGENTS.md — `blazen_os` cross-agent baseline

This file is the **canonical operating contract** for any LLM/agent harness
working on `blazen_os` (Claude Code, OpenAI Codex, Junie, Cursor, etc.).
Harness-specific entrypoints (e.g., `CLAUDE.md`) extend this file with
tool-specific operational notes; when they disagree with this file, the
**most restrictive** guidance wins unless the user explicitly overrides.

---

## 1. Product invariants (do not violate)

1. **Voice-only daily UX.** A normal user has no keyboard, no monitor, no
   mouse. **Jessica is designed as a personal assistant for blind and visually impaired persons.** Everything routine — including reading the news, asking a
   question, changing the volume, restarting a service — must be reachable
   by voice.
2. **On-device ML.** No internet round-trip during ASR, intent routing, LLM
   reasoning, or TTS. Optional online tools (e.g., a weather plugin) are
   gated behind explicit user consent and run as separate processes.
   **Owner opt-in (2026-12-21):** paul's LLM gateway may answer *plain
   conversation* with Claude → ChatGPT before Bocian, for every client.
   Voice commands, ASR, wake, TTS and the nightly learning stay on-device,
   and every client keeps a working on-device fallback (CPU path is the
   contract). **Extended 2026-12-22:** shareable RAG passages (code, docs,
   system state — never private sources) may ride along with a cloud
   question, and the nightly learning ends with ONE Claude batch over the
   day's history of what was said *to* Jessica (the digest of everything
   heard is made locally, without quotes); every Claude call is metered
   against the owner's budget (`llm.yaml budget`, $200/month). The gateway
   also serves the owner's IDEs (model `paul-rag`, MCP `search_knowledge` —
   shareable passages only — and a tokenless Ollama port that serves private
   sources only to the owner's own networks, `private_from`: paul, its LAN,
   rachel), under its own daily cap (`budget.ide_daily_usd`). See
   `docs/product/08-PRIVACY-AND-CLOUD.md` and `docs/22-KNOWLEDGE-RAG.md`.
3. **SSH is on by default** — pubkey-only and fail-closed (no key or
   password ships; the operator provisions a key). It complements the voice
   path for advanced admin (e.g., changing Wi-Fi SSID, recovering the image)
   but is not the daily-use surface. See `docs/06-SSH-BOOTSTRAP.md`.
4. **Reproducible image builds.** Any image we ship to a real Pi must be
   buildable from this repo's `make vm-image` / `make pi-image` targets,
   with pinned model checksums.
5. **No regressions in the voice latency budget.** End-to-end (wake → TTS
   first sample) latency budget is documented in
   [`docs/04-VOICE-PIPELINE.md`](docs/04-VOICE-PIPELINE.md). Any change that
   pushes the median over budget is a bug, not an accepted trade-off, until
   explicitly negotiated.
6. **Pi 5 is the only target.** Raspberry Pi 5 **16 GB is the reference**
   platform; 8 GB is a supported secondary target (smaller ASR/LLM
   variants). Older Pis are out of scope. See `docs/02-HARDWARE.md`.
7. **CPU is the LLM contract.** The Hailo accelerator path
   ([`docs/12-ML-ACCELERATOR.md`](docs/12-ML-ACCELERATOR.md)) is an
   optional strict-improvement layer; every feature must work without it.
8. **Polish-first; English co-equal.** The prototype is bilingual from M1
   with Polish as the primary language (default, first-listed); English
   stays parity-required. Every user-facing voice surface ships in both —
   new intents, phrases, and scenarios are incomplete without their EN or
   PL counterpart. See
   [`docs/13-LANGUAGES.md`](docs/13-LANGUAGES.md). The shipped runtime is
   Polish-only; a site may enable both languages (owner decision
   2026-12-23, paul does), and there the voice switch changes what Jessica
   speaks and listens in.
9. **Python + Rust only for the Pi 5 appliance.** Audio I/O, wake word,
   TTS, watchdog and IPC are Rust; orchestrator, ASR, LLM, bootstrap and
   config are Python. New Pi 5 components pick one per the rules in
   [`docs/14-RUST-PYTHON-SPLIT.md`](docs/14-RUST-PYTHON-SPLIT.md). Cross-
   language calls go over the IPC contract, never through inline FFI.
   Shell is permitted for boot/installer scripts; C/C++ only inside
   upstream FFI shims.
10. **Native per platform on mobile.** The Android tree ([`android/`](android/))
    is Kotlin + Jetpack Compose. The iOS tree ([`ios/`](ios/)) is Swift +
    SwiftUI. They share business logic via the Rust crates
    [`domains/jessica-core/`](domains/jessica-core/) and
    [`domains/jessica-ffi/`](domains/jessica-ffi/), and the wake-word
    pipeline via [`domains/jessica-wake/`](domains/jessica-wake/) — see
    [`docs/17-MOBILE-MONOREPO.md`](docs/17-MOBILE-MONOREPO.md). No third
    UI stack enters the mobile core; no business logic gets re-implemented
    in Swift or Kotlin if it can live in Rust.
11. **Organized by capability domain.** A domain is a **portable core library
    at the repo root** (under `domains/`) plus **per-platform adapters** under
    `rpi5/` / `android/` / `ios/`. Device-independent code (routing, memory,
    intent, the IPC contract) is a shared root library; only platform-specific
    code lives under a platform dir. The shared cores live in `domains/`; the Pi
    Rust adapters in `rpi5/<domain>/<crate>` (workspace manifest at
    `rpi5/crates/Cargo.toml`); the Pi Python adapters under
    `rpi5/src/blazend/domains/`. Since 2026-12-23 `domains/` also holds the
    **`domains/llm-gate`** git submodule — the public **llm-gate** package
    `llm_gate` (LLM gateway, knowledge base, model routing, Claude spend
    ledger, LLM backends, owner notices), which blazen imports; see §5 rule 8.
    See [`docs/19-DOMAIN-ARCHITECTURE.md`](docs/19-DOMAIN-ARCHITECTURE.md).

---

## 2. Repository conventions

- **Source-of-truth docs** live under `docs/` (cross-cutting) and
  `<surface>/docs/` (per-surface). Anything that contradicts them in code
  or configs is a bug.
- **Configs** are YAML under `configs/`. Runtime reads `/etc/blazen/`
  on the device; the build pipeline copies `configs/*` there.
- **Tests** are scenario-driven (`rpi5/tests/scenarios/*.yaml`). Adding an
  intent means adding a scenario.
- **Generated test artifacts** go under `_test_projects/` or
  `rpi5/tests/fixtures/` — gitignored. Never scatter scratch dirs.
- **Models** are downloaded by `make models`, written to `./models/`,
  gitignored, and checksummed in `configs/llm.yaml` / `configs/asr.yaml` /
  `configs/tts.yaml`.
- **Monorepo surfaces** each own their `README.md`, `AGENTS.md`,
  `CLAUDE.md`, and `Makefile` and never override behaviour in another
  surface. See [`docs/17-MOBILE-MONOREPO.md`](docs/17-MOBILE-MONOREPO.md).

---

## 3. The maintenance scenario ("let do maintenance" / "test-fix loop")

1. Finish the requested implementation first.
2. `make test-fast` (Tier 0 + 1 — unit + component with mocks). This now runs
   `make lint` first (ruff + mypy-strict on Python, rustfmt --check + clippy
   `-D warnings` on both Rust workspaces); a hygiene failure fails the gate
   before any test runs. Run `make lint` alone for a fast format/type check.
3. `make test-vm` (Tier 2 + 3 — pipeline + scenarios in QEMU).
4. Security/safety pass — `make audit` (deps + image config lint).
5. Code cleanup pass — remove dead code, simplify, keep style consistent.
6. Re-run 2-4 until green.
7. **Only then** update docs and rules:
   - `README.md`, `AGENTS.md`, `CLAUDE.md`
   - `docs/*.md` for anything that changed behaviour
   - `configs/*.yaml` defaults if the contract changed
   - `rpi5/tests/scenarios/*.yaml` if expected behaviour shifted

---

## 4. Read-first order for any agent

1. `AGENTS.md` (this file)
2. Harness-specific entrypoint if present (e.g., `CLAUDE.md`)
3. `README.md`
4. `docs/00-INDEX.md` → walk the docs in numbered order on first contact;
   thereafter re-read only what changed.

---

## 5. Default editing rules

1. **Read before edit.** No blind writes.
2. **Surgical diffs.** No drive-by refactors.
3. **Tests cannot be weakened** to make them pass.
4. **Configs and docs move together.** A config default change without a
   doc update is a half-finished commit.
5. **Don't commit binaries.** Models, audio fixtures, VM images are
   regenerated by `make` targets and stay out of git.
6. **One milestone at a time.** Don't pre-implement future milestones; the
   roadmap exists so we ship incrementally.
7. **Right rig for the job.** `paul` (**native Arch Linux**, x86_64, with
   an NVIDIA RTX 3090) is the **primary** rig for the whole monorepo — Pi 5
   image builds, cross-compile, full Tier 2-3 tests, Android builds (gradle
   + adb), Rust core for the shared mobile FFI, and all doc edits. It also
   hosts the GPU services the Pi offloads to (Ollama/Bielik `:11434`, remote
   whisper `:8090`). The maintainer's Mac is required only for the final iOS
   xcodebuild / TestFlight cut (because `xcodebuild` doesn't run on Linux).
   See [`docs/15-DEV-WORKFLOW.md`](docs/15-DEV-WORKFLOW.md)
   and [`docs/17-MOBILE-MONOREPO.md`](docs/17-MOBILE-MONOREPO.md).
8. **`domains/llm-gate` is a public repository** (github.com/berecik/llm-gate,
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
   blazen_os.

---

## 6. Verification checklist (before declaring a task done)

- [ ] `make test-fast` green for the affected paths.
- [ ] `make test-vm` green for the affected scenarios.
- [ ] Docs reflect new behaviour (in the same commit).
- [ ] No model weights, audio fixtures, or VM images staged.
- [ ] Cross-agent rule files agree.
- [ ] New voice intents have scenarios under `rpi5/tests/scenarios/`.
- [ ] Latency budget unchanged or explicitly renegotiated.
