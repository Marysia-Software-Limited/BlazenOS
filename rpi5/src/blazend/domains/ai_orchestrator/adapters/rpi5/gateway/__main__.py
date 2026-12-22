"""Run paul's LLM gateway: ``python -m blazend.domains.ai_orchestrator.adapters.rpi5.gateway``.

Listens on every address in llm.yaml ``gateway.listen`` (127.0.0.1 plus paul's
Tailscale address on paul) at ``gateway.port``. Refuses to start without
``BLAZEN_GATEWAY_TOKEN`` — it spends the owner's API money.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from http.server import ThreadingHTTPServer

from blazend.config import load
from blazend.domains.ai_orchestrator.adapters.rpi5.gateway.server import Gateway, make_handler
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
    handler = make_handler(
        Gateway(ModelRouter(), knowledge,
                knowledge_header=msg("prompts.knowledge_context.header", "pl")), token)
    servers = [ThreadingHTTPServer((addr, port), handler) for addr in listen]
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
