"""Tier 0 — jessica-ts pushes its learning material to paul-ts (2026-12-21):
the rsync command, off by default, offline is not a failure, and paul's
nightly run learns from the pushed events exactly once."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
    IntentMatcher,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.push import (
    PushCfg,
    push,
    push_cmd,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
    Deps,
    NightlyCfg,
    remote_events,
    run,
)

REPO = Path(__file__).resolve().parents[3]
INTENTS = yaml.safe_load((REPO / "configs" / "intents" / "system.yaml").read_text(
    encoding="utf-8"))["intents"]
SEED = yaml.safe_load((REPO / "configs" / "command-examples.yaml").read_text(
    encoding="utf-8"))


def _learn(tmp: Path) -> Path:
    learn = tmp / "learning"
    (learn / "clips").mkdir(parents=True)
    (learn / "events.jsonl").write_text("{}\n", encoding="utf-8")
    return learn


def test_push_is_off_by_default_and_rsyncs_to_paul_ts(tmp_path):
    assert PushCfg.from_config(None, node="jessica").to == ""
    cfg = PushCfg.from_config({"to": "beret@paul-ts", "bwlimit_kbps": 200}, node="jessica")
    assert cfg.remote_dir == ".local/share/blazen/learning/remote-jessica"
    learn = _learn(tmp_path)
    cmd = push_cmd(cfg, learn)
    assert cmd[0] == "rsync" and "--bwlimit=200" in cmd
    assert cmd[-1] == "beret@paul-ts:.local/share/blazen/learning/remote-jessica/"
    assert str(learn / "events.jsonl") in cmd and str(learn / "clips") in cmd
    assert any("BatchMode=yes" in c for c in cmd)  # never prompts in a unit


def test_offline_push_is_not_a_failure(tmp_path):
    learn = _learn(tmp_path)
    calls = []

    def down(cmd, **_k):  # noqa: ANN001, ANN003, ANN202
        calls.append(cmd)
        return SimpleNamespace(returncode=255, stderr="ssh: connect timed out")

    assert push(PushCfg(to="beret@paul-ts", remote_dir="x"), learn, run=down) == 0
    assert calls
    assert push(PushCfg(), learn, run=down) == 0 and len(calls) == 1  # off → no call


def _events(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def test_remote_events_are_read_by_offset(tmp_path):
    f = tmp_path / "remote-jessica-ts" / "events.jsonl"
    _events(f, [{"outcome": "executed"}] * 3)
    rows, off = remote_events(tmp_path, {})
    assert len(rows["jessica-ts"]) == 3 and off == {"jessica-ts": 3}
    _events(f, [{"outcome": "not_understood"}])
    rows, off = remote_events(tmp_path, off)
    assert rows["jessica-ts"] == [{"outcome": "not_understood"}] and off["jessica-ts"] == 4


def test_nightly_learns_from_pushed_commands_once(tmp_path):
    learn = tmp_path / "learning"
    # pushed late: its timestamp is BEFORE paul's last run — still learned
    _events(learn / "remote-jessica-ts" / "events.jsonl", [
        {"ts": "2026-12-01T10:00:00+00:00", "outcome": "executed",
         "intent": "music_next", "text": "Dżesika, dawaj kolejny kawałek"}])
    (learn / "self-improve-state.json").write_text(
        json.dumps({"last_run": "2026-12-20T02:00:00+01:00"}), encoding="utf-8")
    deps = Deps(seed=SEED, matcher=IntentMatcher(INTENTS), embedder=None,
                candidates=lambda _t: [], chat=None, whisper=None, voice=None)
    now = datetime(2026, 12, 22, 2, 0).astimezone()
    rep = run(tmp_path, NightlyCfg(enabled=True), deps, now)
    assert rep.added == {"music_next": 1}
    assert any(n.startswith("jessica-ts: 1") for n in rep.notes)
    again = run(tmp_path, NightlyCfg(enabled=True), deps, now)
    assert again.added == {} and not any("jessica-ts" in n for n in again.notes)
