"""Tier 1 — the brain unit driving the real assistant engine over IPC.

Binds a stand-in NLU publisher, runs `blazend.domains.ai_orchestrator.adapters.rpi5.brain.serve()` against a
keyless engine (so memory commands are deterministic, no network), and
asserts that an `nlu.miss` produces the matching `brain.reply`.
"""
from __future__ import annotations

import asyncio

import pytest

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import Assistant
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.gemini import GeminiClient
from blazend.domains.ai_orchestrator.adapters.rpi5.brain.__main__ import serve
from blazend.domains.context.adapters.rpi5.memory import MemoryStore
from blazend.events import Envelope
from blazend.ipc import Publisher, Subscriber


async def _connect(path, *, tries: int = 40) -> Subscriber:
    for _ in range(tries):
        if path.exists():
            try:
                sub = Subscriber(path)
                await sub.connect()
                return sub
            except (FileNotFoundError, ConnectionRefusedError, OSError):
                pass
        await asyncio.sleep(0.05)
    raise AssertionError(f"socket never appeared: {path}")


async def _next_reply(sub: Subscriber, *, timeout: float = 3.0) -> Envelope:
    """Next brain.reply, skipping cue traffic (system.event kind=thinking)."""
    async with asyncio.timeout(timeout):
        while True:
            env = await sub.next()
            if env.topic == "brain.reply":
                return env


@pytest.mark.asyncio
async def test_asr_final_routes_through_brain(tmp_path):
    rt = tmp_path
    engine = Assistant(
        memory=MemoryStore(tmp_path / "mem.json"),
        gemini=GeminiClient(api_key=""),  # keyless → deterministic offline paths
        always_awake=True,
    )

    nlu = Publisher(rt / "nlu.sock")  # stand-in for blazend-nlu (publishes nlu.miss)
    await nlu.bind()

    stop = asyncio.Event()
    server = asyncio.create_task(serve(engine, runtime_dir_=rt, stop=stop))
    try:
        # Let serve() bind brain.sock and connect to nlu.sock.
        brain_sub = await _connect(rt / "brain.sock")
        await asyncio.sleep(0.3)

        # A memory command (router missed → nlu.miss) → deterministic note ack.
        await nlu.publish(Envelope(
            topic="nlu.miss", source="blazend-nlu",
            data={"language": "pl", "transcript": "zapamiętaj że kod do bramy to 4729"},
        ))
        env = await _next_reply(brain_sub)
        assert env.data["action"] == "note"
        assert "4729" in env.data["text"]

        # A reminder fires through the ticker as a brain.reply.
        await nlu.publish(Envelope(
            topic="nlu.miss", source="blazend-nlu",
            data={"language": "pl", "transcript": "przypomnij mi o herbacie za 1 sekundę"},
        ))
        ack = await _next_reply(brain_sub)
        assert ack.data["action"] == "reminder"
        fired = await _next_reply(brain_sub, timeout=4.0)
        assert "herbacie" in fired.data["text"] and fired.data.get("action") == "reminder"
    finally:
        stop.set()
        await asyncio.wait_for(server, timeout=3.0)
        await nlu.close()


@pytest.mark.asyncio
async def test_an_answer_window_owns_the_turn_until_it_is_handed_back(tmp_path):
    """While ``answer-pending`` exists the brain leaves an nlu.miss alone; the
    orchestrator hands back on its own socket what was not an answer, and the
    NLU subscription survives that."""
    rt = tmp_path
    engine = Assistant(memory=MemoryStore(tmp_path / "mem.json"),
                       gemini=GeminiClient(api_key=""), always_awake=True)
    nlu, orch = Publisher(rt / "nlu.sock"), Publisher(rt / "orchestrator.sock")
    await nlu.bind()
    await orch.bind()

    def miss(source: str, text: str) -> Envelope:
        return Envelope(topic="nlu.miss", source=source,
                        data={"language": "pl", "transcript": text})

    stop = asyncio.Event()
    server = asyncio.create_task(serve(engine, runtime_dir_=rt, stop=stop))
    try:
        brain_sub = await _connect(rt / "brain.sock")
        await asyncio.sleep(0.5)
        (rt / "answer-pending").touch()
        await nlu.publish(miss("blazend-nlu", "zapamiętaj że kod to 1111"))
        with pytest.raises(TimeoutError):
            await _next_reply(brain_sub, timeout=0.5)
        await orch.publish(miss("blazend-orchestrator", "zapamiętaj że kod to 2222"))
        assert "2222" in (await _next_reply(brain_sub)).data["text"]
        # A typed sentence takes the same way, and its reply says whose it is.
        typed = miss("blazend-orchestrator", "zapamiętaj że kod to 4444")
        typed.data["request_id"] = "text-1"
        await orch.publish(typed)
        reply = await _next_reply(brain_sub)
        assert "4444" in reply.data["text"] and reply.data["request_id"] == "text-1"
        (rt / "answer-pending").unlink()
        await nlu.publish(miss("blazend-nlu", "zapamiętaj że kod to 3333"))
        reply = await _next_reply(brain_sub)
        assert "3333" in reply.data["text"] and "request_id" not in reply.data
    finally:
        stop.set()
        await asyncio.wait_for(server, timeout=3.0)
        await nlu.close()
        await orch.close()
