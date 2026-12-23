"""The brain's use of the llm_gate router and knowledge base (2026-12-21/22).

Conversation goes to the ``chat_task`` chain while commands stay local, a cloud
failure falls to the next backend, a cloud reply that claims an action is not
used, shareable knowledge passages reach Claude while private evidence keeps
the question on local models. Moved here from the deleted ``test_cloud_chat``
and ``test_knowledge_rag`` (stage 2, 2026-12-23): the router and the knowledge
base are the llm_gate package now, but the engine that drives them is blazen's.
Also the Gemini client's history threading (from ``test_llm_history``), which
stays in blazen.
"""

from __future__ import annotations

import zlib
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml
from llm_gate.knowledge.knowledge import KnowledgeContext
from llm_gate.knowledge.store import Hit
from llm_gate.llm.localllm import LlmError
from llm_gate.routing.model_router import ModelRouter

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
    CommandRag,
    HybridCfg,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import Assistant
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.gemini import GeminiClient
from blazend.domains.context.adapters.rpi5.memory import MemoryStore

REPO = Path(__file__).resolve().parents[3]
INTENTS = yaml.safe_load((REPO / "configs" / "intents" / "system.yaml").read_text(
    encoding="utf-8"))["intents"]
SEED = yaml.safe_load((REPO / "configs" / "command-examples.yaml").read_text(
    encoding="utf-8"))
NOW = datetime(2026, 12, 21, 12, 0)


class _Fake:
    def __init__(self, answer: str | None, available: bool = True) -> None:
        self.answer, self.available = answer, available
        self.calls: list[tuple[str, str | None, Any]] = []

    def chat(self, user: str, *, system: str | None = None, history: Any = None) -> str:
        self.calls.append((user, system, history))
        if self.answer is None:
            raise LlmError("down")
        return self.answer

    def chat_stream(self, user: str, **kw: Any):  # noqa: ANN201
        yield self.chat(user, **kw)


def _router(backends: dict[str, Any], **routing: Any) -> ModelRouter:
    cfg = {"routing": {
        "tasks": {"command": ["bocian-s"], "open_qa": ["claude", "gpt-5.5", "bocian-s"]},
        "backends": {"paul-chat": {"cloud": True}},
        **routing}}
    return ModelRouter(cfg, backends=backends)


class _BowEmbedder:
    def embed(self, texts: list[str], *, kind: str = "passage") -> list[list[float]]:  # noqa: ARG002
        out = []
        for t in texts:
            v = np.zeros(256)
            for w in t.lower().replace(",", " ").split():
                v[zlib.crc32(w.encode()) % 255] += 1.0
            v[255] += 0.1
            out.append(v.tolist())
        return out


class _K:
    def __init__(self, ctx: KnowledgeContext) -> None:
        self.ctx = ctx

    def context_for(self, text: str, *, header: str = "",  # noqa: ARG002
                    budget_ms: Any = None) -> KnowledgeContext:  # noqa: ARG002
        return self.ctx


def _ctx(private: bool) -> KnowledgeContext:
    h = Hit(1, "jessica" if private else "dev", "/x/n.md", 1, 2, "t", "tekst", private)
    return KnowledgeContext(local="\n\nLOKALNE", cloud="" if private else "\n\nLOKALNE",
                            local_only=private, hits=[h])


def _assistant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, router: ModelRouter,
               knowledge: Any = None) -> Assistant:
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    rag = CommandRag(base=tmp_path / "ci", seed=SEED, learned=None, intents=INTENTS,
                     embedder=_BowEmbedder(),  # type: ignore[arg-type]
                     cfg=HybridCfg(enabled=True, accept=0.9, margin=0.05, consider=0.3, top_k=5))
    a = Assistant(memory=MemoryStore(tmp_path / "m.json"), gemini=GeminiClient(api_key=""),
                  router=router, commands=rag, knowledge=knowledge)
    a.awake = True
    return a


# -- conversation on the chat_task chain, commands stay local -------------------------


def test_conversation_is_answered_by_claude_after_bocian_decides(tmp_path, monkeypatch):
    bocian, claude = _Fake("Bocian mówi."), _Fake("Claude mówi.")
    a = _assistant(tmp_path, monkeypatch,
                   _router({"bocian-s": bocian, "claude": claude}, chat_task="open_qa"))
    r = a.route("Dżesika, opowiedz mi coś ciekawego o gwiazdach", now=NOW)
    assert r.action == "chat" and r.text == "Claude mówi."
    assert r.data["engine"] == "claude" and r.data["decided_by"] == "bocian-s"
    # Bocian saw the command list; Claude got the plain chat prompt, no commands.
    assert "POLECENIE" in (bocian.calls[0][1] or "")
    assert "POLECENIE" not in (claude.calls[0][1] or "")


def test_a_command_never_reaches_the_cloud(tmp_path, monkeypatch):
    claude = _Fake("Claude mówi.")
    a = _assistant(tmp_path, monkeypatch, _router(
        {"bocian-s": _Fake("POLECENIE: włącz trójkę"), "claude": claude}, chat_task="open_qa"))
    r = a.route("Dżesika, weź tę trójkę puszczaj no", now=NOW)
    assert r.action == "intent" and r.data["intent"] == "radio_play"
    assert claude.calls == []


def test_cloud_failure_falls_to_chatgpt_then_keeps_bocians_reply(tmp_path, monkeypatch):
    gpt = _Fake("GPT mówi.")
    a = _assistant(tmp_path, monkeypatch, _router(
        {"bocian-s": _Fake("Bocian mówi."), "claude": _Fake(None), "gpt-5.5": gpt},
        chat_task="open_qa"))
    assert a.route("Dżesika, opowiedz mi coś o gwiazdach", now=NOW).data["engine"] == "gpt-5.5"
    bocian = _Fake("Bocian mówi.")
    a = _assistant(tmp_path, monkeypatch, _router(
        {"bocian-s": bocian, "claude": _Fake(None), "gpt-5.5": _Fake(None)},
        chat_task="open_qa"))
    r = a.route("Dżesika, opowiedz mi coś o gwiazdach", now=NOW)
    assert r.text == "Bocian mówi." and r.data["engine"] == "bocian-s"
    assert len(bocian.calls) == 1  # reused, not asked twice


def test_without_chat_task_the_command_chain_answers(tmp_path, monkeypatch):
    claude = _Fake("Claude mówi.")
    a = _assistant(tmp_path, monkeypatch,
                   _router({"bocian-s": _Fake("Bocian mówi."), "claude": claude}))
    assert a.route("Dżesika, opowiedz mi coś o gwiazdach", now=NOW).text == "Bocian mówi."
    assert claude.calls == []


def test_cloud_reply_claiming_an_action_is_not_used(tmp_path, monkeypatch):
    a = _assistant(tmp_path, monkeypatch, _router(
        {"bocian-s": _Fake("Bocian mówi."), "claude": _Fake("Zapisałam to dla ciebie.")},
        chat_task="open_qa"))
    r = a.route("Dżesika, opowiedz mi coś o gwiazdach", now=NOW)
    assert r.text == "Bocian mówi."


# -- knowledge passages: shareable to Claude, private evidence stays local ------------


def _rag_router(backends: dict[str, Any]) -> ModelRouter:
    return ModelRouter({"routing": {"tasks": {
        "command": ["bocian-s"], "open_qa": ["claude", "rachel-bielik-11b", "bocian-s"]},
        "chat_task": "open_qa"}}, backends=backends)


def test_shareable_passages_go_to_claude(tmp_path, monkeypatch):
    claude, bocian = _Fake("Claude mówi."), _Fake("Bocian mówi.")
    a = _assistant(tmp_path, monkeypatch, _rag_router({"claude": claude, "bocian-s": bocian}),
                   _K(_ctx(False)))
    r = a.route("Dżesika, opowiedz mi o bramce na paulu", now=NOW)
    assert r.text == "Claude mówi." and r.data["sources"] == ["/x/n.md:1-2"]
    assert "LOKALNE" in (claude.calls[0][1] or "")


def test_private_evidence_never_reaches_the_cloud(tmp_path, monkeypatch):
    claude, rachel, bocian = _Fake("Claude mówi."), _Fake("Rachel mówi."), _Fake("Bocian mówi.")
    a = _assistant(tmp_path, monkeypatch, _rag_router(
        {"claude": claude, "rachel-bielik-11b": rachel, "bocian-s": bocian}), _K(_ctx(True)))
    r = a.route("Dżesika, opowiedz mi co zapisałem o furtce", now=NOW)
    assert claude.calls == []
    assert r.text == "Rachel mówi." and r.data["engine"] == "rachel-bielik-11b"
    assert "LOKALNE" in (rachel.calls[0][1] or "")


# -- Gemini (role "model", parts-shaped contents): multi-turn history -----------------

HISTORY = [("pierwsze pytanie", "pierwsza odpowiedź"), ("drugie pytanie", "druga odpowiedź")]


def test_gemini_chat_builds_alternating_contents():
    sent: list[dict[str, Any]] = []

    def transport(_url: str, body: dict[str, Any]) -> dict[str, Any]:
        sent.append(body)
        return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}

    client = GeminiClient(api_key="test-key", transport=transport)
    assert client.chat("teraz", system="S", history=HISTORY) == "ok"
    contents = sent[0]["contents"]
    assert [c["role"] for c in contents] == ["user", "model", "user", "model", "user"]
    assert [c["parts"][0]["text"] for c in contents] == [
        "pierwsze pytanie", "pierwsza odpowiedź", "drugie pytanie", "druga odpowiedź", "teraz"]
    assert sent[0]["systemInstruction"] == {"parts": [{"text": "S"}]}


def test_gemini_chat_without_history_unchanged():
    sent: list[dict[str, Any]] = []

    def transport(_url: str, body: dict[str, Any]) -> dict[str, Any]:
        sent.append(body)
        return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}

    client = GeminiClient(api_key="test-key", transport=transport)
    client.chat("teraz")
    assert sent[0]["contents"] == [{"role": "user", "parts": [{"text": "teraz"}]}]
