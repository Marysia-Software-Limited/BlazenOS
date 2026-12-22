"""Claude backend — the top of paul's conversation chain (owner opt-in, 2026-12-21).

Order for open conversation on paul: ``claude`` → ``gpt-5.5`` → Bocian-S. Voice
commands and the nightly learning never come here (they stay on-device); see
docs/product/08-PRIVACY-AND-CLOUD.md.

Uses the official ``anthropic`` SDK (the ``cloud`` extra — installed only on the
gateway host, never baked into the Pi image) and is lazy-imported, so the test
venv and the Pi never need it. Same ``Llm`` surface as the other backends
(``available`` / ``chat`` / ``chat_stream``); any failure — missing SDK, API error,
a refusal the server-side fallback couldn't answer — raises :class:`LlmError` so
the router moves on to the next backend.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from typing import Any

from blazend.domains.local_ai.adapters.rpi5.localllm import LlmError

DEFAULT_MODEL = "claude-opus-5-5"
# Voice turn: a spoken answer, not an essay — low effort keeps the latency down.
DEFAULT_EFFORT = "low"
# A classifier refusal is retried server-side on the model Anthropic recommends.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicError(LlmError):
    """A Claude call failed; the router tries the next backend."""


class AnthropicLlm:
    """Thin chat wrapper over the Messages API."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        model: str | None = None,
        effort: str | None = None,
        max_tokens: int = 512,
        timeout: float = 60.0,
        client: Any = None,
        budget: Any = None,
        purpose: str = "day",
    ) -> None:
        self.api_key = (
            api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY", "")
        )
        self.model = model or os.environ.get("BLAZEN_CLAUDE_MODEL") or DEFAULT_MODEL
        self.effort = effort or os.environ.get("BLAZEN_CLAUDE_EFFORT") or DEFAULT_EFFORT
        self.max_tokens = max_tokens
        self.timeout = timeout
        self._client = client  # injected in tests; built lazily otherwise
        # Owner's Claude budget (cloud_budget.CloudBudget, 2026-12-22): skipped
        # when the allowance is used up; every answered call is recorded.
        self.budget = budget
        self.purpose = purpose

    @property
    def available(self) -> bool:
        """True when a call can be made (key present, budget left). No network probe."""
        if not (bool(self.api_key) or self._client is not None):
            return False
        return self.budget is None or bool(self.budget.allows(self.purpose))

    def _sdk(self) -> Any:
        if self._client is None:
            try:
                import anthropic  # noqa: PLC0415 — optional `cloud` extra
            except ImportError as exc:
                raise AnthropicError("anthropic SDK not installed (cloud extra)") from exc
            self._client = anthropic.Anthropic(api_key=self.api_key, timeout=self.timeout)
        return self._client

    @staticmethod
    def _messages(
        user: str, history: Sequence[tuple[str, str]] | None
    ) -> list[dict[str, str]]:
        msgs: list[dict[str, str]] = []
        for prev_user, prev_assistant in history or ():
            msgs.append({"role": "user", "content": prev_user})
            msgs.append({"role": "assistant", "content": prev_assistant})
        msgs.append({"role": "user", "content": user})
        return msgs

    def _kwargs(
        self, user: str, system: str | None, history: Sequence[tuple[str, str]] | None
    ) -> dict[str, Any]:
        if not self.available:
            raise AnthropicError("ANTHROPIC_API_KEY is not set or the Claude budget is used up")
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": self._messages(user, history),
            "output_config": {"effort": self.effort},
            "fallbacks": "default",
            "betas": [_FALLBACK_BETA],
        }
        if system:
            kwargs["system"] = system
        return kwargs

    def _record(self, resp: Any) -> None:
        if self.budget is not None and getattr(resp, "usage", None) is not None:
            try:
                self.budget.record(self.purpose, str(getattr(resp, "model", "") or self.model),
                                   resp.usage, who="ide" if self.purpose == "ide" else "chat")
            except OSError:
                pass  # a ledger write failure must not cost the answer

    def chat(
        self,
        user: str,
        *,
        system: str | None = None,
        history: Sequence[tuple[str, str]] | None = None,
    ) -> str:
        kwargs = self._kwargs(user, system, history)
        try:
            resp = self._sdk().beta.messages.create(**kwargs)
        except AnthropicError:
            raise
        except Exception as exc:  # noqa: BLE001 — any SDK/API error → next backend
            raise AnthropicError(f"claude call failed: {type(exc).__name__}: {exc}") from exc
        self._record(resp)
        if getattr(resp, "stop_reason", None) == "refusal":
            raise AnthropicError("claude declined the request")
        text = "".join(
            getattr(block, "text", "")
            for block in getattr(resp, "content", []) or []
            if getattr(block, "type", "") == "text"
        ).strip()
        if not text:
            raise AnthropicError("claude returned no text")
        return text

    def chat_stream(
        self,
        user: str,
        *,
        system: str | None = None,
        history: Sequence[tuple[str, str]] | None = None,
    ) -> Iterator[str]:
        """One chunk: a spoken reply is short, and the engine's sentence slicer
        still splits it for TTS."""
        yield self.chat(user, system=system, history=history)

    def stream_text(
        self,
        user: str,
        *,
        system: str | None = None,
        history: Sequence[tuple[str, str]] | None = None,
    ) -> Iterator[str]:
        """Token-streamed answer for the IDE (long code replies start at once).
        Fails with :class:`AnthropicError` before the first piece, so the caller
        can still move on to the next backend; the spend is recorded at the end."""
        kwargs = self._kwargs(user, system, history)
        try:
            with self._sdk().beta.messages.stream(**kwargs) as stream:
                yield from stream.text_stream
                final = stream.get_final_message()
        except AnthropicError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AnthropicError(f"claude stream failed: {type(exc).__name__}: {exc}") from exc
        self._record(final)
        if getattr(final, "stop_reason", None) == "refusal":
            raise AnthropicError("claude declined the request")


__all__ = ["AnthropicError", "AnthropicLlm"]
