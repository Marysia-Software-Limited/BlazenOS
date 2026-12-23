"""Missed wakes waiting for the owner (2026-12-24).

The owner said the name and the detector stayed silent: such a clip is the best
wake positive there is, if the transcript is right. Whisper writes the name onto
other words, so nothing here is trained on by itself. The night only lists the
clips in ``learning/wake-candidates.jsonl`` (a reference, never the words) and
the report says how many wait. The owner listens and decides::

    python -m blazend.domains.ai_orchestrator.adapters.rpi5.learning --wake-candidates
    … --confirm-wake 2026-12-22/181500-000000.flac      # opens with the name
    … --confirm-wake 2026-12-22/181500-000000.flac@3.5  # name starts at 3.5 s
    … --reject-wake 2026-12-22/181500-000000.flac

``scripts/learn-sync.py`` does not fit: it takes whole clips of commands Jessica
asked to have repeated, and takes them without a question.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.wake import is_wake_fuzzy
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.heard import (
    WakeHistory,
    jsonl,
    owner_voiced,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.wake_retrain import (
    WakeCfg,
    _starts_with_wake,
    store_positive,
)
from blazend.domains.voice_input.adapters.rpi5.asr.wake_log import BELOW_THRESHOLD

FILE = "wake-candidates.jsonl"

ReadAudio = Callable[[Path], "npt.NDArray[np.int16] | None"]


def clip_id(seg: Path) -> str:
    return f"{seg.parent.name}/{seg.name}"


def find(
    rows: Iterable[tuple[Path, dict[str, Any]]],
    history: WakeHistory,
    *,
    owner_sim: float,
    min_logprob: float,
) -> list[dict[str, Any]]:
    """Owner-voiced segments that name Jessica while the detector did not fire."""
    out = []
    for seg, row in rows:
        text = str(row.get("text") or "")
        if not is_wake_fuzzy(text) or not owner_voiced(row, owner_sim):
            continue
        if float(row.get("logprob", -10.0)) < min_logprob:
            continue
        outcome, reason = history.outcome(row)
        if outcome != "none" and reason != BELOW_THRESHOLD:
            continue
        scores = [e["score"] for e in history.during(row) if e.get("score") is not None]
        out.append(
            {
                "clip": clip_id(seg),
                "ts": row.get("ts"),
                "speaker_sim": row.get("speaker_sim"),
                "score": max(scores, default=None),
                "opens_with_name": _starts_with_wake(text),
                "status": "pending",
            }
        )
    return out


def _save(path: Path, rows: list[dict[str, Any]]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    tmp.replace(path)


def add(learn: Path, found: list[dict[str, Any]], *, dry_run: bool = False) -> int:
    """Append candidates not listed yet; a decided clip never comes back.
    Returns how many are new (``dry_run`` only counts)."""
    path = learn / FILE
    rows = jsonl(path)
    have = {r.get("clip") for r in rows}
    new = [r for r in found if r["clip"] not in have]
    if new and not dry_run:
        _save(path, rows + new)
    return len(new)


def waiting(learn: Path, heard: Path) -> list[dict[str, Any]]:
    """Undecided candidates whose clip still exists (heard/ keeps 30 days)."""
    return [
        r
        for r in jsonl(learn / FILE)
        if r.get("status") == "pending" and (heard / str(r.get("clip"))).is_file()
    ]


def confirm(learn: Path, heard: Path, cfg: WakeCfg, spec: str, read: ReadAudio) -> str:
    """Make one candidate a training (or held-out) positive."""
    clip, _, at = spec.partition("@")
    rows = jsonl(learn / FILE)
    row = next((r for r in rows if r.get("clip") == clip), None)
    if row is None:
        return f"{clip}: not a candidate"
    if row.get("status") != "pending":
        return f"{clip}: already {row.get('status')}"
    if not at and not row.get("opens_with_name"):
        return f"{clip}: the name is not at the start, add @SECONDS"
    try:
        start_s = float(at or 0.0)
    except ValueError:
        return f"{clip}: @{at} is not a number of seconds"
    pcm = read(heard / clip)
    if pcm is None:
        return f"{clip}: the recording cannot be read (deleted after the retention period?)"
    if not store_positive(cfg, heard / clip, pcm, start_s):
        return f"{clip}: nothing at {start_s:g} s, or already a sample"
    row["status"] = "confirmed"
    _save(learn / FILE, rows)
    return f"{clip}: confirmed"


def reject(learn: Path, clip: str) -> str:
    rows = jsonl(learn / FILE)
    row = next((r for r in rows if r.get("clip") == clip), None)
    if row is None or row.get("status") != "pending":
        return f"{clip}: not a waiting candidate"
    row["status"] = "rejected"
    _save(learn / FILE, rows)
    return f"{clip}: rejected"
