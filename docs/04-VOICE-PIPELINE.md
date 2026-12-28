# 04 — Voice pipeline

End-to-end flow from microphone PCM to speaker PCM.

```
mic PCM ─▶ AEC/AGC ─▶ ring buffer ─▶ wake word ─▶ VAD ─▶ ASR ─▶ NLU ─▶ brain ─▶ TTS ─▶ speaker PCM
                          │             │           │       │      │      │       │
                          │             ▼           ▼       ▼      ▼      ▼       ▼
                          └────────── events on /run/blazen/* (Unix sockets, JSON)
```

## Stage 1 — Audio capture (`blazend-audio-in`, **Rust**)

- **Crate:** [`cpal`](https://crates.io/crates/cpal) over PipeWire/ALSA.
- **Sample rate:** 16 kHz mono int16 — the lingua franca for wake/VAD/ASR.
- **Frame size:** 20 ms (320 samples). Smaller frames lower wake-word
  latency but raise CPU; 20 ms is the sweet spot.
- **Ring buffer:** 3 s in shared memory (`/dev/shm/blazen-mic.ring`),
  written by Rust, read by Rust (`blazend-wake`) and Python
  (`blazend-asr`) via `memmap2` / `mmap`. Lock-free SPMC ring.
- **AEC/AGC:** WebRTC's `apm` linked as a thin Rust FFI shim
  (`rpi5/voice-input/blazend-audio-in/build.rs` builds the C++ AEC into a static
  library). Off by default in dev, on by default in release.

## Stage 2 — Wake word (`blazend-wake`, **Rust**)

- **Crate:** [`ort`](https://crates.io/crates/ort) (ONNX Runtime
  Rust bindings) running [openWakeWord](https://github.com/dscripka/openWakeWord)
  models.
- **Default wake words (bilingual):** `hey Jessica` (`jessica_en.onnx`)
  and `hej Jessico` (`jessica_pl.onnx`). Both models loop in parallel —
  whichever fires first wins and its `language` field hints ASR.
- **Fallback wake words:** `jarvis`, `alexa` (shipped pretrained).
- **Threshold:** 0.6 (probability) with a 200 ms cooldown.
- **Output:** `wake.detected` event with `{score, model, language, ts}`.

> **Why openWakeWord:** open, retrainable, CPU-friendly. Porcupine has
> better accuracy but its non-commercial tier is restrictive.

## Stage 3 — Voice Activity Detection (in `blazend-audio-in`, **Rust**)

- **Crate:** `ort` running [silero-vad](https://github.com/snakers4/silero-vad)
  ONNX, CPU.
- **Window:** 30 ms.
- **End-of-utterance:** 800 ms of silence after speech.
- **Output:** `vad.start`, `vad.end` events.

## Stage 4 — ASR (`blazend-asr`, **Python**)

- **Library:** [faster-whisper](https://github.com/SYSTRAN/faster-whisper)
  via CTranslate2 INT8 (heavy work is C++; Python is the API shell).
- **Default model:** `small` (multilingual; PL + EN out of the box). The
  EN-only `small.en` is kept as an opt-in for the `lang_mode: en_only`
  build flavour. See [`13-LANGUAGES.md`](13-LANGUAGES.md).
- **Mode:** streaming — partial transcripts every 200 ms once VAD says
  speech started.
- **Output:** `asr.partial` (multiple), `asr.final` once VAD says end.
- **Language detection:** Whisper's built-in detector runs on the first
  1 s of audio. On low confidence (<0.7) the wake-word language hint
  wins; otherwise the detected language tags the rest of the pipeline.
- **Language switching:** auto by default (per utterance). Voice
  commands `"speak Polish"` / `"mów po angielsku"` pin a language until
  the user says `"detect my language"` / `"słuchaj uważnie"`.

## Stage 5 — NLU / intent routing (`blazend-nlu`, **Rust**)

We use a **hybrid** matcher:

1. **Regex/keyword router** first (fast path) — `blazend-nlu` subscribes to
   `asr.final`, runs the **shared `jessica-core` `IntentRouter`** over the
   bilingual `configs/intents/system.yaml`, and publishes `nlu.intent` on a
   match (`{intent, language, params, transcript}`). It matches a curated
   set of system commands ("volume up", "what time is it", "stop talking",
   "go to sleep") with EN+PL triggers. This is the **same Rust router** the
   iOS/Android apps use via `jessica-ffi` — one source of truth, no Python
   copy (see `docs/14-RUST-PYTHON-SPLIT.md`). Misses stay silent and fall
   through to the brain.
2. **LLM intent classification** as fallback — the LLM is asked to pick
   one of a known intent set OR `freeform` (chat).
3. **Tool calls** — when an intent maps to a tool (timer, weather, home
   automation), the LLM produces a JSON function call which the
   orchestrator dispatches.

Fast path keeps "stop talking" reliable even when the brain is busy.

## Stage 6 — Brain / LLM (`blazend-brain`, **Python**)

- **Engine selector:** chooses between CPU (`llama-cpp-python`) and
  optional Hailo (`HailoRT` Python) at startup. See
  [`12-ML-ACCELERATOR.md`](12-ML-ACCELERATOR.md). The heavy work is
  native C/C++ underneath; Python is the orchestration shell.
- **Default CPU engine:** `llama-cpp-python` (NEON automatic on Pi 5).
- **Default model:** `qwen2.5-3b-instruct-q4_k_m.gguf` (~2.0 GB).
- **Optional accelerator path:** when an AI HAT+ (Hailo) is detected,
  the same conversation contract is served by a Hailo `.hef` instead
  of the GGUF, with TTFT ≈ 120 ms (Hailo-10H) and 35 tok/s vs. CPU's
  350 ms and 12 tok/s. On any HailoRT error, the next utterance falls
  back to CPU.
- **Context:** 4096 tokens by default. Conversation history truncated by
  oldest turns.
- **System prompt:** "You are Jessica, a helpful voice assistant running
  entirely on a Raspberry Pi. You are designed to assist blind and visually
  impaired users. Answers are short (one or two sentences) unless the user
  asks for detail. Never invent tool outputs."
- **Streaming (sentence-sliced):** the local LLM streams tokens
  (`LocalLlm.chat_stream`); a `SentenceSlicer`
  (`blazend/assistant/sentences.py`) cuts the stream into complete Polish/
  English sentences (abbrev- and decimal-aware) and the voice runner
  dispatches each finished sentence to Piper the instant it completes — so
  audio starts after the **first sentence** (~a couple of seconds) instead
  of after the whole reply (tens of seconds on the Pi CPU). The runner emits
  a 4-stage latency log: trigger → first token → first sentence → first
  audio. Only the freeform-LLM path streams; short command/cloud replies
  speak as one utterance.

## Stage 7 — TTS (`blazend-tts`, **Rust**)

- **Library:** [Piper](https://github.com/rhasspy/piper) (C++, ONNX) via
  [`piper-rs`](https://crates.io/crates/piper-rs) — thin Rust wrapper
  over the Piper C++ engine, with streaming PCM out the Rust side.
- **Default voice per language:**
  - EN: `en_US-lessac-medium`
  - PL: `pl_PL-gosia-medium` (Jessica's young-woman voice; the installed
    default in `configs/tts.yaml`. `pl_PL-darkman-medium` is unused — it was
    never packaged and crashes Piper on the rig.)
- Both voices stay warm in RAM (~150 MB combined) and are selected per
  utterance based on the detected reply language.
- **Mode:** streaming PCM at 22.05 kHz int16 — chunks emitted to
  `audio-out` as they are synthesised.
- **Interrupt:** "stop talking" / "przestań mówić" / "Jessica, stop" kills the TTS process
  group via `SIGTERM` for instant cutoff.
- **Pronunciation overrides:** `configs/tts.yaml: pronunciation_overrides`
  rewrites loanwords (SSH, Wi-Fi, ASR, LLM, Hailo) per language so the
  Polish voice doesn't trip on technical acronyms.

## Stage 8 — Audio playback (`blazend-audio-out`, **Rust**)

- **Crate:** `cpal` + `rodio` for mixing.
- **Mixing:** earcons (beeps for wake, error) mixed with TTS via PipeWire
  loopback. Ducking when ASR sees user start speaking.

## Media playback — radio & local files (`blazend-player`, **Rust**)

Separate from the spoken-reply path: the `radio_play` intent (and local-file
playback) is handled by **`blazend-player`**, spawned by the Python runner
(`StreamPlayer`, `blazend/voice/runner.py`). It decodes mp3/aac/flac/ogg/wav
with pure-Rust `symphonia` into a **prebuffered jitter buffer** ahead of the
ALSA write loop, so low-bitrate / jittery internet streams play smoothly —
fixing the underrun stutter of the previous `ffmpeg -f alsa` path. One source
at a time; any spoken command stops the stream (frees the speaker) so Jessica
can answer. Buffer sizing lives in the `player:` block of `radio.yaml`. See
[`07-CONFIGURATION.md`](07-CONFIGURATION.md#internet-radio-radioyaml).

## End-to-end latency budgets

See [`01-ARCHITECTURE.md`](01-ARCHITECTURE.md). Reproduced here for
quick reference:

| Stage                              | Pi 5 CPU | Pi 5 + Hailo-10H |
|------------------------------------|---------:|-----------------:|
| Wake-word detection                | 30 ms    | 30 ms            |
| VAD end-of-utterance               | 150 ms   | 150 ms           |
| ASR (5 s utterance)                | 700 ms   | 700 ms           |
| LLM first token                    | 350 ms   | 120 ms           |
| LLM 40-token reply                 | 1.5 s    | 600 ms           |
| TTS first audio                    | 80 ms    | 80 ms            |
| **wake → first TTS sample**        | **~1.3 s** | **~0.9 s** |

## Failure handling per stage

`blazend-health` (the watchdog) tracks per-unit liveness against
`configs/system.yaml: voice_recovery_thresholds` and emits a **`health.status`**
verdict — `ok` / `degraded` / `recovery` / `critical`. The orchestrator turns
the verdict into the LED colour + a bilingual (Polish-first) spoken cue
(`blazend/recovery.py`); SSH is already on, so `recovery`/`critical` escalate
the LED + announcement rather than opening the admin channel.

| Level | Trigger | LED | Spoken cue (PL / EN) | Action |
|-------|---------|-----|----------------------|--------|
| `degraded` | a non-essential unit (e.g. brain) silent past threshold | yellow | "Coś się zacięło…" / "I'm stuck…" | restart the unit |
| `recovery` | audio-in starved (mic dead) past threshold | red | "Tryb awaryjny." / "Recovery mode." | hold through cooldown |
| `critical` | unrecoverable (e.g. corrupt model) | red | "Błąd krytyczny." / "Critical error." | reboot into recovery image |

| Stage | If it fails                                       |
|-------|---------------------------------------------------|
| Audio-in | Watchdog → `recovery` (mic dead); LED red; spoken "recovery mode". |
| Wake  | Use the HAT user button on GPIO17 if configured.  |
| VAD   | Fall back to fixed 4 s capture window.            |
| ASR   | Reprompt; second failure switches to `tiny` model. |
| NLU   | Pass through to brain; brain replies "I'm not sure I understood." |
| Brain | Watchdog → `degraded`; orchestrator says "I'm stuck…"; restart. |
| TTS   | Switch to second voice; if still silent, play "error" earcon. |
| Audio-out | Watchdog restarts the unit; LED red. |

## Hot-path optimisations

1. **Pre-roll buffer.** When wake fires, we feed the previous 0.5 s of
   audio to ASR so the user's first phoneme isn't clipped.
2. **Parallel TTS warmup.** As soon as the brain emits the first token,
   TTS pre-loads the voice model so the first audio chunk costs only
   synthesis time, not load time.
3. **Wake-word cooldown.** Prevents the wake model from firing on the
   system's own TTS output (LED + earcon are not enough — we also gate
   with PipeWire loopback ducking).

## Operator announcements (`<runtime>/announce/` spool)

Besides the voice path, the orchestrator watches a spool directory in the
runtime dir (`/run/blazen/announce/` on the appliance). A JSON file dropped
there —

```json
{"text": "Obiad gotowy!", "lang": "pl", "volume_pct": 65}
```

— is spoken through the normal TTS path and consumed (deleted before
speaking, so a crash can never replay it). `volume_pct` optionally bumps the
output level for that one announcement and restores it afterwards; an
announcement outranks a playing stream (same rule as alarms) — the stream is
stopped with resume-friendly bookkeeping ("kontynuuj" works afterwards).

Authorisation is the filesystem: the runtime dir is writable only by the
service user/root, so being able to drop a file there — locally or over
SSH + sudo — is the permission. `scripts/announce.py` wraps both cases:

```
scripts/announce.py "Obiad gotowy!"                       # this machine
scripts/announce.py --host jessica-ts "Obiad!" --volume 65  # remote node
```

Born 2026-09-22: a remote "greeting + news + GPT chat" broadcast had to
bypass the pipeline with raw `aplay`; this is the sanctioned path. It is an
operator/remote surface — the voice-first UX (wake, discovery, recovery) is
unaffected.

A program's question (`"expects": "answer"`) additionally opens a wake-less
answer window: the next utterance goes to llm-gate instead of the intent router.
See [`23-OWNER-NOTICES.md`](23-OWNER-NOTICES.md) §3.1.

## Typed commands (`blazend-textdoor`) — 2026-12-27

A sentence typed on another machine of the owner's runs like a spoken command.
The answer goes back to the sender **and** is spoken at home. Off by default;
settings: [`07-CONFIGURATION.md`](07-CONFIGURATION.md), "Typed commands".

```
Mac ──HTTP──> blazend-textdoor ──text-in/<id>.json──> orchestrator ── blazend-nlu --match
    <──────────────────────────<─text-out/<id>.json──     │ match → the voice path's dispatch
                                                          └ miss  → nlu.miss + request_id → brain
```

`POST /v1/command` with `Authorization: Bearer <token>` and
`{"text": "która godzina", "lang": "pl"}` (`lang` is optional: what she speaks
now) returns `{"reply", "intent", "handled", "lang"}`. `GET /healthz` returns
`{"ok": true}`.

| Status | Meaning |
|---|---|
| 200 | She answered. `handled: false`: not done; `reply` says why |
| 400 / 411 / 413 | Bad JSON, no text, over `max_chars`, unknown `lang` / no length / body over 16 KiB |
| 401 / 403 | No or wrong token / a caller outside `allow_from`, or the shareable token |
| 429 | Over `rate.max_per_minute` |
| 503 | No answer within `timeout_s`; `reply` says which of the two below |

- **Matching.** The orchestrator runs `blazend-nlu --match` once per sentence:
  the router, trigger file and reminder parsing of the voice path, on
  stdin/stdout, without a socket. Nothing on `asr.sock` or `nlu.sock` changes, so
  the wake window, voice-ID and the "Potwierdzasz?" of an uncertain transcript
  never see typed text.
- **Running.** `Orchestrator._run_command`, the same method as for speech. No
  training label is written, the morning summary is not triggered and no
  microphone window opens afterwards. "Nagraj notatkę" and "naucz się mojego głosu"
  do open the microphone at home, after the usual spoken prompt.
- **A sentence no command matches** goes to the brain like any open question. Its
  reply comes back by `request_id`; a command the brain picks by meaning runs.
- **Confirmations** (reboot, SSH, cloud switch) are asked at home; the sender gets
  „Czekam na potwierdzenie w domu.” A typed „potwierdzam” is not accepted; a typed
  „nie” withdraws it. Typed text never answers a program's question
  ([`23-OWNER-NOTICES.md`](23-OWNER-NOTICES.md) §3) or a ringing call.
- **Taking turns.** A command waits while a call rings or runs, a question,
  confirmation or guided dialog is open, she listens for a follow-up, or a spoken
  command is being worked on. When the sender's time is up before it started, it
  is withdrawn and never runs („Spróbuj ponownie za chwilę”). If it had started,
  it finishes at home („Jeszcze nad tym pracuję”), so don't send it again.
- **Over a playing stream** a spoken answer is not heard at home, as with a voice
  command; the sender still gets it.

From a terminal on the same machine: `scripts/jessica-text "która godzina"`, with
the token in `BLAZEN_GATEWAY_TOKEN`.

**Turning it on** (the owner's desktop): `enabled`, `listen` and `allow_from` in
the site's `textdoor.yaml`, the token in `secrets.env`, then `systemctl --user
enable --now blazend-textdoor` and a restart of the orchestrator, which reads
`enabled` when it starts.

**Mac / iPhone Shortcut.** Name it, say, "Jessica"; Siri starts it by that name.

1. *Dictate Text* — language Polish (or English), stop listening after a pause.
2. *Get Contents of URL* — `http://<paul>:18110/v1/command`, preferably the
   Tailscale address. Method POST; headers `Authorization` = `Bearer <token>`;
   request body JSON with the text field `text` = *Dictated Text* (and `lang` =
   `en` when dictating English).
3. *Get Dictionary Value* — `reply` in *Contents of URL*.
4. *Speak Text* — *Dictionary Value*, in the same language.

The token sits in the shortcut in plain text, so do not share the shortcut.

## Intercom — calls between Jessica nodes (`scripts/call.py`)

Full-duplex voice between two nodes (e.g. paul ↔ jessica-ts), MVP 2026-09-22.
One *leg* (`blazend/domains/voice_input/adapters/rpi5/intercom.py`) runs per
node: it reads the node's mic from the shared audio ring (the capture device
stays with `blazend-audio-in`) and plays the peer through `jabra_out` (retrying
while audio-out still holds the device after the call announcement). Two legs
are cross-wired over ONE SSH connection (stdin ↔ stdout) — the tailnet is the
transport and the encryption; no new ports, no daemon. The Jabra's hardware
AEC breaks the speaker→mic loop on both ends.

Flow: both ends announce the call through the announce spool ("Łączę
rozmowę…"), then hold the `speaking` marker for the duration (wake/ASR ignore
the remote voice) and remove it on ANY exit path; `--seconds` (default 120)
hard-caps the call so an abandoned session cannot leave a node deaf. Ending a
call speaks "Rozmowa zakończona." on both ends.

```
scripts/call.py jessica-ts --seconds 120
```

MVP limits (deliberate): started/ended from the CLI or the cap — not yet by
voice ("zadzwoń do…" intent is the planned next step); during a call both
nodes are deaf to wake words, including "stop".

### Voice dialing + voice answering (2026-09-22, second iteration)

The CLI MVP grew into a voice intent: **"dżesika, zadzwoń do błazna/bereta"**
(`call_peer`; peers + `self` identity in `configs/intercom.yaml`). The caller's
orchestrator rings the peer over SSH (`intercom.ring_wait` drops a request
into the peer's `<runtime>/call/` spool), the callee's orchestrator announces
"Połączenie od: … Powiedz: odbierz, albo odrzuć." and keeps a wake-less
answer window armed for `answer_timeout_s`. **"odbierz"** (`call_accept`) or
**"odrzuć"** (`call_reject`) answer WITHOUT the wake word — the ring itself
opened the window; without a pending ring both intents are silently ignored.
On accept the caller runs the full-duplex legs (`intercom.dial`, capped at
`max_call_s`); reject/timeout are spoken back to the caller ("… odrzucił
połączenie." / "… nie odbiera."). All spoken strings live in
`configs/phrases.yaml` (PL + EN parity).

**Voice hang-up (2026-10-10):** a call no longer runs only to the cap —
**"rozłącz"** (or any stop phrase) spoken on EITHER node ends it. During a
call the legs hold `speaking`, so the wake path is deaf and the **stop
sentinel** is the live voice channel: the legs hold a `call-active` runtime
marker, the sentinel's canonical stop is rerouted by the supervisor into a
`call-hangup` marker (plus a spoken "Rozłączam."), both legs' mic pumps poll
it, and the peer's leg follows via EOF on the closed pipe. The caller's
`_place_call` sees the surviving marker and skips its own "Rozmowa
zakończona", so the hang-up is announced exactly once per node. The per-peer `remote_*` fields in
`intercom.yaml` are the seam where future non-Jessica transports (Telegram /
WhatsApp bridges) plug in as differently-shaped peers.

## Telegram bridge (`blazend-telegram`) — first external transport

2026-09-23, first iteration (messages; real calls are MTProto territory a bot
cannot reach — the intercom's peer seam is where a call-capable transport
would plug in). A per-node Python daemon long-polls the Bot API (getUpdates —
CGNAT/GSM-safe, no webhook or inbound port) and delivers messages from
**allowlisted** chats to the room:

- text → spoken through the announce spool ("Wiadomość z Telegrama od …");
- voice note (OGG/Opus ≤ 120 s) → decoded with `opusdec` (opus-tools;
  fallback `ffmpeg`) and played through `jabra_out` under the `speaking`
  marker, after a spoken intro — the sender's real voice in the room.

The sender gets a ✓/✗ confirmation; a stranger's chat is ignored WITHOUT any
reply (the log carries the chat id the operator needs). Setup per node:
BotFather token into `secrets.env` (`BLAZEN_TELEGRAM_TOKEN`), the chat id
from the "ignoring chat" log line into `telegram.yaml allowed_chats`, then
`enabled: true`. An empty allowlist admits nobody — there is deliberately no
"allow everyone" switch.

### Dictated replies (2026-12-28)

With `telegram.yaml reply.enabled: true` the bridge also sends replies back
out. The voice path is deliberately two-step — nothing leaves the house on
the first sentence:

- Trigger forms, all explicit (a bare „odpowiedz …" / "reply …" is not a
  trigger — the intent stands after `email_reply`): PL „odpisz/odpowiedz
  mu/jej/im [,] że …", „odpowiedz na telegramie [,] że …", „odpisz [na
  telegramie] [,] że …"; EN "text him/her/them back that …", "reply to
  him/her/them that …", "reply on telegram …", "text back that …".
- Nothing is sent yet. Jessica reads the reply back with the recipient's
  name — "Do <name>: <text>. Powiedz: potwierdzam, żeby wysłać, albo:
  anuluj." (EN: "To <name>: <text>. Say: confirm, to send it, or:
  cancel.") — and holds it as the pending change.
- Only „potwierdzam" (apply_change) sends it; „anuluj" (cancel_change)
  drops it, and so does `confirm_timeout_s` of silence (voice-policy.yaml,
  default 60 s) — a later „potwierdzam" then finds nothing to confirm. A
  plain „tak" does NOT confirm a dictated reply (the echo-confirmation
  yes-list is a different path; widening it is a later task).
- The send goes through the spool: a request file `{"to": "last", "text":
  …}` lands in `<runtime>/telegram-out/` and is CLAIMED (renamed
  `<id>.json.taken`) BEFORE the bridge sends it, so a message goes at most
  once — a failure after the claim can lose the outcome report but can
  never repeat the message. The outcome comes back as `<id>.done.json`.
- Outcome words and what she says: `sent` → "Wysłane." / "Sent.";
  `nobody` → "Nie ma nikogo, komu odpowiedzieć." / "There is nobody to
  answer."; `disabled` → "Odpowiedzi na Telegramie są wyłączone." /
  "Telegram replies are switched off."; `empty` → "Co mam wysłać?" /
  "What should I send?"; `too_long` → "To za długie. Powiedz krócej." /
  "That is too long. Say it shorter."; `not_allowed`, `unreadable`,
  `send_failed` → "Nie udało się wysłać." / "It did not send."; `unknown`
  (the 5 s wait for the outcome ran out) → "Nie wiem, czy wyszło." / "I do
  not know whether it went."
- The reply path logs the request id and the outcome word only — never the
  text, the sender's name or a chat id. (The inbound allow-list line keeps
  its chat id, as above.)

### A new message to a contact (2026-12-28)

The same path starts a *new* message to a named contact, not a reply to
the last inbound one.

- Sentence forms always name the channel. PL: "napisz do <who> na
  telegramie[,:] [że] <text>", "wyślij do <who> na telegramie …",
  "napisz/wyślij na telegramie do <who> …" (one word there); EN:
  "message <who> on telegram[,:] [that] <text>", "text <who> on
  telegram …". <who> is one or two words — a contact's name or one of
  its aliases.
- `configs/telegram.yaml` holds `contacts:` — a list of
  `{name, aliases: [..], chat: <id>}`, empty by default. The aliases
  carry the inflected forms the owner actually says ("Ani", "Anię"). A
  contact whose chat is not in `allowed_chats` is ignored; the bridge
  logs one warning with the count only.
- With `reply.enabled` true the bridge writes `<runtime>/telegram-contacts.json`
  — `{"contacts": [{"name", "aliases"}]}`, names and aliases only,
  never a chat id — and removes it at every start.
- Jessica matches the spoken <who> to exactly one contact (name or
  alias, case-insensitive, end punctuation dropped; no stemming, no
  fuzzy match). No match, or several, → "Nie znam takiej osoby. Znam:
  …." / "I do not know that contact. I know: …." (up to five names),
  or "Nie mam żadnych kontaktów na Telegramie." / "I have no Telegram
  contacts." when there are none; nothing is pending.
- Otherwise the read-back and the confirm/cancel step are the dictated
  reply's: "Do <name>: <text>. Powiedz: potwierdzam, żeby wysłać, albo:
  anuluj." Only „potwierdzam" sends; „anuluj" or 60 s of silence drops
  it, and a plain „tak" does not confirm.
- The spool request is `{"to": "<contact name>", "text": …}`; the
  bridge resolves the NAME to its chat, and an unknown name gives the
  outcome `no_contact` → "Nie ma już takiego kontaktu." / "That contact
  is gone." The other outcome words and the at-most-once rule are the
  dictated reply's.

### Reading the messages again (2026-12-28)

- The bridge keeps the last 20 allow-listed TEXT messages (sender name
  and text) in memory only — nothing on disk, a restart forgets them;
  voice notes and strangers are not kept.
- Sentence forms: PL „przeczytaj ostatnią wiadomość [z telegrama]" and
  „co napisała" / „co napisał" (only as the whole sentence) read the
  LAST one; „przeczytaj [wszystkie] wiadomości z telegrama" reads ALL of
  them, oldest first. EN „read [me] the last [telegram] message";
  „read [me] my/the telegram messages". The plural form must name
  Telegram: a plain „przeczytaj wiadomości" is the news.
- The orchestrator stages a request file `{"what": "last" | "all"}` in
  `<runtime>/telegram-read/`; the bridge claims it first (read at most
  once), speaks the messages through the same path an incoming message
  uses, and answers `<id>.done.json` with `{"ok": true, "count": n}` or
  `{"ok": false, "why": word}`. The log holds the request id and a
  number or word only.
- Jessica herself says nothing when the bridge spoke; „Nie mam żadnych
  wiadomości z Telegrama." / „I have no Telegram messages." when there
  are none, „Mostek Telegrama nie odpowiada." / „The Telegram bridge
  does not answer." when no answer came in 5 s, and „Nie udało się
  przeczytać wiadomości." / „I could not read the messages." when it
  failed.
- Reading is not sending: it works with `reply.enabled` false too, needs
  no confirmation, and leaves a pending confirmation untouched. The
  bridge's drain thread always runs, once a second, for both spools.
- Scenarios: 29-pl-telegram-read / 29-en-telegram-read.
