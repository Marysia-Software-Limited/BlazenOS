"""Shared test baseline for the Pi 5 surface.

Tests run against the REPO's ``configs/`` tree unless a test (or the caller's
environment) points ``BLAZEN_CONFIG_ROOT`` elsewhere — the message catalog
(``blazend.i18n``) and every ``blazend.config.load`` consumer need a config
root to resolve strings; without one, an unset dev box would fall back to
``/usr/share/blazen`` + ``/etc/blazen`` and the catalog would come up empty
(messages degrade to their keys, failing phrase assertions confusingly).

The runtime directory defaults to a throw-away one: on a developer box that
also RUNS Jessica, ``$XDG_RUNTIME_DIR/blazen`` is the live node's directory, and
its markers (``language``, ``speaking`` …) must never steer a test or be
written by one (2026-12-23: paul's ``language`` marker made the ASR loop tests
re-decode).

Also resets the process-wide i18n catalog cache between tests so a test that
monkeypatches the config root never leaks its catalog into the next test.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

# A run started BY the live node inherits its environment (2026-12-24: the night
# workshop ran this gate from the learning job — site config, the live runtime
# directory and the mesh file came along, one test failed on the mesh and the
# rest ran against the live directories). Such a run gets the repo's baseline
# like any other; BLAZEN_TEST_KEEP_ENV=1 keeps the caller's values on purpose.
if os.environ.get("BLAZEN_TEST_KEEP_ENV") != "1":
    for _var in ("BLAZEN_CONFIG_ROOT", "BLAZEN_RUNTIME_DIR", "BLAZEN_DATA_DIR",
                 "BLAZEN_MODELS_DIR", "BLAZEN_MESH", "BLAZEN_LLM_OLLAMA_URL"):
        os.environ.pop(_var, None)
    # Unit handling goes through this command; no test may reach real units.
    os.environ["BLAZEN_SYSTEMCTL"] = "true"
# No test may reach the real speaker. On a machine with a Jabra (paul) every
# Orchestrator a test started ran `amixer -c USB set PCM 30%` — the appliance
# default — and left the speakerphone's own stage at 3/11 = -24 dB after each
# gate (found 2026-12-25; "the volume drops by itself" since 2026-10-11). An
# empty card makes the supervisor skip amixer; test_jabra_hw_pin sets its own.
os.environ["BLAZEN_MIXER_CARD"] = ""
os.environ.setdefault("BLAZEN_CONFIG_ROOT", str(REPO_ROOT / "configs"))
os.environ.setdefault("BLAZEN_RUNTIME_DIR", tempfile.mkdtemp(prefix="blazen-test-rt-"))

# No test may reach a real cloud model: a shell that happens to hold the site's
# keys (2026-12-24: a run right after loading secrets.env) would otherwise let
# the engine's cloud fallbacks answer for a missing fake. A test that needs a
# key sets its own with monkeypatch.
for _key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CHAT_GPT_KEY",
             "GEMINI_API_KEY", "GOOGLE_API_KEY", "BLAZEN_GATEWAY_TOKEN",
             "BLAZEN_TELEGRAM_TOKEN"):
    os.environ.pop(_key, None)


@pytest.fixture(autouse=True)
def _reset_i18n_cache():
    import blazend.i18n as i18n

    i18n._CATALOG = None
    yield
    i18n._CATALOG = None
