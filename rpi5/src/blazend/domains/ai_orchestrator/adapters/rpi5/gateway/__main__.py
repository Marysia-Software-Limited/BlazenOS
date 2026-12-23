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
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler

from blazend.config import load
from blazend.domains.ai_orchestrator.adapters.rpi5.gateway.server import (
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
                      knowledge_header=msg("prompts.knowledge_context.header", "pl"))
    allow = [str(a) for a in (cfg.get("allow_from") or [])] or None

    def bind(p: int, handler: type[BaseHTTPRequestHandler]) -> list[GatewayServer]:
        out = []
        for addr in listen:
            try:
                out.append(GatewayServer((addr, p), handler, allow_from=allow))
            except OSError as exc:  # e.g. the Thunderbolt address while unplugged
                log.warning("gateway: can't listen on %s:%d (%s) — skipped", addr, p, exc)
        return out

    servers = bind(port, make_handler(gateway, token))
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


if __name__ == "__main__":
    sys.exit(main())
