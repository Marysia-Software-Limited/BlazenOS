"""Nightly self-improvement entry point (``blazend-self-improve.service``).

  python -m blazend.domains.ai_orchestrator.adapters.rpi5.learning [--dry-run]
      [--force] [--no-gpu] [--rollback YYYY-MM-DD]

Guards: ``learning.yaml nightly.enabled`` (else exit 0), the time window
(``nightly.window``, default 02:00-07:00; ``--force`` ignores both) and the
GPU guard — when something else holds more than ``nightly.gpu_guard_mib`` of
VRAM (a game), the GPU steps (transcription) are skipped and the rest runs.
"""

from __future__ import annotations

import argparse
import fcntl
import logging
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
    Deps,
    NightlyCfg,
    WhisperHttp,
    foreign_gpu_mib,
    rebuild_index,
    rollback,
    run,
    write_report,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.wake_retrain import WakeCfg

log = logging.getLogger("blazend.self_improve")


def _state_root() -> Path:
    d = os.environ.get("BLAZEN_DATA_DIR")
    return Path(d).parent if d else Path("/var/lib/blazen")


def _start_whisper(cfg: NightlyCfg) -> tuple[WhisperHttp | None, subprocess.Popen[bytes] | None]:
    if not cfg.whisper_url:
        return None, None
    client = WhisperHttp(cfg.whisper_url)
    if client.healthy():
        return client, None
    if not cfg.whisper_cmd:
        return None, None
    port = urlparse(cfg.whisper_url).port or 8091
    env = {**os.environ, "BLAZEN_WHISPER_PORT": str(port)}
    proc = subprocess.Popen(list(cfg.whisper_cmd), env=env,  # noqa: S603 — operator config
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(300):  # model load on a cold GPU takes ~20-60 s
        if proc.poll() is not None:
            return None, None
        if client.healthy():
            return client, proc
        time.sleep(1)
    proc.terminate()
    return None, None


def _deps(state: Path, whisper: WhisperHttp | None) -> Deps:
    from blazend.config import load
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
        CommandIndex,
        IntentMatcher,
    )

    seed = dict(load("command-examples").data or {})
    intents = list(load("intents/system").get("intents", []) or [])
    matcher = IntentMatcher(intents)
    embedder: Any = None
    index: CommandIndex | None = None
    try:
        from blazend.domains.context.adapters.rpi5.embeddings import Embedder

        embedder = Embedder()
        index = CommandIndex.load(state / "command-index", embedder)
    except Exception as exc:  # noqa: BLE001
        log.warning("embedder/index unavailable: %s", exc)
    examples: dict[str, list[str]] = {}
    if index is not None:
        for i, t in zip(index.intents, index.texts, strict=True):
            examples.setdefault(i, []).append(t)

    def candidates(text: str) -> list[tuple[str, list[str]]]:
        if index is None:
            return []
        return [(h.intent, examples.get(h.intent, [h.example])) for h in index.search(text, 5)]

    chat = None
    try:
        from blazend.domains.ai_orchestrator.core.model_router import Task
        from blazend.domains.ai_orchestrator.core.registry import build_model_router

        router = build_model_router()
        first = router.first(Task.COMMAND) if router is not None else None
        if first is not None:
            name, llm = first
            log.info("review LLM: %s", name)
            chat = lambda user, system: llm.chat(user, system=system)  # noqa: E731
    except Exception as exc:  # noqa: BLE001
        log.warning("no LLM for the review: %s", exc)

    voice: Any = None
    try:
        from blazend.domains.voice_input.adapters.rpi5.asr.speaker import SpeakerId

        sid = SpeakerId()
        voice = sid if sid.available else None
    except Exception as exc:  # noqa: BLE001
        log.warning("speaker-ID unavailable: %s", exc)
    return Deps(seed=seed, matcher=matcher, embedder=embedder, candidates=candidates,
                chat=chat, whisper=whisper, voice=voice)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="blazend-self-improve")
    ap.add_argument("--dry-run", action="store_true",
                    help="report only: learn nothing (transcripts are still cached)")
    ap.add_argument("--no-gpu", action="store_true",
                    help="skip the GPU steps (daytime test: the 3090 is for nights)")
    ap.add_argument("--force", action="store_true", help="ignore enabled + time window")
    ap.add_argument("--rollback", metavar="DAY", help="undo the run of DAY (YYYY-MM-DD)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    from blazend.config import load

    cfg = NightlyCfg.from_config(load("learning").get("nightly", {}))
    state = _state_root()
    learn = state / "learning"
    learn.mkdir(parents=True, exist_ok=True)

    if args.rollback:
        files = [learn / "command-examples.jsonl", learn / "lexicon-boost.yaml"]
        restored = rollback(learn, args.rollback, files)
        deps = _deps(state, None)
        if deps.embedder is not None:
            rebuild_index(state / "command-index", deps.seed, files[0], deps.embedder)
        print(f"rolled back {args.rollback}: {', '.join(restored) or 'nothing'}")
        return 0

    now = datetime.now().astimezone()
    if not args.force:
        if not cfg.enabled:
            log.info("nightly learning disabled (learning.yaml nightly.enabled)")
            return 0
        if not cfg.in_window(now):
            log.info("outside the %02d:00-%02d:00 window", cfg.window_start_h, cfg.window_end_h)
            return 0

    lock = (learn / "self-improve.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.info("another run is in progress")
        return 0

    foreign = 0 if args.no_gpu else foreign_gpu_mib()
    whisper, proc = None, None
    if args.no_gpu:
        gpu_note = "pominięte (--no-gpu)"
    elif foreign > cfg.gpu_guard_mib:
        gpu_note = f"zajęte ({foreign} MiB innych procesów) — transkrypcja pominięta"
    else:
        whisper, proc = _start_whisper(cfg)
        gpu_note = ("whisper: " + cfg.whisper_url) if whisper else "whisper niedostępny"
    try:
        # The 3090 is the owner's again at the window end: stop, the rest
        # waits for the next night (a --force run has no window).
        def stop() -> bool:
            return not args.force and not cfg.in_window(datetime.now())

        def enough_time() -> bool:  # a retrain needs ~1 h of the window
            t = datetime.now()
            return args.force or (cfg.in_window(t) and t.hour < cfg.window_end_h - 1)

        deps = _deps(state, whisper)
        deps.wake = WakeCfg.from_config(load("learning").get("nightly.wake", {}))
        rep = run(state, cfg, deps, now, dry_run=args.dry_run, gpu_note=gpu_note,
                  stop=stop, gpu_ok=whisper is not None, enough_time=enough_time)
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
    if args.dry_run:
        print(rep.to_markdown())
    else:
        path = write_report(learn, rep)
        log.info("report: %s — %s", path, rep.summary_pl())
    return 0


if __name__ == "__main__":
    sys.exit(main())
