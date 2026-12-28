"""Tier 1 — blazend.config layered loader."""

from __future__ import annotations

from pathlib import Path

import pytest

from blazend.config import ConfigLoader, load


@pytest.fixture
def repo_configs(monkeypatch: pytest.MonkeyPatch) -> Path:
    root = Path(__file__).resolve().parents[3] / "configs"
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(root))
    return root


def test_load_system(repo_configs: Path):
    cfg = ConfigLoader().load("system")
    assert cfg.get("version") == 1
    # Polish-only runtime (Decision 2026-06-27): EN deferred, assets retained.
    # See docs/13-LANGUAGES.md.
    assert cfg.get("languages.enabled") == ["pl"]
    assert cfg.get("ssh.enabled") is True   # on by default (pubkey-only); see docs/06
    assert cfg.get("telemetry.enabled") is False


def test_load_asr_default_multilingual(repo_configs: Path):
    cfg = load("asr")
    # 8 GB baked default is multilingual `small`; language pinned to Polish
    # (Polish-only runtime — EN deferred). See docs/13-LANGUAGES.md.
    assert cfg.get("active") == "small"
    assert cfg.get("language") == "pl"


def test_load_llm_engine_safe(repo_configs: Path):
    cfg = load("llm")
    # Default engine must not assume Hailo is present.
    assert cfg.get("active_engine") in {"auto", "cpu"}


@pytest.mark.parametrize(("env", "raw", "name", "expected"), [
    # Not the shipped `small`: an ignored override must fail here.
    pytest.param("BLAZEN_ASR_MODEL", "medium", "asr", "medium", id="scalar"),
    pytest.param("BLAZEN_WAKE_WORDS", "hey_blazen_en, hey_blazen_pl, alexa", "wake-word",
                 ["hey_blazen_en", "hey_blazen_pl", "alexa"], id="list"),
])
def test_env_override_active(repo_configs: Path, monkeypatch: pytest.MonkeyPatch,
                             env: str, raw: str, name: str, expected: object):
    monkeypatch.setenv(env, raw)
    assert load(name).get("active") == expected


def test_missing_key_defaults_with_get_and_raises_with_require(repo_configs: Path):
    cfg = load("system")
    assert cfg.get("nonexistent", "fallback") == "fallback"
    with pytest.raises(KeyError):
        cfg.require("nonexistent.deep.key")
