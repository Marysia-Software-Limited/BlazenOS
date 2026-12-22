"""One compute pool over every node's GPUs/CPUs (2026-12-22).

Workers come from the mesh registry (any category — ``embed`` for the RAG,
``llm`` for local review models); each carries a ``when`` policy:

* ``always``    — usable any time (paul's 780M iGPU);
* ``night``     — only inside the night window AND when the GPU isn't busy with
  something else (the RTX 3090 is the owner's by day);
* ``reachable`` — whenever a short health probe answers (rachel, a laptop that
  sleeps; future nodes).

:meth:`ComputePool.pick` returns the best worker allowed right now;
:meth:`ComputePool.map_batches` spreads bulk work over *all* allowed workers
(work-stealing threads; a failed batch goes back on the queue for another
worker, a worker that fails repeatedly is dropped for the run). Adding a
machine to the pool is one mesh entry — no code change.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Generic, TypeVar

log = logging.getLogger("blazend.knowledge.pool")

B = TypeVar("B")
R = TypeVar("R")

ALWAYS = "always"
NIGHT = "night"
REACHABLE = "reachable"


@dataclass(frozen=True)
class Worker:
    name: str
    node: str
    url: str
    model: str
    when: str = REACHABLE
    priority: int = 50              # higher first
    weight: int = 1                 # parallel batches this worker takes
    attrs: dict[str, Any] = field(default_factory=dict)


def workers_from_mesh(mesh: Any, category: str) -> list[Worker]:
    """Mesh resources of ``category`` (with a URL) → workers."""
    out: list[Worker] = []
    for res in mesh.resources(category):
        if not getattr(res, "url", None):
            continue
        a = dict(getattr(res, "attrs", {}) or {})
        out.append(Worker(
            name=res.name, node=res.node, url=str(res.url),
            model=str(a.get("model", "")), when=str(a.get("when", REACHABLE)),
            priority=int(a.get("priority", 50)), weight=max(1, int(a.get("parallel", 1))),
            attrs=a,
        ))
    return out


def in_window(now: datetime, window: tuple[int, int]) -> bool:
    start, end = window
    h = now.hour
    return (start <= h < end) if start < end else (h >= start or h < end)


class ComputePool(Generic[B, R]):
    def __init__(
        self,
        workers: Sequence[Worker],
        *,
        probe: Callable[[Worker], bool],
        gpu_busy: Callable[[Worker], bool] | None = None,
        clock: Callable[[], datetime] = datetime.now,
        night: tuple[int, int] = (23, 7),
        probe_ttl_s: float = 60.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.workers = sorted(workers, key=lambda w: -w.priority)
        self._probe = probe
        self._gpu_busy = gpu_busy or (lambda _w: False)
        self._clock = clock
        self._night = night
        self._ttl = probe_ttl_s
        self._mono = monotonic
        self._cache: dict[str, tuple[float, bool]] = {}
        self._lock = threading.Lock()

    # -- policy ------------------------------------------------------------------
    def _reachable(self, w: Worker) -> bool:
        now = self._mono()
        with self._lock:
            at, ok = self._cache.get(w.name, (-1e18, False))
            if now - at < self._ttl:
                return ok
        try:
            ok = bool(self._probe(w))
        except Exception:  # noqa: BLE001 — a probe error = down
            ok = False
        with self._lock:
            self._cache[w.name] = (now, ok)
        return ok

    def mark_down(self, w: Worker) -> None:
        with self._lock:
            self._cache[w.name] = (self._mono(), False)

    def allowed(self, w: Worker) -> bool:
        if w.when == NIGHT:
            if not in_window(self._clock(), self._night):
                return False
            if self._gpu_busy(w):
                return False
        return self._reachable(w)

    def available(self) -> list[Worker]:
        return [w for w in self.workers if self.allowed(w)]

    def pick(self) -> Worker | None:
        return next((w for w in self.workers if self.allowed(w)), None)

    def status(self) -> list[dict[str, Any]]:
        return [{"name": w.name, "node": w.node, "when": w.when, "allowed": self.allowed(w)}
                for w in self.workers]

    # -- work ----------------------------------------------------------------------
    def call(self, fn: Callable[[Worker, B], R], item: B, *,
             prefer: Callable[[Worker], bool] | None = None) -> R:
        """Run one item on the best allowed worker, falling to the next on error.
        ``prefer`` moves matching workers to the front (a latency-bound query
        wants the always-on local GPU, not a node that may need a cold load).
        Workers are checked lazily, so a query answered by the first one never
        pays for probing the rest (``nvidia-smi``, a sleeping Mac)."""
        last: Exception | None = None
        order = (sorted(self.workers, key=lambda w: not prefer(w)) if prefer
                 else list(self.workers))
        for w in order:
            if not self.allowed(w):
                continue
            try:
                return fn(w, item)
            except Exception as exc:  # noqa: BLE001
                log.warning("pool: %s failed (%s) — next worker", w.name, exc)
                self.mark_down(w)
                last = exc
        raise RuntimeError(f"no compute worker could run the job: {last}")

    def map_batches(self, fn: Callable[[Worker, B], R], batches: Sequence[B], *,
                    max_failures: int = 3,
                    stop: Callable[[], bool] = lambda: False) -> list[R | None]:
        """Run every batch on whichever allowed worker is free; results in order.
        A batch nobody could run comes back as ``None``."""
        workers = self.available()
        results: list[R | None] = [None] * len(batches)
        if not workers or not batches:
            return results
        todo: queue.Queue[tuple[int, int]] = queue.Queue()
        for i in range(len(batches)):
            todo.put((i, 0))
        failures: dict[str, int] = {}
        lock = threading.Lock()

        def run(w: Worker) -> None:
            while not stop():
                try:
                    i, tries = todo.get_nowait()
                except queue.Empty:
                    return
                try:
                    results[i] = fn(w, batches[i])
                except Exception as exc:  # noqa: BLE001
                    with lock:
                        failures[w.name] = failures.get(w.name, 0) + 1
                        dead = failures[w.name] >= max_failures
                    log.warning("pool: batch %d on %s failed (%s)", i, w.name, exc)
                    if tries + 1 < max_failures * len(workers):
                        todo.put((i, tries + 1))
                    if dead:
                        log.warning("pool: dropping %s for this run", w.name)
                        return

        threads = [threading.Thread(target=run, args=(w,), daemon=True)
                   for w in workers for _ in range(w.weight)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results


__all__ = ["ALWAYS", "NIGHT", "REACHABLE", "ComputePool", "Worker", "in_window",
           "workers_from_mesh"]
