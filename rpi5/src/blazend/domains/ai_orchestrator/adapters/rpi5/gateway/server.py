"""Gateway logic, kept free of sockets so it is unit-testable.

:class:`Gateway` turns an OpenAI chat-completions body into one routed call:
the ``model`` names the task chain, the messages become (system, history, user),
and the first backend of the chain that answers wins. :func:`make_handler`
wraps it in a stdlib HTTP handler with bearer-token auth (the gateway spends the
owner's API money, so it fails closed without a token).
"""

from __future__ import annotations

import hmac
import json
import logging
import threading
import time
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler
from typing import Any

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.openai import OpenAiError
from blazend.domains.ai_orchestrator.core.model_router import Task
from blazend.domains.local_ai.adapters.rpi5.localllm import LlmError

log = logging.getLogger("blazend.gateway")

# Served model name → task chain on paul.
MODELS: dict[str, Task] = {
    "jessica-command": Task.COMMAND,
    "jessica-chat": Task.OPEN_QA,
}
MAX_BODY = 256 * 1024


class GatewayError(Exception):
    """A request the gateway answers with an HTTP error."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def split_messages(
    messages: Sequence[Any] | None,
) -> tuple[str, list[tuple[str, str]], str]:
    """OpenAI messages → (system, history pairs, last user message)."""
    if not isinstance(messages, list) or not messages:
        raise GatewayError(400, "messages must be a non-empty list")
    system_parts: list[str] = []
    turns: list[tuple[str, str]] = []
    for m in messages:
        if not isinstance(m, dict):
            raise GatewayError(400, "each message must be an object")
        role, content = m.get("role"), m.get("content")
        if not isinstance(content, str):
            raise GatewayError(400, "message content must be a string")
        if role == "system":
            system_parts.append(content)
        elif role in ("user", "assistant"):
            turns.append((role, content))
        else:
            raise GatewayError(400, f"unsupported role {role!r}")
    if not turns or turns[-1][0] != "user":
        raise GatewayError(400, "the last message must be from the user")
    history: list[tuple[str, str]] = []
    pending: str | None = None
    for role, content in turns[:-1]:
        if role == "user":
            pending = content
        elif pending is not None:
            history.append((pending, content))
            pending = None
    return "\n\n".join(system_parts), history, turns[-1][1]


class Gateway:
    """Route one request through paul's :class:`ModelRouter`."""

    def __init__(self, router: Any, knowledge: Any = None, *,
                 knowledge_header: str = "", knowledge_budget_ms: float = 1500.0) -> None:
        self.router = router
        # paul's knowledge base (RAG, 2026-12-22): `jessica-chat` gets passages
        # (private ones only for local backends) and `/v1/rag/search` serves
        # any project. None = off.
        self.knowledge = knowledge
        self.knowledge_header = knowledge_header
        self.knowledge_budget_ms = knowledge_budget_ms
        # One routed call at a time: the local backends share one GPU, and the
        # router's caches aren't written for concurrent threads.
        self._lock = threading.Lock()

    def models(self) -> dict[str, Any]:
        return {
            "object": "list",
            "data": [{"id": name, "object": "model", "owned_by": "paul"} for name in MODELS],
        }

    def complete(self, body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Return (engine that answered, OpenAI-shaped response)."""
        model = body.get("model")
        task = MODELS.get(str(model))
        if task is None:
            raise GatewayError(404, f"unknown model {model!r}; use one of {sorted(MODELS)}")
        system, history, user = split_messages(body.get("messages"))
        kwargs: dict[str, Any] = {"history": history} if history else {}
        kctx = None
        if task == Task.OPEN_QA and self.knowledge is not None:
            try:
                kctx = self.knowledge.context_for(
                    user, header=self.knowledge_header, budget_ms=self.knowledge_budget_ms)
            except Exception as exc:  # noqa: BLE001 — answer without it
                log.warning("gateway: knowledge failed (%s)", exc)
            if kctx is not None and not kctx.hits:
                kctx = None
        local_only = bool(kctx is not None and kctx.local_only)
        is_cloud = getattr(self.router, "is_cloud", lambda _n: False)
        with self._lock:
            chain = (self.router.route(task, local_only=True) if local_only
                     else self.router.route(task))
            for engine, backend in chain:
                sys_for = system
                if kctx is not None:
                    sys_for = system + (kctx.cloud if is_cloud(engine) else kctx.local)
                try:
                    text = backend.chat(user, system=sys_for or None, **kwargs).strip()
                except (LlmError, OpenAiError) as exc:
                    log.warning("gateway: %s failed for %s (%s) — trying next",
                                engine, task.value, exc)
                    continue
                if text:
                    return engine, {
                        "id": f"chatcmpl-{int(time.time() * 1000)}",
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": str(model),
                        "choices": [{
                            "index": 0,
                            "message": {"role": "assistant", "content": text},
                            "finish_reason": "stop",
                        }],
                        "x_engine": engine,
                        **({"x_sources": kctx.sources} if kctx is not None else {}),
                    }
        raise GatewayError(503, f"no backend answered for {model}")


    def rag_search(self, body: dict[str, Any]) -> dict[str, Any]:
        """``POST /v1/rag/search`` — paul's knowledge base for any project.
        Private sources only when ``include_private: true`` is asked for."""
        if self.knowledge is None:
            raise GatewayError(404, "the knowledge base is off on this host")
        query = body.get("query")
        if not isinstance(query, str) or not query.strip():
            raise GatewayError(400, "query must be a non-empty string")
        top_k = body.get("top_k", 6)
        if not isinstance(top_k, int) or not 1 <= top_k <= 50:
            raise GatewayError(400, "top_k must be an integer 1-50")
        sources = body.get("sources")
        if sources is not None and not (isinstance(sources, list)
                                        and all(isinstance(x, str) for x in sources)):
            raise GatewayError(400, "sources must be a list of names")
        hits = self.knowledge.search(query, top_k=top_k, sources=sources or None,
                                     include_private=bool(body.get("include_private", False)))
        return {"object": "list", "data": [h.as_dict() for h in hits]}


def token_ok(header: str | None, token: str) -> bool:
    """Constant-time bearer check; an empty configured token never matches."""
    if not token or not header or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header[len("Bearer "):].encode(), token.encode())


def make_handler(gateway: Gateway, token: str) -> type[BaseHTTPRequestHandler]:
    """A request handler bound to ``gateway`` and the shared ``token``."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "blazend-llm-gateway"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # our own log line below carries what matters, no text

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _error(self, status: int, message: str) -> None:
            self._send(status, {"error": {"message": message, "code": status}})

        def _authorized(self) -> bool:
            if token_ok(self.headers.get("Authorization"), token):
                return True
            self._error(401, "missing or wrong bearer token")
            return False

        def do_GET(self) -> None:  # noqa: N802 — stdlib name
            if not self._authorized():
                return
            if self.path.rstrip("/") == "/v1/models":
                self._send(200, gateway.models())
            else:
                self._error(404, "not found")

        def do_POST(self) -> None:  # noqa: N802 — stdlib name
            if not self._authorized():
                return
            route = self.path.rstrip("/")
            if route not in ("/v1/chat/completions", "/v1/rag/search"):
                self._error(404, "not found")
                return
            started = time.monotonic()
            client = self.client_address[0]
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > MAX_BODY:
                    raise GatewayError(413 if length > MAX_BODY else 400, "bad body size")
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise GatewayError(400, "body is not JSON") from exc
                if not isinstance(body, dict):
                    raise GatewayError(400, "body must be an object")
                if route == "/v1/rag/search":
                    result = gateway.rag_search(body)
                    log.info("gateway %s rag → %d hit(s) in %.2f s", client,
                             len(result["data"]), time.monotonic() - started)
                    self._send(200, result)
                    return
                if body.get("stream"):
                    raise GatewayError(400, "streaming is not supported")
                engine, resp = gateway.complete(body)
            except GatewayError as exc:
                log.info("gateway %s %s → %d (%s)", client, "chat", exc.status, exc)
                self._error(exc.status, str(exc))
                return
            log.info("gateway %s %s → %s in %.1f s", client, resp["model"], engine,
                     time.monotonic() - started)
            self._send(200, resp)

    return Handler


__all__ = ["MODELS", "Gateway", "GatewayError", "make_handler", "split_messages", "token_ok"]
