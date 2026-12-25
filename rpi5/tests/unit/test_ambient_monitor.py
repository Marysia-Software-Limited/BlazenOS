"""Tier 0 — the secondary-mic room sensor (2026-08-31).

Pure pieces only: the ambient→volume mapping and the tone analyser of
scripts/speaker-check.py (via a synthesised fixture). The capture side needs
real hardware and is exercised live by `make speaker-check` on paul.
"""

from __future__ import annotations

import math
import struct
import subprocess
import sys
import wave
from pathlib import Path

from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import (
    _ambient_target_pct,
    _room_level,
)

REPO = Path(__file__).resolve().parents[3]

_KW = {"base": 50, "quiet_rms": 40.0, "loud_rms": 800.0,
       "boost_pct": 20, "max_pct": 100, "step_pct": 10}


def test_quiet_room_walks_back_to_the_users_volume():
    # Far target, but at most step_pct per cycle — and never under the base.
    assert _ambient_target_pct(10.0, current=70, **_KW) == 60
    assert _ambient_target_pct(10.0, current=60, **_KW) == 50
    assert _ambient_target_pct(10.0, current=50, **_KW) == 50


def test_loud_room_adds_the_boost_and_no_more():
    assert _ambient_target_pct(2000.0, current=50, **_KW) == 60
    assert _ambient_target_pct(2000.0, current=60, **_KW) == 70
    assert _ambient_target_pct(2000.0, current=70, **_KW) == 70


def test_the_boost_stops_at_max_pct_but_the_user_may_go_higher():
    kw = {**_KW, "max_pct": 80}
    assert _ambient_target_pct(2000.0, current=75, **{**kw, "base": 70}) == 80
    assert _ambient_target_pct(2000.0, current=80, **{**kw, "base": 70}) == 80
    assert _ambient_target_pct(2000.0, current=90, **{**kw, "base": 90}) == 90


def test_one_loud_sample_is_not_a_loud_room():
    assert _room_level([1000.0]) == 1000.0
    assert _room_level([1000.0, 3300.0, 1200.0]) == 1200.0
    assert _room_level([2900.0, 3300.0, 1200.0]) == 2900.0


def test_small_nudges_are_ignored():
    mid = 40.0 + (800.0 - 40.0) * 0.6  # maps to base + 12
    assert _ambient_target_pct(mid, current=60, **_KW) == 60


def test_interpolation_is_monotonic():
    vols = [_ambient_target_pct(r, current=50, **_KW)
            for r in (0, 100, 300, 500, 900)]
    assert vols == sorted(vols)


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


def test_speaker_check_analyser_detects_tones(tmp_path):
    """Synthesise the exact tone ladder into a 'recording' and require the
    analyser to flag every bin; a noise-only file must fail."""
    sr = 16_000
    tones = tmp_path / "tones.wav"
    frames = bytearray()
    for hz in (440, 880, 1320):
        for i in range(int(sr * 1.2)):
            v = int(0.4 * 32767 * math.sin(2 * math.pi * hz * i / sr))
            frames += struct.pack("<h", v)
    with wave.open(str(tones), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(bytes(frames))
    script = REPO / "scripts" / "speaker-check.py"
    ok = subprocess.run([sys.executable, str(script), "--dry-run", str(tones)],
                       capture_output=True, text=True)
    assert ok.returncode == 0, ok.stdout

    noise = tmp_path / "noise.wav"
    import random

    rng = random.Random(7)
    quiet = bytes(b for _ in range(sr * 2)
                  for b in struct.pack("<h", rng.randint(-300, 300)))
    with wave.open(str(noise), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(quiet)
    bad = subprocess.run([sys.executable, str(script), "--dry-run", str(noise)],
                        capture_output=True, text=True)
    assert bad.returncode == 1, bad.stdout
