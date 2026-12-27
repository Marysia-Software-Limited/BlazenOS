# 14 — Python / Rust split

`blazen_os` is implemented in **two languages**: **Python** and **Rust**.
Each `blazend-*` component is written in exactly one of them. This doc
explains the boundary, why it falls where it falls, and how to decide
when introducing a new component.

> **Decision (2026-06-11):** Python and Rust are the two main project
> languages. No third language enters the core stack. Shell is allowed
> for boot scripts and pi-gen stages. C/C++ is allowed only inside FFI
> shims for upstream libraries we vendor (e.g., Piper, HailoRT).

---

## 1. The rule

A component is **Rust** when *any* of these is true:

1. It runs a tight loop on every audio frame (≤20 ms cadence).
2. The Python GIL would interfere with predictable latency (any path on
   the wake → audio-out critical line).
3. It must be small, single-binary, and never crash (watchdog, IPC).
4. A mature, idiomatic Rust crate exists for the underlying library
   (`cpal`, `ort`, `piper-rs`) and using it doesn't lose features vs.
   the Python alternative.

A component is **Python** when *any* of these is true:

1. It glues together heterogeneous APIs with rapid iteration cost
   (orchestrator, intent routing).
2. The underlying ML library is Python-first and a Rust binding would
   only re-wrap a C/C++ core (`faster-whisper` / CTranslate2,
   `llama-cpp-python`, HailoRT Python).
3. The code is short, run rarely (bootstrap), and Python's stdlib is
   sufficient.

When both languages are plausible, prefer the one the **adjacent
components** already use. Crossing the FFI boundary inside a single
component is a smell — split the component first.

> **Mind vs ML-glue (Phase 4, revised 2026-06-29).** The earlier Python
> criterion "the orchestrator and intent routing glue heterogeneous APIs, so
> they're Python" is **narrowed**: the **device-independent mind logic** —
> intent routing, conversation orchestration/escalation, backend *selection*,
> and the memory *model* — is **Rust**, shared with mobile via `jessica-core`.
> What stays Python is the **ML-inference glue**: ASR (`faster-whisper`), local
> LLM inference (`llama-cpp-python` / HailoRT), and embeddings — Python-first ML
> libraries a Rust binding would only re-wrap (criterion #2 above). The line
> between a *mind decision* (which backend, what to say, what to remember) and
> *ML inference* (run the model) is the **IPC contract**, never an in-process
> call. This is why the mind moving to Rust does not pull the model loaders with
> it — the Rust mind dispatches inference to a thin Python server over the bus.
> See [`19-DOMAIN-ARCHITECTURE.md`](19-DOMAIN-ARCHITECTURE.md) Phase 4.

---

## 2. Final assignment per component

| Component                  | Lang   | Key dependency        | Notes |
|----------------------------|--------|------------------------|-------|
| `blazend-ipc` (library)    | Rust   | `tokio`, `serde_json`  | Shared by every Rust binary. Defines event schema in `events.rs`. |
| `jessica-wake` (library)   | Rust   | `ort` (ONNX Runtime)   | Wake-word model pipeline + push-style detector. Shared by `blazend-wake` (Pi) and Android (through `jessica-ffi`). |
| `blazend-audio-in`         | Rust   | `cpal`, `crossbeam`    | Mic capture, ring buffer in shared memory, VAD-feed.   |
| `blazend-audio-out`        | Rust   | `cpal`, `rodio`        | Speaker playback, ducking, earcons mixer.              |
| `blazend-player`           | Rust   | `symphonia`, `alsa`, `ureq` | Internet-radio + local-file player. Decodes mp3/aac/flac/ogg/wav into a prebuffered jitter buffer → ALSA (fixes stream stutter; replaces the old ffmpeg path). Spawned by the Python runner (`StreamPlayer`). |
| `blazend-wake`             | Rust   | `jessica-wake`         | Wake unit: polls the input ring, scores it with the shared model pipeline, applies the idle/playing thresholds, publishes `wake.detected`. |
| `blazend-tts`              | Rust   | `piper-rs` or wrapped  | Streaming PCM out, voice swap on language change.      |
| `blazend-health`           | Rust   | `tokio`, `systemd`     | Watchdog; talks to systemd notify socket.              |
| `blazend-nlu`              | Rust   | `jessica-core`         | Fast-path intent router: `asr.final` → `nlu.intent` over the **shared** `jessica-core` `IntentRouter` (same crate the iOS/Android apps use via `jessica-ffi`). No Python copy. |
| `blazend-mind`             | Rust   | `jessica-core`         | **(Phase 4)** The conversation mind: owns the turn from `nlu.miss`/`nlu.intent`, escalation (`RoutePlan`), context (`MemoryStore`, JSON-persisted), and what-to-say. Dispatches inference to `blazend-brain` over `brain.request`; streams `brain.reply`. Device-independent — shared with mobile. |
| `blazend-orchestrator`     | Python | asyncio, pydantic, pyyaml | Pipeline supervisor; the conductor (systems adapter — process lifecycle, not mind). |
| `blazend-asr`              | Python | `faster-whisper` (CT2) | ML glue: streaming partial transcripts; language detection.     |
| `blazend-brain`            | Python | `llama-cpp-python` / `hailort` Python | **(Phase 4: ML glue only)** Thin LLM inference server — receives `brain.request`, runs the model (Bielik / Hailo), streams tokens back as `brain.reply`. No routing/escalation/memory: those moved to `blazend-mind`. |
| `blazend-embed`            | Python | `e5` / sentence-transformers | ML glue: note embeddings for semantic recall (serves `blazend-mind`'s `MemoryStore`). |
| `blazend-bootstrap`        | Python | stdlib                 | First-boot pairing flow.                              |
| `blazend-textdoor`         | Python | stdlib                 | Typed commands over HTTP, handed to the orchestrator through a spool; matched by `blazend-nlu --match`. Off by default. |
| `blazend-config` (library) | Python | pydantic               | Layered YAML loader; shared by every Python unit.      |

**Spoken reminder times** are parsed in one place, `jessica_core::parse_reminder`
(digits and words, PL + EN), and subjects are compared by the word stems of
`jessica_core::reminder_keys`. The tablet calls both through `jessica-ffi`. On the Pi
and on paul `blazend-nlu` calls them after matching `add_reminder` or
`reminder_delete` and adds optional string params to `nlu.intent`: `due` (local
`YYYY-MM-DDTHH:MM:SS`), `delay_s` (elapsed seconds; wins over `due`), `subject` and
`keys` (stems, separated by spaces). A day without an hour ("usuń przypomnienia na
jutro") comes from `jessica_core::parse_reminder_day` as `day` (`YYYY-MM-DD`, no `due`),
for `reminder_delete` and `list_reminders` only. With a part of the day ("na jutro rano")
come also its name `part` (`morning`, `noon`, `afternoon`, `evening`, `night`, `tonight`)
and the local times `from` and `to` (not included). Python and Kotlin compare with these
and use `part` only to say it; the hours live in two tables side by side,
`DayPart::hours` and `DayPart::default_hour`:

| Part | Words | Hours (cancel, list) | Set for |
|---|---|---|---|
| `morning` | rano, przed południem, in the morning | 05:00–11:59 | 08:00 |
| `noon` | (jutro) w południe, at noon | 11:00–13:59 | 12:00 |
| `afternoon` | po południu, in the afternoon | 12:00–17:59 | 15:00 |
| `evening` | wieczorem, in the evening | 18:00–22:59 | 19:00 |
| `night` | w nocy, at night | 22:00–04:59 of the next day | 22:00 |
| `tonight` | tonight | 18:00–04:59 of the next day | 20:00 |

They overlap on purpose: 22:30 is set both as "wieczorem" and as "w nocy", and a miss
would be reported as "nothing set". A part without a day is today's while any of it is
left, else tomorrow's. "Dziś rano" stays today even when it has passed; a weekday or a
date moves on to its next occurrence, as before an hour. Until 05:00 "dziś w nocy" is the
night that is ending. "W południe" without a day stays the hour 12:00. Known limits: a
reminder set for "11 wieczorem" (23:00) is in the night, not the evening; one for "4 rano"
is in the night before; "jutro o 2 w nocy" is 02:00 tomorrow, so it is in "dziś w nocy",
not "jutro w nocy".

Setting a reminder for a part of the day without an hour ("jutro rano o lekach") takes
the hour of the last column (owner decision, 2026-12-26): `parse_reminder` returns it as
`due`, no `part` is sent, and her confirmation says the hour. A named hour wins ("jutro
rano o 7"). A part alone is its next such hour ("w nocy", said at one at night, is 22:00
of that day); "dziś rano" or "tonight" after its hour gives no `due`, and she asks; a weekday or a date
moves on as before an hour. She also asks when an hour is there that the parser does not
take ("jutro 7 rano", without "o"). A part at the end of the sentence is the time, even in
"kupić syrop na noc". A day without a part still has no hour. This needs no change in
Python: any version that knows `due` stores it.

Update Python before `blazend-nlu`: one that does not know `day` takes such a command for one without a name, and one that does
not know `part` takes "jutro rano" for the whole day. Python stores `keys` with the reminder and
cancels by set intersection. `keys` is always sent, even empty; without it Python
falls back to `timeparse.py`, which knows digits only. That is the engine's own path
and commands chosen by meaning. New forms go to the core.

There is **no single Rust component that calls Python** and **no single
Python component that calls Rust**. They communicate exclusively over
the IPC contract (see §3).

---

## 3. The IPC contract is the boundary

Cross-language safety is enforced by the wire format, not by FFI.

- **Transport:** Unix-domain sockets under `/run/blazen/`, length-prefixed
  framed JSON.
- **Schema:** every event type has a JSON Schema under
  `configs/_schema/events/<topic>.schema.json`. The schema is the
  authoritative source.
- **Generators:**
  - Rust types: `domains/blazend-ipc/build.rs` runs `typify` against the
    schemas and emits `events.rs`.
  - Python types: `scripts/gen-event-types.py` runs `datamodel-code-generator`
    and emits `src/blazend/events/_generated.py`.
- **Versioning:** every event carries `{"v": 1, ...}`. Adding a field is
  non-breaking; removing one bumps the version and forces a coordinated
  update. The schema CI job rejects breaking changes that don't bump.

Net effect: a Rust component cannot send a message the Python side
silently mishandles. The schema rejects it.

### 3a. Audio PCM travels out-of-band (shared-memory ring)

Bulk audio is too heavy for the JSON socket, so PCM rides a **shared-memory
ring buffer** while the socket carries only markers. `blazend-audio-in` (Rust)
is the single producer; `blazend-asr` (Python) is a reader.

- **Ring implementation:** `rpi5/voice-input/blazend-audioring/` (Rust
  `RingWriter`/`RingReader` + `LinearResampler`) and its byte-identical Python
  twin `rpi5/src/blazend/audio/__init__.py`.
- **Layout** (little-endian, both sides must agree):
  `magic "BZAR" | version | sample_rate_hz | channels | capacity_frames | _pad
  | write_pos:u64 (atomic) | i16[capacity_frames]`. Mono.
- **Two rings, same format:**
  - **Input** — `audio-ring.shm` (16 kHz): producer `blazend-audio-in` (Rust),
    reader `blazend-asr` (Python). `vad.start`/`vad.end` bracket an utterance;
    the ASR snapshots `write_pos` at each and transcribes
    `[write_pos − pre_roll, write_pos]`.
  - **Output** — `tts-ring.shm` (22050 Hz): producer `blazend-tts` (Rust, Piper),
    reader `blazend-audio-out` (Rust). `tts.frame {voice, samples}` tells
    audio-out to read the last `samples` frames, resample to the device rate,
    and play.
- **Sync:** `write_pos` is a monotonic total-frames counter; readers index it
  modulo capacity. No PCM ever crosses the JSON boundary — only the metadata.

---

## 4. Repository layout

The monorepo is split into a **shared core** (top level, common to iOS,
Android and the Rpi5 appliance) and the **Rpi5 appliance project**
(`rpi5/`, the device-only code). The in-repo ios/ and android/ trees consume the
shared core; nothing under `rpi5/` is built into the mobile apps.

```
blazen_os/
├── domains/                     # SHARED CORE Cargo workspace — portable domain libs (all 3 platforms)
│   ├── Cargo.toml
│   ├── blazend-ipc/             # IPC wire / event envelope (lib) — contract
│   ├── blazend-fabric/          # CRDT sync log (lib + appliance binary) — context
│   ├── jessica-core/            # intent + routing + memory model — mind
│   ├── jessica-ffi/             # C ABI + JNI over jessica-core and jessica-wake (iOS/Android)
│   ├── jessica-wake/            # wake-word pipeline (openWakeWord via `ort`) — voice-input
│   └── llm-gate/                # Python, git submodule (public llm-gate): gateway, RAG, routing, LLM backends, owner notices
├── configs/                     # shared contract + appliance config
│   ├── _schema/events/          #   authoritative JSON Schemas (shared)
│   ├── intents/system.yaml      #   shared intent vocabulary (mobile reads it)
│   └── *.yaml                   #   appliance ML/runtime config
├── docs/                        # incl. docs/product/ (shared spec)
├── scripts/                     # shared tooling (incl. mobile FFI build scripts)
├── rpi5/                        # ── Raspberry Pi 5 APPLIANCE PROJECT ──
│   ├── Makefile                 #   forwards to the root orchestrator
│   ├── pyproject.toml
│   ├── src/blazend/domains/     #   Python adapters by domain (orchestrator, asr, brain, ...)
│   ├── voice-input/             #   Rust adapters: blazend-audio-in, blazend-wake, blazend-audioring
│   ├── voice-output/            #   Rust adapters: blazend-audio-out, blazend-tts, blazend-player
│   ├── ai-orchestrator/         #   Rust adapter: blazend-nlu
│   ├── systems/                 #   Rust adapter: blazend-health
│   ├── crates/                  #   appliance Cargo workspace manifest only (members under the dirs above)
│   │   └── Cargo.toml           #   path-depends on ../../domains (one-directional)
│   ├── stage-blazen/            #   pi-gen overlay
│   └── tests/                   #   unit + component + scenarios + fixtures
├── Makefile                     # root: cross-host sync + build/test orchestration
└── ...
```

Two Cargo workspaces — `domains/` (shared core) and `rpi5/crates/` (appliance) —
plus the Python tree under `rpi5/src/`. The appliance depends on the core
**one-directionally** (`blazend-ipc` etc. by path → `../../domains`); the core
never depends back. The shared `configs/` and `domains/` stay at the repo root so
the in-repo `ios/` and `android/` trees reference them at a stable path. The
appliance crates live under `rpi5/<domain>/` but the workspace manifest stays at
`rpi5/crates/Cargo.toml` (each member carries `package.workspace = "../../crates"`),
so the build invocations and `rpi5/crates/target/` are unchanged. The root
`Makefile` orchestrates both workspaces and the venv; `rpi5/Makefile` forwards the
appliance targets up.

**`jessica-wake`.** The openWakeWord pipeline moved out of `blazend-wake` on
2026-12-24 so that Android runs the same model code. Shared by both: `WakeModel`
(melspectrogram → embedding → classifier, max score over the window). The Pi unit
keeps its own loop (ring polling, wall-clock cooldown, `speaker-busy` threshold,
near-miss events); Android uses the crate's `Detector` (same 2.5 s window and
200 ms step, clocked by the pushed audio). ONNX Runtime is never linked: `ort` opens
it at runtime, from `ORT_DYLIB_PATH` on the Pi and through `init_ort(path)` on
Android. `ort` 2.0.0-rc.10 needs ONNX Runtime 1.22 or newer; the Android app should
ship `onnxruntime-android` 1.23.2, because 1.22.0 aborts when the process exits
normally (seen on the SM-T636B tablet). `jessica-core` stays
free of `ort`; in `jessica-ffi` it sits behind the cargo feature `wake` (on by
default, `--no-default-features` removes it).

Always-on listening is made cheaper for the mobile path only, without changing a
score. `Detector::set_gate` skips the models while the whole 2.5 s window is quiet
(default: no 80 ms frame reached RMS 150). `WakeModel::reuse_embeddings` reuses an
embedding only when its mel patch is exactly the one seen before. The FFI turns both on
(`nativeWakeSetGate` changes the gate); the Pi unit uses neither.

**Python root libraries.** `domains/` also holds Python packages that the venv
installs editable (`mesh-registry`, `mesh-llm`, `audiobook-catalog`,
`context-sync`, and since 2026-12-23 **`llm-gate`**). `domains/llm-gate` is a
git submodule — the public llm-gate project, package `llm_gate` — and holds the
LLM gateway, the knowledge base, the model router, the Claude spend ledger, the
LLM backends (llama.cpp, Ollama, OpenAI-compatible, Claude) and the owner
notices. The Pi's Python imports it (`llm_gate.{gateway,knowledge,llm,routing,owner}`)
like any library; it is Python, so the split above is unchanged. It has its own
`ruff` / `mypy` / `pytest` checks, run inside the submodule.

> **Organized by capability domain (Phase 3 complete, 2026-06-29):** the shared
> cores are the portable domain libraries at the repo root (`domains/`); the Pi's
> Rust + Python adapters live under `rpi5/`. The one-directional dependency, the
> two-workspace build, the binary names, and this Python/Rust split are all
> **unchanged** — it was a directory regrouping. Canonical model:
> [`19-DOMAIN-ARCHITECTURE.md`](19-DOMAIN-ARCHITECTURE.md).

---

## 5. Build & toolchain

### Host requirements

- **Python ≥ 3.11**, `python3-venv`. Managed via `.venv/`.
- **Rust ≥ 1.78 (stable)** via `rustup`. The repo pins a `rust-toolchain.toml`
  so everyone uses the same version.
- For Pi cross-compilation: `cross` (or `aarch64-unknown-linux-gnu` target
  + a sysroot for `cpal`/ALSA). The `Makefile` target `make rust-aarch64`
  wraps `cross build --target aarch64-unknown-linux-gnu --release`.

### Make targets

```
make rust              # cargo build --release for the host
make rust-aarch64      # cross-build for Raspberry Pi 5 (aarch64-unknown-linux-gnu)
make python            # creates .venv, installs Python deps
make gen-events        # regenerates Rust + Python event types from the schemas
make build             # both rust + python
make test-fast         # cargo test + pytest unit/component
make dev               # launches the full stack on the dev host (no VM)
```

### Why pinned toolchains

A reproducible image needs reproducible compilers. Both ecosystems pin:

- Rust: `rust-toolchain.toml` sets the channel (`stable`) and the SHA-ish
  components.
- Python: pinned in `configs/system.yaml: python_packages.pinned`.

Image builds fail if either drifts.

---

## 6. Style and conventions

### Python

- `ruff` for lint, `ruff format` for style.
- Type hints required on public functions; `mypy --strict` on
  `src/blazend/`.
- One module per blazend-* unit; the entrypoint is
  `src/blazend/<unit>/__main__.py` so `python -m blazend.<unit>` runs it.

### Rust

- `cargo fmt` + `cargo clippy --all-targets --all-features -D warnings`.
- `#![deny(unsafe_op_in_unsafe_fn)]` at every crate root.
- One binary per blazend-* unit; shared logic lives in `blazend-ipc`
  (event types, framed JSON codec) or per-crate `lib.rs`.
- Async runtime: `tokio` (single-thread flavor unless the workload
  genuinely needs parallelism — audio-in is single-thread, wake is
  multi-thread per model).

### Cross-language

- Errors crossing IPC are typed: `events::Error { code, message, hint }`.
- Logs go to `journald` via `systemd-journal-logger` (Rust) or the
  standard `logging` module with the `journald` handler (Python).

---

## 7. Testing

### Unit

- Python: `pytest tests/unit`.
- Rust: `cargo test -p <crate>`. `make test-fast` runs both.

### Component (Tier 1)

- Python components are tested with mocked Rust peers — `tests/component/`
  has fake servers that speak the IPC contract.
- Rust components are tested with mocked Python peers — each crate has
  an `integration_tests/` directory that uses `serde_json::Value` to
  simulate the orchestrator's commands.

### Schema round-trip

- A `tests/unit/test_event_schemas.py` test loads every schema, generates
  examples, and round-trips them through Python's parser. The Rust side
  has `domains/blazend-ipc/tests/schema_roundtrip.rs`. Both must pass.

---

## 8. Anti-patterns to avoid

- **Don't add a third language to the core.** Go, TypeScript, Zig — if it
  ever feels tempting, write a design doc first and burn it.
- **Don't reach across the FFI boundary inside a component.** A Python
  component that uses `pyo3` to call into a Rust helper is a smell — the
  helper is its own component.
- **Don't write boot logic in Rust.** Boot logic changes often; shell or
  Python is fine.
- **Don't write tight audio loops in Python.** Even if a quick prototype
  is faster, it will leak into prod and we'll regret it under soak.
- **Don't reinvent the IPC.** Every Rust unit links `blazend-ipc`; every
  Python unit imports `blazend.ipc`. There is exactly one wire format.

---

## 9. Quick reference (PL)

W skrócie:

- Dwa języki kodu źródłowego: **Python** i **Rust**.
- Reguła: hot loop / niska latencja / mała wiarygodna binarka → Rust.
  Glue, asyncio, dojrzała biblioteka ML w Pythonie → Python.
- Komunikacja między językami WYŁĄCZNIE przez kontrakt IPC (framed JSON
  po Unix socket), schematy w `configs/_schema/events/`.
- Audio I/O, wake word, TTS i watchdog są w Rust.
- Orchestrator, ASR, LLM, bootstrap są w Python.
- Build: `make build` robi obie strony naraz. Cross-compile na Pi:
  `make rust-aarch64`.
