"""Tier 0 — the secondary-mic room sensor (2026-08-31).

Pure pieces only: the ambient→volume mapping and the tone analyser of
scripts/speaker-check.py (via a synthesised fixture). The capture side needs
real hardware and is exercised live by `make speaker-check` on paul.
"""

from __future__ import annotations

import math
import random
import struct
import subprocess
import sys
import wave
from pathlib import Path

import pytest

from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import (
    _ambient_target_pct,
    _room_level,
)

REPO = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(("rms", "current", "base", "max_pct", "target"), [
    # Quiet: far target, but at most step_pct per cycle — and never under the base.
    pytest.param(10.0, 70, 50, 100, 60, id="quiet-steps-down"),
    pytest.param(10.0, 60, 50, 100, 50, id="quiet-reaches-the-users-volume"),
    pytest.param(10.0, 50, 50, 100, 50, id="quiet-never-under-the-base"),
    pytest.param(2000.0, 50, 50, 100, 60, id="loud-steps-up"),
    pytest.param(2000.0, 60, 50, 100, 70, id="loud-reaches-the-boost"),
    pytest.param(2000.0, 70, 50, 100, 70, id="loud-no-more-than-the-boost"),
    pytest.param(2000.0, 75, 70, 80, 80, id="boost-stops-at-max"),
    pytest.param(2000.0, 80, 70, 80, 80, id="boost-stays-at-max"),
    pytest.param(2000.0, 90, 90, 80, 90, id="the-user-may-go-higher-than-max"),
    # In between: linear over 40..800 RMS, nudges under 5 points ignored.
    pytest.param(100.0, 50, 50, 100, 50, id="small-nudge-up-ignored"),
    pytest.param(300.0, 50, 50, 100, 57, id="interpolated"),
    pytest.param(500.0, 50, 50, 100, 60, id="interpolated-and-stepped"),
    pytest.param(496.0, 60, 50, 100, 60, id="small-nudge-from-the-middle-ignored"),
])
def test_ambient_target(rms, current, base, max_pct, target):
    assert _ambient_target_pct(rms, current, base=base, max_pct=max_pct, quiet_rms=40.0,
                               loud_rms=800.0, boost_pct=20, step_pct=10) == target


def test_one_loud_sample_is_not_a_loud_room():
    assert _room_level([1000.0]) == 1000.0
    assert _room_level([1000.0, 3300.0, 1200.0]) == 1200.0
    assert _room_level([2900.0, 3300.0, 1200.0]) == 2900.0


def test_the_stored_volume_is_the_starting_volume(tmp_path):
    from blazend.domains.ai_orchestrator.adapters.rpi5.dispatch import (
        IntentDispatcher,
        SettingsStore,
    )
    from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import Orchestrator

    store = SettingsStore(tmp_path / "settings.json")
    store.set("audio.volume", 35)
    orch = Orchestrator(runtime_dir_=tmp_path,
                        dispatcher=IntentDispatcher({}, {}, SettingsStore(tmp_path / "settings.json")))
    assert (orch._volume_base, orch._volume_pct) == (35, 35)


def _speaker_check(path: Path, samples: list[int]) -> subprocess.CompletedProcess[str]:
    """scripts/speaker-check.py over a synthesised 16 kHz mono recording."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16_000)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return subprocess.run(
        [sys.executable, str(REPO / "scripts" / "speaker-check.py"), "--dry-run", str(path)],
        capture_output=True, text=True)


def test_speaker_check_analyser_detects_tones(tmp_path):
    """Synthesise the exact tone ladder into a 'recording' and require the
    analyser to flag every bin; a noise-only file must fail."""
    sr = 16_000
    tones = [int(0.4 * 32767 * math.sin(2 * math.pi * hz * i / sr))
             for hz in (440, 880, 1320) for i in range(int(sr * 1.2))]
    ok = _speaker_check(tmp_path / "tones.wav", tones)
    assert ok.returncode == 0, ok.stdout

    rng = random.Random(7)
    bad = _speaker_check(tmp_path / "noise.wav",
                         [rng.randint(-300, 300) for _ in range(sr * 2)])
    assert bad.returncode == 1, bad.stdout
