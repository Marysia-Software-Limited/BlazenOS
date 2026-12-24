# Build & toolchain

## Prerequisites

| Tool             | Version              | Install                                              |
|------------------|----------------------|------------------------------------------------------|
| JDK              | 21                   | `/usr/lib/jvm/java-21-openjdk`, picked by the Makefile (the Mac uses Homebrew 17) |
| Android SDK      | 35                   | Android Studio → SDK Manager                         |
| Android NDK      | 26 or newer          | SDK Manager; the Makefile takes the newest           |
| Gradle           | 8.11.1               | `./gradlew`, committed                               |
| `adb`            | platform-tools 35    | bundled with SDK                                     |
| Rust             | stable               | `rustup target add aarch64-linux-android x86_64-linux-android` |

## Build matrix

```bash
make build                   # ./gradlew assembleDebug
make test                    # :core and :app JVM tests
make lint                    # ./gradlew lint
make install                 # adb install -r app-debug.apk on a connected device
make debug                   # installDebug + am start
make clean                   # ./gradlew clean + wipe build/ dirs
```

## Native library and wake models

`make native` builds `domains/jessica-ffi` with plain cargo and the NDK linker
into `app/src/main/jniLibs/`. `make wake-models` copies the three ONNX files from
`models/wake/` into `app/src/main/assets/wake/`. Both are gitignored, and the app
runs without them (Kotlin intent matcher, tap-to-talk).

ONNX Runtime comes from `com.microsoft.onnxruntime:onnxruntime-android` 1.23.2.
Rust opens its `libonnxruntime.so` by path, hence `useLegacyPackaging = true`.

## Signing (release)

Out of scope for M0. M1+:

- Generate an upload keystore (`keytool -genkey -v -keystore ...`).
- Store the keystore outside the repo; reference via env-var-resolved
  Gradle props (`signingConfigs.release.storeFile = System.getenv("UPLOAD_KEYSTORE")`).
- Never commit `*.keystore`, `*.jks`, or `keystore.properties`.

## CI

Per-PR build runs on the monorepo's GitHub Actions config (see
`/Makefile` and the `make build-android` umbrella target). Wiring is
trivial — Ubuntu runner + `actions/setup-java@v4` + `gradle :app:build`.
The release pipeline (signing + Play Console) is paul-only and gated on
a manual workflow dispatch.
