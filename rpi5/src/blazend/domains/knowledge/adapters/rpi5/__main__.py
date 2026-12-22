"""``blazen-rag`` — paul's knowledge base: plan / index / search / status / collect.

    python -m blazend.domains.knowledge.adapters.rpi5 plan
    python -m blazend.domains.knowledge.adapters.rpi5 index [--source S] [--refresh hourly]
    python -m blazend.domains.knowledge.adapters.rpi5 search "jak działa bramka" [--no-private]
    python -m blazend.domains.knowledge.adapters.rpi5 status
    python -m blazend.domains.knowledge.adapters.rpi5 collect   # system-state snapshot only

Exit 0 on success; ``index`` writes ``<rag>/last-index.json`` for the reports.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import time
from pathlib import Path
from typing import Any

from blazend.domains.knowledge.adapters.rpi5.knowledge import Knowledge
from blazend.domains.knowledge.core.chunker import kind_of
from blazend.domains.knowledge.core.sources import Source, iter_files

log = logging.getLogger("blazend.knowledge.cli")


def _collector(k: Knowledge) -> Any:
    def collect(src: Source) -> None:
        if src.collect != "system" or not src.roots:
            return
        from blazend.domains.knowledge.adapters.rpi5.system_state import (
            collect as run,  # noqa: PLC0415
        )

        reports = [Path(p) for p in (src.attrs.get("report_dirs") or [])]
        run(src.roots[0], report_dirs=[Path(str(p)).expanduser() for p in reports])
    return collect


def cmd_plan(k: Knowledge) -> int:
    total_chunks = 0
    for src in k.sources:
        if not src.enabled:
            print(f"{src.name:10s} disabled")
            continue
        files = size = 0
        kinds: dict[str, int] = {}
        t0 = time.monotonic()
        for _root, path in iter_files(src):
            files += 1
            try:
                size += path.stat().st_size
            except OSError:
                pass
            kd = kind_of(path)
            kinds[kd] = kinds.get(kd, 0) + 1
        est = int(size / max(1, k.chunk_chars * 0.8))
        total_chunks += est
        roots = ", ".join(str(r) + ("" if r.is_dir() else " (missing)") for r in src.roots)
        print(f"{src.name:10s} {'private' if src.private else 'shared ':7s} {files:7d} files "
              f"{size / 1e6:9.1f} MB ~{est:7d} chunks  {kinds}  [{time.monotonic() - t0:.0f}s] "
              f"{roots}")
    # bge-m3 measured on paul: 3090 ~300 chunks/s, 780M ~25/s (order of magnitude)
    print(f"total ~{total_chunks} chunks: 3090 ≈ {total_chunks / 300 / 60:.0f} min, "
          f"780M alone ≈ {total_chunks / 25 / 3600:.1f} h")
    return 0


def _past(until: str) -> bool:
    """True once the wall clock reaches ``until`` (HH:MM) — a night run that
    started at 03:00 with --until 07:00 stops at 07:00, not at the next 07:00."""
    if not until:
        return False
    h, m = (int(x) for x in until.split(":"))
    now = time.localtime()
    return (now.tm_hour, now.tm_min) >= (h, m) and now.tm_hour < 12 + h % 12


def cmd_index(k: Knowledge, names: list[str], refresh: str, no_embed: bool,
              until: str = "") -> int:
    stopping = {"v": False}

    def _stop(*_a: Any) -> None:
        stopping["v"] = True
    signal.signal(signal.SIGTERM, _stop)

    def stop() -> bool:
        return stopping["v"] or _past(until)
    picked = [s for s in k.sources if s.enabled and (not names or s.name in names)
              and (not refresh or s.refresh == refresh or (refresh == "nightly"))]
    results = []
    for src in picked:
        if stop():
            break
        log.info("indexing %s …", src.name)
        st = k.index(src, stop=stop, embed=not no_embed,
                     collect=_collector(k))
        log.info("%s: %s", src.name, st.as_dict())
        results.append(st.as_dict())
    k.store.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('last_index', ?)",
                       (time.strftime("%Y-%m-%dT%H:%M:%S"),))
    k.store.db.commit()
    (k.root / "last-index.json").write_text(json.dumps(
        {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "refresh": refresh or "all",
         "sources": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def cmd_search(k: Knowledge, query: str, top_k: int, no_private: bool, as_json: bool,
               sources: list[str]) -> int:
    hits = k.search(query, top_k=top_k, include_private=not no_private,
                    sources=sources or None)
    if as_json:
        print(json.dumps([h.as_dict() for h in hits], ensure_ascii=False, indent=1))
        return 0
    for h in hits:
        cos = f"{h.cos:.3f}" if h.cos is not None else "  –  "
        flag = "P" if h.private else " "
        print(f"{flag} {cos} {h.title}  ({h.path}:{h.start}-{h.end})")
        print("    " + h.text[:240].replace("\n", " ⏎ "))
    if not hits:
        print("(nothing above the floor)")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="blazen-rag")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan", help="count files/chunks per source (dry run)")
    pi = sub.add_parser("index", help="index sources (incremental)")
    pi.add_argument("--source", action="append", default=[])
    pi.add_argument("--refresh", choices=["hourly", "nightly"], default="")
    pi.add_argument("--no-embed", action="store_true", help="text + FTS only")
    pi.add_argument("--until", default="", metavar="HH:MM",
                    help="stop cleanly at this time (the night window end)")
    ps = sub.add_parser("search")
    ps.add_argument("query")
    ps.add_argument("-k", "--top-k", type=int, default=6)
    ps.add_argument("--no-private", action="store_true")
    ps.add_argument("--source", action="append", default=[])
    ps.add_argument("--json", action="store_true")
    sub.add_parser("status")
    sub.add_parser("collect", help="write the system-state snapshot only")
    a = ap.parse_args(argv)
    k = Knowledge()
    if a.cmd == "plan":
        return cmd_plan(k)
    if a.cmd == "index":
        return cmd_index(k, a.source, a.refresh, a.no_embed, a.until)
    if a.cmd == "search":
        return cmd_search(k, a.query, a.top_k, a.no_private, a.json, a.source)
    if a.cmd == "status":
        print(json.dumps(k.status(), ensure_ascii=False, indent=1))
        return 0
    if a.cmd == "collect":
        for src in k.sources:
            _collector(k)(src)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
