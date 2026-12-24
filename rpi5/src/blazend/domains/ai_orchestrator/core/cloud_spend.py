"""The spend ledger for the cloud calls that don't go through the model router.

The router wires its own backends to ``llm.yaml budget`` (``llm_gate.routing``).
The news and web tools, the brain's direct fallbacks and the inference server
build their clients themselves, so they take the same ledger from here. No
``budget`` block = no metering, as in the router (the Pi).

* OpenAI: tokens only, as the router's ``gpt-5.5`` (llm-gate has no OpenAI prices).
* Gemini: in dollars. llm-gate lists no Gemini price either, and counts such a
  model at the dearest list price until ``budget.prices`` names it.

Both are refused once the daytime allowance is used up.
"""

from __future__ import annotations

import logging
from typing import Any

from llm_gate.llm.openai import OpenAiClient
from llm_gate.routing.cloud_budget import DAY, CloudBudget

log = logging.getLogger("blazend.domains.ai_orchestrator.cloud_spend")


def site_ledger() -> CloudBudget | None:
    """The ledger of ``llm.yaml budget``; ``None`` when the site has none."""
    from blazend.config import load

    cfg = load("llm")
    return CloudBudget.from_config(cfg) if cfg.get("budget") else None


class MeteredOpenAi(OpenAiClient):
    """An OpenAI client that books its calls and is unavailable (so every call is
    refused) when the allowance is used up."""

    def __init__(self, *, ledger: CloudBudget | None, **kw: Any) -> None:
        super().__init__(on_usage=ledger.record_openai if ledger is not None else None, **kw)
        self._ledger = ledger

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        if self._ledger is None:
            return True
        try:
            room = self._ledger.allows(DAY)
        except (OSError, ValueError):  # what can't be counted isn't spent
            room = False
        if not room:
            log.warning("OpenAI skipped: the cloud budget is used up")
        return room


def openai_client() -> OpenAiClient:
    """The OpenAI client for calls outside the router."""
    try:
        return MeteredOpenAi(ledger=site_ledger())
    except Exception as exc:  # noqa: BLE001 — a broken budget must not stop the voice path
        log.warning("OpenAI off: the spend ledger is unusable (%s)", exc)
        return OpenAiClient(api_key="")


__all__ = ["MeteredOpenAi", "openai_client", "site_ledger"]
