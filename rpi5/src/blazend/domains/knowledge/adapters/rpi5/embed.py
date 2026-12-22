"""Embeddings through the compute pool — Ollama ``/api/embed`` on every node.

Every worker serves the same model (``bge-m3``, 1024-d, multilingual), so
vectors from the 3090, the 780M and rachel are interchangeable. Vectors are
L2-normalised here.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np
import numpy.typing as npt

from blazend.domains.knowledge.core.compute_pool import (
    ALWAYS,
    ComputePool,
    Worker,
    workers_from_mesh,
)

log = logging.getLogger("blazend.knowledge.embed")

Vecs = npt.NDArray[np.float32]

# The query path keeps bge-m3 resident on the always-on worker (~0.7 GB) so a
# question never waits for a cold load, and gives up fast so the next worker
# (or no RAG at all) can still answer inside the turn's budget.
QUERY_KEEP_ALIVE = "24h"
QUERY_TIMEOUT_S = 5.0


def _post(url: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — mesh URL
        out = json.loads(resp.read().decode("utf-8"))
    return out if isinstance(out, dict) else {}


def ollama_embed(w: Worker, texts: Sequence[str], *, timeout: float = 120.0,
                 keep_alive: str = "30m") -> Vecs:
    body = {"model": w.model or "bge-m3", "input": list(texts), "keep_alive": keep_alive,
            "truncate": True}
    data = _post(w.url.rstrip("/") + "/api/embed", body, timeout)
    emb = data.get("embeddings")
    if not isinstance(emb, list) or len(emb) != len(texts):
        raise RuntimeError(f"{w.name}: bad embed response")
    arr = np.asarray(emb, dtype=np.float32)
    norms = np.clip(np.linalg.norm(arr, axis=1, keepdims=True), 1e-9, None)
    return (arr / norms).astype(np.float32)


def ollama_probe(w: Worker, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(w.url.rstrip("/") + "/api/version",  # noqa: S310
                                    timeout=timeout) as resp:
            return bool(resp.status == 200)
    except Exception:  # noqa: BLE001
        return False


def nvidia_busy(threshold_pct: int = 20) -> Callable[[Worker], bool]:
    """A ``gpu_busy`` check for ``night`` workers: the NVIDIA GPU is busy when
    its utilisation is at/above ``threshold_pct`` (a game, another night job)."""
    def busy(_w: Worker) -> bool:
        exe = shutil.which("nvidia-smi")
        if not exe:
            return True  # can't tell → don't touch it
        try:
            out = subprocess.run(  # noqa: S603
                [exe, "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10, check=False).stdout
            return max(int(x) for x in out.split()) >= threshold_pct
        except (OSError, ValueError, subprocess.SubprocessError):
            return True
    return busy


class PoolEmbedder:
    """Embed through the pool: one query on the best worker, bulk across all."""

    def __init__(self, pool: ComputePool[Any, Any], *, batch: int = 32,
                 embed_fn: Callable[[Worker, Sequence[str]], Vecs] = ollama_embed) -> None:
        self.pool = pool
        self.batch = batch
        self._embed = embed_fn

    @classmethod
    def from_mesh(cls, mesh: Any = None, *, category: str = "embed",
                  night: tuple[int, int] = (23, 7)) -> PoolEmbedder:
        if mesh is None:
            from mesh_registry import Mesh  # noqa: PLC0415

            mesh = Mesh.load()
        pool: ComputePool[Any, Any] = ComputePool(
            workers_from_mesh(mesh, category), probe=ollama_probe,
            gpu_busy=nvidia_busy(), night=night)
        return cls(pool)

    @property
    def available(self) -> bool:
        return self.pool.pick() is not None

    def embed_query(self, text: str) -> Vecs:
        """One question, on the latency path: an ``always`` worker (the local
        780M, model kept resident) first; rachel / the 3090 only if it fails."""
        out: Vecs = self.pool.call(lambda w, t: self._embed_query(w, t), [text],
                                   prefer=lambda w: w.when == ALWAYS)
        return np.asarray(out[0], dtype=np.float32)

    def _embed_query(self, w: Worker, texts: Sequence[str]) -> Vecs:
        if self._embed is ollama_embed:
            return ollama_embed(w, texts, timeout=QUERY_TIMEOUT_S, keep_alive=QUERY_KEEP_ALIVE)
        return self._embed(w, texts)

    def embed_many(self, texts: Sequence[str], *,
                   stop: Callable[[], bool] = lambda: False) -> list[Vecs | None]:
        """Per-batch results (``None`` = that batch could not be embedded)."""
        batches = [list(texts[i:i + self.batch]) for i in range(0, len(texts), self.batch)]
        return self.pool.map_batches(lambda w, b: self._embed(w, b), batches, stop=stop)


__all__ = ["PoolEmbedder", "nvidia_busy", "ollama_embed", "ollama_probe"]
