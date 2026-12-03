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


def test_expand_diacritic_groups_diacritic_variant_first():
    out = _expand_trigger("g(ł|l)o(ś|s)niej")
    assert out[0] == "głośniej"  # canonical spelling leads
    assert "glosniej" in [v.replace("ł", "l") for v in out] or len(out) == 4


def test_expand_anchored_alternation_yields_each_word():
    out = _expand_trigger("^(stop|cicho|wystarczy)$")
    assert out == ["stop", "cicho", "wystarczy"]


def test_expand_optional_group():
    out = _expand_trigger("say (that|it) again")
    assert "say that again" in out and "say it again" in out
    assert "volume up" in _expand_trigger("(volume|louder) (up|higher)?")


def test_expand_skips_regexy_patterns():
    assert _expand_trigger(r"przypomnij .* o \d+") == []
    # A bare `,?` outside any group survives group expansion — must be dropped.
    assert all("?" not in v for v in _expand_trigger("jessica,? (what|who)"))


# ----- correction -------------------------------------------------------------


def test_correct_repairs_real_misread_stop():
    # Observed live 2026-08-27 (paul, radio playing): "Dżesika, stop!" came
    # back from whisper as "Jeszcze karp! Top!" (conf 0.39).
    out, hits = Lexicon.build().correct("Jeszcze karp! Top!")
    assert "stop" in out
    assert hits


def test_correct_repairs_station_name_pl():
    out, _ = Lexicon.build().correct("włącz trujke")
    assert "Trójka" in out
    out2, _ = Lexicon.build().correct("włącz radio nowy śfiat")
    assert "Radio Nowy Świat" in out2


def test_correct_repairs_english_command():
    out, _ = Lexicon.build().correct("which time is it")
    assert out == "what time is it"


def test_correct_leaves_exact_transcripts_alone():
    lex = Lexicon.build()
    for text in ("Jessica, włącz trójkę.", "zagraj radio kraków", "głośniej",
                 "Dżesika, zatrzymaj muzykę"):
        out, hits = lex.correct(text)
        assert out == text
        assert not hits


def test_correct_protects_exact_command_from_terse_form_attractor():
    """Live 2026-10-10: 'Dżesika, zadzwoń do błazna.' was 'repaired' into
    'zadzwoń dzwoń błazen' — the inner 'do błazna' window fuzzy-matched
    'dzwoń błazen', the terse-form expansion of call_peer's OTHER trigger,
    and the mangled text matched no call_peer trigger at all. An exact
    lexicon phrase present in the transcript must freeze every window it
    covers; both peers ride the same trigger shape."""
    lex = Lexicon.build()
    for text in ("Dżesika, zadzwoń do błazna.", "Dżesika, zadzwoń do bereta."):
        out, hits = lex.correct(text)
        assert out == text
        assert not hits


def test_correct_never_spans_punctuation():
    # "Jessica, włącz" glued across the comma must NOT fuzzy-repair into a
    # lookalike command phrase and eat the verb.
    out, _ = Lexicon.build().correct("Jessica, włącz trójkę.")
    assert "włącz" in out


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


def test_missing_catalogs_never_break_build(monkeypatch, tmp_path):
    monkeypatch.setenv("BLAZEN_ONTOLOGY", str(tmp_path / "missing.json"))
    lex = Lexicon.build()
    assert lex.tiers  # intents/radio from repo configs still present


# ----- hotwords ---------------------------------------------------------------


def test_hotwords_lead_with_wake_and_respect_cap():
    hw = Lexicon.build().hotwords(120)
    assert hw.startswith("Dżesika, Jessica")  # Polish-first, wake name first
    assert "Trójka" in hw  # station proper names beat their aliases
    assert len(hw) <= 120


def test_hotwords_tiny_budget_is_safe():
    hw = Lexicon.build().hotwords(10)
    assert hw == "Dżesika"


def test_common_words_never_repaired_into_entities():
    # Live incident 2026-08-29 15:04: ambient "…to jednak zwiększa…" had
    # "jednak" repaired to the station "Jedynka" (ratio 0.83) inside a
    # false-wake window — and the radio started unasked. Function words are
    # never a misheard entity.
    lex = Lexicon.build()
    for text in ("to jednak zwiększa", "jutro będzie lepiej", "no dobra",
                 "jeszcze chwila", "przecież wiesz"):
        out, hits = lex.correct(text)
        assert out == text, f"{text!r} got repaired: {hits}"


def test_genuine_station_typo_still_repaired():
    # The stoplist must not kill real entity repairs.
    out, _ = Lexicon.build().correct("włącz jedynkie")
    assert "Jedynka" in out


def test_top_level_alternation_survives_a_regexy_sibling():
    """2026-09-11: "wiadomo(ś|s)\\w*|wie(ś|s)ci|…" lost ALL its phrases to the
    one \\w* branch — "jakie wieści" had no lexicon entry and misheard news
    asks were never repaired. Top-level alternatives are screened separately."""
    from blazend.domains.voice_input.adapters.rpi5.asr.lexicon import _expand_trigger
    got = _expand_trigger("wiadomo(ś|s)\\w*|jakie wie(ś|s)ci|co (nowego|s(ł|l)ycha(ć|c))")
    assert "jakie wieści" in got
    assert "co nowego" in got and "co słychać" in got
    assert not any("\\w" in g for g in got)  # the regexy branch stayed out


def test_repair_never_grows_the_window():
    """A repair may respell or shrink, never ADD words: "jak jest" must not
    become "jaka jest data" (found 2026-09-11)."""
    from blazend.domains.voice_input.adapters.rpi5.asr.lexicon import Lexicon
    lex = Lexicon()
    lex._add(1, "jaka jest data")
    lex._add(1, "jakie wieści")
    out, hits = lex.correct("no wiesz jak jest", fuzzy_ratio=0.78)
    assert out == "no wiesz jak jest" and not hits
    out2, hits2 = lex.correct("jakie wyjści", fuzzy_ratio=0.78)
    assert out2 == "jakie wieści" and hits2


def test_everyday_words_are_not_repaired_into_commands():
    """Journal audit 2026-12-03: TV speech had ordinary words rewritten into
    command/station words ("więc"→"wieści" then matched news_brief)."""
    from blazend.domains.voice_input.adapters.rpi5.asr.lexicon import Lexicon
    lex = Lexicon()
    for phrase in ("wieści", "zostaw", "cicho", "zatwierdź", "przycisz",
                   "wykonaj", "odbieram"):
        lex._add(1, phrase)
    lex._add(2, "Jedynka")
    lex._add(2, "Kraków")
    lex._add(3, "Cham")
    for text in ("więc to rozpływa się", "jeszcze jedną rzecz", "jedynie na liczbę",
                 "nie został wykonany", "ich dom", "innych krajów",
                 "tymi ruchami mam", "stwierdza fakt", "przyciski mikroswitche",
                 "Postawi dom", "odbierać zarzuty"):
        out, hits = lex.correct(text, fuzzy_ratio=0.78)
        assert out == text and not hits, (text, hits)


def test_single_token_never_repaired_into_tak_or_nie():
    """"także"→"tak" / "niego"→"nie" would answer a pending "Potwierdzasz?"
    with a word nobody said (paul journal 2026-11)."""
    from blazend.domains.voice_input.adapters.rpi5.asr.lexicon import Lexicon
    lex = Lexicon()
    lex._add(1, "tak")
    lex._add(1, "nie")
    lex._add(1, "stop")
    for text in ("no taka sprawa", "to takoż", "do niej", "nieco dalej"):
        out, hits = lex.correct(text, fuzzy_ratio=0.6)
        assert out == text and not hits, (text, hits)
    # a 4-letter command target is still repairable
    assert lex.correct("Top!", fuzzy_ratio=0.78)[0] == "stop!"


def test_multi_token_repair_must_hold_token_by_token():
    """"po pierwsze"→"program pierwszy", "co mam na sobie"→"co mam na dziś",
    "jak będzie"→"jakie budziki" (paul 2026-11): the span ratio cleared on the
    shared words while one token was a different word."""
    from blazend.domains.voice_input.adapters.rpi5.asr.lexicon import Lexicon
    lex = Lexicon()
    for phrase in ("program pierwszy", "co mam na dziś", "jakie budziki",
                   "jakie wieści"):
        lex._add(1, phrase)
    for text in ("po pierwsze współczuję", "co mam na sobie", "jak będzie wyglądać"):
        out, hits = lex.correct(text, fuzzy_ratio=0.78)
        assert out == text and not hits, (text, hits)
    assert lex.correct("jakie wyjści", fuzzy_ratio=0.78)[0] == "jakie wieści"
