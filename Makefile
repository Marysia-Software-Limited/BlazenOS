# blazen_os — top-level Makefile
#
# Goals (in declared order of usefulness):
#   make help              # list targets
#   make install-deps      # host dependencies (qemu, python venv, rust, ...)
#   make build             # python venv + cargo build (host arch)
#   make rust              # cargo build --release (host arch)
#   make rust-aarch64      # cross-compile for Pi 5 (aarch64-unknown-linux-gnu)
#   make python            # python venv + deps only
#   make gen-events        # regenerate IPC event types (Python + Rust) from JSON Schemas
#   make models            # download + verify all on-device ML models
#   make dev               # run the full stack on the dev host (no VM)
#   make vm-image          # build the SD-card image as qcow2 for QEMU
#   make pi-image          # build the SD-card image as .img for `dd`
#   make qemu-setup        # download Raspberry Pi OS Lite + extract kernel/DTB
#   make run-vm            # boot the qcow2 image in QEMU with virtual audio
#   make flash DEVICE=...  # write the .img to a real SD card (guarded)
#   make test              # Tier 0..3 (unit + component + VM scenarios)
#   make test-fast         # Tier 0..1 only (cargo test + pytest)
#   make test-vm           # Tier 2..3 only
#   make test-scenario S=NAME   # single scenario from tests/scenarios/
#   make test-soak         # 24h scenario loop (long-running)
#   make audio-fixtures    # synth all WAV inputs via Piper TTS
#   make audit             # security/safety lint of configs + image
#
# Mobile twins (Android + iOS in this monorepo — see docs/17-MOBILE-MONOREPO.md):
#   make mobile            # build both surfaces (iOS only runs on macOS)
#   make test-mobile       # test both surfaces
#   make build-android     # ./gradlew assembleDebug
#   make test-android      # :core JVM tests
#   make build-ios         # xcodebuild (macOS only — no-op elsewhere)
#   make test-ios          # JessicaCore swift tests
#   make clean-mobile      # wipe android/build + ios/build + DerivedData
#
#   make clean             # remove build artifacts (NOT models)
#   make distclean         # also remove models, fixtures, vm-images, target/
#
# All paths are relative to the repo root. No assumption of being run on a Pi.

# REPO_ROOT: pwd, not `git rev-parse`, because some users have a parent
# git repo that would otherwise capture us.
REPO_ROOT      := $(shell pwd)
VENV           := $(REPO_ROOT)/.venv
PY             := $(VENV)/bin/python
PIP            := $(VENV)/bin/pip
RUFF           := $(VENV)/bin/ruff
MYPY           := $(VENV)/bin/mypy
QEMU           := qemu-system-aarch64
CARGO          := cargo
# Prefer `~/.cargo/bin/cross` (rustup install location) over a bare name,
# because `make`'s default PATH usually drops it. Falls back to plain
# `cross` if installed system-wide.
CROSS          := $(shell command -v $(HOME)/.cargo/bin/cross 2>/dev/null || echo cross)
RUST_TARGET    ?= aarch64-unknown-linux-gnu
SCENARIO       ?= 01-wake-word
DEVICE         ?=
IMAGE_NAME     ?= blazen_os
IMAGE_VERSION  ?= 0.0.1-dev
VM_IMAGE       := $(REPO_ROOT)/vm-images/$(IMAGE_NAME)-$(IMAGE_VERSION).qcow2
PI_IMAGE       := $(REPO_ROOT)/vm-images/$(IMAGE_NAME)-$(IMAGE_VERSION).img

.DEFAULT_GOAL := help

.PHONY: help
help:
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | \
	  awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-22s\033[0m %s\n", $$1, $$2}'

# -------- host setup --------

.PHONY: install-deps
install-deps: ## Install host toolchain (qemu, python venv, rust, pi-gen prereqs)
	./scripts/install-deps.sh

$(VENV)/bin/python:
	python3 -m venv $(VENV)
	$(PIP) install --upgrade pip wheel

.PHONY: venv python
venv python: $(VENV)/bin/python ## Create the Python virtualenv and install the rpi5 appliance package
	$(PIP) install -e domains/audiobook-catalog
	$(PIP) install -e domains/mesh-registry
	$(PIP) install -e domains/mesh-llm
	$(PIP) install -e domains/context-sync
	$(PIP) install -e "domains/llm-gate[cloud]"   # git submodule: gateway, knowledge base, router, backends, owner notices
	cd rpi5 && $(PIP) install -e ".[dev]"
	$(PIP) install -e linux/agent           # Linux-node agent (imports blazend from rpi5, installed above)

# -------- build --------
# Two Cargo workspaces: domains/ (shared core: ipc, fabric, jessica-core,
# jessica-ffi) and rpi5/crates/ (appliance units). The appliance depends on
# the core one-directionally. See docs/14-RUST-PYTHON-SPLIT.md.

.PHONY: build
build: python rust ## Build both Python (venv) and Rust (host arch)

.PHONY: rust
rust: ## Build all Rust crates for the host (shared core + appliance)
	cd domains && $(CARGO) build --release --workspace
	cd rpi5/crates && $(CARGO) build --release --workspace

.PHONY: rust-aarch64
rust-aarch64: ## Cross-build Rust crates for Pi 5 (aarch64-unknown-linux-gnu)
	@if [ -x "$(CROSS)" ] || command -v "$(CROSS)" >/dev/null 2>&1; then \
	  echo "Using $(CROSS) for aarch64 cross-build"; \
	  cd "$(REPO_ROOT)/domains" && "$(CROSS)" build --release --workspace --target $(RUST_TARGET); \
	  cd "$(REPO_ROOT)/rpi5/crates" && BLAZEN_REPO="$(REPO_ROOT)" "$(CROSS)" build --release --workspace --target $(RUST_TARGET); \
	else \
	  echo "cross not found at $(CROSS); falling back to cargo (needs ALSA aarch64 sysroot)"; \
	  cd "$(REPO_ROOT)/domains" && $(CARGO) build --release --workspace --target $(RUST_TARGET); \
	  cd "$(REPO_ROOT)/rpi5/crates" && $(CARGO) build --release --workspace --target $(RUST_TARGET); \
	fi

# -------- IPC events code-gen --------

.PHONY: learn-sync
learn-sync: ## Pull jessica-ts learning labels + consume (lexicon boost, wake negatives, speaker profile)
	$(PY) scripts/learn-sync.py --pull

# Code eval smoke run (T06, paul only; docs/24-CODE-EVAL.md). The harness is llm-gate's
# `llm_gate.eval` (domains/llm-gate/docs/EVAL.md). Needs the gateway token
# (BLAZEN_GATEWAY_TOKEN) in the environment and task set $(EVAL_TASKSET) under
# ~/.local/share/blazen/eval/tasks/ (found through the parent of BLAZEN_DATA_DIR).
EVAL_MODEL   ?= paul-code-fast
EVAL_TASKSET ?= v1
EVAL_ARGS    ?=
.PHONY: eval-smoke
eval-smoke: venv ## Code eval smoke subset on one model (EVAL_MODEL, EVAL_TASKSET, EVAL_ARGS=--rag)
	@test -n "$$BLAZEN_GATEWAY_TOKEN$$LLM_GATE_TOKEN" || { echo "BLAZEN_GATEWAY_TOKEN is not set"; exit 2; }
	BLAZEN_DATA_DIR=$${BLAZEN_DATA_DIR:-$(HOME)/.local/share/blazen/data} \
	  BLAZEN_EVAL_WORK=$${BLAZEN_EVAL_WORK:-$(CURDIR)/_test_projects/eval} \
	  LLM_GATE_EVAL_MODELS=$${LLM_GATE_EVAL_MODELS:-paul-code,paul-code-fast} \
	  LLM_GATE_EVAL_PAUSE_ON_GAMEMODE=$${LLM_GATE_EVAL_PAUSE_ON_GAMEMODE:-paul-code-fast} \
	  $(PY) -m llm_gate.eval run --taskset $(EVAL_TASKSET) --model $(EVAL_MODEL) \
	  --subset smoke --repeats 1 $(EVAL_ARGS)

.PHONY: gen-events
gen-events: python ## Regenerate IPC event types (Python + Rust) from JSON Schemas
	$(PY) scripts/gen-event-types.py --schemas configs/_schema/events \
	  --python-out rpi5/src/blazend/events/_generated.py \
	  --rust-out  domains/blazend-ipc/src/events/_generated.rs

# -------- model wrangling --------

.PHONY: models
models: venv ## Download + verify all on-device ML models
	$(PY) scripts/install_models.py --config configs/llm.yaml --config configs/asr.yaml --config configs/tts.yaml --config configs/wake-word.yaml --config configs/embeddings.yaml --config configs/speaker-id.yaml

# -------- dev-host launcher (no VM) --------

.PHONY: dev
dev: build ## Run the full blazend stack on the dev host (no VM; fastest iteration)
	./scripts/dev-run.sh

.PHONY: demo
demo: venv ## Jessica prototype REPL (name + Polish chat + Gemini news + memory/reminders)
	cd rpi5 && BLAZEN_DATA_DIR=$${BLAZEN_DATA_DIR:-$(REPO_ROOT)/vm-runs/jessica-data} $(PY) -m blazend.domains.ai_orchestrator.adapters.rpi5.assistant

# -------- cross-host sync (git via GitHub origin; see docs/16-SYNC-PROTOCOL.md) --------
# Canonical hub: git@github.com:Marysia-Software-Limited/BlazenOS.git (branch main).
# paul and rachel are both clones. Pull before shared-boundary work; commit;
# then `make sync-push` (test-fast gates the push). The other host pulls.

.PHONY: sync-pull
sync-pull: ## Pull latest from GitHub origin (fast-forward only)
	git pull --ff-only origin main

.PHONY: sync-push
sync-push: test-fast ## test-fast, then push committed work to origin (refuses if tests red or tree dirty)
	@git diff --quiet && git diff --cached --quiet || { echo "ERROR: uncommitted changes — commit first, then 'make sync-push'."; exit 1; }
	git push origin main

.PHONY: rachel-pull
rachel-pull: ## Converge the rachel host: ssh in and fast-forward pull from origin
	ssh $${BLAZEN_SYNC_HOST:-rachel} "cd ~/dev/blazen_os && git pull --ff-only origin main"

.PHONY: paul-test-fast
paul-test-fast: sync-push ## Push to origin, then pull + run test-fast on paul
	ssh $${BLAZEN_SYNC_HOST:-paul} "cd ~/dev/blazen_os && git pull --ff-only origin main && make test-fast"

.PHONY: paul-vm-image
paul-vm-image: sync-push ## Push to origin, then pull + build the qcow2 image on paul (long-running)
	ssh $${BLAZEN_SYNC_HOST:-paul} "cd ~/dev/blazen_os && git pull --ff-only origin main && make vm-image"

# -------- DEPRECATED rsync sync (kept only for bulk build-artifact transfer) --------
.PHONY: sync-paul push-paul
sync-paul push-paul: ## [deprecated → use git 'make sync-push'] Rsync source tree to the sync host
	./scripts/sync-to-paul.sh

.PHONY: pull-paul
pull-paul: ## [deprecated → use git 'make sync-pull'] Rsync sync host's changes back
	./scripts/sync-from-paul.sh

# -------- QEMU + image build --------

.PHONY: qemu-smoke
qemu-smoke: ## Verify qemu-system-aarch64 + virt machine work on this host
	./scripts/qemu-smoke.sh

.PHONY: qemu-setup
qemu-setup: ## Download Raspberry Pi OS Lite + extract kernel/DTB for QEMU boot
	./scripts/setup-qemu-env.sh

.PHONY: vm-image
vm-image: venv rust-aarch64 ## Build the qcow2 DEV image for QEMU (login blazen + ssh on). Models lazy-loaded; run `make models` first to pre-bundle.
	./scripts/build-image.sh --format qcow2 --out $(VM_IMAGE) --dev

.PHONY: pi-image
pi-image: venv rust-aarch64 ## Build the RELEASE .img for `dd` to SD (blazen nologin + ssh off). See vm-image for a dev build.
	./scripts/build-image.sh --format raw --out $(PI_IMAGE)

.PHONY: pi-image-dev
pi-image-dev: venv rust-aarch64 ## Build a DEV .img for SD (login blazen + ssh on) — for on-hardware bring-up before the voice path exists.
	./scripts/build-image.sh --format raw --out $(PI_IMAGE) --dev

.PHONY: pi-image-jessica
pi-image-jessica: venv rust-aarch64 ## Full-fat DEV .img for the jessica appliance: Bielik 1.5B + all on-device models + ML wheelhouse baked, Jabra-only, hostname jessica.
	BLAZEN_BAKE_MODELS=1 BLAZEN_HOSTNAME=jessica ./scripts/build-image.sh --format raw --out $(PI_IMAGE) --dev

.PHONY: flash
flash: ## Flash the .img to DEVICE=/dev/diskN (guarded, prompts for confirm)
	@if [ -z "$(DEVICE)" ]; then echo "Usage: make flash DEVICE=/dev/diskN"; exit 1; fi
	./scripts/flash-sd.sh --image $(PI_IMAGE) --device $(DEVICE)

.PHONY: run-vm
run-vm: ## Boot the qcow2 image in QEMU with virtual audio
	./scripts/run-vm.sh --image $(VM_IMAGE) --config configs/vm/qemu-raspi.yaml

# -------- testing --------

.PHONY: test
test: test-fast test-vm ## Full pyramid (Tier 0..3)

.PHONY: test-fast
test-fast: venv lint ## Tier 0 (unit) + Tier 1 (component, mocked) — Python AND Rust (core + appliance)
	cd rpi5 && $(PY) -m pytest tests/unit tests/component -x --tb=short
	$(PY) -m pytest domains/audiobook-catalog/tests domains/mesh-registry/tests domains/mesh-llm/tests domains/context-sync/tests linux/agent/tests -q --ignore=linux/agent/tests/integration
	$(MAKE) --no-print-directory llm-gate-check
	cd domains && $(CARGO) test --workspace --quiet
	cd rpi5/crates && $(CARGO) test --workspace --quiet

.PHONY: test-vm
test-vm: venv ## Tier 2 (pipeline in VM) + Tier 3 (scenarios)
	$(PY) rpi5/tests/tools/e2e-runner.py --all --image $(VM_IMAGE)

.PHONY: test-scenario
test-scenario: venv ## Run one scenario: make test-scenario S=01-wake-word
	$(PY) rpi5/tests/tools/e2e-runner.py --scenario rpi5/tests/scenarios/$(SCENARIO).yaml --image $(VM_IMAGE)

.PHONY: test-soak
test-soak: venv ## Tier 5: 24-hour scenario loop with telemetry
	$(PY) rpi5/tests/tools/e2e-runner.py --soak 24h --image $(VM_IMAGE)

.PHONY: installer-check
installer-check: ## Lint + cross-distro smoke of installer/ (shellcheck, dry-run, Debian+Fedora containers)
	shellcheck -S error -x installer/install.sh installer/lib/*.sh installer/bin/blazen-audio-env
	installer/install.sh --dry-run --mode desktop --profile cuda >/dev/null
	installer/install.sh --dry-run --mode appliance --profile cpu >/dev/null
	docker run --rm -v "$(REPO_ROOT)/installer:/installer:ro" debian:trixie \
	  bash -c 'cd /installer && bash install.sh --dry-run --profile cpu >/dev/null && echo debian-ok'
	docker run --rm -v "$(REPO_ROOT)/installer:/installer:ro" fedora:41 \
	  bash -c 'cd /installer && bash install.sh --dry-run --profile cpu >/dev/null && echo fedora-ok'

.PHONY: audio-fixtures
audio-fixtures: venv ## Synthesise all WAV inputs from scenario YAMLs (via Piper)
	$(PY) rpi5/tests/tools/synth-audio.py --scenarios rpi5/tests/scenarios --out rpi5/tests/fixtures/audio

.PHONY: speaker-check
speaker-check: ## Closed-loop speaker test: tones on the Jabra, heard by the sensor mic (paul)
	python3 scripts/speaker-check.py --levels 50 100

# -------- safety / hygiene --------

# Static hygiene gate, enforced as a prerequisite of `test-fast` so formatting /
# lint / type drift can't accumulate (it did once: 14 fmt files + 21 mypy errors
# slipped in before this gate existed). Python: ruff + mypy(strict, src/blazend).
# Rust: rustfmt --check + clippy -D warnings, both workspaces.
.PHONY: lint
lint: venv ## Static hygiene: ruff + mypy (Python), fmt --check + clippy (Rust, both workspaces)
	$(RUFF) check rpi5 scripts linux/agent domains/context-sync domains/mesh-llm
	cd rpi5 && $(MYPY)
	cd linux/agent && $(MYPY) src
	cd domains/context-sync && $(MYPY) src
	cd domains/mesh-llm && $(MYPY) src
	cd domains && $(CARGO) fmt --check
	cd rpi5/crates && $(CARGO) fmt --check
	cd domains && $(CARGO) clippy --workspace --all-targets -- -D warnings
	cd rpi5/crates && $(CARGO) clippy --workspace --all-targets -- -D warnings

# The gate for unattended night tasks (.llm-gate/checks.yaml): Python only and
# about two minutes, so it can judge every round. Not a replacement for test-fast.
.PHONY: check-night
check-night: ## Fast Python gate for llm-gate night tasks: ruff, mypy, unit + component
	$(RUFF) check rpi5 scripts
	cd rpi5 && $(MYPY)
	cd rpi5 && $(PY) -m pytest tests/unit tests/component -x -q --tb=short -p no:cacheprovider

# llm-gate (domains/llm-gate) is a git submodule with its own public repository
# and its own checks; blazen's lint/mypy/pytest targets never treat it as blazen
# code. test-fast runs its gate here: ruff, ruff format, mypy strict and the
# tests llm-gate marks `quick` for a caller's gate (doors, privacy, spend,
# permissions, owner notices and the voice seam; owner decision 2026-12-27 — the
# full suite takes hours and is llm-gate's own job before each of its releases).
# `make llm-gate-check-full` runs everything.
.PHONY: llm-gate-check llm-gate-check-full
llm-gate-check: LLM_GATE_PYTEST := -m quick
llm-gate-check-full: LLM_GATE_PYTEST :=
llm-gate-check llm-gate-check-full: ## The llm-gate submodule's checks (quick subset / full suite)
	@[ -f domains/llm-gate/pyproject.toml ] || { echo "domains/llm-gate is empty — git submodule update --init domains/llm-gate"; exit 1; }
	cd domains/llm-gate && $(RUFF) check . && $(RUFF) format --check . && $(MYPY) && $(PY) -m pytest -q $(LLM_GATE_PYTEST)

# -------- paul GPU service fleet (P4) --------
# Manage the shared GPU services this node advertises in mesh.yaml (paul:
# ollama / blazen-whisper / blazen-xtts). BLAZEN_NODE selects the node (default paul).
.PHONY: fleet-status fleet-verify fleet-start fleet-stop fleet-restart
fleet-status: venv ## GPU fleet: health (systemctl + reachability + VRAM)
	BLAZEN_NODE=$${BLAZEN_NODE:-paul} $(VENV)/bin/jessica --fleet status
fleet-verify: venv ## GPU fleet: verify (nonzero exit if any service is down)
	BLAZEN_NODE=$${BLAZEN_NODE:-paul} $(VENV)/bin/jessica --fleet verify
fleet-start: venv ## GPU fleet: start all services (sudo systemctl)
	BLAZEN_NODE=$${BLAZEN_NODE:-paul} $(VENV)/bin/jessica --fleet start
fleet-stop: venv ## GPU fleet: stop all services (sudo systemctl)
	BLAZEN_NODE=$${BLAZEN_NODE:-paul} $(VENV)/bin/jessica --fleet stop
fleet-restart: venv ## GPU fleet: restart all services (sudo systemctl)
	BLAZEN_NODE=$${BLAZEN_NODE:-paul} $(VENV)/bin/jessica --fleet restart

.PHONY: test-integration
test-integration: venv ## Live-mesh checks: this node's access to every shared resource (needs the constellation up)
	BLAZEN_INTEGRATION=1 $(PY) -m pytest linux/agent/tests/integration -v

.PHONY: audit
audit: venv ## Lint configs, scan deps, dry-run firewall rules
	$(PY) scripts/audit.py

.PHONY: clean
clean: ## Remove build artifacts (keeps models + fixtures)
	rm -rf vm-images _test_projects build dist .pytest_cache .ruff_cache rpi5/.pytest_cache rpi5/.ruff_cache
	cd domains && $(CARGO) clean || true
	cd rpi5/crates && $(CARGO) clean || true
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

.PHONY: distclean
distclean: clean clean-mobile ## Also remove models, audio fixtures, the venv, and Rust target
	rm -rf models rpi5/tests/fixtures/audio $(VENV) domains/target rpi5/crates/target

# -------- Mobile twins ---------------------------------------------------
# Thin pass-through targets. The per-project Makefile owns the real logic
# (android/Makefile, ios/Makefile). These exist so the root `make` knows
# every surface and `make help` lists them.

.PHONY: mobile
mobile: build-android build-ios ## Build both mobile surfaces (iOS skipped on Linux)

.PHONY: test-mobile
test-mobile: test-android test-ios ## Test both mobile surfaces

.PHONY: build-android
build-android: ## Build the Android app (./gradlew assembleDebug)
	$(MAKE) -C android build

.PHONY: test-android
test-android: ## Run the Android :core JVM tests
	$(MAKE) -C android test

.PHONY: build-ios
build-ios: ## Build the iOS app (skipped on non-macOS; needs xcodebuild)
	@if [ "$(shell uname)" = "Darwin" ]; then \
		$(MAKE) -C ios build; \
	else \
		echo "Skipping build-ios: xcodebuild is macOS-only. Edit Swift sources and project.yml on paul; build the binary on the mac."; \
	fi

.PHONY: test-ios
test-ios: ## Run JessicaCore Swift tests (skipped if `swift` is missing)
	@if command -v swift >/dev/null 2>&1; then \
		$(MAKE) -C ios test; \
	else \
		echo "Skipping test-ios: `swift` not on PATH. Install Swift CLI or run on the mac."; \
	fi

.PHONY: clean-mobile
clean-mobile: ## Wipe Android + iOS build outputs
	$(MAKE) -C android clean || true
	$(MAKE) -C ios clean || true
