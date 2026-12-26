"""Nightly self-improvement — Jessica learns from the day (2026-12-21).

One run (02:00, ``blazend-self-improve.timer``), each step best-effort:

1. **Transcribe** every new segment of ``<state>/heard/`` (blazend-listen)
   with the big whisper on the GPU and stamp it with the owner-voice
   similarity → ``heard/<day>/transcripts.jsonl``. Segments where the wake
   detector fired or nearly did go first, then those with an owner-voiced
   command, then the rest, oldest first. Skipped when the GPU is
   busy with something else (a game) — the 3090 is Jessica's only at night.
2. **Executed commands** (``learning/events.jsonl`` outcome ``executed``) are
   examples of their intent — unless the user reacted badly right after.
3. **Review** — every ``not_understood`` utterance and every owner-voiced
   heard segment that names Jessica but got no reaction goes to the LLM with
   the nearest commands: was it for Jessica, and which command? An answer is
   accepted only if its command sentence passes the real regex triggers to
   that same intent (parameters included) — the LLM proposes, the triggers
   validate.
4. **Apply** — accepted utterances grow ``learning/command-examples.jsonl``
   (the command index is rebuilt; the brain hot-reloads it) and the lexicon
   boost; everything touched is snapshotted to ``learning/versions/<day>/``
   first, so ``--rollback <day>`` undoes a night.
5. **Report** — ``learning/reports/<day>.md`` + ``.json``.

Never learned: deleting/forgetting phrases and intents outside the curated
seed (system, calls, SSH …) — :func:`load_examples` and
:data:`~..assistant.command_index.DESTRUCTIVE` enforce that at load time too.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
    DESTRUCTIVE,
    CommandIndex,
    IntentMatcher,
    load_examples,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.wake import (
    is_wake,
    is_wake_fuzzy,
    strip_wake,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning import wake_candidates
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.heard import (
    WakeHistory,
    night_rows,
    owner_voiced,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.heard import (
    jsonl as _jsonl,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.heard import (
    parse_ts as _ts,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.wake_retrain import (
    WakeCfg,
    WakeReport,
    harvest,
    retrain,
)
from blazend.domains.voice_input.adapters.rpi5.asr.wake_log import WAKE_OUTCOMES

log = logging.getLogger(__name__)

# Outcomes that mean "the previous action was wrong" when they follow an
# executed command closely — that command is then not an example.
_BAD_FOLLOWUPS = {"negative_reaction", "not_understood", "denied", "repeat_after_prompt"}
_FOLLOWUP_S = 30.0
# A heard segment within this distance of any event got a reaction.
_REACTED_S = 20.0


# -- configuration -------------------------------------------------------------


@dataclass(frozen=True)
class NightlyCfg:
    enabled: bool = False
    window_start_h: int = 2
    window_end_h: int = 7
    gpu_guard_mib: int = 2048
    gpu_wait_min: int = 45
    whisper_url: str = ""
    whisper_cmd: tuple[str, ...] = ()
    whisper_min_logprob: float = -1.0
    max_segments: int = 4000
    owner_sim: float = 0.45
    examples_per_intent: int = 60
    review_limit: int = 200
    lexicon_cap: int = 200

    @classmethod
    def from_config(cls, d: dict[str, Any] | None) -> NightlyCfg:
        d = d or {}
        window = str(d.get("window", "02:00-07:00"))
        m = re.fullmatch(r"\s*(\d{1,2}):\d{2}\s*-\s*(\d{1,2}):\d{2}\s*", window)
        start, end = (int(m.group(1)), int(m.group(2))) if m else (2, 7)
        w = d.get("whisper", {}) or {}
        cmd = w.get("server_cmd") or ()
        if isinstance(cmd, str):
            cmd = cmd.split()
        return cls(
            enabled=bool(d.get("enabled", False)),
            window_start_h=start, window_end_h=end,
            gpu_guard_mib=int(d.get("gpu_guard_mib", 2048)),
            gpu_wait_min=int(d.get("gpu_wait_min", 45)),
            whisper_url=str(w.get("url", "") or "").rstrip("/"),
            whisper_cmd=tuple(str(c) for c in cmd),
            whisper_min_logprob=float(w.get("min_logprob", -1.0)),
            max_segments=int(d.get("max_segments", 4000)),
            owner_sim=float(d.get("owner_sim", 0.45)),
            examples_per_intent=int(d.get("examples_per_intent", 60)),
            review_limit=int(d.get("review_limit", 200)),
            lexicon_cap=int(d.get("lexicon_cap", 200)),
        )

    def in_window(self, now: datetime) -> bool:
        return self.window_start_h <= now.hour < self.window_end_h


# -- small protocols (real objects in __main__, fakes in tests) ----------------


class Transcriber(Protocol):
    def transcribe(self, pcm: npt.NDArray[np.int16]) -> tuple[str, float]: ...


class Voice(Protocol):
    def similarity(self, pcm: npt.NDArray[np.int16]) -> float | None: ...


class Embedder(Protocol):
    def embed(self, texts: list[str], *, kind: str = "passage") -> Any: ...


ChatFn = Callable[[str, str], str]  # (user, system) -> reply


# -- GPU guard -----------------------------------------------------------------


def foreign_gpu_mib(own_pids: Iterable[int] = (), *,
                    run: Callable[..., Any] = subprocess.run) -> int:
    """VRAM (MiB) held by compute processes that are not ours — a game or a
    training job. 0 when there is no NVIDIA GPU (nothing to guard)."""
    try:
        out = run(["nvidia-smi", "--query-compute-apps=pid,used_memory",
                   "--format=csv,noheader,nounits"],
                  capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    own = set(own_pids)
    total = 0
    for line in str(out).splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            if int(parts[0]) not in own:
                total += int(parts[1])
    return total


def wait_for_gpu(cfg: NightlyCfg, *, probe: Callable[[], int] = foreign_gpu_mib,
                 sleep: Callable[[float], None] = time.sleep,
                 give_up: Callable[[], bool] = lambda: False) -> int:
    """Foreign VRAM (MiB) once it is under the guard, else what is still held after
    ``gpu_wait_min`` minutes. A model that something loaded just before the run
    unloads by itself when idle (2026-12-26: the coding model, 22 GB at 01:58, gone
    at 02:18 — and the night's transcription was skipped); a game stays, and then the
    GPU steps are skipped as before. ``give_up`` ends the wait early (window end)."""
    foreign = probe()
    for _ in range(max(0, cfg.gpu_wait_min)):
        if foreign <= cfg.gpu_guard_mib or give_up():
            break
        sleep(60.0)
        foreign = probe()
    return foreign


# -- whisper over HTTP (scripts/whisper_server.py) ------------------------------


class WhisperHttp:
    def __init__(self, url: str, timeout: float = 120.0) -> None:
        self.url, self.timeout = url.rstrip("/"), timeout

    def healthy(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.url}/health", timeout=3) as r:
                return bool(getattr(r, "status", 200) == 200)
        except (urllib.error.URLError, OSError):
            return False

    def transcribe(self, pcm: npt.NDArray[np.int16]) -> tuple[str, float]:
        req = urllib.request.Request(
            f"{self.url}/transcribe?sr=16000&lang=pl", data=pcm.astype("<i2").tobytes(),
            headers={"Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return str(data.get("text", "")).strip(), float(data.get("avg_logprob", -10.0))


# -- step 1: transcribe heard/ ---------------------------------------------------


def read_audio(path: Path) -> npt.NDArray[np.int16] | None:
    try:
        import soundfile as sf  # type: ignore[import-not-found,unused-ignore]

        data, sr = sf.read(str(path), dtype="int16", always_2d=False)
    except Exception:  # noqa: BLE001 — wav fallback / unreadable segment
        try:
            import wave

            with wave.open(str(path), "rb") as w:
                sr = w.getframerate()
                data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        except Exception:  # noqa: BLE001
            return None
    arr = np.asarray(data, dtype=np.int16)
    if arr.ndim > 1:
        arr = arr[:, 0].copy()
    return arr if sr == 16000 else None


@dataclass
class TranscribeStats:
    days: int = 0
    segments: int = 0
    seconds: float = 0.0
    speech: int = 0
    owner: int = 0
    wake_mentions: int = 0
    skipped_budget: int = 0
    # by kind (wake | owner | other): transcribed tonight / left for later
    done: dict[str, int] = field(default_factory=dict)
    waiting: dict[str, int] = field(default_factory=dict)


def _never() -> bool:
    return False


_KINDS = ("wake", "owner", "other")  # the order they are transcribed in


def pending_segments(heard: Path, history: WakeHistory
                     ) -> list[tuple[str, Path, dict[str, Any]]]:
    """(kind, day dir, index row) of every segment without a transcript, the
    ones most likely to matter first, oldest first within a kind. Before
    transcription a segment has no speaker score of its own, so ``owner`` comes
    from the commands logged while it was recorded."""
    out = []
    for day in sorted(p for p in heard.iterdir() if p.is_dir()) if heard.is_dir() else []:
        done = {str(r.get("file")) for r in _jsonl(day / "transcripts.jsonl")}
        out += [(history.priority(r), day, r) for r in _jsonl(day / "index.jsonl")
                if str(r.get("file")) not in done]
    return sorted(out, key=lambda x: _KINDS.index(x[0]))  # stable: time order stays


def _sort_transcripts(path: Path) -> None:
    """Back to time order: the ``heard`` index of the knowledge base reads
    consecutive lines as one conversation."""
    rows = _jsonl(path)
    ordered = sorted(rows, key=lambda r: str(r.get("file")))  # HHMMSS-ffffff
    if ordered != rows:
        tmp = path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in ordered),
                       encoding="utf-8")
        tmp.replace(path)


def transcribe_heard(heard: Path, whisper: Transcriber, voice: Voice | None,
                     cfg: NightlyCfg, stop: Callable[[], bool] = _never, *,
                     events: Sequence[dict[str, Any]] = (),
                     now: datetime | None = None) -> TranscribeStats:
    """Transcribe every not-yet-transcribed segment in the order of
    :func:`pending_segments`; ``stop()`` true (the window closed) or an
    exhausted budget leaves the rest for the next night. ``now`` is the run's
    start: rows stamped with it belong to this night (:func:`night_rows`)."""
    st = TranscribeStats()
    budget = cfg.max_segments
    stamp = (now or datetime.now().astimezone()).isoformat()
    todo = pending_segments(heard, WakeHistory(events, cfg.owner_sim))
    st.days = len({day for _, day, _ in todo})
    done: Counter[str] = Counter()
    waiting: Counter[str] = Counter()
    touched: set[Path] = set()
    try:
        for kind, day, row in todo:
            if budget <= 0 or stop():
                st.skipped_budget += 1
                waiting[kind] += 1
                continue
            pcm = read_audio(day / str(row.get("file")))
            if pcm is None:
                continue
            budget -= 1
            try:
                text, lp = whisper.transcribe(pcm)
            except Exception as exc:  # noqa: BLE001 — one bad segment ≠ a lost night
                log.warning("whisper failed on %s: %s", row.get("file"), exc)
                continue
            st.segments += 1
            done[kind] += 1
            st.seconds += float(row.get("dur", 0.0) or 0.0)
            sim = None
            if text and voice is not None:
                sim = voice.similarity(pcm)
            new = {
                "file": row.get("file"), "ts": row.get("ts"), "dur": row.get("dur"),
                "text": text, "logprob": round(lp, 3), "speaker_sim": sim,
                "playing": bool(row.get("playing", False)), "transcribed_at": stamp,
            }
            if text:
                st.speech += 1
            if owner_voiced(new, cfg.owner_sim):
                st.owner += 1
            if text and is_wake_fuzzy(text):
                st.wake_mentions += 1
            out = day / "transcripts.jsonl"
            with out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(new, ensure_ascii=False) + "\n")
            touched.add(out)
    finally:
        for out in touched:
            _sort_transcripts(out)
    st.done, st.waiting = dict(done), dict(waiting)
    return st


# -- step 2/3: what to learn -----------------------------------------------------


@dataclass(frozen=True)
class Example:
    intent: str
    text: str
    source: str  # executed | review


# "wyłącz to" means whatever is playing right now — as an example of one
# intent it would teach the wrong thing in every other situation.
_DEICTIC = re.compile(r"\b(to|tego|ten|tę|tą|tej|it|this|that)\b", re.IGNORECASE)


def learnable(text: str) -> bool:
    t = text.strip()
    if not 2 <= len(t) <= 160 or DESTRUCTIVE.search(t):
        return False
    return not (len(re.findall(r"\w+", t)) <= 3 and _DEICTIC.search(t))


def executed_examples(events: list[dict[str, Any]], allowed: set[str]) -> list[Example]:
    """Commands that ran and were not followed by a bad reaction."""
    times = [_ts(e.get("ts")) for e in events]
    out: list[Example] = []
    for i, e in enumerate(events):
        if e.get("outcome") != "executed":
            continue
        intent, text = str(e.get("intent", "")), strip_wake(str(e.get("text", "")))
        if intent not in allowed or not learnable(text):
            continue
        t0 = times[i]
        bad = False
        for j in range(i + 1, len(events)):
            tj = times[j]
            if t0 is None or tj is None or (tj - t0).total_seconds() > _FOLLOWUP_S:
                break
            if events[j].get("outcome") in _BAD_FOLLOWUPS:
                bad = True
                break
        if not bad:
            out.append(Example(intent, text.rstrip(" .!?…"), "executed"))
    return out


@dataclass(frozen=True)
class ReviewItem:
    text: str
    origin: str  # not_understood | heard
    ts: str = ""


def review_items(events: list[dict[str, Any]], transcripts: list[dict[str, Any]],
                 cfg: NightlyCfg,
                 all_events: list[dict[str, Any]] | None = None) -> list[ReviewItem]:
    """Misses worth a second look: not-understood turns + owner-voiced heard
    segments that name Jessica with no reaction around them. A segment left
    over from an earlier night had its reaction before ``events`` begin, so
    ``all_events`` (default: ``events``) is searched for it. A wake decision
    alone is not a reaction."""
    items: list[ReviewItem] = []
    for e in events:
        if e.get("outcome") == "not_understood":
            t = strip_wake(str(e.get("text", "")))
            if t and learnable(t):
                items.append(ReviewItem(t, "not_understood", str(e.get("ts", ""))))
    reacted = [t for t in (_ts(e.get("ts")) for e in (all_events or events)
                           if e.get("outcome") not in WAKE_OUTCOMES) if t is not None]
    for r in transcripts:
        text = str(r.get("text", ""))
        if not text or not is_wake(text) or not owner_voiced(r, cfg.owner_sim):
            continue
        if float(r.get("logprob", -10.0)) < cfg.whisper_min_logprob:
            continue
        when = _ts(r.get("ts"))
        if when is not None and any(
                abs((when - x).total_seconds()) <= _REACTED_S for x in reacted):
            continue
        rest = strip_wake(text)
        if rest != text.strip() and learnable(rest):
            items.append(ReviewItem(rest, "heard", str(r.get("ts", ""))))
    seen: set[str] = set()
    uniq = []
    for it in items:
        k = it.text.lower().strip(" .!?…")
        if k not in seen:
            seen.add(k)
            uniq.append(it)
    return uniq[: cfg.review_limit]


REVIEW_SYSTEM = (
    "Oceniasz wypowiedź, którą usłyszała domowa asystentka Dżesika i której nie "
    "wykonała. Poniżej polecenia, które Dżesika umie (nazwa: przykładowe zdania). "
    "Odpowiedz WYŁĄCZNIE jedną linią JSON: "
    '{"do_dzesiki": true|false, "polecenie": "<nazwa>"|null, '
    '"zdanie": "<zdanie>"|null}. '
    "do_dzesiki = czy ktoś mówił do Dżesiki. polecenie = nazwa z listy, jeśli "
    "wypowiedź jest prośbą o to polecenie; inaczej null (rozmowa, pytanie, "
    "telewizja, nic pasującego). zdanie = NIE powtarzaj wypowiedzi, tylko zbuduj "
    "zdanie dokładnie jak jeden z przykładów wybranego polecenia (ten sam początek "
    "i czasownik) i wstaw do niego szczegóły użytkownika (tytuł, miasto, godzinę "
    "cyframi), np. „daj coś z jazzu” → „zagraj jazz”, „dawaj następny” → "
    "przykład „następny utwór” → „następny utwór”. Nigdy nie przepisuj treści "
    "z przykładów. Nie zgaduj — gdy nie wiesz, polecenie = null."
)


def review_prompt(text: str, candidates: list[tuple[str, list[str]]]) -> str:
    lines = [f"- {name}: " + "; ".join(f"„{e}”" for e in ex[:3]) for name, ex in candidates]
    return "Polecenia:\n" + "\n".join(lines) + f"\n\nWypowiedź: „{text}”"


def parse_review(reply: str) -> dict[str, Any] | None:
    m = re.search(r"\{.*\}", reply, re.DOTALL)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


@dataclass
class ReviewResult:
    item: ReviewItem
    verdict: str  # accepted | not_for_jessica | no_command | invalid | error
    intent: str = ""
    sentence: str = ""


def review(items: list[ReviewItem], *, candidates: Callable[[str], list[tuple[str, list[str]]]],
           matcher: IntentMatcher, allowed: set[str], chat: ChatFn,
           stop: Callable[[], bool] = _never) -> list[ReviewResult]:
    out: list[ReviewResult] = []
    for it in items:
        if stop():
            break
        cands = [(n, ex) for n, ex in candidates(it.text) if n in allowed]
        if not cands:
            out.append(ReviewResult(it, "no_command"))
            continue
        try:
            d = parse_review(chat(review_prompt(it.text, cands), REVIEW_SYSTEM))
        except Exception as exc:  # noqa: BLE001 — LLM down: keep going, report it
            log.warning("review LLM failed: %s", exc)
            out.append(ReviewResult(it, "error"))
            continue
        if d is None:
            out.append(ReviewResult(it, "invalid"))
            continue
        if d.get("do_dzesiki") is False:
            out.append(ReviewResult(it, "not_for_jessica"))
            continue
        intent, sentence = str(d.get("polecenie") or ""), str(d.get("zdanie") or "").strip()
        if not intent or intent in ("null", "None"):
            out.append(ReviewResult(it, "no_command"))
            continue
        # Validation: the proposed sentence must hit that intent through the
        # real triggers, with its parameters — else it's a guess.
        hit = matcher.match(sentence, "pl", only={intent}) if sentence else None
        if intent not in {n for n, _ in cands} or hit is None or (
                intent in matcher.param_intents and not any(hit[1].values())):
            out.append(ReviewResult(it, "invalid", intent, sentence))
            continue
        out.append(ReviewResult(it, "accepted", intent, sentence))
    return out


# -- step 4: apply (versioned) ---------------------------------------------------


def snapshot(learn: Path, day: str, files: Iterable[Path]) -> Path:
    """Copy the learned files as they are BEFORE tonight's changes."""
    dest = learn / "versions" / day
    dest.mkdir(parents=True, exist_ok=True)
    mpath = dest / "manifest.json"
    manifest: dict[str, bool] = (json.loads(mpath.read_text(encoding="utf-8"))
                                 if mpath.exists() else {})
    for f in files:
        if f.name in manifest:
            continue  # first snapshot of the night wins (state BEFORE the run)
        if f.is_file() and not (dest / f.name).exists():
            shutil.copy2(f, dest / f.name)
        manifest[f.name] = f.is_file()
    mpath.write_text(json.dumps(manifest), encoding="utf-8")
    return dest


def rollback(learn: Path, day: str, files: Iterable[Path]) -> list[str]:
    """Restore the learned files to their state before ``day``'s run."""
    src = learn / "versions" / day
    manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    restored = []
    for f in files:
        if f.name not in manifest:
            continue
        if manifest[f.name]:
            shutil.copy2(src / f.name, f)
        else:
            f.unlink(missing_ok=True)  # it didn't exist before that night
        restored.append(f.name)
    return restored


def merge_examples(path: Path, new: list[Example], seed_texts: set[tuple[str, str]],
                   cap: int, now: datetime) -> Counter[str]:
    """Append new (intent, text) rows, dedup (also against the seed), keep the
    newest ``cap`` per intent. Returns how many were added per intent."""
    rows = _jsonl(path)
    have = {(str(r.get("intent")), str(r.get("text", "")).strip().lower()) for r in rows}
    have |= seed_texts
    added: Counter[str] = Counter()
    for ex in new:
        key = (ex.intent, ex.text.strip().lower())
        if key in have:
            continue
        have.add(key)
        rows.append({"intent": ex.intent, "text": ex.text, "source": ex.source,
                     "ts": now.isoformat(timespec="seconds")})
        added[ex.intent] += 1
    per: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        per.setdefault(str(r.get("intent")), []).append(r)
    kept = [r for rs in per.values() for r in rs[-cap:]]
    kept.sort(key=lambda r: str(r.get("ts", "")))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept),
                    encoding="utf-8")
    return added


def merge_lexicon(path: Path, phrases: list[str], cap: int) -> int:
    existing: list[str] = []
    if path.is_file():
        existing = list((yaml.safe_load(path.read_text(encoding="utf-8")) or {})
                        .get("phrases", []) or [])
    merged = list(dict.fromkeys(existing + phrases))[-cap:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# Learned corrections — written by scripts/learn-sync.py and the nightly\n"
        "# self-improve run; loaded by asr/lexicon.py. Do not edit by hand.\n"
        + yaml.safe_dump({"phrases": merged}, allow_unicode=True), encoding="utf-8")
    return len(set(merged) - set(existing))


def rebuild_index(base: Path, seed: dict[str, Any], learned: Path, embedder: Embedder) -> int:
    """Rebuild and swap the command index; the .npy goes last because the
    brain reloads on its mtime."""
    pairs = load_examples(seed, learned)
    tmp = base.with_name(base.name + ".new")
    CommandIndex.build(pairs, embedder).save(tmp)
    Path(str(tmp) + ".json").replace(str(base) + ".json")
    Path(str(tmp) + ".npy").replace(str(base) + ".npy")
    return len(pairs)


# -- the name in the transcripts vs the detector ------------------------------------


def mention_outcomes(transcripts: Iterable[dict[str, Any]],
                     history: WakeHistory) -> dict[str, Any]:
    """Segments that name Jessica, by what the detector did: ``fired``,
    ``rejected`` (per reason), ``none`` (silent: a miss, or talk about her) and
    ``unlogged`` (recorded before wake decisions were logged)."""
    out: dict[str, Any] = {"fired": 0, "rejected": {}, "none": 0, "unlogged": 0}
    for r in transcripts:
        if not is_wake_fuzzy(str(r.get("text") or "")):
            continue
        outcome, reason = history.outcome(r)
        if outcome == "rejected":
            out["rejected"][reason] = out["rejected"].get(reason, 0) + 1
        else:
            out[outcome] += 1
    return out


# -- step 5: report ---------------------------------------------------------------


def _pl_few(n: int) -> bool:
    """2-4, 22-24 … (but not 12-14): "dwa nowe sformułowania"."""
    return n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14)


def _pl_neuter(n: int) -> str:
    """Cardinal in words for a neuter noun ("jedno", "dwa", "pięć")."""
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.plnum import cardinal

    if n == 1:
        return "jedno"
    return cardinal(n) if n < 60 else str(n)


def _pl_noun(n: int) -> str:
    if n == 1:
        return "nowe sformułowanie"
    return "nowe sformułowania" if _pl_few(n) else "nowych sformułowań"


_KIND_PL = {"wake": "przy wybudzeniu", "owner": "przy poleceniu właściciela", "other": "inne"}


def _kinds_pl(t: TranscribeStats) -> list[str]:
    def say(counts: dict[str, int]) -> str:
        return ", ".join(f"{_KIND_PL[k]}: {counts.get(k, 0)}" for k in _KINDS)

    return ([f"- kolejność — przepisane {say(t.done)}"] if t.done else []) + (
        [f"- czekają — {say(t.waiting)}"] if t.waiting else [])


@dataclass
class Report:
    day: str
    started: str
    gpu: str = ""
    transcribe: TranscribeStats = field(default_factory=TranscribeStats)
    outcomes: dict[str, int] = field(default_factory=dict)
    executed_examples: int = 0
    reviews: list[ReviewResult] = field(default_factory=list)
    added: dict[str, int] = field(default_factory=dict)
    lexicon_added: int = 0
    index_size: int = 0
    notes: list[str] = field(default_factory=list)
    dry_run: bool = False
    wake: WakeReport | None = None
    # 2026-12-24: the name in tonight's transcripts vs the detector's decisions,
    # and the missed wakes that wait for the owner (wake_candidates)
    mentions: dict[str, Any] | None = None
    wake_candidates: dict[str, int] | None = None
    # 2026-12-22: local digest of everything heard, the Claude step, RAG tuning
    digest: dict[str, Any] | None = None
    claude: dict[str, Any] | None = None
    rag: dict[str, Any] | None = None
    spend: dict[str, float] | None = None

    def summary_pl(self) -> str:
        """One spoken sentence for the morning (phase 5), numbers in words."""
        n = sum(self.added.values())
        acc = sum(1 for r in self.reviews if r.verdict == "accepted")
        wake = self.wake is not None and self.wake.deployed
        if n == 0:
            text = "W nocy przejrzałam wczorajszy dzień, ale nie nauczyłam się nic nowego."
        else:
            verb = "przybyły" if _pl_few(n) else "przybyło"
            text = f"W nocy {verb} mi {_pl_neuter(n)} {_pl_noun(n)} poleceń"
            if acc == n:
                text += " — z tego, czego wczoraj nie zrozumiałam."
            elif acc:
                text += f", w tym {_pl_neuter(acc)} z tych, których wczoraj nie zrozumiałam."
            else:
                text += "."
        if wake:
            text += " Lepiej też rozpoznaję swoje imię."
        if self.claude is not None and "budżet" in str(self.claude.get("status", "")):
            text += " Budżet na Claude'a jest na razie wyczerpany."
        return text

    def summary_en(self) -> str:
        n = sum(self.added.values())
        acc = sum(1 for r in self.reviews if r.verdict == "accepted")
        if n == 0:
            text = "Last night I went over yesterday, but I didn't learn anything new."
        else:
            text = (f"Last night I learned {n} new way{'s' if n != 1 else ''} to phrase "
                    "commands" + (f", {acc} of them from things I didn't understand "
                                  "yesterday." if acc else "."))
        if self.wake is not None and self.wake.deployed:
            text += " I also recognise my name better."
        if self.claude is not None and "budżet" in str(self.claude.get("status", "")):
            text += " The Claude budget is used up for now."
        return text

    def to_json(self) -> dict[str, Any]:
        return {
            "day": self.day, "started": self.started, "gpu": self.gpu,
            "dry_run": self.dry_run,
            "transcribe": vars(self.transcribe), "outcomes": self.outcomes,
            "executed_examples": self.executed_examples,
            "reviews": Counter(r.verdict for r in self.reviews),
            "added": self.added, "lexicon_added": self.lexicon_added,
            "index_size": self.index_size, "notes": self.notes,
            "wake": vars(self.wake) if self.wake else None,
            "mentions": self.mentions, "wake_candidates": self.wake_candidates,
            "digest": self.digest, "claude": self.claude, "rag": self.rag,
            "spend": self.spend,
            "summary": self.summary_pl(),
            "summary_en": self.summary_en(),
        }

    def to_markdown(self) -> str:
        t = self.transcribe
        lines = [
            f"# Jessica — nauka z dnia {self.day}", "",
            f"Start: {self.started}" + ("  (DRY RUN — nic nie zapisano)" if self.dry_run else ""),
            f"GPU: {self.gpu}", "",
            "## Słuchanie",
            f"- przepisane segmenty: {t.segments} ({t.seconds / 3600:.1f} h), z mową: {t.speech}, "
            f"głos właściciela: {t.owner}, wzmianki „Dżesika”: {t.wake_mentions}"
            + (f", pominięte (limit): {t.skipped_budget}" if t.skipped_budget else ""),
            *_kinds_pl(t),
            "", "## Rozmowy z Dżesiką",
            "- " + (", ".join(f"{k}: {v}" for k, v in sorted(self.outcomes.items())) or "brak"),
            f"- wykonane polecenia jako przykłady: {self.executed_examples}", "",
            "## Przegląd niezrozumianych (LLM + walidacja triggerami)",
        ]
        if not self.reviews:
            lines.append("- nic do przejrzenia")
        for r in self.reviews:
            extra = f" → {r.intent}: „{r.sentence}”" if r.intent else ""
            lines.append(f"- [{r.verdict}] ({r.item.origin}) „{r.item.text}”{extra}")
        lines += ["", "## Zastosowane"]
        if self.added:
            lines += [f"- {k}: +{v}" for k, v in sorted(self.added.items())]
        else:
            lines.append("- brak nowych przykładów")
        lines += [f"- leksykon: +{self.lexicon_added}",
                  f"- indeks poleceń: {self.index_size} przykładów"]
        if self.mentions is not None:
            m = self.mentions
            rejected = ", ".join(f"{k}: {v}" for k, v in sorted(m["rejected"].items()))
            lines += ["", "## Wzmianki „Dżesika” a detektor",
                      f"- zadziałał: {m['fired']}, odrzucone: {sum(m['rejected'].values())}"
                      + (f" ({rejected})" if rejected else "")
                      + f", bez reakcji detektora: {m['none']}"
                      + (f", sprzed zapisu decyzji: {m['unlogged']}" if m["unlogged"] else "")]
        if self.wake_candidates is not None:
            wc = self.wake_candidates
            lines.append(f"- przegapione wybudzenia czekające na potwierdzenie właściciela: "
                         f"{wc['waiting']} (nowe: {wc['new']})"
                         + ("; lista: … learning --wake-candidates" if wc["waiting"] else ""))
        if self.wake is not None:
            w = self.wake
            lines += ["", "## Słowo „Dżesika” (wake)",
                      f"- nowe pozytywy: {w.new_positives} (+{w.new_holdout} odłożone), "
                      f"nowe negatywy: {w.new_negatives}",
                      f"- retrening: {'tak' if w.trained else 'nie'}"
                      + (f"; obecny {w.current} vs kandydat {w.candidate}" if w.trained else "")
                      + (" → WDROŻONY" if w.deployed else "")]
            if w.note:
                lines.append(f"- {w.note}")
        if self.digest is not None:
            d = self.digest
            lines += ["", "## Digest lokalny (wszystko, co słyszała — bez cytatów)",
                      f"- segmenty właściciela: {d.get('owner_segments', 0)}, "
                      f"paczek LLM: {d.get('batches', 0)}"]
            for t in d.get("topics") or []:
                earlier = t.get("earlier_days")
                lines.append(f"- temat: {t.get('topic')} (paczek: {t.get('batches', 0)}"
                             + (f", wcześniej w {earlier} dniach" if earlier else "") + ")")
            lines.append(f"- wypowiedzi do Dżesiki bez wykonanego polecenia: "
                         f"{d.get('addressed_segments', 0)}")
            lines += [f"- bez odpowiedzi: {u}" for u in d.get("unmet") or []]
            lines += [f"- pomysł lokalny: {u}" for u in d.get("local_proposals") or []]
        if self.claude is not None:
            c = self.claude
            lines += ["", "## Claude (ostatni krok nocy)",
                      f"- status: {c.get('status')}; tur w historii: {c.get('turns', 0)}; "
                      f"koszt: ${c.get('usd', 0):.3f}"]
            if c.get("summary"):
                lines.append(f"- podsumowanie: {c['summary']}")
            lines += [f"- nauczone: {i} ← „{t}”" for i, t in c.get("examples") or []]
            lines += [f"- odrzucone: {r}" for r in c.get("rejected") or []]
            if c.get("proposals"):
                lines += ["", "### Propozycje Claude (do decyzji właściciela)"]
                lines += [f"- **{p.get('obszar', '')}**: {p.get('zmiana', '')} — "
                          f"{p.get('powod', '')}" for p in c["proposals"]]
        if self.rag is not None:
            rg = self.rag
            lines += ["", "## Baza wiedzy (RAG)"]
            if "mrr_before" in rg:
                lines.append(f"- pytań testowych: {rg.get('questions')}, MRR@10 "
                             f"{rg.get('mrr_before')} → {rg.get('mrr_after')}, hit@5 "
                             f"{rg.get('hit5_before')}"
                             + (f"; nowe ustawienia: {rg['tuned']}" if rg.get("tuned") else ""))
            elif rg.get("note"):
                lines.append(f"- {rg['note']}")
            if rg.get("index"):
                lines.append(f"- indeks: {rg['index']}")
        if self.spend is not None:
            lines += ["", "## Budżet Claude",
                      f"- dziś ${self.spend.get('today', 0):.2f}, w tym miesiącu "
                      f"${self.spend.get('month', 0):.2f} z ${self.spend.get('monthly', 200):.0f}"
                      f" (limit do dziś ${self.spend.get('cap_to_date', 0):.2f})"]
        if self.notes:
            lines += ["", "## Uwagi"] + [f"- {n}" for n in self.notes]
        lines += ["", f"_{self.summary_pl()}_", ""]
        return "\n".join(lines)


def write_report(learn: Path, rep: Report) -> Path:
    d = learn / "reports"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{rep.day}.json").write_text(
        json.dumps(rep.to_json(), ensure_ascii=False, indent=1), encoding="utf-8")
    md = d / f"{rep.day}.md"
    md.write_text(rep.to_markdown(), encoding="utf-8")
    return md


# -- the run ------------------------------------------------------------------------


@dataclass
class Deps:
    seed: dict[str, Any]
    matcher: IntentMatcher
    embedder: Embedder | None
    candidates: Callable[[str], list[tuple[str, list[str]]]]
    chat: ChatFn | None
    whisper: Transcriber | None
    voice: Voice | None
    wake: WakeCfg | None = None


def events_since(path: Path, since: datetime | None) -> list[dict[str, Any]]:
    rows = _jsonl(path)
    if since is None:
        return rows
    out = []
    for r in rows:
        t = _ts(r.get("ts"))
        if t is not None and t > since:
            out.append(r)
    return out


def remote_events(learn: Path, offsets: dict[str, int]
                  ) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    """New rows of each ``learning/remote-<node>/events.jsonl`` since the
    stored line offset (a shorter file = replaced → read from the start)."""
    out: dict[str, list[dict[str, Any]]] = {}
    new_offsets = dict(offsets)
    for f in sorted(learn.glob("remote-*/events.jsonl")):
        node = f.parent.name.removeprefix("remote-")
        rows = _jsonl(f)
        start = int(offsets.get(node, 0))
        if start > len(rows):
            start = 0
        out[node] = rows[start:]
        new_offsets[node] = len(rows)
    return out, new_offsets


def run(state: Path, cfg: NightlyCfg, deps: Deps, now: datetime, *,
        dry_run: bool = False, gpu_note: str = "",
        stop: Callable[[], bool] = _never, gpu_ok: bool = True,
        enough_time: Callable[[], bool] = lambda: True) -> Report:
    learn = state / "learning"
    heard = state / "heard"
    day = (now - timedelta(hours=12)).date().isoformat()  # 02:00 run → yesterday
    rep = Report(day=day, started=now.isoformat(timespec="seconds"), gpu=gpu_note,
                 dry_run=dry_run)
    marker = learn / "self-improve-state.json"
    mstate: dict[str, Any] = {}
    if marker.is_file():
        mstate = json.loads(marker.read_text(encoding="utf-8"))
    since = _ts(mstate.get("last_run")) if mstate.get("last_run") else None

    all_events = _jsonl(learn / "events.jsonl")
    history = WakeHistory(all_events, cfg.owner_sim)

    # 1. transcribe
    if deps.whisper is not None:
        rep.transcribe = transcribe_heard(heard, deps.whisper, deps.voice, cfg, stop,
                                          events=all_events, now=now)
        if rep.transcribe.skipped_budget:
            rep.notes.append(f"{rep.transcribe.skipped_budget} segmentów czeka na kolejną noc")
    else:
        rep.notes.append("transkrypcja pominięta (GPU zajęte albo whisper niedostępny)")
        rep.transcribe.waiting = dict(Counter(k for k, _, _ in pending_segments(heard, history)))
    seg_rows = night_rows(heard, since)
    transcripts = [r for _, r in seg_rows]
    # The same rows and the same definition as the digest: the report must not
    # show two different numbers of owner segments.
    rep.transcribe.owner = sum(owner_voiced(r, cfg.owner_sim) for r in transcripts)
    rep.transcribe.wake_mentions = sum(
        is_wake_fuzzy(str(r.get("text") or "")) for r in transcripts)
    rep.mentions = mention_outcomes(transcripts, history)

    # 2. executed commands
    events = [e for e in events_since(learn / "events.jsonl", since)
              if e.get("outcome") not in WAKE_OUTCOMES]
    rep.outcomes = dict(Counter(str(e.get("outcome", "?")) for e in events))
    allowed = set((deps.seed.get("intents") or {}).keys())
    new = executed_examples(events, allowed)
    # Other nodes' turns (jessica-ts pushes to learning/remote-<node>/,
    # 2026-12-21) — same intents, same rules; by offset, they arrive late.
    remote, offsets = remote_events(learn, mstate.get("remote_offsets", {}))
    remote = {node: [e for e in rows if e.get("outcome") not in WAKE_OUTCOMES]
              for node, rows in remote.items()}
    for node, rows in remote.items():
        if rows:
            rep.notes.append(f"{node}: {len(rows)} zdarzeń " + ", ".join(
                f"{k}: {v}" for k, v in sorted(Counter(
                    str(e.get("outcome", "?")) for e in rows).items())))
        new += executed_examples(rows, allowed)
    rep.executed_examples = len(new)

    # 3. review
    items = review_items(events, transcripts, cfg, all_events)
    for rows in remote.values():
        items += [i for i in review_items(rows, [], cfg)
                  if i.text.lower() not in {x.text.lower() for x in items}]
    items = items[: cfg.review_limit]
    if items and deps.chat is not None:
        rep.reviews = review(items, candidates=deps.candidates, matcher=deps.matcher,
                             allowed=allowed, chat=deps.chat, stop=stop)
    elif items:
        rep.notes.append(f"{len(items)} wypowiedzi czeka na przegląd (LLM niedostępny)")
    accepted = [r for r in rep.reviews if r.verdict == "accepted"]
    new += [Example(r.intent, r.item.text.rstrip(" .!?…"), "review") for r in accepted]

    # 4. apply
    examples_path = learn / "command-examples.jsonl"
    lexicon_path = learn / "lexicon-boost.yaml"
    seed_texts = {(i, t.strip().lower()) for i, t in load_examples(deps.seed, None)}
    missed = wake_candidates.find(seg_rows, history, owner_sim=cfg.owner_sim,
                                  min_logprob=cfg.whisper_min_logprob)
    rep.wake_candidates = {"new": wake_candidates.add(learn, missed, dry_run=dry_run),
                           "waiting": len(wake_candidates.waiting(learn, heard))}
    if not dry_run:
        snapshot(learn, day, [examples_path, lexicon_path])
        added = merge_examples(examples_path, new, seed_texts, cfg.examples_per_intent, now)
        rep.added = dict(added)
        rep.lexicon_added = merge_lexicon(lexicon_path, [r.sentence for r in accepted],
                                          cfg.lexicon_cap)
        if added and deps.embedder is not None:
            rep.index_size = rebuild_index(state / "command-index", deps.seed,
                                           examples_path, deps.embedder)
        else:
            rep.index_size = len(load_examples(deps.seed, examples_path))
        if deps.wake is not None and deps.wake.enabled:
            rep.wake = harvest(seg_rows, read_audio, deps.wake, cfg.owner_sim,
                               cfg.whisper_min_logprob,
                               unconfirmed={c["clip"] for c in missed})
            if gpu_ok:
                wr = retrain(deps.wake, day, enough_time=enough_time)
                wr.new_positives, wr.new_holdout, wr.new_negatives = (
                    rep.wake.new_positives, rep.wake.new_holdout, rep.wake.new_negatives)
                rep.wake = wr
            else:
                rep.wake.note = "GPU niedostępne — retrening pominięty"
        marker.write_text(json.dumps({"last_run": now.isoformat(),
                                      "remote_offsets": offsets}), encoding="utf-8")
    else:
        have = {(str(r.get("intent")), str(r.get("text", "")).strip().lower())
                for r in _jsonl(examples_path)} | seed_texts
        rep.added = dict(Counter(e.intent for e in {(e.intent, e.text.lower()): e
                                                    for e in new}.values()
                                 if (e.intent, e.text.strip().lower()) not in have))
        rep.index_size = len(load_examples(deps.seed, examples_path))
    return rep
