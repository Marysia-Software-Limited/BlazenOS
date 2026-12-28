"""Tier 0 — telegram_reply: the orchestrator side of a dictated reply.

Pure file functions over a tmp_path runtime directory; wait_outcome and
sweep get a fake clock/sleep so nothing waits for real time.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant import (
    telegram_reply as telegram_reply_module,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.telegram_reply import (
    NAME_MAX,
    TEXT_MAX,
    clean_text,
    contact_for,
    contact_names,
    last_name,
    read_request,
    send_request,
    sweep,
    wait_outcome,
    wait_read,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.dispatch import (
    IntentDispatcher,
    SettingsStore,
)
from blazend.i18n import msg

REPO = Path(__file__).resolve().parents[3]
_CATALOG = REPO / "configs" / "phrases.yaml"

_NEW_PHRASES = [
    "telegram.reply.ask",
    "telegram.reply.sent",
    "telegram.reply.failed",
    "telegram.reply.unknown",
    "telegram.reply.nobody",
    "telegram.reply.empty",
    "telegram.reply.too_long",
    "telegram.reply.disabled",
    "telegram.send.no_contact",
    "telegram.send.no_contacts",
    "telegram.send.gone",
    "telegram.read.none",
    "telegram.read.unknown",
    "telegram.read.failed",
]


class _FakeClock:
    """Injectable clock: sleep() advances time instead of waiting."""

    def __init__(self, start: float = 1000.0) -> None:
        self.t = start
        self.sleeps = 0

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps += 1
        self.t += s


def _write_last(tmp_path: Path, payload: object) -> None:
    (tmp_path / "telegram-last.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


# ----- last_name -------------------------------------------------------------


def test_last_name_missing_file_is_none(tmp_path):
    assert last_name(tmp_path) is None


def test_last_name_unreadable_file_is_none(tmp_path):
    (tmp_path / "telegram-last.json").write_text("{broken", encoding="utf-8")
    assert last_name(tmp_path) is None


def test_last_name_not_an_object_is_none(tmp_path):
    _write_last(tmp_path, ["Beret"])
    assert last_name(tmp_path) is None


def test_last_name_empty_name_is_none(tmp_path):
    _write_last(tmp_path, {"name": ""})
    assert last_name(tmp_path) is None


def test_last_name_returns_the_name(tmp_path):
    _write_last(tmp_path, {"name": "Beret"})
    assert last_name(tmp_path) == "Beret"


def test_last_name_strips_control_chars_and_line_breaks(tmp_path):
    _write_last(tmp_path, {"name": "An\x00ia\n\tBrzęczyszczykiewicz\x0b"})
    assert last_name(tmp_path) == "AniaBrzęczyszczykiewicz"


def test_last_name_is_cut_to_the_cap(tmp_path):
    _write_last(tmp_path, {"name": "x" * 200})
    name = last_name(tmp_path)
    assert name is not None
    assert len(name) == NAME_MAX
    assert name == "x" * NAME_MAX


# ----- clean_text ------------------------------------------------------------


def test_clean_text_strips_wrapping_whitespace():
    assert clean_text("  będę za godzinę \n") == "będę za godzinę"


def test_clean_text_removes_leading_zhe():
    assert clean_text("że będę za godzinę") == "będę za godzinę"


def test_clean_text_removes_leading_that():
    assert clean_text("that I will be there") == "I will be there"


def test_clean_text_keeps_the_rest_untouched():
    assert clean_text("że będę za godzinę, nie wcześniej") == \
        "będę za godzinę, nie wcześniej"


def test_clean_text_allows_up_to_the_cap():
    text = "x" * TEXT_MAX
    assert clean_text(f" {text} ") == text


@pytest.mark.parametrize("text", [
    "mu", "Mu", "MU.", "mu!", "jej", "Jej", "JEJ.", "im", "Im.", "IM?",
    "him", "Him", "HIM.", "her", "Her", "HER!", "them", "Them.", "THEM…",
])
def test_clean_text_pronoun_only_is_empty(text):
    # "odpisz mu" captures the pronoun as the whole text; that is nothing.
    assert clean_text(text) == ""


def test_clean_text_keeps_a_pronoun_that_starts_a_real_reply():
    assert clean_text("mu mama") == "mu mama"


# ----- send_request ----------------------------------------------------------


def test_send_request_writes_the_exact_file(tmp_path):
    req_id = send_request(tmp_path, "Będę za godzinę.")
    assert req_id
    out = tmp_path / "telegram-out"
    payload = json.loads((out / f"{req_id}.json").read_text(encoding="utf-8"))
    assert payload == {"to": "last", "text": "Będę za godzinę."}
    # .tmp was renamed away — a reader never sees a half file.
    assert list(out.glob("*.tmp")) == []


def test_send_request_ids_differ_and_hold_nothing_of_the_text(tmp_path):
    a = send_request(tmp_path, "Będę za godzinę.")
    b = send_request(tmp_path, "Będę za godzinę.")
    assert a != b
    for req_id in (a, b):
        assert "Będę" not in req_id
        assert "godzinę" not in req_id
        # time digits and random hex only
        assert req_id.replace("-", "").isalnum()


# ----- wait_outcome ----------------------------------------------------------


def _done(tmp_path: Path, req_id: str, payload: dict) -> Path:
    out = tmp_path / "telegram-out"
    out.mkdir(parents=True, exist_ok=True)
    done = out / f"{req_id}.done.json"
    done.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return done


def test_wait_outcome_sent_removes_the_done_file(tmp_path):
    done = _done(tmp_path, "r1", {"ok": True})
    clock = _FakeClock()
    assert wait_outcome(tmp_path, "r1", sleep=clock.sleep,
                        now=clock.now) == "sent"
    assert not done.exists()


def test_wait_outcome_returns_the_reason_word(tmp_path):
    _done(tmp_path, "r1", {"ok": False, "why": "nobody"})
    clock = _FakeClock()
    assert wait_outcome(tmp_path, "r1", sleep=clock.sleep,
                        now=clock.now) == "nobody"


def test_wait_outcome_no_reason_word_is_failed(tmp_path):
    _done(tmp_path, "r1", {"ok": False})
    clock = _FakeClock()
    assert wait_outcome(tmp_path, "r1", sleep=clock.sleep,
                        now=clock.now) == "failed"


def test_wait_outcome_unreadable_done_is_failed(tmp_path):
    done = _done(tmp_path, "r1", {"ok": True})
    done.write_text("{broken", encoding="utf-8")
    clock = _FakeClock()
    assert wait_outcome(tmp_path, "r1", sleep=clock.sleep,
                        now=clock.now) == "failed"
    assert not done.exists()


def test_wait_outcome_no_file_in_time_is_unknown(tmp_path):
    clock = _FakeClock()
    result = wait_outcome(tmp_path, "r1", timeout_s=1.0,
                          sleep=clock.sleep, now=clock.now)
    assert result == "unknown"
    assert clock.sleeps > 0
    assert clock.t - 1000.0 >= 1.0


def test_wait_outcome_picks_up_a_late_done_file(tmp_path):
    clock = _FakeClock()

    def sleep(s: float) -> None:
        clock.sleep(s)
        if clock.sleeps == 2:
            _done(tmp_path, "r1", {"ok": True})

    assert wait_outcome(tmp_path, "r1", timeout_s=5.0,
                        sleep=sleep, now=clock.now) == "sent"


# ----- sweep -----------------------------------------------------------------


def test_sweep_removes_old_and_keeps_fresh(tmp_path):
    out = tmp_path / "telegram-out"
    out.mkdir()
    old = out / "old.done.json"
    fresh = out / "fresh.done.json"
    old.write_text("{}", encoding="utf-8")
    fresh.write_text("{}", encoding="utf-8")
    os.utime(old, (1000.0, 1000.0))
    sweep(tmp_path, max_age_s=300.0, now=lambda: 1400.0)
    assert not old.exists()
    assert fresh.exists()


def test_sweep_never_raises_on_a_missing_directory(tmp_path):
    sweep(tmp_path / "no-such-dir")  # must not raise


# ----- read_request / wait_read (piece 4a) -----------------------------------


def _read_done(tmp_path: Path, req_id: str, payload: object) -> Path:
    out = tmp_path / "telegram-read"
    out.mkdir(parents=True, exist_ok=True)
    done = out / f"{req_id}.done.json"
    done.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return done


@pytest.mark.parametrize("what", ["last", "all"])
def test_read_request_writes_the_exact_file(tmp_path, what):
    req_id = read_request(tmp_path, what)
    assert req_id
    read = tmp_path / "telegram-read"
    payload = json.loads((read / f"{req_id}.json").read_text(encoding="utf-8"))
    assert payload == {"what": what}
    # .tmp was renamed away — a reader never sees a half file.
    assert list(read.glob("*.tmp")) == []


def test_read_request_ids_differ(tmp_path):
    assert read_request(tmp_path, "last") != read_request(tmp_path, "last")


def test_read_request_is_empty_when_the_folder_cannot_be_made(tmp_path):
    (tmp_path / "telegram-read").write_text("not a folder", encoding="utf-8")
    assert read_request(tmp_path, "last") == ""


def test_send_request_still_writes_the_exact_file(tmp_path):
    req_id = send_request(tmp_path, "hi")
    out = tmp_path / "telegram-out"
    payload = json.loads((out / f"{req_id}.json").read_text(encoding="utf-8"))
    assert payload == {"to": "last", "text": "hi"}


def test_wait_read_ok_with_count_removes_the_done_file(tmp_path):
    done = _read_done(tmp_path, "r1", {"ok": True, "count": 3})
    clock = _FakeClock()
    assert wait_read(tmp_path, "r1", sleep=clock.sleep,
                     now=clock.now) == ("read", 3)
    assert not done.exists()


def test_wait_read_ok_without_count_is_zero(tmp_path):
    _read_done(tmp_path, "r1", {"ok": True})
    clock = _FakeClock()
    assert wait_read(tmp_path, "r1", sleep=clock.sleep,
                     now=clock.now) == ("read", 0)


def test_wait_read_ok_with_a_bad_count_is_zero(tmp_path):
    _read_done(tmp_path, "r1", {"ok": True, "count": "x"})
    clock = _FakeClock()
    assert wait_read(tmp_path, "r1", sleep=clock.sleep,
                     now=clock.now) == ("read", 0)


def test_wait_read_returns_the_reason_word(tmp_path):
    _read_done(tmp_path, "r1", {"ok": False, "why": "speak_failed"})
    clock = _FakeClock()
    assert wait_read(tmp_path, "r1", sleep=clock.sleep,
                     now=clock.now) == ("speak_failed", 0)


def test_wait_read_no_reason_word_is_failed(tmp_path):
    _read_done(tmp_path, "r1", {"ok": False})
    clock = _FakeClock()
    assert wait_read(tmp_path, "r1", sleep=clock.sleep,
                     now=clock.now) == ("failed", 0)


def test_wait_read_unreadable_done_is_failed(tmp_path):
    done = _read_done(tmp_path, "r1", {"ok": True})
    done.write_text("{broken", encoding="utf-8")
    clock = _FakeClock()
    assert wait_read(tmp_path, "r1", sleep=clock.sleep,
                     now=clock.now) == ("failed", 0)
    assert not done.exists()


def test_wait_read_no_file_in_time_is_unknown(tmp_path):
    clock = _FakeClock()
    result = wait_read(tmp_path, "r1", timeout_s=1.0,
                       sleep=clock.sleep, now=clock.now)
    assert result == ("unknown", 0)
    assert clock.sleeps > 0
    assert clock.t - 1000.0 >= 1.0


def test_sweep_removes_old_read_done_files_too(tmp_path):
    read = tmp_path / "telegram-read"
    read.mkdir()
    old = read / "old.done.json"
    fresh = read / "fresh.done.json"
    old.write_text("{}", encoding="utf-8")
    fresh.write_text("{}", encoding="utf-8")
    os.utime(old, (1000.0, 1000.0))
    sweep(tmp_path, max_age_s=300.0, now=lambda: 1400.0)
    assert not old.exists()
    assert fresh.exists()


# ----- the dispatcher side (PIECE 3b) ----------------------------------------

_INTENTS = {"intents": [
    {"name": "telegram_reply", "action": "tool_call", "tool": "telegram.send_reply"},
    {"name": "telegram_send", "action": "tool_call", "tool": "telegram.send_message"},
    {"name": "telegram_read_last", "action": "tool_call",
     "tool": "telegram.read_last"},
    {"name": "telegram_read", "action": "tool_call", "tool": "telegram.read_all"},
    {"name": "apply_change", "action": "confirm_loud"},
    {"name": "cancel_change", "action": "cancel_pending"},
    {"name": "reboot", "action": "mutate",
     "mutate": {"key": "system.power.reboot", "value": True}},
]}
_POLICY = {
    "allow_voice_mutation": {"system.power.reboot": {"confirm": "loud"}},
    "confirm_timeout_s": 60,
}


def _dispatcher(tmp_path: Path) -> tuple[IntentDispatcher, _FakeClock]:
    clock = _FakeClock()
    d = IntentDispatcher(_INTENTS, _POLICY,
                         SettingsStore(tmp_path / "s.json"),
                         enabled_langs=("pl", "en"))
    d._runtime_dir = lambda: tmp_path
    d._clock = clock.now
    return d, clock


def _recorder(outcome: str, calls: list) -> object:
    """A wait_outcome stand-in: records its call, answers the outcome word."""
    def wait(runtime: Path, request_id: str, timeout_s: float = 5.0) -> str:
        calls.append((runtime, request_id, timeout_s))
        return outcome
    return wait


def _out_files(tmp_path: Path) -> list[Path]:
    out = tmp_path / "telegram-out"
    return sorted(out.glob("*.json")) if out.exists() else []


def test_telegram_reply_ask_then_confirm_sends_once(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_last(tmp_path, {"name": "Ala"})
    calls: list = []
    d._wait_outcome = _recorder("sent", calls)
    ask = d.dispatch("telegram_reply", {"text": "będę za godzinę"}, "pl")
    assert ask.action == "pending" and ask.data["intent"] == "telegram_reply"
    assert "Ala" in ask.speak and "będę za godzinę" in ask.speak
    assert d.awaits_confirmation
    assert _out_files(tmp_path) == []          # the ask stages nothing
    done = d.dispatch("apply_change", {}, "pl")
    assert done.action == "confirmed" and done.data["outcome"] == "sent"
    assert done.speak == msg("telegram.reply.sent", "pl")
    assert len(calls) == 1 and calls[0][2] == 5.0
    assert len(_out_files(tmp_path)) == 1
    payload = json.loads(_out_files(tmp_path)[0].read_text(encoding="utf-8"))
    assert payload == {"to": "last", "text": "będę za godzinę"}
    again = d.dispatch("apply_change", {}, "pl")
    assert again.action == "noop" and again.speak == msg("confirm.nothing", "pl")
    assert len(_out_files(tmp_path)) == 1      # the second confirm writes nothing


def test_telegram_reply_cancel_clears(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_last(tmp_path, {"name": "Ala"})
    calls: list = []
    d._wait_outcome = _recorder("sent", calls)
    d.dispatch("telegram_reply", {"text": "będę za godzinę"}, "pl")
    c = d.dispatch("cancel_change", {}, "pl")
    assert c.action == "cancelled" and c.speak == msg("confirm.cancelled", "pl")
    assert not d.awaits_confirmation
    assert calls == [] and _out_files(tmp_path) == []


def test_telegram_reply_pending_times_out(tmp_path):
    d, clock = _dispatcher(tmp_path)
    _write_last(tmp_path, {"name": "Ala"})
    calls: list = []
    d._wait_outcome = _recorder("sent", calls)
    d.dispatch("telegram_reply", {"text": "będę za godzinę"}, "pl")
    clock.t += d._confirm_timeout_s + 1        # the confirmation came too late
    r = d.dispatch("apply_change", {}, "pl")
    assert r.action == "noop" and r.speak == msg("confirm.nothing", "pl")
    assert calls == [] and _out_files(tmp_path) == []


def test_telegram_reply_without_a_last_sender(tmp_path):
    d, _ = _dispatcher(tmp_path)               # no telegram-last.json at all
    r = d.dispatch("telegram_reply", {"text": "cześć"}, "pl")
    assert r.action == "denied" and r.speak == msg("telegram.reply.nobody", "pl")
    assert not d.awaits_confirmation and _out_files(tmp_path) == []


def test_telegram_reply_empty_text(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_last(tmp_path, {"name": "Ala"})
    r = d.dispatch("telegram_reply", {"text": "   "}, "pl")
    assert r.action == "denied" and r.speak == msg("telegram.reply.empty", "pl")
    assert not d.awaits_confirmation and _out_files(tmp_path) == []


def test_telegram_reply_pronoun_only_asks_nothing(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_last(tmp_path, {"name": "Ala"})
    r = d.dispatch("telegram_reply", {"text": "mu."}, "pl")
    assert r.action == "denied" and r.speak == msg("telegram.reply.empty", "pl")
    assert not d.awaits_confirmation and _out_files(tmp_path) == []


def test_telegram_reply_unstaged_is_failed_at_once(tmp_path, monkeypatch):
    # send_request could not stage the file: nothing went out, so she says
    # it did not go — no waiting for a done file that cannot come.
    d, _ = _dispatcher(tmp_path)
    _write_last(tmp_path, {"name": "Ala"})
    calls: list = []
    d._wait_outcome = _recorder("sent", calls)
    monkeypatch.setattr(telegram_reply_module, "send_request",
                        lambda runtime, text, to="last": "")
    d.dispatch("telegram_reply", {"text": "będę za godzinę"}, "pl")
    r = d.dispatch("apply_change", {}, "pl")
    assert r.action == "denied"
    assert r.speak == msg("telegram.reply.failed", "pl")
    assert r.data["outcome"] == "not_staged"
    assert calls == []


def test_telegram_reply_too_long_text(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_last(tmp_path, {"name": "Ala"})
    r = d.dispatch("telegram_reply", {"text": "x" * (TEXT_MAX + 1)}, "pl")
    assert r.action == "denied" and r.speak == msg("telegram.reply.too_long", "pl")
    assert not d.awaits_confirmation and _out_files(tmp_path) == []


@pytest.mark.parametrize(("outcome", "phrase_key"), [
    ("unknown", "telegram.reply.unknown"),
    ("disabled", "telegram.reply.disabled"),
    ("nobody", "telegram.reply.nobody"),
    ("send_failed", "telegram.reply.failed"),
])
def test_telegram_reply_outcome_phrases(tmp_path, outcome, phrase_key):
    d, _ = _dispatcher(tmp_path)
    _write_last(tmp_path, {"name": "Ala"})
    calls: list = []
    d._wait_outcome = _recorder(outcome, calls)
    d.dispatch("telegram_reply", {"text": "będę za godzinę"}, "pl")
    r = d.dispatch("apply_change", {}, "pl")
    assert r.action == "denied" and r.speak == msg(phrase_key, "pl")
    assert r.data["outcome"] == outcome
    assert len(calls) == 1                     # never retried
    assert len(_out_files(tmp_path)) == 1      # one request, whatever came back


def test_pending_setting_replaced_by_a_reply(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_last(tmp_path, {"name": "Ala"})
    calls: list = []
    d._wait_outcome = _recorder("sent", calls)
    setting = d.dispatch("reboot", {}, "pl")
    assert setting.action == "pending"
    reply = d.dispatch("telegram_reply", {"text": "będę za godzinę"}, "pl")
    assert reply.action == "pending"
    done = d.dispatch("apply_change", {}, "pl")
    assert done.data["outcome"] == "sent"
    assert d._settings.get("system.power.reboot") is None  # the reboot died
    assert len(_out_files(tmp_path)) == 1


def test_pending_reply_replaced_by_a_setting(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_last(tmp_path, {"name": "Ala"})
    calls: list = []
    d._wait_outcome = _recorder("sent", calls)
    d.dispatch("telegram_reply", {"text": "będę za godzinę"}, "pl")
    setting = d.dispatch("reboot", {}, "pl")
    assert setting.action == "pending" and setting.data["key"] == "system.power.reboot"
    done = d.dispatch("apply_change", {}, "pl")
    assert done.signal == "reboot" and done.action == "confirmed"
    assert calls == [] and _out_files(tmp_path) == []     # the reply died


# ----- phrases ---------------------------------------------------------------


def _catalog() -> dict:
    return yaml.safe_load(_CATALOG.read_text(encoding="utf-8")) or {}


@pytest.mark.parametrize("key", _NEW_PHRASES)
def test_new_phrase_exists_in_pl_and_en(key):
    entry = (_catalog().get("messages") or {}).get(key)
    assert isinstance(entry, dict), f"{key} missing from messages"
    assert entry.get("pl"), f"{key} has no pl"
    assert entry.get("en"), f"{key} has no en"


def test_ask_phrase_carries_name_and_text():
    entry = _catalog()["messages"]["telegram.reply.ask"]
    for lang in ("pl", "en"):
        assert "{name}" in entry[lang]
        assert "{text}" in entry[lang]


# ----- the contacts file ------------------------------------------------------

_CONTACTS = {"contacts": [
    {"name": "Anna", "aliases": ["Ani", "Anię"]},
    {"name": "Olek", "aliases": ["Olka", "Olkowi"]},
]}


def _write_contacts(tmp_path: Path, payload: object) -> None:
    (tmp_path / "telegram-contacts.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


# ----- contact_for -------------------------------------------------------------


@pytest.mark.parametrize("who", ["Anna", "anna", "ANNA.", " Ani ", "Anię!"])
def test_contact_for_finds_a_contact_by_name_or_alias(tmp_path, who):
    _write_contacts(tmp_path, _CONTACTS)
    assert contact_for(tmp_path, who) == "Anna"


def test_contact_for_finds_olek_by_alias(tmp_path):
    _write_contacts(tmp_path, _CONTACTS)
    assert contact_for(tmp_path, "Olka") == "Olek"


@pytest.mark.parametrize("who", ["Zenon", "", "An", "Annaa"])
def test_contact_for_unknown_who_is_none(tmp_path, who):
    # no stemmer, no fuzzy match, no prefix match: a near-miss is nobody.
    _write_contacts(tmp_path, _CONTACTS)
    assert contact_for(tmp_path, who) is None


def test_contact_for_missing_file_is_none(tmp_path):
    assert contact_for(tmp_path, "Anna") is None


def test_contact_for_file_that_is_not_an_object_is_none(tmp_path):
    _write_contacts(tmp_path, ["Anna", "Olek"])
    assert contact_for(tmp_path, "Anna") is None


def test_contact_for_contacts_that_is_not_a_list_is_none(tmp_path):
    _write_contacts(tmp_path, {"contacts": "Anna"})
    assert contact_for(tmp_path, "Anna") is None


def test_contact_for_a_shared_alias_is_ambiguous(tmp_path):
    _write_contacts(tmp_path, {"contacts": [
        {"name": "Anna", "aliases": ["Ani"]},
        {"name": "Anita", "aliases": ["Ani"]},
    ]})
    # two contacts match "Ani": no reply may guess between them.
    assert contact_for(tmp_path, "Ani") is None
    assert contact_for(tmp_path, "Anna") == "Anna"


def test_contact_for_two_contacts_with_the_same_name_is_ambiguous(tmp_path):
    _write_contacts(tmp_path, {"contacts": [
        {"name": "Anna", "aliases": []},
        {"name": "anna", "aliases": []},
    ]})
    assert contact_for(tmp_path, "Anna") is None


# ----- contact_names -----------------------------------------------------------


def test_contact_names_are_in_file_order(tmp_path):
    _write_contacts(tmp_path, _CONTACTS)
    assert contact_names(tmp_path) == ["Anna", "Olek"]


def test_contact_names_skips_a_malformed_entry(tmp_path):
    _write_contacts(tmp_path, {"contacts": [
        "Anna",
        {"name": "Olek", "aliases": "Olka"},
        {"aliases": ["x"]},
        {"name": ""},
        {"name": 7},
    ]})
    assert contact_names(tmp_path) == ["Olek"]


def test_contact_names_missing_file_is_empty(tmp_path):
    assert contact_names(tmp_path) == []


# ----- send_request to a named contact -----------------------------------------


def test_send_request_to_a_contact(tmp_path):
    req_id = send_request(tmp_path, "hi", to="Anna")
    assert req_id
    payload = json.loads((tmp_path / "telegram-out" / f"{req_id}.json")
                         .read_text(encoding="utf-8"))
    assert payload == {"to": "Anna", "text": "hi"}
    # the id is logged: it holds nothing of the recipient's name.
    assert "Anna" not in req_id


def test_send_request_without_to_keeps_the_last_default(tmp_path):
    req_id = send_request(tmp_path, "hi")
    payload = json.loads((tmp_path / "telegram-out" / f"{req_id}.json")
                         .read_text(encoding="utf-8"))
    assert payload == {"to": "last", "text": "hi"}


# ----- dispatcher: telegram.send_message to a named contact -----------------


def test_telegram_send_ask_then_confirm_reaches_named_contact(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_contacts(tmp_path, _CONTACTS)
    calls: list = []
    d._wait_outcome = _recorder("sent", calls)
    ask = d.dispatch("telegram_send", {"who": "Ani", "text": "kup mleko"}, "pl")
    assert ask.action == "pending" and ask.data["intent"] == "telegram_send"
    assert "Anna" in ask.speak and "kup mleko" in ask.speak
    assert d.awaits_confirmation
    assert _out_files(tmp_path) == []
    done = d.dispatch("apply_change", {}, "pl")
    assert done.action == "confirmed" and done.data["outcome"] == "sent"
    assert len(_out_files(tmp_path)) == 1
    payload = json.loads(_out_files(tmp_path)[0].read_text(encoding="utf-8"))
    assert payload == {"to": "Anna", "text": "kup mleko"}


def test_telegram_send_cancelled_writes_no_file(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_contacts(tmp_path, _CONTACTS)
    d._wait_outcome = _recorder("sent", [])
    ask = d.dispatch("telegram_send", {"who": "Olka", "text": "kup mleko"}, "pl")
    assert ask.action == "pending"
    cancelled = d.dispatch("cancel_change", {}, "pl")
    assert cancelled.action == "cancelled"
    assert not d.awaits_confirmation
    assert _out_files(tmp_path) == []


def test_telegram_send_pending_times_out(tmp_path):
    d, clock = _dispatcher(tmp_path)
    _write_contacts(tmp_path, _CONTACTS)
    calls: list = []
    d._wait_outcome = _recorder("sent", calls)
    d.dispatch("telegram_send", {"who": "Ani", "text": "kup mleko"}, "pl")
    clock.t += d._confirm_timeout_s + 1        # the confirmation came too late
    r = d.dispatch("apply_change", {}, "pl")
    assert r.action == "noop" and r.speak == msg("confirm.nothing", "pl")
    assert calls == [] and _out_files(tmp_path) == []


def test_telegram_send_unknown_name_denied_and_lists_contacts(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_contacts(tmp_path, _CONTACTS)
    r = d.dispatch("telegram_send", {"who": "Ela", "text": "kup mleko"}, "pl")
    assert r.action == "denied" and r.data["intent"] == "telegram_send"
    assert "Anna" in r.speak and "Olek" in r.speak
    assert not d.awaits_confirmation
    assert d.dispatch("apply_change", {}, "pl").speak == msg("confirm.nothing", "pl")
    assert _out_files(tmp_path) == []


def test_telegram_send_unknown_name_lists_at_most_five(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_contacts(tmp_path, {"contacts": [
        {"name": f"K{i}", "aliases": []} for i in range(7)]})
    r = d.dispatch("telegram_send", {"who": "Ela", "text": "kup mleko"}, "pl")
    assert r.action == "denied"
    names = r.speak
    for i in range(5):
        assert f"K{i}" in names
    assert "K5" not in names and "K6" not in names


def test_telegram_send_without_contacts_file(tmp_path):
    d, _ = _dispatcher(tmp_path)
    r = d.dispatch("telegram_send", {"who": "Ani", "text": "kup mleko"}, "pl")
    assert r.action == "denied"
    assert r.speak == msg("telegram.send.no_contacts", "pl")
    assert not d.awaits_confirmation and _out_files(tmp_path) == []


def test_telegram_send_ambiguous_alias_denied(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_contacts(tmp_path, {"contacts": [
        *_CONTACTS["contacts"],
        {"name": "Anna Kowalska", "aliases": ["Ani"]}]})
    r = d.dispatch("telegram_send", {"who": "Ani", "text": "kup mleko"}, "pl")
    assert r.action == "denied"
    assert "Anna" in r.speak
    assert not d.awaits_confirmation and _out_files(tmp_path) == []


def test_telegram_send_empty_text_denied(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_contacts(tmp_path, _CONTACTS)
    r = d.dispatch("telegram_send", {"who": "Ani", "text": "  "}, "pl")
    assert r.action == "denied" and r.speak == msg("telegram.reply.empty", "pl")
    assert not d.awaits_confirmation


def test_telegram_send_too_long_text_denied(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_contacts(tmp_path, _CONTACTS)
    r = d.dispatch("telegram_send",
                   {"who": "Ani", "text": "x" * (TEXT_MAX + 1)}, "pl")
    assert r.action == "denied" and r.speak == msg("telegram.reply.too_long", "pl")
    assert not d.awaits_confirmation


def test_telegram_send_replaces_pending_reply_and_the_other_way(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_contacts(tmp_path, _CONTACTS)
    _write_last(tmp_path, {"name": "Ala"})
    calls: list = []
    d._wait_outcome = _recorder("sent", calls)
    d.dispatch("telegram_reply", {"text": "pierwszy"}, "pl")
    later = d.dispatch("telegram_send", {"who": "Ani", "text": "drugi"}, "pl")
    assert later.action == "pending"
    done = d.dispatch("apply_change", {}, "pl")
    assert done.action == "confirmed"
    assert len(_out_files(tmp_path)) == 1
    payload = json.loads(_out_files(tmp_path)[0].read_text(encoding="utf-8"))
    assert payload == {"to": "Anna", "text": "drugi"}

    # a fresh spool: the first phase left its request file behind, and the
    # sweep only removes done files, not requests.
    for stale in (tmp_path / "telegram-out").glob("*.json"):
        stale.unlink()
    d2, _ = _dispatcher(tmp_path)
    d2._wait_outcome = _recorder("sent", [])
    d2.dispatch("telegram_send", {"who": "Olka", "text": "trzeci"}, "pl")
    later2 = d2.dispatch("telegram_reply", {"text": "czwarty"}, "pl")
    assert later2.action == "pending"
    done2 = d2.dispatch("apply_change", {}, "pl")
    assert done2.action == "confirmed"
    assert len(_out_files(tmp_path)) == 1
    payload2 = json.loads(_out_files(tmp_path)[0].read_text(encoding="utf-8"))
    assert payload2 == {"to": "last", "text": "czwarty"}


def test_telegram_send_contact_gone_between_question_and_confirmation(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_contacts(tmp_path, _CONTACTS)
    calls: list = []
    d._wait_outcome = _recorder("no_contact", calls)
    d.dispatch("telegram_send", {"who": "Ani", "text": "kup mleko"}, "pl")
    r = d.dispatch("apply_change", {}, "pl")
    assert r.action == "denied" and r.data["outcome"] == "no_contact"
    assert r.speak == msg("telegram.send.gone", "pl")
    assert len(calls) == 1


# ----- dispatcher: telegram.read_last / telegram.read_all --------------------


def _read_recorder(outcome: str, count: int, calls: list) -> object:
    """A wait_read stand-in: records the request id, answers the pair."""
    def wait(runtime: Path, request_id: str, timeout_s: float = 5.0):
        calls.append(request_id)
        return outcome, count
    return wait


def _read_files(tmp_path: Path) -> list[Path]:
    rd = tmp_path / "telegram-read"
    return sorted(rd.glob("*.json")) if rd.exists() else []


@pytest.mark.parametrize("intent, what", [
    ("telegram_read_last", "last"),
    ("telegram_read", "all"),
])
def test_read_stages_one_request_and_speaks_nothing(tmp_path, intent, what):
    d, _ = _dispatcher(tmp_path)
    calls: list = []
    d._wait_read = lambda runtime, request_id, **kw: (
        calls.append(request_id) or ("read", 2))
    r = d.dispatch(intent, {}, "pl")
    assert len(calls) == 1
    staged = _read_files(tmp_path)
    assert len(staged) == 1
    assert json.loads(staged[0].read_text(encoding="utf-8")) == {"what": what}
    # the bridge speaks the messages itself, so Jessica says nothing.
    assert r.speak == "" and r.action == "tool"
    assert r.data == {"intent": "telegram_read", "outcome": "read", "count": 2}
    assert _out_files(tmp_path) == []          # a read writes nothing out


@pytest.mark.parametrize("outcome, count, phrase", [
    ("read", 0, "telegram.read.none"),
    ("unknown", 0, "telegram.read.unknown"),
    ("speak_failed", 0, "telegram.read.failed"),
])
def test_read_outcomes_say_what_happened(tmp_path, outcome, count, phrase):
    d, _ = _dispatcher(tmp_path)
    d._wait_read = _read_recorder(outcome, count, [])
    r = d.dispatch("telegram_read_last", {}, "pl")
    assert r.speak == msg(phrase, "pl")
    assert r.action == ("tool" if outcome == "read" else "denied")
    assert r.data == {"intent": "telegram_read", "outcome": outcome,
                      "count": count}


def test_read_unknown_phrase_english(tmp_path):
    d, _ = _dispatcher(tmp_path)
    d._wait_read = _read_recorder("unknown", 0, [])
    r = d.dispatch("telegram_read_last", {}, "en")
    assert r.speak == msg("telegram.read.unknown", "en")


def test_read_unstaged_fails_without_waiting(tmp_path, monkeypatch):
    d, _ = _dispatcher(tmp_path)
    calls: list = []
    d._wait_read = lambda runtime, request_id, **kw: (
        calls.append(request_id) or ("read", 2))
    monkeypatch.setattr(telegram_reply_module, "read_request",
                        lambda runtime, what: "")
    r = d.dispatch("telegram_read_last", {}, "pl")
    assert r.action == "denied"
    assert r.speak == msg("telegram.read.failed", "pl")
    assert r.data == {"intent": "telegram_read", "outcome": "not_staged"}
    # nothing was staged, so no answer can arrive: no wait happened.
    assert calls == []


def test_read_keeps_a_pending_reply(tmp_path):
    d, _ = _dispatcher(tmp_path)
    _write_last(tmp_path, {"name": "Ala"})
    d._wait_outcome = _recorder("sent", [])
    d._wait_read = _read_recorder("read", 2, [])
    ask = d.dispatch("telegram_reply", {"text": "będę za godzinę"}, "pl")
    assert ask.action == "pending"
    r = d.dispatch("telegram_read_last", {}, "pl")
    assert r.speak == "" and r.action == "tool"
    assert d.awaits_confirmation          # the read did not touch the pending
    done = d.dispatch("apply_change", {}, "pl")
    assert done.action == "confirmed" and done.data["outcome"] == "sent"
    assert len(_out_files(tmp_path)) == 1
    payload = json.loads(_out_files(tmp_path)[0].read_text(encoding="utf-8"))
    assert payload == {"to": "last", "text": "będę za godzinę"}
