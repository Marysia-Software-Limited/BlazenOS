"""Nightly self-improvement entry point (``blazend-self-improve.service``).

  python -m blazend.domains.ai_orchestrator.adapters.rpi5.learning [--dry-run]
      [--force] [--no-gpu] [--rollback YYYY-MM-DD]
      [--scorecard [--day YYYY-MM-DD]] [--compare DAY1 DAY2]
      [--wake-candidates] [--confirm-wake CLIP[@SECONDS] …] [--reject-wake CLIP …]
      [--workshop | --workshop-dry-run [--day YYYY-MM-DD]]
      [--workshop-rollback YYYY-MM-DD]

Guards: ``learning.yaml nightly.enabled`` (else exit 0), the time window
(``nightly.window``, default 02:00-07:00; ``--force`` ignores both) and the
GPU guard — when something else holds more than ``nightly.gpu_guard_mib`` of
VRAM (a game), the GPU steps (transcription) are skipped and the rest runs.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from blazend.domains.ai_orchestrator.adapters.rpi5.learning import scorecard, workshop
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
    Deps,
    NightlyCfg,
    WhisperHttp,
    foreign_gpu_mib,
    read_audio,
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
        from llm_gate.routing.model_router import Task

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


def _marker(learn: Path) -> dict[str, Any]:
    f = learn / "self-improve-state.json"
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _local_chat() -> Any:
    """The first LOCAL backend of the open-question chain (rachel's Bielik 11B,
    Bocian, …) — the digest of everything heard never leaves paul."""
    try:
        from llm_gate.routing.model_router import Task

        from blazend.domains.ai_orchestrator.core.registry import build_model_router

        router = build_model_router()
        if router is None:
            return None
        for name, llm in router.route(Task.OPEN_QA, local_only=True):
            log.info("digest LLM: %s", name)
            return lambda user, system: llm.chat(user, system=system)
    except Exception as exc:  # noqa: BLE001
        log.warning("no local LLM for the digest: %s", exc)
    return None


def _day_review(state: Path, cfg: NightlyCfg, deps: Deps, rep: Any, now: datetime,
                before: dict[str, Any], stop: Any) -> None:
    """Local digest of everything heard → Claude (last) → RAG tuning (2026-12-22).
    Best-effort: any failure is a report note, never a failed night."""
    from llm_gate.routing.cloud_budget import CloudBudget

    from blazend.config import load
    from blazend.domains.ai_orchestrator.adapters.rpi5.learning import day_review as dr
    from blazend.domains.ai_orchestrator.adapters.rpi5.learning.heard import (
        night_rows,
        parse_ts,
    )
    from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
        merge_examples,
        merge_lexicon,
        remote_events,
        snapshot,
    )

    learn = state / "learning"
    try:
        lcfg = load("learning")
        ccfg = dr.ClaudeCfg.from_config(lcfg.get("nightly.claude", {}) or {})
        llm_cfg = load("llm")
        budget = CloudBudget.from_config(llm_cfg) if llm_cfg.get("budget") else None
        knowledge = None
        if bool(load("rag").get("enabled", False)):
            from llm_gate.knowledge.knowledge import Knowledge

            knowledge = Knowledge()
        since = parse_ts(before.get("last_run")) if before.get("last_run") else None
        remote, _ = remote_events(learn, before.get("remote_offsets", {}))
        transcripts = [r for _, r in night_rows(state / "heard", since)]
        ddeps = dr.DayReviewDeps(
            seed=deps.seed, matcher=deps.matcher, local_chat=_local_chat(),
            knowledge=knowledge, budget=budget,
            claude=dr.ClaudeBatch(ccfg, budget) if budget is not None else None)
        if knowledge is not None:
            snapshot(learn, rep.day, [knowledge.root / "tuning.json"])
        allowed = set((deps.seed.get("intents") or {}).keys())
        digest, out, rag = dr.review_day(
            learn=learn, day=rep.day, since=since, remote=remote, transcripts=transcripts,
            # Sections filled only after this step stay out: Claude gets the digest
            # on its own, and an empty `digest: null` here read as a bug to it.
            verdicts=rep.reviews,
            report={k: v for k, v in rep.to_json().items()
                    if k not in ("digest", "claude", "rag", "spend")},
            deps=ddeps, ccfg=ccfg,
            owner_sim=cfg.owner_sim, allowed=allowed, stop=stop,
            on_digest=lambda d: setattr(rep, "digest", d))
        rep.digest, rep.rag = digest, rag
        if out.examples:
            from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
                load_examples,
            )

            examples_path = learn / "command-examples.jsonl"
            seed_texts = {(i, t.strip().lower()) for i, t in load_examples(deps.seed, None)}
            added = merge_examples(examples_path, out.examples, seed_texts,
                                   cfg.examples_per_intent, now)
            for k, v in added.items():
                rep.added[k] = rep.added.get(k, 0) + v
            rep.lexicon_added += merge_lexicon(learn / "lexicon-boost.yaml", out.lexicon,
                                               cfg.lexicon_cap)
            if added and deps.embedder is not None:
                rep.index_size = rebuild_index(state / "command-index", deps.seed,
                                               examples_path, deps.embedder)
        rep.claude = out.to_json()
        if knowledge is not None and rag is not None:
            rag["index"] = knowledge.store.stats()
        if budget is not None:
            rep.spend = {"today": budget.today_spent(), "month": budget.month_spent(),
                         "monthly": budget.monthly_usd, "cap_to_date": budget.cap_to_date()}
    except Exception as exc:  # noqa: BLE001
        log.exception("day review failed")
        rep.notes.append(f"przegląd dnia (digest/Claude/RAG) nieudany: {exc}")


def _wake_candidates(state: Path, cfg: WakeCfg, confirm: list[str], reject: list[str]) -> int:
    """List the missed wakes, or apply the owner's verdicts."""
    from blazend.domains.ai_orchestrator.adapters.rpi5.learning import wake_candidates as wc

    learn, heard = state / "learning", state / "heard"
    for spec in confirm:
        print(wc.confirm(learn, heard, cfg, spec, read_audio))
    for clip in reject:
        print(wc.reject(learn, clip))
    left = wc.waiting(learn, heard)
    print(f"waiting for the owner: {len(left)}")
    if not confirm and not reject:
        for r in left:
            where = "" if r.get("opens_with_name") else "  (name not at the start: @SECONDS)"
            print(f"  {r['clip']}  wake score: {r.get('score')}{where}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="blazend-self-improve")
    ap.add_argument("--dry-run", action="store_true",
                    help="report only: learn nothing (transcripts are still cached)")
    ap.add_argument("--no-gpu", action="store_true",
                    help="skip the GPU steps (daytime test: the 3090 is for nights)")
    ap.add_argument("--force", action="store_true", help="ignore enabled + time window")
    ap.add_argument("--rollback", metavar="DAY", help="undo the run of DAY (YYYY-MM-DD)")
    ap.add_argument("--wake-candidates", action="store_true",
                    help="list the missed wakes waiting for the owner's verdict")
    ap.add_argument("--confirm-wake", metavar="CLIP[@SECONDS]", nargs="+", default=[],
                    help="CLIP is the owner saying the name: use it for training")
    ap.add_argument("--reject-wake", metavar="CLIP", nargs="+", default=[],
                    help="CLIP is not the owner saying the name")
    ap.add_argument("--scorecard", action="store_true",
                    help="print the scorecard of --day, or measure now (stores nothing)")
    ap.add_argument("--day", metavar="DAY", help="with --scorecard, --workshop: a stored day")
    ap.add_argument("--compare", nargs=2, metavar="DAY", help="verdict between two scorecards")
    ap.add_argument("--workshop", action="store_true",
                    help="run only the night workshop, for --day (default: the last report)")
    ap.add_argument("--workshop-dry-run", action="store_true",
                    help="print the tasks the workshop would take; run nothing")
    ap.add_argument("--workshop-rollback", metavar="DAY",
                    help="put back the live code from before the workshop of DAY")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    from blazend.config import load

    cfg = NightlyCfg.from_config(load("learning").get("nightly", {}))
    state = _state_root()
    if args.scorecard or args.compare:
        return scorecard.cli(args, state)
    if args.workshop_dry_run:
        return workshop.cli_dry_run(state, args.day)
    learn = state / "learning"
    learn.mkdir(parents=True, exist_ok=True)

    if args.rollback:
        files = [learn / "command-examples.jsonl", learn / "lexicon-boost.yaml"]
        try:  # the night's RAG tuning (2026-12-22) rolls back with it
            from llm_gate.knowledge.knowledge import Knowledge

            files.append(Knowledge(load("rag")).root / "tuning.json")
        except Exception:  # noqa: BLE001
            pass
        restored = rollback(learn, args.rollback, files)
        deps = _deps(state, None)
        if deps.embedder is not None:
            rebuild_index(state / "command-index", deps.seed, files[0], deps.embedder)
        print(f"rolled back {args.rollback}: {', '.join(restored) or 'nothing'}")
        return 0

    now = datetime.now().astimezone()
    verdicts = args.wake_candidates or args.confirm_wake or args.reject_wake
    by_hand = verdicts or args.workshop or args.workshop_rollback
    if not args.force and not by_hand:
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

    if args.workshop_rollback:
        return workshop.cli_rollback(state, args.workshop_rollback, force=args.force)
    if args.workshop:
        return workshop.cli_run(state, args.day)
    if verdicts:
        return _wake_candidates(state, WakeCfg.from_config(load("learning").get(
            "nightly.wake", {})), args.confirm_wake, args.reject_wake)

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
        before = _marker(learn)
        rep = run(state, cfg, deps, now, dry_run=args.dry_run, gpu_note=gpu_note,
                  stop=stop, gpu_ok=whisper is not None, enough_time=enough_time)
        if not args.dry_run:
            _day_review(state, cfg, deps, rep, now, before, stop)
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
        scorecard.nightly(state, rep, deps, before)
        if not args.no_gpu:  # it needs the 3090
            workshop.nightly(state, rep.day)
        log.info("report: %s — %s", path, rep.summary_pl())
    return 0


if __name__ == "__main__":
    sys.exit(main())
