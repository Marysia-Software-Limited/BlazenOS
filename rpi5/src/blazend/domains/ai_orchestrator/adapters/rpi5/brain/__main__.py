"""Entrypoint: `python -m blazend.domains.ai_orchestrator.adapters.rpi5.brain`.

The brain is the conversational half of the assistant. It subscribes to
`nlu.miss` (utterances the fast-path router did **not** match — so command
intents go to the dispatcher, not here, and there is no double-reply), runs
:class:`blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine.Assistant` (name/memory/reminders +
Gemini-backed Polish chat and news), and publishes `brain.reply` for
`blazend-tts` to speak. Due reminders are fired on a timer. `--mock` keeps
the old canned-reply behaviour for smoke tests.

The transcript only exists after the wake word fired upstream, so the engine
runs ``always_awake=True`` here.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from blazend.config import load
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.context_wiring import (
    notes_context_wiring,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import (
    Assistant,
    Reply,
    _is_stop_order,
)
from blazend.domains.ai_orchestrator.core.registry import build_model_router
from blazend.events import Envelope, system_event
from blazend.ipc import Publisher, Subscriber, runtime_dir

log = logging.getLogger("blazend.domains.ai_orchestrator.adapters.rpi5.brain")


def _reply_envelope(reply: Reply, request_id: str = "") -> Envelope:
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import (
        llm_awaits_reply,
    )

    return Envelope(
        topic="brain.reply",
        source="blazend-brain",
        data={
            "language": reply.language,
            "text": reply.text,
            "chunk": reply.text,
            "final_": True,
            "action": reply.action,
            # Carry the action payload (e.g. radio stream url + name) so the
            # orchestrator can actually execute it, not just speak the reply.
            "payload": reply.data,
            # Conversation steering (2026-09-08): does this chat reply WAIT
            # for the user? The orchestrator arms the hot (more sensitive)
            # follow-up window when it does.
            "awaits_reply": (reply.action == "chat"
                             and llm_awaits_reply(reply.text)),
            # Whose answer this is: a typed command's (text door, 2026-12-27).
            **({"request_id": request_id} if request_id else {}),
        },
    )


async def _connect_nlu(rt: Path) -> Subscriber:
    """Connect to the NLU publisher (nlu.miss / nlu.intent), retrying."""
    return await _connect_sock(rt / "nlu.sock")


async def _connect_sock(sock: Path) -> Subscriber:
    """Connect to a publisher socket, retrying until it binds."""
    while True:
        if sock.exists():
            try:
                sub = Subscriber(sock)
                await sub.connect()
                return sub
            except (FileNotFoundError, ConnectionRefusedError, OSError):
                pass
        await asyncio.sleep(0.2)


async def _watch_wake(engine: Assistant, rt: Path, stop: asyncio.Event) -> None:
    """Feed REAL ``wake.detected`` events into the engine's awake window.

    Text-only wake detection misses every wake whisper mangles ("dżesika" →
    "Jeszcze karp…"), which made the engine answer its sleep notice right
    after the user said the wake word (2026-08-29). Reconnects when
    blazend-wake restarts — same recover-by-reconnect as the NLU
    subscription."""
    while not stop.is_set():
        sub = await _connect_sock(rt / "wake.sock")
        log.info("brain subscribed to wake.detected")
        while not stop.is_set():
            env = await sub.next()
            if env is None:  # wake restarted — reconnect
                break
            if env.topic == "wake.detected":
                engine.notify_wake(datetime.now())
        await sub.close()


async def _watch_handed_back(
    engine: Assistant, rt: Path, stop: asyncio.Event, handed: asyncio.Queue[Envelope]
) -> None:
    """``nlu.miss`` on the ORCHESTRATOR's socket: an utterance caught in the
    answer window of a program's question that turned out not to be an answer
    (2026-12-27). It runs like any other; the window had no wake word, so it
    counts as one."""
    while not stop.is_set():
        sub = await _connect_sock(rt / "orchestrator.sock")
        while not stop.is_set():
            env = await sub.next()
            if env is None:  # orchestrator restarted — reconnect
                break
            if env.topic == "nlu.miss":
                engine.notify_wake(datetime.now())
                handed.put_nowait(env)
        await sub.close()


async def _reminder_ticker(engine: Assistant, pub: Publisher, stop: asyncio.Event) -> None:
    while not stop.is_set():
        for reply in engine.due_reminders(datetime.now()):
            log.info("reminder fired: %s", reply.text)
            await pub.publish(_reply_envelope(reply))
        try:
            await asyncio.wait_for(stop.wait(), timeout=1.0)
        except TimeoutError:
            pass


async def serve(
    engine: Assistant, *, runtime_dir_: Path | None = None, stop: asyncio.Event | None = None
) -> None:
    """Run the brain: asr.final → engine → brain.reply, plus reminder ticks."""
    rt = runtime_dir_ or runtime_dir()
    stop = stop or asyncio.Event()
    pub = Publisher(rt / "brain.sock")
    await pub.bind()
    await pub.publish(system_event(source="blazend-brain", kind="ready"))
    log.info("brain online at %s", rt / "brain.sock")

    ticker = asyncio.create_task(_reminder_ticker(engine, pub, stop))
    wake_watch = asyncio.create_task(_watch_wake(engine, rt, stop))
    handed: asyncio.Queue[Envelope] = asyncio.Queue()
    handed_watch = asyncio.create_task(_watch_handed_back(engine, rt, stop, handed))
    try:
        speaker_enforce = bool(load("speaker-id").get("enforce", False))
    except Exception:  # noqa: BLE001 — unreadable config = trust every voice
        speaker_enforce = False
    sub = await _connect_nlu(rt)
    log.info("brain subscribed to nlu.miss")
    next_task: asyncio.Future[Envelope | None] | None = None
    try:
        while not stop.is_set():
            # Race the next ASR frame against a stop signal so shutdown is
            # prompt even while we're blocked waiting for the next utterance.
            # `next_task` outlives a handed-back utterance: cancelling it could
            # lose a frame that is half read.
            if next_task is None:
                next_task = asyncio.ensure_future(sub.next())
            handed_task = asyncio.ensure_future(handed.get())
            stop_task = asyncio.ensure_future(stop.wait())
            waiting: set[asyncio.Future[Any]] = {next_task, handed_task, stop_task}
            done, _pending = await asyncio.wait(
                waiting, return_when=asyncio.FIRST_COMPLETED)
            stop_task.cancel()
            if stop.is_set():
                handed_task.cancel()
                next_task.cancel()
                break
            env: Envelope | None
            handed_back = handed_task in done
            if handed_back:
                env = handed_task.result()
            else:
                handed_task.cancel()
                env = next_task.result()
                next_task = None
            if env is None:
                # NLU restarted (its socket rebound) → this subscription hit
                # EOF. RECONNECT instead of exiting: a clean exit here left
                # the brain dead after a routine blazend-asr→nlu restart —
                # exit 0 means Restart=on-failure never revives it, and the
                # pipeline loses every non-fast-path reply (2026-08-28).
                await sub.close()
                sub = await _connect_nlu(rt)
                log.info("brain re-subscribed to nlu.miss (nlu restarted)")
                continue
            if env.topic == "nlu.miss":
                text = env.data.get("transcript", "")
                # A pending uncertain-action confirmation owns this turn: the
                # orchestrator classifies the answer (yes/no/emotional/babble)
                # and the brain must not ALSO route it (2026-09-08).
                if (rt / "confirm-pending").exists():
                    log.info("confirm pending — leaving %r to the orchestrator",
                             text[:40])
                    continue
                # A program's question is open (2026-12-27): the utterance is
                # its answer. The orchestrator hands it back when it is not.
                if (rt / "answer-pending").exists() and not handed_back:
                    log.info("answer window open — leaving the turn to the orchestrator")
                    continue
                # An incoming call is ringing: whatever was said is an answer
                # attempt ("Halo, czy mnie słyszysz?") — the orchestrator
                # classifies it; the LLM must not chat over the ring
                # (2026-09-23).
                if (rt / "call-pending").exists():
                    log.info("call ringing — leaving %r to the orchestrator",
                             text[:40])
                    continue
                # Speaker policy (2026-09-08): with enforcement on, a voice
                # that is NOT the owner never reaches the engine/LLM — except
                # a bare stop order, which works for anyone. Missing speaker
                # fields = cannot tell → trust (pre-feature behaviour).
                if (speaker_enforce and env.data.get("speaker_owner") is False
                        and not _is_stop_order(text)):
                    log.info("speaker: foreign voice (sim=%s) — ignoring %r",
                             env.data.get("speaker_sim"), text[:60])
                    continue
                # Thinking cue: routing may block on the LLM for many seconds; tell
                # the orchestrator FIRST so it can speak "Chwileczkę." instead of
                # dead air (blind-first). Only when the engine will actually engage
                # (awake, real command) — never before an "asleep" brush-off.
                if engine.engages(text):
                    await pub.publish(
                        system_event(source="blazend-brain", kind="thinking")
                    )
                reply = engine.route(text, now=datetime.now())
                # not_understood carries no text but the orchestrator speaks
                # its cue (closed command list, 2026-09-08) — publish it too.
                # negative_reaction is silent by design, yet the orchestrator
                # must see it to close the conversation and write the label.
                if reply.action == "intent":
                    # A command chosen by meaning (vector index / LLM) — hand
                    # it to the orchestrator exactly like a fast-path match,
                    # so confirmation, speaker policy and the learning log
                    # all apply (2026-12-21).
                    data = {
                        "intent": reply.data.get("intent", ""),
                        "params": reply.data.get("params", {}) or {},
                        "language": reply.language,
                        "transcript": text,
                        "route": reply.data.get("route", ""),
                    }
                    for k in ("confidence", "speaker_sim", "speaker_owner",
                              "request_id"):
                        if env.data.get(k) is not None:
                            data[k] = env.data[k]
                    log.info("intent by %s: %s %s", data["route"], data["intent"],
                             data["params"])
                    await pub.publish(Envelope(topic="nlu.intent",
                                               source="blazend-brain", data=data))
                    continue
                request_id = str(env.data.get("request_id") or "")
                if reply.text or request_id or reply.action in (
                        "not_understood", "negative_reaction"):
                    log.info("reply (%s/%s): %s", reply.language, reply.action, reply.text)
                    await pub.publish(_reply_envelope(reply, request_id))
                    if reply.text and reply.action != "asleep":
                        log_conversation(text, reply, env.data)
    finally:
        stop.set()
        ticker.cancel()
        wake_watch.cancel()
        handed_watch.cancel()
        await sub.close()
        await pub.close()


async def _mock_loop(pub: Publisher) -> None:
    replies = [("pl", "Jasne, robi się."), ("en", "Sure, on it.")]
    idx = 0
    while True:
        await asyncio.sleep(30)
        lang, text = replies[idx % len(replies)]
        idx += 1
        await pub.publish(
            Envelope(
                topic="brain.reply",
                source="blazend-brain",
                data={"language": lang, "text": text, "chunk": text, "final_": True},
            )
        )
        log.info("emit brain.reply %s %r", lang, text)


async def run(mock: bool) -> None:
    """Bind the brain socket and serve (real engine) or emit canned replies."""
    if mock:
        pub = Publisher(runtime_dir() / "brain.sock")
        await pub.bind()
        await pub.publish(system_event(source="blazend-brain", kind="ready"))
        log.info("brain online (mock) at %s", pub._socket_path)  # noqa: SLF001
        await _mock_loop(pub)
        return
    # Wake gating: when require_wake is set, the engine only answers utterances
    # that contain the wake word ("Jessica" / "Hej Jessico") and stays awake for
    # follow-ups (engine.route → wake.is_wake). always_awake disables that.
    try:
        _wake_cfg = load("wake-word")
        require_wake = bool(_wake_cfg.get("require_wake", True))
        window_s = float(_wake_cfg.get("conversation_window_s", 20))
        history_turns = int(_wake_cfg.get("conversation.history_turns", 6))
    except Exception:  # noqa: BLE001
        require_wake, window_s, history_turns = True, 20.0, 6
    # Task-based model router: COMMAND→Bielik 1.5B, RECOMMEND→Bielik 4.5B,
    # OPEN_QA→gpt-5.5, all preferring the LAN Ollama 11B when reachable. It owns
    # backend selection + graceful fallback; the engine degrades to Gemini/canned
    # if the router (or every backend) is unavailable.
    router = build_model_router()
    # Semantic memory recall (shared wiring with the legacy runner): without
    # this the live brain silently ran lexical-only recall — saved notes never
    # reached the LLM prompts.
    wiring = notes_context_wiring()
    commands = _command_rag(wiring.embedder)
    await serve(Assistant(
        always_awake=not require_wake, wake_window_s=window_s,
        history_turns=history_turns, router=router,
        embedder=wiring.embedder,
        notes_top_k=wiring.top_k, notes_min_score=wiring.min_score,
        notes_rel_margin=wiring.rel_margin, notes_max_chars=wiring.max_chars,
        notes_include_voice=wiring.include_voice,
        notes_share_with_cloud=wiring.share_with_cloud,
        commands=commands,
        knowledge=_knowledge(),
    ))


def _state_root() -> Path:
    data = os.environ.get("BLAZEN_DATA_DIR")
    return Path(data).parent if data else Path("/var/lib/blazen")


def log_conversation(text: str, reply: Reply, meta: dict[str, Any], *,
                     root: Path | None = None, now: datetime | None = None) -> None:
    """Append one chat turn to ``learning/conversations/<day>.jsonl`` (2026-12-22):
    the day's history of what was said TO Jessica and what she answered — read
    by the nightly review (local models, then Claude at the end) and indexed
    into the private ``jessica`` RAG source. ``private`` keeps a turn made from
    the owner's own material out of the Claude step. Best-effort, never raises."""
    try:
        now = now or datetime.now()
        d = (root or _state_root()) / "learning" / "conversations"
        d.mkdir(parents=True, exist_ok=True)
        row = {"ts": now.isoformat(timespec="seconds"), "text": text,
               "reply": reply.text, "action": reply.action, "lang": reply.language,
               "engine": reply.data.get("engine", ""),
               "sources": reply.data.get("sources", []),
               "private": reply.private,
               "speaker_owner": meta.get("speaker_owner"),
               "speaker_sim": meta.get("speaker_sim")}
        with (d / f"{now:%Y-%m-%d}.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001
        log.debug("conversation log write failed: %s", e)


def _knowledge() -> object | None:
    """rag.yaml (2026-12-22): paul's knowledge base for open questions, or None."""
    try:
        if not bool(load("rag").get("enabled", False)):
            return None
        from llm_gate.knowledge.knowledge import Knowledge

        k = Knowledge()
        log.info("knowledge base: %s (%d sources)", k.root, len(k.sources))
        return k
    except Exception as e:  # noqa: BLE001 — never block the brain on this
        log.warning("knowledge base unavailable (%s) — answering without it", e)
        return None


def _command_rag(embedder: object | None) -> object | None:
    """learning.yaml `commands:` (2026-12-21): the command vector index for
    hybrid recognition, or None (closed command list, as before)."""
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
        CommandRag,
        HybridCfg,
    )

    try:
        cfg = HybridCfg.from_config(load("learning").get("commands", {}) or {})
    except Exception:  # noqa: BLE001 — unreadable config: closed list
        return None
    if not cfg.enabled:
        return None
    try:
        if embedder is None:
            from blazend.domains.context.adapters.rpi5.embeddings import Embedder

            embedder = Embedder()
        import os

        data = os.environ.get("BLAZEN_DATA_DIR")
        state = Path(data).parent if data else Path("/var/lib/blazen")
        rag = CommandRag(
            base=state / "command-index",
            seed=load("command-examples").data,
            learned=state / "learning" / "command-examples.jsonl",
            intents=list(load("intents/system").get("intents", []) or []),
            embedder=embedder,  # type: ignore[arg-type]
            cfg=cfg)
    except Exception as e:  # noqa: BLE001 — never block the brain on this
        log.warning("command index unavailable (%s) — closed command list", e)
        return None
    log.info("command index: %d examples, %d intents",
             len(rag.index.texts) if rag.index else 0, len(rag.examples))
    return rag


def main() -> None:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(prog="blazend-brain")
    parser.add_argument("--mock", action="store_true", help="emit canned replies (no engine)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    asyncio.run(run(args.mock))


if __name__ == "__main__":
    main()
