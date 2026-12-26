"""Tier 0 — night workshop 2026-12-26 (transkrypcja nocna): 132 segments waited
for another night while two days were pending at once. Wake/owner-first order
already exists (``pending_segments``, see test_nightly_findings.py for one day);
this pins that it holds ACROSS days: the newer day's wake and owner segments go
before the older day's rest."""

from __future__ import annotations

import json
import wave
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
    NightlyCfg,
    transcribe_heard,
)

OLDER = datetime(2026, 12, 24, 18, 0).astimezone()
NEWER = OLDER + timedelta(days=1)


class _Whisper:
    """Tells the segments apart by their length in samples."""

    def __init__(self) -> None:
        self.said: dict[int, str] = {}
        self.order: list[str] = []

    def transcribe(self, pcm: Any) -> tuple[str, float]:
        self.order.append(self.said[len(pcm)])
        return self.order[-1], -0.2


def _store(heard: Path, whisper: _Whisper, end: datetime, text: str) -> None:
    day = heard / end.date().isoformat()
    day.mkdir(parents=True, exist_ok=True)
    n = 1600 + len(whisper.said)
    whisper.said[n] = text
    name = end.strftime("%H%M%S-%f") + ".wav"
    with wave.open(str(day / name), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(np.zeros(n, dtype=np.int16).tobytes())
    with (day / "index.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": end.isoformat(), "file": name, "dur": 2.0}) + "\n")


def test_two_pending_days_share_one_wake_then_owner_order(tmp_path: Path) -> None:
    whisper = _Whisper()
    for start, s, text in (
        (OLDER, 0, "co u ciebie"),
        (OLDER, 100, "how are you"),
        (NEWER, 0, "podgłośnij"),
        (NEWER, 100, "louder"),
        (NEWER, 200, "dżesika, włącz światło"),
        (NEWER, 300, "jessica, turn on the light"),
    ):
        _store(tmp_path, whisper, start + timedelta(seconds=s), text)

    def event(s: float, outcome: str, **kw: Any) -> dict[str, Any]:
        return {"ts": (NEWER + timedelta(seconds=s)).isoformat(), "outcome": outcome, **kw}

    events = [
        event(3, "executed", speaker_sim=0.8),
        event(103, "executed", speaker_sim=0.8),
        event(199, "wake_fired", reason="command"),
        event(299, "wake_rejected", reason="below_threshold"),
    ]
    st = transcribe_heard(
        tmp_path, whisper, None, NightlyCfg(enabled=True, max_segments=5), events=events
    )
    assert whisper.order == [
        "dżesika, włącz światło",
        "jessica, turn on the light",
        "podgłośnij",
        "louder",
        "co u ciebie",
    ]
    assert st.done == {"wake": 2, "owner": 2, "other": 1}
    assert st.waiting == {"other": 1}
