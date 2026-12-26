"""Tier 0 — reminders whose words blazend-nlu has parsed (shared Rust core).

The params are the ones `enrich` in rpi5/ai-orchestrator/blazend-nlu/src/main.rs
puts on `nlu.intent`; its tests use the same shapes.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.due_words import (
    reminder_lead,
    spoken_due,
    spoken_for_day,
)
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
    assert text == "Przypomnę Ci jutro o 08:00: o lekach."
    [rem] = MemoryStore(tmp_path / "memory.json").pending()
    assert (rem.text, rem.due, rem.keys) == ("o lekach", TOMORROW.isoformat(), ["lek"])

    say("add_reminder", "przypomnij mi jutro o dziewiątej o herbacie", text="jutro o dziewiątej o herbacie",
        due=_iso(TOMORROW + timedelta(hours=1)), subject="o herbacie", keys="herbac")
    # Not the next upcoming one: the one that was named.
    text = say("reminder_delete", "usuń przypomnienie o herbatę", text=" o herbatę",
               subject="o herbatę", keys="herbac")
    assert text == "Skasowałam: jutro o 09:00 — o herbacie."
    assert [r.text for r in store.pending()] == ["o lekach"]


def test_a_part_of_the_day_is_stored_and_confirmed_with_its_hour(tmp_path) -> None:
    """ "Jutro rano": blazend-nlu sends 08:00, and she says it, for that is how one hears it."""
    dispatcher = IntentDispatcher(yaml.safe_load(INTENTS.read_text(encoding="utf-8")), {},
                                  SettingsStore(tmp_path / "s.json"), enabled_langs=("pl", "en"))
    dispatcher._tool_kit = Tools(memory=MemoryStore(tmp_path / "memory.json"))
    orch = Orchestrator(runtime_dir_=tmp_path, dispatcher=dispatcher)
    for lang, transcript, text, subject, keys, reply in (
        ("pl", "przypomnij mi jutro rano o lekach", "jutro rano o lekach", "o lekach", "lek",
         "Przypomnę Ci jutro o 08:00: o lekach."),
        ("en", "remind me tomorrow morning about the pills", "tomorrow morning about the pills",
         "about the pills", "pill", "I'll remind you tomorrow at 08:00: the pills."),
    ):
        said = orch._dispatch_intent(Envelope(
            topic="nlu.intent", source="blazend-nlu",
            data={"intent": "add_reminder", "language": lang, "transcript": transcript,
                  "params": {"text": text, "due": _iso(TOMORROW), "subject": subject, "keys": keys}}))
        assert said is not None and said.data["text"] == reply
    stored = MemoryStore(tmp_path / "memory.json").pending()
    assert [(r.due, r.keys) for r in stored] == [(TOMORROW.isoformat(), ["lek"]), (TOMORROW.isoformat(), ["pill"])]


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


# -- the day ------------------------------------------------------------------
@pytest.mark.parametrize(("days", "pl", "en"), [
    (0, "09:00", "09:00"),
    (1, "jutro o 09:00", "tomorrow at 09:00"),
    (2, "pojutrze o 09:00", "the day after tomorrow at 09:00"),
    (3, "w niedzielę o 09:00", "on Sunday at 09:00"),
    (4, "w poniedziałek o 09:00", "on Monday at 09:00"),
    (5, "we wtorek o 09:00", "on Tuesday at 09:00"),
    (6, "w środę o 09:00", "on Wednesday at 09:00"),
    (7, "31 grudnia o 09:00", "on 31 December at 09:00"),  # a Thursday, like today
    (8, "1 stycznia o 09:00", "on 1 January at 09:00"),
])
def test_the_day_is_said_unless_it_is_today(days, pl, en) -> None:
    # Late on a Thursday: calendar dates count, not hours.
    now = datetime(2026, 12, 24, 23, 50)
    due = datetime(2026, 12, 24, 9) + timedelta(days=days)
    assert (spoken_due(due, now, "pl"), spoken_due(due, now, "en")) == (pl, en)


def test_every_weekday_has_its_polish_form() -> None:
    monday = datetime(2026, 12, 28, 9)
    said = [spoken_due(monday + timedelta(days=n), monday + timedelta(days=n - 3), "pl") for n in range(7)]
    assert said == [f"{day} o 09:00" for day in (
        "w poniedziałek", "we wtorek", "w środę", "w czwartek", "w piątek", "w sobotę", "w niedzielę")]


@pytest.mark.parametrize(("category", "lang", "today", "tomorrow"), [
    ("alarm", "pl", "Ustawiłam budzik na 18:30", "Ustawiłam budzik, zadzwoni jutro o 18:30"),
    ("alarm", "en", "Alarm set for 18:30", "Alarm set, it will ring tomorrow at 18:30"),
    ("event", "pl", "Zapisałam na 18:30", "Zapisałam wydarzenie, jutro o 18:30"),
    ("event", "en", "Saved for 18:30", "Event saved, tomorrow at 18:30"),
    ("reminder", "pl", "Przypomnę Ci o 18:30", "Przypomnę Ci jutro o 18:30"),
    ("reminder", "en", "I'll remind you at 18:30", "I'll remind you tomorrow at 18:30"),
])
def test_confirmations_with_and_without_a_day(category, lang, today, tomorrow) -> None:
    now = datetime(2026, 12, 24, 14, 5)
    due = datetime(2026, 12, 24, 18, 30)
    assert reminder_lead(category, due, now, lang) == today
    assert reminder_lead(category, due + timedelta(days=1), now, lang) == tomorrow


def test_the_list_names_the_day(tools) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add(tools, "o praniu", "pran", TOMORROW + timedelta(days=1))
    assert tools.run("context.recall_reminders", {}, "pl").text == (
        "Twoje przypomnienia: jutro o 08:00 — o lekach; pojutrze o 08:00 — o praniu.")


def test_the_list_starts_with_the_soonest(tools) -> None:
    _add(tools, "o praniu", "pran", TOMORROW + timedelta(days=1))
    _add(tools, "o lekach", "lek", TOMORROW)
    assert tools.run("context.recall_reminders", {}, "pl").text == (
        "Twoje przypomnienia: jutro o 08:00 — o lekach; pojutrze o 08:00 — o praniu.")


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


@pytest.mark.parametrize(("lang", "items", "words"), [
    ("pl", "jutro o 08:00 — o lekach; jutro o 20:00 — wziąć leki", "Niczego nie skasowałam"),
    ("en", "tomorrow at 08:00 — o lekach; tomorrow at 20:00 — wziąć leki", "haven't cancelled"),
])
def test_several_equal_matches_are_read_and_kept(tools, lang, items, words) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add(tools, "wziąć leki", "wzia lek", TOMORROW + timedelta(hours=12))
    res = _cancel(tools, lang, subject="o lekach", keys="lek")
    assert res.payload["cancelled"] == 0 and len(res.payload["matches"]) == 2
    assert items in res.text and words in res.text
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


# -- cancelling and listing by day ----------------------------------------------
IN_TWO_DAYS = TOMORROW + timedelta(days=1)


def _day(due: datetime) -> str:
    return due.strftime("%Y-%m-%d")


def test_the_only_one_on_a_day_is_cancelled(tools) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add(tools, "o lekarzu", "lekarz", IN_TWO_DAYS)
    # Not the next upcoming one.
    assert _cancel(tools, day=_day(IN_TWO_DAYS)).text == "Skasowałam: pojutrze o 08:00 — o lekarzu."
    assert _left(tools) == {"o lekach"}


@pytest.mark.parametrize(("lang", "words"), [("pl", "Niczego nie skasowałam"), ("en", "haven't cancelled")])
def test_several_on_a_day_are_read_and_kept_unless_all(tools, lang, words) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add(tools, "o praniu", "pran", TOMORROW + timedelta(hours=1))
    _add(tools, "o lekarzu", "lekarz", IN_TWO_DAYS)
    res = _cancel(tools, lang, day=_day(TOMORROW))
    assert res.payload["cancelled"] == 0 and len(res.payload["matches"]) == 2
    assert words in res.text and "o lekarzu" not in res.text
    assert len(_left(tools)) == 3
    assert _cancel(tools, lang, day=_day(TOMORROW), all="wszystkie").payload["cancelled"] == 2
    assert _left(tools) == {"o lekarzu"}


@pytest.mark.parametrize(("lang", "text"), [
    ("pl", "Nie masz nic ustawionego na pojutrze."),
    ("en", "You have nothing set for the day after tomorrow."),
])
@pytest.mark.parametrize("params", [{}, {"all": "wszystkie"}, {"subject": "o lekach", "keys": "lek"},
                                    {"kind": "budzik"}])
def test_nothing_on_a_day_names_the_day(tools, lang, text, params) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    res = _cancel(tools, lang, day=_day(IN_TWO_DAYS), **params)
    assert res.text == text and res.payload["cancelled"] == 0
    assert _left(tools) == {"o lekach"}


def test_a_subject_narrows_the_day(tools) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add(tools, "o praniu", "pran", TOMORROW + timedelta(hours=1))
    _add(tools, "o basenie", "basen", IN_TWO_DAYS)
    _add(tools, "o lekach", "lek", IN_TWO_DAYS)
    # "o basenie" is there, on another day.
    for lang, text in (
        ("pl", "Żadne przypomnienie na jutro nie pasuje do słów „o basenie”. Niczego nie skasowałam."),
        ("en", "No reminder for tomorrow matches the words \"o basenie\". I haven't cancelled anything."),
    ):
        assert _cancel(tools, lang, day=_day(TOMORROW), subject="o basenie", keys="basen").text == text
    res = _cancel(tools, day=_day(TOMORROW), subject="o lekach", keys="lek")
    assert res.text == "Skasowałam: jutro o 08:00 — o lekach."
    assert len(tools.memory.pending()) == 3


def test_an_alarm_and_a_reminder_on_the_same_day(tools) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add_alarm(tools, TOMORROW + timedelta(hours=1))
    _add_alarm(tools, IN_TWO_DAYS)
    assert _cancel(tools, kind="budzik", day=_day(TOMORROW)).text == "Skasowałam: jutro o 09:00 — budzik."
    # Only a reminder is left on that day.
    for lang, text in (("pl", "Nie masz budzika na jutro."), ("en", "You have no alarm for tomorrow.")):
        assert _cancel(tools, lang, kind="budzik", all="wszystkie", day=_day(TOMORROW)).text == text
    assert len(tools.memory.pending()) == 2
    # "przypomnienie" means the alarms too.
    assert "budzik" in _cancel(tools, kind="przypomnieni", day=_day(IN_TWO_DAYS)).text


def test_an_old_reminder_is_cancelled_by_its_day_but_not_by_a_subject(tools) -> None:
    tools.memory.add_reminder("o herbacie", due=TOMORROW, now=datetime.now())
    assert _cancel(tools, day=_day(TOMORROW), subject="o praniu", keys="pran").payload["cancelled"] == 0
    assert _cancel(tools, day=_day(TOMORROW)).payload["cancelled"] == 1


def test_the_list_of_one_day(tools) -> None:
    def said(lang: str, day: datetime) -> str:
        return str(tools.run("context.recall_reminders", {"day": _day(day)}, lang).text)

    assert said("pl", TOMORROW) == "Nie masz żadnych przypomnień."
    _add(tools, "o lekach", "lek", TOMORROW)
    _add(tools, "o praniu", "pran", IN_TWO_DAYS)
    assert said("pl", TOMORROW) == "Twoje przypomnienia: jutro o 08:00 — o lekach."
    assert said("pl", datetime.now()) == "Nie masz nic ustawionego na dziś."
    assert said("en", datetime.now()) == "You have nothing set for today."


# -- a part of a day --------------------------------------------------------------
def _part(part: str, day: datetime, start: int, end: int) -> dict[str, str]:
    """As blazend-nlu sends it; the hours count from midnight."""
    midnight = day.replace(hour=0, minute=0, second=0, microsecond=0)
    return {"day": _day(day), "part": part, "from": _iso(midnight + timedelta(hours=start)),
            "to": _iso(midnight + timedelta(hours=end))}


def test_a_part_of_a_day_is_cancelled(tools) -> None:
    morning = _part("morning", TOMORROW, 5, 12)
    evening = _part("evening", TOMORROW, 18, 23)
    _add(tools, "o lekach", "lek", TOMORROW)
    _add(tools, "o praniu", "pran", TOMORROW + timedelta(hours=1))
    _add(tools, "o kolacji", "kolacj", TOMORROW + timedelta(hours=11))
    # Several in the morning: read, none cancelled.
    res = _cancel(tools, **morning)
    assert res.payload["cancelled"] == 0 and len(res.payload["matches"]) == 2
    assert "Niczego nie skasowałam" in res.text and "o kolacji" not in res.text
    # One in the evening.
    assert _cancel(tools, **evening).text == "Skasowałam: jutro o 19:00 — o kolacji."
    assert _cancel(tools, **evening).text == "Nie masz nic ustawionego na jutro wieczorem."
    # A subject narrows it, and "wszystkie" takes the rest.
    text = "Żadne przypomnienie na jutro rano nie pasuje do słów „o basenie”. Niczego nie skasowałam."
    assert _cancel(tools, subject="o basenie", keys="basen", **morning).text == text
    text = "You have no alarm for tomorrow in the morning."
    assert _cancel(tools, "en", kind="alarm", all="all", **morning).text == text
    assert _cancel(tools, all="wszystkie", **morning).payload["cancelled"] == 2


def test_a_night_goes_on_after_midnight(tools) -> None:
    night = _part("night", TOMORROW, 22, 29)
    midnight = TOMORROW.replace(hour=0)
    _add(tools, "za wcześnie", "wczesn", midnight + timedelta(hours=21, minutes=59))
    _add(tools, "o pociągu", "pociag", midnight + timedelta(hours=26))
    _add(tools, "za późno", "pozn", midnight + timedelta(hours=29))
    assert _cancel(tools, **night).text == "Skasowałam: pojutrze o 02:00 — o pociągu."
    assert _left(tools) == {"za wcześnie", "za późno"}
    assert _cancel(tools, "en", **night).text == "You have nothing set for tomorrow at night."


def test_the_list_of_a_part_of_a_day(tools) -> None:
    def said(lang: str, params: dict[str, str]) -> str:
        return str(tools.run("context.recall_reminders", params, lang).text)

    _add(tools, "o lekach", "lek", TOMORROW)
    _add(tools, "o kolacji", "kolacj", TOMORROW + timedelta(hours=11))
    assert said("pl", _part("morning", TOMORROW, 5, 12)) == "Twoje przypomnienia: jutro o 08:00 — o lekach."
    assert said("pl", _part("afternoon", TOMORROW, 12, 18)) == "Nie masz nic ustawionego na jutro po południu."
    assert said("en", _part("afternoon", TOMORROW, 12, 18)) == "You have nothing set for tomorrow in the afternoon."
    assert said("en", _part("tonight", datetime.now(), 18, 24)) == "You have nothing set for tonight."


@pytest.mark.parametrize(("part", "pl", "en"), [
    ("morning", "na jutro rano", "for tomorrow in the morning"),
    ("noon", "na jutro w południe", "for tomorrow at noon"),
    ("afternoon", "na jutro po południu", "for tomorrow in the afternoon"),
    ("evening", "na jutro wieczorem", "for tomorrow in the evening"),
    ("night", "na jutro w nocy", "for tomorrow at night"),
])
def test_what_a_part_of_a_day_is_called(part, pl, en) -> None:
    today = date(2026, 12, 24)
    day = today + timedelta(days=1)
    assert spoken_for_day(day, today, "pl", part=part) == pl
    assert spoken_for_day(day, today, "en", part=part) == en


def test_a_day_does_not_answer_when_to_remind(tools) -> None:
    res = tools.run("context.add_reminder", {"text": "jutro o lekach", "subject": "jutro o lekach",
                                             "keys": "jutr lek", "day": _day(TOMORROW)}, "pl")
    assert res.action == "wake" and "Na kiedy?" in res.text and not tools.memory.pending()


@pytest.mark.parametrize(("days", "pl", "en"), [
    (0, "na dziś", "for today"),
    (1, "na jutro", "for tomorrow"),
    (2, "na pojutrze", "for the day after tomorrow"),
    (3, "na niedzielę", "for Sunday"),
    (4, "na poniedziałek", "for Monday"),
    (5, "na wtorek", "for Tuesday"),
    (6, "na środę", "for Wednesday"),
    (7, "na 31 grudnia", "for 31 December"),
])
def test_what_a_day_is_called(days, pl, en) -> None:
    today = date(2026, 12, 24)
    day = today + timedelta(days=days)
    assert (spoken_for_day(day, today, "pl"), spoken_for_day(day, today, "en")) == (pl, en)


# -- "budzik" and "przypomnienie" -----------------------------------------------
def _add_alarm(t: Tools, due: datetime, subject: str = "", keys: str = "") -> None:
    t.run("context.add_reminder", {"text": "…", "kind": "budzik", "due": _iso(due), "subject": subject,
                                   "keys": keys}, "pl")


@pytest.mark.parametrize("kind", ["budzik", "alarm", "Alarm"])
def test_all_alarms_leave_the_reminders(tools, kind) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add_alarm(tools, TOMORROW + timedelta(hours=1))
    _add_alarm(tools, TOMORROW + timedelta(hours=2), "do pracy", "prac")
    assert _cancel(tools, all="wszystkie", kind=kind).payload["cancelled"] == 2
    assert _left(tools) == {"o lekach"}
    # No alarm is left: nothing else is taken instead, whatever else was named.
    assert _cancel(tools, all="wszystkie", kind=kind).payload["cancelled"] == 0
    assert _cancel(tools, all="wszystkie", kind=kind, subject="o lekach", keys="lek").payload["cancelled"] == 0
    assert _cancel(tools, all="wszystkie", kind=kind, due=_iso(TOMORROW)).payload["cancelled"] == 0
    assert _left(tools) == {"o lekach"}


@pytest.mark.parametrize("params", [{"kind": "przypomnieni"}, {"kind": "reminder"}, {}])
def test_all_reminders_include_the_alarms(tools, params) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add_alarm(tools, TOMORROW + timedelta(hours=1))
    assert _cancel(tools, all="wszystkie", **params).payload["cancelled"] == 2


def test_one_alarm_is_preferred_to_an_earlier_reminder(tools) -> None:
    _add(tools, "o lekach", "lek", TOMORROW)
    _add_alarm(tools, TOMORROW + timedelta(hours=1))
    assert "budzik" in _cancel(tools, kind="budzik").text
    # Without an alarm, the next reminder, as before.
    assert "o lekach" in _cancel(tools, kind="budzik").text


def test_the_kind_settles_a_shared_hour_or_subject(tools) -> None:
    for named in ({"due": _iso(TOMORROW)}, {"subject": "o lekach", "keys": "lek"}):
        _add(tools, "o lekach", "lek", TOMORROW)
        _add_alarm(tools, TOMORROW, "o lekach", "lek")
        assert _cancel(tools, kind="budzik", **named).payload["cancelled"] == 1
        assert [r.category for r in tools.memory.pending()] == ["reminder"]
        assert _cancel(tools, **named).payload["cancelled"] == 1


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
