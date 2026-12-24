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
 │    └── SpokenWords           wake-word stripping, stop words
 ├── brain/
 │    ├── Commands              catalogue match → local action / paul / not yet
 │    ├── PaulClient            streaming chat completions from paul's gateway
 │    ├── SentenceSplitter      stream → sentences
 │    └── Phrases               spoken PL/EN strings by conversation language
 └── data/                      settings (token under a Keystore key), notes, volume
        │ Kotlin
core/  JessicaCore, JessicaCoreNative (JNI), PureKotlinIntents (fallback)
        │ JNI
domains/jessica-ffi → jessica-core (intents, notes), jessica-wake (detector)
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
