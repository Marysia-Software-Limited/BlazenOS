# Makefile — Jessica Android dev workflow.
#
# The Gradle wrapper (gradlew, 8.11.1) is committed; no system gradle needed.
#
# Typical loop:
#   make build                       # ./gradlew assembleDebug
#   make test                        # ./gradlew :core:test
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

.PHONY: build test test-core lint install debug clean local-properties wrapper toolchain require-gradle

build: local-properties require-gradle
	$(GRADLE) assembleDebug

test: test-core

test-core: local-properties require-gradle
	$(GRADLE) :core:test

lint: local-properties require-gradle
	$(GRADLE) lint

install: build
	$(ADB) install -r app/build/outputs/apk/debug/app-debug.apk

debug: local-properties require-gradle
	$(GRADLE) installDebug
	$(ADB) shell am start -n os.blazen.jessica/.MainActivity

clean:
	$(GRADLE) clean 2>/dev/null || true
	rm -rf .gradle build app/build core/build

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
