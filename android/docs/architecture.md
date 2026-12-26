# Android architecture

```
app/   Compose UI, voice loop, foreground service
 ├── JessicaApp                 wires everything together, one instance per process
 ├── MainActivity, ui/          HomeScreen, SettingsScreen, PermissionGate
 ├── voice/
 │    ├── JessicaOrchestrator   the conversation (plain coroutines, unit-tested)
 │    ├── Contracts             Asr, Speaker, WakeGate, WakeEngine
 │    ├── WakeListener          AudioRecord 16 kHz → WakeEngine, 80 ms frames
 │    ├── NativeWakeEngine      WakeEngine over JessicaCoreNative.nativeWake*
 │    ├── JessicaForegroundService   keeps WakeListener alive off screen
 │    ├── JessicaAsr            SpeechRecognizer, on-device first
 │    ├── JessicaTts            TextToSpeech, sentence queue, audio focus
 │    ├── Reminders            alarms, receivers, the service that speaks them
 │    └── SpokenWords           wake-word stripping, stop words
 ├── brain/
 │    ├── Commands              catalogue match → local action / paul / not yet
 │    ├── ReminderPhrase        spoken time → date, digits only (fallback without the Rust core)
 │    ├── ReminderMatch         which reminder "o herbacie" means, for cancelling (stems from Rust)
 │    ├── PaulClient            streaming chat completions from paul's gateway
 │    ├── SentenceSplitter      stream → sentences
 │    └── Phrases               spoken PL/EN strings by conversation language
 └── data/                      settings (token under a Keystore key), notes, reminders, volume
        │ Kotlin
core/  JessicaCore, JessicaCoreNative (JNI), PureKotlinIntents (fallback)
        │ JNI
domains/jessica-ffi → jessica-core (intents, notes, reminder times), jessica-wake (detector)
```

## Voice loop

```
  Idle ──wake word (chime) | tap──▶ Listening ──▶ Thinking ──▶ Speaking ──▶ FollowUp
   ▲                                  8 s            ▲                        8 s │
   │                                                 └──────── more speech ───────┤
   └────────────── silence, "stop", tap, "idź spać" ─────────────────────────────┘
```

- One coroutine runs one conversation. Cancelling it silences speech, closes the
  recogniser and drops the request to paul.
- The conversation holds the microphone (`WakeGate.pause`) from start to end, so
  the wake listener never hears Jessica. A fresh engine is opened afterwards.
- In the follow-up an utterance is matched first. It is acted on when it is a
  `LOCAL` command, starts with the wake word, or follows a reply that ended with a
  question; otherwise it is dropped (`freeConversation` turns this off).
- While she speaks, the recogniser listens for a stop word only. A stop word that
  is part of her own sentence is ignored. A switch in the settings turns this off.
- Paul's answer is spoken sentence by sentence while it streams. After four
  seconds of silence she says she is asking; failures become a spoken phrase.
  Connection limit 3 s, first token 12 s. Paul gets the last six turns that he
  answered; notes and other local commands are never sent.

## Speech recognition

On first use of a language `JessicaAsr` asks the on-device recogniser which
models are installed (API 33+). Installed: it is used. Otherwise the default
system service is used and a download is requested once. Errors 12/13 at run time
lead to the same fallback; errors 8/11 (busy, disconnected) are retried.
Every session uses a new `SpeechRecognizer`, created 200 ms after the previous
audio user let go. `retry after error … rescued=true|false` counts the retries.

## Reminders

`JessicaCore.parseReminder` (Rust, `jessica-core/src/reminder_time.rs`) splits the
utterance into a time and a subject; it gets the local time from the app and returns
wall-clock time or, for "za 10 minut", elapsed seconds, so Kotlin alone deals with time
zones. `ReminderPhrase` is the older digits-only parser, used without the library (JVM
tests); new forms go to Rust. `ReminderStore` keeps `reminders.json`, and
`DeviceReminders` arms one exact alarm for each. `ReminderReceiver` hands a due
one to `ReminderService` (type `mediaPlayback`, never the microphone), which waits
for the conversation to end and speaks. `BootReceiver` re-arms after a reboot or
an update. The store is still Kotlin.

`reminder_delete` narrows the pending reminders by time or by day
(`JessicaCore.parseReminderDay`, Rust only: "na jutro", "na jutro rano" with its bounds), then by subject (word stems of
`JessicaCore.reminderKeys`, the same as on paul; `ReminderMatch` has its own only for builds
without the library) or, for "budzik" without a subject, to the alarms. One left: it is
cancelled together with its exact alarm. Several: she reads them and cancels none,
unless "wszystkie" was said.

## Why two modules

- **`:app`** is the only module that depends on AGP / AndroidX /
  Compose. It's the shippable APK and the natural place for OS-touching
  code (mic, TTS, AICore, notifications).
- **`:core`** is plain Kotlin JVM. It compiles on a laptop without the
  Android SDK, which keeps the round-trip for unit-test work fast and
  lets the iOS team check the contract by reading the Kotlin source.

## Naming choices

- **Package:** `os.blazen.jessica.*` — the JNI exports in
  `domains/jessica-ffi/src/jni_bridge.rs` already bake in
  `Java_os_blazen_jessica_core_*`, so this naming is the contract.
- **Native lib:** `jessica_ffi` (loaded as `libjessica_ffi.so`).
- **Application ID:** `os.blazen.jessica` — same as the package for
  simplicity; we'll split if the appstore presence ever needs it.

## Threading

- `JessicaCore` calls are safe from any thread (the Rust side holds a `Mutex`).
- The orchestrator and `WakeListener` run on the main dispatcher; audio capture,
  the wake engine and network reads run on `Dispatchers.IO`.
- The service is `START_NOT_STICKY`: Android refuses a microphone service that
  starts from the background, so `MainActivity` starts it.
