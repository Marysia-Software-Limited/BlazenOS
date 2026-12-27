"""The answer window (docs/23-OWNER-NOTICES.md §3.1): after a spoken question the
owner's next utterance is an answer. The gate is a fake here, except in the last
tests, which run the adapter over the installed llm_gate. Synthetic sentences only.
"""
from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path
from typing import Any

import pytest

from blazend.domains.systems.adapters.rpi5.orchestrator import answer_window
from blazend.domains.systems.adapters.rpi5.orchestrator.owner_dialog import (
    LlmGateDialog,
    OwnerDialog,
    Say,
    Verdict,
    is_later,
    is_stop,
)
from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import Orchestrator
from blazend.events import Envelope

REPO = Path(__file__).resolve().parents[3]


class FakeDialog:
    """A gate that replies from a script and remembers what it was told."""

    def __init__(self, *verdicts: Verdict, farewell: Say | None = None) -> None:
        self.verdicts = list(verdicts)
        self.farewell = farewell
        self.heard: list[tuple[str, str]] = []
        self.released: list[tuple[str, str]] = []
        self.said: list[str] = []

    def pending_question(self) -> dict[str, Any] | None:
        return {"id": "q-pending", "session": None, "form": {"type": "text"}}

    def interpret_answer(self, transcript: str, ref: str, *,
                         timeout_s: float | None = None) -> Verdict:
        self.heard.append((transcript, ref))
        return self.verdicts.pop(0)

    def release(self, ref: str, reason: str) -> Say | None:
        self.released.append((ref, reason))
        return self.farewell

    def spoken(self, item_id: str) -> None:
        self.said.append(item_id)


_typed: OwnerDialog = FakeDialog()  # mypy: the fake keeps to the protocol


class Room:
    """An orchestrator with a speaker that only takes notes."""

    def __init__(self, tmp_path: Path, dialog: OwnerDialog) -> None:
        self.rt = tmp_path
        self.spool = tmp_path / "announce"
        self.spool.mkdir(exist_ok=True)
        self.orch = orch = Orchestrator(peers=(), runtime_dir_=tmp_path)
        orch._radio = types.SimpleNamespace(playing=False)  # type: ignore[assignment]
        orch._answers.dialog = dialog
        self.spoken: list[str] = []
        self.published: list[Envelope] = []
        self.dispatched: list[str] = []
        self.blips = 0

        async def speak(text: str, lang: str = "pl") -> None:
            self.spoken.append(text)

        async def nothing(*_a: Any, **_kw: Any) -> None:
            return None

        async def blip() -> None:
            self.blips += 1

        async def publish(env: Envelope) -> None:
            self.published.append(env)

        def dispatch(env: Envelope) -> None:
            self.dispatched.append(str(env.data["intent"]))

        orch._speak = speak  # type: ignore[method-assign]
        orch._wait_speech_done = nothing  # type: ignore[method-assign]
        orch._play_wake_beep = nothing  # type: ignore[method-assign]
        orch._set_volume = nothing  # type: ignore[method-assign]
        orch._notify_foreign_voice = blip  # type: ignore[method-assign]
        orch._publisher.publish = publish  # type: ignore[method-assign]
        orch._dispatch_intent = dispatch  # type: ignore[assignment,method-assign]
        orch._learn_event = lambda *_a, **_kw: None  # type: ignore[method-assign]

    async def drop(self, name: str, **item: Any) -> None:
        (self.spool / name).write_text(json.dumps(item), encoding="utf-8")
        await self.poll()

    async def poll(self) -> None:
        await self.orch._process_announcements(self.spool)

    async def ask(self, text: str = "O której zacząć?", **extra: Any) -> None:
        await self.drop("q.json", **{"text": text, "lang": "pl", "priority": "high",
                                     "expects": "answer", "question": "q1", **extra})

    async def hear(self, text: str, intent: str = "", **extra: Any) -> None:
        self._capture_taken()
        data: dict[str, Any] = {"transcript": text, "language": "pl", **extra}
        if intent:
            data |= {"intent": intent, "params": {}}
        await self.orch._on_envelope("nlu", Envelope(
            topic="nlu.intent" if intent else "nlu.miss", source="blazend-nlu", data=data))
        if (task := self.orch._answers._task) is not None:
            await task

    async def silence(self, message: str = "follow-up window empty") -> None:
        self._capture_taken()
        await self.orch._on_envelope("asr", Envelope(
            topic="error", source="blazend-asr",
            data={"code": "asr.followup_empty", "message": message}))

    def _capture_taken(self) -> None:
        """The recogniser removes the marker when it starts a capture."""
        (self.rt / "followup-capture-hot").unlink(missing_ok=True)

    @property
    def listening(self) -> bool:
        turn = self.orch._answers.turn
        return (turn is not None and turn.phase == "listening"
                and (self.rt / "followup-capture-hot").exists())

    @property
    def closed(self) -> bool:
        return self.orch._answers.turn is None and not self.orch._dialog_active()

    def handed_back(self) -> list[str]:
        return [e.data["transcript"] for e in self.published if e.topic == "nlu.miss"]


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Owner notices on, runtime and state under tmp."""
    d = tmp_path / "site"
    d.mkdir()
    (d / "notify.yaml").write_text("enabled: true\n", encoding="utf-8")
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", f"{REPO / 'configs'}:{d}")
    monkeypatch.setenv("BLAZEN_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "state" / "data"))
    monkeypatch.setattr(answer_window, "_BRAIN_GATE_LINGER_S", 0.0)
    return d


async def test_a_free_answer_is_taken_whole(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(Verdict("ok", "Zapisałam: ósma rano."))
    room = Room(tmp_path, gate)
    await room.ask()
    assert room.listening and (tmp_path / "answer-pending").exists()
    assert gate.said == ["q.json"]
    await room.hear("Najlepiej jutro o ósmej rano")
    assert gate.heard == [("Najlepiej jutro o ósmej rano", "q1")]
    assert room.spoken == ["O której zacząć?", "Zapisałam: ósma rano."]
    assert room.closed and gate.released == [] and room.handed_back() == []
    await asyncio.sleep(0.01)
    assert not (tmp_path / "answer-pending").exists()


async def test_the_items_own_id_is_reported_as_spoken(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog()
    room = Room(tmp_path, gate)
    await room.drop("a.json", text="Indeks gotowy.", id="itm-1")
    await room.drop("b.json", text="Wracamy do pytania.", lead_in=True, expects="answer")
    await room.drop("c.json", text="")
    assert gate.said == ["itm-1", "b.json", "c.json"]
    assert room.spoken == ["Indeks gotowy.", "Wracamy do pytania."] and room.closed


async def test_the_pending_question_is_used_when_the_item_names_none(
        site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(Verdict("ok"))
    room = Room(tmp_path, gate)
    await room.ask(question="")
    await room.hear("w piątek")
    assert gate.heard == [("w piątek", "q-pending")] and room.closed


async def test_retry_then_ok(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(Verdict("retry", "Podaj godzinę.", done=False),
                      Verdict("retry", "Dziewiąta — tak?", done=False, item="q1-again"),
                      Verdict("retry", None, done=False), Verdict("ok", "Dziękuję."))
    room = Room(tmp_path, gate)
    await room.ask()
    await room.hear("no nie wiem")
    assert room.listening and room.spoken[-1] == "Podaj godzinę."
    assert gate.said == ["q.json", "q1"]  # the retry sentence is reported too
    await room.hear("o dziewiątej")  # the gate confirms a date before storing it
    assert room.listening and gate.said[-1] == "q1-again"  # its own id wins
    await room.hear("hm")
    assert room.listening and gate.said[-1] == "q1"  # even with nothing to say
    await room.hear("tak", "wake_ack")
    assert room.spoken[-1] == "Dziękuję." and room.closed
    assert len(gate.said) == 4  # the closing sentence is not reported


async def test_two_retries_then_no_answer(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(Verdict("retry", "Jeszcze raz.", done=False),
                      Verdict("retry", "Jeszcze raz.", done=False),
                      Verdict("no_answer", "Zostawiam to bez odpowiedzi."))
    room = Room(tmp_path, gate)
    await room.ask()
    for said in ("hm", "hm hm", "eee"):
        await room.hear(said)
    assert room.spoken[-1] == "Zostawiam to bez odpowiedzi." and room.closed


async def test_endless_retries_stop_at_the_local_cap(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(*[Verdict("retry", "Jeszcze raz.", done=False)] * 9)
    room = Room(tmp_path, gate)
    await room.ask()
    for _ in range(7):
        await room.hear("hm")
    assert room.closed and len(gate.heard) == 7
    assert room.spoken.count("Jeszcze raz.") == 6
    assert gate.released == [("q1", "error")]
    assert room.spoken[-1] == "Nie mam potwierdzenia, że odpowiedź dotarła."


async def test_saying_a_value_back_is_no_failed_try(site: Path, tmp_path: Path) -> None:
    again = Verdict("retry", "Jeszcze raz.", done=False, item="q1.x")
    back = Verdict("retry", "Siódma. Czy to się zgadza?", done=False, item="q1.y",
                   confirm=True)
    gate = FakeDialog(*[again] * 5, back, *[again] * 5, back, Verdict("ok", "Zapisane."))
    room = Room(tmp_path, gate)
    await room.ask()
    for _ in range(13):
        await room.hear("hm")
    assert room.closed and gate.released == [] and room.spoken[-1] == "Zapisane."
    assert gate.said[-2:] == ["q1.x", "q1.y"]  # the gate's own ids, passed back as they came


@pytest.mark.parametrize("said", ["Później.", "Dżesika, później"])
async def test_later_is_the_gates_word(site: Path, tmp_path: Path, said: str) -> None:
    gate = FakeDialog(Verdict("later", "Wrócę do tego."))
    room = Room(tmp_path, gate)
    await room.ask()
    await room.hear(said, "proxy_answer")
    assert room.spoken[-1] == "Wrócę do tego." and room.closed and gate.released == []


async def test_later_gets_the_owner_out_even_if_the_gate_insists(
        site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(Verdict("retry", "Podaj godzinę.", done=False))
    room = Room(tmp_path, gate)
    await room.ask()
    await room.hear("później", "proxy_answer")
    assert room.closed and gate.released == [("q1", "stop")]
    assert room.spoken[-1] == "Dobrze, pytanie poczeka."


@pytest.mark.parametrize(("said", "intent"), [
    ("Stop!", "stop_talking"), ("Dżesika, przestań.", "radio_stop"),
    ("anuluj", "stop_talking"), ("cancel", "stop_talking")])
async def test_stop_releases_the_session(
        site: Path, tmp_path: Path, said: str, intent: str) -> None:
    gate = FakeDialog(farewell=Say("Kończymy."))
    room = Room(tmp_path, gate)
    await room.ask(session="s1")
    await room.hear(said, intent)
    assert gate.heard == [] and gate.released == [("s1", "stop")]
    assert room.closed and room.spoken[-1] == "Kończymy." and room.dispatched == []


async def test_stop_while_she_is_still_asking(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(farewell=Say("Kończymy."))
    room = Room(tmp_path, gate)

    async def stop_during_speech() -> None:
        room.orch._wait_speech_done = _nothing  # type: ignore[method-assign]
        room.orch._awake_until = asyncio.get_running_loop().time() + 5
        await room.hear("stop", "stop_talking")  # from the wake-less stop sentinel

    room.orch._wait_speech_done = stop_during_speech  # type: ignore[method-assign]
    await room.ask(session="s1")
    assert room.dispatched == ["stop_talking"]  # the ordinary stop ran as well
    assert gate.released == [("s1", "stop")] and room.spoken[-1] == "Kończymy."
    assert room.closed and not (tmp_path / "followup-capture-hot").exists()


async def test_stop_while_she_asks_again_tells_the_gate_nothing_was_said(
        site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(Verdict("retry", "Nie zrozumiałam, powtórz."),
                      farewell=Say("Kończymy."))
    room = Room(tmp_path, gate)
    await room.ask()
    said_before = list(gate.said)

    async def stop_during_speech() -> None:
        room.orch._wait_speech_done = _nothing  # type: ignore[method-assign]
        room.orch._awake_until = asyncio.get_running_loop().time() + 5
        await room.orch._on_envelope("nlu", Envelope(
            topic="nlu.intent", source="blazend-nlu",
            data={"transcript": "stop", "language": "pl",
                  "intent": "stop_talking", "params": {}}))

    room.orch._wait_speech_done = stop_during_speech  # type: ignore[method-assign]
    await room.hear("yyy")  # awaits the task that asks again
    assert gate.released == [("q1", "stop")] and room.closed
    assert gate.said == said_before  # a released question opens no new window
    assert room.spoken[-1] == "Kończymy."


async def _nothing() -> None:
    return None


async def test_a_command_like_sentence_is_an_answer_inside_and_a_command_outside(
        site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(Verdict("ok"))
    room = Room(tmp_path, gate)
    await room.ask("Co mam zrobić o siódmej?")
    await room.hear("włącz radio", "radio_play", confidence=0.95)
    assert gate.heard == [("włącz radio", "q1")] and room.dispatched == []
    room.orch._awake_until = asyncio.get_running_loop().time() + 5
    await room.hear("włącz radio", "radio_play", confidence=0.95)
    assert len(gate.heard) == 1 and room.dispatched == ["radio_play"]


async def test_not_an_answer_runs_as_a_command(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(Verdict("not_answer"), Verdict("not_answer"))
    room = Room(tmp_path, gate)
    await room.ask()
    room.orch._awake_until = 0.0  # the window opened the conversation, not the wake word
    await room.hear("która godzina", "time_query", confidence=0.95)
    assert room.dispatched == ["time_query"] and room.closed
    await room.ask()
    await room.hear("opowiedz mi o kotach")  # no fast-path match → back to the brain
    assert room.handed_back() == ["opowiedz mi o kotach"] and room.closed
    assert gate.released == []  # the question stays open


async def test_a_session_goes_on_without_the_wake_word(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(Verdict("ok", "A na jak długo?", done=False),
                      Verdict("ok", None, done=False),
                      Verdict("ok", "Gotowe.", done=True))
    room = Room(tmp_path, gate)
    await room.ask(session="s1")
    await room.hear("jutro")
    assert room.listening and room.orch._dialog_active()  # wake suppressed meanwhile
    await room.hear("na godzinę")
    assert room.listening
    await room.hear("to wszystko")
    assert [ref for _t, ref in gate.heard] == ["q1", "s1", "s1"]
    assert room.spoken == ["O której zacząć?", "A na jak długo?", "Gotowe."] and room.closed


async def test_only_a_high_interrupt_cuts_into_the_window(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(Verdict("ok"))
    room = Room(tmp_path, gate)
    await room.ask()
    room._capture_taken()  # the recogniser is recording
    await room.drop("a-plain.json", text="Zwykła wiadomość.", priority="high")
    await room.drop("b-low.json", text="Cicha wiadomość.", priority="low", interrupt=True)
    assert len(room.spoken) == 1 and room.orch._answers.turn is not None
    await room.drop("c-alarm.json", text="Alarm!", priority="high", interrupt=True)
    assert room.spoken[1] == "Alarm!" and room.closed
    assert gate.heard == [] and gate.released == []  # nobody answered for the owner
    # What the interrupted capture caught (her own voice) goes nowhere.
    await room.hear("alarm")
    assert gate.heard == [] and room.handed_back() == []
    await room.poll()
    assert room.spoken[2:] == ["Zwykła wiadomość.", "Cicha wiadomość."]
    await room.ask()  # the gate asks again
    await room.hear("o ósmej")
    assert gate.heard == [("o ósmej", "q1")]


async def test_silence_is_released_once_after_the_window(
        site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(farewell=Say("Zapytam później."))
    room = Room(tmp_path, gate)
    await room.ask(session="s1")
    await room.silence()
    assert room.listening and gate.released == []  # still time: one capture is shorter
    turn = room.orch._answers.turn
    assert turn is not None
    turn.deadline = 0.0
    await room.silence()
    assert gate.released == [("s1", "silence")] and room.spoken[-1] == "Zapytam później."
    assert room.closed and gate.heard == []  # silence is never sent as an answer
    await room.silence()
    assert len(gate.released) == 1


async def test_silence_with_an_old_gate_just_closes(old_gate: Any, tmp_path: Path) -> None:
    room = Room(tmp_path, LlmGateDialog(lambda: "pl"))
    q = old_gate.ask("Wdrożyć bramkę?")["id"]
    for f in room.spool.glob("*.json"):
        f.unlink()
    await room.ask("Wdrożyć bramkę?", question=q)
    turn = room.orch._answers.turn
    assert turn is not None
    turn.deadline = 0.0
    await room.silence()
    assert room.closed and room.spoken == ["Wdrożyć bramkę?"]
    assert old_gate.get_question(q)["status"] == "open"


async def test_a_dead_recogniser_does_not_hold_the_window(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog()
    room = Room(tmp_path, gate)
    await room.ask()
    turn = room.orch._answers.turn
    assert turn is not None
    turn.deadline = asyncio.get_running_loop().time() - answer_window._CAPTURE_GRACE_S - 1
    await room.poll()
    assert room.closed and gate.released == [("q1", "silence")]


async def test_another_voice_does_not_answer(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(Verdict("ok"))
    room = Room(tmp_path, gate)
    await room.ask()
    await room.silence("foreign voice in follow-up")  # what the recogniser reports
    await room.hear("tak", "wake_ack", speaker_owner=False)
    assert gate.heard == [] and room.blips == 2 and room.listening
    await room.hear("tak", "wake_ack", speaker_owner=True)
    assert gate.heard == [("tak", "q1")]


async def test_a_failing_gate_is_said_aloud(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog()  # an empty script raises
    room = Room(tmp_path, gate)
    await room.ask()
    await room.hear("jutro")
    assert room.closed and gate.released == [("q1", "error")]
    assert room.spoken[-1] == "Nie mam potwierdzenia, że odpowiedź dotarła."


async def test_a_question_waits_for_another_dialog(site: Path, tmp_path: Path) -> None:
    room = Room(tmp_path, FakeDialog())
    room.orch._memo_stage = "title"
    room.orch._dialog_until = asyncio.get_running_loop().time() + 60
    await room.ask()
    assert room.spoken == [] and (room.spool / "q.json").exists()
    room.orch._memo_stage = None
    await room.poll()
    assert room.listening


async def test_a_ring_ends_the_window(site: Path, tmp_path: Path) -> None:
    gate = FakeDialog(farewell=Say("nie mów tego"))
    room = Room(tmp_path, gate)
    await room.ask()
    room.orch._call_incoming = {"id": "x", "from": "Ola", "until": 10**9}
    await room.poll()
    assert room.closed and gate.released == [("q1", "error")] and len(room.spoken) == 1


async def test_no_window_when_voice_answers_are_off(site: Path, tmp_path: Path) -> None:
    (site / "notify.yaml").write_text(
        "enabled: true\nquestions:\n  voice_answers: false\n", encoding="utf-8")
    room = Room(tmp_path, FakeDialog())
    await room.ask()
    assert room.spoken == ["O której zacząć?"] and room.closed


def test_escape_words_only_as_the_whole_utterance() -> None:
    for t in ("stop", "Dżesika, stop!", "Przestań.", "zamknij się", "Jessica, cancel"):
        assert is_stop(t), t
    for t in ("nie przestań wysyłać", "stop dopiero jutro", "wyłącz", "nie", ""):
        assert not is_stop(t), t
    assert is_later("Nie teraz") and is_later("not now") and not is_later("później niż w piątek")


# -- the adapter over the installed llm_gate ----------------------------------------


@pytest.fixture
def old_gate(site: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """llm_gate as it was before interpret_answer / release / spoken."""
    from llm_gate.owner import notify

    for name in ("interpret_answer", "release", "spoken"):
        monkeypatch.delattr(notify, name, raising=False)
    return notify


async def test_an_old_gate_opens_no_window_and_answers_as_today(
        old_gate: Any, tmp_path: Path) -> None:
    room = Room(tmp_path, LlmGateDialog(lambda: "pl"))
    q = old_gate.ask("Wdrożyć bramkę?")
    for f in room.spool.glob("*.json"):  # the old gate wrote no `expects`
        item = json.loads(f.read_text(encoding="utf-8"))
        item.pop("expects", None)
        f.write_text(json.dumps(item), encoding="utf-8")
    await room.poll()
    assert len(room.spoken) == 1 and room.closed  # no `expects` → the wake word, as before
    room.orch._awake_until = asyncio.get_running_loop().time() + 5
    await room.hear("Dżesika, tak", "wake_ack")
    assert old_gate.get_question(q["id"])["answer"] == "yes"
    assert room.spoken[-1] == "Przekazuję odpowiedź: tak."


async def test_an_old_gate_behind_the_protocol(old_gate: Any) -> None:
    dialog = LlmGateDialog(lambda: "pl")
    q = old_gate.ask("Co dalej?", ["ponów", "wycofaj"])["id"]
    assert dialog.interpret_answer("włącz radio", q).status == "not_answer"
    assert dialog.interpret_answer("później", q) == Verdict(
        "later", "Dobrze, pytanie poczeka.", "pl")
    assert old_gate.get_question(q)["status"] == "open"
    assert dialog.interpret_answer("opcja druga", q) == Verdict(
        "ok", "Przekazuję odpowiedź: wycofaj.", "pl")
    assert dialog.interpret_answer("opcja druga", q).status == "cancel"  # already answered
    only = old_gate.ask("Usunąć kopie?", cli_only=True)["id"]
    assert "przy komputerze" in (dialog.interpret_answer("tak", only).say or "")
    assert old_gate.get_question(only)["status"] == "open"
    assert dialog.release(q, "stop") is None
    dialog.spoken("x")


def test_a_new_gate_is_used_as_soon_as_it_is_there(
        old_gate: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []

    def interpret(transcript: str, ref: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        calls.append((transcript, ref, timeout_s))
        return {"status": "ok" if transcript else "bogus", "say": "Ile?", "lang": "pl",
                "done": False, "item": "q7"}

    def release(ref: str, reason: str) -> Any:
        return {"stop": {"say": "Koniec.", "lang": "pl"},
                "silence": {"say": None, "lang": "pl"}, "error": "Koniec."}[reason]

    monkeypatch.setattr(old_gate, "interpret_answer", interpret, raising=False)
    monkeypatch.setattr(old_gate, "release", release, raising=False)
    monkeypatch.setattr(old_gate, "spoken", calls.append, raising=False)
    dialog = LlmGateDialog(lambda: "pl")
    assert dialog.interpret_answer("dwa", "s1", timeout_s=3) == Verdict(
        "ok", "Ile?", "pl", False, "q7")
    assert dialog.interpret_answer("", "s1").status == "error"  # an unknown status
    dialog.spoken("itm")
    assert calls == [("dwa", "s1", 3), ("", "s1", None), "itm"]
    assert dialog.release("s1", "stop") == Say("Koniec.", "pl")
    assert dialog.release("s1", "silence") is None
    assert dialog.release("s1", "error") == Say("Koniec.")  # a bare sentence is fine
