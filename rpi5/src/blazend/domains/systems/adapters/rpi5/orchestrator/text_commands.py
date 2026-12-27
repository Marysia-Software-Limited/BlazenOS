"""Typed commands: the orchestrator's side of the text door (docs/04-VOICE-PIPELINE.md,
"Typed commands").

A sentence from the ``text-in`` spool is matched by ``blazend-nlu --match`` (the
router, triggers and reminder parsing of the voice path) and run by
``Orchestrator._run_command`` on the live state, so the answer is spoken at home;
its text also goes back through ``text-out``. A sentence no intent matches goes
to the brain the way the answer window hands one back, with a ``request_id``
that the brain returns with its reply.

Typed text passes none of the microphone's checks (wake window, voice-ID,
confidence): the door has already checked the owner's token. What it must not do
is answer a question asked in the room; see :meth:`TextCommands._command`. One
command runs at a time, and the sentence is never logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blazend.config import load as load_config
from blazend.events import Envelope
from blazend.i18n import msg

from ..textdoor import DoorConfig, inbox, outbox, put, take

if TYPE_CHECKING:
    from .supervisor import Orchestrator

log = logging.getLogger("blazend.domains.systems.adapters.rpi5.orchestrator")

_NLU = os.environ.get("BLAZEN_NLU_BIN", "/usr/lib/blazen/bin/blazend-nlu")
_POLL_S = 0.2
_MATCH_TIMEOUT_S = 5.0
#: The sender has long been told "still working", but a late reply is still the
#: answer to a typed sentence and must not open a conversation in the room.
_BRAIN_TIMEOUT_S = 180.0
#: A call is announced from its own task: how long to wait for its first words.
_FIRST_WORDS_S = 3.0
_ID_PREFIX = "text-"
#: "tak", "opcja druga", "odbierz": replies to something she asked in the room.
_ROOM_ANSWERS = frozenset({"wake_ack", "proxy_answer", "call_accept", "call_reject"})

#: What the running typed command has said through ``Orchestrator._speak``. Tasks
#: it starts inherit the list; nothing else that speaks meanwhile sees it.
_spoken: ContextVar[list[str] | None] = ContextVar("typed_command_spoken", default=None)


def note_spoken(text: str) -> None:
    """``Orchestrator._speak`` reports here what it says."""
    said = _spoken.get()
    if said is not None:
        said.append(text)


@dataclass
class Answer:
    reply: str
    lang: str
    intent: str | None = None
    handled: bool = True


class TextCommands:
    def __init__(self, orch: Orchestrator) -> None:
        self._orch = orch
        self.task: asyncio.Task[None] | None = None
        self._brain: dict[str, asyncio.Future[Envelope]] = {}

    # -- the spool ----------------------------------------------------------
    async def channel(self) -> None:
        """Watch the spool. Nothing to do on a node whose door is off."""
        try:
            cfg = DoorConfig.load()
            if not cfg.enabled:
                return
            inbox(self._orch._runtime_dir)
        except (OSError, ValueError, TypeError) as exc:
            log.warning("typed commands are off: %s", exc)
            return
        while not self._orch._stop.is_set():
            try:
                self.poll(cfg.timeout_s)
            except OSError as exc:
                log.warning("typed commands: %s", exc)
            await asyncio.sleep(_POLL_S)

    def poll(self, timeout_s: float) -> None:
        """Start the oldest waiting command, unless something else has the word."""
        for f in sorted(inbox(self._orch._runtime_dir).glob("*.json")):
            try:
                deadline = f.stat().st_mtime + timeout_s
            except FileNotFoundError:  # withdrawn
                continue
            if time.time() >= deadline:
                take(f)
                log.info("typed command: too old, dropped unread")
                continue
            if self._busy():
                return
            try:
                req = json.loads(f.read_text(encoding="utf-8"))
                text, lang, ts = str(req["text"]), str(req["lang"]), float(req["ts"])
            except FileNotFoundError:
                continue
            except (ValueError, KeyError, TypeError):
                take(f)
                log.warning("typed command: unreadable, dropped")
                continue
            deadline = min(deadline, ts + timeout_s)
            if not take(f) or time.time() >= deadline:
                continue  # its sender has already been told that it did not run
            self.task = asyncio.create_task(self._serve(f.stem, text, lang, deadline))
            return

    def _busy(self) -> bool:
        """Something in the room has the word: a call, a question, a dialog, or a
        spoken command that is being worked on."""
        o = self._orch
        return bool(
            (self.task is not None and not self.task.done())
            or o._in_call() or (o._runtime_dir / "call-active").exists()
            or o._answers.turn is not None or o._confirm_pending is not None
            or o._processing or o._dialog_active())

    async def _serve(self, item: str, text: str, lang: str, deadline: float) -> None:
        if lang not in self._orch._enabled_langs:
            lang = self._orch._lang
        try:
            answer = await self._run(item, text, lang)
        except Exception as exc:  # noqa: BLE001 — a message could quote the sentence
            log.error("typed command failed: %s", type(exc).__name__)
            answer = Answer(msg("text_door.failed", lang), lang, handled=False)
        late = time.time() >= deadline
        log.info("typed command (%d chars): intent=%s handled=%s%s", len(text),
                 answer.intent, answer.handled, ", sender gone" if late else "")
        if not late:
            put(outbox(self._orch._runtime_dir), item, asdict(answer))

    # -- one command --------------------------------------------------------
    async def _run(self, item: str, text: str, lang: str) -> Answer:
        env = await self._match(text, lang)
        if env.topic == "nlu.miss":
            env = await self._ask_brain(_ID_PREFIX + item, env)
            if env.topic == "brain.reply":
                return await self._reply(env, lang)
        return await self._command(env, lang)

    async def _match(self, text: str, lang: str) -> Envelope:
        """``nlu.intent`` or ``nlu.miss``, as ``blazend-nlu`` would publish it."""
        proc = await asyncio.create_subprocess_exec(
            _NLU, "--match", "--intents", str(_intents_file()),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            # The time zone and nothing else: this process holds the cloud keys.
            env={k: v for k, v in os.environ.items() if k == "TZ"})
        request = json.dumps({"language": lang, "text": text}, ensure_ascii=False)
        try:
            out, _ = await asyncio.wait_for(
                proc.communicate(request.encode()), _MATCH_TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise
        if proc.returncode:
            raise RuntimeError(f"blazend-nlu --match: exit {proc.returncode}")
        env = Envelope.from_wire(json.loads(out))
        env.data.update(confidence=1.0, speaker_owner=True)
        return env

    async def _command(self, env: Envelope, lang: str) -> Answer:
        o = self._orch
        intent = str(env.data.get("intent", ""))
        waiting = Answer(msg("text_door.confirm_at_home", lang), lang, intent, handled=False)
        dispatcher = o._dispatcher
        if dispatcher is None:
            return Answer(msg("text_door.failed", lang), lang, intent, handled=False)
        if intent == "apply_change" and dispatcher.awaits_confirmation:
            # She asked in the room; the same token must not also say "yes".
            return waiting
        if intent in _ROOM_ANSWERS:
            return Answer(msg("text_door.answer_at_home", lang), lang, intent, handled=False)
        o._cancel_heartbeat()  # the brain may have started it before naming a command
        if o._book is not None:  # a command means the listener is there
            o._book_activity_at = asyncio.get_running_loop().time()
            if o._awaiting_attention:
                await o._attention_present()
        said: list[str] = []
        mark = _spoken.set(said)
        try:
            patch: dict[str, Any] = {}
            reply = await o._run_command(env, patch, typed=True)
        finally:
            _spoken.reset(mark)
        await o._state.update(patch)
        if reply is not None and reply.data.get("action") == "command.pending":
            return waiting
        if reply is None and intent == "call_peer":
            for _ in range(int(_FIRST_WORDS_S / 0.1)):
                if said:
                    break
                await asyncio.sleep(0.1)
        if reply is None:
            if said:
                return Answer(" ".join(said), lang, intent)
            # Matched, but nothing came of it: "stop" with nothing playing.
            return Answer(msg("text_door.nothing_done", lang), lang, intent, handled=False)
        lang = str(reply.data.get("language") or lang)
        return Answer(str(reply.data.get("text") or "") or msg("text_door.done", lang),
                      lang, intent)

    # -- an open question ---------------------------------------------------
    async def _ask_brain(self, request_id: str, miss: Envelope) -> Envelope:
        """The brain's ``brain.reply``, or the ``nlu.intent`` it chose by meaning."""
        future: asyncio.Future[Envelope] = asyncio.get_running_loop().create_future()
        self._brain[request_id] = future
        try:
            await self._orch._publisher.publish(Envelope(
                topic="nlu.miss", source="blazend-orchestrator",
                data={**miss.data, "request_id": request_id}))
            return await asyncio.wait_for(future, _BRAIN_TIMEOUT_S)
        finally:
            del self._brain[request_id]

    def takes(self, env: Envelope) -> bool:
        """An envelope of the brain that answers a typed sentence: not for the
        voice path, which would learn from it and listen for a follow-up."""
        request_id = str(env.data.get("request_id") or "")
        if (env.topic not in ("brain.reply", "nlu.intent")
                or not request_id.startswith(_ID_PREFIX)):
            return False
        future = self._brain.get(request_id)
        if future is not None and not future.done():
            future.set_result(env)
        return True

    async def _reply(self, env: Envelope, lang: str) -> Answer:
        """The brain has answered; blazend-tts already has the text."""
        o = self._orch
        o._cancel_heartbeat()
        lang = str(env.data.get("language") or lang)
        if o._drop_next_reply:  # "stop" in the room while she was thinking
            o._drop_next_reply = False
            return Answer(msg("misc.cancel", lang), lang, handled=False)
        if env.data.get("action") == "not_understood":
            if not o._radio.playing:
                await o._speak(o._cues["not_understood"])
            return Answer(msg("cues.not_understood", lang), lang, handled=False)
        await o._act_on_reply(env.data)
        return Answer(str(env.data.get("text") or ""), lang)


def _intents_file() -> Path:
    """The trigger file the blazend-nlu service reads: the site's, never merged."""
    sources = load_config("intents/system").sources
    return [p for p in sources if p.name == "system.yaml"][-1]  # not overrides/*.yaml


__all__ = ["TextCommands", "note_spoken"]
