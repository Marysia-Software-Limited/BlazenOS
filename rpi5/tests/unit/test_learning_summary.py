"""Tier 0 — the nightly learning summary (continuous learning phase 5,
2026-12-21): when the morning summary is due, the "czego się nauczyłaś?"
intent (PL + EN), and the orchestrator speaking it once after a command."""

from __future__ import annotations

import json
import types
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
    IntentMatcher,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.dispatch import (
    IntentDispatcher,
    SettingsStore,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning import reports
from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import Orchestrator

REPO = Path(__file__).resolve().parents[3]
INTENTS = yaml.safe_load((REPO / "configs" / "intents" / "system.yaml").read_text(
    encoding="utf-8"))
MORNING = datetime(2026, 12, 22, 9, 15)


def _report(state: Path, day: str = "2026-12-21", started: str = "2026-12-22T02:00:01",
            **kw) -> None:
    d = state / "learning" / "reports"
    d.mkdir(parents=True, exist_ok=True)
    rep = {"day": day, "started": started, "summary": "W nocy przybyły mi dwa nowe "
           "sformułowania poleceń.", "summary_en": "Last night I learned 2 new ways.", **kw}
    (d / f"{day}.json").write_text(json.dumps(rep), encoding="utf-8")


def test_morning_summary_is_due_once_after_the_hour(tmp_path):
    _report(tmp_path)
    assert reports.morning_due(MORNING.replace(hour=7), 8, tmp_path) is None  # too early
    rep = reports.morning_due(MORNING, 8, tmp_path)
    assert rep is not None and rep["day"] == "2026-12-21"
    reports.mark_spoken("2026-12-21", tmp_path)
    assert reports.morning_due(MORNING, 8, tmp_path) is None  # already said


def test_stale_or_dry_run_report_is_not_news(tmp_path):
    _report(tmp_path, started="2026-12-20T02:00:01")  # the run didn't happen last night
    assert reports.morning_due(MORNING, 8, tmp_path) is None
    _report(tmp_path / "b", dry_run=True)
    assert reports.morning_due(MORNING, 8, tmp_path / "b") is None


@pytest.mark.parametrize(("text", "lang"), [
    ("czego się nauczyłaś", "pl"),
    ("Dżesika, czego się dziś nauczyłaś?", "pl"),
    ("co nowego się nauczyłaś w nocy", "pl"),
    ("nauczyłaś się czegoś?", "pl"),
    ("Dżesika? Czego się nauczyłeś?", "pl"),  # whisper's masculine form (live 21.12)
    ("jak ci poszła nauka", "pl"),
    ("what did you learn last night", "en"),
])
def test_learning_summary_intent_routes(text, lang):
    m = IntentMatcher(INTENTS["intents"])
    hit = m.match(text, lang)
    assert hit is not None and hit[0] == "learning_summary"


def test_asking_answers_from_the_report_and_counts_as_heard(tmp_path, monkeypatch):
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "data"))
    d = IntentDispatcher(INTENTS, {}, SettingsStore(tmp_path / "s.json"),
                         enabled_langs=("pl", "en"))
    none = d.dispatch("learning_summary", {}, "pl")
    assert "nie mam raportu" in none.speak
    _report(tmp_path)
    assert d.dispatch("learning_summary", {}, "pl").speak.startswith("W nocy przybyły")
    assert d.dispatch("learning_summary", {}, "en").speak.startswith("Last night")
    assert reports.morning_due(MORNING, 8, tmp_path) is None  # no repeat in the morning


def _orch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Orchestrator, list[str]]:
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "data"))
    orch = Orchestrator(peers=("asr",), runtime_dir_=tmp_path)
    orch._radio = types.SimpleNamespace(playing=False)  # type: ignore[assignment]
    spoken: list[str] = []

    async def _fake_speak(text: str, lang: str = "pl") -> None:
        spoken.append(text)

    async def _fast_sleep(_s: float) -> None:
        return None

    orch._speak = _fake_speak  # type: ignore[method-assign]
    monkeypatch.setattr(
        "blazend.domains.systems.adapters.rpi5.orchestrator.supervisor.asyncio.sleep",
        _fast_sleep)
    return orch, spoken


@pytest.mark.asyncio
async def test_orchestrator_speaks_the_summary_once_when_quiet(tmp_path, monkeypatch):
    orch, spoken = _orch(tmp_path, monkeypatch)
    _report(tmp_path)
    rep = reports.morning_due(MORNING, 8, tmp_path)
    assert rep is not None
    await orch._speak_morning_summary(rep)
    assert spoken == ["W nocy przybyły mi dwa nowe sformułowania poleceń."]
    assert reports.morning_due(MORNING, 8, tmp_path) is None


@pytest.mark.asyncio
async def test_summary_waits_for_playback_to_end(tmp_path, monkeypatch):
    orch, spoken = _orch(tmp_path, monkeypatch)
    orch._radio = types.SimpleNamespace(playing=True)  # type: ignore[assignment]
    _report(tmp_path)
    rep = reports.morning_due(MORNING, 8, tmp_path)
    assert rep is not None
    await orch._speak_morning_summary(rep)
    assert spoken == []  # never over the radio
    assert reports.morning_due(MORNING, 8, tmp_path) is not None  # still due next time
