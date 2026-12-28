"""Tier 0 — the nightly scorecard (2026-12-24): the replay set and its
before/after, event rates, the verdict, the report/morning clause, the health
sentence and the command line. Synthetic data only."""

from __future__ import annotations

import json
import subprocess
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import HybridCfg
from blazend.domains.ai_orchestrator.adapters.rpi5.learning import __main__ as entry
from blazend.domains.ai_orchestrator.adapters.rpi5.learning import reports, scorecard
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.scorecard import (
    ScorecardCfg,
    compare,
    event_measures,
    measure,
    replay_set,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
    Report,
    snapshot,
    write_report,
)

DAY = "2026-12-21"
T0 = datetime(2026, 12, 21, 18, 0).astimezone()
SEED = {
    "intents": {
        "lamp_on": {"pl": ["zapal lampę", "zrób jasno w pokoju"], "en": ["light the room"]},
        "radio": {"pl": ["włącz radio kolor"], "en": ["play radio kolor"]},
    }
}
INTENTS = [
    {"name": "lamp_on", "triggers": {"pl": ["^zapal"], "en": []}},
    {
        "name": "radio",
        "triggers": {
            "pl": [r"^włącz radio (?P<station>\w+)"],
            "en": [r"^play radio (?P<station>\w+)"],
        },
    },
]
HYBRID = HybridCfg(enabled=True, accept=0.92, margin=0.03, consider=0.5)


class _Bow:
    calls = 0

    def embed(self, texts, *, kind="passage"):  # noqa: ANN001, ARG002
        self.calls += len(texts)
        out = []
        for t in texts:
            v = np.zeros(128)
            for w in t.lower().split():
                v[zlib.crc32(w.encode()) % 127] += 1.0
            out.append(v.tolist())
        return out


def _learned(state: Path, *rows: tuple[str, str]) -> Path:
    f = state / "learning" / "command-examples.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        "".join(json.dumps({"intent": i, "text": t}) + "\n" for i, t in rows), encoding="utf-8"
    )
    return f


def _measure(state: Path, day: str = DAY, **kw):  # noqa: ANN003, ANN202
    args = {
        "seed": SEED,
        "intents": INTENTS,
        "embedder": _Bow(),
        "hybrid": HYBRID,
        "since": None,
        "remote_offsets": {},
    }
    return measure(state, day, **{**args, **kw})


def _card(items=None, *, before=None, rates=None, rag=None, tests=None, tonight=()):  # noqa: ANN001, ANN202
    items = {"a": [True, ""], "b": [True, ""]} if items is None else items
    acc = sum(1 for r in items.values() if r[0]) / len(items)
    return {
        "replay": {
            "n": len(items),
            "items": items,
            "regressed_tonight": list(tonight),
            "before": {"accuracy": acc if before is None else before, "held_out": None},
            "after": {"accuracy": acc, "held_out": None},
        },
        "events": {"rates": {k: {"value": v, "n": n} for k, (v, n) in (rates or {}).items()}},
        "rag": rag,
        "tests": tests or {},
    }


# -- replay ----------------------------------------------------------------------


def test_the_replay_set_has_both_languages_and_ids_without_text(tmp_path):
    items = replay_set(SEED, _learned(tmp_path, ("lamp_on", "rozjaśnij tu"), ("reboot", "padnij")))
    assert {(i.lang, i.id.split(":")[0]) for i in items} == {
        ("pl", "seed"),
        ("en", "seed"),
        ("pl", "learned"),
    }
    assert len(items) == 6  # an intent outside the seed is not replayed
    assert not any("rozjaśnij" in i.id for i in items)


def test_what_was_learned_tonight_is_not_in_tonights_set(tmp_path):
    f = _learned(tmp_path, ("lamp_on", "rozjaśnij tu"))
    snapshot(tmp_path / "learning", DAY, [f])
    _learned(tmp_path, ("lamp_on", "rozjaśnij tu"), ("lamp_on", "ciemno mi"))
    assert _measure(tmp_path)["replay"]["learned"] == 1
    assert _measure(tmp_path, "2026-12-22")["replay"]["learned"] == 2  # the next night


def test_the_first_night_starts_from_the_seed_alone(tmp_path):
    f = tmp_path / "learning" / "command-examples.jsonl"
    snapshot(tmp_path / "learning", DAY, [f])  # did not exist
    _learned(tmp_path, ("lamp_on", "ciemno mi"))
    rep = _measure(tmp_path)["replay"]
    assert (rep["n"], rep["learned"]) == (5, 0)
    assert rep["before"]["accuracy"] == rep["after"]["accuracy"] == 1.0
    assert rep["before"]["by_route"] == {"direct": 2, "regex": 3}


def test_a_conflicting_lesson_shows_in_the_routes_after_the_night(tmp_path):
    f = _learned(tmp_path)
    snapshot(tmp_path / "learning", DAY, [f])
    _learned(tmp_path, ("radio", "zrób jasno w pokoju"))  # a lamp_on seed sentence
    rep = _measure(tmp_path)["replay"]
    assert rep["before"]["by_route"] == {"direct": 2, "regex": 3}
    # No clear winner any more: the LLM would be asked.
    assert rep["after"]["by_route"] == {"direct": 1, "llm": 1, "regex": 3}


def test_a_trigger_change_shows_as_a_regression_since_the_last_card(tmp_path):
    d = tmp_path / "learning" / "scorecards"
    d.mkdir(parents=True)
    first = _measure(tmp_path)
    (d / f"{DAY}.json").write_text(json.dumps(first), encoding="utf-8")
    assert first["previous"] is None and first["verdict"]["verdict"] == "same"
    broken = [{"name": "radio", "triggers": {"pl": ["^zapal"]}}, *INTENTS]
    card = _measure(tmp_path, "2026-12-22", intents=broken)
    assert card["previous"] == DAY
    assert [i.split("#")[0] for i in card["replay"]["regressed"]] == ["seed:lamp_on"]
    assert card["verdict"]["verdict"] == "worse"
    # The right intent without its station is a loss too.
    deaf = [
        INTENTS[0],
        {"name": "radio", "triggers": {"pl": ["^włącz radio"], "en": ["^play radio"]}},
    ]
    card = _measure(tmp_path, "2026-12-22", intents=deaf)
    assert card["replay"]["after"]["accuracy"] == 1.0
    assert len(card["replay"]["regressed"]) == 2 and card["verdict"]["verdict"] == "worse"


def test_every_sentence_is_embedded_once_and_the_live_index_is_untouched(tmp_path):
    bow = _Bow()
    _measure(tmp_path, embedder=bow)
    assert bow.calls == 5
    assert list(tmp_path.iterdir()) == []  # measuring writes nothing


def test_without_an_embedder_there_is_a_card_but_no_replay(tmp_path):
    card = _measure(tmp_path, embedder=None)
    assert card["replay"] is None and card["notes"]
    assert card["verdict"]["verdict"] == "same"  # not measured is not worse
    scorecard.section(card)


# -- events -----------------------------------------------------------------------


def _ev(outcome: str, s: float) -> dict[str, str]:
    return {"outcome": outcome, "ts": (T0 + timedelta(seconds=s)).isoformat(), "text": "x"}


def test_event_counts_and_rates():
    m = event_measures(
        [
            [
                _ev("executed", 0),
                _ev("negative_reaction", 10),
                _ev("negative_reaction", 12),
                _ev("not_understood", 60),
                _ev("confirmed", 70),
                _ev("executed", 70),
                _ev("denied", 200),
                _ev("repeat_after_prompt", 300),
            ],
            [_ev("negative_reaction", 71)],  # another node: not after that command
        ]
    )
    assert (m["executed"], m["not_understood"], m["confirmations"]) == (2, 1, 2)
    assert (m["negative_reactions"], m["negative_after_command"]) == (3, 1)
    assert m["rates"]["understood"] == {"value": 0.6667, "n": 3}
    assert m["rates"]["confirmation"] == {"value": 0.6667, "n": 3}  # 2 of 3 commands
    assert m["wakes"] is None and m["false_wakes"] is None  # not logged ≠ zero


def test_wakes_are_counted_once_the_events_have_them():
    m = event_measures(
        [
            [
                _ev("wake_fired", 0),
                {**_ev("wake_rejected", 5), "reason": "no_speech"},
                {**_ev("wake_rejected", 6), "reason": "below_threshold"},
            ]
        ]
    )
    assert (m["wakes"], m["false_wakes"]) == (2, 1)
    assert m["rates"]["false_wake"] == {"value": 0.5, "n": 2}


# -- the verdict ------------------------------------------------------------------


def test_one_lost_example_is_worse_even_when_another_is_gained():
    old = _card({"a": [True, ""], "b": [False, ""]})
    v = compare(old, _card({"a": [False, ""], "b": [True, ""]}))
    assert v.verdict == "worse" and "a" in v.reasons[0]
    assert compare(old, _card({"a": [True, ""], "b": [True, ""]})).verdict == "better"
    # tolerances are configuration
    assert (
        compare(
            old, _card({"a": [False, ""], "b": [True, ""]}), ScorecardCfg(max_regressed=1)
        ).verdict
        == "better"
    )


_RAG = {"mrr": 0.8, "hit5": 0.9, "questions": 60}


@pytest.mark.parametrize(
    ("old", "new", "verdict"),
    [
        pytest.param(_card(), _card(), "same", id="no change"),
        pytest.param(None, _card(), "same", id="no previous card"),
        pytest.param(
            _card({"a": [True, ""]}),
            _card({"a": [True, ""], "new": [False, ""]}),
            "same",
            id="a new hard example is not a drop",
        ),
        # the night's own before and after
        pytest.param(None, _card({"a": [False, ""]}, before=1.0), "worse", id="accuracy tonight"),
        pytest.param(None, _card(tonight=["a"]), "worse", id="regressed tonight"),
        # rates decide only on enough events
        pytest.param(
            _card(rates={"understood": (0.9, 49)}),
            _card(rates={"understood": (0.2, 500)}),
            "same",
            id="too few events on one side",
        ),
        pytest.param(
            _card(rates={"understood": (0.9, 60)}),
            _card(rates={"understood": (0.8, 60)}),
            "same",
            id="too small a move",
        ),
        pytest.param(
            _card(rates={"understood": (0.9, 60)}),
            _card(rates={"understood": (0.7, 60)}),
            "worse",
            id="rate down",
        ),
        pytest.param(
            _card(rates={"understood": (0.7, 60)}),
            _card(rates={"understood": (0.9, 60)}),
            "better",
            id="rate up",
        ),
        pytest.param(
            _card(rates={"negative": (0.1, 60)}),
            _card(rates={"negative": (0.4, 60)}),
            "worse",
            id="lower is better for reactions",
        ),
        pytest.param(_card(rag=_RAG), _card(rag={**_RAG, "mrr": 0.5}), "worse", id="rag down"),
        pytest.param(
            _card(rag={**_RAG, "questions": 12}),
            _card(rag={**_RAG, "mrr": 0.5}),
            "same",
            id="too few rag questions",
        ),
        pytest.param(_card(), _card(tests={"fast_passed": False}), "worse", id="tests failed"),
        pytest.param(_card(), _card(tests={"fast_passed": None}), "same", id="tests not run"),
    ],
)
def test_the_verdict_and_the_cards_stay_as_they_were(old, new, verdict):
    was = json.dumps([old, new])
    assert compare(old, new).verdict == verdict
    assert json.dumps([old, new]) == was


# -- the nightly step ---------------------------------------------------------------


def _night(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, health: dict[str, str], **deps):  # noqa: ANN003, ANN202
    monkeypatch.setattr(scorecard, "health_sentence", lambda _t: health)
    rep = Report(day=DAY, started=T0.isoformat())
    rep.rag = {"questions": 20, "mrr_before": 0.5, "mrr_after": 0.6, "hit5_before": 0.7}
    write_report(tmp_path / "learning", rep)
    scorecard.nightly(
        tmp_path, rep, SimpleNamespace(**{"seed": SEED, "embedder": _Bow(), **deps}), {}
    )
    return (
        rep,
        reports.latest(tmp_path),
        (reports.reports_dir(tmp_path) / f"{DAY}.md").read_text(encoding="utf-8"),
    )


def test_a_quiet_night_adds_a_card_and_a_section_but_no_words(tmp_path, monkeypatch):
    rep, stored, md = _night(tmp_path, monkeypatch, {})
    card = scorecard.read_card(tmp_path, DAY)
    assert card is not None and card["rag"] == {"questions": 20, "mrr": 0.6, "hit5": 0.7}
    assert stored["summary"] == rep.summary_pl() and stored["summary_en"] == rep.summary_en()
    assert "items" not in stored["scorecard"]["replay"]
    assert "## Karta wyników" in md and md.rstrip().endswith(f"_{rep.summary_pl()}_")
    assert "zrób jasno" not in json.dumps(card, ensure_ascii=False)


def test_a_change_and_a_health_problem_are_said_in_both_languages(tmp_path, monkeypatch):
    monkeypatch.setattr(
        scorecard, "compare", lambda *_a: scorecard.Verdict("worse", ("replay: 1",))
    )
    rep, stored, md = _night(
        tmp_path, monkeypatch, {"pl": "Brama wymaga uwagi.", "en": "The gate needs attention."}
    )
    assert stored["summary"].startswith(rep.summary_pl() + " Nocny sprawdzian wypadł gorzej")
    assert stored["summary"].endswith("Brama wymaga uwagi.")
    assert "went worse" in stored["summary_en"]
    assert stored["summary_en"].endswith("The gate needs attention.")
    assert md.count(rep.summary_pl()) == 1 and "GORZEJ" in md


def test_a_broken_scorecard_leaves_the_report(tmp_path, monkeypatch):
    def boom(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        raise RuntimeError

    monkeypatch.setattr(scorecard, "measure", boom)
    rep, stored, _md = _night(tmp_path, monkeypatch, {})
    assert stored["summary"] == rep.summary_pl() and "scorecard" not in stored


# -- the gate's health ----------------------------------------------------------------


def _health(status: str, calls: list[list[str]], socks: str = "[]", code: int = 0):  # noqa: ANN202
    def run(argv: list[str], timeout: float) -> SimpleNamespace:  # noqa: ARG001
        calls.append(argv)
        if argv[0] == "systemctl":
            return SimpleNamespace(returncode=code, stdout=socks)
        checks = [
            {"name": "gate", "status": status, "text": "t"},
            {"name": "eval", "status": "off", "text": "t"},
        ]
        return SimpleNamespace(returncode=1, stdout=json.dumps({"checks": checks}))

    return run


def test_health_speaks_only_about_a_problem():
    assert scorecard.health_sentence(1, run=_health("ok", [])) == {}
    said = scorecard.health_sentence(1, run=_health("fail", []))
    assert said == {
        "pl": "Brama modeli wymaga uwagi: sama brama.",
        "en": "The model gate needs attention: the gate itself.",
    }


@pytest.mark.parametrize(("socks", "code"), [("", 0), ("[]", 1)])
def test_health_is_not_asked_when_it_could_wake_a_model(socks, code):
    calls: list[list[str]] = []
    assert scorecard.health_sentence(1, run=_health("fail", calls, socks, code)) == {}
    assert [c[0] for c in calls] == ["systemctl"]


def test_a_slow_health_check_is_given_up():
    def run(argv: list[str], timeout: float) -> SimpleNamespace:
        if argv[0] == "systemctl":
            return SimpleNamespace(returncode=0, stdout="[]")
        raise subprocess.TimeoutExpired(argv, timeout)

    assert scorecard.health_sentence(1, run=run) == {}


# -- command line + shipped config -----------------------------------------------------


def test_the_command_line_prints_and_stores_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "data"))
    d = tmp_path / "learning" / "scorecards"
    d.mkdir(parents=True)
    a = _measure(tmp_path)
    b = json.loads(json.dumps(a))
    lost = next(iter(b["replay"]["items"]))
    b["replay"]["items"][lost][0] = False
    (d / f"{DAY}.json").write_text(json.dumps(a), encoding="utf-8")
    (d / "2026-12-22.json").write_text(json.dumps(b), encoding="utf-8")

    assert entry.main(["--scorecard", "--day", DAY]) == 0
    assert "items" not in json.loads(capsys.readouterr().out)["replay"]
    assert entry.main(["--compare", DAY, "2026-12-22"]) == 1
    assert lost in capsys.readouterr().out
    assert entry.main(["--compare", DAY, DAY]) == 0
    assert entry.main(["--scorecard", "--day", "2026-01-01"]) == 2
    assert len(list(d.iterdir())) == 2


def test_the_shipped_defaults_are_the_code_defaults():
    from blazend.config import load

    shipped = load("learning").get("nightly.scorecard")
    assert set(shipped) == set(ScorecardCfg.__dataclass_fields__)
    assert ScorecardCfg.from_config(shipped) == ScorecardCfg() == ScorecardCfg.from_config(None)
