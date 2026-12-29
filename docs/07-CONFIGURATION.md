# 07 — Configuration

Configuration lives in YAML files. Two namespaces, two write authorities.

```
/etc/blazen/
├── system.yaml              # SSH-only — sets the safety envelope
├── audio.yaml               # mostly voice-mutable
├── asr.yaml                 # voice-mutable subset (model size)
├── tts.yaml                 # voice-mutable subset (voice)
├── llm.yaml                 # voice-mutable subset (model)
├── wake-word.yaml           # voice-mutable subset (name)
├── intents/
│   ├── system.yaml          # voice-mutable
│   └── plugins/*.yaml       # plugin-installed
├── voice-policy.yaml        # which intents may mutate which keys
└── overrides/
    ├── voice.yaml           # written by the voice path
    └── admin.yaml           # written by the SSH path
```

## Layered resolution

At runtime each component resolves config in this order, last-wins:

1. The shipped default (`/usr/share/blazen/defaults/<x>.yaml`) — immutable.
2. The site config (`/etc/blazen/<x>.yaml`) — set by the admin via SSH or
   image build.
3. `/etc/blazen/overrides/admin.yaml` — SSH path overrides.
4. `/etc/blazen/overrides/voice.yaml` — voice path overrides.
5. Environment variables (`BLAZEN_*`) — only for image build / VM.

Any change reloads only the affected component via `systemctl reload`.

## Audio capture + VAD (`audio.yaml`)

`input:` describes the mic path consumed by `blazend-audio-in` → the
shared-memory ring → `blazend-asr` (see `docs/14` §3a):

- `device` — ALSA name hint; reference HW is the **ReSpeaker 2-Mics Pi HAT**
  (WM8960 codec, overlay `wm8960-soundcard`, ALSA card `wm8960soundcard`).
- `sample_rate_hz: 16000`, `channels: 1`, `frame_ms`, `ring_buffer_seconds`,
  `pre_roll_ms` — ring + framing geometry.
- `input.vad:` — **self-calibrating** energy VAD (linear i16 RMS), mirrored by
  the `blazend-audio-in` CLI flags. It learns the ambient noise floor and scales
  the thresholds off it, so it works without per-install tuning:
  - `open_rms` / `close_rms` — *absolute floors* (safety net).
  - `open_mult` / `close_mult` — headroom over the learned ambient;
    `effective_open = max(open_rms, noise_floor × open_mult)`.
  - `hangover_ms` — trailing silence before `vad.end`.
  - `min_speech_ms` — minimum speech before `vad.start` (rejects clicks).
  Only raise the floors if a very loud, steady room still triggers; normally the
  multipliers adapt on their own (watch `noise_floor` in audio-in debug logs).

Related env (image build / dev only): `BLAZEN_REAL_AUDIO=1` enables the real
voice path in `scripts/dev-run.sh`; `BLAZEN_AUDIO_DEVICE` overrides the device
hint; `BLAZEN_ASR_MODEL` overrides `asr.yaml active` (8 GB Pi → `small`);
`BLAZEN_VAD_OPEN`/`BLAZEN_VAD_CLOSE` override the VAD energy floors for a
low-sensitivity mic (see `vad` keys above).

## ASR domain lexicon (`asr.yaml lexicon:`) — 2026-08-27

Jessica's commands name a small, known world (intents, radio stations, music,
audiobooks). `asr/lexicon.py` aggregates that vocabulary from the catalogs
already on disk — intent trigger phrases (simple alternation regexes are
expanded), `radio.yaml` names+aliases, `news.yaml` source names, the audiobook
catalog + `ontology/books.json` authors, and `music-index.json` — and uses it
two ways:

- `lexicon.correct` (default `true`) — **post-ASR fuzzy repair**: sliding
  token n-grams of the finished transcript are matched (folded + stemmed, the
  shared `audiobook_catalog.text_norm`) against lexicon phrases with stdlib
  `difflib`; a span that is CLOSE (`fuzzy_ratio`, default `0.78`) but not
  already exact is replaced by the canonical spelling. Repairs real misreads —
  "Dżesika, stop!" heard over a playing radio came back as "Jeszcze karp!
  Top!" (paul, 2026-08-27) and now lands as "… stop!". Commands only; memo
  dictation stays verbatim. Corrections are logged (`asr corrected: …`).
- `lexicon.hotwords` (default `false`) — passes a short priority-ordered
  vocabulary head (`hotwords_max_chars`, default `120`; wake forms → station
  names → commands) to faster-whisper's `hotwords=` decoder bias. OFF by
  default for the same reason `initial_prompt` is disabled (far-field prompt
  echo); enable in site `asr.yaml` on clean-mic installs (paul).

Every downstream resolver (radio/music/books) matches exact stems only, so
this layer is what makes a one-character ASR slip survivable.

## Speaker-ID — the owner's voice (`speaker-id.yaml`) — 2026-09-08

Jessica learns WHOSE orders to follow. A WeSpeaker ResNet34 ONNX embedder
(declared under `models:`, installed by `make models`) scores every post-wake
command and follow-up against the owner's enrollment profile — built from the
"naucz się mojego głosu" recordings (and, later, confirmed command clips);
the orchestrator re-arms enrollment (`speaker-enroll` marker) whenever voice
training completes. The ASR stamps `speaker_sim`/`speaker_owner` on
`asr.final` (carried through `nlu.intent`/`nlu.miss` by the Rust NLU).

- `threshold` — max-cosine at/above which the voice is the owner; calibrate
  per site with `scripts/speaker-calibrate.py` (owner recordings vs the
  harvested false-wake clips as real impostors).
- `threshold_wake` (optional, default = `threshold`, never above it) — the
  bar for a post-wake transcript that carries the (verified) wake word. The
  wake word is itself evidence of address, and one bar cannot serve both
  cases: on paul the owner's real commands score 0.41–0.71 while TV p99 is
  0.50 (site value `0.40`). Wake-less follow-ups keep the strict `threshold`.
- `enforce` — `false` = log-only (journal shows what WOULD be dropped);
  `true` = a foreign voice gets the quiet low "plumknięcie" blip
  (`audio.yaml earcons.foreign_voice`, rate-limited) and the command is
  DROPPED — except `allow_any_voice` (stop, volume…), which any voice may
  run, and the wake-less stop sentinel, which never checks the speaker.
- Soft everywhere: no model file, no profile, unreadable config → no fields
  on the wire → every consumer trusts the voice (pre-feature behaviour).

## Confirmations + the learning loop (2026-09-08)

An actionable intent whose whisper confidence sits below `asr.yaml
confirm_conf` (0.7) is echoed back — "Zrozumiałam: «…». Potwierdzasz?" — and
resolved wake-less through the follow-up window: confirmation executes
(stamped confidence 1.0), "nie" cancels ("Wycofuję."), an emotional reply
("zamknij się", "spierdalaj") cancels with "Przepraszam." and a strong error
label, a different real command is a CORRECTION (runs instead), silence or
babble cancels silently. Safety/no-op intents (stop, volume, wake_ack,
dialog openers) never enter the dialog; the `confirm-pending` marker keeps
the brain out of the answer turn.

Every outcome — plus foreign-voice discards and closed-list not-understoods
— appends a labelled event (text, intent, confidence, speaker_sim, clip
copy) to `<state>/learning/events.jsonl`. `make learn-sync` (paul, the ML
server) pulls jessica-ts labels over SSH and consumes them: corrected
phrases → `learning/lexicon-boost.yaml` (loaded into the lexicon's command
tier), denied/unconfirmed/foreign clips → wake-negative candidates (usual
screening), confirmed clips → speaker-profile refresh.

Since 2026-12-21 every command that actually runs is also logged, as outcome
`executed` (with `speaker_owner` and the clip), so the nightly run can learn
from successes, not only failures. `learning/clips` keeps the newest 2000.

Since 2026-12-24 every wake decision is a row too: outcome `wake_fired`
(reason `command`, or `no_command` when she answers "Słucham?") or
`wake_rejected`, with `ts` of the detection, `score`, `reason` and, when the
window was scored, `speaker_sim`. Reasons: `below_threshold` (a near-miss;
`blazend-wake` publishes it as `system.event kind=wake_near_miss`),
`no_wake_word`, `hallucination`, `no_words`, `low_confidence`, `too_quiet`,
`too_short`, `self_speech`, `stale`, `other_capture`. The rows carry no text;
the ASR writes them, on every node.

## Continuous learning (`learning.yaml`) — 2026-12-21

`listen:` drives **`blazend-listen`**, a read-only consumer of the audio ring
that keeps every stretch of sound above `min_rms` as a segment of at most
`max_s` (FLAC, WAV without soundfile) under `<state>/heard/YYYY-MM-DD/`, with
one `index.jsonl` row per segment (`ts`, `file`, `dur`, `rms`, `peak`,
`playing`). It never keeps audio while the `speaking` marker exists (Jessica's
own voice). Day directories older than `retention_days` (30) are deleted.

- `enabled` — **`false` in the appliance default**: recording the room
  continuously is a per-site decision (paul turns it on in
  `~/.config/blazen/learning.yaml`).
- Voice control, any voice (privacy): `listen_pause` ("nie nagrywaj",
  "przestań się uczyć" / "stop recording"), `listen_resume` ("możesz
  nagrywać" / "you can record again"), `listen_status` ("czy mnie nagrywasz?"
  / "are you recording?"). The pause is a persistent `heard/paused` marker,
  so it survives reboots. "Przestań słuchać" is still `go_to_sleep`.
- `min_rms` 150, `silence_s` 0.8, `min_s` 0.5, `pre_s` 0.3 — segmentation.

`commands:` turns on **hybrid command recognition** in the brain. The regex
fast path (`blazend-nlu`) still goes first. On a miss, the utterance is
embedded (e5, `embeddings.yaml`) and compared with the example sentences in
`configs/command-examples.yaml` plus learned ones
(`<state>/learning/command-examples.jsonl`); the index lives at
`<state>/command-index.{npy,json}` and is reloaded when the nightly run
rebuilds it.

- A best match ≥ `accept` (0.92) that leads the next intent by `margin`
  (0.03) and has **no parameters** runs directly (`route: rag`).
- Otherwise the LLM gets the persona, the candidates ≥ `consider` (0.83) and
  the rule "answer `POLECENIE: <command sentence>` or just talk". A named
  command is resolved by the regex triggers (so parameters such as the
  station come out right) and runs as `route: llm`; anything else is a normal
  conversational reply — no more bare "Nie zrozumiałam". The LLM is told not
  to introduce itself.
- Only intents listed in `command-examples.yaml` are reachable this way; reboot,
  shutdown, SSH, cloud, calls and fabric stay exact-phrase only (a Tier 0 test
  pins this). Chosen commands go to the orchestrator as ordinary
  `nlu.intent`, so confirmation, the speaker policy and the learning log apply.
- `enabled` is `false` in the appliance default (Bielik 1.5B on the Pi is too
  slow and unreliable for the LLM step); paul enables it.

`nightly:` drives **`blazend-self-improve.timer`** (02:00, oneshot
`python -m blazend.domains.ai_orchestrator.adapters.rpi5.learning`). Each
step is best-effort and the run writes `learning/reports/<day>.md` + `.json`:

1. **Transcribe** new `heard/` segments with the whisper at `whisper.url`
   (`scripts/whisper_server.py`; when it is down and `whisper.server_cmd` is
   set, the run starts it and stops it afterwards) and score each with the
   owner speaker-ID → `heard/<day>/transcripts.jsonl`. When other processes
   hold more than `gpu_guard_mib` of VRAM, the run first waits up to
   `gpu_wait_min` minutes (default 45; a model that unloads when idle), and
   skips the step only if the VRAM is still held then (a game). Order
   (2026-12-24): segments where the wake detector fired or nearly did, then
   those with a command scored as the owner's voice, then the rest, oldest
   first; the report counts done and waiting per kind. (The segment's own
   owner score exists only after transcription.) What `max_segments` or the
   window leaves over is learned from on the night it is transcribed.
   `max_segments` is the appliance default per-run budget (raised 4000 →
   6000 after the night review of 2026-12-24 found 2278 segments waiting).
2. **Executed commands** (`events.jsonl` outcome `executed`) become examples
   of their intent unless a `negative_reaction` / `not_understood` / `denied`
   / `repeat_after_prompt` follows within 30 s.
3. **Review** — every `not_understood` turn and every owner-voiced heard
   segment that names Jessica with no event within 20 s goes to the LLM
   (`llm.yaml` `command` task) with the five nearest commands. Its answer
   counts only when its command sentence passes the **real regex triggers**
   to that intent, parameters included.
4. **Apply** — `learning/command-examples.jsonl` (newest
   `examples_per_intent` per intent) + the lexicon boost; the command index
   is rebuilt and the brain hot-reloads it. The files are first copied to
   `learning/versions/<day>/`; `… learning --rollback <day>` restores them.

Never learned: deleting/forgetting phrases (`DESTRUCTIVE`, also ignored when
loading), ≤ 3-word phrases with a pronoun ("wyłącz to" — the meaning depends on
what is playing), intents outside `command-examples.yaml`. The run starts only
inside `window` and stops transcribing/reviewing when it closes (the rest waits
for the next night); `--force` ignores `enabled` and the window (and the workshop then works
towards its next `deadline` instead of calling the run too late), `--dry-run`
learns nothing (transcripts are still cached), `--no-gpu` skips the GPU steps.
`enabled` is `false` in the appliance default; paul enables it with
`whisper.url: http://127.0.0.1:8091` and its `.venv-whisper` server command.

`nightly.wake:` (dev rig only — it runs the repo's `scripts/train-wake.py` /
`eval-wake.py` from `repo/.venv-train`) harvests wake material from the
transcripts: an owner-voiced segment that **starts** with the name gives its
first 1.5 s as a positive (`<samples>/auto-positives/`, every 5th to
`auto-holdout/`, never trained on), unless the detector stayed silent (below);
speech that never names Jessica, cut to
12 s, becomes a negative (`auto-negatives/`, `negatives_per_night`, oldest
dropped past `negatives_cap`). With `min_new_positives` new positives, ≥ 1 h
of window left and the GPU free, a candidate is trained on curated + auto
material and scored against the live `model` on `holdout_neg` (fires/h) and
the held-out positives (`auto-holdout/` + `live-positives/`, at least
`min_holdout_positives`) at `threshold`. It replaces the model only when it is
no worse on both and better on one; the old one stays as
`jessica.onnx.bak-<day>` and only `blazend-wake` restarts. The report lists
both scores.

The report also counts the segments that name Jessica by what the detector did:
fired, rejected (per reason), or nothing (`mentions`; `unlogged` = recorded
before the first wake row). An **owner-voiced** one the detector did not fire
on is a missed wake, or a transcript that is wrong: it is never trained on by
itself. The run lists it in `learning/wake-candidates.jsonl` (clip reference,
no text) and the report says how many wait. The owner listens to the clip under
`heard/` and decides:

```bash
L="python -m blazend.domains.ai_orchestrator.adapters.rpi5.learning"
$L --wake-candidates                                  # list
$L --confirm-wake 2026-12-22/181500-000000.flac       # name at the start
$L --confirm-wake 2026-12-22/181500-000000.flac@3.5   # name starts at 3.5 s
$L --reject-wake 2026-12-22/181500-000000.flac
```

A confirmed clip joins `auto-positives/` / `auto-holdout/`. Candidates expire
with their recording (`listen.retention_days`).

`nightly.morning_summary:` (phase 5) — the report's one-sentence summary
(`summary` / `summary_en` in `reports/<day>.json`, numbers spelled out with
Polish agreement) is spoken **once**, after the reply to the first command of
the day past `after_hour` (8) — not at the wake itself, which would talk over
the command. It waits for 3 s of quiet, never speaks over playback or a guided
dialog (it then stays due for the next command), and only a report from a run
that started today counts; `<day>.spoken` marks it said. The
`learning_summary` intent ("czego się nauczyłaś?", "jak ci poszła nauka" /
"what did you learn last night") reads it any time, or says there is no report
yet. `enabled: false` in the appliance default; paul enables it.

### Scorecard (`nightly.scorecard:`) — 2026-12-24

The last step of the night asks whether Jessica got better or worse. It writes
`learning/scorecards/<day>.json` and a "Karta wyników" section in the report. A
card holds counts and ids (`learned:radio_play#1f2e3d4c`), never utterances.

- **replay** — every example in `command-examples.yaml` and every one learned up
  to the *previous* night, resolved as the brain does it (regex triggers, then the
  command index), with the examples as they were `before` the night and as they are
  `after` it. `regressed` lists the ids lost since the last card, or whose
  parameters are no longer found. The LLM is not asked: an utterance it would
  decide counts as recognised when the right command is the first candidate
  (`by_route.llm` counts those). `held_out` asks the index with the example's
  own sentence taken out, since an example always finds itself.
- **events** — commands executed, not understood, confirmations asked, negative
  reactions (and those within 30 s of a command), repeats after a prompt, with
  rates and their denominators (`n`). `wakes` / `false_wakes` are `null` when
  `events.jsonl` has no `wake_fired` / `wake_rejected` rows; a rejection with the
  reason `below_threshold` is not a wake. There are no latencies: the events carry no timings.
- **rag** — MRR after the retrieval tuning, hit@5 before it.
- **tests** — empty at night (too slow); for a later step that changes code.

The verdict (`better` / `same` / `worse`, with reasons) compares a card with the
previous one, on the examples both have, and with its own `before`. It is `worse`
when replay accuracy falls by more than `replay_drop` (0) or more than
`max_regressed` (0) examples are lost. A rate decides only when both cards have at
least `min_events` (50) behind it and it moved by `rate_change` (0.15). Nothing is
rolled back automatically. `enabled: false` turns the card off.

`… learning --scorecard --day DAY` prints a stored card, `--scorecard` alone
measures the present state, `--compare DAY1 DAY2` prints the verdict (exit 1 =
worse, 2 = no such card). None of them writes anything.

The morning summary gets one clause when the verdict is not `same`. With `health`
(true), it also gets the sentence of `llm-gate health` when that finds a problem;
the check gives up after `health_timeout_s` (30), and is skipped where systemd
cannot list its sockets, because it might then load an on-demand model.

### Night workshop (`nightly.workshop:`) — 2026-12-24

After the scorecard, the night's proposals become coding tasks for `llm-gate code
--ladder` and the result a branch `night/<day>`. What it does, the safety rules and
the rollback: [`26-NIGHT-WORKSHOP.md`](26-NIGHT-WORKSHOP.md).

| Key | Default | |
|---|---|---|
| `enabled` | `false` | run the stage |
| `apply` | `false` | install a branch that passes everything; `false` = propose only |
| `repo` | `""` | your checkout of this repository; empty or missing = skipped |
| `ref` | `main` | the branch that is deployed; the night starts from it |
| `max_tasks` | `3` | tasks per night, small ones first (1 to 8) |
| `deadline` | `"05:30"` | the ladder starts nothing after this local time |
| `purpose` | `selfimprove` | llm-gate budget line; needs a cap in `agent.yaml cascade.purposes` or `llm.yaml budget.daily_caps` |
| `max_usd` | `0.0` | API dollars per night; 0 = Claude only through the subscription |
| `slot` | `""` | llm-gate GPU slot; empty = the site's `cascade.slot` |
| `gate_timeout_s` | `3600` | limit for `make test-fast` on the branch |
| `restart_units` | `[]` | units restarted after an install, in this order; empty = nothing is installed |
| `health_cmd` | `scripts/llm-gate-health` | must exit 0 before and after an install; a relative path starts at the repository; empty = check the units only |
| `keep_days` | `7` | workspaces and backups older than this are deleted |

It also needs `.venv` in `agent.yaml worktree.link`. `… learning --workshop-dry-run`
prints the tasks, `--workshop` runs only this stage (both take `--day`), and
`--workshop-rollback DAY` puts back the code from before that night. A nightly run
with `--no-gpu` leaves the workshop out.

`push:` — an appliance that can't be pulled from (jessica-ts: GSM stick, NAT,
offline for days) **pushes** its learning material to the learning host instead:
`blazend-learn-push.timer` (01:30, `Persistent=true` so an offline node pushes
when it is back) rsyncs `<state>/learning/{events.jsonl,clips/}` to
`<to>:<remote_dir>/` over Tailscale SSH (BatchMode — the same path the intercom
uses; `bwlimit_kbps` caps a metered link). A failed push is logged, not a failed
unit. paul's nightly run then learns from every `learning/remote-<node>/events.jsonl`
(new rows by line offset, since pushed events arrive late): executed commands
become examples and not-understood turns go to the review, under the same rules.
`to: ""` = off (default); jessica-ts sets `to: beret@paul-ts`,
`remote_dir: .local/share/blazen/learning/remote-jessica-ts` (the directory
`scripts/learn-sync.py` also reads).

## Wake gate, wake-word confidence floor, read-only confirmations (2026-12-03)

Journal audit (paul 14.11–03.12: 182 wakes, ~6 real; jessica-ts: three real
"Dżesika, jak sport" dropped in a row, every correctly heard command ending
`unconfirmed`). The capture window starts 2 s **before** the detection, so a
real wake's transcript contains the wake word; three `asr.yaml` keys use that:

- **Capture window (2026-12-20):** the post-wake window is accumulated from
  2 s before the detection through the end of the command. It used to be
  re-read from the 6 s ring afterwards, which returned only the last 5 s for a
  slow or long command — without the wake word — and gave the wake-negative
  harvest clips that never held the trigger sound. A wake with no command
  after it is now harvested too (`*_nocmd.wav`).
- `wake_gate.owner_exempt` (default `true`) — `true` lets long wake-less
  speech in the owner's voice through to the NLU; `false` drops it silently
  like any other (use where the owner talks or dictates near the mic — paul).
- `wake_gate.verify_wake_word` (default `true`) — the `lexicon.hotwords` bias
  can write "Dżesika" onto TV speech and loop on a real command. A looped
  transcript, or a long one with the wake word in a voice that is not clearly
  the owner's, is re-decoded once without the bias; if the wake word does not
  survive, the gate treats the transcript as wake-less. Unsure wake-less
  speech (below `min_final_conf`) in a foreign voice is a silent false wake,
  not a spoken "Nie zrozumiałam".
- `wake_gate.enabled` (default `true`), `wake_gate.max_words` (default `4`) —
  a post-wake transcript **without** a wake-like token (fuzzy: "Dezika",
  "Dreszka", "Dziecika" count) that is longer than `max_words` and not in the
  owner's voice (`speaker_owner`, when speaker-ID is enrolled) is TV/room
  speech that fooled the wake model. It is dropped **silently** — `error`
  code `asr.false_wake`, no cue, no repeat-to-learn count — and harvested as
  a `speech` wake negative. Whisper repetition loops without the wake word
  ("Kraków" ×N) take the same path (harvested as `notext`). Short wake-less
  transcripts still pass, so a command whose wake word whisper clipped
  ("Włącz dwójkę") keeps working. **Voice-first note:** the silent drop only
  affects long speech that never names Jessica; a user who is ignored repeats
  with the wake word, which always passes the gate.
- `min_final_conf_wake` (default `0.35`, capped at `min_final_conf`) — the
  confidence floor for a transcript that **contains** the wake word. It is
  published with its real (low) confidence, so the fast-path router still has
  to match it and actions still go through the confirmation dialog.
- `confirm_skip_with_wake` — read-only spoken intents (time, date, weather,
  rain, sport, news, help, lists, memory count) that skip "Potwierdzasz?"
  when the transcript carries the wake word: answering costs no more than
  asking, and "stop" interrupts it. Actions always keep the dialog; a Tier 0
  test pins the shipped list to read-only tools.
- `confirm_skip_with_wake_owner` (2026-12-21) — play-type actions
  (`radio_play`, `music_play`, `media_play`, `media_resume`, `audiobook_play`)
  that skip the dialog when the transcript carries the wake word **and**
  speaker-ID marks the owner. A wrong guess costs one "stop"; calls,
  reminders, notes and shutdown keep asking. A plain yes/no answering a
  pending "Potwierdzasz?" is exempt from the voice check (a one-word reply is
  too short for speaker-ID); a different command in a foreign voice is not.
- `endpoint_peak_ratio` (default `0.2`; `0` = absolute only) — end of speech
  for wake commands and follow-ups is relative to the loudest speech so far:
  a tick counts as speech only at ≥ ratio × peak. With the TV on, the absolute
  `min_capture_rms` never saw silence and a 1 s answer was recorded for 12 s.
  Memo dictation keeps the absolute floor.

The harvest ring keeps the newest 600 clips (was 200 — paul filled it in under
four weeks). Lexicon repair additionally never rewrites into a phrase shorter
than 4 letters ("także"→"tak", "niego"→"nie"), requires multi-word repairs to
hold token by token with at least one token already right, and carries a
longer list of everyday words that are never a misheard entity.

## ASR confidence floors + wake-less STOP (2026-09-08)

Whisper's confidence separates noise from speech cleanly in practice (noise
decodes at 0.31-0.49, real commands at 0.6+), so two floors gate ACTING on a
transcript — wake sensitivity is untouched:

- `asr.yaml min_final_conf` (default 0.5) — main post-wake commands below it
  are dropped with the not-understood cue ("Kraków ×3" at 0.47 once started
  Radio Kraków in a silent room).
- `asr.yaml followup_capture.min_conf` (default 0.6) — wake-less conversation
  turns need MORE confidence than wake-gated commands; below it the
  conversation closes instead of feeding the LLM.

**Wake-less STOP sentinel:** while a stream plays or a long reply is being
spoken, the Jabra DSP attenuates the mic and "Dżesika, stop!" can score below
even the wake near-miss band. Any short VAD utterance (0.25-4 s) during her
own activity therefore arms ONE ASR stop check (rate-limited 5 s): the last
4 s are transcribed and only a short (≤6 tokens), confident (≥0.5),
unambiguous stop phrase ("stop", "przestań", "dość", "cisza", "zamknij się",
"rozłącz"; EN assets retained) routes — as a canonical "stop", which the
engine accepts even asleep. During an active intercom call (`call-active`
marker) the supervisor turns that stop into a voice hang-up instead — see
docs/04 §intercom. Everything else is silently discarded (no chat fallback, no
reply). `BLAZEN_STOP_SENTINEL=0` disables the arming (and the marker below).

The VAD source side (fixed 2026-10-10): `blazend-audio-in` normally runs its
VAD only inside a wake/button-activated listen window, so during playback —
when the duck kills the wake path — no `vad.end` could ever arm the sentinel
(it shipped dead; its Tier 0 tests inject envelopes past the source). The
orchestrator now mirrors the sentinel's activity gate into the
`activity-listen` runtime marker (reconciled every 0.3 s alongside audio-out),
and while that marker exists audio-in free-runs the VAD with no activation.
Flood risk stays bounded: the 5 s rate limit and the strict stop match are
unchanged, and the marker exists only while Jessica herself makes sound.

## Secondary sensor mic (`audio.yaml ambient_mic:`) — 2026-08-31

A dedicated second microphone (not the voice mic) as Jessica's room sensor.
OFF unless `device` names an ALSA capture (the Pi ships none; paul uses its
built-in ALC269VC). Every `interval_s` the orchestrator — only while the
speaker is idle and no dialog is pending — records `sample_s`, keeps the
MEDIAN 200 ms-block RMS as `ambient.rms` in state.json, and with
`auto_volume.enabled` adds to the user's own volume in a loud room: nothing at
`quiet_rms`, `boost_pct` points at `loud_rms` (linear in between, never past
`max_pct`, at most `step_pct` per cycle, applied between playbacks — never
mid-stream). It never goes below what the user chose (`audio.volume`, kept
across restarts), and a spoken volume command starts the boost over. Until
2026-12-25 it was an absolute `min_pct`…`max_pct` range, which overrode every
"ciszej" within minutes; `min_pct` is no longer read. The same mic powers
`make speaker-check` (closed-loop speaker verification via FFT tone bins).

## Output loudness leveling + speech compression (`audio.yaml`)

`blazend-player` (radio / music / audiobooks) runs an output-side dynamics chain
so every source plays at the **same real level** — a quiet Wolne Lektury
audiobook (~-20 LUFS) no longer disappears under radio. The player measures its
**own output** and slews a gain toward the target; `RadioControl` passes the
config as CLI flags (`voice_output/adapters/rpi5/radio_control.py`).

- `leveling:` — **always on, every source.** `target_dbfs` is the output RMS the
  leveler holds; quiet content is lifted up to `max_boost_db`; `limit_dbfs` is a
  brick-wall ceiling so leveling/compression never clip. The gain moves slowly
  when boosting (no pumping) and fast when taming a loud passage. Spoken-word
  playback (books/podcasts, `speech=True`) levels toward `speech_target_dbfs`
  (default -12) instead of `target_dbfs` — audiobooks play as loud as the limiter
  allows, music/radio keep their headroom. Set `enabled: false` (or run the
  player with `--no-level`) to disable.
- `compression:` — **spoken-word only** (books/podcasts; `speech=True`), **never
  music/radio** (their dynamics are preserved). A downward compressor above
  `threshold_dbfs` at `ratio`, plus `makeup_db`, evens out quiet/loud speech for
  maximum intelligibility.

The player logs the live level every ~5 s (`out_dbfs`, `level_gain_db`) so you can
watch the real output volume it's holding. Manual volume (`głośniej`/`ciszej`,
`audio.volume`) still rides on top via the Jabra ALSA mixer. Not covered here:
Jessica's TTS voice + voice memos play through the separate `blazend-audio-out`
(Piper) service — same compressor is a planned follow-up there.

## Audible state cues (`audio.yaml earcons` + `phrases.yaml cues`)

Blind-first feedback about what Jessica is doing. Flags in `audio.yaml
earcons:`; spoken cue text (PL/EN) in `phrases.yaml cues:`.

Since 2026-08-27 `phrases.yaml` (v2) is the **full message catalog** — beyond
`cues:` it holds `messages:`, `plurals:`, `tables:` and `prompts:` for every
fixed user-facing string on the Pi surface, consumed via `blazend.i18n`. See
`docs/21-TRANSLATIONS.md` for the translator workflow and
`docs/13-LANGUAGES.md` §4.3 for the schema. Site installs can override any
single key in `<site>/phrases.yaml` (normal config layering).

- `wake_chime` — instant rising chime on "dżesika": "speak now". Back to `true`
  since 2026-08-04 (the retrained wake model brought false wakes to ~2/h).
- `processing_tick` (+ `processing_tick_s`, default 5) — a soft low tick every
  few seconds while Jessica works in silence: armed on wake (capture + whisper)
  and again when the brain blocks on the LLM (`thinking`); cancelled by
  whatever answers first (reply, cue, playback). Never ticks over playback or
  speech. Saying "dżesika, stop" mid-wait cancels the turn: the ticking stops,
  "Anuluję." is spoken, and the LLM's late answer is dropped — the full
  know-the-state-by-sound loop: chime = listening, ticks = working,
  voice/music = answered, silence after "stop" = cancelled.
- `error_tone` — spoken "Nie zrozumiałam." (ASR heard sound but no words) and
  "Słucham?" (capture window closed empty). Both cooldown-limited so a
  false-wake burst can't chant.
- `thinking` (default `true`) — spoken "Chwileczkę." when the answer will take a
  while: the brain announces it before blocking on LLM generation
  (`system.event kind=thinking`), and the orchestrator says it before publishing
  a tool reply long enough (≥120 chars) that its XTTS render leaves seconds of
  dead air. One cue per question (6 s cooldown); muted while a stream plays.
- The asleep brush-off ("Śpię — powiedz „Jessica”…") is spoken only for short,
  command-like utterances (plausibly the user with the wake word dropped by
  ASR). Long mid-stream prose reaching the engine asleep is overheard TV/radio
  after a false wake — it gets silence, and never wakes her.

## Hands-free voice runner (`wake-word.yaml`)

The single-process hands-free loop (`blazend.domains.voice_input.adapters.rpi5.voice.runner`, started by
`scripts/voice-run.sh` / `python -m blazend.domains.voice_input.adapters.rpi5.voice`) owns ASR → engine → Piper
in one process that reads the Rust audio ring directly — only `blazend-audio-in`
and `blazend-wake` run alongside it, so there is no ALSA device contention. It
subscribes to `wake.detected`, plays an acknowledgement, then captures a **fixed
window** straight from the ring (no energy VAD — the quiet WM8960 HAT fragments
short utterances), transcribes Polish-first/English-fallback, routes through the
assistant engine, and speaks the reply; due reminders fire on a 1 s ticker. The
HAT button delimits its own held window as a push-to-talk fallback.

**Alarms (2026-08-21):** the full voice surface is "przypomnij mi [kiedy] o
[czym]", **"obudź mnie o 6:30"** (stored as category `alarm`; rings verbosely —
"Pobudka! Jest godzina szósta trzydzieści. Pobudka, wstawaj!" with the hour in
Polish words), "jakie alarmy/budziki/przypomnienia" to list, and "skasuj/usuń/
odwołaj/anuluj/wyłącz alarm [o 6:30]" to cancel by time or the next upcoming one
(`context.delete_reminder` → `MemoryStore.cancel_reminders`); "usuń wszystkie
[moje] przypomnienia" cancels all of them, "usuń wszystkie budziki" the alarms only.
Since 2026-12-25 times may be words ("o siódmej trzydzieści", "w piątek o 9", "za
tydzień o 8", "za tydzień w piątek o 9" or "w przyszłym tygodniu w piątek o 9" for the
Friday of the next calendar week) and
dates ("31 grudnia o 9", "pierwszego stycznia na ósmą", "3.02 o 8", "pierwszego o 9": the next one unless
the year is said; a day without an hour is asked about, but a part of it has a usual one: "jutro rano" 08:00, "w południe" 12:00, "po południu" 15:00, "wieczorem" 19:00, "w nocy" 22:00, "tonight" 20:00); a reminder for another day is read with its day ("jutro o 09:00", "w
piątek o 09:00", "31 grudnia o 09:00": `reminder.at_*`, tables `on_days` and `months`
in `phrases.yaml`); and "usuń przypomnienie o herbacie" cancels by
subject; when several fit she reads them and cancels none
(`reminder.delete_which`, `reminder.delete_no_match` in `phrases.yaml`). "Usuń
przypomnienia na jutro" and "jakie mam przypomnienia na jutro" mean that day
(`reminder.for_*`, `reminder.none_for_day`, table `for_days`); with a part of the day
("na jutro rano", "co mam na dziś wieczorem", "tonight") only that part of it
(`reminder.part_*`; the hours are in `DayPart`, `jessica-core`). Firing is atomic
(a restart can't double-ring; a Pi off past the due time rings once, late). A
reminder due while a stream owns the Jabra stops the stream first — a budzik
outranks the radio.

- `wake-word.yaml conversation:` (2026-08-30) — **conversation mode**. With
  `followup: true` (default), after Jessica speaks an LLM chat reply she
  plays the familiar wake chime ("I'm still listening" — the blind-first
  cue) and opens a wake-less answer window (`asr.yaml followup_capture:`,
  silence-terminated, default 12 s max / 1.2 s silence / 5 s lead-in).
  Quiet simply closes the exchange — she never nags. `history_turns`
  (default 6) is how many chat exchanges the engine feeds back to the LLM
  so multi-turn talk keeps its thread; history clears when the conversation
  window expires. Wake events are suppressed while the answer window is
  armed (speech lands as the follow-up anyway — "stop" in it still acts).
- `wake-word.yaml capture_window_s` (default `4.5`) — the post-wake capture
  length in seconds. Env override: `BLAZEN_CAPTURE_S`.
- `BLAZEN_WAKE_THRESHOLD` (unit env, default `0.8`) — the wake score threshold,
  overridable per site in `blazen.env` (2026-08-27). Rooms/mics differ; the
  detector logs `wake near-miss` at info (and in `learning/events.jsonl`) for scores in `[0.6·thr, thr)`, so a
  real "dżesika" landing under the threshold is visible in the journal and the
  site value can be calibrated from evidence instead of guessed.
- `wake-word.yaml require_wake` / `conversation_window_s` — wake gating: each
  acted-on utterance re-opens the follow-up window.
- `wake-word.yaml harvest_false_wakes` (default `true`) — when a wake fires but
  the capture yields no command, ASR saves the window to
  `/var/lib/blazen/wake-negatives/` (newest 200 kept). Screened clips feed
  `train-wake.py --neg-dir`, so every false activation hardens the next wake
  model. On-device only; screen before ingesting (a distant real "dżesika"
  lands in the same branch).
- **Judging a wake model (2026-12-20):** `scripts/eval-wake.py MODEL.onnx
  --neg DIR_OR_WAV… --pos DIR` slides the classifier over whole recordings the
  way `blazend-wake` streams them and reports **false fires per hour** and the
  per-file fire rate of positives. The clip-level numbers `train-wake.py`
  prints looked fine for a model that fired ~29×/day on TV. `--dump-hard
  OUT.npz` (with `--hard-thr`, `--sample-every`) saves the windows a model
  fires on from continuous speech (e.g. an offline recording of the radio
  streams in `radio.yaml`); `train-wake.py --hard-npz OUT.npz` trains on them
  (hard-negative mining). `train-wake.py` now uses the whole length of every
  real negative clip, not its first 3 s.
  Measured 2026-12-20 on paul: 2.7 h of clean stream audio from four stations
  made **no measurable difference** on a held-out station (the current model
  already fires only ~1.5×/h on clean broadcast speech). The live false wakes
  are TV speech through the room and the Jabra, so the material that matters
  is the harvest directory — clips saved since the capture-window fix hold the
  trigger sound; retrain on those, and judge the result with this tool.
- Runner env (rig/dev only): `PTT_OUT` (ALSA `aplay -D` output device),
  `BLAZEN_PIPER` (piper binary), `BLAZEN_BUTTON=0` to disable the GPIO button,
  `BLAZEN_BUTTON_CHIP` / `BLAZEN_BUTTON_LINE` (default `gpiochip0` line `17`).
- Status-LED env (HAT APA102 over SPI0, `blazend/led_hw.py`; fail-soft to a
  no-op when there's no SPI device): `BLAZEN_LED=0` disables the hardware LED;
  `BLAZEN_LED_BUS` / `BLAZEN_LED_DEV` (default `0` / `0` → `/dev/spidev0.0`),
  `BLAZEN_LED_COUNT` (default `3`), `BLAZEN_LED_BRIGHTNESS` (0–31, default `8`),
  `BLAZEN_LED_ORDER` (default `bgr`; set e.g. `rgb`/`grb` if a clone HAT shows
  the wrong colours). Cycle every colour to check wiring: `python -m
  blazend.domains.systems.adapters.rpi5.led_hw`.

## Startup greeting + capabilities (`system.yaml`)

`startup_greeting` makes Jessica introduce herself once, spoken by the orchestrator
when the pipeline comes up (so a screenless user hears the system is alive). It is
**Polish-first**, uses `languages.default`, and since 2026-08-22 it is a
**personal introduction**: `{name}` in the text expands to `, <owner>` when the
owner's name is stored in the profile ("nazywam się …" / `context.set_name`) and
to nothing otherwise:

```yaml
startup_greeting:
  enabled: true
  delay_s: 8          # grace for TTS + audio-out to subscribe before speaking
  pl: "Cześć{name}! Tu Dżesika, twoja asystentka głosowa. Jestem gotowa do pomocy."
  en: "Hi{name}! This is Jessica, your voice assistant. I'm ready to help."
```

**Quiet hours:** an ISO timestamp in `/var/lib/blazen/quiet-until` suppresses the
greeting until that moment (e.g. an appliance delivered to a client overnight —
silent boots until 10:00, then a scheduled `rm` of the marker + orchestrator
restart speaks the introduction). A malformed marker never mutes forever. (ISO timestamp, naive or zoned — `date -d "tomorrow 07:00" -Is` works; since 2026-10-12 a zoned stamp no longer crashes the greeting task.)

**"What can you do?"** is a fast-path intent (`what_can_you_do` in
`intents/system.yaml`, `action: say`) that speaks a canned bilingual capability
summary instantly; deeper "how does X work?" follow-ups fall through to the brain,
whose `llm.yaml` system prompt lists the same functions so it can explain + advise.

## Conversation engine — local LLM + cloud layers

Freeform chat is **on-device first**: `llm_gate.llm.localllm.LocalLlm` (the
llm-gate package, [`domains/llm-gate`](../domains/llm-gate/); blazen's own copy
under `domains/local_ai/` was removed 2026-12-23)
loads the GGUF named by `llm.yaml active_model` (override `BLAZEN_LLM_MODEL`)
and answers locally. Model files resolve to `<models>/llm/<active>/<file>`,
where `<models>` is `BLAZEN_MODELS_DIR` (else `<repo>/models`, as
`blazend.llm_gate_host` tells the package) and `<file>` is
`models.<active>.cpu.file` from `llm.yaml` — the exact layout
`scripts/install_models.py` writes. The runtime binding (`llama-cpp-python`,
the `runtime` extra) is imported lazily, so a host without it (or without the
GGUF) simply reports the local engine as unavailable and falls through.

Backend selection is **task-based** via the brain's `ModelRouter`
(`llm_gate.routing.model_router`), configured in
`llm.yaml` `routing:`. **Decision 2026-07-13 — node-local processing:** every
task (`command`, `recommend`, `open_qa`) routes to the on-device **Bielik 1.5B**
only, which is also `active_model` (the unrouted default). No LLM hop leaves the
Pi — not to paul's Ollama, rachel's MLX, or OpenAI. The `backends:` catalogue
keeps the mesh/cloud entries, so re-enabling them is a one-line list edit per
task (the previous locality-aware orders are preserved in a comment in
`llm.yaml`). See [`05-MODELS.md`](05-MODELS.md#task-based-routing-the-brains-modelrouter)
for the router mechanics and the book/music RAG. Exception kept by user choice:
the **news brief** still composes via `OPENAI_API_KEY`/`GEMINI_API_KEY` (from
`/etc/blazen/secrets.env`) when present, with the keyless RSS tiers as the floor;
weather/rain stay keyless Open-Meteo. TTS is likewise local: the voice cache
(pre-rendered XTTS phrases) → Piper `pl_PL-gosia-medium`; live XTTS on paul is
disabled (empty `BLAZEN_TTS_XTTS_URL` in `blazend-tts.service`).

"Node-local" is per node: the shared `llm.yaml` task lists are the **Pi's**
policy. A Linux GPU node (paul) has no on-device Bielik, so its agent overrides
the task policy to its own mesh-resolved Ollama (`_NODE_LOCAL_TASKS` in
`linux/agent/src/jessica_linux/node.py`) — every node reasons on its own
hardware, none forks the appliance config.

### paul as the higher brain — Claude → ChatGPT → Bocian (2026-12-21)

**Owner opt-in 2026-12-21**, a deliberate exception to the node-local rule: paul
is the LLM backend for every Jessica client, and open conversation may use the
cloud. The split:

| What | Where it is answered |
|------|----------------------|
| Voice commands (regex, by meaning, or the LLM's `POLECENIE:` decision) | **Bocian-S on paul** (on-device); Bielik 1.5B on a Pi when paul is unreachable |
| A plain conversation reply | **Claude → ChatGPT → Bocian-S** (first that answers) |
| Nightly learning (review of everything heard) | **local** (the `command` chain without its cloud members; none left = no review); since 2026-12-22 one Claude batch at the end over what was said *to* Jessica (see below) |

Keys: `secrets.env` `ANTHROPIC_API_KEY` (Claude), `OPENAI_API_KEY` (ChatGPT) —
on paul only. Missing keys simply drop those backends from the chain.

- **`llm.yaml routing.chat_task`** (default `""`): with `open_qa`, the hybrid
  path keeps the command decision on the `command` chain, and re-asks a
  chat-only answer on the `open_qa` chain with the conversation prompt (persona,
  user name, history without private turns; notes only per `embeddings.yaml share_with_cloud`). The
  chain stops at the backend that already answered, so its reply is reused; a
  cloud reply that claims an unrun action is dropped.
- **`claude` backend** (`llm_gate.llm.anthropic_llm`): official `anthropic` SDK
  (the `cloud` extra, hub only), model `claude-opus-5-5` at effort `low`
  (`BLAZEN_CLAUDE_MODEL` / `BLAZEN_CLAUDE_EFFORT`), server-side fallback on a
  refusal; any error or refusal moves on to the next backend.
- **`cloud: true`** on a `routing.backends` entry marks a mesh backend as
  off-site for the notes privacy gate (e.g. a Pi's `paul-chat`).
- **LLM gateway** (`blazend-llm-gateway`, the hub only — enable it by hand;
  since 2026-12-23 the unit runs llm-gate's `llm-gate` / `python -m
  llm_gate.gateway`, generic reference
  [`CONFIGURATION.md`](../domains/llm-gate/docs/CONFIGURATION.md) §3):
  OpenAI-compatible `GET /v1/models` and `POST /v1/chat/completions`. The
  served conversation names are **`llm.yaml gateway.models`** (name → task
  chain); blazen sets `jessica-command: command`, `jessica-chat: open_qa`,
  `paul-rag: code` (the package's own defaults are `gate-command`,
  `gate-chat`, `gate-rag`). The command model is not offered on the Ollama door.
  `gateway.language: pl` — language of the header put above knowledge
  passages in prompts (`phrases.yaml prompts.knowledge_context`).
  `routing.ollama_probe_ttl_s: 30` — how long a network backend's
  reachability probe is cached.
  `llm.yaml gateway: {listen: [...], allow_from: [], port: 18100}` — `listen`
  addresses that can't be bound are skipped with a warning; `allow_from`
  (addresses or networks, both ports) drops every other caller, empty = no
  filter. paul (2026-12-22): `listen: [0.0.0.0]`, `allow_from: [127.0.0.0/8,
  192.168.50.0/24, 10.42.42.0/24, 100.64.0.0/10]` (LAN, Thunderbolt to rachel,
  tailnet). Requires `Authorization: Bearer $BLAZEN_GATEWAY_TOKEN` and refuses
  to start without the token. Logs client, model, backend, latency — never text.
- **A client of the gateway** (jessica-ts): mesh resources `paul-command` /
  `paul-chat` (`kind: openai`, `url: http://paul-ts:18100`,
  `model: jessica-command` / `jessica-chat`, `token_env: BLAZEN_GATEWAY_TOKEN`),
  tasks `command: [paul-command, bielik-1.5b]`, `open_qa: [paul-chat,
  bielik-1.5b]`, `chat_task: open_qa`, and `paul-chat: {cloud: true}`.

### Knowledge base, compute pool, Claude budget (2026-12-22)

Full design: [`22-KNOWLEDGE-RAG.md`](22-KNOWLEDGE-RAG.md). Since 2026-12-23 the
code is the llm-gate package (`llm_gate.knowledge`, `llm_gate.routing`,
`llm_gate.gateway`, `llm_gate.owner`). **Inside a blazen process**
`blazend.llm_gate_host` (installed when `blazend` is imported) makes the
package read `llm.yaml`, `rag.yaml`, `notify.yaml` and `phrases.yaml` through
blazen's own loader (the layers above, or `BLAZEN_CONFIG_ROOT`) and use
blazen's directories (state = parent of `BLAZEN_DATA_DIR`, else
`/var/lib/blazen`; runtime = blazen's runtime dir; models =
`BLAZEN_MODELS_DIR`, else `<repo>/models`; mesh = `BLAZEN_MESH`, else
`/etc/blazen/mesh.yaml`). The package's defaults are then **not** merged
underneath, so blazen's files in `configs/` are complete: they carry every key
the package reads. The
package's own programs run standalone (`python -m llm_gate.gateway`,
`python -m llm_gate.knowledge`) read `BLAZEN_CONFIG_ROOT` and the `BLAZEN_*`
directories their units set; `python -m blazend.llm_gate_host rag|owner …`
runs a package CLI with blazen's wiring. Generic key reference: llm-gate's
[`CONFIGURATION.md`](../domains/llm-gate/docs/CONFIGURATION.md) and
[`KNOWLEDGE.md`](../domains/llm-gate/docs/KNOWLEDGE.md).

- **`rag.yaml`** (new; `enabled: false` by default, paul site override on):
  `store` (`''` = `<state>/rag`), `embed: {category: embed, batch, night:
  "23-07"}`, `search: {top_k: 6, max_chars: 2400, min_cos: 0.45, w_vec, w_fts,
  k_rrf, pool_n, budget_ms: 400}` (`min_cos`/`w_vec`/`w_fts`/`top_k` are
  re-tuned nightly into `<rag>/tuning.json`, within fixed bounds), `peers: []`
  (other gateways to search too — `kind: gate` resources of `mesh.yaml`; empty =
  none; they see only non-private questions and return shareable passages) with
  `peer_search: {timeout_s: 2.0, max_hits: 3}`, `index:
  {chunk_chars, max_chunks_per_run}`, and `sources.<name>: {enabled, paths,
  private, refresh: hourly|nightly, include, exclude, max_kb, max_age_days,
  collect: system, units, report_dirs, private_dirs, format, owner_sim}`.
  Sources in blazen's file: `dev`, `jessica` (private), `heard` (private, 30
  days), `documents` (private), `nas` (private), `system`, `archive`,
  `archive_private` (the package's own defaults have no `jessica` / `heard`;
  blazen defines them in full).
  Files over `max_kb` are skipped with **one warning per run** (count and largest
  file; `llm-gate-rag plan` prints it too).
  **`format: transcripts`** (2026-12-23): a `transcripts.jsonl` (one JSON line per segment) is
  cut into passages of consecutive segments, `HH:MM:SS [owner|other|media]
  text`, a 10-minute pause starts a new passage; `owner_sim: 0.45` is the
  speaker-ID score that marks the owner. Set on `heard`, which also has
  `max_kb: 16384` (a day's `transcripts.jsonl` is ~1 MB).
  **The `system` source** (`collect: system`, an hourly redacted snapshot;
  formerly hard-coded): `title` — heading of every snapshot file (blazen:
  `Stan paula`); `units` — `systemctl --user` unit patterns listed with their
  state (blazen: `["blazend*", "jessica*"]`); `report_dirs` — shareable report
  folders, the newest file of each: a path, or `{path, pattern, title}` where
  `path` may list several folders (blazen: sys-sentinel's newest report from
  `/var/log/sys-sentinel` or `/var/lib/sys-sentinel`, `*report*`; a site that
  sets its own `report_dirs` keeps that entry — lists are replaced, not
  merged); `private_dirs` — report folders at or below these are never
  included, an entry with `*`, `?` or `[` is a pattern matched against the
  folder and each parent (blazen: any path with both a `blazen` and a
  `learning` component — Jessica's learning reports carry the digest of heard
  speech and live in the private `jessica` source).
  **Code-aware (2026-12-23):** `code` (cut code files on their definitions, each
  chunk headed `project/path:lines symbol`), `project_from` (`children` | `root` |
  `manifest`), `git_history` (the owner's commits as `commit` chunks),
  `git_authors` (`[]` = `git config --global user.email`); `dev` defaults to all
  three on. Manifest sources `archive` (`select: "yes"`) and `archive_private`
  (`select: private`, `private: true`) take `manifest` (T02's
  `manifest.jsonl`) and `host_roots` (`{rachel: [{from: <path there>, to: <local
  copy>}]}`); both off by default. `search.log_usage` (default `false`): a
  metadata-only search log in `<rag>/usage/<day>.jsonl` (salted question hash,
  filters, chunk ids/ranks/scores, latency — never question or passage text).
  Secret files are excluded and tokens redacted whatever is configured.
  `exclude` adds to a built-in list (VCS dirs, `target`, `node_modules`,
  `.venv*`/`venv*`, `site-packages`, `*.dist-info`, `models`, …); any directory
  holding `pyvenv.cfg` or `CACHEDIR.TAG` is skipped as well, whatever its name.
- **`mesh.yaml` `embed:` resources** — compute-pool workers (`kind: ollama`,
  `url`, `fallback_urls`, `model: bge-m3`, `when: always|idle|night|reachable`,
  `priority`, `parallel`). `idle` = any time the NVIDIA GPU isn't busy (GameMode,
  a foreign process with ≥ 12 GiB, or ≥ 20 % load without Ollama); `night` =
  idle and inside `rag.yaml embed.night`. `fallback_urls` are tried in order when
  `url` doesn't answer (rachel: Thunderbolt `10.42.42.2`, then Tailscale). `llm:` peers may carry `when` too (documentation only; the
  router probes them).
- **`llm.yaml budget`** (paul): `{monthly_usd: 200, daily_avg_usd: 2.0,
  headroom_usd: 2.0, night_reserve_usd: 0.6, ledger: '', prices: {}}` — every
  Claude call is checked and recorded (`<state>/cloud-spend.jsonl`); over the
  allowance the `claude` backend is skipped. Running calls reserve their highest
  possible cost first, so several at once can't pass a cap together; OpenAI calls
  are recorded without a price and are not capped. No `budget` block = no metering
  (the Pi; paul spends for it).
  **Calls outside the router (2026-12-24)** — news, web lookup, the brain's direct
  OpenAI/Gemini fallbacks, `blazend-inference`, the Linux agent — use the same
  ledger (`core/cloud_spend.py`). OpenAI is recorded there without a price too,
  but refused once the daytime allowance is used up. Gemini is recorded in
  dollars and reserves room first; llm-gate lists no Gemini price, so it counts
  at the dearest list price ($10 / $50 per million tokens) until the site sets
  `budget.prices.<model>: {input: …, output: …}`. Google's separate fee for
  search grounding is not in the ledger. After a refusal the next step of the
  chain answers (local model, RSS), or Jessica says the cloud budget is used up.
- **`llm.yaml` open_qa on paul**: `[claude, gpt-5.5, rachel-bielik-11b,
  bocian-s, ollama-11b]`. A turn whose best RAG passage is private uses only
  the non-cloud members.
- **`learning.yaml nightly.claude`** — `{enabled: false, model:
  claude-opus-5-5, effort: high, max_tokens: 16000, min_tokens: 6000,
  max_usd_per_night: 0.6, max_history: 400, passages: 10, eval_chunks: 12}`:
  the last step of the night (local digest first). Needs `ANTHROPIC_API_KEY`.
  Its worst-case cost is reserved while the batch runs, then replaced by the real
  usage (an errored, expired or cancelled request is free). When the outcome is
  not known (a crash, or no end within 5 minutes of a cancel) the ledger gets the
  whole reserved amount, marked `unsettled`.
- **Gateway**: `POST /v1/rag/search {query, top_k?, sources?,
  include_private?, project?, language?, path?, kind?}` (Bearer token; each
  filter a string or a list; `path` a glob or prefix of the project-relative
  path; results carry `project`, `relpath`, `language`, `symbol`, `kind`,
  `commit_date`); `jessica-chat` answers carry
  `x_sources`.
- **IDEs (2026-12-22)** — see [`22-KNOWLEDGE-RAG.md`](22-KNOWLEDGE-RAG.md) §4.1:
  - gateway model `paul-rag` (`gateway.models: {paul-rag: code}`) →
    `routing.tasks.code` (repo default
    `[bielik-1.5b]`; paul `[claude-ide, gpt-5.5, rachel-bielik-11b, bocian-s]`),
    streamed (`stream: true` → SSE), message parts accepted, body up to 4 MB;
  - any `routing.backends.<name>` with `kind: claude` is a Claude backend with
    its own `max_tokens`, `effort`, `purpose` (`day` | `ide`), e.g.
    `claude-ide: {kind: claude, max_tokens: 8192, effort: medium, purpose: ide}`;
  - `budget.ide_daily_usd` (default `1.0`): the `ide` purpose's daily cap, inside
    the monthly allowance and the night reserve;
  - `POST /mcp` — MCP server (Streamable HTTP, JSON responses, Bearer token),
    tools `search_knowledge` (shareable sources only) and `knowledge_status`;
  - `gateway.ollama: {enabled: false, port: 11500, private_from: [127.0.0.1,
    "::1"]}` — the Ollama protocol (`/api/tags|show|chat|generate|version`) on
    the `listen` addresses, **tokenless**; private sources only for
    `private_from` callers (addresses or networks; paul: loopback, its own
    Tailscale address, `192.168.50.0/24`, `10.42.42.0/24` and rachel's
    Tailscale address);
  - `gateway.ollama.allow_hosts: []` (2026-12-23) — that port refuses requests a
    web page makes (a foreign `Origin`, or a public DNS name as `Host`: DNS
    rebinding). Names of our own that clients use for it go here; IP addresses,
    plain host names, `.local`, `.lan`, `.internal` and `.ts.net` need no entry.
- **Gate tokens** (`secrets.env`, 2026-12-23): `BLAZEN_GATEWAY_TOKEN`; optional
  `BLAZEN_GATEWAY_TOKEN_PREVIOUS` (also accepted while the token is being
  changed; each use is logged with the caller's address) and
  `BLAZEN_GATEWAY_TOKEN_SHAREABLE` (the same doors, never a private passage).
  Procedure: [`paul/services.md`](paul/services.md) §4.
- **`llm.yaml health`** (2026-12-23): `{index_max_age_h: 30, min_free_gb: 20,
  mounts: [], units: []}` — what `scripts/llm-gate-health` asks for beyond the
  rest of the configuration: the age of the last full index run, free disk, paths
  that must be mounted, systemd user units that must run
  ([`paul/services.md`](paul/services.md) §3). Since 2026-12-24 also
  `eval_max_age_d: 30` (the newest model evaluation may be this old).
- **`llm.yaml gateway.usage_log`** (2026-12-24): `{enabled: false, keep_days: 90}`
  — llm-gate's optional record of requests, metadata only (no text); off.
- **Coding models (2026-12-23)** — see
  [`22-KNOWLEDGE-RAG.md`](22-KNOWLEDGE-RAG.md) §4.2:
  - `gateway.code_models: {}` (default: none). Each entry is
    `<name>: {upstreams: [...], rag: off|first, rag_private: false}`.
    `upstreams` are mesh `llm` resources of `kind: openai`, tried in order;
    a `cloud: true` resource is refused. Requests are forwarded untouched
    (tools, streaming), and `<name>+rag` or `x_rag` asks for passages. paul:
    `paul-code: {upstreams: [qwen-big, qwen-fast]}`,
    `paul-code-fast: {upstreams: [qwen-fast, qwen-big]}`;
  - `gateway.private_from: [127.0.0.1, "::1"]` — the token port's callers whose
    coding requests may carry private passages (only for a model with
    `rag_private: true`). The Ollama door keeps its own list;
  - `gateway.passthrough: {connect_timeout_s: 3, first_byte_timeout_s: 600,
    idle_timeout_s: 300, down_ttl_s: 30}`;
  - mesh `llm` resources may carry `fallback_urls` (tried in order when `url`
    refuses; rachel: Thunderbolt `10.42.42.2`, then Tailscale), `token_env` and
    `cloud: true`;
  - `gateway.cloud_fallback: {model: "", max_tokens: 16000, effort: medium}` and
    `gateway.cloud_models: {}` (llm-gate, 2026-12-24) — **off by default, and
    off on paul.** The first lets Claude answer for a coding model when none of
    its upstreams does; it takes effect only when that model has
    `cloud_fallback: true` under `gateway.code_models`, the `budget` block is
    set, the request carries `X-LLM-Gate-Cloud: allow`, and the conversation
    holds no private passage. The second names routes that go straight to
    Claude for `llm-gate-eval`'s cloud arm; they are not listed in
    `/v1/models`. Both are metered in the spend ledger under their own
    purposes (`code`, `eval`; `budget.daily_caps`, in code `{code: 1.0, eval:
    0}`). Turning either on changes what leaves the house: update rule 2 in
    `CLAUDE.md` / `AGENTS.md` and `docs/product/08-PRIVACY-AND-CLOUD.md` first.
    See `domains/llm-gate/docs/CONFIGURATION.md`;
  - `gateway.batch: {enabled: false, purposes: [night], models: [],
    max_requests: 2, max_tokens: 16000, max_input_bytes: 262144, keep_days: 30}`
    (llm-gate, 2026-12-29) — **off.** The Message Batches door
    (`POST /v1/messages/batches`): a caller with the owner's token sends a
    half-price batch through the gate, every text declared shareable by the
    caller; the gate books it in the spend ledger. The gate cannot check heard
    text — the caller's filter stays responsible. The nightly review does not
    use it yet. See `domains/llm-gate/docs/CONFIGURATION.md`;
  - `gateway.anthropic: {models: {}, max_tokens_cap: 32768}` (T04) — the
    Anthropic Messages door, `POST /v1/messages` and `/v1/messages/count_tokens`
    (an estimate), for Claude Code and other Anthropic clients
    (`ANTHROPIC_BASE_URL=http://<paul>:18100`, `ANTHROPIC_API_KEY=<gateway
    token>`; the token is accepted as `x-api-key` or Bearer). `models` maps a
    requested name — exact, or a glob such as `"claude-opus-*"` — to a served
    code model; a code model's own name always works; any other name is a 404
    that lists the valid ones. Targets can only be code models, so the door never
    reaches Anthropic's cloud. `max_tokens_cap` clamps the client's `max_tokens`.
    Images become a text note (the local models read text only), server and
    deferred tools are dropped, the upstream's reasoning comes back as `thinking`
    blocks; their hidden-thinking signature now starts `llm-gate:` (the old
    `blazen-local:` prefix is still read). paul (proposed): `models:
    {"claude-haiku-*": paul-code-fast, "claude-*": paul-code}`. Routing Claude
    Code to non-Claude models is not supported by Claude Code's docs — a
    convenience an update may break.
- **Brain**: chat turns are appended to
  `<state>/learning/conversations/<day>.jsonl` (the day's history for the
  nightly review; `private: true` rows never reach its Claude step; indexed
  into the private `jessica` source).
- **Voice**: „ile wydałaś na Claude'a?" (`claude_budget`, tool
  `cloud.budget`) — month-to-date / today / left.

### Owner notices and questions (`notify.yaml`, 2026-12-23)

Spoken notices and closed questions from the coding proxy and the `jessica`
CLI. See [`23-OWNER-NOTICES.md`](23-OWNER-NOTICES.md); the code and the generic
reference are llm-gate's `llm_gate.owner` and
[`OWNER-NOTICES.md`](../domains/llm-gate/docs/OWNER-NOTICES.md).

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Master switch. Off on the appliance; the owner's desktop sets `true`. Off = nothing is queued, the HTTP doors answer 404 and the MCP tools are not listed. |
| `max_chars` | `300` | Longest spoken notice. |
| `question_max_chars` | `400` | Longest question with its options, or value said back. Never cut: a longer question is refused at the door. |
| `dedupe_s` | `600` | The same sentence within this time is dropped. |
| `rate.max_per_hour` | `12` | Limit for low and normal notices. |
| `quiet_hours.start` / `.end` | `22:00` / `08:00` | Low and normal notices are held, then read as one summary. |
| `questions.timeout_s` | `900` | When an unanswered question expires. |
| `questions.voice_answers` | `true` | Allow „Dżesika, tak / nie / opcja druga / później”. |
| `questions.max_options` | `4` | Most options a question may carry. |
| `questions.wake_words` | `["d[żz]esik", "dziesik", "jessic", "jessik", "jesik"]` (package default `[]`) | Regular expressions matched inside each word of a spoken answer; matching words are dropped, so „Dżesika, tak” counts as „tak”. Formerly hard-coded. |
| `questions_keep_days` | `7` | A closed question is deleted after so many days. |
| `cloud_max_per_day` | `50` | Calls of cloud levels a day, interpreter and answers together; `0` = none. |
| `interpreter.enabled` / `.model` / `.timeout_s` / `.max_chars` / `.min_chars` / `.cloud` | `false` / `""` / `8` / `200` / `60` / `[]` | llm-gate rewrites a notice into a short spoken sentence in the current language. `model` is a local backend of `llm.yaml`; `cloud` lists further backends, tried in order for text marked `shareable` only. Questions, failures and high-priority notices are spoken as they came; on any fault the text is spoken as it came. Off by default. |
| `answers.enabled` / `.model` / `.timeout_s` / `.window_s` / `.retries` / `.cloud` | `false` / `""` / `10` / `30` / `2` / `[]` | Spoken answers to questions with a form (number, date, time, text, fields). The built-in rules need no model; `model` reads what they do not understand, `cloud` only for questions marked `shareable`. A value is said back and stored only after a clear yes. Off by default. |
| `voice_dialog.window_s` | `20` | How long Jessica listens without the wake word after a question that expects an answer; then it counts as silence. A capture under way is finished first. |
| `voice_dialog.max_retries` | `6` | "Say it again" in a row before she gives up. The gate owns the real limit; this is only the safety net. The turn that says a value back ("<value>. Czy to się zgadza?") is not counted. |
| `voice_dialog.interpret_timeout_s` | `20` | How long the gate may take to read one answer. Passed on as `timeout_s`, which the gate keeps itself; Jessica gives up 5 s later as a safety net. |
| `speak.spool_dir` | `''` = `<runtime>/announce` | Where notices are queued for the orchestrator to speak. |
| `speak.language_file` | `''` = `<runtime>/language` | The current-language marker the orchestrator keeps. |

### Typed commands (`textdoor.yaml`, 2026-12-27)

`blazend-textdoor`: a typed sentence over HTTP runs like a spoken command
([`04-VOICE-PIPELINE.md`](04-VOICE-PIPELINE.md), "Typed commands"). The unit is
installed but not enabled.

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Master switch, read at start by the door and by the orchestrator. |
| `listen` | `[127.0.0.1]` | Addresses to bind; one that can't be bound is skipped. |
| `port` | `18110` | TCP port. |
| `allow_from` | `[127.0.0.0/8, "::1"]` | Addresses and networks that may connect, checked before the token. Empty = nobody. A malformed entry stops the unit. |
| `max_chars` | `500` | A longer sentence is refused, not cut. |
| `timeout_s` | `45` | How long the sender waits for the answer, waiting for a busy Jessica included. Apple's Shortcuts give up after about 60 s. |
| `rate.max_per_minute` | `20` | Commands from all senders together. |

The token is `BLAZEN_GATEWAY_TOKEN` in `secrets.env`, the owner's full gateway
token. Without it the unit does not start. `BLAZEN_GATEWAY_TOKEN_SHAREABLE` is
refused with 403; `_PREVIOUS` and the tokens of llm-gate's named clients with 401.
`BLAZEN_NLU_BIN` tells the orchestrator where `blazend-nlu` is (default
`/usr/lib/blazen/bin/blazend-nlu`; the installer sets it).

**Bilingual site** (`system.yaml`, site override only): with
`languages.enabled: [pl, en]` the orchestrator keeps `<runtime>/language`
(`pl` or `en`) and speech recognition listens in that language instead of
`asr.yaml language` ([`13-LANGUAGES.md`](13-LANGUAGES.md) §3.6). The repo
default stays `enabled: [pl]`.

## Internet info — weather + news

Two explicit, user-initiated web lookups (Polish-first):

- **Weather (`weather.yaml`)** — the "jaka pogoda" / "what's the weather"
  intent, served by [Open-Meteo](https://open-meteo.com): **keyless**, free,
  plain HTTP+JSON (not a cloud LLM), so it fits the on-device contract.
  `default_location` is **Kraków** (used when no city is named); other cities
  resolve via Open-Meteo geocoding when `allow_geocoding: true`. `units`
  (`metric`|`imperial`) flips °C/km/h ↔ °F/mph. The answer **leads with and
  focuses on the chance of rain** (*"Szansa opadów N%. Teraz T°C, {sky}, od X do
  Y°C."*) — wind and feels-like are dropped so the rain number isn't buried.
  "Jutro" / "pojutrze" ("tomorrow" / "the day after tomorrow"), with or without
  a place, gets that day's forecast instead: *"Kraków, jutro: szansa opadów N%,
  {sky}, od X do Y°C."*; the request always covers the asked day, whatever
  `forecast_days` (a rain setting) says. No data for that day → *"Nie mam
  prognozy pogody na jutro."*, never today's numbers.
  A **weekday** ("w piątek", "na sobotę" / "on Friday"), before or after the
  place, gets the forecast of the next such day, named the way it was asked:
  *"Kraków, w sobotę: szansa opadów N%, …"*; no data → *"Nie mam prognozy pogody
  na sobotę."*. Today's own weekday is today, answered as today.
  Answered locally — never the chat model. (`blazend/assistant/weather.py`.)
- **Rain forecast (`weather.yaml`, same file)** — a **dedicated** intent for
  "czy będzie padać?" / "kiedy?" / "czy wziąć parasol?" / "a jutro?" (and the
  English equivalents), matched **before** general weather so a rain question
  leads with the **chance of rain** — never a full conditions dump. The reply is
  rain-first: *"Szansa opadów dziś N%. Najwięcej koło H:00. Jutro M%."*
  When the question names a city, the reply starts with the city it is for
  (*"Gdańsk: Jutro szansa opadów N%."*) — also when the city was not found and
  the default place answered. A weekday works as in the weather above:
  *"W sobotę szansa opadów N%."*, on as many forecast days as it takes.
  `forecast_days` (default 2) covers today + tomorrow so "a jutro?" is
  answerable; `hourly_window_h` (default 8) is how far ahead the peak-hour is
  scanned; `rain_peak_threshold` (default 40 %) is the chance below which the
  "najwięcej koło…" clause is omitted (nothing worth timing). If the provider
  returns **no rain data**, Jessica says *"Nie mam dostępu do prognozy opadów."*
  rather than guessing. Keyless, on-device. (`weather.py rain()` +
  `tools.rain_forecast`.)
- **News (`news.yaml`)** — "jakie wieści" / "co w wiadomościach", a
  **news-of-the-day brief in three tiers**: Kraków → kraj → świat, and its
  sibling **"jak sport"** (`sport_brief` → `news.sport`, football first, same
  tier order). **Preferred path (2026-08-21, key present): live web research**
  — `OpenAiClient.research()` calls the OpenAI Responses API with the hosted
  `web_search` tool (model from `OPENAI_MODEL`, currently `gpt-5.6-luna`) and
  the model composes the detailed spoken brief (4-5 items per section with
  specifics) straight from today's internet; the wait is narrated
  (`phrases.yaml cues.searching` / `still_searching`). On any failure the
  ladder walks down: RSS + cloud compose → Gemini grounded → the keyless RSS
  floor, which then SAYS the web search failed. The **RSS floor data** comes
  from `news.yaml`'s `tiers:` — real feeds, no LLM, on-device:
  - `local` — Kraków (Radio Kraków, Onet Kraków, Gazeta Wyborcza Kraków);
  - `national` — Poland (PAP, Onet, TVN24, Polsat);
  - `world` — international agencies (**Guardian, BBC, CNN, AP**) — English;
  - `world_pl` — Polish-language world coverage (the keyless floor for the
    world tier, so the brief stays fully Polish offline);
  - `sport` — Polish sport feeds (Weszło, Gazeta Sport) + BBC Sport, the
    keyless floor for "jak sport".

  Each tier merges all its feeds, de-duplicates, and caps at `max_per_tier`. A
  dead feed is skipped, never fatal (PAP / Wyborcza-national public RSS are
  currently unstable — kept best-effort with working Polish sources beside
  them). When an **OpenAI (or Gemini) key** is present the collected headlines
  are handed to the model, which **composes the spoken Polish brief and
  translates the English world agencies** — opt-in, strict-improvement. With no
  key the brief reads the Polish tiers natively (`world` → `world_pl`), so it
  works fully on-device and stays Polish. Markdown, URLs and citations are
  stripped before TTS; cloud/API error detail is logged, never read aloud.
  Feeds that mislabel their charset (Radio Kraków declares UTF-8 but ships
  ISO-8859-2) are decoded with a legacy fallback. (`blazend/assistant/news.py`.)

Both are explicit web lookups, consistent with the privacy model (no telemetry;
the user asked for fresh external data). The **time/date** intent stays fully
local — the Pi's NTP-synced clock, no network.

## Internet radio (`radio.yaml`)

Jessica can stream internet radio on request: "włącz Trójkę", "puść Radio
Kraków", "play the radio". `radio.yaml` is the catalogue — each station has a
`name` (what she says), spoken `aliases` (PL + EN; matched accent- and
inflection-insensitively, so "Trójkę"/"trojka" both resolve), a verified stream
`url`, and optional `tags`; one is `default: true` (Trójka). A bare "włącz
radio" makes Jessica **offer** the headline stations and ask which one. Shipped
stations include Trójka + Polskie Radio Jedynka/Dwójka/Czwórka, Radio Kraków
(+ OFF Radio Kraków, RK Kultura), RMF FM and Radio Nowy Świat.

Playback is a plain audio stream → **`blazend-player` (Rust) → ALSA**
(`blazend/voice/runner.py` `StreamPlayer` spawns the unit); no cloud LLM. The
player decodes mp3/aac/flac/ogg/wav with pure-Rust symphonia into a
**prebuffered jitter buffer** before the ALSA write loop, so low-bitrate /
jittery streams play without the underrun stutter the old ffmpeg path produced;
the same unit also plays **local recordings** (any file path as the source).
The `player:` block in `radio.yaml` tunes it — `prebuffer_ms` (default 1500,
buffered before playback starts), `buffer_ms` (4000, jitter-buffer depth) and
`alsa_buffer_ms` (500, ALSA hardware buffer). One station at a time, and any
spoken command frees the speaker (stops the stream) so Jessica can answer. Env:
`BLAZEN_PLAYER` overrides the player binary; the ALSA device is the runner's
`PTT_OUT`. (ffmpeg is no longer required for radio.)

## Local music library + album queues

The on-device library lives under `/var/lib/blazen/music/` and is indexed into
`/var/lib/blazen/music-index.json` (artist/title/album/path) by
`scripts/index-music.py`; `BLAZEN_MUSIC_INDEX` overrides the index path.
Matching is accent-folded and lightly stemmed, so messy ID3 tags and Polish
inflection both resolve ("ballady morderców" hits `ballady mordercow` and
mojibake tag variants alike; the indexer also repairs cp1250 tags mis-decoded
as latin-1/cp1252 — "Przekleñstwo" → "Przekleństwo" — so spoken announcements
stay clean). What a request plays (decision 2026-07-27: album and artist
requests play **everything until "stop"**, not one surprise track):

- **Album** — a query that names an album (ID3 tag or album folder; "album/
  płytę" filler words are stripped) queues the **whole album in track order**
  (ID3 disc/track numbers, falling back to numbered filenames): "zagraj
  ballady morderców" → "Gram album ballady morderców — 10 utworów.", each
  track auto-advances on the previous one's natural end, "Koniec albumu."
  closes the set. The library may hold several rips of one album; the most
  complete single rip wins, tie-broken toward the better-tagged one (never a
  mix).
- **Artist** — "zagraj Kazika" queues the artist's **whole catalogue,
  shuffled**, deduped across duplicate rips; "zagraj całego Kazika" /
  "zagraj wszystko" / "zagraj coś" likewise queue (the last two over the whole
  library). Queues cap at 500 tracks.
- **Title** — a single track, as before. Anything else falls through to
  semantic search ("coś spokojnego").

While a queue plays: "następny/poprzedni" steps it (whisper's trailing
punctuation — "Jessica, następny." — is tolerated; bounds are spoken: "To
ostatni utwór albumu."), "tasuj/przetasuj" reshuffles the remaining queue and
names what comes next, "co teraz gra?" answers with track/album/position,
"stop" halts, "kontynuj" resumes at the current track. Spoken track names come
from the music index's **repaired titles** (queue payloads carry a `labels`
list; a memo queue uses the memo's title / transcript head) — the raw filename
stem is only the fallback, so mojibake rips are never read aloud. Spoken answers during
playback pause the stream at its offset and resume it right after (one Jabra
PCM). Unlike audiobooks there is **no** "Czy jeszcze słuchasz?" attention
check and no speech compression (music DSP only).

## Personal memory + semantic recall (`embeddings.yaml`, `asr.yaml memo_capture`)

Jessica keeps a **semantic database of memories** — every memory is stored as
**recognized text** and, where it was spoken, as **its own audio recording**,
in one on-device vector store (2026-07-29):

- **Quick facts** — *"zapamiętaj, że filtr wymieniłem w lipcu"*: the fact is
  stored as text AND the ASR's clip of that very utterance is claimed as its
  recording (a rolling `<data>/clips/` handshake; unclaimed clips age out).
  Titled long-form notes (*"zapamiętaj: \<tytuł\>. \<treść…\>"*) still work.
- **Dictated voice memos** — *"nagraj notatkę (głosową)"* opens a two-step
  dialog: "Jak zatytułować notatkę?" → the spoken title, then "Podyktuj
  treść." → the body. Each capture runs until ~1.5 s of silence (cap 60 s;
  `asr.yaml memo_capture: {max_s, silence_s, lead_in_s}`); the ASR
  transcribes the SAME audio it recorded, the body's wav lands under
  `<data>/voice_notes/`, and the memo stores wav + transcript + title
  (`system.event kind=memo_recorded` carries each capture back). The
  confirmation reads the title: "Nagrałam notatkę: zakupy na sobotę." A
  silent title just yields an untitled memo; a fully silent dictation gets a
  spoken retry prompt.
- **Recall** — *"co zapisałem o \<X\>?"* / *"znajdź w notatkach \<X\>"*
  searches the unified index (numpy cosine over e5 vectors, milliseconds);
  a voice-memo hit offers *"odtwórz nagranie"*, which replays the user's own
  voice. *"Odtwórz notatki"* plays the newest memos as a queue on the album
  engine (auto-advance, następny/poprzedni, stop). *"Co pamiętasz"* lists
  notes and memo transcripts together.
- **Management** — *"ile mam notatek/nagrań?"* answers with the inventory;
  *"usuń ostatnią notatkę/nagranie"* removes the newest memory and reads back
  what it removed — single-item only, and the wav moves to `<data>/trash/`
  (recoverable by hand), so no confirmation dance is needed. An empty
  dictation ("nagraj notatkę" then silence) gets its own retry prompt instead
  of dead air.
- **Context for every model** — questions retrieve the relevant memories and
  inject them into the LLM's system prompt; the same `system=` seam covers the
  local Bielik, Ollama, OpenAI, Gemini and mesh peers, so the **local search
  result becomes context for external models** too. Voice hits are labelled
  `[nagranie głosowe]` and capped ~200 chars each; disable them with
  `notes_context.include_voice_memos: false`.
- **Cloud privacy** — `notes_context.share_with_cloud` (default **false**)
  gates whether that memory block may reach **cloud** engines (`gpt-5.5`, the
  Gemini chat fallback). Off, cloud models get the persona but never your
  notes/memos; on-device Bieliks and LAN-mesh peers (paul/rachel) always get
  them. Flip to `true` to let cloud answers use your memories too.

Everything lives under `BLAZEN_DATA_DIR` (`/var/lib/blazen/data` in the
units — the store must NOT default under `/run/blazen`, which is tmpfs and
loses every memory on reboot). `memory.json` + the wavs sync across nodes via
the context-sync snapshot; vectors are re-embedded lazily per node, and replay
is offered only where the wav file actually exists.

**Audiobook progress** (`audiobook_catalog.progress.AudiobookProgress`, the
"czytaj dalej" resume point per book slug) lives in the same place:
`$BLAZEN_DATA_DIR/progress.json` — the file the context-sync snapshot already
merges last-writer-wins between nodes. `BLAZEN_AUDIOBOOK_PROGRESS=<path>`
overrides it. Before 2026-10-12 the default was the appliance-only
`/var/lib/blazen/audiobooks/progress.json`, unwritable on a desktop install, so
paul silently forgot every position and books restarted from the top; that
file is still read once as a fallback when the new one does not exist, and a
failed save now logs a warning in the orchestrator journal instead of passing.

The embedder (`blazend.domains.context.adapters.rpi5.embeddings.Embedder`) loads the ONNX model
named by `embeddings.yaml active_model` via `onnxruntime` + a `tokenizers` fast
tokenizer (both the `runtime` extra, imported lazily). Files resolve to
`<models>/embeddings/<active>/{model.onnx,tokenizer.json}` — the layout
`scripts/install_models.py` writes (a model entry uses a `files:` list so both
files land in one directory). **The CPU path is the contract:** if the model or
the deps are absent the engine **degrades to lexical note recall**
(`MemoryStore.recall`), so nothing breaks — embeddings are a strict-improvement
path. Default model: `multilingual-e5-small` (384-dim, Polish + English).

- `embeddings.yaml active_model` (default `multilingual-e5-small`) — voice-mutable.
- `embeddings.yaml notes_context.enabled` (default `true`) — master switch for
  injecting retrieved notes into chat. `false` → lexical recall only.
- `notes_context.top_k` (default `4`) — max notes injected per question.
- `notes_context.min_score` (default `0.82`) — absolute cosine floor: the
  **best** match must clear it, otherwise nothing is injected (handles the
  "no relevant note" case). e5 cosines sit in a compressed high band (related
  ≈ 0.84–0.90, unrelated ≈ 0.75–0.83), so this floor is tuned just below the
  related band, not to a 0–1 scale. Model-specific — retune if you swap models.
- `notes_context.rel_margin` (default `0.06`) — keep only notes within this
  cosine margin of the top hit, isolating a clear winner from near-ties (a flat
  threshold can't, since a relevant 0.84 and an irrelevant 0.83 overlap).
- `notes_context.max_chars` (default `1200`) — character budget for the injected
  block (~300 tokens of the 4096-token window).
- `embeddings.yaml e5_prefixes.{query,passage}` — the e5 asymmetric-retrieval
  prefixes (model contract; questions embed as `query:`, notes as `passage:`).

Vectors live in a sidecar `note_embeddings.json` next to `memory.json` (keeps
the note store human-readable); a change of `active_model` invalidates them and
they are re-embedded lazily at startup.

## Voice-policy file

`voice-policy.yaml` is the **single source of truth** for what the user
can change by voice. `confirm_timeout_s` (default `60`): a change that waits for
"potwierdzam" is forgotten after that long, so a late "potwierdzam" does nothing;
"anuluj" or "stop" withdraws it at once. Sample:

```yaml
version: 1
allow_voice_mutation:
  # key dotted-path -> {confirm: never|single|loud, also_writes: [paths]}
  audio.volume:
    confirm: never
  asr.model:
    confirm: single
    allowed_values: [tiny.en, base.en, small.en, medium.en]
  llm.model:
    confirm: single
  tts.voice:
    confirm: never
  wake_word.name:
    confirm: single
  system.wifi.ssid:
    confirm: single
  system.power.reboot:
    confirm: loud
  system.power.shutdown:
    confirm: loud
  system.factory_reset:
    confirm: double_loud
  ssh.enabled:
    confirm: loud
  telemetry.enabled:
    confirm: loud
deny_voice_mutation:
  - system.firewall.*
  - system.users.*
  - system.image.*
  - "**.secret.**"
```

- `confirm: never` — applied immediately.
- `confirm: single` — assistant repeats the change and asks "should I
  apply it?".
- `confirm: loud` — assistant repeats the change, plays a tone, asks
  the user to say the phrase verbatim ("apply change").
- `confirm: double_loud` — two `loud` confirmations 5 s apart.
- `confirm: timed_window` — only allowed within 5 s after wake word
  (reserved for future destructive ops).

## Mutations from voice — execution model

1. NLU classifies an utterance as a `config_mutation` intent.
2. The intent payload is `{ key: dotted.path, value: any }`.
3. `blazend-config` checks `voice-policy.yaml`:
   - Deny list match → "I'm not allowed to change that. Use SSH."
   - Allow list match → step through the configured confirm flow.
4. On approval, write to `overrides/voice.yaml` and `systemctl reload`
   the affected unit.
5. Echo the new value back ("volume is now 60 percent").

`overrides/voice.yaml` is a single flat YAML keyed by dotted paths so it
diff-reviews cleanly over SSH.

## Telegram bridge (`telegram.yaml`) — dictated replies (2026-12-28)

`reply.enabled` (default `false`) turns on the outgoing half of the
Telegram bridge. With it true the bridge sends the dictated replies and
writes `<runtime>/telegram-last.json` with the last allow-listed sender's
display name only — `{"name": …}`, no chat id, no text — so the
orchestrator can say who a reply would go to. The file is removed at
bridge start: the last sender lives in memory only, so after a restart
there is nobody to answer until the next inbound message. The drain
thread always runs, once a second, for the outgoing spool
`<runtime>/telegram-out/` and the read spool `<runtime>/telegram-read/`
(a read request must not wait for a long poll that can take 50 s); with
`reply.enabled` false an outgoing request is still consumed and answered
`disabled`, so the spool never piles up. The voice path (sentence forms,
the read-back and the confirm/cancel step) is documented in
[`04-VOICE-PIPELINE.md`](04-VOICE-PIPELINE.md) §Telegram bridge.

A *new* message (2026-12-28) reads its addressee from `contacts:` — a
list of `{name, aliases: [..], chat: <id>}`, empty by default. `aliases`
holds the inflected forms the owner says ("Ani", "Anię") next to the
name; matching is exact, case-insensitive, with end punctuation dropped.
A contact whose chat is missing from `allowed_chats` is ignored, and the
bridge logs one warning with the count only. For the voice path the
bridge writes `<runtime>/telegram-contacts.json` — `{"contacts":
[{"name", "aliases"}]}`, names and aliases only, never a chat id — and
removes it at every start.
A contact NAMED `last` or with a digits-only name is ignored like one
whose chat is not allow-listed: a request resolves `"last"` to the last
sender and a digits-only `to` to a chat id before any name lookup, so
such a contact could never be reached by name. And `reply.enabled` is
checked first — with it false no contacts file is written, so
"napisz do … na telegramie" is answered "Nie mam żadnych kontaktów na
Telegramie."

For reading the messages again the bridge keeps the last 20 allow-listed
text messages (sender name and text) in memory — no setting, nothing on
disk, a restart forgets them — and works with `reply.enabled` false
too. The voice path is documented in
[`04-VOICE-PIPELINE.md`](04-VOICE-PIPELINE.md) §Reading the messages
again.

**Telegram call bridge (`telegram-call.yaml`).** An account may carry a
`contacts:` list — entries of `{name, user: <id>}`, empty by default, and
separate from the bot bridge's `contacts:` above. The name Jessica speaks
for an incoming call is the contact's `name` when that id is listed, else
the Telegram profile name, else "nieznany numer" / "an unknown caller" —
never a number or an id. The operator's log still carries the id.

## Schema validation

`configs/_schema/*.json` holds JSON Schema for every config file. The
loader (`blazend.config.Loader`) validates on every read. Invalid config
files refuse to apply and leave the previous value in place; the user
hears "I tried to change that but the configuration was rejected; the
old value is still in effect."

## Secrets

Anything matching `**/secret.*` or `**.secret.*` is voice-deny. Secrets
live in `/etc/blazen/secrets/*.yaml`, mode `0600`, root-only readable.
Loaded by `blazend-config` at start and re-read on SIGHUP. The voice
path never sees them; the LLM only sees redacted placeholders.

## Example: full system.yaml

```yaml
version: 1
hostname: blazen
locale: pl_PL.UTF-8
timezone: Europe/Warsaw
languages:                             # see docs/13-LANGUAGES.md
  enabled: [pl, en]
  default: pl
  detection:
    min_confidence: 0.6
    fall_back_to_wake_hint: true
  pinned: null
packages:                              # SSH-only
  base_image_sha: <pinned>
  pinned:
    pipewire: 1.0.7
    python3: 3.11.6
    faster-whisper: 1.0.3
    llama-cpp-python: 0.3.5
    piper: 1.2.0
    openwakeword: 0.6.0
power:
  reboot_grace_seconds: 3
  shutdown_grace_seconds: 5
ssh:
  enabled: false
  port: 22
  recovery_mode_window_minutes: 30
firewall:
  default_policy: deny_incoming
  allow_from_lan: [22]
telemetry:
  enabled: false                       # never on by default
  endpoint: ~
voice_recovery_thresholds:             # see docs/06-SSH-BOOTSTRAP.md §3
  audio_in_silent_consecutive: 3
  audio_out_silent_consecutive: 3
  brain_no_token_consecutive: 3
```

## Why YAML?

YAML diffs are readable over SSH and human-editable when needed. The
write authority distinction (voice vs SSH) lets us keep destructive
config out of the voice path without giving up the flexibility of
voice-changeable comfort settings.
