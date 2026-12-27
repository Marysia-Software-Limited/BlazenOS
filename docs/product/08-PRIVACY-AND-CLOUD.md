# 08 — Privacy and cloud

Jessica handles personal data: voice, email, messages, calendar.
Every implementation MUST honour the policy in this doc. Violations
are P0 bugs.

## Default state

| Class                  | Default | Notes                                              |
|------------------------|---------|----------------------------------------------------|
| Wake-word detection    | local   | Always on-device. Never streams.                   |
| ASR (speech → text)    | local   | Whisper on Pi, Apple Speech / Google Speech on mobile. |
| Intent routing         | local   | Regex + small classifier — no cloud touch.         |
| Reply generation       | local first, cloud-on-demand | See routing below. |
| Email / Facebook fetch | cloud   | Necessary to access the data; per-intent.          |
| TTS                    | local   | Piper / Apple AVSpeechSynth / Android TTS.         |
| Voice ID embeddings    | local   | Never leave the device.                            |
| Conversation memory    | local   | Local summarisation by on-device LLM.              |
| Telemetry              | off     | Opt-in only (anonymous error counts).              |
| Crash reports          | off     | Opt-in only.                                       |

## Reply generation routing

```
user utterance
   │
   ▼
local NLU fast-path  ────►  intent matched? (volume, time, stop, ...)
   │                          ├── yes → local action, done.
   │                          └── no  → continue
   ▼
local LLM (Qwen 2.5 3B Q4)  ──►  short + conversational?
   │                          ├── yes → reply locally.
   │                          └── no  → escalate
   ▼
cloud router (per cloud_policy.yaml)
   │
   ├── allowed AND online ──► Gemini Flash / Pro / Deep Research
   └── blocked OR offline ──► "I'd need internet for that, want me to wait?"
```

The cloud router checks `cloud_policy.yaml` (next section) **before
every cloud call**. Calls are queued, never fire concurrently in the
background.

### Owner opt-in 2026-12-21: paul's gateway may use Claude and ChatGPT

The owner chose paul as the higher brain for every Jessica (jessica-ts, Jessica
on paul; later the mobile apps), with **Claude → ChatGPT → Bocian-S** for open
conversation. Only paul holds the cloud keys; clients reach it through the
authenticated LLM gateway over Tailscale (see `docs/07-CONFIGURATION.md`).

| Sent to Claude / ChatGPT | Never sent |
|--------------------------|------------|
| The spoken question (transcript) of a plain conversation turn | Audio of any kind, voice-ID embeddings |
| The conversation prompt (persona, the owner's chosen name) | Voice commands and the command decision (Bocian, on-device) |
| The last few conversation turns, without the private ones (see 2026-12-24 below) | The "heard" archive (the nightly Claude step gets only what was said *to* Jessica — see 2026-12-22 below) |
| Matching notes — **only** if `embeddings.yaml share_with_cloud: true` (default off) | Anything while paul or the keys are unavailable — Bocian / Bielik answer instead |

### Android tablet, version 1 (2026-12-24)

* **Wake word:** on the tablet; that audio is neither stored nor sent.
* **Speech:** Android's recogniser. The on-device Polish model is used when it is
  installed; otherwise Android's default service, which may send the audio to
  Google (owner decision). The settings show which one is in use. The recogniser
  also listens for "stop" while Jessica speaks; a switch turns that off.
* **Commands, notes and reminders:** handled and stored on the tablet, never sent to paul.
* **Speech after an answer:** transcribed for eight seconds; what is not meant for
  Jessica is dropped on the tablet and never sent to paul (a settings switch,
  off by default, turns this filter off).
* **Open questions:** go with the last six questions paul answered to paul's
  gateway on the home network, over plain HTTP with a token. From there the rules
  above apply, so Claude or ChatGPT may answer.

### Typed commands over the network (2026-12-27)

`blazend-textdoor` (off by default) lets the owner's other machines send Jessica a
typed sentence.

* **Who:** callers from `textdoor.yaml allow_from` with the owner's full gateway
  token. That token is then worth as much as the owner's voice at home, except that
  it can neither confirm what needs a confirmation nor answer a program's question.
  Every client that holds it can give commands, coding agents included.
* **In transit:** plain HTTP. Over Tailscale it is encrypted; on the home network
  the token and the sentence are readable to whoever can listen in.
* **What is kept:** the door and the orchestrator log the length, the intent and the
  caller's address, not the sentence. It passes through a directory only the service
  user can read, and is deleted when it is read. The brain treats an open question
  as a spoken one: the same cloud rules, and the same conversation history, which
  the nightly review reads.
* **Dictation in a Mac or iPhone Shortcut** is Apple's, under Apple's rules.

### Extended 2026-12-22: knowledge passages and the nightly Claude review

Owner decisions: paul's resources become a knowledge base (RAG), and Claude
reviews each day at the end of the night — within a budget of $200/month
(~$2/day). What may leave paul:

| Sent to Claude / ChatGPT | Never sent |
|--------------------------|------------|
| With a conversation question: passages from **shareable** sources — `~/dev` code and docs, redacted system state | Passages from **private** sources — Jessica's memory (notes, conversations), `heard` transcripts, `~/Documents`, the NAS. A question whose best passage is private is answered **locally only** |
| Nightly (one Batches request, deleted after reading): the day's history of what was said **to** Jessica — utterances, intents, her replies, outcomes, without private turns and note/reminder commands; the local review verdicts; the night report | Transcripts of household speech not addressed to Jessica — those are read only by a **local** model, which writes a quote-free digest (topics, unmet requests); the digest is sent |
| Nightly: up to 10 shareable passages relevant to the day's failures, ~12 shareable chunks to write retrieval test questions for | Secret files (never indexed) and tokens (redacted before storage) |

**The owner's IDEs (also 2026-12-22):** a code question asked through
`paul-rag` goes to Claude (then ChatGPT) with **shareable** passages; a private
best passage keeps it local. The MCP tool `search_knowledge` returns shareable
passages only — its results go into a cloud agent. The tokenless Ollama port
serves private passages only to the owner's own networks (`private_from`: paul
itself, the home LAN `192.168.50.0/24` and rachel over Thunderbolt or
Tailscale — owner, 2026-12-22); other tailnet devices get shareable passages,
and callers outside `allow_from` can't connect at all. Private passages still
never leave for the cloud: a turn whose best passage is private is answered by
a local model.

**Coding models (2026-12-23):** `paul-code` and the other
`gateway.code_models` forward a coding agent's request to the owner's own
model servers (paul's 3090, rachel). A model server marked `cloud: true` is
refused, so nothing on this path reaches a cloud model. Knowledge passages are
added only on request. Private passages are added only when the model allows
it (`rag_private`, off by default) **and** the caller is in
`gateway.private_from`, because the caller may itself be a cloud agent that
reads the answer. The gateway logs metadata only.

**How the gate enforces this (2026-12-23, T10).** The contract above did not
change; an adversarial check found places where the code fell short of it, fixed
in llm-gate's `ops` work (deployed only when the owner merges it):

* an answer made from private passages is recognised when a client sends it back
  as history, and that conversation stays on local models (in memory; a gate
  restart forgets it);
* a source counts as private, or as switched off, from the moment the
  configuration says so, not from its next indexing;
* more secret shapes are redacted (authorization headers, passwords in URLs,
  command-line flags), also in passages stored earlier;
* a web page open in a browser at home cannot use the tokenless port;
* an optional second token never yields private passages, for cloud agents and
  for a Pi that could be stolen.

**Private turns stay home afterwards too (2026-12-24).** Jessica's brain
(`assistant/engine.py`) marks every remembered turn as private when the model
that answered was given notes, voice memos, a private passage or an earlier
private turn, or when the best passage was private. Local models get the whole
history; a cloud model gets it without the private turns (question and answer
are dropped together, no placeholder). If the best passage is private and no
local model answers, Jessica says so instead of asking a cloud one. The mark is
stored with the day's conversation log, and the nightly Claude batch leaves out
private turns and the note and reminder commands. Notes shared on purpose
(`share_with_cloud: true`) don't make a turn private. Not caught: private
details the owner says again in a new, plain question.

Every Claude call is metered (`llm.yaml budget`; the IDE under its own
`ide_daily_usd`); over the allowance Claude is skipped. The ChatGPT and Gemini
calls Jessica makes herself (news, web lookup, the direct chat fallbacks) go into
the same ledger and are refused when the allowance is used up (2026-12-24). The
nightly review and digest of heard speech skip every cloud backend, also when a
task chain lists one first; without a local model they don't run. Removing `ANTHROPIC_API_KEY` stops both the daytime and the nightly
Claude use; `learning.yaml nightly.claude.enabled: false` stops only the night.

Asked "skąd to wiesz", Jessica must say honestly which engine answered (the
reply meta carries `engine`). Removing the keys from paul's `secrets.env` turns
the cloud off for every client at once.

## `cloud_policy.yaml`

```yaml
version: 1
cloud_enabled: true                # global kill-switch
daily_cap_usd: 0.50
hourly_call_cap: 60
per_intent:
  gemini.ask:           { allowed: true,  loud_confirm: false }
  gemini.deep_research: { allowed: true,  loud_confirm: false }
  email.fetch:          { allowed: true,  loud_confirm: false }
  email.send:           { allowed: true,  loud_confirm: true  }
  facebook.fetch:       { allowed: true,  loud_confirm: false }
  facebook.post:        { allowed: true,  loud_confirm: true  }
  news.fetch:           { allowed: true,  loud_confirm: false }
  webpage.fetch:        { allowed: true,  loud_confirm: false }
  podcast.search:       { allowed: true,  loud_confirm: false }
quiet_hours:
  start: "22:30"
  end:   "06:30"
  policy: prompt_first    # never silent surprises after 22:30
```

The user can mutate:

| Voice phrase                                | Effect                                |
|---------------------------------------------|---------------------------------------|
| "Jess, nie dzwoń do Google przez godzinę"   | `cloud_enabled = false` for 1h        |
| "Jess, włącz tryb internetu"                | Re-enables cloud immediately          |
| "Jess, dzisiaj bez Facebooka"               | `per_intent.facebook.* = false` until next reboot |
| "Jess, ciche godziny od 22 do 7"            | Updates `quiet_hours`                 |
| "Jess, koniec cichych godzin"               | Disables quiet hours                  |

## Audit log

Every cloud call is recorded:

```
/var/lib/jessica/cloud-audit.log              # appliance, rotated daily
~/Library/.../jessica/cloud-audit.log         # iOS app sandbox
/storage/emulated/0/Android/data/.../audit.log # Android scoped storage
```

Format (JSON Lines):

```json
{ "ts": "2026-06-12T08:14:33Z",
  "intent": "gemini.ask",
  "endpoint": "generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
  "bytes_sent": 1240,
  "bytes_received": 980,
  "latency_ms": 1850,
  "cost_micro_usd": 38,
  "trigger": "voice",
  "transcript_redacted": "…"
}
```

Transcripts are **always redacted** in the audit log (PII names, email
addresses, phone numbers → `<redacted>`).

User can ask:

> "Jess, ile razy dzwoniłaś dziś do Google?"
> > "Czternaście. Najwięcej około 9:30 podczas porannego briefingu."

> "Jess, pokaż mi co Google wiedziało o moim ostatnim pytaniu."
> > Reads back the **redacted** payload.

## Secret storage

| Implementation | Where                                              |
|----------------|-----------------------------------------------------|
| Appliance      | `/etc/jessica/secrets/*.yaml`, `0600 root:root`. Read by `blazend-config` only. |
| iOS            | Keychain Services with `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`. |
| Android        | SharedPreferences, encrypted with an AES-GCM key held in the Android Keystore. |

No secrets in logs, ever. Schemas marked `secret: true` are redacted
at log time.

## Voice and audio retention

- Wake-word audio: discarded after detection. **Never stored.**
- Utterance audio: discarded after ASR transcript is produced.
  Exception: "full mode" voice notes (the user explicitly said
  "keep the recording" / "zapisz nagranie").
- TTS output: discarded after playback.
- Voice ID embedding training data: deleted after training; only the
  embedding survives.

## Data-export and -delete

Voice-triggered:

```
"Jess, daj mi wszystko, co o mnie wiesz"
  → produces /tmp/jessica-export-<date>.zip with: notes, reminders,
    audit log, profile yaml, embedding (anonymised), settings.
  → on appliance: copies to SSH-accessible /var/tmp/.
  → on mobile: opens share sheet so the user can save to Files / Drive.

"Jess, zapomnij wszystko o mnie"
  → loud-confirm, double-confirm, then wipes ~/.jessica/, mute lists,
    notes DB, reminders DB, profile yaml, audit log, embeddings.
  → does NOT touch the OS-level secrets that the user originally
    granted (they need to revoke via OS settings).
```

## What we never do

- Send raw audio to the cloud.
- Log message bodies in the audit log.
- Train any model on the user's data and ship the weights anywhere.
- Send anonymised telemetry by default.
- Share data between users on the same device (Jessica's per-user
  state is per-user; bricked accounts can't read each other's data).

## Cross-implementation contract

Both implementations expose the same surface for privacy actions:

```ts
interface PrivacyController {
  getCloudPolicy(): Promise<CloudPolicy>;
  setCloudPolicy(patch: Partial<CloudPolicy>): Promise<void>;
  getAuditLog(since: Date): Promise<AuditEntry[]>;
  exportAll(): Promise<{ archivePath: string }>;
  deleteAll(): Promise<{ deletedCounts: Record<string, number> }>;
}
```

Implementations:

- `blazen_os/src/blazend/privacy/controller.py`
- `rachel/lib/privacy/controller.dart`
