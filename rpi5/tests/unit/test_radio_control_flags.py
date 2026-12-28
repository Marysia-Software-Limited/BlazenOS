"""blazend-player DSP flags built by RadioControl from ``audio.yaml``.

Spoken-word playback (books/podcasts) must level toward the louder
``leveling.speech_target_dbfs`` while music/radio keep ``target_dbfs``
(user request 2026-10-11: audiobooks were barely audible)."""
from __future__ import annotations

from blazend.domains.voice_output.adapters.rpi5 import radio_control as rc


def _target(flags: list[str]) -> float:
    return float(next(f for f in flags if f.startswith("--target-db=")).split("=", 1)[1])


def test_speech_levels_louder_than_music_under_the_same_ceiling():
    speech = rc._level_flags(speech=True)
    assert (_target(rc._level_flags()), _target(speech)) == (-16.0, -12.0)
    assert "--limit-db=-1.0" in speech


def test_speech_also_enables_the_compressor():
    assert "--compress" in rc._compress_flags()
