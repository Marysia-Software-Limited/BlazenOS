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

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.telegram_reply import (
    NAME_MAX,
    TEXT_MAX,
    clean_text,
    last_name,
    send_request,
    sweep,
    wait_outcome,
)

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
