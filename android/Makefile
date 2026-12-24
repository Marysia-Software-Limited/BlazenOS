# Makefile — Jessica Android dev workflow.
#
# The Gradle wrapper (gradlew, 8.11.1) is committed; no system gradle needed.
#
# Typical loop:
#   make build                       # ./gradlew assembleDebug
#   make test                        # JVM unit tests of :core and :app
#   make rust                        # libjessica_ffi.so (cargo-ndk) into core/src/main/jniLibs
#   make native wake-models          # Rust library + wake models for the APK
#   make provision                   # paul's address and token onto the device
#   make install                     # adb install -r app/build/.../app-debug.apk
#   make debug                       # ./gradlew installDebug + am start
#   make lint                        # ./gradlew lint
#   make clean

# --- Toolchain resolution ------------------------------------------------

REPO := $(abspath $(CURDIR)/..)
SDK ?= $(firstword $(wildcard $(HOME)/Android/Sdk $(HOME)/Library/Android/sdk))

# JDK 21 (Arch path) or Homebrew 17; paul's default JDK 27 is too new for AGP 8.7.
JAVA_HOME_FOUND := $(firstword $(wildcard /usr/lib/jvm/java-21-openjdk \
	/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home))
ifneq ("$(JAVA_HOME_FOUND)","")
  export JAVA_HOME := $(JAVA_HOME_FOUND)
endif

GRADLE_VERSION ?= 8.11.1

# adb target; override with DEVICE=<serial> when more than one is attached.
DEVICE ?=
ADB := adb $(if $(DEVICE),-s $(DEVICE))

GRADLEW := $(CURDIR)/gradlew
SYSTEM_GRADLE := $(shell command -v gradle 2>/dev/null)
GRADLE := $(if $(wildcard $(GRADLEW)),$(GRADLEW),$(SYSTEM_GRADLE))

# --- Targets -------------------------------------------------------------

.PHONY: build rust test test-core lint install debug clean local-properties wrapper toolchain require-gradle \
	native wake-models provision say wake

build: local-properties require-gradle
	$(GRADLE) assembleDebug

test: local-properties require-gradle
	$(GRADLE) :core:test :app:testDebugUnitTest

test-core: local-properties require-gradle
	$(GRADLE) :core:test

lint: local-properties require-gradle
	$(GRADLE) lint

install: build
	$(ADB) install -r app/build/outputs/apk/debug/app-debug.apk

debug: local-properties require-gradle
	$(GRADLE) installDebug
	$(ADB) shell am start -n os.blazen.jessica/.MainActivity

# Rust core for Android → core/src/main/jniLibs/<abi>/libjessica_ffi.so (gitignored).
# Needs: rustup target add aarch64-linux-android x86_64-linux-android; cargo install cargo-ndk
RUST_SDK ?= $(or $(ANDROID_HOME),$(firstword $(wildcard $(HOME)/Android/Sdk $(SDK))))
RUST_ABIS ?= arm64-v8a
# minSdk in app/build.gradle.kts
RUST_PLATFORM ?= 30

rust:
	cd ../domains && ANDROID_HOME="$(RUST_SDK)" cargo ndk $(addprefix -t ,$(RUST_ABIS)) \
		-P $(RUST_PLATFORM) -o "$(CURDIR)/core/src/main/jniLibs" \
		build --release -p jessica-ffi

clean:
	$(GRADLE) clean 2>/dev/null || true
	rm -rf .gradle build app/build core/build

# --- Native inputs of the APK (both gitignored) --------------------------

# Rust core for the tablet (arm64) and the emulator (x86_64).
# Needs: rustup target add aarch64-linux-android x86_64-linux-android
NDK ?= $(lastword $(sort $(wildcard $(SDK)/ndk/*)))
NDK_BIN = $(firstword $(wildcard $(NDK)/toolchains/llvm/prebuilt/*/bin))
JNI_LIBS := $(CURDIR)/app/src/main/jniLibs
RUST_OUT := $(REPO)/domains/target

native: export CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER = $(NDK_BIN)/aarch64-linux-android30-clang
native: export CC_aarch64_linux_android = $(NDK_BIN)/aarch64-linux-android30-clang
native: export CARGO_TARGET_X86_64_LINUX_ANDROID_LINKER = $(NDK_BIN)/x86_64-linux-android30-clang
native: export CC_x86_64_linux_android = $(NDK_BIN)/x86_64-linux-android30-clang
native:
	cargo build --manifest-path $(REPO)/domains/Cargo.toml --target-dir $(RUST_OUT) -p jessica-ffi --release \
		--target aarch64-linux-android --target x86_64-linux-android
	install -D $(RUST_OUT)/aarch64-linux-android/release/libjessica_ffi.so $(JNI_LIBS)/arm64-v8a/libjessica_ffi.so
	install -D $(RUST_OUT)/x86_64-linux-android/release/libjessica_ffi.so $(JNI_LIBS)/x86_64/libjessica_ffi.so

# Wake-word models from models/wake (override WAKE_MODELS in a git worktree).
WAKE_MODELS ?= $(REPO)/models/wake
wake-models:
	mkdir -p app/src/main/assets/wake
	cp $(addprefix $(WAKE_MODELS)/,melspectrogram.onnx embedding_model.onnx jessica.onnx) app/src/main/assets/wake/

# --- Driving a debug build over adb --------------------------------------

# Store paul's address and token on the device. The token comes from the
# caller's environment and goes through stdin, never through a command line here.
PAUL_URL ?= http://192.168.50.102:18100
provision: export TOKEN = $(or $(BLAZEN_GATEWAY_TOKEN_SHAREABLE),$(BLAZEN_GATEWAY_TOKEN))
provision:
	@test -n "$$TOKEN" || { echo "set BLAZEN_GATEWAY_TOKEN_SHAREABLE or BLAZEN_GATEWAY_TOKEN"; exit 1; }
	@printenv TOKEN | $(ADB) shell 'read -r t; am broadcast -n os.blazen.jessica/.debug.ProvisionReceiver --es url "$(PAUL_URL)" --es token "$$t" >/dev/null'
	@echo "sent to the device: $(PAUL_URL) and the token"

# make say TEXT="która godzina" — a conversation as if this had been heard.
say: export TEXT := $(TEXT)
say:
	@printenv TEXT | $(ADB) shell 'read -r t; am broadcast -n os.blazen.jessica/.debug.TurnReceiver --es text "$$t"'

# As if the wake word had been heard.
wake:
	$(ADB) shell am broadcast -n os.blazen.jessica/.debug.TurnReceiver

# --- Bootstrap helpers ---------------------------------------------------

local-properties:
	@if [ ! -f local.properties ]; then \
		echo "Writing local.properties (sdk.dir=$(SDK))"; \
		echo "sdk.dir=$(SDK)" > local.properties; \
	fi

wrapper: require-gradle
	$(GRADLE) wrapper --gradle-version=$(GRADLE_VERSION) --distribution-type=bin

require-gradle:
	@if [ -z "$(GRADLE)" ]; then \
		echo "ERROR: no gradlew and no system gradle found."; \
		exit 1; \
	fi
