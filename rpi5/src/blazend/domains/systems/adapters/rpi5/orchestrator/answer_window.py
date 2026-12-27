"""The open answer window: after a spoken question the owner's next utterance is
an answer, not a command (docs/23-OWNER-NOTICES.md §3.1).

One conversation (:class:`Turn`) at a time. The orchestrator calls in from two
sides: the announce spool (``holds`` / ``interrupt`` / ``begin`` / ``spoken`` /
``listen`` / ``tick``) and the envelope loop (``on_utterance`` / ``on_empty``).
Listening reuses the hot follow-up capture of conversation mode, with the voice
check the recogniser already applies there. What an answer MEANS is the gate's
business (:class:`~.owner_dialog.OwnerDialog`); nothing here guesses one, and
the owner's words are never logged.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from blazend.config import load as load_config
from blazend.events import Envelope
from blazend.i18n import msg

from .owner_dialog import OwnerDialog, Say, Verdict, is_later, is_stop

if TYPE_CHECKING:
    from .supervisor import Orchestrator

log = logging.getLogger("blazend.domains.systems.adapters.rpi5.orchestrator")

_DEFAULTS = {"window_s": 20.0, "max_retries": 3.0, "interpret_timeout_s": 20.0}
#: One capture (12 s) + transcription on the Pi: how long an outcome of the
#: recogniser may be overdue before the window stops waiting for it.
_CAPTURE_GRACE_S = 40.0
#: Suppresses wake activation while one capture is out; renewed on each re-arm.
_WAKE_HOLD_S = 40.0
#: The brain reads the marker when an utterance reaches it, at about the same
#: moment as we do: lift it a little later, or one utterance is handled twice.
_BRAIN_GATE_LINGER_S = 1.0
_CALL_TIMEOUT_S = 5.0  # release / spoken / pending_question: file work


@dataclass(eq=False)
class Turn:
    """One question or session that has the owner's ear."""

    ref: str            # what interpret_answer is asked about
    session: str
    lang: str
    phase: str = "asking"  # asking (she speaks) | listening | thinking
    retries: int = 0
    deadline: float = 0.0
    farewell: Say | None = None  # to say once the interrupted sentence is over


class AnswerWindow:
    def __init__(self, orch: Orchestrator, dialog: OwnerDialog) -> None:
        self._orch = orch
        self.dialog = dialog
        self.turn: Turn | None = None
        self._stale_until = 0.0  # an interrupted window's capture is still out
        self._task: asyncio.Task[None] | None = None
        self._gate = orch._runtime_dir / "answer-pending"
        self._capture = orch._runtime_dir / "followup-capture-hot"
        self._gate_timer: asyncio.TimerHandle | None = None

    # -- configuration ------------------------------------------------------
    @staticmethod
    def _enabled() -> bool:
        try:
            cfg = load_config("notify")
            return bool(cfg.get("enabled", False)) and bool(
                cfg.get("questions.voice_answers", True))
        except Exception:  # noqa: BLE001 — no config → notices are off
            return False

    @staticmethod
    def _setting(key: str) -> float:
        try:
            return float(load_config("notify").get(f"voice_dialog.{key}", _DEFAULTS[key]))
        except Exception:  # noqa: BLE001
            return _DEFAULTS[key]

    # -- the spool's side ---------------------------------------------------
    def expects_answer(self, req: dict[str, Any]) -> bool:
        return (req.get("expects") == "answer" and not req.get("lead_in")
                and self._enabled())

    def holds(self, req: dict[str, Any]) -> bool:
        """Must this spool item wait? Everything waits for an open window, except
        a high-priority ``interrupt`` item while she is listening; and a
        question waits until no other dialog has the microphone."""
        if self.turn is not None:
            return not (self.turn.phase == "listening" and req.get("interrupt") is True
                        and req.get("priority") == "high" and bool(req.get("text")))
        o = self._orch
        return self.expects_answer(req) and (
            o._confirm_pending is not None or o._processing or o._dialog_active())

    def interrupt(self) -> None:
        """A high-priority item cuts in. Nothing is answered or released: the
        gate resumes the conversation. A capture already running will still
        report — with her own voice in it, so that report is thrown away."""
        if self.turn is None:
            return
        log.info("owner answer %s: window interrupted", self.turn.ref)
        if self._capture.exists():
            self._close()
        else:
            self._stale_until = self._now() + _CAPTURE_GRACE_S
            self._close(lift_gate=False)

    async def begin(self, req: dict[str, Any], lang: str) -> Turn | None:
        """The conversation a spool item opens, or None for a plain notice."""
        if not self.expects_answer(req):
            return None
        session = str(req.get("session") or "")
        ref = str(req.get("question") or "") or session
        if not ref:
            q = await self._call(self.dialog.pending_question)
            ref = str((q or {}).get("id") or "")
            session = str((q or {}).get("session") or "")
        if not ref:
            log.warning("owner answer: an item expects one but names no question")
            return None
        self.turn = Turn(ref=ref, session=session, lang=lang)
        return self.turn

    def drop(self, turn: Turn | None) -> None:
        """The question could not be spoken."""
        if turn is not None and self.turn is turn:
            self._close()

    async def spoken(self, item_id: str) -> None:
        await self._call(self.dialog.spoken, item_id)

    async def listen(self, turn: Turn) -> None:
        """She has finished speaking: chime, then listen without the wake word."""
        if self.turn is turn:
            self._shut_gate()
            await self._orch._arm_followup(hot=True, wait=False)
        if self.turn is not turn:  # "stop" while she was speaking
            self._capture.unlink(missing_ok=True)
            await self._say(turn.farewell, turn.lang)
            return
        now = self._now()
        if self._orch._followup_until <= now:  # a stream took the speaker
            await self._fail(turn)
            return
        turn.phase = "listening"
        turn.deadline = now + self._setting("window_s")

    async def tick(self, *, in_call: bool) -> None:
        """Once a second: nothing may leave her waiting, or the brain gated."""
        now = self._now()
        if self._stale_until and now >= self._stale_until:
            self._stale_until = 0.0
            if self.turn is None:
                self._lift_gate()
        turn = self.turn
        if turn is None or turn.phase != "listening":
            return
        if in_call:  # the ring owns the microphone and the speaker
            self._close()
            await self._call(self.dialog.release, turn.session or turn.ref, "error")
        elif now >= turn.deadline + _CAPTURE_GRACE_S:
            log.warning("owner answer %s: the recogniser never reported", turn.ref)
            await self._silence(turn)

    # -- the envelope loop's side -------------------------------------------
    async def on_utterance(self, env: Envelope) -> bool:
        """An ``nlu.intent`` / ``nlu.miss``. True = it was meant for the open
        question; False = an ordinary utterance."""
        o = self._orch
        text = str(env.data.get("transcript", ""))
        stale = self._take_stale()
        if o._call_incoming is not None:
            return False  # the ring has the word
        if stale and not is_stop(text):
            return True
        turn = self.turn
        if turn is None:
            return False
        if is_stop(text) and turn.phase != "thinking":
            return await self._stopped(turn)
        if turn.phase != "listening":
            return False
        if env.data.get("speaker_owner") is False:
            log.info("owner answer %s: foreign voice ignored", turn.ref)
            await o._notify_foreign_voice()
            await self._still_listening(turn)
            return True
        turn.phase = "thinking"
        o._start_heartbeat()  # a model may take a while: tick, not dead air
        try:
            verdict = await self._interpret(turn, text)
        finally:
            o._cancel_heartbeat()
        log.info("owner answer %s: %s", turn.ref, verdict.status)
        if is_later(text) and verdict.status in ("retry", "not_answer", "error"):
            # "później" always gets the owner out.
            self._close()
            say = await self._call(self.dialog.release, turn.ref, "stop")
            await self._say(say or Say(msg("proxy.answer_later", turn.lang)), turn.lang)
            return True
        if verdict.status == "not_answer":
            # An ordinary command. The question stays open, as it does today.
            self._close()
            o._awake_until = max(o._awake_until, self._now() + o._wake_window_s)
            if env.topic == "nlu.miss":
                # The brain left this one to us; hand it back.
                await o._publisher.publish(Envelope(
                    topic="nlu.miss", source="blazend-orchestrator", data=dict(env.data)))
                return True
            return False
        await self._apply(turn, verdict)
        return True

    async def on_empty(self, env: Envelope) -> bool:
        """``asr.followup_empty``: silence, or nothing usable (another voice,
        babble). Keep listening until the window is over."""
        if self._take_stale():
            return True
        turn = self.turn
        if turn is None or turn.phase != "listening" or self._orch._call_incoming is not None:
            return False
        if "foreign voice" in str(env.data.get("message", "")):
            await self._orch._notify_foreign_voice()
        await self._still_listening(turn)
        return True

    # -- inside a conversation ----------------------------------------------
    async def _still_listening(self, turn: Turn) -> None:
        now = self._now()
        if self.turn is not turn:
            return
        if now >= turn.deadline:
            await self._silence(turn)
            return
        try:
            self._capture.touch()
            self._orch._followup_until = now + _WAKE_HOLD_S
        except OSError as exc:
            log.warning("could not reopen the answer window: %s", exc)

    async def _apply(self, turn: Turn, verdict: Verdict) -> None:
        if verdict.status == "error":
            await self._fail(turn)
            return
        if verdict.status == "retry":
            turn.retries += 1
            if turn.retries > self._setting("max_retries"):
                log.warning("owner answer %s: too many retries", turn.ref)
                await self._fail(turn)
                return
        elif verdict.status == "ok" and not verdict.done:
            turn.retries = 0
            turn.ref = turn.session or turn.ref  # the next answer is the session's
        else:
            self._close()
            await self._say(Say(verdict.say or "", verdict.lang), turn.lang)
            return
        turn.phase = "asking"
        turn.lang = verdict.lang or turn.lang
        self._orch._followup_until = 0.0  # or the stop sentinel stays disarmed
        await self._say(Say(verdict.say or ""), turn.lang)
        # Its own task: "stop" must get through while she speaks.
        self._task = asyncio.create_task(self._speak_out_and_listen(turn, bool(verdict.say)))

    async def _speak_out_and_listen(self, turn: Turn, said: bool) -> None:
        if said:
            await self._orch._wait_speech_done()
            await self.spoken(turn.ref)
        await self.listen(turn)

    async def _stopped(self, turn: Turn) -> bool:
        listening = turn.phase == "listening"
        log.info("owner answer %s: stopped by the owner", turn.ref)
        self._close()
        say = await self._call(self.dialog.release, turn.session or turn.ref, "stop")
        if listening:
            await self._say(say, turn.lang)
            return True
        turn.farewell = say  # she is still speaking: listen() says it afterwards
        return False         # …and the ordinary stop runs as it always did

    async def _silence(self, turn: Turn) -> None:
        """Report the silence once, then close — whatever the gate replies."""
        turn.phase = "thinking"
        verdict = await self._interpret(turn, "")
        self._close()
        log.info("owner answer %s: silence (%s)", turn.ref, verdict.status)
        closed = verdict.status in ("ok", "later", "cancel", "no_answer")
        if closed:  # a "say it again" would be a prompt nobody listens to
            await self._say(Say(verdict.say or "", verdict.lang), turn.lang)
        if not (closed and verdict.done):
            await self._say(await self._call(
                self.dialog.release, turn.session or turn.ref, "silence"), turn.lang)

    async def _fail(self, turn: Turn) -> None:
        self._close()
        say = await self._call(self.dialog.release, turn.session or turn.ref, "error")
        await self._say(say or Say(msg("proxy.answer_failed", turn.lang)), turn.lang)

    # -- plumbing -----------------------------------------------------------
    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()

    def _take_stale(self) -> bool:
        """Is this the report of a capture whose window was interrupted?"""
        if not self._stale_until:
            return False
        self._stale_until = 0.0
        if self.turn is None:
            self._lift_gate()
        return True

    async def _interpret(self, turn: Turn, text: str) -> Verdict:
        limit = self._setting("interpret_timeout_s")
        try:
            return await asyncio.wait_for(asyncio.to_thread(
                self.dialog.interpret_answer, text, turn.ref, timeout_s=limit),
                limit + _CALL_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 — the gate must not break the voice
            log.warning("owner answer %s: not interpreted (%s)", turn.ref, type(exc).__name__)
            return Verdict("error")

    async def _call(self, fn: Any, *args: str) -> Any:
        try:
            return await asyncio.wait_for(asyncio.to_thread(fn, *args), _CALL_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001
            log.warning("owner dialog: %s failed (%s)",
                        getattr(fn, "__name__", "call"), type(exc).__name__)
            return None

    async def _say(self, say: Say | None, lang: str) -> None:
        if say is not None and say.text:
            await self._orch._speak(say.text, say.lang or lang)

    def _close(self, *, lift_gate: bool = True) -> None:
        self.turn = None
        self._orch._followup_until = 0.0
        self._capture.unlink(missing_ok=True)
        if lift_gate:
            self._lift_gate()

    def _shut_gate(self) -> None:
        """While the marker exists the brain leaves utterances to us."""
        if self._gate_timer is not None:
            self._gate_timer.cancel()
            self._gate_timer = None
        try:
            self._gate.touch()
        except OSError as exc:
            log.warning("could not gate the brain for an answer: %s", exc)

    def _lift_gate(self) -> None:
        if self._gate_timer is not None:
            self._gate_timer.cancel()
        self._gate_timer = asyncio.get_running_loop().call_later(
            _BRAIN_GATE_LINGER_S, lambda: self._gate.unlink(missing_ok=True))
