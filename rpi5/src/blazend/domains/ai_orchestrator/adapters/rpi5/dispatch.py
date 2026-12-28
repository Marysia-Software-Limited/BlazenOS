"""Intent dispatch — acting on `nlu.intent` (M5 system commands).

The fast-path router (`blazend-nlu`, Rust) only puts the intent *name* +
params on the wire; the **action** (mutate / tool / confirm level) is looked
up here from `configs/intents/system.yaml` + `configs/voice-policy.yaml`.
This module applies voice-mutable settings, enforces the confirmation grammar
(never / single / loud / double_loud), runs simple tools (clock), and emits
signals for lifecycle actions (stop talking, sleep, reboot…).

Pure + synchronous so the confirmation state machine is easy to test; the
orchestrator wires it onto the `nlu.intent` stream.
"""

from __future__ import annotations

import fnmatch
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant import telegram_reply
from blazend.i18n import msg
from blazend.ipc import runtime_dir

if TYPE_CHECKING:
    from blazend.domains.ai_orchestrator.adapters.rpi5.tools import Tools

# Tool-backed command intents (Phase 4d): routed here to the shared Tools in the
# current pipeline; the Rust mind takes this over at the cutover. The tool names
# mirror jessica_core::dispatch + configs/intents/system.yaml.
_TOOL_INTENTS: frozenset[str] = frozenset({
    "weather.query", "rain.forecast", "news.brief", "news.sport", "help.commands",
    "web.lookup", "radio.play", "radio.stop",
    "music.play", "music.next", "music.prev", "audiobook.play", "audiobooks.list",
    "library.search",
    "context.recall", "context.recall_reminders", "context.remember", "context.set_name",
    "context.add_reminder", "context.delete_reminder",
    "context.search_memory", "context.play_memos", "context.play_found",
    "context.memory_stats", "context.delete_last",
})

# Sensible defaults for delta-based mutations when nothing is stored yet.
# audio.volume follows BLAZEN_VOLUME_PCT so the first "głośniej" steps from
# the level the orchestrator actually applied at startup (paul: 80 on the
# softvol; the appliance default stays 30 — less speaker→mic echo).
_DEFAULTS: dict[str, Any] = {
    "audio.volume": int(os.environ.get("BLAZEN_VOLUME_PCT", "30")),
}
# The floor a USER volume command may reach (request 2026-08-29: "nigdy nie
# ściszaj bardziej niż do 10%") — below that the media is effectively gone and
# only max-volume rescues it. Internal ducking bypasses dispatch, so it may
# still dip lower (it restores itself).
_VOLUME_FLOOR = 10
_CONFIRMS_NEEDED = {"never": 0, "single": 1, "loud": 1, "double_loud": 2}
# How many contact names the "I do not know that contact" answer lists.
_CONTACTS_LISTED_MAX = 5

# Spoken language tokens (PL + EN trigger captures) → ISO code. Only pl/en are
# supported (Polish-first, English co-equal — docs/13-LANGUAGES.md); the extra
# tokens resolve so we can answer "I only speak Polish and English".
_LANG_TOKENS: dict[str, str] = {
    "polish": "pl", "polski": "pl", "polsku": "pl",
    "english": "en", "angielski": "en", "angielsku": "en",
    "german": "de", "niemiecki": "de", "niemiecku": "de",
    "french": "fr", "francuski": "fr", "francusku": "fr",
    "spanish": "es", "hiszpański": "es", "hiszpańsku": "es",
    "hiszpanski": "es", "hiszpansku": "es",
}


class SettingsStore:
    """Voice-mutated settings, persisted to JSON (overlay over config defaults)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._d: dict[str, Any] = json.loads(self.path.read_text()) if self.path.exists() else {}

    def get(self, key: str, default: Any = None) -> Any:
        return self._d.get(key, _DEFAULTS.get(key, default))

    def set(self, key: str, value: Any) -> None:
        self._d[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._d, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)


@dataclass
class DispatchResult:
    """Outcome of acting on one intent."""

    speak: str = ""
    language: str = "pl"
    action: str = "noop"  # applied | pending | confirmed | cancelled | denied | tool | signal | noop
    signal: str | None = None  # tts_interrupt | sleep | resume | reboot | shutdown
    data: dict[str, Any] = field(default_factory=dict)


class IntentDispatcher:
    """Acts on fast-path intents, holding the pending-confirmation state."""

    def __init__(
        self, intents_cfg: dict[str, Any], policy_cfg: dict[str, Any],
        settings: SettingsStore,
        enabled_langs: tuple[str, ...] | None = None,
    ):
        self._intents = {i["name"]: i for i in intents_cfg.get("intents", [])}
        self._allow = policy_cfg.get("allow_voice_mutation", {})
        self._deny = policy_cfg.get("deny_voice_mutation", [])
        self._settings = settings
        self._pending: dict[str, Any] | None = None
        # A change that waits for "potwierdzam" is forgotten after this long: a
        # "potwierdzam" hours later must not restart the machine.
        self._confirm_timeout_s = float(policy_cfg.get("confirm_timeout_s", 60))
        self._clock = time.monotonic
        # The dictated reply reads/writes the bridge's runtime directory and
        # waits for its done file; callables/hooks so tests point them at
        # tmp_path and a recording fake instead of the live node.
        self._runtime_dir: Callable[[], Path] = runtime_dir
        self._wait_outcome: Callable[..., str] = telegram_reply.wait_outcome
        self._wait_read: Callable[..., tuple[str, int]] = telegram_reply.wait_read
        allowed = self._allow.get("languages.pinned", {}).get("allowed_values", ["pl", "en"])
        self._supported = tuple(c for c in allowed if c)
        # Runtime language envelope (system.yaml languages.enabled — PL-only
        # since docs/13): the ONLY languages a reply may be spoken in. Live
        # 2026-09-07 22:39: overheard room talk ("…nie za bardzo mów po
        # angielsku…") matched switch_language and pinned EN for four days —
        # the EN Piper voice then spelled out Polish news. A pin outside the
        # envelope is now inert and the switch refuses it outright.
        if enabled_langs is None:
            try:
                from blazend.config import load as _load_cfg

                enabled = _load_cfg("system").get(
                    "languages.enabled", ["pl"]) or ["pl"]
            except Exception:  # noqa: BLE001
                enabled = ["pl"]
            enabled_langs = tuple(str(c) for c in enabled)
        self._enabled_langs = enabled_langs
        self._tool_kit: Tools | None = None

    def _tools(self) -> Tools:
        """Lazily build the shared tool kit (clients read their configs)."""
        if self._tool_kit is None:
            from blazend.domains.ai_orchestrator.adapters.rpi5.tools import Tools

            self._tool_kit = Tools()
        return self._tool_kit

    def volume(self) -> int:
        """The user's output volume (0-100 %): the last spoken choice, else the default."""
        try:
            return max(0, min(100, int(self._settings.get("audio.volume"))))
        except (TypeError, ValueError):
            return int(_DEFAULTS["audio.volume"])

    def pinned_language(self) -> str | None:
        """Currently pinned reply language (None = auto-detect)."""
        pinned = self._settings.get("languages.pinned")
        return None if pinned is None else str(pinned)

    @property
    def awaits_confirmation(self) -> bool:
        """A change waits for its spoken "potwierdzam"."""
        return self._live_pending() is not None

    def _live_pending(self) -> dict[str, Any] | None:
        """The waiting change, unless it has waited too long."""
        if self._pending and self._clock() - self._pending["at"] > self._confirm_timeout_s:
            self._pending = None
        return self._pending

    def _effective_lang(self, detected: str) -> str:
        """Pinned language wins over the per-utterance detected one — but the
        result is CLAMPED to `languages.enabled`: on the Polish-only runtime
        every reply is spoken Polish, whatever a stale pin or a detector says."""
        lang = self.pinned_language() or detected
        if lang not in self._enabled_langs:
            return self._enabled_langs[0]
        return lang

    def dispatch(self, name: str, params: dict[str, Any], language: str = "pl") -> DispatchResult:
        spec = self._intents.get(name)
        if spec is None:
            return DispatchResult(language=self._effective_lang(language), action="noop")
        # The reply language follows a pin if one is set; switch_language is the
        # one intent that drives its own (target) language instead.
        lang = self._effective_lang(language)
        action = spec.get("action")
        if action == "mutate":
            return self._mutate(spec["mutate"], params, lang)
        if action == "confirm_loud":
            return self._confirm(lang)
        if action == "cancel_pending":
            return self._cancel(lang)
        if action == "switch_language":
            return self._switch_language(params, lang)
        if action == "unpin_language":
            return self._unpin_language(lang)
        if action == "tool_call":
            return self._tool(spec.get("tool", ""), params, lang)
        if action in ("tts_interrupt", "orchestrator_sleep", "orchestrator_resume"):
            sig = {"tts_interrupt": "tts_interrupt", "orchestrator_sleep": "sleep",
                   "orchestrator_resume": "resume"}[action]
            return DispatchResult(language=lang, action="signal", signal=sig)
        if action == "say":
            # Canned, bilingual spoken response carried by the intent spec
            # (e.g. the capabilities/help intent). Polish-first.
            resp = spec.get("response", {})
            spoken = str(resp.get("pl", "")) if lang == "pl" else str(resp.get("en", ""))
            return DispatchResult(spoken, lang, "applied", data={"intent": name})
        return DispatchResult(language=lang, action="noop", data={"intent": name})

    # -- mutate + confirmation ---------------------------------------------
    def _denied(self, key: str) -> bool:
        for pat in self._deny:
            if fnmatch.fnmatch(key, pat.replace("**", "*")):
                return True
        return key not in self._allow

    def _resolve_value(self, mut: dict[str, Any], params: dict[str, Any]) -> Any:
        if "value" in mut:
            return mut["value"]
        if "value_from_group" in mut:
            raw = params.get(mut["value_from_group"])
            if raw is None:
                return None
            try:
                return int(raw)
            except (TypeError, ValueError):
                return raw
        if "delta" in mut:
            cur = self._settings.get(mut["key"], 0)
            val = cur + int(mut["delta"])
            if mut["key"] == "audio.volume":
                val = max(_VOLUME_FLOOR, min(100, val))
            return val
        return None

    def _mutate(self, mut: dict[str, Any], params: dict[str, Any], lang: str) -> DispatchResult:
        key = mut["key"]
        if self._denied(key):
            return DispatchResult(msg("settings.denied", lang), lang, "denied", data={"key": key})
        value = self._resolve_value(mut, params)
        if value is None:
            return DispatchResult(msg("settings.bad_value", lang), lang, "denied")
        if key == "audio.volume" and isinstance(value, int):
            # The user floor applies to EVERY spoken path — "ciszej" and an
            # explicit "ustaw głośność na 5%" alike.
            value = max(_VOLUME_FLOOR, min(100, value))
        pol = self._allow.get(key, {})
        allowed = pol.get("allowed_values")
        if allowed is not None and value not in allowed:
            return DispatchResult(
                msg("settings.not_allowed", lang, setting=key, value=value),
                lang, "denied", data={"key": key, "value": value})
        need = _CONFIRMS_NEEDED.get(pol.get("confirm", "never"), 0)
        if need == 0:
            return self._apply(key, value, lang)
        self._pending = {"key": key, "value": value, "remaining": need, "language": lang,
                         "at": self._clock()}
        loud = pol.get("confirm") in ("loud", "double_loud")
        prompt = msg("confirm.ask_loud" if loud else "confirm.ask", lang)
        return DispatchResult(prompt, lang, "pending", data={"key": key, "value": value, "remaining": need})

    def _confirm(self, lang: str) -> DispatchResult:
        if not self._live_pending():
            return DispatchResult(msg("confirm.nothing", lang), lang, "noop")
        assert self._pending is not None
        self._pending["remaining"] -= 1
        if self._pending["remaining"] > 0:
            self._pending["at"] = self._clock()  # the second "potwierdzam" gets its own time
            return DispatchResult(msg("confirm.again", lang), lang, "pending")
        if self._pending.get("kind") == "telegram_reply":
            text, plang = self._pending["text"], self._pending["language"]
            to = self._pending.get("to", "last")
            self._pending = None
            return self._send_telegram_reply(text, plang, to)
        key, value, plang = self._pending["key"], self._pending["value"], self._pending["language"]
        self._pending = None
        return self._apply(key, value, plang, confirmed=True)

    def _telegram_reply(self, params: dict[str, Any], lang: str) -> DispatchResult:
        """Hold a dictated Telegram reply for its spoken confirmation.

        A second dictation replaces the pending one (and a pending setting is
        replaced too) — assigning ``self._pending`` is what makes that so.
        """
        text = telegram_reply.clean_text(str(params.get("text", "")))
        if not text:
            return DispatchResult(msg("telegram.reply.empty", lang), lang, "denied")
        if len(text) > telegram_reply.TEXT_MAX:
            return DispatchResult(msg("telegram.reply.too_long", lang), lang, "denied")
        name = telegram_reply.last_name(self._runtime_dir())
        if name is None:
            return DispatchResult(msg("telegram.reply.nobody", lang), lang, "denied")
        self._pending = {"kind": "telegram_reply", "text": text, "remaining": 1,
                         "language": lang, "at": self._clock()}
        return DispatchResult(msg("telegram.reply.ask", lang, name=name, text=text),
                              lang, "pending", data={"intent": "telegram_reply"})

    def _telegram_send(self, params: dict[str, Any], lang: str) -> DispatchResult:
        """Hold a message to a named contact for its spoken confirmation.

        Same ask-and-confirm shape as ``_telegram_reply``, but the recipient
        comes from ``who``; an unknown or ambiguous name is denied at once and
        leaves any pending dictation untouched.
        """
        text = telegram_reply.clean_text(str(params.get("text", "")))
        if not text:
            return DispatchResult(msg("telegram.reply.empty", lang), lang, "denied")
        if len(text) > telegram_reply.TEXT_MAX:
            return DispatchResult(msg("telegram.reply.too_long", lang), lang, "denied")
        name = telegram_reply.contact_for(self._runtime_dir(), str(params.get("who", "")))
        if name is None:
            names = telegram_reply.contact_names(self._runtime_dir())
            if not names:
                return DispatchResult(msg("telegram.send.no_contacts", lang), lang,
                                      "denied", data={"intent": "telegram_send"})
            return DispatchResult(
                msg("telegram.send.no_contact", lang,
                    names=", ".join(names[:_CONTACTS_LISTED_MAX])),
                lang, "denied", data={"intent": "telegram_send"})
        self._pending = {"kind": "telegram_reply", "text": text, "to": name,
                         "remaining": 1, "language": lang, "at": self._clock()}
        return DispatchResult(msg("telegram.reply.ask", lang, name=name, text=text),
                              lang, "pending", data={"intent": "telegram_send"})

    def _send_telegram_reply(self, text: str, lang: str,
                             to: str = "last") -> DispatchResult:
        """Stage the pending text once and speak what came back. Never retries."""
        runtime = self._runtime_dir()
        telegram_reply.sweep(runtime)
        request_id = telegram_reply.send_request(runtime, text, to=to)
        if not request_id:
            # Nothing was staged, so nothing can come back: say it did not
            # go instead of waiting for a done file that cannot arrive.
            return DispatchResult(msg("telegram.reply.failed", lang), lang, "denied",
                                  data={"intent": "telegram_reply",
                                        "outcome": "not_staged"})
        outcome = self._wait_outcome(runtime, request_id)
        phrase = {"sent": "telegram.reply.sent", "unknown": "telegram.reply.unknown",
                  "disabled": "telegram.reply.disabled",
                  "nobody": "telegram.reply.nobody",
                  "no_contact": "telegram.send.gone"}.get(outcome, "telegram.reply.failed")
        action = "confirmed" if outcome == "sent" else "denied"
        return DispatchResult(msg(phrase, lang), lang, action,
                              data={"intent": "telegram_reply", "outcome": outcome})

    def _telegram_read(self, what: str, lang: str) -> DispatchResult:
        """Stage a read request and wait for the bridge to speak the messages.

        The bridge itself speaks, so a successful read says NOTHING here;
        only nothing-to-read, no answer, or failure gets a voice. A pending
        confirmation is not touched by a read.
        """
        runtime = self._runtime_dir()
        telegram_reply.sweep(runtime)
        request_id = telegram_reply.read_request(runtime, what)
        if not request_id:
            # Nothing was staged, so nothing can come back: say it failed
            # instead of waiting for a done file that cannot arrive.
            return DispatchResult(msg("telegram.read.failed", lang), lang,
                                  "denied",
                                  data={"intent": "telegram_read",
                                        "outcome": "not_staged"})
        outcome, count = self._wait_read(runtime, request_id)
        data: dict[str, object] = {"intent": "telegram_read", "outcome": outcome,
                                   "count": count}
        if outcome == "read" and count > 0:
            return DispatchResult("", lang, "tool", data=data)
        if outcome == "read":
            return DispatchResult(msg("telegram.read.none", lang), lang,
                                  "tool", data=data)
        if outcome == "unknown":
            return DispatchResult(msg("telegram.read.unknown", lang), lang,
                                  "denied", data=data)
        return DispatchResult(msg("telegram.read.failed", lang), lang,
                              "denied", data=data)

    def _cancel(self, lang: str) -> DispatchResult:
        if not self._live_pending():
            return DispatchResult(msg("confirm.nothing_to_cancel", lang), lang, "noop")
        self._pending = None
        return DispatchResult(msg("confirm.cancelled", lang), lang, "cancelled")

    # -- language pin ------------------------------------------------------
    def _switch_language(self, params: dict[str, Any], lang: str) -> DispatchResult:
        token = str(params.get("lang", "")).strip().lower()
        code = _LANG_TOKENS.get(token)
        if code is None:
            return DispatchResult(msg("lang.which", lang), lang, "denied")
        if code not in self._supported:
            return DispatchResult(
                msg("lang.only_pl_en", lang),
                lang, "denied", data={"requested": code})
        if code not in self._enabled_langs:
            # Polish-only runtime (docs/13): the EN assets exist but the
            # language is not enabled — refuse instead of pinning a voice
            # that will spell out Polish content (live 2026-09-07).
            return DispatchResult(
                msg("lang.not_enabled", lang),
                lang, "denied", data={"requested": code})
        self._settings.set("languages.pinned", code)
        # Confirm in the *target* language so the user hears the switch land.
        speak = msg("lang.switched", code)
        return DispatchResult(speak, code, "applied", data={"key": "languages.pinned", "value": code})

    def _unpin_language(self, lang: str) -> DispatchResult:
        self._settings.set("languages.pinned", None)
        return DispatchResult(
            msg("lang.auto", lang),
            lang, "applied", data={"key": "languages.pinned", "value": None})

    def _apply(self, key: str, value: Any, lang: str, *, confirmed: bool = False) -> DispatchResult:
        self._settings.set(key, value)
        signal = None
        if key == "system.power.reboot" and value:
            signal = "reboot"
        elif key == "system.power.shutdown" and value:
            signal = "shutdown"
        speak = self._confirmation_phrase(key, value, lang)
        return DispatchResult(speak, lang, "confirmed" if confirmed else "applied",
                              signal=signal, data={"key": key, "value": value})

    @staticmethod
    def _confirmation_phrase(key: str, value: Any, lang: str) -> str:
        if key == "audio.volume":
            return msg("settings.volume", lang, value=value)
        if key == "system.power.reboot":
            return msg("power.reboot", lang)
        if key == "system.power.shutdown":
            return msg("power.shutdown", lang)
        if key == "ssh.enabled":
            return msg("settings.ssh_on" if value else "settings.ssh_off", lang)
        return msg("settings.set_generic", lang, setting=key, value=value)

    # -- tools -------------------------------------------------------------
    def _cloud_budget(self, tool: str, lang: str) -> DispatchResult:
        """"Ile wydałaś na Claude'a?" (2026-12-22): month-to-date and today's
        Claude spend from the shared ledger against llm.yaml ``budget``. A host
        without a budget block (the Pi — paul spends for it) says so."""
        from llm_gate.routing.cloud_budget import DAY, CloudBudget

        from blazend.config import load

        cfg = load("llm")
        if not cfg.get("budget"):
            return DispatchResult(msg("budget.none", lang), lang, "tool", data={"tool": tool})
        b = CloudBudget.from_config(cfg)
        month, today, left = b.month_spent(), b.today_spent(), b.left(DAY)

        def money(x: float) -> str:
            s = f"{x:.2f}"
            return s.replace(".", ",") if lang == "pl" else s

        return DispatchResult(
            msg("budget.status", lang, month=money(month), monthly=f"{b.monthly_usd:.0f}",
                today=money(today), left=money(left)),
            lang, "tool", data={"tool": tool, "month": round(month, 4),
                                "today": round(today, 4), "left": round(left, 4)})

    def _listen(self, tool: str, lang: str) -> DispatchResult:
        """Pause / resume / report the always-on listening store."""
        from blazend.config import load as _load_cfg
        from blazend.domains.voice_input.adapters.rpi5.listen import (
            paused,
            set_paused,
        )

        if tool == "listen.pause":
            set_paused(True)
            return DispatchResult(msg("listen.paused", lang), lang, "tool",
                                  data={"tool": tool})
        if tool == "listen.resume":
            set_paused(False)
            return DispatchResult(msg("listen.resumed", lang), lang, "tool",
                                  data={"tool": tool})
        enabled = bool((_load_cfg("learning").get("listen", {}) or {}).get(
            "enabled", False))
        key = ("listen.status_off" if not enabled
               else "listen.status_paused" if paused() else "listen.status_on")
        return DispatchResult(msg(key, lang), lang, "tool", data={"tool": tool})

    def _tool(
        self, tool: str, params: dict[str, Any], lang: str, *, now: datetime | None = None
    ) -> DispatchResult:
        now = now or datetime.now()
        if tool == "telegram.send_reply":
            return self._telegram_reply(params, lang)
        if tool == "telegram.send_message":
            return self._telegram_send(params, lang)
        if tool == "telegram.read_last":
            return self._telegram_read("last", lang)
        if tool == "telegram.read_all":
            return self._telegram_read("all", lang)
        if tool in _TOOL_INTENTS:
            res = self._tools().run(tool, params, lang)
            return DispatchResult(res.text, lang, "tool", data={"tool": tool, "ok": res.ok, **res.payload})
        if tool == "clock.time":
            # Spell the time out in Polish words so Piper says it naturally
            # ("dwudziesta trzecia szesnaście") instead of mangling "23:16".
            from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.plnum import time_words

            spoken_time = (time_words(now.hour, now.minute) if lang == "pl"
                           else f"{now:%H:%M}")
            return DispatchResult(msg("time.now_clock", lang, time=spoken_time), lang, "tool")
        if tool == "clock.date":
            spoken_date = f"{now:%d.%m.%Y}" if lang == "pl" else f"{now:%Y-%m-%d}"
            return DispatchResult(msg("date.today_numeric", lang, date=spoken_date),
                                  lang, "tool")
        if tool.startswith("listen."):
            return self._listen(tool, lang)
        if tool == "learning.summary":
            # "Czego się nauczyłaś?" (2026-12-21, phase 5): the newest nightly
            # report's one-sentence summary; asking also counts as hearing it,
            # so the morning summary doesn't repeat it.
            from blazend.domains.ai_orchestrator.adapters.rpi5.learning import reports

            rep = reports.latest()
            if rep is None:
                return DispatchResult(msg("learning.no_report", lang), lang, "tool",
                                      data={"tool": tool})
            reports.mark_spoken(str(rep["day"]))
            return DispatchResult(reports.summary(rep, lang), lang, "tool",
                                  data={"tool": tool, "day": rep["day"]})
        if tool == "cloud.budget":
            return self._cloud_budget(tool, lang)
        if tool == "languages.list":
            return DispatchResult(msg("lang.list", lang),
                                  lang, "tool", data={"languages": list(self._supported)})
        return DispatchResult(msg("error.unimplemented", lang),
                              lang, "tool", data={"tool": tool, "unimplemented": True})
