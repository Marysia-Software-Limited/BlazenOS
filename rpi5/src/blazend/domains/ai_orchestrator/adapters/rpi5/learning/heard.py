"""What the nightly steps agree on about a heard segment (2026-12-24).

One definition each of: whose voice it is (:func:`owner_voiced`), which
transcripts belong to tonight (:func:`night_rows`), and what the wake detector
did while it was recorded (:class:`WakeHistory`).
"""

from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from blazend.domains.voice_input.adapters.rpi5.asr.wake_log import (
    BELOW_THRESHOLD,
    WAKE_FIRED,
    WAKE_OUTCOMES,
)

# A segment's `ts` is when it was stored, i.e. its END: up to `silence_s` plus
# one poll after the last kept frame.
_BEFORE_S = 1.5
_AFTER_S = 0.5
# A command is logged once it was captured, transcribed and dispatched.
_COMMAND_LAG_S = 10.0


def jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def parse_ts(value: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return t if t.tzinfo is not None else t.astimezone()


def owner_voiced(row: dict[str, Any], owner_sim: float) -> bool:
    """The owner's voice: a speaker-ID score at or above ``owner_sim``
    (``learning.yaml nightly.owner_sim``). No score = not the owner. Until
    2026-12-23 the digest trusted unscored rows, and read a key that does not
    exist, so all 3292 segments with speech were "the owner"; 197 were."""
    sim = row.get("speaker_sim")
    if isinstance(sim, bool) or not isinstance(sim, (int, float)):
        return False
    return float(sim) >= owner_sim


def night_rows(heard: Path, since: datetime | None) -> list[tuple[Path, dict[str, Any]]]:
    """(segment path, transcript row) of everything not learned from yet: rows
    transcribed after the last run. A segment left over from an earlier day
    counts on the night it is transcribed; older rows have no such stamp and
    go by their own time."""
    out = []
    for f in sorted(heard.glob("*/transcripts.jsonl")) if heard.is_dir() else []:
        for r in jsonl(f):
            t = parse_ts(r.get("transcribed_at") or r.get("ts"))
            if since is None or (t is not None and t > since):
                out.append((f.parent / str(r.get("file")), r))
    return out


def _span(row: dict[str, Any]) -> tuple[datetime, datetime] | None:
    end = parse_ts(row.get("ts"))
    if end is None:
        return None
    dur = float(row.get("dur") or 0.0)
    return end - timedelta(seconds=dur + _BEFORE_S), end + timedelta(seconds=_AFTER_S)


class WakeHistory:
    """The events log, looked up by the time a segment covers."""

    def __init__(self, events: Iterable[dict[str, Any]], owner_sim: float) -> None:
        wakes, commands = [], []
        for e in events:
            t = parse_ts(e.get("ts"))
            if t is None:
                continue
            if e.get("outcome") in WAKE_OUTCOMES:
                wakes.append((t, e))
            elif owner_voiced(e, owner_sim):
                commands.append(t)
        wakes.sort(key=lambda x: x[0])
        self._wakes = wakes
        self._times = [t for t, _ in wakes]
        self._owner_commands = sorted(commands)

    def during(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        span = _span(row)
        if span is None:
            return []
        lo, hi = bisect_left(self._times, span[0]), bisect_right(self._times, span[1])
        return [e for _, e in self._wakes[lo:hi]]

    def outcome(self, row: dict[str, Any]) -> tuple[str, str]:
        """``(fired | rejected | none | unlogged, reason)`` for the segment.
        ``unlogged`` = it is older than the first wake event, so silence in the
        log proves nothing. The strongest decision in the segment wins."""
        hits = self.during(row)
        for e in hits:
            if e.get("outcome") == WAKE_FIRED:
                return "fired", str(e.get("reason") or "")
        reasons = [str(e.get("reason") or "?") for e in hits]
        if reasons:
            return "rejected", next((r for r in reasons if r != BELOW_THRESHOLD), BELOW_THRESHOLD)
        end = parse_ts(row.get("ts"))
        if not self._times or end is None or end < self._times[0]:
            return "unlogged", ""
        return "none", ""

    def priority(self, row: dict[str, Any]) -> str:
        """What is known before transcription: ``wake`` (the detector fired or
        nearly did), ``owner`` (a command captured here was scored as the
        owner's voice) or ``other``."""
        span = _span(row)
        if span is None:
            return "other"
        if self.during(row):
            return "wake"
        lo = bisect_left(self._owner_commands, span[0])
        hi = bisect_right(self._owner_commands, span[1] + timedelta(seconds=_COMMAND_LAG_S))
        return "owner" if hi > lo else "other"
