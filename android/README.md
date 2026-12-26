# Jessica — Android

Native Android implementation of the **Jessica** voice-first assistant.
Lives inside the `blazen_os` monorepo at `android/`, side-by-side with the
iOS app (`ios/`), the Pi 5 appliance (`rpi5/`), and the shared Rust core
(`domains/jessica-core`, `domains/jessica-ffi`).

| Item              | Choice                                       |
|-------------------|----------------------------------------------|
| Language          | Kotlin 2.0                                   |
| UI                | Jetpack Compose (Material 3)                 |
| Build             | Gradle 8.11.1 (wrapper committed) / AGP 8.7 / JDK 21 |
| Min SDK           | **30** (Android 11) — modern foreground service rules, predictable bg tasks |
| Target / Compile  | **35** (Android 15) — Compose 1.7 baseline; flip to 36 for AICore Gemini Nano |
| Languages (PL+EN) | Polish is the development default (`pl`); English ships day-1 |
| Voice stack       | openWakeWord in Rust (`domains/jessica-wake`, ONNX Runtime) + Android `SpeechRecognizer` (on-device first) + Android `TextToSpeech`; open questions go to paul |
| Shared core       | `domains/jessica-core/` (Rust) via `libjessica_ffi.so` (JNI) |

## Repo layout

```
blazen_os/android/
├── app/                  # Compose UI + ML wiring (the shippable APK)
│   └── src/main/
│       ├── kotlin/os/blazen/jessica/   # MainActivity, JessicaApp, UI
│       ├── res/                        # strings (PL/EN), themes
│       └── AndroidManifest.xml
├── core/                 # Kotlin port + JNI bindings to jessica-ffi
│   └── src/main/kotlin/os/blazen/jessica/core/
│       ├── JessicaCore.kt              # Idiomatic Kotlin API
│       ├── JessicaCoreNative.kt        # external fun bindings (M1)
│       └── IntentMatch.kt              # Shared data classes
├── docs/                 # Per-project docs (architecture, build, ML stack)
├── build.gradle.kts      # Root build (plugin versions only)
├── settings.gradle.kts   # :app, :core
├── gradle.properties
├── local.properties.example
├── Makefile              # Convenience targets
├── AGENTS.md
├── CLAUDE.md
└── README.md             # (this file)
```

## How it relates to the rest of the monorepo

| Concern                              | Lives in                                       |
|--------------------------------------|------------------------------------------------|
| Intent router, sync log (CRDT), reminder times and subjects | `domains/jessica-core/` |
| C ABI + JNI bridge                   | `domains/jessica-ffi/`                          |
| Shared intent YAML catalogue         | `configs/intents/` (copied into the APK by Gradle) |
| Product spec (PL+EN, shared with iOS)| `docs/product/`                                |
| iOS twin                             | `ios/`                                         |
| Pi 5 appliance                       | `rpi5/src/blazend/`, `rpi5/<domain>/blazend-*`, `scripts/` |

The Rust workspace lives at `domains/Cargo.toml`. `:core` calls
`libjessica_ffi.so` when it is packaged (`make native`) and falls back to a
pure-Kotlin matcher when it is not.

## Quick start

```bash
cd android/
make native                  # libjessica_ffi.so (arm64-v8a, x86_64)
make wake-models             # models/wake/*.onnx -> assets (WAKE_MODELS=… in a git worktree)
make build                   # debug APK
make test lint
make install                 # DEVICE=<serial> when several devices are attached
make provision               # paul's address and token, see below
```

`make provision` reads the gateway token from the caller's environment
(`BLAZEN_GATEWAY_TOKEN_SHAREABLE`, else `BLAZEN_GATEWAY_TOKEN`) and hands it to
a debug-only receiver that only the adb shell may call. The app keeps it
encrypted with a Keystore key. It can also be typed in the settings. Plain HTTP
is allowed only to the addresses in `res/xml/network_security_config.xml`
(`192.168.50.102`, `100.87.206.37`); another address needs HTTPS or an entry there.

For work without a microphone: `make say TEXT="która godzina"` runs a
conversation as if that had been heard, `make wake` as if the wake word had.
Then `adb logcat -s Jessica JessicaWake JessicaAsr JessicaTts JessicaService`.
What was heard or said is never logged. Every turn leaves one line,
`turn route=<…> asr=<ms> think=<ms> speak=<ms>`: `route` is `local:<intent>`,
`notyet:<intent>`, `paul`, `stop` or `dropped` (release builds leave the intent
out); `asr` includes the user's own speech; `think` near 4000 means that she said
"one moment" while waiting for paul.

See [`docs/build.md`](docs/build.md) for the toolchain.

## Using it

Open the app once after every reboot or update: Android lets a microphone service start
only from a visible app. From then on it listens in the background.

1. Say "Dżesika" (or tap the microphone), wait for the chime, speak.
   If she hears only "Dżesika", she answers "Słucham?" once and waits for the request.
2. After an answer she listens for eight more seconds. Without the wake word she
   then acts only on commands of the tablet and on answers to a question she has
   just asked; other speech in the room is dropped silently and goes nowhere.
   "Conversation without the wake word" in the settings accepts everything.
3. "Stop", "dość", "cicho", "przestań" end speech or the conversation.

| Handled | Commands |
|---------|----------|
| on the tablet | time, date, volume, notes (add, list, search, count), your name, language, repeat, help, what she knows, stop, sleep, reminders and alarms (set, list, cancel) |
| by paul | everything that matches no command, plus general questions |
| refused: "not on the tablet yet" | radio, music, audiobooks, news, weather, mail, Facebook, intercom, voice recordings, device pairing, system power and SSH |

The full table is `ROUTES` in `brain/Commands.kt`; a unit test fails when the
shared catalogue gains an intent without a route.

### Reminders

"Przypomnij mi za 10 minut o herbacie", "przypomnij mi jutro o 8 o lekach",
"ustaw budzik na 7", "obudź mnie o 6:45", "jakie mam przypomnienia". Times may be
digits or words: "o siódmej trzydzieści", "o wpół do ósmej", "za kwadrans ósma",
"za dwie godziny", "at half past seven", "jutro wieczorem o 8", "o 11 w nocy",
"za 3 dni o 8", "za tydzień o 8", "w piątek o 9", "w przyszły piątek o 9" or "za
tydzień w piątek o 9" or "w przyszłym tygodniu w piątek o 9" (the Friday of the next
calendar week), "31 grudnia o 9", "pierwszego o 9" (the next 1st of a month),
"pierwszego stycznia o ósmej", "3.02 o 8", "on February 3rd at 6 pm" (the next such
date, unless you say the year). A part of the day without an hour is its usual one: "jutro
rano" 8:00, "w południe" 12:00, "po południu" 15:00, "wieczorem" 19:00, "w nocy" 22:00,
"tonight" 20:00; she says which. A day alone is not enough: she asks for the time. She names the day in her answer:
"dziś", "jutro", "pojutrze", the weekday within six days, else the date. An hour without "rano" or "wieczorem" is
read on the 24-hour clock ("o ósmej" is 8:00, today or tomorrow). If she does not
understand the time, she asks for it.

To cancel: "usuń przypomnienie o herbacie", "skasuj budzik o 7", "anuluj budzik",
"usuń wszystkie [moje] przypomnienia" (alarms included), "usuń wszystkie budziki"; by day
"skasuj przypomnienie na 31 grudnia", "usuń wszystkie przypomnienia na jutro"; by a part of
a day "skasuj budzik na jutro rano", "cancel the reminder for tonight" (the hours are in
[`docs/14-RUST-PYTHON-SPLIT.md`](../docs/14-RUST-PYTHON-SPLIT.md)). "Jakie mam
przypomnienia na jutro" and "… na jutro rano" read only those. She says
what she cancelled. Without a subject she cancels the only reminder there is; when
several fit she reads them, cancels none and asks for a more precise command.

Reminders are kept on the tablet and re-armed after a reboot. She speaks a due
reminder once the current conversation is over, at the **alarm** volume (her
other speech follows the media volume), and leaves a notification. The
notification makes a sound only when speech failed or the alarm volume is zero,
and a silent ringer mode mutes that too.

### Battery (Samsung)

Samsung puts unused apps to sleep, which ends the wake word. In Jessica's
settings use "Wyłącz oszczędzanie dla Jessiki" and confirm the system dialog.
Then, in the tablet's settings, Bateria → Limity użycia w tle → Aplikacje nigdy
nieusypiane, add Jessica (menu names differ between One UI versions). Listening
keeps the processor working, so leave the tablet on its charger.

## Status (2026-12-24)

Checked on a Galaxy Tab Active4 Pro (Android 15) over adb:

- the Rust core loads and accepts all 91 intents of the shared catalogue;
- the microphone service runs, `AudioRecord` delivers 80 ms frames, and the
  microphone is released for a conversation and taken back after it;
- Polish recognition runs **on the device** (the pl-PL model is installed);
- Google's engine speaks with the offline voice `pl-PL-language`;
- an injected "głośniej" is handled locally and spoken; an open question reaches
  paul, and both a missing token (401) and an unreachable address are spoken.

- the wake word: the owner's voice scored 0.50–1.00, hence the threshold of 0.40;
- room speech after an answer is dropped without speech or a request;
- a reminder set for one minute ahead fired on time and was spoken;
- with the wake models missing or damaged, the screen says "Dotknij, aby mówić";
  with damaged ones the notification does too (with none, the service does not run).

Not checked yet:

- times in words and cancelling by voice (tested on the JVM and in Rust only);
- reminders after a real reboot, or when Android has stopped the app;
- how she sounds, and whether "stop" is heard over her own voice in a room;
- battery use and Samsung's background limits over a day.

English recognition uses the system service until its on-device model is
downloaded.
