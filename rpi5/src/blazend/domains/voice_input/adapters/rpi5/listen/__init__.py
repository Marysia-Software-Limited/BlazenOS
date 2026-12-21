"""Always-on listening store (2026-12-21) — the raw material Jessica learns from.

``blazend-listen`` reads the shared-memory audio ring (read-only, like the ASR)
and keeps every stretch of sound above the room floor as a short audio
segment under ``<state>/heard/YYYY-MM-DD/`` with one index row per segment.
Nothing is transcribed here: the nightly ``scripts/self-improve.py`` run does
that on the GPU and decides what each segment teaches (owner phrasing, TV wake
negatives, missed commands).

Privacy: everything stays on the box, segments older than
``learning.yaml listen.retention_days`` are deleted, nothing is written while
Jessica herself speaks, and "nie nagrywaj" / "możesz nagrywać" toggle a
persistent pause marker (:func:`set_paused`).
"""

from __future__ import annotations

import os
import shutil
from collections import deque
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import numpy.typing as npt


def heard_root() -> Path:
    """``BLAZEN_HEARD_DIR`` → ``<BLAZEN_DATA_DIR>/../heard`` → ``/var/lib/blazen/heard``."""
    if (override := os.environ.get("BLAZEN_HEARD_DIR")) is not None:
        return Path(override)
    if (data := os.environ.get("BLAZEN_DATA_DIR")) is not None:
        return Path(data).parent / "heard"
    return Path("/var/lib/blazen/heard")


def paused(root: Path | None = None) -> bool:
    return ((root or heard_root()) / "paused").exists()


def set_paused(on: bool, root: Path | None = None) -> None:
    """Persistent (survives reboots, unlike the runtime dir) pause switch."""
    base = root or heard_root()
    marker = base / "paused"
    if on:
        base.mkdir(parents=True, exist_ok=True)
        marker.touch()
    else:
        marker.unlink(missing_ok=True)


def prune(root: Path, retention_days: int, *, today: date | None = None) -> list[str]:
    """Delete day directories older than ``retention_days``; returns their names."""
    today = today or date.today()
    cutoff = today - timedelta(days=max(1, retention_days))
    gone: list[str] = []
    if not root.is_dir():
        return gone
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        try:
            day = date.fromisoformat(d.name)
        except ValueError:
            continue
        if day < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            gone.append(d.name)
    return gone


class Segmenter:
    """Energy segmentation of a continuous int16 stream into utterance-sized
    pieces: a segment opens on a frame at or above ``min_rms`` (with
    ``pre_s`` of lead-in), closes after ``silence_s`` below it or at
    ``max_s``; pieces shorter than ``min_s`` of speech are dropped."""

    def __init__(self, sample_rate: int, *, min_rms: float = 150.0,
                 silence_s: float = 0.8, min_s: float = 0.5, max_s: float = 30.0,
                 pre_s: float = 0.3, frame_s: float = 0.1) -> None:
        self.sr = sample_rate
        self.frame = max(1, int(sample_rate * frame_s))
        self.min_rms = min_rms
        self.silence_frames = max(1, round(silence_s / frame_s))
        self.min_speech_frames = max(1, round(min_s / frame_s))
        self.max_frames = max(1, round(max_s / frame_s))
        self._pre: deque[npt.NDArray[np.int16]] = deque(
            maxlen=max(0, round(pre_s / frame_s)) or None)
        self._pre_len = max(0, round(pre_s / frame_s))
        self._rest = np.empty(0, dtype=np.int16)
        self._active: list[npt.NDArray[np.int16]] = []
        self._speech = 0
        self._quiet = 0

    def reset(self) -> None:
        """Drop the open segment and any lead-in (Jessica spoke / pause / gap)."""
        self._rest = np.empty(0, dtype=np.int16)
        self._active = []
        self._pre.clear()
        self._speech = self._quiet = 0

    def _close(self) -> npt.NDArray[np.int16] | None:
        seg = None
        if self._speech >= self.min_speech_frames:
            # trailing silence beyond a short tail is not worth keeping
            keep = len(self._active) - max(0, self._quiet - 3)
            seg = np.concatenate(self._active[:keep])
        self._active = []
        self._speech = self._quiet = 0
        return seg

    def feed(self, pcm: npt.ArrayLike) -> list[npt.NDArray[np.int16]]:
        data = np.concatenate([self._rest, np.asarray(pcm, dtype=np.int16)])
        n = len(data) // self.frame * self.frame
        self._rest = data[n:]
        out: list[npt.NDArray[np.int16]] = []
        for i in range(0, n, self.frame):
            fr = data[i:i + self.frame]
            rms = float(np.sqrt(np.mean(fr.astype(np.float64) ** 2)))
            loud = rms >= self.min_rms
            if not self._active:
                if loud:
                    self._active = [*self._pre, fr]
                    self._pre.clear()
                    self._speech, self._quiet = 1, 0
                elif self._pre_len:
                    self._pre.append(fr)
                continue
            self._active.append(fr)
            if loud:
                self._speech += 1
                self._quiet = 0
            else:
                self._quiet += 1
            if self._quiet >= self.silence_frames or len(self._active) >= self.max_frames:
                seg = self._close()
                if seg is not None:
                    out.append(seg)
        return out
