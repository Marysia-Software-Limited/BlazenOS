"""Tier 0 — nightly self-improvement (continuous learning phase 4, 2026-12-21):
guards, what is learned and what never is, LLM-review validation through the
real triggers, versioned apply + rollback, and a full run on a fake day."""

from __future__ import annotations

import json
import wave
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
    CommandIndex,
    IntentMatcher,
    load_examples,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
    Deps,
    Example,
    NightlyCfg,
    ReviewItem,
    executed_examples,
    foreign_gpu_mib,
    learnable,
    merge_examples,
    review,
    review_items,
    rollback,
    run,
    snapshot,
    wait_for_gpu,
    write_report,
)

REPO = Path(__file__).resolve().parents[3]
INTENTS = yaml.safe_load((REPO / "configs" / "intents" / "system.yaml").read_text(
    encoding="utf-8"))["intents"]
SEED = yaml.safe_load((REPO / "configs" / "command-examples.yaml").read_text(
    encoding="utf-8"))
ALLOWED = set(SEED["intents"])
MATCHER = IntentMatcher(INTENTS)
CFG = NightlyCfg(enabled=True, owner_sim=0.45, examples_per_intent=3)
T0 = datetime(2026, 12, 21, 18, 0).astimezone()


def _at(s: float) -> str:
    return (T0 + timedelta(seconds=s)).isoformat()


class _Bow:
    def embed(self, texts, *, kind="passage"):  # noqa: ANN001, ARG002
        out = []
        for t in texts:
            v = np.zeros(128)
            for w in t.lower().split():
                v[zlib.crc32(w.encode()) % 127] += 1.0
            v[127] = 0.1
            out.append(v.tolist())
        return out


# -- guards ------------------------------------------------------------------------


def test_window_and_config_parse():
    cfg = NightlyCfg.from_config({"enabled": True, "window": "02:00-07:00",
                                  "whisper": {"server_cmd": "py srv.py"}})
    assert cfg.in_window(T0.replace(hour=2)) and cfg.in_window(T0.replace(hour=6))
    assert not cfg.in_window(T0.replace(hour=7)) and not cfg.in_window(T0.replace(hour=14))
    assert cfg.whisper_cmd == ("py", "srv.py")
    assert NightlyCfg.from_config(None).enabled is False  # appliance default


def test_the_shipped_budget_covers_a_day_of_segments():
    """24.12: 2278 segments waited for another night; the default was too small."""
    shipped = yaml.safe_load((REPO / "configs" / "learning.yaml").read_text(encoding="utf-8"))
    budget = NightlyCfg.from_config(shipped["nightly"]).max_segments
    assert budget == int(shipped["nightly"]["max_segments"])
    assert budget >= 6000, f"max_segments={budget}: a day of segments waits for the next night"


def test_gpu_guard_counts_only_foreign_vram():
    out = "111, 600\n222, 5000\n333, 300\n"

    def fake(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        return SimpleNamespace(stdout=out)

    assert foreign_gpu_mib((333,), run=fake) == 5600

    def missing(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        raise FileNotFoundError

    assert foreign_gpu_mib(run=missing) == 0  # no NVIDIA GPU → nothing to guard


@pytest.mark.parametrize(
    ("held", "wait_min", "window_over", "left", "minutes"),
    [
        # 26.12: the coding model held 22 GB at 02:00 and was gone at 02:18.
        pytest.param([22342, 22342, 900], 45, False, 900, 2, id="a model that unloads"),
        pytest.param([9000] * 4, 3, False, 9000, 3, id="a game, up to the limit"),
        pytest.param([100], 45, False, 100, 0, id="a free gpu"),
        pytest.param([9000], 45, True, 9000, 0, id="the window ended"),
        pytest.param([9000], 0, False, 9000, 0, id="waiting switched off"),
    ],
)
def test_how_long_the_run_waits_for_the_gpu(held, wait_min, window_over, left, minutes):
    probes, slept = iter(held), []
    assert wait_for_gpu(NightlyCfg(gpu_wait_min=wait_min), probe=lambda: next(probes),
                        sleep=slept.append, give_up=lambda: window_over) == left
    assert slept == [60.0] * minutes


# -- what is learned ---------------------------------------------------------------


def test_never_learns_deleting_or_context_dependent_phrases():
    assert not learnable("usuń wszystkie notatki")
    assert not learnable("wyłącz to")  # "to" = whatever is playing now
    assert learnable("dawaj następny")
    assert learnable("wyłącz to radio w kuchni bo gra za głośno")


def test_executed_command_is_an_example_unless_the_user_objected():
    events = [
        {"ts": _at(0), "outcome": "executed", "intent": "music_next", "text": "Dżesika, dawaj następny."},
        {"ts": _at(60), "outcome": "executed", "intent": "volume_up", "text": "podgłośnij"},
        {"ts": _at(65), "outcome": "negative_reaction", "intent": "", "text": "nie!"},
        {"ts": _at(120), "outcome": "executed", "intent": "reboot", "text": "zrestartuj się"},
    ]
    assert executed_examples(events, ALLOWED) == [Example("music_next", "dawaj następny", "executed")]


def test_review_picks_misses_and_unanswered_owner_wakes_only():
    events = [{"ts": _at(0), "outcome": "not_understood", "text": "Dżesika, daj coś z jazzu"},
              {"ts": _at(300), "outcome": "executed", "intent": "volume_up", "text": "głośniej"}]
    heard = [
        {"ts": _at(100), "text": "Dżesika, co teraz gra?", "speaker_sim": 0.7, "logprob": -0.3},
        {"ts": _at(305), "text": "Dżesika, głośniej", "speaker_sim": 0.7, "logprob": -0.3},  # reacted
        {"ts": _at(500), "text": "Dżesika, co teraz gra?", "speaker_sim": 0.1, "logprob": -0.3},  # TV
        {"ts": _at(600), "text": "co teraz gra", "speaker_sim": 0.9, "logprob": -0.3},  # no name
        {"ts": _at(700), "text": "Dżesika, puść radio", "speaker_sim": 0.9, "logprob": -2.5},  # unclear
    ]
    items = review_items(events, heard, CFG)
    assert [(i.text, i.origin) for i in items] == [
        ("daj coś z jazzu", "not_understood"), ("co teraz gra?", "heard")]


def _cands(_text: str) -> list[tuple[str, list[str]]]:
    return [("music_play", ["zagraj jazz"]), ("music_next", ["następny utwór"]),
            ("add_reminder", ["przypomnij mi o lekach o ósmej"])]


def _review(text: str, reply: str):  # noqa: ANN202
    return review([ReviewItem(text, "heard")], candidates=_cands, matcher=MATCHER,
                  allowed=ALLOWED, chat=lambda _u, _s: reply)[0]


def test_review_accepts_only_what_the_real_triggers_confirm():
    ok = _review("daj coś z jazzu",
                 '{"do_dzesiki": true, "polecenie": "music_play", "zdanie": "zagraj jazz"}')
    assert (ok.verdict, ok.intent) == ("accepted", "music_play")
    echo = _review("dawaj następny",  # LLM echoed the words — no trigger confirms it
                   '{"do_dzesiki": true, "polecenie": "music_next", "zdanie": "dawaj następny"}')
    assert echo.verdict == "invalid"
    other = _review("dawaj następny",  # a command that was not offered
                    '{"do_dzesiki": true, "polecenie": "volume_up", "zdanie": "głośniej"}')
    assert other.verdict == "invalid"
    chat = _review("no i on nie przyjdzie", '{"do_dzesiki": false, "polecenie": null}')
    assert chat.verdict == "not_for_jessica"
    junk = _review("cokolwiek", "nie wiem")
    assert junk.verdict == "invalid"


def test_review_survives_a_dead_llm():
    def boom(_u: str, _s: str) -> str:
        raise OSError("down")

    r = review([ReviewItem("x y z", "heard")], candidates=_cands, matcher=MATCHER,
               allowed=ALLOWED, chat=boom)
    assert r[0].verdict == "error"


# -- apply, versions, rollback --------------------------------------------------------


def test_merge_dedups_against_seed_and_keeps_newest_per_intent(tmp_path):
    p = tmp_path / "ex.jsonl"
    seed = {("music_next", "następny utwór")}
    new = [Example("music_next", t, "executed") for t in
           ["następny utwór", "dawaj dalej", "kolejny proszę", "lecimy dalej", "dalej"]]
    added = merge_examples(p, new, seed, cap=3, now=T0)
    assert added["music_next"] == 4
    rows = [json.loads(x)["text"] for x in p.read_text(encoding="utf-8").splitlines()]
    assert rows == ["kolejny proszę", "lecimy dalej", "dalej"]
    assert merge_examples(p, new[-1:], seed, cap=3, now=T0)["music_next"] == 0


def test_rollback_restores_the_state_before_that_night(tmp_path):
    learn = tmp_path
    ex, lex = learn / "command-examples.jsonl", learn / "lexicon-boost.yaml"
    lex.write_text("phrases: [a]\n", encoding="utf-8")
    snapshot(learn, "2026-12-21", [ex, lex])
    ex.write_text('{"intent": "music_next", "text": "zły przykład"}\n', encoding="utf-8")
    lex.write_text("phrases: [a, b]\n", encoding="utf-8")
    assert set(rollback(learn, "2026-12-21", [ex, lex])) == {ex.name, lex.name}
    assert not ex.exists()  # it did not exist before that night
    assert lex.read_text(encoding="utf-8") == "phrases: [a]\n"


def test_learned_deleting_rows_are_never_loaded(tmp_path):
    p = tmp_path / "ex.jsonl"
    p.write_text('{"intent": "list_notes", "text": "usuń moje notatki"}\n'
                 '{"intent": "list_notes", "text": "pokaż co zapisałam"}\n', encoding="utf-8")
    texts = {t for _, t in load_examples(SEED, p)}
    assert "pokaż co zapisałam" in texts and "usuń moje notatki" not in texts


# -- a whole night on a fake day ----------------------------------------------------------


class _Whisper:
    def __init__(self, texts: dict[int, str]) -> None:
        self.texts = texts

    def transcribe(self, pcm):  # noqa: ANN001, ANN201
        return self.texts.get(len(pcm), ""), -0.2


class _Voice:
    def similarity(self, _pcm):  # noqa: ANN001, ANN201
        return 0.8


def _day(state: Path) -> None:
    day = state / "heard" / "2026-12-21"
    day.mkdir(parents=True)
    rows = []
    for i, n in enumerate((16000, 16001)):
        f = f"18000{i}.wav"
        with wave.open(str(day / f), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(np.zeros(n, dtype=np.int16).tobytes())
        rows.append({"ts": _at(1000 + i), "file": f, "dur": 1.0, "playing": False})
    (day / "index.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows),
                                     encoding="utf-8")


def _deps(reply: str) -> Deps:
    emb = _Bow()
    return Deps(seed=SEED, matcher=MATCHER, embedder=emb, candidates=_cands,
                chat=lambda _u, _s: reply, voice=_Voice(),
                whisper=_Whisper({16000: "Dżesika, daj coś z jazzu", 16001: ""}))


def test_a_night_learns_reviews_rebuilds_and_reports(tmp_path):
    state = tmp_path
    _day(state)
    (state / "learning").mkdir()
    (state / "learning" / "events.jsonl").write_text(json.dumps(
        {"ts": _at(0), "outcome": "executed", "intent": "music_next",
         "text": "dawaj następny"}) + "\n", encoding="utf-8")
    reply = '{"do_dzesiki": true, "polecenie": "music_play", "zdanie": "zagraj jazz"}'
    now = T0 + timedelta(hours=8)  # 02:00 next day

    dry = run(state, CFG, _deps(reply), now, dry_run=True)
    assert dry.transcribe.segments == 2 and dry.transcribe.wake_mentions == 1
    assert dry.added == {"music_next": 1, "music_play": 1}
    assert not (state / "learning" / "command-examples.jsonl").exists()

    rep = run(state, CFG, _deps(reply), now)  # transcripts were cached by the dry run
    assert rep.transcribe.segments == 0
    assert rep.added == {"music_next": 1, "music_play": 1}
    assert rep.lexicon_added == 1
    idx = CommandIndex.load(state / "command-index", _Bow())
    assert idx is not None and "daj coś z jazzu" in idx.texts
    md = write_report(state / "learning", rep)
    assert "music_play: +1" in md.read_text(encoding="utf-8")
    assert rep.summary_pl().startswith("W nocy przybyły mi dwa nowe sformułowania poleceń")
    assert "2 new ways" in rep.summary_en()

    again = run(state, CFG, _deps(reply), now + timedelta(days=1))
    assert again.transcribe.segments == 0 and again.added == {}  # nothing new


def test_the_run_yields_the_gpu_when_the_window_closes(tmp_path):
    _day(tmp_path)
    (tmp_path / "learning").mkdir()
    rep = run(tmp_path, CFG, _deps("{}"), T0 + timedelta(hours=8), dry_run=True,
              stop=lambda: True)
    assert rep.transcribe.segments == 0 and rep.transcribe.skipped_budget == 2
    assert any("kolejną noc" in n for n in rep.notes)
