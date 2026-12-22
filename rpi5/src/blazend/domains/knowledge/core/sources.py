"""What the RAG indexes — ``rag.yaml`` ``sources`` (2026-12-22).

Each source is a set of roots walked for indexable files, with its own privacy
flag: a ``private`` source (Jessica's memory, home/NAS documents, what was
heard) is answered from by local models only — its passages never reach a
cloud backend. Excludes are name patterns (any path component) or ``/``-patterns
(relative path); the hard secret excludes of :mod:`.secrets` apply on top and
cannot be switched off.
"""

from __future__ import annotations

import fnmatch
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from blazend.domains.knowledge.core.chunker import kind_of
from blazend.domains.knowledge.core.secrets import is_forbidden, root_forbidden

DEFAULT_EXCLUDES = (
    ".git", ".hg", ".svn", "target", "node_modules", ".venv*", "venv*", "__pycache__",
    "site-packages", "dist-packages", "*.dist-info", "*.egg-info",
    ".pio", ".pio-core", "third_party", "third-party", "CMakeFiles", "cmake-build-*",
    "_deps",
    ".mypy_cache", ".ruff_cache", ".pytest_cache", ".tox", "dist", "build", ".gradle",
    ".idea", ".next", ".dart_tool", "Pods", "DerivedData", "models", "vm-images",
    "*.min.js", "*.map", "*.lock", "package-lock.json", "pnpm-lock.yaml", "Cargo.lock",
)


@dataclass(frozen=True)
class Source:
    name: str
    roots: tuple[Path, ...]
    private: bool = False
    refresh: str = "nightly"                 # hourly | nightly
    include: tuple[str, ...] = ()            # name globs; empty = every indexable kind
    exclude: tuple[str, ...] = DEFAULT_EXCLUDES
    max_bytes: int = 512 * 1024
    max_age_days: int = 0                    # 0 = keep forever (heard: 30)
    collect: str = ""                        # "system" → run the state collector first
    enabled: bool = True
    attrs: dict[str, Any] = field(default_factory=dict)


def _tuple(v: Any) -> tuple[str, ...]:
    if not v:
        return ()
    return tuple(str(x) for x in (v if isinstance(v, list) else [v]))


def load_sources(cfg: Any) -> list[Source]:
    """``rag.yaml`` → sources (``~`` and ``$VARS`` expanded; forbidden roots dropped)."""
    raw = (cfg.get("sources", {}) if hasattr(cfg, "get") else {}) or {}
    out: list[Source] = []
    for name, d in raw.items():
        if not isinstance(d, dict):
            continue
        roots = tuple(Path(os.path.expandvars(os.path.expanduser(str(p))))
                      for p in _tuple(d.get("paths")))
        roots = tuple(r for r in roots if not root_forbidden(r))
        out.append(Source(
            name=str(name), roots=roots,
            private=bool(d.get("private", False)),
            refresh=str(d.get("refresh", "nightly")),
            include=_tuple(d.get("include")),
            exclude=DEFAULT_EXCLUDES + _tuple(d.get("exclude")),
            max_bytes=int(d.get("max_kb", 512)) * 1024,
            max_age_days=int(d.get("max_age_days", 0)),
            collect=str(d.get("collect", "") or ""),
            enabled=bool(d.get("enabled", True)),
            attrs=dict(d),
        ))
    return out


# A directory holding one of these is an environment or a build cache whatever it is
# called (`.venv-xtts`, `env311`, a custom cargo target): third-party code, not ours.
TOOL_DIR_MARKERS = ("pyvenv.cfg", "CACHEDIR.TAG")


def _tool_dir(d: Path) -> bool:
    return any((d / m).is_file() for m in TOOL_DIR_MARKERS)


def _excluded(rel_parts: tuple[str, ...], rel: str, patterns: tuple[str, ...]) -> bool:
    for pat in patterns:
        if "/" in pat:
            if fnmatch.fnmatch(rel, pat):
                return True
        elif any(fnmatch.fnmatch(part, pat) for part in rel_parts):
            return True
    return False


def iter_files(src: Source, *, now: float | None = None) -> Iterator[tuple[Path, Path]]:
    """Yield ``(root, file)`` for every indexable file of ``src``."""
    cutoff = ((now or time.time()) - src.max_age_days * 86400) if src.max_age_days else 0.0
    for root in src.roots:
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            d = Path(dirpath)
            rel_dir = d.relative_to(root)
            keep = []
            for dn in dirnames:
                rel = rel_dir / dn
                if is_forbidden(rel / "x") or _excluded(rel.parts, rel.as_posix(), src.exclude):
                    continue
                if _tool_dir(d / dn):
                    continue
                keep.append(dn)
            dirnames[:] = sorted(keep)
            for fn in sorted(filenames):
                rel = rel_dir / fn
                if is_forbidden(rel) or _excluded(rel.parts, rel.as_posix(), src.exclude):
                    continue
                if src.include and not any(fnmatch.fnmatch(fn.lower(), p.lower())
                                           for p in src.include):
                    continue
                path = d / fn
                if not kind_of(path):
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                if not path.is_file() or path.is_symlink():
                    continue
                limit = src.max_bytes * (8 if kind_of(path) != "text" else 1)
                if st.st_size == 0 or st.st_size > limit:
                    continue
                if cutoff and st.st_mtime < cutoff:
                    continue
                yield root, path


__all__ = ["DEFAULT_EXCLUDES", "Source", "iter_files", "load_sources"]
