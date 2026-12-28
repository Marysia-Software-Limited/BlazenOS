"""Tier 0 — uncertain-action confirmation dialog (2026-09-08): the answer
classifier, the confirmable-intent gate and the pending-resolution flow
(confirmed / denied / emotional / corrected / babble)."""

from __future__ import annotations

import asyncio
import types
from pathlib import Path

import pytest

from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import (
    Orchestrator,
    classify_confirmation,
)
from blazend.ipc import Envelope

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path))


@pytest.mark.parametrize(("said", "outcome"), [
    ("tak", "confirmed"), ("Tak, potwierdzam!", "confirmed"), ("zgadza się", "confirmed"),
    ("nie", "denied"), ("Nie, anuluj.", "denied"),
    ("zamknij się", "emotional"), ("spierdalaj", "emotional"),
    ("włącz radiową Trójkę", "other"), ("no i wtedy pojechaliśmy nad morze", "other"),
])
def test_classify_confirmation(said, outcome):
    assert classify_confirmation(said) == outcome


def test_confirmable_gate():
    stub = types.SimpleNamespace(
        _speaker_allow_any=frozenset({"stop_talking", "volume_up"}))
    ok = Orchestrator._confirmable
    assert ok(stub, "radio_play")
    assert ok(stub, "add_reminder")
    assert not ok(stub, "volume_up")  # any-voice safety set acts instantly
    assert not ok(stub, "wake_ack")
    assert not ok(stub, "voice_learn")  # dialog openers manage themselves


def _pending_stub(tmp_path) -> types.SimpleNamespace:
    stub = types.SimpleNamespace(
        _confirm_pending={
            "data": {"intent": "radio_play", "transcript": "włącz trójkę",
                     "language": "pl", "confidence": 0.55},
            "lang": "pl",
            "until": 1e12,  # far future — never stale in tests
        },
        _runtime_dir=tmp_path,
        spoken=[], learned=[], executed=[],
    )
    stub._clear_confirmation = (
        lambda: Orchestrator._clear_confirmation(stub))

    async def speak(text, lang=None):
        stub.spoken.append(text)

    stub._speak = speak
    stub._learn_event = (
        lambda outcome, text, data, corrected=None:
        stub.learned.append((outcome, corrected)))

    async def on_env(peer, env):
        stub.executed.append(env.data)

    stub._on_envelope = on_env
    return stub


def _miss(text: str) -> Envelope:
    return Envelope(topic="nlu.miss", source="blazend-nlu",
                    data={"transcript": text, "language": "pl"})


def _intent(name: str, text: str) -> Envelope:
    return Envelope(topic="nlu.intent", source="blazend-nlu",
                    data={"intent": name, "transcript": text, "language": "pl"})


@pytest.mark.parametrize("env", [
    _miss("tak"),
    _intent("wake_ack", "tak"),  # how a bare "tak" arrives from the router
], ids=["miss", "wake_ack"])
def test_confirmed_executes_stored_intent(tmp_path, env):
    stub = _pending_stub(tmp_path)
    ok = asyncio.run(Orchestrator._resolve_confirmation(stub, env))
    assert ok and stub._confirm_pending is None
    assert [e["intent"] for e in stub.executed] == ["radio_play"]
    assert stub.executed[0]["confidence"] == 1.0  # human-confirmed
    assert ("confirmed", None) in stub.learned


@pytest.mark.parametrize(("said", "outcome", "spoken"), [
    ("nie", "denied", ""),                   # "Wycofuję."
    ("zamknij się", "emotional", "rzepraszam"),
    ("no i wtedy pojechaliśmy nad morze", "unconfirmed", None),  # babble: silent cancel
])
def test_anything_but_yes_cancels(tmp_path, said, outcome, spoken):
    stub = _pending_stub(tmp_path)
    ok = asyncio.run(Orchestrator._resolve_confirmation(stub, _miss(said)))
    assert ok and not stub.executed and stub._confirm_pending is None
    assert (outcome, None) in stub.learned
    if spoken is None:
        assert not stub.spoken
    else:
        assert any(spoken in s for s in stub.spoken)


def test_corrected_command_falls_through(tmp_path):
    stub = _pending_stub(tmp_path)
    ok = asyncio.run(Orchestrator._resolve_confirmation(
        stub, _intent("radio_play", "włącz dwójkę")))
    assert not ok  # caller processes the NEW command normally
    assert stub._confirm_pending is None
    assert ("corrected", "włącz dwójkę") in stub.learned


def _ask_stub(tmp_path) -> types.SimpleNamespace:
    stub = types.SimpleNamespace(
        _confirm_conf=0.62,
        _confirm_skip=frozenset({"weather_query", "sport_brief", "what_time"}),
        _confirm_skip_owner=frozenset({"radio_play", "music_play"}),
        _confirm_pending=None,
        _runtime_dir=tmp_path,
        _followup_task=None,
        _speaker_allow_any=frozenset(),
        spoken=[],
    )
    stub._confirmable = lambda intent: Orchestrator._confirmable(stub, intent)

    async def speak(text, lang=None):  # noqa: ANN001
        stub.spoken.append(text)

    async def arm_followup():
        return None

    stub._speak = speak
    stub._arm_followup = arm_followup
    return stub


def _unsure(intent: str, transcript: str, conf: float, owner: bool | None) -> Envelope:
    data = {"intent": intent, "transcript": transcript, "language": "pl", "confidence": conf}
    if owner is not None:
        data.update({"speaker_owner": owner, "speaker_sim": 0.41})
    return Envelope(topic="nlu.intent", source="nlu", data=data)


@pytest.mark.parametrize(("intent", "transcript", "conf", "owner", "asks"), [
    # jessica-ts events.jsonl 2026-09..11: every correctly heard command of
    # Błazen's (conf 0.52-0.61 on whisper-small) died as `unconfirmed`. A spoken
    # read-only answer addressed by name just runs.
    ("weather_query", "Dżesika, jak pogoda?", 0.55, None, False),
    ("weather_query", "Jessica, jak sport?", 0.55, None, False),
    ("weather_query", "Dziecika, jak pogoda?", 0.55, None, False),
    # No name in the transcript = no evidence the turn was for Jessica
    # (TV "…więc pogoda…" after a false wake) — keep the dialog.
    ("weather_query", "jaka jutro pogoda", 0.55, None, True),
    # Actions keep the dialog whatever the transcript says.
    ("radio_play", "Dżesika, włącz trójkę", 0.55, None, True),
    # Live 2026-12-20 19:17: "Dżesika, puść trójkę." conf 0.59, owner — the
    # dialog that followed lost the command under TV noise. Play just runs…
    ("radio_play", "Dżesika, puść trójkę.", 0.59, True, False),
    ("radio_play", "puść trójkę", 0.59, True, True),            # …not without the wake word
    ("radio_play", "Dżesika, puść trójkę", 0.59, False, True),  # …nor in another voice
    # …and no other action does, even in the owner's voice.
    ("add_reminder", "Dżesika, przypomnij o leku", 0.5, True, True),
])
def test_when_an_unsure_command_asks_first(tmp_path, intent, transcript, conf, owner, asks):
    stub = _ask_stub(tmp_path)
    deferred = asyncio.run(Orchestrator._maybe_ask_confirmation(
        stub, _unsure(intent, transcript, conf, owner)))
    assert deferred is asks
    assert (stub._confirm_pending is not None) is asks and bool(stub.spoken) is asks


def test_shipped_confirm_skip_list_is_read_only():
    """The shipped list may only name spoken read-only intents — never an
    action (mutate / media / call / memory write)."""
    import yaml

    cfg = yaml.safe_load((REPO / "configs" / "asr.yaml").read_text(encoding="utf-8"))
    intents = {
        i["name"]: i for i in yaml.safe_load(
            (REPO / "configs" / "intents" / "system.yaml").read_text(encoding="utf-8")
        )["intents"]
    }
    read_only_tools = {
        "clock.time", "clock.date", "weather.query", "rain.forecast",
        "news.sport", "news.brief", "help.commands", "context.recall",
        "context.recall_reminders", "audiobooks.list", "context.memory_stats",
    }
    for name in cfg["confirm_skip_with_wake"]:
        intent = intents[name]
        assert intent["action"] == "say" or intent.get("tool") in read_only_tools, name


def test_shipped_owner_skip_list_is_play_only():
    import yaml

    cfg = yaml.safe_load((REPO / "configs" / "asr.yaml").read_text(encoding="utf-8"))
    names = {i["name"] for i in yaml.safe_load(
        (REPO / "configs" / "intents" / "system.yaml").read_text(encoding="utf-8")
    )["intents"]}
    skip = set(cfg["confirm_skip_with_wake_owner"])
    assert skip <= names
    assert all("play" in n or "resume" in n for n in skip)


@pytest.mark.parametrize(("env", "answer"), [
    (_miss("Potwierdzam"), True),
    (_miss("nie"), True),
    (_intent("wake_ack", "tak"), True),
    (_intent("radio_play", "włącz dwójkę"), False),  # a new command: voice-checked
    (_miss("no i wtedy pojechaliśmy"), False),
])
def test_confirm_answer_is_exempt_from_the_voice_check(tmp_path, env, answer):
    stub = _pending_stub(tmp_path)
    assert Orchestrator._is_confirm_answer(stub, env) is answer
    stub._confirm_pending = None
    assert Orchestrator._is_confirm_answer(stub, env) is False
