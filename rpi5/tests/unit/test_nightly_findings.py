"""Tier 0 — the six findings of the night of 2026-12-22 (all speech here is made
up): what is transcribed first, the wake log joined to transcripts, missed wakes
that wait for the owner, one definition of the owner's voice, unmet requests put
to Jessica only, and a digest that survives a failure in a later step."""

from __future__ import annotations

import json
import wave
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from blazend.domains.ai_orchestrator.adapters.rpi5.learning import __main__ as cli
from blazend.domains.ai_orchestrator.adapters.rpi5.learning import day_review as dr
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
    Deps,
    NightlyCfg,
    Report,
    review_items,
    run,
    write_report,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.wake_retrain import WakeCfg

REPO = Path(__file__).resolve().parents[3]
T0 = datetime(2026, 12, 21, 18, 0).astimezone()
NIGHT = T0 + timedelta(hours=8)  # 02:00
OWNER, STRANGER = 0.8, 0.1


def _at(s: float) -> str:
    return (T0 + timedelta(seconds=s)).isoformat()


class _Home:
    """A state dir whose segments are told apart by their length in samples."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.learn = root / "learning"
        self.learn.mkdir()
        self.said: dict[int, tuple[str, float | None]] = {}
        self.order: list[str] = []

    def heard(self, s: float, text: str, sim: float | None = STRANGER) -> str:
        """Store a segment that ends ``s`` seconds after 18:00; returns its id."""
        end = T0 + timedelta(seconds=s)
        day = self.root / "heard" / end.date().isoformat()
        day.mkdir(parents=True, exist_ok=True)
        n = 32000 + len(self.said)
        self.said[n] = (text, sim)
        name = end.strftime("%H%M%S-%f") + ".wav"
        with wave.open(str(day / name), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(np.zeros(n, dtype=np.int16).tobytes())
        with (day / "index.jsonl").open("a", encoding="utf-8") as f:
            f.write(
                json.dumps({"ts": end.isoformat(), "file": name, "dur": 2.0, "playing": False})
                + "\n"
            )
        return f"{day.name}/{name}"

    def event(self, s: float, outcome: str, **kw: Any) -> None:
        with (self.learn / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": _at(s), "outcome": outcome, **kw}) + "\n")

    def transcribe(self, pcm: Any) -> tuple[str, float]:
        self.order.append(self.said[len(pcm)][0])
        return self.said[len(pcm)][0], -0.2

    def similarity(self, pcm: Any) -> float | None:
        return self.said[len(pcm)][1]

    def night(
        self, now: datetime = NIGHT, *, budget: int = 100, wake: WakeCfg | None = None, **kw: Any
    ) -> Report:
        deps = Deps(
            seed={"intents": {}},
            matcher=SimpleNamespace(),
            embedder=None,  # type: ignore[arg-type]
            candidates=lambda _t: [],
            chat=None,
            whisper=self,
            voice=self,
            wake=wake,
        )
        return run(self.root, NightlyCfg(enabled=True, max_segments=budget), deps, now, **kw)


@pytest.fixture
def home(tmp_path: Path) -> _Home:
    return _Home(tmp_path)


# -- 1. what is transcribed first ------------------------------------------------------


def test_wake_and_owner_segments_are_transcribed_before_older_ones(home):
    for s, text in (
        (0, "tv one"),
        (100, "tv two"),
        (200, "command"),
        (300, "fired"),
        (400, "nearly"),
    ):
        home.heard(s, text)
    home.event(203, "executed", text="x", intent="volume_up", speaker_sim=OWNER)
    home.event(299, "wake_fired", score=0.9, reason="command")
    home.event(399, "wake_rejected", score=0.6, reason="below_threshold")
    rep = home.night(budget=4)
    assert home.order == ["fired", "nearly", "command", "tv one"]
    assert rep.transcribe.done == {"wake": 2, "owner": 1, "other": 1}
    assert rep.transcribe.waiting == {"other": 1}
    md = rep.to_markdown()
    assert "przepisane przy wybudzeniu: 2, przy poleceniu właściciela: 1, inne: 1" in md
    assert "czekają — przy wybudzeniu: 0, przy poleceniu właściciela: 0, inne: 1" in md


def test_two_pending_days_share_one_wake_then_owner_order(home):
    """26.12: 132 segments waited with two days pending; the newer day's wake and
    owner segments go before the older day's rest."""
    older = -86400
    for s, text in (
        (older, "co u ciebie"),
        (older + 100, "how are you"),
        (0, "podgłośnij"),
        (100, "louder"),
        (200, "dżesika, włącz światło"),
        (300, "jessica, turn on the light"),
    ):
        home.heard(s, text)
    home.event(3, "executed", speaker_sim=OWNER)
    home.event(103, "executed", speaker_sim=OWNER)
    home.event(199, "wake_fired", reason="command")
    home.event(299, "wake_rejected", reason="below_threshold")
    rep = home.night(budget=5)
    assert home.order == [
        "dżesika, włącz światło",
        "jessica, turn on the light",
        "podgłośnij",
        "louder",
        "co u ciebie",
    ]
    assert rep.transcribe.done == {"wake": 2, "owner": 2, "other": 1}
    assert rep.transcribe.waiting == {"other": 1}


def test_transcripts_stay_in_time_order_for_the_knowledge_base(home):
    home.heard(0, "first")
    home.heard(100, "second")
    home.event(99, "wake_fired", score=0.9, reason="command")
    home.night()
    assert home.order == ["second", "first"]
    rows = (home.root / "heard" / "2026-12-21" / "transcripts.jsonl").read_text().splitlines()
    assert [json.loads(r)["text"] for r in rows] == ["first", "second"]


def test_a_segment_left_over_is_learned_from_on_the_night_it_is_transcribed(home):
    home.heard(0, "talk", OWNER)
    home.heard(100, "wiadomości z kraju")
    kw: dict[str, Any] = {"wake": _wake_cfg(home), "gpu_ok": False}
    first = home.night(budget=1, **kw)
    later = home.night(NIGHT + timedelta(days=1), **kw)
    again = home.night(NIGHT + timedelta(days=2), **kw)
    # The TV line becomes a wake negative; until 2026-12-24 it was transcribed
    # and then ignored, because its own time was before the last run.
    assert first.wake and later.wake and again.wake
    assert [r.wake.new_negatives for r in (first, later, again)] == [1, 1, 0]


def test_a_left_over_segment_finds_the_reaction_of_its_own_day():
    row = {
        "ts": _at(100),
        "text": "Dżesika, głośniej proszę",
        "speaker_sim": OWNER,
        "logprob": -0.2,
    }
    done = {"ts": _at(102), "outcome": "executed", "text": "głośniej", "intent": "volume_up"}
    assert review_items([], [row], NightlyCfg(), [done]) == []
    # The detector's own decision is not a reaction.
    wake = {"ts": _at(99), "outcome": "wake_rejected", "reason": "too_quiet"}
    assert len(review_items([], [row], NightlyCfg(), [wake])) == 1


# -- 2. the name in the transcripts vs the detector --------------------------------------


def test_mentions_are_counted_by_what_the_detector_did(home):
    home.heard(0, "Dżesika, przed zapisem")
    home.event(50, "wake_rejected", score=0.7, reason="no_wake_word")
    home.heard(100, "Dżesika, puść radio")
    home.event(99, "wake_fired", score=0.9, reason="command")
    home.heard(200, "Dżesika, głośniej")
    home.event(199, "wake_rejected", score=0.8, reason="too_quiet")
    home.heard(300, "mówiłem wczoraj Dżesika to robi")
    rep = home.night()
    assert rep.mentions == {"fired": 1, "rejected": {"too_quiet": 1}, "none": 1, "unlogged": 1}
    assert rep.outcomes == {}  # wake decisions are not turns of a conversation
    assert "zadziałał: 1, odrzucone: 1 (too_quiet: 1), bez reakcji detektora: 1" in (
        rep.to_markdown()
    )


def test_wake_decisions_never_enter_the_history_sent_to_claude(home):
    home.event(0, "wake_fired", score=0.9, reason="command")
    home.event(1, "executed", text="głośniej", intent="volume_up")
    assert [t.outcome for t in dr.load_history(home.learn, None, {})] == ["executed"]


# -- 3. missed wakes wait for the owner ----------------------------------------------------


def _wake_cfg(home: _Home) -> WakeCfg:
    return WakeCfg(enabled=True, samples=str(home.root / "ws"), min_new_positives=99)


def test_a_missed_wake_is_a_candidate_not_training_material(home):
    home.event(-500, "wake_rejected", score=0.5, reason="too_quiet")  # the log exists
    fired = home.heard(0, "Dżesika, puść radio", OWNER)
    home.event(-1, "wake_fired", score=0.9, reason="command")
    missed = home.heard(100, "Dżesika, która godzina", OWNER)
    inside = home.heard(200, "no i co Dżesika powiesz", OWNER)
    home.heard(300, "Dżesika, z telewizora", STRANGER)
    cfg = _wake_cfg(home)
    rep = home.night(wake=cfg, gpu_ok=False)
    listed = (home.learn / "wake-candidates.jsonl").read_text(encoding="utf-8")
    assert [json.loads(x)["clip"] for x in listed.splitlines()] == [missed, inside]
    assert "godzina" not in listed  # a reference, never the words
    assert rep.wake_candidates == {"new": 2, "waiting": 2}
    assert "czekające na potwierdzenie właściciela: 2 (nowe: 2)" in rep.to_markdown()
    samples = [p.name for p in (home.root / "ws").rglob("*.wav")]
    assert samples == [f"heard-{fired.replace('/', '-')}"]  # only the wake that fired


def test_the_owner_confirms_or_rejects_on_the_command_line(home, monkeypatch, capsys):
    home.event(-500, "wake_rejected", score=0.5, reason="too_quiet")
    opens = home.heard(100, "Dżesika, która godzina", OWNER)
    inside = home.heard(200, "no i co Dżesika powiesz", OWNER)
    other = home.heard(300, "Dżesika mi mówiła", OWNER)
    home.night()
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(home.root / "data"))
    monkeypatch.setattr(cli.WakeCfg, "from_config", lambda _d: _wake_cfg(home))
    assert cli.main(["--confirm-wake", opens, inside, "--reject-wake", other]) == 0
    out = capsys.readouterr().out
    assert f"{opens}: confirmed" in out and "add @SECONDS" in out and f"{other}: rejected" in out
    assert "waiting for the owner: 1" in out
    assert len(list((home.root / "ws").rglob("*.wav"))) == 1
    cli.main(["--confirm-wake", f"{inside}@0.5"])
    assert "waiting for the owner: 0" in capsys.readouterr().out
    assert home.night(NIGHT + timedelta(days=1)).wake_candidates == {"new": 0, "waiting": 0}


# -- 4. one definition of the owner's voice --------------------------------------------------


def test_report_and_digest_count_the_same_owner_segments(home):
    home.heard(0, "moje słowa", OWNER)
    home.heard(100, "wykład z głośnika", None)  # unscored: not the owner
    home.heard(200, "gość", STRANGER)
    home.heard(300, "na granicy", 0.45)
    home.night(dry_run=True)  # caches the transcripts: the run itself has none to make
    rep = home.night()
    rows = [
        json.loads(x)
        for x in (home.root / "heard" / "2026-12-21" / "transcripts.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    d = dr.local_digest(rows, chat=lambda _u, _s: "{}", owner_sim=0.45, day="d")
    assert rep.transcribe.owner == d["owner_segments"] == 2


# -- 5. unmet requests are requests put to Jessica --------------------------------------------


def test_unmet_requests_come_only_from_what_was_said_to_jessica():
    def row(s: float, text: str, sim: float = OWNER, **kw: Any) -> dict[str, Any]:
        return {"ts": _at(s), "dur": 2.0, "text": text, "speaker_sim": sim, **kw}

    rows = [
        row(0, "a czym jest entropia układu"),  # a lecture
        row(1000, "Dżesika, zamów taksówkę"),  # by name, unanswered
        row(2000, "Dżesika, ścisz radio"),  # answered
        row(3010, "a na pojutrze"),  # follow-up
        row(3015, "co będzie na obiad", playing=True),  # over playback
        row(3300, "kto odbierze dzieci"),  # too late for a follow-up
        row(4000, "Dżesika, powiedz coś", STRANGER),
    ]
    turns = [
        dr.Turn(ts=_at(2002), text="ścisz radio", outcome="executed"),
        dr.Turn(ts=_at(3000), text="jaka pogoda", outcome="chat"),
    ]
    asked: dict[str, list[str]] = {}

    def chat(user: str, system: str) -> str:
        asked.setdefault(system, []).append(user)
        return json.dumps(
            {"tematy": ["fizyka"], "niespelnione": ["prośba o przejazd"], "propozycje": []}
        )

    d = dr.local_digest(rows, chat=chat, owner_sim=0.45, day="d", turns=turns)
    assert asked[dr.UNMET_SYSTEM] == ["Transkrypcje:\n- Dżesika, zamów taksówkę\n- a na pojutrze"]
    assert "entropia" in asked[dr.DIGEST_SYSTEM][0] and "niespelnione" not in dr.DIGEST_SYSTEM
    assert d["addressed_segments"] == 2 and d["unmet"] == ["prośba o przejazd"]


def test_a_day_of_other_peoples_questions_has_no_unmet_requests():
    rows = [{"ts": _at(0), "text": "a czym jest entropia układu", "speaker_sim": OWNER}]
    d = dr.local_digest(
        rows,
        owner_sim=0.45,
        day="d",
        chat=lambda _u, _s: json.dumps(
            {"tematy": ["fizyka"], "niespelnione": ["pytanie o entropię"], "propozycje": []}
        ),
    )
    assert d["unmet"] == [] and d["topics"][0]["topic"] == "fizyka"


# -- 6. the digest reaches the report ------------------------------------------------------------


def test_the_digest_is_reported_even_when_a_later_step_fails(home, monkeypatch):
    home.heard(0, "rozmowa o wakacjach w górach", OWNER)
    rep = home.night()
    monkeypatch.setattr(
        cli,
        "_local_chat",
        lambda: lambda _u, _s: json.dumps({"tematy": ["wakacje"], "propozycje": []}),
    )

    def broken(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("Claude step down")

    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    monkeypatch.setattr(dr, "ClaudeOutcome", broken)  # the first thing after the digest
    deps = SimpleNamespace(seed={"intents": {}}, matcher=None, embedder=None)
    cli._day_review(home.root, NightlyCfg(), deps, rep, NIGHT, {}, lambda: False)  # type: ignore[arg-type]
    assert any("nieudany" in n for n in rep.notes)
    path = write_report(home.learn, rep)
    saved = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    assert saved["digest"]["topics"][0]["topic"] == "wakacje"
    md = path.read_text(encoding="utf-8")
    assert "segmenty właściciela: 1" in md and "temat: wakacje (paczek: 1)" in md
    assert "w górach" not in md


def test_tuning_is_skipped_when_the_embedder_is_down(tmp_path):
    """Weights measured without query vectors must not replace the tuned ones."""
    class Down:
        def embed_query(self, text):
            raise TimeoutError("timed out")

    class Store:
        def search(self, *a, **k):
            raise AssertionError("nothing may be measured")

    (tmp_path / "eval").mkdir()
    (tmp_path / "eval" / "questions.jsonl").write_text(
        "".join(json.dumps({"question": f"q{i}", "path": "a.py", "start": 1, "end": 2}) + "\n"
                for i in range(12)), encoding="utf-8")
    (tmp_path / "tuning.json").write_text('{"w_vec": 1.0, "w_fts": 0.5}', encoding="utf-8")
    k = SimpleNamespace(root=tmp_path, embedder=Down(), store=Store(),
                        search_params=lambda: {"w_vec": 1.0, "w_fts": 0.5, "min_cos": 0.4})
    out = dr.tune(k)
    assert out["embed_failed"] == 12
    assert "tuned" not in out
    assert json.loads((tmp_path / "tuning.json").read_text()) == {"w_vec": 1.0, "w_fts": 0.5}
