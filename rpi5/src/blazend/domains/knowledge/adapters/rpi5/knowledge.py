"""Knowledge facade — index, search and prompt context over paul's resources.

One object used by every caller: the ``blazen-rag`` CLI and timers (indexing),
the brain (Jessica's open questions), and the gateway (``jessica-chat`` for
jessica-ts and ``/v1/rag/search`` for other projects).

Privacy (owner decision 2026-12-22): passages of a ``private`` source (Jessica's
memory, home/NAS documents, what was heard) go to local models only. The
context therefore comes in two variants — ``local`` (everything) and ``cloud``
(shareable passages only) — and when the best passage is private the turn is
marked ``local_only`` so the caller skips the cloud backends altogether.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from blazend.domains.knowledge.adapters.rpi5.store import Hit, Store
from blazend.domains.knowledge.core.chunker import chunk_text, read_document
from blazend.domains.knowledge.core.sources import Source, iter_files, load_sources

log = logging.getLogger("blazend.knowledge")

# Unembedded chunks may still answer when they are among the best BM25 hits.
LEXICAL_ONLY_TOP = 3
# Share of a question's RAG budget that may go to embedding the question.
QUERY_EMBED_SHARE = 0.6

SEARCH_DEFAULTS: dict[str, float] = {
    "top_k": 6, "max_chars": 2400, "min_cos": 0.45, "w_vec": 1.0, "w_fts": 1.0,
    "k_rrf": 60, "budget_ms": 400, "pool_n": 50,
}
# The nightly tuning loop may move these within fixed bounds only.
TUNING_BOUNDS: dict[str, tuple[float, float]] = {
    "min_cos": (0.30, 0.65), "w_vec": (0.3, 2.0), "w_fts": (0.0, 2.0), "top_k": (3, 10),
}


def default_root() -> Path:
    d = os.environ.get("BLAZEN_DATA_DIR")
    base = Path(d).parent if d else Path("/var/lib/blazen")
    return base / "rag"


@dataclass
class KnowledgeContext:
    local: str = ""                     # prompt block for local/LAN models
    cloud: str = ""                     # prompt block for cloud models (no private)
    local_only: bool = False            # best evidence is private → skip the cloud
    hits: list[Hit] = field(default_factory=list)

    @property
    def sources(self) -> list[str]:
        return [f"{h.path}:{h.start}-{h.end}" for h in self.hits]


@dataclass
class IndexStats:
    source: str
    files_seen: int = 0
    files_indexed: int = 0
    files_removed: int = 0
    files_skipped: int = 0
    chunks: int = 0
    embedded: int = 0
    pending: int = 0
    seconds: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


class Knowledge:
    def __init__(self, cfg: Any = None, *, store: Store | None = None,
                 embedder: Any = None, root: Path | None = None) -> None:
        if cfg is None:
            from blazend.config import load  # noqa: PLC0415

            cfg = load("rag")
        self.cfg = cfg
        get = cfg.get if hasattr(cfg, "get") else (lambda _k, d=None: d)
        self.enabled = bool(get("enabled", False))
        conf_root = str(get("store", "") or "")
        self.root = root or (Path(os.path.expanduser(conf_root)) if conf_root else default_root())
        self.sources: list[Source] = load_sources(cfg)
        idx = get("index", {}) or {}
        self.chunk_chars = int(idx.get("chunk_chars", 2400))
        self.max_chunks_per_run = int(idx.get("max_chunks_per_run", 200_000))
        self._search_cfg = {**SEARCH_DEFAULTS, **(get("search", {}) or {})}
        emb = get("embed", {}) or {}
        self._embed_cfg = emb
        self._store = store
        self._embedder = embedder
        # 4: a slow query embedding left running must not starve the next search.
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=4,
                                                           thread_name_prefix="rag")

    # -- lazy parts ------------------------------------------------------------------
    @property
    def store(self) -> Store:
        if self._store is None:
            self._store = Store(self.root)
        return self._store

    @property
    def embedder(self) -> Any:
        if self._embedder is None:
            from blazend.domains.knowledge.adapters.rpi5.embed import PoolEmbedder  # noqa: PLC0415

            night = str(self._embed_cfg.get("night", "23-07")).split("-")
            self._embedder = PoolEmbedder.from_mesh(
                category=str(self._embed_cfg.get("category", "embed")),
                night=(int(night[0]), int(night[1])))
            self._embedder.batch = int(self._embed_cfg.get("batch", 32))
        return self._embedder

    def search_params(self) -> dict[str, float]:
        """Config search params, overlaid by the nightly-tuned values."""
        params = dict(self._search_cfg)
        try:
            tuned = json.loads((self.root / "tuning.json").read_text(encoding="utf-8"))
            for k, (lo, hi) in TUNING_BOUNDS.items():
                if k in tuned:
                    params[k] = min(hi, max(lo, float(tuned[k])))
        except (OSError, ValueError, TypeError):
            pass
        return params

    def source(self, name: str) -> Source | None:
        return next((s for s in self.sources if s.name == name), None)

    # -- indexing ----------------------------------------------------------------------
    def index(self, src: Source, *, stop: Callable[[], bool] = lambda: False,
              embed: bool = True, collect: Callable[[Source], None] | None = None) -> IndexStats:
        t0 = time.monotonic()
        st = IndexStats(src.name)
        if collect is not None and src.collect:
            collect(src)
        known = self.store.file_state(src.name)
        seen: set[str] = set()
        budget = self.max_chunks_per_run
        for root, path in iter_files(src):
            if stop() or budget <= 0:
                break
            key = str(path)
            seen.add(key)
            st.files_seen += 1
            try:
                s = path.stat()
            except OSError:
                continue
            if known.get(key) == (s.st_mtime, s.st_size):
                continue
            text = read_document(path)
            if not text or not text.strip():
                st.files_skipped += 1
                self.store.replace_file(src.name, key, s.st_mtime, s.st_size, [])
                continue
            label = f"{root.name}/{path.relative_to(root).as_posix()}"
            chunks = chunk_text(text, path=key, source=src.name, private=src.private,
                                max_chars=self.chunk_chars, label=label)
            self.store.replace_file(src.name, key, s.st_mtime, s.st_size, chunks)
            st.files_indexed += 1
            st.chunks += len(chunks)
            budget -= len(chunks)
        if not stop() and budget > 0:
            # Files gone from disk (or now excluded / aged out) leave the index.
            gone = [p for p in known if p not in seen]
            st.files_removed = self.store.remove_files(gone)
        if embed:
            st.embedded, st.pending = self.embed_pending(src.name, stop=stop)
        self.store.export_vectors(src.name)
        st.seconds = round(time.monotonic() - t0, 1)
        return st

    def embed_pending(self, source: str, *, stop: Callable[[], bool] = lambda: False,
                      chunk: int = 2048) -> tuple[int, int]:
        """Embed chunks without a vector, through the compute pool."""
        done = 0
        emb = self.embedder
        if not emb.available:
            log.warning("no embedding worker allowed now — %s stays lexical-only", source)
            return 0, self.store.count_missing(source)
        failed: set[int] = set()
        while not stop():
            rows = [r for r in self.store.missing_vectors(source, chunk + len(failed))
                    if r[0] not in failed][:chunk]
            if not rows:
                break
            ids = [i for i, _ in rows]
            texts = [t for _, t in rows]
            results = emb.embed_many(texts, stop=stop)
            b = emb.batch
            for k, vecs in enumerate(results):
                part = ids[k * b:(k + 1) * b]
                if vecs is None:
                    failed.update(part)
                    continue
                self.store.set_vectors(part, vecs)
                done += len(part)
            if all(v is None for v in results):
                break
        return done, self.store.count_missing(source)

    # -- search -------------------------------------------------------------------------
    def search(self, query: str, *, top_k: int | None = None,
               sources: Sequence[str] | None = None, include_private: bool = True,
               embed_query: bool = True, qvec: Any = None) -> list[Hit]:
        p = self.search_params()
        if qvec is None and embed_query:
            try:
                qvec = self.embedder.embed_query(query)
            except Exception as exc:  # noqa: BLE001 — lexical-only still works
                log.warning("query embedding failed (%s) — lexical search only", exc)
        hits = self.store.search(
            query, qvec, top_k=int(top_k or p["top_k"]), sources=sources,
            include_private=include_private, w_vec=p["w_vec"], w_fts=p["w_fts"],
            k_rrf=int(p["k_rrf"]), pool_n=int(p["pool_n"]))
        if qvec is not None:
            floor = p["min_cos"]
            # A chunk not embedded yet (a big source fills in over nights) has
            # no cosine: keep it only as one of the strongest lexical matches.
            hits = [h for h in hits
                    if (h.cos is not None and h.cos >= floor)
                    or (h.cos is None and h.lex_rank is not None
                        and h.lex_rank < LEXICAL_ONLY_TOP)]
        return hits

    def context_for(self, question: str, *, header: str = "",
                    budget_ms: float | None = None, include_private: bool = True,
                    top_k: int | None = None,
                    max_chars: int | None = None) -> KnowledgeContext:
        """Prompt context for one open question, within a time budget.
        ``include_private=False`` (a caller who may not see the owner's private
        sources at all, e.g. a tokenless tailnet client) drops them before ranking."""
        if not self.enabled or not question.strip():
            return KnowledgeContext()
        p = self.search_params()
        ms = float(budget_ms if budget_ms is not None else p["budget_ms"])
        deadline = time.monotonic() + ms / 1000.0
        # The query vector gets most of the budget. When the embedding workers
        # are busy (a bulk index queues 32-chunk batches ahead of it), answer
        # from the strongest keyword matches instead of from nothing.
        qvec = None
        qfut = self._pool.submit(self.embedder.embed_query, question)
        try:
            qvec = qfut.result(timeout=ms * QUERY_EMBED_SHARE / 1000.0)
        except concurrent.futures.TimeoutError:
            log.info("knowledge: query embedding slow — keyword matches only")
        except Exception as exc:  # noqa: BLE001
            log.warning("query embedding failed (%s) — keyword matches only", exc)
        fut = self._pool.submit(self.search, question, top_k=top_k,
                                include_private=include_private, qvec=qvec,
                                embed_query=False)
        try:
            hits = fut.result(timeout=max(0.05, deadline - time.monotonic()))
            if qvec is None:
                hits = hits[:LEXICAL_ONLY_TOP]
        except concurrent.futures.TimeoutError:
            log.info("knowledge: over %.0f ms — answering without it", ms)
            return KnowledgeContext()
        except Exception as exc:  # noqa: BLE001
            log.warning("knowledge search failed: %s", exc)
            return KnowledgeContext()
        if not hits:
            return KnowledgeContext()
        max_chars = int(max_chars or p["max_chars"])
        ctx = KnowledgeContext(hits=hits, local_only=hits[0].private)
        ctx.local = render(hits, header, max_chars)
        ctx.cloud = render([h for h in hits if not h.private], header, max_chars)
        return ctx

    def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {"root": str(self.root), "enabled": self.enabled,
                               "sources": self.store.stats()}
        try:
            out["workers"] = self.embedder.pool.status()
        except Exception as exc:  # noqa: BLE001
            out["workers"] = f"unavailable: {exc}"
        return out


def render(hits: Sequence[Hit], header: str, max_chars: int) -> str:
    """Hits → one prompt block, each passage tagged with its source."""
    if not hits:
        return ""
    parts: list[str] = []
    left = max_chars
    for k, h in enumerate(hits, 1):
        body = h.text.strip()
        piece = f"\n[{k}] {h.title} ({Path(h.path).name}:{h.start}-{h.end})\n{body}"
        if len(piece) > left:
            if left < 300:
                break
            piece = piece[:left].rstrip() + "…"
        parts.append(piece)
        left -= len(piece)
    return f"\n\n{header}" + "".join(parts) if parts else ""


def today_stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d")


__all__ = ["IndexStats", "Knowledge", "KnowledgeContext", "SEARCH_DEFAULTS",
           "TUNING_BOUNDS", "render"]
