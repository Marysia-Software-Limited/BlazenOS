"""Post-wake capture window + verdict (2026-12-20).

paul's journal 03-20.12: the window was the LAST 5 s of a 6 s ring (the wake
word itself cut off), the hotwords bias wrote "Dżesika" onto TV speech and
looped on real commands, and the strict voice threshold dropped the owner.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import Assistant
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.gemini import GeminiClient
from blazend.domains.context.adapters.rpi5.memory import MemoryStore
from blazend.domains.voice_input.adapters.rpi5.asr import __main__ as asr_main
from blazend.domains.voice_input.adapters.rpi5.asr.__main__ import (
    _GateCfg,
    _judge_wake_window,
    _record_until_silence,
)
from blazend.domains.voice_input.adapters.rpi5.asr.engine import (
    BackendResult,
    Transcriber,
)

REPO = Path(__file__).resolve().parents[3]
SR = 16_000
NOW = datetime(2026, 6, 12, 14, 0, 0)
PCM = np.zeros(SR, dtype=np.int16)


class _T:
    language = "pl"

    def __init__(self, text: str, confidence: float = 0.8) -> None:
        self.text = text
        self.confidence = confidence


class _Whisper:
    """Biased decode → ``biased``; unbiased re-decode → ``plain``."""

    def __init__(self, biased: _T, plain: _T | None = None) -> None:
        self._biased, self._plain = biased, plain
        self.unbiased_calls = 0

    def transcribe(self, pcm, sample_rate, *, unbiased=False):
        if unbiased:
            self.unbiased_calls += 1
            assert self._plain is not None, "unexpected unbiased decode"
            return self._plain
        return self._biased


class _Voice:
    def __init__(self, sim: float | None) -> None:
        self._sim = sim

    def similarity(self, pcm):
        return self._sim


CFG = _GateCfg(speaker_thr=0.52, speaker_thr_wake=0.40)


def _judge(whisper, sim, cfg=CFG):
    return _judge_wake_window(PCM, SR, whisper, _Voice(sim), cfg)


LONG = "to wiesz, to jest czujnik już głębokości"
NO_EXEMPT = _GateCfg(speaker_thr=0.52, speaker_thr_wake=0.40, owner_exempt=False)


# owner: what the verdict says about the voice — True owner, False not, None unknown
@pytest.mark.parametrize(("heard", "sim", "cfg", "action", "reason", "harvest", "owner"), [
    pytest.param(_T("Dżesika, puść trójkę", 0.6), 0.44, CFG, "final", "", "", True,
                 id="wake-word-earns-the-lax-voice-threshold"),
    pytest.param(_T("Gdzie mama?", 0.6), 0.44, CFG, "final", "", "speech", False,
                 id="short-wake-less-speech-keeps-the-strict-one"),
    pytest.param(_T("Kraków " * 8), 0.2, CFG, "false_wake", "", "notext", None,
                 id="wake-less-loop-is-silent"),
    pytest.param(_T(LONG), 0.57, CFG, "final", "", "speech", True,
                 id="long-wake-less-owner-is-exempt"),
    pytest.param(_T(LONG), 0.57, NO_EXEMPT, "false_wake", "", "speech", True,
                 id="long-wake-less-owner-not-exempt"),
    pytest.param(_T("Lord Czeka Minuta", 0.49), 0.2, CFG, "false_wake", "", "speech", False,
                 id="unsure-foreign-speech-is-silent"),
    pytest.param(_T("Lord Czeka Minuta", 0.49), 0.6, CFG, "no_text", "low_conf", "", True,
                 id="unsure-owner-is-asked-again"),
    # no speaker profile at all (fresh appliance): same spoken cue as before
    pytest.param(_T("Lord Czeka Minuta", 0.49), None, CFG, "no_text", "low_conf", "", None,
                 id="unsure-without-a-profile-is-asked-again"),
    pytest.param(_T("Dżesika, jak sport", 0.40), 0.6, CFG, "final", "", "", True,
                 id="wake-word-lowers-the-confidence-floor"),
    pytest.param(_T("Dżesika, jak sport", 0.30), 0.6, CFG, "no_text", "low_conf", "", True,
                 id="the-lower-floor-holds"),
    pytest.param(_T(""), 0.6, CFG, "no_text", "", "notext", None, id="empty-transcript"),
])
def test_verdict(heard, sim, cfg, action, reason, harvest, owner):
    v = _judge(_Whisper(heard), sim, cfg)
    assert (v.action, v.reason, v.harvest) == (action, reason, harvest)
    assert v.has_wake is heard.text.startswith("Dżesika")
    assert v.speaker == (
        {} if owner is None else {"speaker_sim": sim, "speaker_owner": owner})


def test_loop_with_wake_word_is_redecoded_unbiased():
    w = _Whisper(_T("Dżesika, " * 9), _T("Jessica, puść trójkę", 0.6))
    v = _judge(w, 0.6)
    assert v.action == "final" and v.text == "Jessica, puść trójkę"
    assert w.unbiased_calls == 1


def test_loop_that_stays_a_loop_asks_again_without_harvest():
    w = _Whisper(_T("Dżesika, " * 9), _T("Dżesika, " * 9))
    v = _judge(w, 0.6)
    assert v.action == "no_text" and v.harvest == "" and v.reason == ""


def test_hallucinated_wake_prefix_on_tv_speech_is_a_silent_false_wake():
    w = _Whisper(
        _T("Dżesika, który poświęcał własnego konia, żeby złamać szyk", 0.74),
        _T("który poświęcał własnego konia, żeby złamać szyk", 0.67))
    v = _judge(w, 0.51)
    assert v.action == "false_wake" and v.harvest == "speech"
    assert "Dżesika" not in v.text


def test_spoken_wake_word_survives_the_unbiased_decode():
    w = _Whisper(
        _T("Dżesika, przypomnij mi jutro o dziesiątej o spotkaniu", 0.7),
        _T("Jessica, przypomnij mi jutro o dziesiątej o spotkaniu", 0.7))
    v = _judge(w, 0.45)
    assert v.action == "final" and v.has_wake
    assert v.text.startswith("Dżesika")  # the biased text is kept
    assert v.speaker["speaker_owner"] is True


def test_clear_owner_skips_the_second_decode():
    w = _Whisper(_T("Dżesika, przypomnij mi jutro o dziesiątej o spotkaniu"))
    assert _judge(w, 0.7).action == "final" and w.unbiased_calls == 0


@pytest.mark.parametrize(("text", "wake"), [
    ("Dżesika", True), ("Dżesika, która godzina?", True), ("dziesika stop", True),
    ("Dziesika, stop", True), ("Jessica, play", True), ("Czesika włącz radio", True),
    ("Dezika! Ja export!", True),
    # Polish numerals sit one edit away from the wake word
    ("dziesiątki lat temu", False), ("dziesięć minut", False), ("o dziesiątej", False),
    # ambient / radio speech
    ("W poniedziałek premier wykorzysta spotkanie koalicji", False),
    ("energetyka, gaz 20%. Rosyjski biznes próbuje się", False),
    ("i konfliktu zbrojnego, to jednak zwiększa", False),
])
def test_wake_word_is_recognised_fuzzily(text, wake):
    assert asr_main._wake_like(text) is wake


# -- gap-free window -------------------------------------------------------


class _Ring:
    """One second of fresh audio per write_pos poll: 3 s speech, then quiet."""

    sample_rate = SR
    capacity = 6 * SR

    def __init__(self) -> None:
        rng = np.random.default_rng(3)
        self.data = np.concatenate([
            rng.normal(0, 3000, SR * 5), rng.normal(0, 20, SR * 6),
        ]).astype(np.int16)
        self._pos = 2 * SR

    @property
    def write_pos(self) -> int:
        self._pos = min(self._pos + SR, len(self.data))
        return self._pos

    def read_range(self, begin: int, end: int):
        return self.data[begin:end]


@pytest.fixture
def no_sleep(monkeypatch):
    async def _no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(asr_main.asyncio, "sleep", _no_sleep)


def test_record_resumes_from_start_pos_without_a_gap(no_sleep):
    ring = _Ring()
    mark = 2 * SR  # the caller already holds [0, mark) as its pre-roll
    heard, chunks = asyncio.run(_record_until_silence(
        ring, speech_rms=200.0, max_s=8.0, silence_s=1.0, lead_in_s=3.0,
        start_pos=mark))
    tail = np.concatenate(chunks)
    assert heard
    # contiguous from the mark: pre-roll + tail reproduce the ring exactly,
    # and together exceed the 5 s the old end-of-command re-read could return
    assert np.array_equal(tail, ring.data[mark:mark + len(tail)])
    assert (mark + len(tail)) / SR > 5.0


class _TvRing(_Ring):
    """1 s loud reply (~8000) then 11 s of TV at ~600 RMS — the 20.12 19:18
    "Potwierdzam" under a running TV."""

    def __init__(self) -> None:
        rng = np.random.default_rng(5)
        self.data = np.concatenate([
            rng.normal(0, 8000, SR), rng.normal(0, 600, SR * 11),
        ]).clip(-32768, 32767).astype(np.int16)
        self._pos = 0


def test_peak_relative_endpoint_stops_under_tv(no_sleep):
    absolute = asyncio.run(_record_until_silence(
        _TvRing(), speech_rms=120.0, max_s=12.0, silence_s=1.2, lead_in_s=5.0,
        start_pos=0))
    relative = asyncio.run(_record_until_silence(
        _TvRing(), speech_rms=120.0, max_s=12.0, silence_s=1.2, lead_in_s=5.0,
        start_pos=0, peak_ratio=0.2))
    abs_s = sum(len(c) for c in absolute[1]) / SR
    rel_s = sum(len(c) for c in relative[1]) / SR
    assert absolute[0] and relative[0]
    assert abs_s >= 11.0          # the TV never looked like silence
    assert rel_s <= 4.0           # reply + 1.2 s of quiet-relative-to-peak


# -- engine: unbiased decode ----------------------------------------------


class _Backend:
    def __init__(self) -> None:
        self.calls: list[bool] = []

    def run(self, pcm, language, *, unbiased=False):
        self.calls.append(unbiased)
        return BackendResult(language="pl", text="x", avg_logprob=-0.2)


def test_transcriber_forwards_unbiased(monkeypatch):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    backend = _Backend()
    t = Transcriber(backend=backend)
    t.transcribe(PCM)
    t.transcribe(PCM, unbiased=True)
    assert backend.calls == [False, True]


# -- radio verbs whisper actually produces --------------------------------


@pytest.mark.parametrize(("text", "plays"), [
    ("Dżesika, puszcz trójkę", True), ("puszczaj dwójkę", True), ("łącz trójkę", True),
    ("załącz trójkę", True), ("puść Trójkę", True), ("włącz trójkę", True),
    # the call verbs contain "łącz" too
    ("rozłącz", False), ("połącz z Beretem", False),
])
def test_radio_play_colloquial_verbs(text, plays, tmp_path, monkeypatch):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    a = Assistant(memory=MemoryStore(tmp_path / "m.json"),
                  gemini=GeminiClient(api_key=""))
    a.awake = True
    assert (a.route(text, now=NOW).action == "radio_play") is plays
