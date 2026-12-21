"""Tier 0 — nightly wake material + gated retrain (2026-12-21): what becomes a
positive / held-out positive / negative, the eval-wake parser, and that a
candidate is deployed only when it is better on held-out data."""

from __future__ import annotations

import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from blazend.domains.ai_orchestrator.adapters.rpi5.learning.wake_retrain import (
    WakeCfg,
    _starts_with_wake,
    better,
    harvest,
    parse_eval,
    retrain,
)

EVAL_OUT = """NEGATIVES 92 files, 0.13 h
  thr 0.50:    10 fires  =    78.3 /h
  thr 0.80:     {neg:d} fires  =    {rate:.1f} /h
POSITIVES 6 files
  thr 0.50: 6/6 fire
  thr 0.80: {pos:d}/6 fire
  misses @0.8: []
"""


def _out(neg: int, rate: float, pos: int) -> str:
    return EVAL_OUT.format(neg=neg, rate=rate, pos=pos)


def _pcm(_p: Path) -> np.ndarray:
    return np.ones(16000 * 20, dtype=np.int16)


def _cfg(tmp: Path, **kw) -> WakeCfg:  # noqa: ANN003
    return WakeCfg(enabled=True, repo=str(tmp / "repo"), samples=str(tmp / "ws"),
                   model=str(tmp / "models" / "jessica.onnx"), min_new_positives=2,
                   min_holdout_positives=1, holdout_neg=(str(tmp / "hold-neg"),), **kw)


def test_only_an_utterance_that_starts_with_the_name_is_a_positive():
    assert _starts_with_wake("Dżesika, puść Trójkę")
    assert not _starts_with_wake("a wtedy Dżesika powiedziała")


def test_harvest_splits_owner_wakes_and_keeps_tv_as_negatives(tmp_path):
    cfg = _cfg(tmp_path, negatives_per_night=2)
    rows = [(tmp_path / "2026-12-21" / f"18{i:04d}.flac", r) for i, r in enumerate([
        {"text": "Dżesika, puść Trójkę", "speaker_sim": 0.8, "logprob": -0.2},
        {"text": "Dżesika, która godzina", "speaker_sim": 0.8, "logprob": -0.2},
        {"text": "Dżesika, co gra", "speaker_sim": 0.1, "logprob": -0.2},  # TV says it
        {"text": "wiadomości z kraju", "speaker_sim": 0.1, "logprob": -0.2},
        {"text": "prognoza pogody", "speaker_sim": 0.1, "logprob": -0.2},
        {"text": "a teraz reklama", "speaker_sim": 0.1, "logprob": -0.2},  # over the cap
    ])]
    rep = harvest(rows, _pcm, cfg, owner_sim=0.45, min_logprob=-1.0)
    _root, pos, hold, neg = cfg.dirs()
    assert rep.new_positives + rep.new_holdout == 2
    assert len(list(pos.glob("*.wav"))) + len(list(hold.glob("*.wav"))) == 2
    assert rep.new_negatives == 2  # the TV "Dżesika" is neither
    with wave.open(str(next(neg.glob("*.wav")))) as w:
        assert w.getnframes() == 12 * 16000  # negatives are cut to NEG_S
    again = harvest(rows, _pcm, cfg, owner_sim=0.45, min_logprob=-1.0)
    assert again.new_positives + again.new_holdout == 0  # idempotent


def test_eval_parser_and_gate():
    cur = parse_eval(_out(4, 30.0, 5), 0.8)
    assert cur == {"fires_per_h": 30.0, "pos_hit": 5.0, "pos_n": 6.0}
    assert better({"fires_per_h": 20.0, "pos_hit": 5.0}, cur)
    assert not better({"fires_per_h": 20.0, "pos_hit": 4.0}, cur)  # misses one more
    assert not better({"fires_per_h": 30.0, "pos_hit": 5.0}, cur)  # no gain
    assert not better({}, cur)


def _setup(tmp: Path, cfg: WakeCfg, fresh: int) -> None:
    py = tmp / "repo" / ".venv-train" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    model = Path(cfg.model)
    model.parent.mkdir(parents=True)
    model.write_bytes(b"OLD")
    _root, pos, hold, _neg = cfg.dirs()
    for d in (pos, hold):
        d.mkdir(parents=True)
    for i in range(fresh):
        (pos / f"heard-{i}.wav").write_bytes(b"")
    (hold / "heard-h.wav").write_bytes(b"")


def _runner(cand_out: str, calls: list[list[str]]):  # noqa: ANN202
    def run(cmd, **_kw):  # noqa: ANN001, ANN003, ANN202
        calls.append(list(cmd))
        if "scripts/train-wake.py" in cmd:
            Path(cmd[cmd.index("--out") + 1]).write_bytes(b"NEW")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "scripts/eval-wake.py" in cmd:
            is_cand = cmd[2].endswith("candidate.onnx")
            return SimpleNamespace(returncode=0, stderr="",
                                   stdout=cand_out if is_cand else _out(4, 30.0, 5))
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


def test_better_candidate_is_deployed_and_only_wake_restarts(tmp_path):
    cfg = _cfg(tmp_path)
    _setup(tmp_path, cfg, fresh=3)
    calls: list[list[str]] = []
    rep = retrain(cfg, "2026-12-22", run=_runner(_out(1, 7.5, 6), calls))
    assert rep.trained and rep.deployed
    model = Path(cfg.model)
    assert model.read_bytes() == b"NEW"
    assert (model.parent / "jessica.onnx.bak-20261222").read_bytes() == b"OLD"
    assert calls[-1] == ["systemctl", "--user", "restart", "blazend-wake"]


def test_worse_candidate_is_not_deployed_and_material_is_not_retrained_again(tmp_path):
    cfg = _cfg(tmp_path)
    _setup(tmp_path, cfg, fresh=3)
    calls: list[list[str]] = []
    rep = retrain(cfg, "2026-12-22", run=_runner(_out(9, 60.0, 6), calls))
    assert rep.trained and not rep.deployed
    assert Path(cfg.model).read_bytes() == b"OLD"
    assert not any("restart" in c for c in calls)
    rep2 = retrain(cfg, "2026-12-23", run=_runner(_out(1, 7.5, 6), []))
    assert not rep2.trained and "nowych pozytywów" in rep2.note


def test_no_retrain_without_enough_material_or_time(tmp_path):
    cfg = _cfg(tmp_path)
    _setup(tmp_path, cfg, fresh=1)
    assert not retrain(cfg, "d", run=_runner("", [])).trained
    cfg2 = _cfg(tmp_path / "b")
    _setup(tmp_path / "b", cfg2, fresh=3)
    rep = retrain(cfg2, "d", run=_runner("", []), enough_time=lambda: False)
    assert not rep.trained and "czasu" in rep.note
