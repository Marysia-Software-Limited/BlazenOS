"""paul's LLM gateway (2026-12-21): one OpenAI-compatible endpoint that every
Jessica client (jessica-ts over Tailscale, later the mobile apps) uses as its
higher brain. ``jessica-command`` → the COMMAND chain (Bocian, on-device);
``jessica-chat`` → the OPEN_QA chain (Claude → ChatGPT → Bocian, owner opt-in).

``python -m blazend.domains.ai_orchestrator.adapters.rpi5.gateway`` — run by
``blazend-llm-gateway.service``. See docs/07-CONFIGURATION.md (llm.yaml
``gateway:``) and docs/product/08-PRIVACY-AND-CLOUD.md.
"""
