"""Night task 2026-12-24 — owner name in the chat prompt.

The chat model must address the user by the name stored in the profile
(`set_name`), and never by a name guessed from the transcript (the nightly
review saw a reply addressed to "Beret"). The system prompt therefore has to
carry ONE rule, in both languages, next to the stored name.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from llm_gate.llm.localllm import LocalLlm

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import Assistant
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.gemini import GeminiClient
from blazend.domains.context.adapters.rpi5.memory import MemoryStore

NOW = datetime(2026, 6, 12, 14, 0, 0)


class _FakeLlm:
    """Records the system prompt it was asked with."""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.last_system: str | None = None

    def generate(self, *, system: str, user: str) -> str:
        self.last_system = system
        return self.reply


class _CapBackend:
    def __init__(self) -> None:
        self.seen: str | None = None
        self.available = True

    def chat(self, text: str, system: str = "") -> str:
        self.seen = system
        return "ok"


class _OneBackendRouter:
    def __init__(self, name: str, backend: _CapBackend) -> None:
        self._route = [(name, backend)]
        self.chat_task = ""

    def route(self, task):  # noqa: ANN001, ANN201
        return list(self._route)


def _assistant_with_name(tmp_path: Path, name: str, backend) -> Assistant:
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),
        router=_OneBackendRouter("claude", backend),
    )
    a.memory.set_profile("name", name, now=NOW)
    a.awake = True
    return a


def test_pl_prompt_asks_to_use_the_stored_name(tmp_path):
    """PL: the rule must name the profile, not the transcript."""
    backend = _CapBackend()
    a = _assistant_with_name(tmp_path, "Błazen", backend)
    a._chat("co u ciebie?", "pl")
    seen = backend.seen or ""
    assert "Błazen" in seen
    assert "zapisane w jego profilu" in seen
    assert "zapytania ani transkrypcji" in seen


def test_en_prompt_asks_to_use_the_stored_name(tmp_path):
    """EN parity: the same rule in English."""
    backend = _CapBackend()
    a = _assistant_with_name(tmp_path, "Błazen", backend)
    a._chat("how are you?", "en")
    seen = backend.seen or ""
    assert "Błazen" in seen
    assert "saved in their profile" in seen
    assert "transcript" in seen


def test_local_backend_gets_the_same_rule(tmp_path):
    """The on-device path is held to the same rule (CPU is the contract)."""
    fake = _FakeLlm("ok")
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),
        llm=LocalLlm(backend=fake),
    )
    a.memory.set_profile("name", "Błazen", now=NOW)
    a.awake = True
    a._chat("co u ciebie?", "pl")
    seen = fake.last_system or ""
    assert "Błazen" in seen and "zapisane w jego profilu" in seen


def test_no_rule_without_a_stored_name(tmp_path):
    """Unknown name → nothing is invented; no rule line at all."""
    backend = _CapBackend()
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),
        router=_OneBackendRouter("claude", backend),
    )
    a.awake = True
    a._chat("jak się masz?", "pl")
    seen = backend.seen or ""
    assert "zapisane w jego profilu" not in seen
    assert "saved in their profile" not in seen
