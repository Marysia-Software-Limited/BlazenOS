"""paul's knowledge base in the owner's IDEs (2026-12-22): the `paul-rag` model,
streaming, MCP and the tokenless Ollama protocol — and their privacy rules."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import datetime
from http.server import ThreadingHTTPServer
from typing import Any

import pytest

from blazend.domains.ai_orchestrator.adapters.rpi5.gateway.server import (
    Gateway,
    GatewayError,
    GatewayServer,
    NetSet,
    make_handler,
    make_ollama_handler,
    split_messages,
)
from blazend.domains.ai_orchestrator.core.cloud_budget import DAY, IDE, CloudBudget
from blazend.domains.ai_orchestrator.core.model_router import ModelRouter
from blazend.domains.knowledge.adapters.rpi5.knowledge import KnowledgeContext
from blazend.domains.knowledge.adapters.rpi5.store import Hit
from blazend.domains.local_ai.adapters.rpi5.localllm import LlmError

PUBLIC = Hit(1, "dev", "/dev/gw.md", 1, 4, "gw", "Bramka wymaga tokenu.", False, 0.9)
PRIVATE = Hit(2, "jessica", "/notes/furtka.md", 1, 2, "furtka", "Kod furtki 1234.", True, 0.95)


class _Fake:
    def __init__(self, answer: str | None, pieces: list[str] | None = None) -> None:
        self.answer, self.pieces, self.available = answer, pieces, True
        self.calls: list[tuple[str, str | None]] = []

    def chat(self, user: str, *, system: str | None = None, history: Any = None) -> str:
        self.calls.append((user, system))
        if self.answer is None:
            raise LlmError("down")
        return self.answer


class _Streaming(_Fake):
    def stream_text(self, user: str, *, system: str | None = None,
                    history: Any = None) -> Iterator[str]:
        self.calls.append((user, system))
        if self.pieces is None:
            raise LlmError("down")
        yield from self.pieces


class _K:
    """Knowledge stand-in: the best hit is private when ``private_top``."""

    def __init__(self, private_top: bool) -> None:
        self.hits = [PRIVATE, PUBLIC] if private_top else [PUBLIC]
        self.asked: list[dict[str, Any]] = []
        self.store = type("S", (), {"stats": staticmethod(
            lambda: {"dev": {"files": 1, "chunks": 1, "embedded": 1}})})()

    def context_for(self, question: str, **kw: Any) -> KnowledgeContext:
        self.asked.append({"q": question, **kw})
        hits = [h for h in self.hits if kw.get("include_private", True) or not h.private]
        ctx = KnowledgeContext(hits=hits, local_only=bool(hits and hits[0].private))
        ctx.local = "\nLOCAL:" + " | ".join(h.text for h in hits)
        ctx.cloud = "\nCLOUD:" + " | ".join(h.text for h in hits if not h.private)
        return ctx

    def search(self, query: str, *, top_k: int, sources: Any,
               include_private: bool) -> list[Hit]:
        return [h for h in self.hits if include_private or not h.private][:top_k]


def _gw(backends: dict[str, Any], k: Any = None) -> Gateway:
    router = ModelRouter({"routing": {
        "tasks": {"code": ["claude-ide", "bocian-s"], "open_qa": ["claude", "bocian-s"]},
        "backends": {"claude-ide": {"kind": "claude", "max_tokens": 8192,
                                    "effort": "medium", "purpose": "ide"}}}},
        backends=backends)
    return Gateway(router, k)


def _body(text: Any, **kw: Any) -> dict[str, Any]:
    return {"model": "paul-rag", "messages": [{"role": "user", "content": text}], **kw}


def test_ide_messages_may_carry_content_parts_and_tool_turns():
    system, hist, user = split_messages([
        {"role": "developer", "content": "D"},
        {"role": "user", "content": [{"type": "text", "text": "plik"},
                                     {"type": "image_url", "image_url": {"url": "x"}},
                                     {"type": "text", "text": "pytanie"}]},
        {"role": "tool", "content": "wynik"}])
    assert (system, hist, user) == ("D", [], "plik\npytanie")
    with pytest.raises(GatewayError):
        split_messages([{"role": "user", "content": 7}])


def test_router_builds_kind_claude_backends_with_their_own_purpose(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    r = ModelRouter({"routing": {"tasks": {"code": ["claude-ide"]}, "backends": {
        "claude-ide": {"kind": "claude", "max_tokens": 8192, "effort": "medium",
                       "purpose": "ide"}}}})
    assert r.is_cloud("claude-ide")
    name, llm = next(r.route("code"))
    assert name == "claude-ide"
    assert (llm.max_tokens, llm.effort, llm.purpose) == (8192, "medium", "ide")


def test_paul_rag_uses_the_code_chain_with_shareable_passages_for_the_cloud():
    claude, bocian = _Fake("kod"), _Fake("lokalnie")
    k = _K(private_top=False)
    gw = _gw({"claude-ide": claude, "bocian-s": bocian}, k)
    engine, resp = gw.complete(_body("x" * 5000 + " jak działa bramka?"))
    assert engine == "claude-ide" and resp["choices"][0]["message"]["content"] == "kod"
    assert resp["x_sources"] == ["/dev/gw.md:1-4"]
    assert "CLOUD:Bramka" in (claude.calls[0][1] or "")
    # The IDE's question sits at the end of a long message: retrieval uses the tail.
    assert len(k.asked[0]["q"]) == 1500 and k.asked[0]["q"].endswith("bramka?")


def test_private_top_hit_keeps_the_ide_turn_local():
    claude, bocian = _Fake("kod"), _Fake("lokalnie")
    gw = _gw({"claude-ide": claude, "bocian-s": bocian}, _K(private_top=True))
    engine, _ = gw.complete(_body("kod do furtki?"))
    assert engine == "bocian-s" and claude.calls == []
    assert "Kod furtki" in (bocian.calls[0][1] or "")


def test_stream_falls_through_a_cloud_failure_before_the_first_piece():
    gw = _gw({"claude-ide": _Streaming("x", pieces=None), "bocian-s": _Fake("lokalnie")})
    a = gw.answer(_body("hej"), stream=True)
    assert a.engine == "bocian-s" and list(a.pieces) == ["lokalnie"]
    gw = _gw({"claude-ide": _Streaming("x", pieces=["", "Ala ", "ma kota"]),
              "bocian-s": _Fake("lokalnie")})
    a = gw.answer(_body("hej"), stream=True)
    assert a.engine == "claude-ide" and "".join(a.pieces) == "Ala ma kota"


def test_ide_budget_has_its_own_daily_cap(tmp_path):
    clock = lambda: datetime(2026, 12, 22, 15, 0)  # noqa: E731
    b = CloudBudget(tmp_path / "spend.jsonl", ide_daily_usd=1.0, clock=clock)
    assert b.allows(IDE) and b.allows(DAY)
    b.record(IDE, "claude-opus-5-5", {"input_tokens": 200_000, "output_tokens": 10_000})
    assert b.today_spent(IDE) == pytest.approx(1.0)
    assert not b.allows(IDE)
    assert b.allows(DAY)  # Jessica keeps talking
    assert b.today_spent() == pytest.approx(1.0)  # the same $200 month


def _serve(handler: Any) -> tuple[ThreadingHTTPServer, str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _post(url: str, body: Any, token: str | None = "s3cret") -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, resp.read()


def test_openai_stream_is_server_sent_events():
    gw = _gw({"claude-ide": _Streaming("x", pieces=["Ala ", "ma"]), "bocian-s": _Fake("l")})
    srv, url = _serve(make_handler(gw, "s3cret"))
    try:
        _s, raw = _post(f"{url}/v1/chat/completions", _body("hej", stream=True))
        events = [ln[len("data: "):] for ln in raw.decode().split("\n\n") if ln]
        assert events[-1] == "[DONE]"
        chunks = [json.loads(e) for e in events[:-1]]
        assert all(c["object"] == "chat.completion.chunk" for c in chunks)
        text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
        assert text == "Ala ma" and chunks[-1]["choices"][0]["finish_reason"] == "stop"
    finally:
        srv.shutdown()


def test_mcp_search_never_returns_private_passages_and_needs_the_token():
    gw = _gw({}, _K(private_top=True))
    srv, url = _serve(make_handler(gw, "s3cret"))
    mcp = f"{url}/mcp"
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            _post(mcp, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token=None)
        assert e.value.code == 401
        _s, raw = _post(mcp, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "t", "version": "1"}}})
        init = json.loads(raw)["result"]
        assert init["protocolVersion"] == "2025-06-18" and "tools" in init["capabilities"]
        status, raw = _post(mcp, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert status == 202 and raw == b""
        _s, raw = _post(mcp, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in json.loads(raw)["result"]["tools"]]
        assert names == ["search_knowledge", "knowledge_status"]
        _s, raw = _post(mcp, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "search_knowledge", "arguments": {"query": "kod do furtki"}}})
        text = json.loads(raw)["result"]["content"][0]["text"]
        assert "/dev/gw.md:1-4" in text and "furtk" not in text.lower()
        _s, raw = _post(mcp, {"jsonrpc": "2.0", "id": 4, "method": "nope"})
        assert json.loads(raw)["error"]["code"] == -32601
    finally:
        srv.shutdown()


def test_ollama_protocol_lists_models_and_streams_ndjson():
    gw = _gw({"claude-ide": _Streaming("Ala ma", pieces=["Ala ", "ma"]),
              "bocian-s": _Fake("l")})
    srv, url = _serve(make_ollama_handler(gw))
    try:
        with urllib.request.urlopen(f"{url}/api/tags", timeout=5) as r:
            tags = [m["name"] for m in json.loads(r.read())["models"]]
        assert "paul-rag:latest" in tags and "jessica-command:latest" not in tags
        _s, raw = _post(f"{url}/api/chat", _body("hej") | {"model": "paul-rag:latest"},
                        token=None)
        lines = [json.loads(ln) for ln in raw.decode().splitlines()]
        assert "".join(ln["message"]["content"] for ln in lines) == "Ala ma"
        assert lines[-1]["done"] and not lines[0]["done"]
        _s, raw = _post(f"{url}/api/generate", {"model": "paul-rag", "prompt": "hej",
                                                "stream": False}, token=None)
        one = json.loads(raw)
        assert one["response"] == "Ala ma" and one["done"]
    finally:
        srv.shutdown()


def test_tokenless_ollama_caller_off_host_gets_no_private_sources():
    k = _K(private_top=True)
    bocian = _Fake("lokalnie")
    gw = _gw({"claude-ide": _Fake("kod"), "bocian-s": bocian}, k)
    # Nobody is "trusted" here: the loopback test client stands in for a tailnet device.
    srv, url = _serve(make_ollama_handler(gw, private_from=[]))
    try:
        _s, raw = _post(f"{url}/api/chat", _body("kod do furtki?", stream=False), token=None)
        assert json.loads(raw)["message"]["content"] == "kod"  # public evidence → cloud ok
        assert k.asked[-1]["include_private"] is False
        assert all("1234" not in (s or "") for _u, s in bocian.calls)
    finally:
        srv.shutdown()


def test_netsets_take_addresses_networks_and_mapped_ipv6():
    ns = NetSet(["127.0.0.1", "::1", "192.168.50.0/24", "10.42.42.0/24", "100.64.0.0/10"])
    assert "192.168.50.165" in ns and "10.42.42.2" in ns and "100.81.130.35" in ns
    assert "::ffff:192.168.50.7" in ns and "::1" in ns and "127.0.0.1" in ns
    assert "192.168.51.1" not in ns and "8.8.8.8" not in ns and "nonsense" not in ns


def test_gateway_server_drops_callers_outside_allow_from():
    gw = _gw({"bocian-s": _Fake("ok")}, None)
    for allow, reachable in ((["10.42.42.0/24"], False), (["127.0.0.0/8"], True), (None, True)):
        srv = GatewayServer(("127.0.0.1", 0), make_ollama_handler(gw), allow_from=allow)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/api/version"
            try:
                with urllib.request.urlopen(url, timeout=5) as resp:
                    ok = resp.status == 200
            except (urllib.error.URLError, ConnectionError, OSError):
                ok = False
            assert ok is reachable, allow
        finally:
            srv.shutdown()
            srv.server_close()


def test_private_from_takes_networks():
    k = _K(private_top=True)
    gw = _gw({"claude-ide": _Fake("kod"), "bocian-s": _Fake("lokalnie")}, k)
    srv, url = _serve(make_ollama_handler(gw, private_from=["127.0.0.0/8"]))
    try:
        _s, raw = _post(f"{url}/api/chat", _body("kod do furtki?", stream=False), token=None)
        assert k.asked[-1]["include_private"] is True
        assert json.loads(raw)["message"]["content"] == "lokalnie"  # private → stays local
    finally:
        srv.shutdown()
