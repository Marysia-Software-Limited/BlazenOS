"""The seam between Jessica's voice and llm-gate's owner questions.

llm-gate decides what is asked, what an answer means and which model may read
it; Jessica only speaks and listens. :class:`OwnerDialog` is everything the
voice side needs from it. :class:`LlmGateDialog` maps it onto
``llm_gate.owner.notify``: a function the installed package has is used as it
is; ``interpret_answer`` / ``release`` / ``spoken`` missing from an older
package fall back to the closed questions it does have (``classify_answer`` +
``answer``). See docs/23-OWNER-NOTICES.md §3.1.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from llm_gate.owner import notify as owner_notify

from blazend.i18n import msg

#: What ``interpret_answer`` may say about an utterance.
STATUSES = frozenset({"ok", "retry", "later", "cancel", "no_answer", "not_answer"})


@dataclass(frozen=True)
class Verdict:
    """The gate's reading of one utterance. ``status`` is one of
    :data:`STATUSES`, or ``error`` when the gate failed or timed out."""

    status: str
    say: str | None = None
    lang: str = ""
    done: bool = True
    item: str = ""  # what ``spoken`` is to be told once ``say`` was said
    confirm: bool = False  # ``say`` says a value back and asks whether it is right


@dataclass(frozen=True)
class Say:
    """A sentence the gate wants spoken."""

    text: str
    lang: str = ""


class OwnerDialog(Protocol):
    """What the voice side asks of the gate. Every call may block."""

    def pending_question(self) -> dict[str, Any] | None:
        """The oldest open question, or None."""

    def interpret_answer(
        self, transcript: str, ref: str, *, timeout_s: float | None = None
    ) -> Verdict:
        """Read (and store) what the owner said. ``ref`` is a question id or a
        session id. Silence is not an answer: that is ``release``."""

    def release(self, ref: str, reason: str) -> Say | None:
        """The conversation is over on the voice side (``stop`` | ``silence`` |
        ``error``). Returns what is to be said next, if anything."""

    def spoken(self, item_id: str) -> None:
        """A spool item (its id or file name), or a sentence that asks again (the
        question's id), has been said. The gate takes no answer before that."""


def _say(raw: Any) -> Say | None:
    """``release`` returns ``{"say": str | None, "lang": str}``; a bare sentence
    is understood too."""
    if isinstance(raw, dict):
        text = str(raw.get("say") or "").strip()
        return Say(text, str(raw.get("lang") or "")) if text else None
    text = str(raw or "").strip()
    return Say(text) if text else None


class LlmGateDialog:
    """:class:`OwnerDialog` over the installed ``llm_gate.owner.notify``."""

    def __init__(self, lang: Callable[[], str]) -> None:
        self._lang = lang  # the language of the built-in phrases

    def pending_question(self) -> dict[str, Any] | None:
        return owner_notify.pending_question()

    def interpret_answer(
        self, transcript: str, ref: str, *, timeout_s: float | None = None
    ) -> Verdict:
        native = getattr(owner_notify, "interpret_answer", None)
        if native is None:
            return self._closed_answer(transcript, ref)
        raw = dict(native(transcript, ref, timeout_s=timeout_s))
        status = str(raw.get("status"))
        return Verdict(
            status if status in STATUSES else "error",
            str(raw["say"]) if raw.get("say") else None,
            str(raw.get("lang") or ""),
            bool(raw.get("done", True)),
            str(raw.get("item") or ""),
            raw.get("confirm") is True,
        )

    def _closed_answer(self, transcript: str, ref: str) -> Verdict:
        """Yes / no / option / later, with the functions of today's package."""
        lang = self._lang()
        q = owner_notify.get_question(ref)
        if q is None or q.get("status") != "open":
            return Verdict("cancel")  # answered at the computer, or expired
        choice = owner_notify.classify_answer(transcript, q)
        if choice is None:
            return Verdict("not_answer")
        if choice == owner_notify.LATER:
            return Verdict("later", msg("proxy.answer_later", lang), lang)
        res = owner_notify.answer(ref, choice, via="voice")
        if res["ok"]:
            value = str(res["question"]["answer"])
            said = msg(f"proxy.answer_{value}", lang) if value in ("yes", "no") else value
            return Verdict("ok", msg("proxy.answer_saved", lang, answer=said), lang)
        if res["reason"] == "cli_only":
            return Verdict("cancel", msg("proxy.answer_cli_only", lang), lang)
        return Verdict("cancel")

    def release(self, ref: str, reason: str) -> Say | None:
        native = getattr(owner_notify, "release", None)
        return _say(native(ref, reason)) if native is not None else None

    def spoken(self, item_id: str) -> None:
        native = getattr(owner_notify, "spoken", None)
        if native is not None:
            native(item_id)


# -- the owner's own words, which work whatever the gate thinks -------------
# Only as the WHOLE utterance: "nie przestań wysyłać" is an answer. Narrower
# than the stop sentinel's list ("wyłącz", "koniec" can be answers). "top" is
# how whisper hears a clipped "stop".
_STOP_WORDS = frozenset({
    "stop", "top", "przestan", "anuluj", "dosc", "wystarczy", "cicho", "cisza",
    "zamknij sie", "cancel", "enough", "quiet", "be quiet", "shut up", "stop talking",
})
_LATER_WORDS = frozenset({
    "pozniej", "potem", "nie teraz", "later", "not now", "ask me later",
})


def _bare(transcript: str) -> str:
    """Without the wake word, punctuation, case and diacritics."""
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.wake import strip_wake

    folded = "".join(
        c for c in unicodedata.normalize("NFKD", strip_wake(transcript).lower())
        if not unicodedata.combining(c)).replace("ł", "l")
    return " ".join(re.sub(r"[^\w\s]", " ", folded).split())


def is_stop(transcript: str) -> bool:
    """The owner ends the conversation: "stop", "przestań", "anuluj"…"""
    return _bare(transcript) in _STOP_WORDS


def is_later(transcript: str) -> bool:
    """The owner puts the question off: "później", "not now"…"""
    return _bare(transcript) in _LATER_WORDS
