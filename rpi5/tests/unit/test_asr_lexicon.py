"""Unit tests for the ASR domain lexicon (`asr/lexicon.py`).

Offline: catalogs are the repo configs plus temp JSON files; no model, no
network. PL + EN parity per CLAUDE.md §8 — the corrector must repair both
Polish and English near-misses (EN stays asset-retained even though runtime
is Polish-only).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from blazend.domains.voice_input.adapters.rpi5.asr.lexicon import (
    Lexicon,
    _expand_trigger,
)

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _config_root(monkeypatch, tmp_path):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    # Hermetic: never read a real /var/lib/blazen off the dev box.
    monkeypatch.setenv("BLAZEN_MUSIC_INDEX", str(tmp_path / "no-music.json"))
    monkeypatch.setenv("BLAZEN_AUDIOBOOKS_CATALOG", str(tmp_path / "no-books.json"))
    monkeypatch.setenv("BLAZEN_ONTOLOGY", str(REPO / "configs/ontology/books.json"))


# ----- trigger expansion ------------------------------------------------------


@pytest.mark.parametrize(("pattern", "phrases"), [
    pytest.param("g(ł|l)o(ś|s)niej", ["głośniej", "głosniej", "glośniej", "glosniej"],
                 id="diacritic-spelling-leads"),
    pytest.param("^(stop|cicho|wystarczy)$", ["stop", "cicho", "wystarczy"],
                 id="anchored-alternation"),
    pytest.param("say (that|it) again", ["say that again", "say it again"], id="group"),
    pytest.param("(volume|louder) (up|higher)?",
                 ["volume up", "volume higher", "volume",
                  "louder up", "louder higher", "louder"], id="optional-group"),
    pytest.param(r"przypomnij .* o \d+", [], id="regexy-skipped"),
    # A bare `,?` outside any group survives group expansion — must be dropped.
    pytest.param("jessica,? (what|who)", [], id="bare-optional-dropped"),
])
def test_expand_trigger(pattern, phrases):
    assert _expand_trigger(pattern) == phrases


def test_top_level_alternation_survives_a_regexy_sibling():
    """2026-09-11: "wiadomo(ś|s)\\w*|wie(ś|s)ci|…" lost ALL its phrases to the
    one \\w* branch — "jakie wieści" had no lexicon entry and misheard news
    asks were never repaired. Top-level alternatives are screened separately."""
    got = _expand_trigger("wiadomo(ś|s)\\w*|jakie wie(ś|s)ci|co (nowego|s(ł|l)ycha(ć|c))")
    assert "jakie wieści" in got
    assert "co nowego" in got and "co słychać" in got
    assert not any("\\w" in g for g in got)  # the regexy branch stayed out


# ----- correction -------------------------------------------------------------


@pytest.mark.parametrize(("heard", "repaired"), [
    # Observed live 2026-08-27 (paul, radio playing): "Dżesika, stop!" came
    # back from whisper as "Jeszcze karp! Top!" (conf 0.39).
    pytest.param("Jeszcze karp! Top!", "Jeszcze karp! stop!", id="misread-stop"),
    pytest.param("włącz trujke", "włącz Trójka", id="station"),
    pytest.param("włącz radio nowy śfiat", "włącz Radio Nowy Świat", id="station-words"),
    # The stoplist ("jednak") must not kill real entity repairs.
    pytest.param("włącz jedynkie", "włącz Jedynka", id="station-near-a-stopword"),
    pytest.param("which time is it", "what time is it", id="english-command"),
])
def test_correct_repairs(heard, repaired):
    out, hits = Lexicon.build().correct(heard)
    assert out == repaired
    assert hits


@pytest.mark.parametrize("text", [
    # Exact transcripts. "Jessica, włącz" glued across the comma must NOT
    # fuzzy-repair into a lookalike command phrase and eat the verb.
    "Jessica, włącz trójkę.", "zagraj radio kraków", "głośniej",
    "Dżesika, zatrzymaj muzykę",
    # Live 2026-10-10: 'zadzwoń do błazna' was 'repaired' into 'zadzwoń dzwoń
    # błazen' — the inner 'do błazna' window fuzzy-matched 'dzwoń błazen', the
    # terse-form expansion of call_peer's OTHER trigger, and the mangled text
    # matched no call_peer trigger at all. An exact lexicon phrase freezes
    # every window it covers; both peers ride the same trigger shape.
    "Dżesika, zadzwoń do błazna.", "Dżesika, zadzwoń do bereta.",
    # Live 2026-08-29 15:04: ambient "…to jednak zwiększa…" had "jednak"
    # repaired to the station "Jedynka" (ratio 0.83) inside a false-wake
    # window — and the radio started unasked. Function words are never a
    # misheard entity.
    "to jednak zwiększa", "jutro będzie lepiej", "no dobra", "jeszcze chwila",
    "przecież wiesz",
])
def test_correct_leaves_alone(text):
    assert Lexicon.build().correct(text) == (text, [])


def test_correct_uses_music_catalog(monkeypatch, tmp_path):
    index = tmp_path / "music-index.json"
    index.write_text(json.dumps({
        "version": 1,
        "tracks": [{"title": "Autobiografia", "artist": "Perfect", "album": "UNU"}],
    }), encoding="utf-8")
    monkeypatch.setenv("BLAZEN_MUSIC_INDEX", str(index))
    out, hits = Lexicon.build().correct("zagraj autobiografia perfekt")
    assert "Perfect" in out
    assert hits


# ----- hotwords ---------------------------------------------------------------


def test_hotwords_lead_with_wake_and_respect_cap():
    hw = Lexicon.build().hotwords(120)
    assert hw.startswith("Dżesika, Jessica")  # Polish-first, wake name first
    assert "Trójka" in hw  # station proper names beat their aliases
    assert len(hw) <= 120


def test_hotwords_tiny_budget_is_safe():
    hw = Lexicon.build().hotwords(10)
    assert hw == "Dżesika"


# ----- what a small vocabulary may and may not repair --------------------------


def _commands(*phrases: str) -> Lexicon:
    lex = Lexicon()
    for phrase in phrases:
        lex._add(1, phrase)
    return lex


def test_repair_never_grows_the_window():
    """A repair may respell or shrink, never ADD words: "jak jest" must not
    become "jaka jest data" (found 2026-09-11)."""
    lex = _commands("jaka jest data", "jakie wieści")
    assert lex.correct("no wiesz jak jest", fuzzy_ratio=0.78) == ("no wiesz jak jest", [])


@pytest.mark.parametrize("text", [
    "więc to rozpływa się", "jeszcze jedną rzecz", "jedynie na liczbę",
    "nie został wykonany", "ich dom", "innych krajów", "tymi ruchami mam",
    "stwierdza fakt", "przyciski mikroswitche", "Postawi dom", "odbierać zarzuty",
])
def test_everyday_words_are_not_repaired_into_commands(text):
    """Journal audit 2026-12-03: TV speech had ordinary words rewritten into
    command/station words ("więc"→"wieści" then matched news_brief)."""
    lex = _commands("wieści", "zostaw", "cicho", "zatwierdź", "przycisz",
                    "wykonaj", "odbieram")
    lex._add(2, "Jedynka")
    lex._add(2, "Kraków")
    lex._add(3, "Cham")
    assert lex.correct(text, fuzzy_ratio=0.78) == (text, [])


def test_single_token_never_repaired_into_tak_or_nie():
    """"także"→"tak" / "niego"→"nie" would answer a pending "Potwierdzasz?"
    with a word nobody said (paul journal 2026-11)."""
    lex = _commands("tak", "nie", "stop")
    for text in ("no taka sprawa", "to takoż", "do niej", "nieco dalej"):
        assert lex.correct(text, fuzzy_ratio=0.6) == (text, []), text
    # a 4-letter command target is still repairable
    assert lex.correct("Top!", fuzzy_ratio=0.78)[0] == "stop!"


def test_multi_token_repair_must_hold_token_by_token():
    """"po pierwsze"→"program pierwszy", "co mam na sobie"→"co mam na dziś",
    "jak będzie"→"jakie budziki" (paul 2026-11): the span ratio cleared on the
    shared words while one token was a different word."""
    lex = _commands("program pierwszy", "co mam na dziś", "jakie budziki", "jakie wieści")
    for text in ("po pierwsze współczuję", "co mam na sobie", "jak będzie wyglądać"):
        assert lex.correct(text, fuzzy_ratio=0.78) == (text, []), text
    out, hits = lex.correct("jakie wyjści", fuzzy_ratio=0.78)
    assert out == "jakie wieści" and hits
