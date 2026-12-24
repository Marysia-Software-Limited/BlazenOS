"""Reading the nightly learning reports (phase 5, 2026-12-21) — light on
purpose (stdlib only): the dispatcher answers "czego się nauczyłaś?" and the
orchestrator speaks the morning summary from here.

``<state>/learning/reports/<day>.json`` is written by the nightly run;
``<day>.spoken`` marks a summary as already said, so the morning summary
plays once per night (asking for it explicitly always works).
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any


def state_root() -> Path:
    d = os.environ.get("BLAZEN_DATA_DIR")
    return Path(d).parent if d else Path("/var/lib/blazen")


def reports_dir(state: Path | None = None) -> Path:
    return (state or state_root()) / "learning" / "reports"


def latest(state: Path | None = None) -> dict[str, Any] | None:
    """The newest report (by day), or None."""
    d = reports_dir(state)
    for p in sorted(d.glob("*.json"), reverse=True) if d.is_dir() else []:
        try:
            rep = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rep, dict) and rep.get("day"):
            return rep
    return None


def summary(rep: dict[str, Any], lang: str = "pl") -> str:
    key = "summary_en" if lang == "en" else "summary"
    return str(rep.get(key) or rep.get("summary") or "")


def morning_due(now: datetime, after_hour: int,
                state: Path | None = None) -> dict[str, Any] | None:
    """Last night's report when it hasn't been spoken yet and it is past
    ``after_hour``; else None. Only a report from a run that started today
    counts — a stale one (the run didn't happen) is not news."""
    if now.hour < after_hour:
        return None
    rep = latest(state)
    if rep is None or not str(rep.get("started", "")).startswith(now.date().isoformat()):
        return None
    if rep.get("dry_run") or (reports_dir(state) / f"{rep['day']}.spoken").exists():
        return None
    return rep


def mark_spoken(day: str, state: Path | None = None) -> None:
    d = reports_dir(state)
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{day}.spoken").touch()
    except OSError:
        pass


def attach(day: str, key: str, value: dict[str, Any] | None, section: list[str],
           clauses: list[dict[str, str]], state: Path | None = None) -> None:
    """Add the result of a stage that runs after the report is written: its
    section to the .md, ``value`` as ``key`` and the spoken ``{lang: sentence}``
    clauses to the .json."""
    path = reports_dir(state) / f"{day}.json"
    rep = json.loads(path.read_text(encoding="utf-8"))
    for lang, k in (("pl", "summary"), ("en", "summary_en")):
        rep[k] = " ".join([str(rep.get(k, "")), *(c[lang] for c in clauses if c)]).strip()
    rep[key] = value
    path.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    md = path.with_suffix(".md")
    lines = md.read_text(encoding="utf-8").rstrip().splitlines()
    if lines and lines[-1].startswith("_"):  # the closing summary, now longer
        lines.pop()
    lines += [*section, "", f"_{rep['summary']}_", ""]
    md.write_text("\n".join(lines), encoding="utf-8")


def attach_scorecard(day: str, card: dict[str, Any] | None, section: list[str],
                     clauses: list[dict[str, str]], state: Path | None = None) -> None:
    """The scorecard's (scorecard.py) section, card and clauses."""
    attach(day, "scorecard", card, section, clauses, state)
