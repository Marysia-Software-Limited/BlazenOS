"""Unit tests for the Polish-first ASR engine (`blazend.domains.voice_input.adapters.rpi5.asr.engine`).

No model is loaded — a fake `WhisperBackend` is injected, so these run offline
in `make test-fast`. PL + EN parity per CLAUDE.md §8.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from blazend.domains.voice_input.adapters.rpi5.asr.engine import (
    BackendResult,
    Transcriber,
    coerce_language,
    confidence_from_logprob,
)

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _config_root(monkeypatch):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))


class FakeBackend:
    """Returns a canned BackendResult, ignoring the audio + forced language."""

    def __init__(self, language: str, text: str, avg_logprob: float = -0.2) -> None:
        self._result = BackendResult(language=language, text=text, avg_logprob=avg_logprob)

    def run(self, pcm, language):
        return self._result


def test_coerce_language_is_polish_first():
    assert coerce_language("pl") == "pl"
    assert coerce_language("en") == "en"
    assert coerce_language("en-US") == "en"
    assert coerce_language("de") == "pl"  # unsupported → Polish-first default
    assert coerce_language("") == "pl"


def test_confidence_from_logprob_bounds_and_monotonic():
    assert confidence_from_logprob(0.0) == 1.0
    assert 0.0 <= confidence_from_logprob(-20.0) <= 1.0
    assert confidence_from_logprob(-0.2) > confidence_from_logprob(-1.5)


def test_transcribe_polish():
    t = Transcriber(backend=FakeBackend("pl", "  która godzina  "))
    out = t.transcribe(np.zeros(1600, dtype=np.int16))
    assert out.language == "pl"
    assert out.text == "która godzina"
    assert 0.0 < out.confidence <= 1.0


def test_transcribe_english():
    t = Transcriber(backend=FakeBackend("en", "what time is it"))
    out = t.transcribe(np.zeros(1600, dtype=np.int16))
    assert out.language == "en"
    assert out.text == "what time is it"


def test_transcribe_coerces_unsupported_to_polish():
    t = Transcriber(backend=FakeBackend("de", "guten morgen"))
    out = t.transcribe(np.zeros(1600, dtype=np.int16))
    assert out.language == "pl"  # Polish-first


# -- false-wake harvest (`asr.__main__._save_false_wake`) ---------------------


def test_save_false_wake_writes_wav_and_prunes(tmp_path: Path) -> None:
    """A failed capture window is persisted as a mono 16 kHz wav tagged with WHY
    it failed, and the directory is pruned to the newest `_HARVEST_KEEP` clips —
    the raw material for `train-wake.py --neg-dir` retrains."""
    import wave

    from blazend.domains.voice_input.adapters.rpi5.asr import __main__ as asr_main

    pcm = [int(1000 * np.sin(i / 10)) for i in range(16_000)]  # 1 s of tone
    saved = asr_main._save_false_wake(pcm, 16_000, "empty", root=tmp_path)
    assert saved is not None and saved.exists()
    assert saved.name.endswith("_empty.wav")
    with wave.open(str(saved)) as w:
        assert w.getnchannels() == 1
        assert w.getframerate() == 16_000
        assert w.getnframes() == 16_000

    # Prune: fill past the cap, then one more save keeps only the newest KEEP.
    for i in range(asr_main._HARVEST_KEEP + 5):
        (tmp_path / f"20260101-{i:06d}_empty.wav").write_bytes(b"RIFF")
    asr_main._save_false_wake(pcm, 16_000, "notext", root=tmp_path)
    assert len(list(tmp_path.glob("*.wav"))) == asr_main._HARVEST_KEEP


def test_save_false_wake_survives_unwritable_root(tmp_path: Path) -> None:
    """Harvesting is best-effort: an unwritable target must not raise (the voice
    path always wins over the training-data side quest)."""
    from blazend.domains.voice_input.adapters.rpi5.asr import __main__ as asr_main

    blocked = tmp_path / "file-not-dir"
    blocked.write_text("occupies the path")  # mkdir(parents) under a FILE → OSError
    assert asr_main._save_false_wake([0] * 100, 16_000, "empty",
                                     root=blocked / "sub") is None


# -- language follows the runtime marker (bilingual node, 2026-12-23) -------
class RecordingBackend:
    """Remembers the language each decode was forced to; answers per language."""

    def __init__(self, by_lang: dict[str, tuple[str, float]]) -> None:
        self.by_lang, self.forced = by_lang, []

    def run(self, pcm, language):
        self.forced.append(language)
        text, logprob = self.by_lang.get(language or "pl", ("", -2.0))
        return BackendResult(language=language or "pl", text=text, avg_logprob=logprob)


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BLAZEN_RUNTIME_DIR", str(tmp_path))
    return tmp_path


def test_marker_overrides_configured_language(runtime: Path) -> None:
    backend = RecordingBackend({"pl": ("ciszej", -0.1), "en": ("quieter", -0.1)})
    t = Transcriber(backend=backend)
    assert t.transcribe(np.zeros(1600, dtype=np.int16)).text == "ciszej"  # asr.yaml: pl
    (runtime / "language").write_text("en\n", encoding="utf-8")
    out = t.transcribe(np.zeros(1600, dtype=np.int16))
    assert (out.language, out.text) == ("en", "quieter")
    (runtime / "language").write_text("klingon", encoding="utf-8")  # garbage → config
    assert t.transcribe(np.zeros(1600, dtype=np.int16)).language == "pl"
    assert backend.forced == ["pl", "en", "pl"]


def _verdict(text: str, conf: float, *, action: str = "final", wake: bool = True):
    from blazend.domains.voice_input.adapters.rpi5.asr.__main__ import _WakeVerdict
    return _WakeVerdict(action, text=text, language="en", confidence=conf, has_wake=wake)


def _rescue(runtime: Path, current: str, verdict, by_lang: dict[str, tuple[str, float]]):
    from blazend.domains.voice_input.adapters.rpi5.asr.__main__ import _rescue_language_switch
    (runtime / "language").write_text(current, encoding="utf-8")
    backend = RecordingBackend(by_lang)
    out = _rescue_language_switch(
        np.zeros(1600, dtype=np.int16), 16_000, Transcriber(backend=backend), verdict)
    return out, backend.forced


def test_polish_switch_is_rescued_while_listening_in_english(runtime: Path) -> None:
    garbled = _verdict("Jessica, move for Polsko.", 0.41, action="no_text")
    out, forced = _rescue(runtime, "en", garbled, {"pl": ("Dżesika, mów po polsku.", -0.2)})
    assert forced == ["pl"]
    assert (out.action, out.language, out.text) == ("final", "pl", "Dżesika, mów po polsku.")


def test_english_switch_is_rescued_while_listening_in_polish(runtime: Path) -> None:
    garbled = _verdict("Dżesika, spik inglisz.", 0.72)
    out, _forced = _rescue(runtime, "pl", garbled, {"en": ("Jessica, speak English.", -0.2)})
    assert (out.action, out.language, out.text) == ("final", "en", "Jessica, speak English.")


def test_rescue_never_turns_other_speech_into_a_command(runtime: Path) -> None:
    # the other-language decode is NOT a switch phrase → the verdict stands
    unsure = _verdict("Jessica, what is this?", 0.4, action="no_text")
    out, forced = _rescue(runtime, "en", unsure, {"pl": ("Dżesika, włącz radio.", -0.1)})
    assert out is unsure and forced == ["pl"]
    # a confident ordinary command is not re-decoded at all
    sure = _verdict("Jessica, volume up.", 0.9)
    out, forced = _rescue(runtime, "en", sure, {"pl": ("mów po polsku", -0.1)})
    assert out is sure and forced == []
    # an overheard sentence that merely contains the phrase is too long
    long = _verdict("and then she said you should speak polish to your kids more", 0.5)
    out, forced = _rescue(runtime, "en", long, {"pl": ("mów po polsku", -0.1)})
    assert out is long and forced == []
    # no wake word in either decode → never a switch
    nowake = _verdict("move for polsko", 0.4, action="no_text", wake=False)
    out, _f = _rescue(runtime, "en", nowake, {"pl": ("mów po polsku", -0.1)})
    assert out is nowake


def test_single_language_node_never_re_decodes(runtime: Path) -> None:
    from blazend.domains.voice_input.adapters.rpi5.asr.__main__ import _rescue_language_switch
    backend = RecordingBackend({"en": ("speak english", -0.1)})
    v = _verdict("Dżesika, spik inglisz", 0.4)
    assert _rescue_language_switch(
        np.zeros(1600, dtype=np.int16), 16_000, Transcriber(backend=backend), v) is v
    assert backend.forced == []
