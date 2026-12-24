"""The nightly steps that read heard speech use a local model only, whatever the
task chains list (2026-12-24)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from llm_gate.routing.model_router import ModelRouter

from blazend.domains.ai_orchestrator.adapters.rpi5.learning import __main__ as nightly
from blazend.domains.ai_orchestrator.core import registry


class _Llm:
    available = True

    def __init__(self, name: str) -> None:
        self.name = name

    def chat(self, user: str, *, system: str | None = None) -> str:
        return self.name


def _router(monkeypatch: pytest.MonkeyPatch, chain: list[str]) -> None:
    cfg: dict[str, Any] = {"routing": {
        "tasks": {"command": chain, "open_qa": chain},
        "backends": {"paul-chat": {"cloud": True}, "claude-x": {"kind": "claude"}}}}
    router = ModelRouter(cfg, backends={n: _Llm(n) for n in chain})  # type: ignore[misc]
    monkeypatch.setattr(registry, "build_model_router", lambda: router)


CLOUD = ["claude", "gpt-5.5", "claude-x", "paul-chat"]


def test_the_review_skips_cloud_backends_listed_first(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _router(monkeypatch, [*CLOUD, "ollama-11b"])
    chat = nightly._deps(tmp_path, None).chat
    assert chat is not None and chat("usłyszane zdanie", "system") == "ollama-11b"


def test_no_local_backend_means_no_review(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _router(monkeypatch, CLOUD)
    assert nightly._deps(tmp_path, None).chat is None
