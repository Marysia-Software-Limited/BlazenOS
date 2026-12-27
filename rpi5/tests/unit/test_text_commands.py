"""Typed commands in the orchestrator (docs/04-VOICE-PIPELINE.md "Typed commands").
The matcher and the brain are fakes; tests/component/test_typed_command_stack.py
runs the real matcher. Synthetic sentences only.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import types
from pathlib import Path
from typing import Any

import pytest
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.dispatch import IntentDispatcher, SettingsStore
from blazend.domains.systems.adapters.rpi5.orchestrator import text_commands
from blazend.domains.systems.adapters.rpi5.orchestrator.answer_window import Turn
from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import Orchestrator
from blazend.domains.systems.adapters.rpi5.textdoor import inbox, outbox, put
from blazend.events import Envelope

REPO = Path(__file__).resolve().parents[3]
TIMEOUT_S = 30.0


class Home:
    """An orchestrator with the shipped commands and a speaker that takes notes."""

    def __init__(self, tmp_path: Path, *langs: str) -> None:
        def cfg(name: str) -> Any:
            return yaml.safe_load((REPO / f"configs/{name}.yaml").read_text(encoding="utf-8"))

        self.rt = tmp_path
        self.dispatcher = IntentDispatcher(
            cfg("intents/system"), cfg("voice-policy"),
            SettingsStore(tmp_path / "settings.json"), enabled_langs=langs or ("pl", "en"))
        self.orch = orch = Orchestrator(peers=(), runtime_dir_=tmp_path,
                                        dispatcher=self.dispatcher)
        orch._enabled_langs = langs or ("pl", "en")
        orch._radio = types.SimpleNamespace(  # type: ignore[assignment]
            playing=False, stop=lambda: None, play=lambda *_a, **_kw: None)
        orch._audio_out_up = True  # no warm-up wait
        self.published: list[Envelope] = []
        self.learnt: list[str] = []
        self.matches: dict[str, tuple[str, dict[str, str]]] = {}

        async def publish(env: Envelope) -> None:
            self.published.append(env)

        async def match(text: str, lang: str) -> Envelope:
            data: dict[str, Any] = {"transcript": text, "language": lang,
                                    "confidence": 1.0, "speaker_owner": True}
            if text not in self.matches:
                return Envelope(topic="nlu.miss", source="blazend-nlu", data=data)
            intent, params = self.matches[text]
            return Envelope(topic="nlu.intent", source="blazend-nlu",
                            data={**data, "intent": intent, "params": params})

        async def nothing(*_a: Any, **_kw: Any) -> None:
            return None

        orch._publisher.publish = publish  # type: ignore[method-assign]
        orch._typed._match = match  # type: ignore[method-assign]
        orch._wait_speech_done = nothing  # type: ignore[method-assign]
        orch._apply_audio_out = nothing  # type: ignore[method-assign]
        orch._play_wake_beep = nothing  # type: ignore[method-assign]
        orch._learn_event = (  # type: ignore[method-assign]
            lambda outcome, *_a, **_kw: self.learnt.append(outcome))

    def drop(self, text: str, lang: str = "pl", *, item: str = "1", age: float = 0.0) -> Path:
        sent = time.time() - age
        f = put(inbox(self.rt), item, {"id": item, "text": text, "lang": lang, "ts": sent})
        os.utime(f, (sent, sent))
        return f

    async def poll(self) -> None:
        self.orch._typed.poll(TIMEOUT_S)
        if (task := self.orch._typed.task) is not None:
            await task

    async def type(self, text: str, lang: str = "pl") -> dict[str, Any]:
        self.drop(text, lang)
        await self.poll()
        return self.answer()

    def answer(self, item: str = "1") -> dict[str, Any]:
        f = outbox(self.rt) / f"{item}.json"
        got: dict[str, Any] = json.loads(f.read_text(encoding="utf-8"))
        f.unlink()
        return got

    async def brain_says(self, topic: str = "brain.reply", **data: Any) -> None:
        """Answer the sentence that was handed to the brain."""
        for _ in range(200):
            if asked := self.asked():
                break
            await asyncio.sleep(0.01)
        await self.orch._on_envelope("brain", Envelope(
            topic=topic, source="blazend-brain",
            data={"request_id": asked[-1]["request_id"], "language": "pl", **data}))

    def asked(self) -> list[dict[str, Any]]:
        return [e.data for e in self.published if e.topic == "nlu.miss"]

    def said(self) -> list[str]:
        return [str(e.data["text"]) for e in self.published if e.topic == "brain.reply"]


@pytest.fixture
def home(tmp_path: Path) -> Home:
    return Home(tmp_path)


# -- a command --------------------------------------------------------------

@pytest.mark.parametrize(("lang", "reply"), [("pl", "Głośność"), ("en", "Volume")])
async def test_a_command_is_said_at_home_and_sent_back(home, lang, reply, caplog) -> None:
    caplog.set_level(logging.INFO)
    home.matches["zdanie próbne"] = ("volume_set", {"value": "40"})
    before = home.orch._awake_until
    got = await home.type("zdanie próbne", lang)
    assert got == {"reply": home.said()[0], "intent": "volume_set", "handled": True, "lang": lang}
    assert reply in got["reply"] and "40" in got["reply"]
    assert home.orch._volume_pct == 40
    assert not list(inbox(home.rt).iterdir())
    # Nothing of the voice's bookkeeping: no training label, no open microphone.
    assert home.learnt == [] and home.orch._awake_until == before
    assert not home.orch._dialog_active() and home.orch._followup_task is None
    assert "zdanie" not in caplog.text and "volume_set" in caplog.text


async def test_the_same_command_by_voice_still_learns(home) -> None:
    home.orch._awake_until = asyncio.get_running_loop().time() + 60
    await home.orch._on_envelope("nlu", Envelope(
        topic="nlu.intent", source="blazend-nlu",
        data={"intent": "volume_set", "params": {"value": "40"}, "language": "pl",
              "transcript": "ustaw głośność na 40", "confidence": 0.95}))
    assert home.learnt == ["executed"] and len(home.said()) == 1


async def test_a_command_without_words_is_done(home) -> None:
    home.matches["stop"] = ("stop_talking", {})
    home.orch._radio.playing = True
    got = await home.type("stop")
    assert got["reply"] == "Zrobione." and got["handled"] and home.said() == []


async def test_a_command_that_does_nothing_says_so(home) -> None:
    home.matches |= {"stop": ("stop_talking", {}), "powtórz": ("repeat_last", {})}
    for text in ("stop", "powtórz"):
        got = await home.type(text)
        assert got["reply"] == "Nie było tu nic do zrobienia." and got["handled"] is False


async def test_what_the_orchestrator_says_itself_goes_back_too(home) -> None:
    home.matches["co gra"] = ("music_now_playing", {})
    got = await home.type("co gra")
    assert got["reply"] == home.said()[0] and got["intent"] == "music_now_playing"


async def test_a_call_answers_with_its_first_words(home) -> None:
    home.matches["zadzwoń do nikogo"] = ("call_peer", {})
    home.orch._resolve_peer = lambda _t: None
    got = await home.type("zadzwoń do nikogo")
    assert got["reply"] == home.orch._cues["call_unknown_peer"]


async def test_a_notice_spoken_meanwhile_is_not_the_answer(home) -> None:
    home.matches["co gra"] = ("music_now_playing", {})

    async def now_playing(lang: str) -> None:
        await asyncio.sleep(0.05)
        await home.orch._speak("Nic nie gra.", lang)

    home.orch._answer_now_playing = now_playing
    home.drop("co gra")
    home.orch._typed.poll(TIMEOUT_S)
    await home.orch._speak("Obiad!", "pl")
    await home.orch._typed.task
    assert home.said() == ["Obiad!", "Nic nie gra."]
    assert home.answer()["reply"] == "Nic nie gra."


async def test_a_language_the_node_does_not_speak(tmp_path) -> None:
    home = Home(tmp_path, "pl")
    home.matches["reboot"] = ("reboot", {})
    got = await home.type("reboot", "en")
    assert got["lang"] == "pl" and got["reply"] == "Czekam na potwierdzenie w domu."


async def test_a_failure_is_said_without_the_sentence(home, caplog) -> None:
    async def broken(text: str, lang: str) -> Envelope:
        raise RuntimeError(text)

    home.orch._typed._match = broken
    got = await home.type("sekretne zdanie", "en")
    assert got == {"reply": "I couldn't carry out that command.", "intent": None,
                   "handled": False, "lang": "en"}
    assert "sekretne" not in caplog.text


# -- confirmations ----------------------------------------------------------

@pytest.mark.parametrize(("lang", "waiting"), [
    ("pl", "Czekam na potwierdzenie w domu."), ("en", "Waiting for confirmation at home.")])
async def test_a_confirmation_is_asked_and_given_at_home(home, lang, waiting) -> None:
    home.matches |= {"restart": ("reboot", {}), "tak jest": ("apply_change", {}),
                     "nie": ("cancel_change", {})}
    got = await home.type("restart", lang)
    assert got == {"reply": waiting, "intent": "reboot", "handled": False, "lang": lang}
    assert len(home.said()) == 1 and home.dispatcher.awaits_confirmation
    # Whoever typed the command cannot type its confirmation as well …
    assert (await home.type("tak jest", lang))["reply"] == waiting
    assert home.dispatcher.awaits_confirmation and len(home.said()) == 1
    # … but may take it back.
    assert (await home.type("nie", lang))["handled"]
    assert not home.dispatcher.awaits_confirmation


@pytest.mark.parametrize("intent", ["wake_ack", "proxy_answer", "call_accept", "call_reject"])
async def test_a_typed_yes_answers_no_question(home, monkeypatch, intent) -> None:
    async def never(_env: Envelope) -> bool:
        raise AssertionError("a typed sentence reached a program's question")

    monkeypatch.setattr(home.orch, "_answer_owner_question", never)
    home.matches["tak"] = (intent, {})
    got = await home.type("tak")
    assert got["handled"] is False and "głosem w domu" in got["reply"]


# -- an open question -------------------------------------------------------

async def test_a_miss_goes_to_the_brain_and_its_reply_comes_back(home) -> None:
    home.drop("opowiedz coś")
    _, _ = await asyncio.gather(home.poll(), home.brain_says(
        action="chat", text="Dawno temu…", awaits_reply=True))
    assert home.answer() == {"reply": "Dawno temu…", "intent": None, "handled": True, "lang": "pl"}
    [asked] = home.asked()
    assert asked["transcript"] == "opowiedz coś" and asked["speaker_owner"] is True
    # blazend-tts has the text; the speaker is up; the room is not listened to.
    assert home.orch._speak_until > 0 and home.orch._followup_task is None
    assert home.learnt == []


async def test_a_command_the_brain_recognised_runs(home) -> None:
    home.drop("zrób na czterdzieści")
    await asyncio.gather(home.poll(), home.brain_says(
        "nlu.intent", intent="volume_set", params={"value": "40"}, route="rag",
        transcript="zrób na czterdzieści", confidence=1.0, speaker_owner=True))
    got = home.answer()
    assert got["intent"] == "volume_set" and home.orch._volume_pct == 40


async def test_not_understood_is_no_training_example(home) -> None:
    home.drop("bla")
    await asyncio.gather(home.poll(), home.brain_says(
        action="not_understood", text="", payload={"transcript": "bla"}))
    got = home.answer()
    assert got["handled"] is False and got["reply"].startswith("Nie zrozumia")
    assert home.said() == [home.orch._cues["not_understood"]]
    assert home.learnt == [] and home.orch._miss_count == 0


async def test_a_late_reply_opens_no_conversation(home) -> None:
    await home.orch._on_envelope("brain", Envelope(
        topic="brain.reply", source="blazend-brain",
        data={"request_id": "text-gone", "language": "pl", "action": "chat", "text": "Późno."}))
    assert home.orch._followup_task is None and home.learnt == []


async def test_another_request_id_is_not_ours(home) -> None:
    env = Envelope(topic="brain.reply", source="blazend-brain",
                   data={"request_id": "mind-1", "text": "x"})
    assert home.orch._typed.takes(env) is False


# -- waiting its turn -------------------------------------------------------

def _ringing(o: Orchestrator) -> None:
    o._call_incoming = {"id": "1", "from": "x", "until": 0.0}


def _in_call(o: Orchestrator) -> None:
    (o._runtime_dir / "call-active").touch()


def _question(o: Orchestrator) -> None:
    o._answers.turn = Turn(ref="q", session="", lang="pl")


def _confirming(o: Orchestrator) -> None:
    o._confirm_pending = {"data": {}, "lang": "pl", "until": 0.0}


def _followup(o: Orchestrator) -> None:
    o._followup_until = asyncio.get_running_loop().time() + 60


def _dictating(o: Orchestrator) -> None:
    o._memo_stage = "title"
    o._dialog_until = asyncio.get_running_loop().time() + 60


@pytest.mark.parametrize("occupy", [
    _ringing, _in_call, _question, _confirming, _followup, _dictating])
async def test_a_command_waits_while_the_room_is_busy(home, occupy) -> None:
    home.matches["stop"] = ("stop_talking", {})
    occupy(home.orch)
    f = home.drop("stop")
    await home.poll()
    # Left in the spool, where its sender can still withdraw it.
    assert f.exists() and home.orch._typed.task is None
    home.orch._call_incoming = home.orch._answers.turn = home.orch._confirm_pending = None
    home.orch._followup_until = 0.0
    home.orch._memo_stage = None
    (home.rt / "call-active").unlink(missing_ok=True)
    await home.poll()
    assert not f.exists() and home.answer()["intent"] == "stop_talking"


async def test_one_at_a_time_in_order(home) -> None:
    home.matches |= {"a": ("volume_set", {"value": "40"}), "b": ("volume_set", {"value": "60"})}
    second = home.drop("b", item="2")
    home.drop("a", item="1")
    home.orch._typed.poll(TIMEOUT_S)
    home.orch._typed.poll(TIMEOUT_S)
    assert second.exists()
    await home.orch._typed.task
    assert "40" in home.answer("1")["reply"]
    await home.poll()
    assert "60" in home.answer("2")["reply"]


async def test_a_stale_request_is_dropped_unread(home, monkeypatch) -> None:
    home.matches["stop"] = ("stop_talking", {})
    f = home.drop("stop", age=TIMEOUT_S + 1)
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: pytest.fail("read"))
    await home.poll()
    assert not f.exists() and home.orch._typed.task is None


async def test_a_backdated_or_broken_request_does_not_run(home) -> None:
    put(inbox(home.rt), "1", {"id": "1", "text": "stop", "lang": "pl", "ts": 1.0})
    put(inbox(home.rt), "2", {"id": "2"})
    (inbox(home.rt) / "3.json").write_text("{")
    await home.poll()
    assert home.orch._typed.task is None and not list(inbox(home.rt).iterdir())


async def test_an_answer_past_the_deadline_is_not_left_behind(home) -> None:
    home.drop("opowiedz coś", age=TIMEOUT_S - 0.2)
    home.orch._typed.poll(TIMEOUT_S)
    await asyncio.sleep(0.3)
    await home.brain_says(action="chat", text="Już.")
    await home.orch._typed.task
    assert home.orch._speak_until > 0  # she still says it at home
    assert not list(outbox(home.rt).iterdir())


async def test_a_node_whose_door_is_off_does_not_watch(home) -> None:
    f = home.drop("stop")
    await asyncio.wait_for(home.orch._typed.channel(), 1)
    assert f.exists()


def test_the_trigger_file_is_the_sites(tmp_path, monkeypatch) -> None:
    roots = [tmp_path / "defaults", tmp_path / "site"]
    for root in roots:
        (root / "intents").mkdir(parents=True)
        (root / "intents/system.yaml").write_text("intents: []")
    (roots[1] / "overrides").mkdir()
    (roots[1] / "overrides/voice.yaml").write_text("audio: {}")
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", os.pathsep.join(map(str, roots)))
    assert text_commands._intents_file() == roots[1] / "intents/system.yaml"
