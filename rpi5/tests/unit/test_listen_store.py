"""Tier 0 — always-on listening store (2026-12-21): segmentation, pause
switch, retention pruning, segment + index writing."""

from __future__ import annotations

import json
from datetime import date, datetime

import numpy as np
import pytest

from blazend.domains.voice_input.adapters.rpi5.listen import (
    Segmenter,
    paused,
    prune,
    set_paused,
)
from blazend.domains.voice_input.adapters.rpi5.listen.__main__ import store

SR = 16000
rng = np.random.default_rng(7)


def _tone(seconds: float, rms: float) -> np.ndarray:
    return rng.normal(0, rms, int(SR * seconds)).clip(-32768, 32767).astype(np.int16)


def test_speech_between_quiet_becomes_one_segment():
    seg = Segmenter(SR, min_rms=150, silence_s=0.8, min_s=0.5, pre_s=0.3)
    stream = np.concatenate([_tone(2, 30), _tone(1.5, 3000), _tone(2, 30)])
    out = []
    for i in range(0, len(stream), 4000):  # ring-sized polls, odd boundaries
        out += seg.feed(stream[i:i + 4000])
    assert len(out) == 1
    assert 1.5 <= len(out[0]) / SR <= 2.3  # speech + lead-in + short tail


def test_clicks_shorter_than_min_s_are_dropped():
    seg = Segmenter(SR, min_rms=150, silence_s=0.5, min_s=0.5)
    out = seg.feed(np.concatenate([_tone(1, 30), _tone(0.2, 3000), _tone(2, 30)]))
    assert out == []


def test_long_tv_is_cut_at_max_s():
    seg = Segmenter(SR, min_rms=150, max_s=5.0)
    out = seg.feed(_tone(12, 600))
    assert [round(len(o) / SR) for o in out] == [5, 5]


def test_reset_drops_the_open_segment():
    seg = Segmenter(SR, min_rms=150, silence_s=0.5)
    seg.feed(_tone(1, 3000))
    seg.reset()  # Jessica started speaking
    assert seg.feed(_tone(2, 30)) == []


def test_pause_marker_round_trip(tmp_path):
    assert not paused(tmp_path)
    set_paused(True, tmp_path)
    assert paused(tmp_path)
    set_paused(False, tmp_path)
    assert not paused(tmp_path)


def test_prune_keeps_the_retention_window(tmp_path):
    for d in ("2026-11-01", "2026-11-21", "2026-12-20", "notes"):
        (tmp_path / d).mkdir()
    gone = prune(tmp_path, 30, today=date(2026, 12, 21))
    assert gone == ["2026-11-01"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "2026-11-21", "2026-12-20", "notes"]


def test_store_writes_audio_and_index(tmp_path):
    now = datetime(2026, 12, 21, 8, 0, 1).astimezone()
    row = store(_tone(1, 2000), SR, tmp_path, playing=True, now=now)
    day = tmp_path / "2026-12-21"
    assert (day / str(row["file"])).is_file()
    idx = [json.loads(x) for x in (day / "index.jsonl").read_text().splitlines()]
    assert idx[0]["dur"] == 1.0 and idx[0]["playing"] is True


def _route(text: str, lang: str = "pl") -> str | None:
    """First-match-in-file-order, case-insensitive search — the Rust
    IntentRouter's semantics (domains/jessica-core/src/intent.rs)."""
    import re
    from pathlib import Path

    import yaml

    repo = Path(__file__).resolve().parents[3]
    data = yaml.safe_load(
        (repo / "configs" / "intents" / "system.yaml").read_text(encoding="utf-8"))
    order = (lang, "en" if lang == "pl" else "pl")
    for intent in data["intents"]:
        for code in order:
            for pat in intent["triggers"].get(code, []):
                if re.search(pat, text, re.IGNORECASE):
                    return str(intent["name"])
    return None


@pytest.mark.parametrize(("text", "lang", "intent"), [
    ("nie nagrywaj", "pl", "listen_pause"),
    ("Dżesika, nie nagrywaj.", "pl", "listen_pause"),
    ("przestań się uczyć", "pl", "listen_pause"),
    ("wyłącz nagrywanie", "pl", "listen_pause"),  # not radio_stop ("nagrywanie" ∋ "gra")
    ("możesz znowu nagrywać", "pl", "listen_resume"),
    ("czy mnie nagrywasz?", "pl", "listen_status"),
    ("przestań słuchać", "pl", "go_to_sleep"),  # unchanged: stop reacting
    ("a ona nie nagrywaj tego mówiła", "pl", None),  # TV: whole utterance only
    ("stop recording", "en", "listen_pause"),
    ("you can record again", "en", "listen_resume"),
    ("are you recording?", "en", "listen_status"),
])
def test_listen_intents_route(text, lang, intent):
    assert _route(text, lang) == intent
