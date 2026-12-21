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


def test_real_command_with_wake_word_passes_at_the_lax_threshold():
    v = _judge(_Whisper(_T("Dżesika, puść trójkę", 0.6)), 0.44)
    assert v.action == "final" and v.has_wake
    assert v.speaker == {"speaker_sim": 0.44, "speaker_owner": True}
    assert v.harvest == ""


def test_wake_less_short_speech_keeps_the_strict_threshold():
    v = _judge(_Whisper(_T("Gdzie mama?", 0.6)), 0.44)
    assert v.action == "final" and v.speaker["speaker_owner"] is False
    assert v.harvest == "speech"


def test_loop_with_wake_word_is_redecoded_unbiased():
    w = _Whisper(_T("Dżesika, " * 9), _T("Jessica, puść trójkę", 0.6))
    v = _judge(w, 0.6)
    assert v.action == "final" and v.text == "Jessica, puść trójkę"
    assert w.unbiased_calls == 1


def test_loop_that_stays_a_loop_asks_again_without_harvest():
    w = _Whisper(_T("Dżesika, " * 9), _T("Dżesika, " * 9))
    v = _judge(w, 0.6)
    assert v.action == "no_text" and v.harvest == "" and v.reason == ""


def test_wake_less_loop_is_a_silent_false_wake():
    v = _judge(_Whisper(_T("Kraków " * 8)), 0.2)
    assert v.action == "false_wake" and v.harvest == "notext"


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


def test_long_wake_less_owner_speech_follows_owner_exempt():
    text = "to wiesz, to jest czujnik już głębokości"
    assert _judge(_Whisper(_T(text)), 0.57).action == "final"
    off = _GateCfg(speaker_thr=0.52, speaker_thr_wake=0.40, owner_exempt=False)
    v = _judge(_Whisper(_T(text)), 0.57, off)
    assert v.action == "false_wake" and v.harvest == "speech"


def test_unsure_wake_less_foreign_speech_is_silent_not_a_spoken_cue():
    v = _judge(_Whisper(_T("Lord Czeka Minuta", 0.49)), 0.2)
    assert v.action == "false_wake"


def test_unsure_speech_still_asks_to_repeat_when_it_may_be_the_owner():
    v = _judge(_Whisper(_T("Lord Czeka Minuta", 0.49)), 0.6)
    assert v.action == "no_text" and v.reason == "low_conf"
    # no speaker profile at all (fresh appliance): same spoken cue as before
    v = _judge(_Whisper(_T("Lord Czeka Minuta", 0.49)), None)
    assert v.action == "no_text" and v.reason == "low_conf" and v.speaker == {}


def test_wake_word_earns_the_lower_confidence_floor():
    assert _judge(_Whisper(_T("Dżesika, jak sport", 0.40)), 0.6).action == "final"
    assert _judge(_Whisper(_T("Dżesika, jak sport", 0.30)), 0.6).action == "no_text"


def test_polish_numerals_are_not_the_wake_word():
    for text in ("dziesiątki lat temu", "dziesięć minut", "o dziesiątej"):
        assert not asr_main._wake_like(text), text
    for text in ("Dziesika, stop", "Dezika! Ja export!", "Dżesika"):
        assert asr_main._wake_like(text), text


def test_empty_transcript_is_harvested_as_notext():
    v = _judge(_Whisper(_T("")), 0.6)
    assert v.action == "no_text" and v.harvest == "notext"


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


def test_record_resumes_from_start_pos_without_a_gap(monkeypatch):
    async def _no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(asr_main.asyncio, "sleep", _no_sleep)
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


def test_peak_relative_endpoint_stops_under_tv(monkeypatch):
    async def _no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(asr_main.asyncio, "sleep", _no_sleep)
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


@pytest.mark.parametrize("text", [
    "Dżesika, puszcz trójkę", "puszczaj dwójkę", "łącz trójkę",
    "załącz trójkę", "puść Trójkę", "włącz trójkę",
])
def test_radio_play_colloquial_verbs(text, tmp_path, monkeypatch):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    a = Assistant(memory=MemoryStore(tmp_path / "m.json"),
                  gemini=GeminiClient(api_key=""))
    a.awake = True
    assert a.route(text, now=NOW).action == "radio_play", text


@pytest.mark.parametrize("text", ["rozłącz", "połącz z Beretem"])
def test_radio_play_does_not_swallow_call_verbs(text, tmp_path, monkeypatch):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    a = Assistant(memory=MemoryStore(tmp_path / "m.json"),
                  gemini=GeminiClient(api_key=""))
    a.awake = True
    assert a.route(text, now=NOW).action != "radio_play", text
