"""paul as the higher brain (2026-12-21): Claude backend, conversation on the
chat_task chain while commands stay local, the LLM gateway, mesh peer tokens."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
import zlib
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.anthropic_llm import (
    AnthropicError,
    AnthropicLlm,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
    CommandRag,
    HybridCfg,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.mesh_openai import MeshOpenAiLlm
from blazend.domains.ai_orchestrator.adapters.rpi5.gateway.server import (
    Gateway,
    GatewayError,
    make_handler,
    split_messages,
    token_ok,
)
from blazend.domains.ai_orchestrator.core.model_router import ModelRouter, Task
from blazend.domains.local_ai.adapters.rpi5.localllm import LlmError

REPO = Path(__file__).resolve().parents[3]
INTENTS = yaml.safe_load((REPO / "configs" / "intents" / "system.yaml").read_text(
    encoding="utf-8"))["intents"]
SEED = yaml.safe_load((REPO / "configs" / "command-examples.yaml").read_text(
    encoding="utf-8"))
NOW = datetime(2026, 12, 21, 12, 0)


# -- Claude backend --------------------------------------------------------------


class _Messages:
    def __init__(self, resp: Any = None, exc: Exception | None = None) -> None:
        self.resp, self.exc, self.calls = resp, exc, []

    def create(self, **kw: Any) -> Any:
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return self.resp


def _claude(resp: Any = None, exc: Exception | None = None) -> tuple[AnthropicLlm, _Messages]:
    msgs = _Messages(resp, exc)
    client = SimpleNamespace(beta=SimpleNamespace(messages=msgs))
    return AnthropicLlm(api_key="k", client=client), msgs


def _resp(*blocks: tuple[str, str], stop: str = "end_turn") -> Any:
    return SimpleNamespace(stop_reason=stop, content=[
        SimpleNamespace(type=t, text=x) for t, x in blocks])


def test_claude_reads_only_text_blocks_and_sends_history_and_fallbacks():
    llm, msgs = _claude(_resp(("thinking", ""), ("text", "Bo światło "), ("text", "się rozprasza.")))
    out = llm.chat("Dlaczego niebo jest niebieskie?", system="persona",
                   history=[("cześć", "hej")])
    assert out == "Bo światło się rozprasza."
    kw = msgs.calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["system"] == "persona"
    assert kw["messages"][0] == {"role": "user", "content": "cześć"}
    assert kw["messages"][-1]["content"] == "Dlaczego niebo jest niebieskie?"
    assert kw["fallbacks"] == "default"
    assert kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert kw["output_config"] == {"effort": "low"}


def test_claude_refusal_and_errors_become_llm_errors():
    llm, _ = _claude(_resp(stop="refusal"))
    with pytest.raises(LlmError):
        llm.chat("x")
    llm, _ = _claude(exc=RuntimeError("overloaded"))
    with pytest.raises(AnthropicError):
        llm.chat("x")
    llm, _ = _claude(_resp(("text", "  ")))
    with pytest.raises(AnthropicError):
        llm.chat("x")


def test_claude_without_key_is_unavailable(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    llm = AnthropicLlm()
    assert not llm.available
    with pytest.raises(AnthropicError):
        llm.chat("x")


# -- router -----------------------------------------------------------------------


class _Fake:
    def __init__(self, answer: str | None, available: bool = True) -> None:
        self.answer, self.available, self.calls = answer, available, []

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


def test_router_knows_cloud_backends_and_chat_task():
    r = _router({}, chat_task="open_qa")
    assert r.chat_task == "open_qa"
    assert r.is_cloud("claude") and r.is_cloud("gpt-5.5") and r.is_cloud("paul-chat")
    assert not r.is_cloud("bocian-s")


def test_router_builds_claude_from_the_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    r = ModelRouter({"routing": {"tasks": {"open_qa": ["claude"]}}})
    first = r.first(Task.OPEN_QA)
    assert first is not None and first[0] == "claude"
    assert isinstance(first[1], AnthropicLlm)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert ModelRouter({"routing": {"tasks": {"open_qa": ["claude"]}}}).first(Task.OPEN_QA) is None


# -- engine: conversation goes to chat_task, commands stay local ------------------


class _BowEmbedder:
    def embed(self, texts, *, kind="passage"):  # noqa: ANN001, ARG002
        out = []
        for t in texts:
            v = np.zeros(256)
            for w in t.lower().replace(",", " ").split():
                v[zlib.crc32(w.encode()) % 255] += 1.0
            v[255] += 0.1
            out.append(v.tolist())
        return out


def _assistant(tmp_path, monkeypatch, router: ModelRouter):  # noqa: ANN001, ANN202
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import Assistant
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.gemini import GeminiClient
    from blazend.domains.context.adapters.rpi5.memory import MemoryStore

    rag = CommandRag(base=tmp_path / "ci", seed=SEED, learned=None, intents=INTENTS,
                     embedder=_BowEmbedder(),
                     cfg=HybridCfg(enabled=True, accept=0.9, margin=0.05, consider=0.3, top_k=5))
    a = Assistant(memory=MemoryStore(tmp_path / "m.json"), gemini=GeminiClient(api_key=""),
                  router=router, commands=rag)
    a.awake = True
    return a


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


# -- gateway ----------------------------------------------------------------------


def test_split_messages_pairs_history_and_keeps_the_last_user_turn():
    system, hist, user = split_messages([
        {"role": "system", "content": "S"},
        {"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
        {"role": "user", "content": "c"}])
    assert (system, hist, user) == ("S", [("a", "b")], "c")
    with pytest.raises(GatewayError):
        split_messages([{"role": "assistant", "content": "x"}])
    with pytest.raises(GatewayError):
        split_messages([])


def test_gateway_maps_models_to_task_chains():
    bocian, claude = _Fake("lokalnie"), _Fake("z chmury")
    gw = Gateway(_router({"bocian-s": bocian, "claude": claude}))
    engine, resp = gw.complete({"model": "jessica-command",
                                "messages": [{"role": "user", "content": "hej"}]})
    assert engine == "bocian-s" and claude.calls == []
    engine, resp = gw.complete({"model": "jessica-chat",
                                "messages": [{"role": "user", "content": "hej"}]})
    assert engine == "claude"
    assert resp["choices"][0]["message"]["content"] == "z chmury"
    with pytest.raises(GatewayError) as e:
        gw.complete({"model": "gpt-4", "messages": [{"role": "user", "content": "x"}]})
    assert e.value.status == 404


def test_token_check_fails_closed():
    assert token_ok("Bearer s3cret", "s3cret")
    assert not token_ok("Bearer nope", "s3cret")
    assert not token_ok(None, "s3cret")
    assert not token_ok("Bearer ", "")


def test_gateway_over_http_requires_the_token_and_serves_a_mesh_client():
    gw = Gateway(_router({"bocian-s": _Fake("lokalnie"), "claude": _Fake("z chmury")}))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(gw, "s3cret"))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"{url}/v1/models", timeout=5)
        assert e.value.code == 401
        assert not MeshOpenAiLlm(url, model="jessica-chat").available  # no token
        client = MeshOpenAiLlm(url, model="jessica-chat", token="s3cret")
        assert client.available
        assert client.chat("hej", system="S", history=[("a", "b")]) == "z chmury"
        req = urllib.request.Request(
            f"{url}/v1/chat/completions", data=json.dumps({"model": "jessica-chat",
                                                           "messages": []}).encode(),
            headers={"Authorization": "Bearer s3cret", "Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 400
    finally:
        srv.shutdown()
