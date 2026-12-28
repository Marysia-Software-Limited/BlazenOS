"""Tier 0 — the incremental sentence slicer for streaming TTS."""
from __future__ import annotations

import pytest

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.sentences import SentenceSlicer


def _feed_all(chunks: list[str]) -> list[str]:
    s = SentenceSlicer()
    out: list[str] = []
    for c in chunks:
        out += s.feed(c)
    out += s.flush()
    return out


def test_emits_sentence_only_once_terminal_plus_space_seen():
    s = SentenceSlicer()
    assert s.feed("Cześć") == []
    assert s.feed("!") == []          # terminal at end-of-buffer → wait
    assert s.feed(" Jak") == ["Cześć!"]  # space confirms the boundary
    assert s.flush() == ["Jak"]


@pytest.mark.parametrize(("chunks", "sentences"), [
    pytest.param(["To jest pierwsze. To drugie! A trzecie?"],
                 ["To jest pierwsze.", "To drugie!", "A trzecie?"], id="three-in-one-chunk"),
    # Tokens arrive one fragment at a time, as from an LLM stream.
    pytest.param(["Dwa", " plus", " dwa", " to", " cztery", ".", " Koniec", "."],
                 ["Dwa plus dwa to cztery.", "Koniec."], id="across-token-boundaries"),
    pytest.param(["Kup mleko, chleb, jajka itd. ", "Reszta potem."],
                 ["Kup mleko, chleb, jajka itd. Reszta potem."], id="abbreviation-itd"),
    pytest.param(["Owoce, np. jabłka i gruszki, są zdrowe. ", "To wszystko."],
                 ["Owoce, np. jabłka i gruszki, są zdrowe.", "To wszystko."],
                 id="abbreviation-np-mid-sentence"),
    pytest.param(["Pi to około 3.14 w przybliżeniu. ", "Tak."],
                 ["Pi to około 3.14 w przybliżeniu.", "Tak."], id="decimal-point"),
    pytest.param(["Spotkałem J. Kowalskiego wczoraj. ", "Miło."],
                 ["Spotkałem J. Kowalskiego wczoraj.", "Miło."], id="single-letter-initial"),
    pytest.param(["No więc... ", "Tak myślę."], ["No więc...", "Tak myślę."],
                 id="ellipsis-is-one-boundary"),
    # "1." / "2." are list markers, not standalone sentences.
    pytest.param(["1. Koty są niezależne. ", "2. Lubią spać. ", "3. Mruczą."],
                 ["1. Koty są niezależne.", "2. Lubią spać.", "3. Mruczą."],
                 id="list-ordinal-stays-with-its-item"),
    pytest.param(["To było w 2024. ", "Potem przyszedł rok 2025."],
                 ["To było w 2024.", "Potem przyszedł rok 2025."],
                 id="four-digit-year-ends-a-sentence"),
    pytest.param(["Hello there. ", "How are you?"], ["Hello there.", "How are you?"],
                 id="english"),
    pytest.param([""], [], id="empty-input"),
])
def test_slices(chunks, sentences):
    assert _feed_all(chunks) == sentences


def test_flush_returns_unterminated_tail():
    s = SentenceSlicer()
    assert s.feed("Reply with no terminator") == []
    assert s.flush() == ["Reply with no terminator"]
    assert s.flush() == []  # buffer drained
