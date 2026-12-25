"""Tier 0 — reminders whose words blazend-nlu has parsed (shared Rust core).

The params are the ones `enrich` in rpi5/ai-orchestrator/blazend-nlu/src/main.rs
puts on `nlu.intent`; its tests use the same shapes.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.dispatch import IntentDispatcher, SettingsStore
from blazend.domains.ai_orchestrator.adapters.rpi5.tools import SpokenReminder, Tools
from blazend.domains.context.adapters.rpi5.memory import MemoryStore
from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import Orchestrator
from blazend.events import Envelope

INTENTS = Path(__file__).resolve().parents[3] / "configs" / "intents" / "system.yaml"
TOMORROW = (datetime.now() + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)


def _iso(due: datetime) -> str:
    return due.strftime("%Y-%m-%dT%H:%M:%S")


@pytest.fixture
def tools(tmp_path) -> Tools:
    return Tools(memory=MemoryStore(tmp_path / "memory.json"))


def _add(t: Tools, subject: str, keys: str, due: datetime) -> str:
    res = t.run("context.add_reminder",
                {"text": "…", "due": _iso(due), "subject": subject, "keys": keys}, "pl")
    return str(res.payload["id"])


def _cancel(t: Tools, lang: str = "pl", **params: str) -> Any:
    return t.run("context.delete_reminder", {"text": "…", "subject": "", "keys": "", **params}, lang)


def _left(t: Tools) -> set[str]:
    return {r.text for r in t.memory.pending()}


# -- from the event to the store ----------------------------------------------
def test_intent_event_params_reach_the_stored_reminder(tmp_path) -> None:
    dispatcher = IntentDispatcher(yaml.safe_load(INTENTS.read_text(encoding="utf-8")), {},
                                  SettingsStore(tmp_path / "s.json"), enabled_langs=("pl", "en"))
    store = MemoryStore(tmp_path / "memory.json")
    dispatcher._tool_kit = Tools(memory=store)
    orch = Orchestrator(runtime_dir_=tmp_path, dispatcher=dispatcher)

    def say(intent: str, transcript: str, **params: str) -> str:
        reply = orch._dispatch_intent(Envelope(
            topic="nlu.intent", source="blazend-nlu",
            data={"intent": intent, "language": "pl", "transcript": transcript, "params": params}))
        assert reply is not None
        return str(reply.data["text"])

    text = say("add_reminder", "przypomnij mi jutro o ósmej o lekach", text="jutro o ósmej o lekach",
               due=_iso(TOMORROW), subject="o lekach", keys="lek")
    assert text == "Przypomnę Ci o 08:00: o lekach."
    [rem] = MemoryStore(tmp_path / "memory.json").pending()
    assert (rem.text, rem.due, rem.keys) == ("o lekach", TOMORROW.isoformat(), ["lek"])

    say("add_reminder", "przypomnij mi jutro o dziewiątej o herbacie", text="jutro o dziewiątej o herbacie",
        due=_iso(TOMORROW + timedelta(hours=1)), subject="o herbacie", keys="herbac")
    # Not the next upcoming one: the one that was named.
    text = say("reminder_delete", "usuń przypomnienie o herbatę", text=" o herbatę",
               subject="o herbatę", keys="herbac")
    assert text == "Skasowałam: 09:00 — o herbacie."
    assert [r.text for r in store.pending()] == ["o lekach"]


# -- adding -------------------------------------------------------------------
def test_elapsed_time_wins_over_due(tools) -> None:
    before = datetime.now()
    tools.run("context.add_reminder", {"text": "za 10 minut o herbacie", "due": "2020-01-01T00:00:00",
                                       "delay_s": "600", "subject": "o herbacie", "keys": "herbac"}, "pl")
    [rem] = tools.memory.pending()
    due = datetime.fromisoformat(rem.due)
    assert before + timedelta(seconds=599) < due < datetime.now() + timedelta(seconds=601)


def test_no_time_is_asked_for_even_when_timeparse_would_find_one(tools) -> None:
    # "dziś o 8", said at noon: the core refuses it, timeparse would take tomorrow.
    res = tools.run("context.add_reminder", {"text": "dziś o 0:00 o lekach", "subject": "dziś o 0:00 o lekach",
                                             "keys": "dzis lek"}, "pl")
    assert res.action == "wake" and not tools.memory.pending()


def test_an_alarm_without_a_subject_gets_its_label(tools) -> None:
    res = tools.run("context.add_reminder", {"text": "obudź mnie o siódmej", "due": _iso(TOMORROW),
                                             "subject": "", "keys": ""}, "pl")
    assert res.payload["category"] == "alarm" and "budzik" in res.text
    assert tools.memory.pending()[0].keys == []


def test_params_of_an_older_nlu_fall_back_to_timeparse(tools) -> None:
    assert SpokenReminder.of({"text": "o 15:00"}) is None
    assert SpokenReminder.of({"text": "o 15:00", "keys": None}) is None
    tools.run("context.add_reminder", {"text": "o spotkaniu o 15:00"}, "pl")
    [rem] = tools.memory.pending()
    assert datetime.fromisoformat(rem.due).hour == 15 and rem.keys is None


# -- cancelling ---------------------------------------------------------------
def test_cancel_by_subject(tools) -> None:
    _add(tools, "o zielonej herbacie", "zielon herbac", TOMORROW)
    _add(tools, "o herbacie", "herbac", TOMORROW + timedelta(hours=1))
    _add(tools, "o lekach", "lek", TOMORROW + timedelta(hours=2))
    # The one that shares the most words.
    assert _cancel(tools, subject="o zielonej herbacie", keys="zielon herbac").payload["cancelled"] == 1
    assert _left(tools) == {"o herbacie", "o lekach"}


@pytest.mark.parametrize(("lang", "words"), [("pl", "Niczego nie skasowałam"), ("en", "haven't cancelled")])
def test_a_subject_that_matches_nothing_cancels_nothing(tools, lang, words) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    res = _cancel(tools, lang, subject="o praniu", keys="pran")
    assert res.payload["cancelled"] == 0 and "o praniu" in res.text and words in res.text
    assert _left(tools) == {"o lekach"}


@pytest.mark.parametrize(("lang", "words"), [("pl", "Niczego nie skasowałam"), ("en", "haven't cancelled")])
def test_several_equal_matches_are_read_and_kept(tools, lang, words) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add(tools, "wziąć leki", "wzia lek", TOMORROW + timedelta(hours=12))
    res = _cancel(tools, lang, subject="o lekach", keys="lek")
    assert res.payload["cancelled"] == 0 and len(res.payload["matches"]) == 2
    assert "08:00 — o lekach; 20:00 — wziąć leki" in res.text and words in res.text
    assert len(tools.memory.pending()) == 2
    # The time settles it; "all" takes both.
    assert _cancel(tools, due=_iso(TOMORROW), subject="o lekach", keys="lek").payload["cancelled"] == 1
    _add(tools, "o lekach", "lek", TOMORROW)
    assert _cancel(tools, all="wszystkie", subject="o lekach", keys="lek").payload["cancelled"] == 2


def test_cancel_by_time_and_day(tools) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add(tools, "o lekarzu", "lekarz", TOMORROW + timedelta(days=2))
    # Exactly that day, although both are at eight.
    assert "o lekarzu" in _cancel(tools, due=_iso(TOMORROW + timedelta(days=2))).text
    # A day on which there is none.
    assert _cancel(tools, due=_iso(TOMORROW + timedelta(days=3))).payload["cancelled"] == 0
    # The right hour, the wrong subject.
    assert _cancel(tools, due=_iso(TOMORROW), subject="o praniu", keys="pran").payload["cancelled"] == 0
    assert _cancel(tools, due=_iso(TOMORROW)).payload["cancelled"] == 1


def test_an_hour_without_a_day_finds_it_on_any_day(tools) -> None:
    now = datetime.now()
    due = (now + timedelta(days=3, hours=2)).replace(second=0, microsecond=0)
    _add(tools, "o lekach", "lek", due)
    # What the core makes of "o <hour>": the next occurrence.
    assert _cancel(tools, due=_iso(due - timedelta(days=3))).payload["cancelled"] == 1


def test_two_at_the_same_time_are_read_and_kept(tools) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add(tools, "o praniu", "pran", TOMORROW)
    assert _cancel(tools, due=_iso(TOMORROW)).payload["cancelled"] == 0
    assert len(tools.memory.pending()) == 2


def test_without_a_subject_the_next_one_or_all(tools) -> None:
    for hours in (3, 1, 2):
        _add(tools, f"nr {hours}", str(hours), TOMORROW + timedelta(hours=hours))
    assert "nr 1" in _cancel(tools).text
    assert _cancel(tools, all="wszystkie").payload["cancelled"] == 2
    assert _cancel(tools).payload["cancelled"] == 0


# -- reminders saved before the keys ------------------------------------------
def test_old_reminders_load_and_are_matched_by_time_or_position(tmp_path) -> None:
    path = tmp_path / "memory.json"
    old = {"id": "rem-1", "text": "o herbacie", "due": TOMORROW.isoformat(), "created": "2026-12-01T10:00:00",
           "fired": False, "category": "reminder", "kind": "reminder_created"}
    path.write_text(json.dumps({"reminders": [old, {**old, "id": "rem-2", "text": "o praniu",
                                                    "due": (TOMORROW + timedelta(hours=1)).isoformat()}]}))
    t = Tools(memory=MemoryStore(path))
    assert [r.keys for r in t.memory.pending()] == [None, None]
    assert _cancel(t, subject="o herbacie", keys="herbac").payload["cancelled"] == 0
    assert _cancel(t, due=_iso(TOMORROW + timedelta(hours=1)), subject="o praniu",
                   keys="pran").payload["cancelled"] == 1
    assert "o herbacie" in _cancel(t).text
