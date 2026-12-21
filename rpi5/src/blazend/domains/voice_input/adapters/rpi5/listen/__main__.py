"""``blazend-listen`` — always-on listening store (see the package docstring).

Run: ``python -m blazend.domains.voice_input.adapters.rpi5.listen``
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np
import numpy.typing as npt

from blazend.config import load
from blazend.domains.voice_input.adapters.rpi5.audio import RingReader
from blazend.domains.voice_input.adapters.rpi5.listen import (
    Segmenter,
    heard_root,
    paused,
    prune,
)
from blazend.ipc import runtime_dir

log = logging.getLogger("blazend.listen")


def _write(seg: npt.NDArray[np.int16], sr: int, path: Path) -> Path:
    """FLAC when soundfile is available (≈half the size), else WAV."""
    try:
        import soundfile as sf  # type: ignore[import-not-found]

        out = path.with_suffix(".flac")
        sf.write(str(out), seg, sr, format="FLAC", subtype="PCM_16")
        return out
    except Exception:  # noqa: BLE001 — no soundfile / libsndfile → plain wav
        out = path.with_suffix(".wav")
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(np.asarray(seg, dtype="<i2").tobytes())
        return out


def store(seg: npt.NDArray[np.int16], sr: int, root: Path, *, playing: bool,
          now: datetime | None = None) -> dict[str, object]:
    """Write one segment + its index row under ``root/YYYY-MM-DD/``."""
    now = now or datetime.now().astimezone()
    day = root / now.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    f = _write(seg, sr, day / now.strftime("%H%M%S-%f"))
    x = seg.astype(np.float64)
    row: dict[str, object] = {
        "ts": now.isoformat(timespec="milliseconds"),
        "file": f.name,
        "dur": round(len(seg) / sr, 2),
        "rms": round(float(np.sqrt(np.mean(x**2))), 1),
        "peak": int(np.max(np.abs(seg))) if len(seg) else 0,
        "playing": playing,
    }
    with (day / "index.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


async def _open_ring(path: Path) -> RingReader:
    while True:
        if path.exists():
            try:
                return RingReader(path)
            except (ValueError, OSError):
                pass
        await asyncio.sleep(1.0)


async def run() -> None:
    cfg = load("learning").get("listen", {}) or {}
    if not bool(cfg.get("enabled", False)):
        log.info("listen disabled (learning.yaml listen.enabled) — idle")
        while True:
            await asyncio.sleep(3600)
    rt = runtime_dir()
    root = heard_root()
    root.mkdir(parents=True, exist_ok=True)
    retention = int(cfg.get("retention_days", 30))
    ring = await _open_ring(rt / "audio-ring.shm")
    sr = ring.sample_rate
    seg = Segmenter(
        sr, min_rms=float(cfg.get("min_rms", 150.0)),
        silence_s=float(cfg.get("silence_s", 0.8)),
        min_s=float(cfg.get("min_s", 0.5)), max_s=float(cfg.get("max_s", 30.0)),
        pre_s=float(cfg.get("pre_s", 0.3)))
    log.info("listen online: ring %d Hz, store %s, retention %d d", sr, root, retention)
    last = ring.write_pos
    next_prune = 0.0
    kept = 0
    while True:
        await asyncio.sleep(0.25)
        if time.monotonic() >= next_prune:
            gone = prune(root, retention)
            if gone:
                log.info("pruned %d day(s): %s", len(gone), ", ".join(gone))
            next_prune = time.monotonic() + 3600
            if kept:
                log.info("kept %d segment(s) in the last hour", kept)
                kept = 0
        try:
            end = ring.write_pos
        except (ValueError, OSError):
            ring = await _open_ring(rt / "audio-ring.shm")
            last = ring.write_pos
            seg.reset()
            continue
        if end < last or end - last > ring.capacity:
            # audio-in restarted (new ring) or we fell behind: don't stitch
            last = end
            seg.reset()
            continue
        chunk = ring.read_range(last, end)
        last = end
        if paused(root) or (rt / "speaking").exists():
            seg.reset()  # never keep Jessica's own voice; honour the pause
            continue
        playing = (rt / "speaker-busy").exists()
        for piece in seg.feed(chunk):
            try:
                store(piece, sr, root, playing=playing)
                kept += 1
            except OSError as e:
                log.warning("listen: cannot store segment: %s", e)


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(name)s] %(message)s")
    asyncio.run(run())


if __name__ == "__main__":
    main()
