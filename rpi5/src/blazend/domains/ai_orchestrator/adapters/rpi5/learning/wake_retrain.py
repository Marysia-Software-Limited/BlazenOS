"""Nightly wake-word material + gated retrain (2026-12-21, phase 4 step 6).

Material comes from the transcribed ``heard/`` segments:

- **positives** — owner-voiced segments whose transcript *starts* with the
  name ("Dżesika, puść…") and where the detector fired (a missed one waits for
  the owner, see ``wake_candidates``): the first ``POS_S`` seconds (the word itself, as
  the curated ``dzesika/`` clips are). Every 5th one (by name hash) goes to a
  held-out set that is never trained on — the gate's honest positives.
- **negatives** — speech that never names Jessica (TV, radio, talk), up to
  ``NEG_S`` seconds; capped per night and in total.

A retrain (``scripts/train-wake.py`` in ``repo``, its ``.venv-train``) runs
only when ``min_new_positives`` new training positives arrived since the last
one. The candidate is deployed only when, on held-out data at the live
threshold, it fires **no more often per hour** on negatives and **misses no
more** positives than the current model — and is better on at least one.
Then the old model is kept as ``jessica.onnx.bak-<day>`` and only
``blazend-wake`` restarts.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
import wave
import zlib
from collections.abc import Callable, Container, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.wake import (
    _WAKE_RE,
    is_wake_fuzzy,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.heard import owner_voiced

log = logging.getLogger(__name__)

POS_S = 1.5
NEG_S = 12.0
SR = 16000


@dataclass(frozen=True)
class WakeCfg:
    enabled: bool = False
    repo: str = ""
    samples: str = "~/wake-samples"
    model: str = ""             # the live classifier (…/models/wake/jessica.onnx)
    threshold: float = 0.8
    min_new_positives: int = 10
    min_holdout_positives: int = 5
    holdout_neg: tuple[str, ...] = ()
    negatives_per_night: int = 300
    negatives_cap: int = 3000
    restart_cmd: tuple[str, ...] = ("systemctl", "--user", "restart", "blazend-wake")

    @classmethod
    def from_config(cls, d: dict[str, Any] | None) -> WakeCfg:
        d = d or {}
        rc = d.get("restart_cmd") or cls.restart_cmd
        return cls(
            enabled=bool(d.get("enabled", False)),
            repo=str(d.get("repo", "") or ""),
            samples=str(d.get("samples", "~/wake-samples")),
            model=str(d.get("model", "") or ""),
            threshold=float(d.get("threshold", 0.8)),
            min_new_positives=int(d.get("min_new_positives", 10)),
            min_holdout_positives=int(d.get("min_holdout_positives", 5)),
            holdout_neg=tuple(str(x) for x in d.get("holdout_neg", []) or []),
            negatives_per_night=int(d.get("negatives_per_night", 300)),
            negatives_cap=int(d.get("negatives_cap", 3000)),
            restart_cmd=tuple(rc.split() if isinstance(rc, str) else (str(x) for x in rc)),
        )

    def dirs(self) -> tuple[Path, Path, Path, Path]:
        root = Path(self.samples).expanduser()
        return (root, root / "auto-positives", root / "auto-holdout",
                root / "auto-negatives")


@dataclass
class WakeReport:
    new_positives: int = 0
    new_holdout: int = 0
    new_negatives: int = 0
    trained: bool = False
    deployed: bool = False
    current: dict[str, float] = field(default_factory=dict)
    candidate: dict[str, float] = field(default_factory=dict)
    note: str = ""


def _starts_with_wake(text: str) -> bool:
    m = _WAKE_RE.search(text)
    return m is not None and not re.search(r"\w", text[: m.start()])


def _write_wav(path: Path, pcm: npt.NDArray[np.int16]) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.astype("<i2").tobytes())


def store_positive(cfg: WakeCfg, seg_path: Path, pcm: npt.NDArray[np.int16],
                   start_s: float = 0.0) -> str:
    """Cut the name out of a segment into the sample dirs: ``positive``,
    ``holdout`` (every 5th by name hash, never trained on), or "" when there is
    no audio there or the sample already exists."""
    _root, pos, hold, _neg = cfg.dirs()
    name = f"heard-{seg_path.parent.name}-{seg_path.stem}.wav"
    held = zlib.crc32(name.encode()) % 5 == 0
    dest = (hold if held else pos) / name
    first = int(start_s * SR)
    if dest.exists() or first < 0 or first >= len(pcm):
        return ""
    dest.parent.mkdir(parents=True, exist_ok=True)
    _write_wav(dest, pcm[first: first + int(POS_S * SR)])
    return "holdout" if held else "positive"


def harvest(transcripts: Iterable[tuple[Path, dict[str, Any]]],
            read: Callable[[Path], npt.NDArray[np.int16] | None],
            cfg: WakeCfg, owner_sim: float, min_logprob: float,
            unconfirmed: Container[str] = ()) -> WakeReport:
    """Copy tonight's wake material into the sample dirs (idempotent by name).
    ``unconfirmed`` — clips (``<day>/<file>``) that must not become positives."""
    rep = WakeReport()
    _root, pos, hold, neg = cfg.dirs()
    for d in (pos, hold, neg):
        d.mkdir(parents=True, exist_ok=True)
    for seg_path, row in transcripts:
        text = str(row.get("text", ""))
        if not text or float(row.get("logprob", -10.0)) < min_logprob:
            continue
        name = f"heard-{seg_path.parent.name}-{seg_path.stem}.wav"
        if _starts_with_wake(text) and owner_voiced(row, owner_sim):
            if f"{seg_path.parent.name}/{seg_path.name}" in unconfirmed:
                continue  # the detector stayed silent: the owner decides (wake_candidates)
            if (pos / name).exists() or (hold / name).exists():
                continue
            pcm = read(seg_path)
            if pcm is None:
                continue
            kind = store_positive(cfg, seg_path, pcm)
            rep.new_holdout += kind == "holdout"
            rep.new_positives += kind == "positive"
        elif not is_wake_fuzzy(text) and rep.new_negatives < cfg.negatives_per_night:
            dest = neg / name
            if dest.exists():
                continue
            pcm = read(seg_path)
            if pcm is None:
                continue
            _write_wav(dest, pcm[: int(NEG_S * SR)])
            rep.new_negatives += 1
    autos = sorted(neg.glob("heard-*.wav"))  # heard-<day>-<time>: oldest first
    if cfg.negatives_cap and len(autos) > cfg.negatives_cap:
        for f in autos[: len(autos) - cfg.negatives_cap]:
            f.unlink(missing_ok=True)
    return rep


# -- eval-wake output parsing ------------------------------------------------------


def parse_eval(out: str, thr: float) -> dict[str, float]:
    """``fires_per_h`` from the NEGATIVES block, ``pos_hit``/``pos_n`` from the
    POSITIVES block of scripts/eval-wake.py at threshold ``thr``."""
    res: dict[str, float] = {}
    block = ""
    for line in out.splitlines():
        if line.startswith("NEGATIVES"):
            block = "neg"
        elif line.startswith("POSITIVES"):
            block = "pos"
        m = re.match(r"\s*thr ([\d.]+):\s*(.*)$", line)
        if not m or abs(float(m.group(1)) - thr) > 1e-6:
            continue
        rest = m.group(2)
        if block == "neg":
            r = re.search(r"=\s*([\d.]+)\s*/h", rest)
            if r:
                res["fires_per_h"] = float(r.group(1))
        elif block == "pos":
            r = re.match(r"(\d+)/(\d+)", rest)
            if r:
                res["pos_hit"], res["pos_n"] = float(r.group(1)), float(r.group(2))
    return res


def better(cand: dict[str, float], cur: dict[str, float]) -> bool:
    """Not worse on either axis and better on at least one."""
    keys = ("fires_per_h", "pos_hit")
    if any(k not in cand or k not in cur for k in keys):
        return False
    no_worse = cand["fires_per_h"] <= cur["fires_per_h"] and cand["pos_hit"] >= cur["pos_hit"]
    strictly = cand["fires_per_h"] < cur["fires_per_h"] or cand["pos_hit"] > cur["pos_hit"]
    return no_worse and strictly


Runner = Callable[..., Any]


def _state(root: Path) -> dict[str, Any]:
    p = root / "auto-state.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def retrain(cfg: WakeCfg, day: str, *, run: Runner = subprocess.run,
            enough_time: Callable[[], bool] = lambda: True) -> WakeReport:
    """Train a candidate when there is enough new material, gate, deploy."""
    rep = WakeReport()
    root, pos, hold, neg = cfg.dirs()
    repo = Path(cfg.repo).expanduser()
    py = repo / ".venv-train" / "bin" / "python"
    model = Path(cfg.model).expanduser()
    if not (py.is_file() and model.is_file()):
        rep.note = "brak .venv-train albo modelu — retrening pominięty"
        return rep
    st = _state(root)
    trained_on = set(st.get("trained_on", []))
    fresh = [p.name for p in pos.glob("*.wav") if p.name not in trained_on]
    holdout = sorted(hold.glob("*.wav")) + sorted((root / "live-positives").glob("*.wav"))
    if len(fresh) < cfg.min_new_positives:
        rep.note = f"{len(fresh)}/{cfg.min_new_positives} nowych pozytywów — bez retreningu"
        return rep
    if len(holdout) < cfg.min_holdout_positives:
        rep.note = f"za mało odłożonych pozytywów ({len(holdout)}) do bramki — bez retreningu"
        return rep
    if not enough_time():
        rep.note = "za mało czasu do końca okna — retrening jutro"
        return rep

    with tempfile.TemporaryDirectory(prefix="wake-") as tmp:
        t = Path(tmp)
        pos_all, neg_all = t / "pos", t / "neg"
        pos_all.mkdir()
        neg_all.mkdir()
        for src, dst in (((root / "dzesika"), pos_all), (pos, pos_all),
                         ((root / "negatives"), neg_all), (neg, neg_all)):
            for f in src.glob("*.wav") if src.is_dir() else []:
                (dst / f"{src.name}-{f.name}").symlink_to(f)
        cand = t / "candidate.onnx"
        r = run([str(py), "scripts/train-wake.py", "--real-dir", str(pos_all),
                 "--neg-dir", str(neg_all), "--out", str(cand)],
                cwd=str(repo), capture_output=True, text=True, check=False)
        if r.returncode != 0 or not cand.is_file():
            rep.note = "trening nieudany: " + str(r.stderr)[-200:]
            return rep
        rep.trained = True
        hold_neg = [str(Path(h).expanduser()) for h in cfg.holdout_neg]

        def score(m: Path) -> dict[str, float]:
            hold_dir = t / "hold"
            hold_dir.mkdir(exist_ok=True)
            for f in holdout:
                link = hold_dir / f"{f.parent.name}-{f.name}"
                if not link.exists():
                    link.symlink_to(f)
            out = run([str(py), "scripts/eval-wake.py", str(m), "--neg", *hold_neg,
                       "--pos", str(hold_dir)],
                      cwd=str(repo), capture_output=True, text=True, check=False)
            return parse_eval(str(out.stdout), cfg.threshold)

        rep.current, rep.candidate = score(model), score(cand)
        if not better(rep.candidate, rep.current):
            rep.note = "kandydat nie jest lepszy — zostaje obecny model"
        else:
            shutil.copy2(model, model.with_name(f"{model.name}.bak-{day.replace('-', '')}"))
            shutil.copy2(cand, model)
            run(list(cfg.restart_cmd), check=False)
            rep.deployed = True
    st["trained_on"] = sorted(trained_on | set(fresh))
    st["last_retrain"] = datetime.now().isoformat(timespec="seconds")
    (root / "auto-state.json").write_text(json.dumps(st), encoding="utf-8")
    return rep
