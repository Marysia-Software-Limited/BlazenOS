"""Gemini adapter — the assistant's window to up-to-date info (news, sites).

Real calls go to the Generative Language API and activate the moment
``GEMINI_API_KEY`` is set in the environment (or `.env`). No SDK dependency —
just ``urllib`` — and the HTTP ``transport`` is injectable so tests run fully
offline and deterministically.

Two modes:
  * :meth:`chat` — freeform conversation (used for Polish dialogue when no
    local LLM is loaded).
  * :meth:`grounded` — query with Google Search grounding, for "what's in the
    news" / "open this site and summarise".

Where the site has a ``llm.yaml budget``, every call reserves room in the spend
ledger first and books what the answer reports (``usageMetadata``); no room, no
call (:class:`GeminiBudgetError`).
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from llm_gate.routing.cloud_budget import DAY, CloudBudget

from blazend.domains.ai_orchestrator.core.cloud_spend import site_ledger

log = logging.getLogger("blazend.domains.ai_orchestrator.gemini")

DEFAULT_MODEL = "gemini-2.0-flash"
_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"

# Output set aside for one call: a generous spoken answer, thinking included.
_RESERVE_OUTPUT_TOKENS = 2048

# A transport takes (url, json_body) and returns the parsed JSON response.
Transport = Callable[[str, dict[str, Any]], dict[str, Any]]


class GeminiError(RuntimeError):
    """Raised when a live Gemini call fails."""


class GeminiBudgetError(GeminiError):
    """The call was not made: the cloud budget has no room for it."""


def _http_transport(url: str, body: dict[str, Any]) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 (fixed host)
            result: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            return result
    except urllib.error.HTTPError as e:  # pragma: no cover - network path
        raise GeminiError(f"Gemini HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}") from e
    except urllib.error.URLError as e:  # pragma: no cover - network path
        raise GeminiError(f"Gemini unreachable: {e.reason}") from e


class GeminiClient:
    """Thin client over the Gemini generateContent endpoint."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        model: str | None = None,
        transport: Transport | None = None,
        ledger: CloudBudget | None = None,
    ):
        self.api_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
        self.model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL
        self._transport = transport or _http_transport
        self._ledger = ledger
        if ledger is None:
            try:
                self._ledger = site_ledger()
            except Exception as exc:  # noqa: BLE001 — a broken budget must not stop the voice path
                log.warning("Gemini off: the spend ledger is unusable (%s)", exc)
                self.api_key = ""

    @property
    def available(self) -> bool:
        """True when a Gemini call can actually be made (key present)."""
        return bool(self.api_key)

    def _generate(
        self,
        contents: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        system: str | None = None,
    ) -> str:
        if not self.available:
            raise GeminiError("GEMINI_API_KEY is not set")
        body: dict[str, Any] = {"contents": contents}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            body["tools"] = tools
        url = _ENDPOINT.format(model=self.model, key=self.api_key)
        return _extract_text(self._metered(url, body))

    def _metered(self, url: str, body: dict[str, Any]) -> dict[str, Any]:
        """One call, reserved before and booked after."""
        ledger = self._ledger
        if ledger is None:
            return self._transport(url, body)
        chars = len(json.dumps(body, ensure_ascii=False))
        try:
            hold = ledger.reserve(DAY, ledger.estimate(self.model, chars, _RESERVE_OUTPUT_TOKENS),
                                  book=self.model)
        except ValueError:  # an unreadable ledger: what can't be counted isn't spent
            hold = None
        if hold is None:
            raise GeminiBudgetError("the cloud budget is used up")
        try:
            resp = self._transport(url, body)
        except GeminiError:  # an HTTP error or no connection: nothing billed
            ledger.release(hold)
            raise
        except BaseException:  # sent, but no answer came: it may be billed
            ledger.charge(hold)
            raise
        usage = _usage(resp)
        if usage is None:
            ledger.charge(hold)
            return resp
        try:
            ledger.record(DAY, self.model, usage, who="gemini")
        except OSError:
            return resp  # not written down: the reservation is booked when it expires
        ledger.release(hold)
        return resp

    def chat(
        self,
        user: str,
        *,
        system: str | None = None,
        history: Sequence[tuple[str, str]] | None = None,
    ) -> str:
        """Freeform reply to ``user`` (Gemini replies in the user's language)."""
        # Conversation mode (2026-08-30): ``history`` is (user, assistant) turns,
        # oldest first, placed before the current message (Gemini's assistant role
        # is "model"). Falsy history → exactly the same contents as before.
        contents: list[dict[str, Any]] = []
        for prev_user, prev_assistant in history or ():
            contents.append({"role": "user", "parts": [{"text": prev_user}]})
            contents.append({"role": "model", "parts": [{"text": prev_assistant}]})
        contents.append({"role": "user", "parts": [{"text": user}]})
        return self._generate(contents, system=system)

    def grounded(self, query: str, *, system: str | None = None) -> str:
        """Answer ``query`` with Google Search grounding (fresh info)."""
        return self._generate(
            [{"role": "user", "parts": [{"text": query}]}],
            tools=[{"google_search": {}}],
            system=system,
        )


def _usage(resp: dict[str, Any]) -> dict[str, int] | None:
    """``usageMetadata`` under the ledger's names; ``None`` when not reported."""
    u = resp.get("usageMetadata") if isinstance(resp, dict) else None
    if not isinstance(u, dict) or not u:
        return None

    def n(*keys: str) -> int:
        return sum(int(u.get(k) or 0) for k in keys)

    return {"input_tokens": n("promptTokenCount", "toolUsePromptTokenCount"),
            "output_tokens": n("candidatesTokenCount", "thoughtsTokenCount")}


def _extract_text(resp: dict[str, Any]) -> str:
    try:
        parts = resp["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts).strip()
    except (KeyError, IndexError, TypeError) as e:
        raise GeminiError(f"unexpected Gemini response shape: {resp!r}"[:300]) from e
    if not text:
        raise GeminiError("Gemini returned an empty response")
    return text
