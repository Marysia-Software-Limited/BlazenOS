"""Run paul's LLM gateway: ``python -m blazend.domains.ai_orchestrator.adapters.rpi5.gateway``.

Listens on every address in llm.yaml ``gateway.listen`` at ``gateway.port``
(an address that can't be bound — the Thunderbolt link with the cable out — is
skipped with a warning). ``gateway.allow_from`` (addresses/networks) says who may
connect at all; unset = anyone who reaches a listen address. Refuses to start
without ``BLAZEN_GATEWAY_TOKEN`` — it spends the owner's API money.

With ``gateway.ollama.enabled`` it also speaks the Ollama protocol on
``gateway.ollama.port`` (IDE clients that send no key); private sources are
served there only to ``gateway.ollama.private_from`` (addresses/networks,
loopback by default).

``gateway.code_models`` (2026-12-23) serves coding models that are forwarded
untouched (tools, streaming) to mesh upstreams — see ``passthrough.py``.
``gateway.anthropic`` maps Claude model names onto them for Anthropic-protocol
clients (``POST /v1/messages``) — see ``anthropic.py``.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler
from typing import Any

from blazend.config import load
from blazend.domains.ai_orchestrator.adapters.rpi5.gateway import anthropic
from blazend.domains.ai_orchestrator.adapters.rpi5.gateway.passthrough import (
    Passthrough,
    Timeouts,
    code_models_from_config,
    knowledge_context,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.gateway.server import (
    CODE_HEADER,
    CODE_MAX_CHARS,
    CODE_TOP_K,
    MODELS,
    Gateway,
    GatewayServer,
    make_handler,
    make_ollama_handler,
)
from blazend.domains.ai_orchestrator.core.model_router import ModelRouter
from blazend.i18n import msg

log = logging.getLogger("blazend.gateway")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.environ.get("BLAZEN_GATEWAY_TOKEN", "").strip()
    if not token:
        log.error("BLAZEN_GATEWAY_TOKEN is not set — refusing to start (fail closed)")
        return 2
    cfg = load("llm").get("gateway", {}) or {}
    listen = [str(a) for a in (cfg.get("listen") or ["127.0.0.1"])]
    port = int(cfg.get("port", 18100))
    knowledge = None
    try:
        if bool(load("rag").get("enabled", False)):
            from blazend.domains.knowledge.adapters.rpi5.knowledge import Knowledge  # noqa: PLC0415

            knowledge = Knowledge()
            log.info("knowledge base: %s", knowledge.root)
    except Exception as exc:  # noqa: BLE001 — the gateway runs without it
        log.warning("knowledge base unavailable: %s", exc)
    gateway = Gateway(ModelRouter(), knowledge,
                      knowledge_header=msg("prompts.knowledge_context.header", "pl"),
                      code=_code_models(cfg, knowledge))
    allow = [str(a) for a in (cfg.get("allow_from") or [])] or None

    def bind(p: int, handler: type[BaseHTTPRequestHandler]) -> list[GatewayServer]:
        out = []
        for addr in listen:
            try:
                out.append(GatewayServer((addr, p), handler, allow_from=allow))
            except OSError as exc:  # e.g. the Thunderbolt address while unplugged
                log.warning("gateway: can't listen on %s:%d (%s) — skipped", addr, p, exc)
        return out

    private_from = [str(a) for a in (cfg.get("private_from") or ["127.0.0.1", "::1"])]
    a_cfg = anthropic.AnthropicConfig.from_config(
        cfg.get("anthropic"), lambda n: bool(gateway.code and gateway.code.resolve(n)))
    if a_cfg.models:
        log.info("Anthropic Messages door: %s",
                 ", ".join(f"{p} → {t}" for p, t in a_cfg.models))
    servers = bind(port, make_handler(gateway, token, private_from=private_from,
                                      anthropic_cfg=a_cfg))
    if not servers:
        log.error("gateway: no listen address could be bound")
        return 1
    oll = cfg.get("ollama", {}) or {}
    if bool(oll.get("enabled", False)):
        oport = int(oll.get("port", 11500))
        ohandler = make_ollama_handler(gateway, private_from=[
            str(a) for a in (oll.get("private_from") or ["127.0.0.1", "::1"])])
        servers += bind(oport, ohandler)
        log.info("Ollama protocol on %s port %d (no token)", ", ".join(listen), oport)
    if allow:
        log.info("gateway: callers allowed from %s", ", ".join(allow))
    for srv in servers[1:]:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("LLM gateway on %s port %d", ", ".join(listen), port)
    try:
        servers[0].serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def _code_models(cfg: dict[str, Any], knowledge: Any) -> Passthrough | None:
    """``gateway.code_models`` → the pass-through, or None (the appliance default)."""
    spec = cfg.get("code_models") or {}
    if not spec:
        return None
    try:
        from mesh_registry import Mesh  # noqa: PLC0415

        mesh: Any = Mesh.load()
    except Exception as exc:  # noqa: BLE001 — no mesh, no upstreams
        log.warning("gateway: mesh registry unavailable (%s) — no code models", exc)
        return None
    models = code_models_from_config(spec, mesh, reserved=list(MODELS))
    if not models:
        return None
    context = None if knowledge is None else knowledge_context(
        knowledge, header=CODE_HEADER, budget_ms=1500.0, top_k=CODE_TOP_K,
        max_chars=CODE_MAX_CHARS)
    for m in models.values():
        log.info("code model %s → %s (rag %s)", m.name,
                 " → ".join(f"{u.name} [{', '.join(u.urls)}]" for u in m.upstreams), m.rag)
    return Passthrough(models, timeouts=Timeouts.from_config(cfg.get("passthrough")),
                       context=context)


if __name__ == "__main__":
    sys.exit(main())
