"""Run paul's LLM gateway: ``python -m blazend.domains.ai_orchestrator.adapters.rpi5.gateway``.

Listens on every address in llm.yaml ``gateway.listen`` (127.0.0.1 plus paul's
Tailscale address on paul) at ``gateway.port``. Refuses to start without
``BLAZEN_GATEWAY_TOKEN`` — it spends the owner's API money.

With ``gateway.ollama.enabled`` it also speaks the Ollama protocol on
``gateway.ollama.port`` (IDE clients that send no key); private sources are
served there only to ``gateway.ollama.private_from`` (loopback by default).
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from http.server import ThreadingHTTPServer

from blazend.config import load
from blazend.domains.ai_orchestrator.adapters.rpi5.gateway.server import (
    Gateway,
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
    servers = [ThreadingHTTPServer((addr, port), make_handler(gateway, token))
               for addr in listen]
    oll = cfg.get("ollama", {}) or {}
    if bool(oll.get("enabled", False)):
        oport = int(oll.get("port", 11500))
        ohandler = make_ollama_handler(gateway, private_from=[
            str(a) for a in (oll.get("private_from") or ["127.0.0.1", "::1"])])
        servers += [ThreadingHTTPServer((addr, oport), ohandler) for addr in listen]
        log.info("Ollama protocol on %s port %d (no token)", ", ".join(listen), oport)
    for srv in servers:
        srv.daemon_threads = True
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
