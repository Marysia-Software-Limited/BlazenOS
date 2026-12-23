"""Wake decisions as learning events (2026-12-24).

The nightly report of 2026-12-22 counted 40 mentions of the name in the day's
transcripts against an empty command history: a missed wake and the TV saying
the name looked the same. The ASR sees every ``wake.detected`` and decides what
becomes of it, and ``blazend-wake`` tells it about the near-misses, so it writes
one row per decision to ``<state>/learning/events.jsonl``:

``{"ts", "outcome": "wake_fired" | "wake_rejected", "score", "reason"}`` plus the
speaker score when the window got one. ``ts`` is the moment of the detection.
Never any text: the transcript lives with the heard segment, and a row without
text stays out of the history that goes to Claude.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

WAKE_FIRED = "wake_fired"
WAKE_REJECTED = "wake_rejected"
WAKE_OUTCOMES = frozenset({WAKE_FIRED, WAKE_REJECTED})
# The detector scored close to the threshold but did not fire.
BELOW_THRESHOLD = "below_threshold"


def events_path() -> Path:
    """The same file the orchestrator labels commands in."""
    d = os.environ.get("BLAZEN_DATA_DIR")
    state = Path(d).parent if d else Path("/var/lib/blazen")
    return state / "learning" / "events.jsonl"


def record_wake(
    outcome: str,
    reason: str,
    *,
    score: float | None,
    age_s: float = 0.0,
    speaker: dict[str, Any] | None = None,
) -> None:
    """Append one decision about a detection made ``age_s`` seconds ago.
    Best-effort: learning must never break the voice path."""
    row = {
        "ts": (datetime.now(UTC) - timedelta(seconds=max(0.0, age_s))).isoformat(),
        "outcome": outcome,
        "score": None if score is None else round(score, 3),
        "reason": reason,
        **(speaker or {}),
    }
    try:
        path = events_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError as exc:
        log.debug("wake event write failed: %s", exc)
