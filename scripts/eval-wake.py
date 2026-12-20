#!/usr/bin/env python3
"""Score wavs with a wake classifier the way `blazend-wake` streams them.

The retrain loop judged a model on 3 s training-style clips; the number that
matters live is **false fires per hour of continuous speech** (paul 12/2026:
~29 fires/day on TV with a model whose held-out clip score looked fine). This
tool slides the classifier over whole recordings — any length — and reports
fires per hour at several thresholds (with the runtime cooldown), or the
per-file fire rate for a directory of positives.

Usage:
  .venv-train/bin/python scripts/eval-wake.py MODEL.onnx --neg DIR_OR_WAV...
  .venv-train/bin/python scripts/eval-wake.py MODEL.onnx --pos ~/wake-samples/dzesika
  ... --dump-hard OUT.npz   # save windows scoring >= --hard-thr (hard negatives)
"""

from __future__ import annotations

import argparse
import wave
from pathlib import Path

import numpy as np

SR = 16_000
WIN = 16  # classifier window (embeddings)
EMB_STEP_S = 0.08  # one embedding per 8 mel frames
CHUNK_S = 60
THRESHOLDS = (0.5, 0.6, 0.7, 0.8, 0.9, 0.95)


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if w.getnchannels() != 1 or w.getframerate() != SR:
            raise SystemExit(f"{path}: need mono 16 kHz")
    return pcm


def embed_stream(af, pcm: np.ndarray) -> list[tuple[float, np.ndarray]]:
    """[(t0_seconds, embeddings (N,96))] for a recording of any length. Two
    phases 40 ms apart stand in for the runtime, which re-frames its rolling
    buffer every 200 ms (so the embedding grid is not fixed to the file)."""
    out = []
    step = CHUNK_S * SR
    for phase in (0, 640):
        for start in range(phase, max(phase + 1, len(pcm) - SR), step):
            seg = pcm[start : start + step + 3 * SR]  # 3 s overlap: no seam gap
            if len(seg) < 2 * SR:
                continue
            emb = af._get_embeddings(seg, window_size=76, step_size=8)  # noqa: SLF001
            out.append((start / SR, emb.astype(np.float32)))
    return out


def windows(emb: np.ndarray) -> np.ndarray:
    n = emb.shape[0] - WIN + 1
    if n <= 0:
        return np.empty((0, WIN, 96), dtype=np.float32)
    idx = np.arange(WIN)[None, :] + np.arange(n)[:, None]
    return emb[idx]


def score_file(af, sess, pcm: np.ndarray, hard_thr: float | None = None,
               sample_every: int = 0):
    """(times, scores[, hard windows]) over the whole recording."""
    times, scores, hard = [], [], []
    for t0, emb in embed_stream(af, pcm):
        w = windows(emb)
        if not len(w):
            continue
        s = np.concatenate([
            sess.run(None, {"x": w[i : i + 1]})[0].ravel() for i in range(len(w))
        ]) if sess.get_inputs()[0].shape[0] == 1 else sess.run(None, {"x": w})[0].ravel()
        times.append(t0 + (np.arange(len(w)) + WIN) * EMB_STEP_S)
        scores.append(s)
        if hard_thr is not None:
            keep = s >= hard_thr
            if sample_every:
                keep[::sample_every] = True
            if keep.any():
                hard.append(w[keep])
    if not scores:
        return np.empty(0), np.empty(0), []
    return np.concatenate(times), np.concatenate(scores), hard


def fires(times: np.ndarray, scores: np.ndarray, thr: float, cooldown_s: float) -> int:
    n, until = 0, -1.0
    order = np.argsort(times)
    for t, s in zip(times[order], scores[order], strict=True):
        if s >= thr and t >= until:
            n += 1
            until = t + cooldown_s
    return n


def expand(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        out.extend(sorted(p.glob("*.wav")) if p.is_dir() else [p])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("model", type=Path)
    ap.add_argument("--neg", type=Path, nargs="*", default=[])
    ap.add_argument("--pos", type=Path, nargs="*", default=[])
    ap.add_argument("--cooldown-s", type=float, default=2.0)
    ap.add_argument("--dump-hard", type=Path)
    ap.add_argument("--hard-thr", type=float, default=0.3)
    ap.add_argument("--sample-every", type=int, default=0,
                    help="with --dump-hard: also keep every Nth window regardless "
                         "of score (plain coverage of the recording)")
    ap.add_argument("--limit", type=int, default=0, help="score at most N files per set")
    args = ap.parse_args()

    import onnxruntime as ort
    from openwakeword.utils import AudioFeatures

    af = AudioFeatures()
    sess = ort.InferenceSession(str(args.model))
    if args.neg:
        files = expand(args.neg)
        if args.limit:
            files = files[: args.limit]
        total_s, counts, hard_all = 0.0, dict.fromkeys(THRESHOLDS, 0), []
        for p in files:
            pcm = load_wav(p)
            t, s, hard = score_file(af, sess, pcm,
                                    args.hard_thr if args.dump_hard else None,
                                    args.sample_every)
            total_s += len(pcm) / SR
            hard_all.extend(hard)
            for thr in THRESHOLDS:
                counts[thr] += fires(t, s, thr, args.cooldown_s)
        hours = total_s / 3600
        print(f"NEGATIVES {len(files)} files, {hours:.2f} h")
        for thr in THRESHOLDS:
            print(f"  thr {thr:.2f}: {counts[thr]:5d} fires  = {counts[thr] / max(hours, 1e-9):7.1f} /h")
        if args.dump_hard:
            hw = (np.concatenate(hard_all) if hard_all
                  else np.empty((0, WIN, 96), dtype=np.float32))
            np.savez_compressed(args.dump_hard, windows=hw)
            print(f"  {len(hw)} hard windows (score >= {args.hard_thr}) → {args.dump_hard}")
    if args.pos:
        files = expand(args.pos)
        if args.limit:
            files = files[: args.limit]
        best = []
        for p in files:
            # same framing as a live utterance: silence around the word
            pcm = np.concatenate([np.zeros(SR, np.int16), load_wav(p),
                                  np.zeros(SR, np.int16)])
            _, s, _ = score_file(af, sess, pcm)
            best.append(float(s.max()) if len(s) else 0.0)
        b = np.array(best)
        print(f"POSITIVES {len(files)} files")
        for thr in THRESHOLDS:
            print(f"  thr {thr:.2f}: {int((b >= thr).sum())}/{len(b)} fire")
        print("  misses @0.8:", [f.name for f, v in zip(files, best, strict=True) if v < 0.8][:12])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
