"""Entrypoint: `python -m blazend.domains.voice_input.adapters.rpi5.asr`.

Real mode wires the on-device voice path: subscribe to `vad.start`/`vad.end`
from `blazend-audio-in`, read the utterance's PCM from the shared-memory ring
(`blazend.domains.voice_input.adapters.rpi5.audio.RingReader`), transcribe it Polish-first
(`blazend.domains.voice_input.adapters.rpi5.asr.engine.Transcriber` → faster-whisper), and publish `asr.final`
for `blazend-nlu`. `--mock` keeps the M1 synthetic behaviour for CI/laptops.
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import logging
import os
import re
import wave
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from blazend.config import load
from blazend.domains.context.adapters.rpi5.memory import data_dir
from blazend.domains.voice_input.adapters.rpi5.asr.wake_log import (
    BELOW_THRESHOLD,
    WAKE_FIRED,
    WAKE_REJECTED,
    record_wake,
)
from blazend.domains.voice_input.adapters.rpi5.audio import RingReader
from blazend.events import Envelope, system_event
from blazend.ipc import Publisher, Subscriber, runtime_dir

log = logging.getLogger("blazend.domains.voice_input.adapters.rpi5.asr")

# Self-harvesting wake negatives: every false wake whose capture window yields no
# command IS a recording of the exact sound that fooled the wake model — save it so
# the next `train-wake.py --neg-dir` retrain learns from every false activation.
# Clips are screened at retrain time, NOT auto-ingested: a real but too-far/too-quiet
# "dżesika" lands in the same branches, and blindly training on it would teach the
# model to reject the user's own distant voice.
# Follows BLAZEN_DATA_DIR's parent on desktop installs (2026-08-23); the Pi
# default is unchanged.
_HARVEST_DIR = (
    Path(os.environ["BLAZEN_DATA_DIR"]).parent / "wake-negatives"
    if os.environ.get("BLAZEN_DATA_DIR")
    else Path("/var/lib/blazen/wake-negatives")
)
# 200 → 600 (2026-12-03): paul filled 200 in under four weeks, so clips were
# evicted before the next retrain could use them.
_HARVEST_KEEP = 600  # newest clips kept; ~160 KB each → ~96 MB cap

# Rolling utterance clips: every SUCCESSFULLY transcribed post-wake window is
# kept briefly (audio + its text in last.json) so a memory command spoken in the
# same breath — "zapamiętaj, że …" — can claim its own recording and store the
# memory as sound + text. Unclaimed clips just age out of the ring; nothing
# leaves the device.
_CLIPS_KEEP = 50

# Wake-like tokens (folded), shared shape with scripts/screen-wake-harvest.py.
# A wake-triggered capture window starts 2 s BEFORE the detection, so a REAL
# wake's transcript contains the wake word (possibly mangled — hence fuzzy
# spellings). A window that transcribes to fluent speech WITHOUT any such
# token is ambient/radio talk that fooled the model — the most valuable kind
# of wake negative, which the empty/notext harvest branches never see
# (radio speech transcribes fine; observed 2026-08-29: a 20-minute storm
# left ONE harvested clip).
_WAKE_LIKE = re.compile(r"(dzesik|dziesik|jessic|jessik|jesik|dzesic|czesik|gesik)")
# Fuzzy fallback for manglings the substring list misses. jessica-ts journal
# 2026-12-01/03: Błazen's "Dżesika, jak sport" came back from whisper-small as
# "Dezika! Ja export!" and "Dreszka Jak sport" — real wakes with no listed
# substring. A token this close to a canonical form counts as the wake word.
_WAKE_CANON = ("dzesika", "jessica")
_WAKE_FUZZY_RATIO = 0.7


# Stock whisper hallucinations on silence/noise — YouTube-outro phrases burned
# into the model (live 2026-08-31 18:15-18:20: "Dziękuje za oglądanie." over
# and over kept a wake-less conversation loop alive for 12+ minutes). Folded
# substring match; a real command never contains these.
_SILENCE_PHRASES = (
    "dziekuje za ogladanie", "dziekuje za obejrzenie", "dziekuje za uwage",
    "napisy stworzone przez", "amara.org", "zapraszam na kolejny",
    "do zobaczenia w kolejnym", "zasubskrybuj", "thanks for watching",
)


def _looks_hallucinated(text: str) -> bool:
    """Whisper repetition loop on noise/silence — seeded by the hotwords list
    (live 2026-08-31 08:44: a follow-up on room noise transcribed to
    "…Kraków" repeated nineteen times). One token dominating a longish
    transcript is a hallucination, not speech. Also matches the model's
    stock silence phrases (_SILENCE_PHRASES)."""
    from audiobook_catalog.text_norm import _fold

    folded = _fold(text)
    if any(p in folded for p in _SILENCE_PHRASES):
        return True
    # Punctuation-stripped tokens: "Dżesika, Dżesika, Dżesika, Dżesika" is
    # {"dżesika,", "dżesika"} when split on whitespace alone and slipped the
    # single-word rule below (paul 2026-12-03 13:35, conf 0.48).
    toks = re.findall(r"\w+", text.lower())
    # ONE word repeated with nothing else is a loop at any length ≥3:
    # "Kraków Kraków Kraków" (conf 0.47, silence, 2026-09-08) slipped the
    # 6-token minimum below and STARTED Radio Kraków via the short-ask gate.
    if len(toks) >= 3 and len(set(toks)) == 1:
        return True
    if len(toks) < 6:
        return False
    counts = sorted((toks.count(t) for t in set(toks)), reverse=True)
    top = counts[0]
    # Two-token alternating loops ("Dżesika, Dwójka," ×27, live 2026-08-30)
    # split the count 50/50, so the single-token share alone misses them.
    top2 = top + (counts[1] if len(counts) > 1 else 0)
    return top >= 5 and (top / len(toks) > 0.5 or top2 / len(toks) > 0.8)


def _wake_like(text: str) -> bool:
    """True if the transcript plausibly contains the wake word."""
    from audiobook_catalog.text_norm import _fold

    folded = _fold(text)
    if _WAKE_LIKE.search(folded):
        return True
    for tok in re.findall(r"\w+", folded):
        if len(tok) < 5:
            continue
        # Polish numerals sit one edit from "dżesika" ("dziesiątki lat temu"
        # passed as a wake word on TV speech, paul 2026-12-18); the explicit
        # "dziesik" spelling is already caught by the regex above.
        if tok.startswith(("dziesia", "dziesie", "dziesio")):
            continue
        for canon in _WAKE_CANON:
            if difflib.SequenceMatcher(None, tok, canon).ratio() >= _WAKE_FUZZY_RATIO:
                return True
    return False


async def _publish_false_wake(pub: Publisher, message: str) -> None:
    """Silent false-wake verdict: the wake model fired, but the transcript
    shows nobody addressed Jessica. Its own code (not ``asr.no_text``) so the
    orchestrator stays quiet — no "Nie zrozumiałam" to a TV, no repeat-to-learn."""
    await pub.publish(
        Envelope(
            topic="error",
            source="blazend-asr",
            data={"code": "asr.false_wake", "message": message},
        )
    )


def _log_wake(env: Envelope, ring: RingReader, outcome: str, reason: str,
              speaker: dict[str, float | bool] | None = None) -> None:
    """One learning event per wake decision (see :mod:`wake_log`), timed by the
    detection's place in the ring, not by when the verdict came."""
    raw = env.data.get("score") if env.topic == "wake.detected" else env.data.get("detail")
    try:
        score = None if raw is None else float(raw)
    except (TypeError, ValueError):
        score = None
    age = ring.write_pos / ring.sample_rate - int(env.ts_ms) / 1000
    record_wake(outcome, reason, score=score, age_s=age, speaker=speaker)


def _write_wav(pcm: np.typing.ArrayLike, sample_rate: int, path: Path) -> None:
    """Write mono 16-bit PCM as a wav file."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(np.asarray(pcm, dtype=np.int16).tobytes())


def _save_false_wake(pcm: np.typing.ArrayLike, sample_rate: int, kind: str,
                     root: Path = _HARVEST_DIR) -> Path | None:
    """Persist a failed capture window as a mono 16-bit wav (best-effort: harvesting
    must never break the voice path). ``kind`` tags WHY it failed — ``empty`` (below
    the level floor: quiet ambient) vs ``notext`` (audio present, whisper found no
    words: TV/coughs, but possibly garbled real speech). Prunes to the newest
    ``_HARVEST_KEEP`` files."""
    try:
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        path = root / f"{stamp}_{kind}.wav"
        _write_wav(pcm, sample_rate, path)
        for stale in sorted(root.glob("*.wav"))[:-_HARVEST_KEEP]:
            stale.unlink(missing_ok=True)
    except OSError as exc:
        log.debug("false-wake harvest failed: %s", exc)
        return None
    return path


def _save_clip(pcm: np.typing.ArrayLike, sample_rate: int, text: str,
               root: Path) -> None:
    """Keep the just-transcribed utterance audio in the rolling clips dir and
    point ``last.json`` at it. The remember tools claim the clip by matching
    ``text`` against the utterance they're storing (a file handshake instead of
    widening the closed asr.final schema). Best-effort — the voice path never
    breaks over a failed clip save."""
    try:
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S%f")
        path = root / f"clip-{stamp}.wav"
        _write_wav(pcm, sample_rate, path)
        marker = {
            "path": str(path),
            "text": text,
            "duration_s": round(len(np.asarray(pcm)) / sample_rate, 1),
            "ts": datetime.now(UTC).isoformat(),
        }
        tmp = root / "last.json.tmp"
        tmp.write_text(json.dumps(marker, ensure_ascii=False), encoding="utf-8")
        tmp.replace(root / "last.json")
        for stale in sorted(root.glob("clip-*.wav"))[:-_CLIPS_KEEP]:
            stale.unlink(missing_ok=True)
    except OSError as exc:
        log.debug("clip save failed: %s", exc)


MOCK_UTTERANCES = [
    ("pl", "która godzina"),
    ("en", "hey blazen what time is it"),
    ("pl", "dziękuję"),
    ("en", "thanks"),
]


async def _mock_loop(pub: Publisher) -> None:
    idx = 0
    while True:
        await asyncio.sleep(30)
        lang, text = MOCK_UTTERANCES[idx % len(MOCK_UTTERANCES)]
        idx += 1
        await pub.publish(
            Envelope(
                topic="asr.final",
                source="blazend-asr",
                data={"language": lang, "text": text, "confidence": 0.91},
            )
        )
        log.info("emit asr.final %s %r", lang, text)


async def _open_ring(path: Path, timeout: float = 30.0) -> RingReader:
    """Wait for the Rust capture unit to create the ring, then open it."""
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        if path.exists():
            try:
                return RingReader(path)
            except (ValueError, OSError):
                pass
        if asyncio.get_event_loop().time() > deadline:
            raise TimeoutError(f"audio ring {path} never appeared")
        await asyncio.sleep(0.2)


async def _connect(sock: Path) -> Subscriber:
    """Connect to the audio-in publisher, retrying until it binds."""
    while True:
        if sock.exists():
            try:
                sub = Subscriber(sock)
                await sub.connect()
                return sub
            except (FileNotFoundError, ConnectionRefusedError, OSError):
                pass
        await asyncio.sleep(0.2)


async def _record_until_silence(
    ring: RingReader,
    *,
    speech_rms: float,
    max_s: float,
    silence_s: float,
    lead_in_s: float,
    start_pos: int | None = None,
    peak_ratio: float = 0.0,
) -> tuple[bool, list[np.ndarray]]:
    """Record from NOW until ``silence_s`` of quiet after speech (hard cap
    ``max_s``; give up after ``lead_in_s`` with no speech). Accumulates
    incrementally — the ring only holds a few seconds. Returns
    ``(heard_speech, chunks)``. Shared by memo dictation and the
    conversation follow-up capture (2026-08-30). ``start_pos`` resumes from
    a ring position the caller already read up to (the wake path's pre-roll),
    so the two pieces join without a gap.

    ``peak_ratio`` (2026-12-21) makes end-of-speech RELATIVE: a tick counts as
    speech only when it reaches ``peak_ratio`` × the loudest tick so far. With
    the TV on (room RMS 400-700) an absolute floor never saw silence — a 1 s
    "Potwierdzam" peaking at ~8000 was recorded for the full 12 s, buried in
    TV speech and voice-ID'd as foreign. 0 keeps the absolute behaviour."""
    sr = ring.sample_rate
    tick_s = 0.2
    chunks: list[np.ndarray] = []
    last = ring.write_pos if start_pos is None else start_pos
    heard = False
    quiet_s = 0.0
    total_s = 0.0
    wall_s = 0.0
    peak = 0.0
    while True:
        await asyncio.sleep(tick_s)
        # Wall-clock bound: total_s advances only with fresh ring frames, so a
        # stalled ring (audio-in died mid-capture) would otherwise spin forever.
        wall_s += tick_s
        if wall_s >= max_s + silence_s + 2.0:
            break
        end = ring.write_pos
        if end > last:
            chunk = np.asarray(ring.read_range(last, end), dtype=np.int16)
            last = end
            chunks.append(chunk)
            total_s += len(chunk) / sr
            arr = chunk.astype(np.float64)
            rms = float(np.sqrt((arr**2).mean())) if len(arr) else 0.0
            if rms >= max(speech_rms, peak_ratio * peak):
                peak = max(peak, rms)
                heard = True
                quiet_s = 0.0
            elif heard:
                quiet_s += len(chunk) / sr
        if heard and quiet_s >= silence_s:
            break
        if total_s >= max_s:
            break
        if not heard and total_s >= lead_in_s:
            break
    return heard, chunks


async def _capture_followup(
    pub: Publisher,
    ring: RingReader,
    transcriber: object,
    lexicon: object | None,
    lex_ratio: float,
    clips_dir: Path,
    *,
    speech_rms: float,
    max_s: float = 12.0,
    silence_s: float = 1.2,
    lead_in_s: float = 5.0,
    min_conf: float = 0.6,
    speaker_id: object | None = None,
    speaker_thr: float = 0.45,
    peak_ratio: float = 0.0,
) -> None:
    """Conversation-mode follow-up (2026-08-30): after Jessica speaks an LLM
    reply the orchestrator opens this window so the user can answer WITHOUT
    the wake word. A caught utterance flows down the normal command path
    (published as ``asr.final``, with the lexicon repair); silence ends the
    exchange with ``asr.followup_empty`` — the orchestrator just closes the
    conversation, no nagging."""
    heard, chunks = await _record_until_silence(
        ring, speech_rms=speech_rms, max_s=max_s, silence_s=silence_s,
        lead_in_s=lead_in_s, peak_ratio=peak_ratio)
    if not heard or not chunks:
        await pub.publish(Envelope(
            topic="error", source="blazend-asr",
            data={"code": "asr.followup_empty", "message": "follow-up window empty"}))
        return
    pcm = np.concatenate(chunks)
    result = await asyncio.to_thread(
        transcriber.transcribe, pcm, ring.sample_rate)  # type: ignore[attr-defined]
    text = result.text
    # An answer to a program's question (2026-12-27) stays verbatim, like a
    # dictation: the lexicon would bend free text towards commands and titles.
    answering = (runtime_dir() / "answer-pending").exists()
    if text and lexicon is not None and not answering:
        text, hits = lexicon.correct(text, fuzzy_ratio=lex_ratio)  # type: ignore[attr-defined]
        if hits:
            log.info("asr corrected (follow-up): %s", "; ".join(hits))
    if not text or _looks_hallucinated(text):
        await pub.publish(Envelope(
            topic="error", source="blazend-asr",
            data={"code": "asr.followup_empty", "message": "no words in follow-up"}))
        return
    # A follow-up continues a conversation WITHOUT a wake word, so it must
    # clear a confidence bar a wake-gated command never needed: room babble
    # that whisper "understood" at conf 0.42-0.55 kept a wake-less loop
    # talking for 12+ minutes (2026-08-31 18:07-18:20, no human in the
    # exchange). Below the bar the conversation just closes; a real user
    # re-opens it with the wake word.
    ringing = (runtime_dir() / "call-pending").exists()
    if ringing:
        # An incoming call is ringing (2026-09-23): the capture exists ONLY
        # to catch "odbierz"/"odrzuć" — lower the confidence bar (short
        # answers score low) and skip the foreign-voice gate below (whoever
        # is in the room may answer; sim collapsed to 0.20 on the live test).
        min_conf *= 0.7
    if result.confidence < min_conf:
        log.info("follow-up below min_conf %.2f: %r (conf=%.2f) — closing",
                 min_conf, text[:60], result.confidence)
        await pub.publish(Envelope(
            topic="error", source="blazend-asr",
            data={"code": "asr.followup_empty",
                  "message": "follow-up below confidence floor"}))
        return
    sp = _speaker_fields(speaker_id, pcm, speaker_thr)
    # A reply to "Zrozumiałam: … Potwierdzasz?" (2026-12-21): the command it
    # confirms already passed the wake word + voice check, and the orchestrator
    # accepts only an exact yes/no here — a one-word answer is too short for
    # speaker-ID (owner's "Potwierdzam" scored 0.39-0.41), so don't gate it.
    confirming = (runtime_dir() / "confirm-pending").exists()
    if sp.get("speaker_owner") is False and not ringing and not confirming:
        # Accidental catch (2026-09-21): the wake-less window heard a CONFIDENT
        # utterance in a voice that is not the owner's — TV/radio/side talk
        # answering nobody. Feeding it to the LLM keeps phantom conversations
        # going; close quietly instead and keep the clip as a harvest negative.
        # No speaker model/profile → sp is {} → trust, as everywhere else.
        log.info("follow-up foreign voice (sim=%.2f): %r — closing",
                 float(sp.get("speaker_sim", 0.0)), text[:60])
        _save_false_wake(pcm, ring.sample_rate, "followup-foreign")
        await pub.publish(Envelope(
            topic="error", source="blazend-asr",
            data={"code": "asr.followup_empty",
                  "message": "foreign voice in follow-up"}))
        return
    _save_clip(pcm, ring.sample_rate, text, clips_dir)
    await pub.publish(Envelope(
        topic="asr.final", source="blazend-asr",
        data={"language": result.language, "text": text,
              "confidence": round(result.confidence, 3), **sp}))
    log.info("asr.final (follow-up) %s %r (conf=%.2f%s)",
             result.language, text, result.confidence,
             f" sim={sp['speaker_sim']:.2f}" if sp else "")


def _speaker_fields(speaker_id: object | None, pcm: np.typing.ArrayLike,
                    threshold: float) -> dict[str, float | bool]:
    """speaker_sim/speaker_owner for an utterance — {} when identification is
    impossible (no model/profile/too short): downstream trusts the voice."""
    sim = _speaker_sim(speaker_id, pcm)
    if sim is None:
        return {}
    return {"speaker_sim": round(sim, 3),
            "speaker_owner": bool(sim >= threshold)}


def _speaker_sim(speaker_id: object | None,
                 pcm: np.typing.ArrayLike) -> float | None:
    """Owner similarity of an utterance, or None when it cannot be told."""
    if speaker_id is None:
        return None
    try:
        sim = speaker_id.similarity(pcm)  # type: ignore[attr-defined]
    except Exception as exc:  # noqa: BLE001 — never break the voice path
        log.debug("speaker id failed: %s", exc)
        return None
    return None if sim is None else float(sim)


@dataclass(frozen=True)
class _GateCfg:
    """Knobs of the post-wake verdict (asr.yaml + speaker-id.yaml)."""

    enabled: bool = True
    max_words: int = 4
    owner_exempt: bool = True
    verify_wake_word: bool = True
    min_final_conf: float = 0.5
    min_final_conf_wake: float = 0.35
    speaker_thr: float = 0.45
    speaker_thr_wake: float = 0.45


@dataclass(frozen=True)
class _WakeVerdict:
    """What to do with one post-wake capture window."""

    action: str  # "final" | "false_wake" | "no_text"
    text: str = ""
    language: str = "pl"
    confidence: float = 0.0
    has_wake: bool = False
    speaker: dict[str, float | bool] = field(default_factory=dict)
    message: str = ""  # error-envelope message
    reason: str = ""  # "low_conf" feeds the repeat-to-learn chain
    why: str = ""  # rejection reason for the wake log
    harvest: str = ""  # wake-negative kind to keep the audio as ("" = none)


# Language switch rescue (2026-12-23). On a bilingual node the recogniser is
# forced to the current language, so the phrase that switches BACK arrives in
# the other one ("mów po polsku" heard by an English decoder is noise). A short
# wake utterance that is unsure, or sounds like a switch, is decoded once more
# in the other language and kept ONLY when that decode is a switch command.
_SWITCH_RE = re.compile(
    r"^(speak|switch to) (polish|english)$"
    r"|^m[óo]w po (polsku|angielsku)$"
    r"|^prze[łl][ąa]cz na (polski|angielski)$")
_SWITCH_HINT = re.compile(
    r"(spik|spic|speak|switch|polish|polisz|english|inglisz|ingli|"
    r"m[óo]w|muf|moof|move|polsk|angielsk|prze[łl][ąa]cz)")
_SWITCH_MAX_WORDS = 6
_SWITCH_UNSURE_CONF = 0.6


def _command_text(text: str) -> str:
    """Lower-cased transcript without punctuation and without wake tokens."""
    words = [w for w in re.sub(r"[^\w\s]", " ", text.lower()).split()
             if not _WAKE_LIKE.search(_fold(w))]
    return " ".join(words)


def _fold(word: str) -> str:
    return word.translate(str.maketrans("ąćęłńóśźż", "acelnoszz"))


def _rescue_language_switch(
    pcm: np.typing.ArrayLike, sample_rate: int, transcriber: object,
    verdict: _WakeVerdict,
) -> _WakeVerdict:
    """Return ``verdict``, or a ``final`` switch command found by decoding the
    same audio in the node's other language (see `_SWITCH_RE`)."""
    from blazend.domains.voice_input.adapters.rpi5.asr.engine import (
        SUPPORTED_LANGUAGES,
        runtime_language,
    )
    current = runtime_language()
    if current is None or verdict.action not in ("final", "no_text") or not verdict.text:
        return verdict
    cmd = _command_text(verdict.text)
    if not cmd or len(cmd.split()) > _SWITCH_MAX_WORDS or _SWITCH_RE.search(cmd):
        return verdict
    unsure = verdict.action == "no_text" or verdict.confidence < _SWITCH_UNSURE_CONF
    if not (unsure or _SWITCH_HINT.search(cmd)):
        return verdict
    other = next(c for c in SUPPORTED_LANGUAGES if c != current)
    alt = transcriber.transcribe(  # type: ignore[attr-defined]
        pcm, sample_rate, language=other)
    alt_cmd = _command_text(alt.text)
    has_wake = verdict.has_wake or bool(_WAKE_LIKE.search(_fold(alt.text.lower())))
    if not has_wake or not _SWITCH_RE.search(alt_cmd):
        return verdict
    log.info("asr: %r re-decoded in %s → language switch %r", verdict.text[:60],
             other, alt.text)
    return _WakeVerdict("final", text=alt.text, language=other,
                        confidence=max(alt.confidence, _SWITCH_UNSURE_CONF),
                        has_wake=True, speaker=verdict.speaker)


def _judge_wake_window(
    pcm: np.typing.ArrayLike,
    sample_rate: int,
    transcriber: object,
    speaker_id: object | None,
    cfg: _GateCfg,
) -> _WakeVerdict:
    """Transcribe a post-wake window and decide: a command for the NLU
    (``final``), a silent false wake, or a spoken not-understood (``no_text``).

    Blocking (whisper) — run it in a thread. Rules, each from paul's journal
    03-20.12 (377 wakes, ~all TV; the one real command failed twice):

    * a repetition loop that carries the wake word is the hotwords bias
      choking on a real command → one UNBIASED re-decode before giving up;
    * a long transcript with the wake word in a voice that is not clearly
      the owner's must keep its wake word in an unbiased decode, else the
      bias wrote "Dżesika" onto TV speech (4/4 such cases);
    * the window now always holds the 2 s before the detection, so fluent
      speech without the wake word is not addressed to Jessica — silent,
      also for the owner unless ``owner_exempt`` (5/5 owner cases were side
      talk); unsure wake-less speech in a foreign voice is silent too;
    * a transcript WITH the wake word is judged against the laxer
      ``speaker_thr_wake`` — the owner's real commands score 0.41-0.71, the
      strict threshold alone dropped half of them as "foreign".
    """
    result = transcriber.transcribe(pcm, sample_rate)  # type: ignore[attr-defined]
    text = result.text
    if not text:
        return _WakeVerdict("no_text", message="no speech recognised",
                            harvest="notext", why="no_words")
    has_wake = _wake_like(text)
    loop = _looks_hallucinated(text)
    if loop and has_wake and cfg.verify_wake_word:
        retry = transcriber.transcribe(  # type: ignore[attr-defined]
            pcm, sample_rate, unbiased=True)
        if retry.text and not _looks_hallucinated(retry.text):
            log.info("asr: loop %r re-decoded unbiased → %r",
                     text[:40], retry.text[:60])
            result, text, loop = retry, retry.text, False
            has_wake = _wake_like(text)
    if loop:
        if cfg.enabled and not has_wake:
            # Whisper decoding noise after a false wake ("Kraków" ×N).
            log.info("asr: false wake — hallucination without wake word %r",
                     text[:60])
            return _WakeVerdict("false_wake", text=text, harvest="notext",
                                message="hallucination without wake word",
                                why="hallucination")
        # The window holds a REAL wake word: ask again, no harvest.
        log.info("asr: hallucinated transcript dropped %r", text[:80])
        return _WakeVerdict("no_text", text=text, has_wake=has_wake,
                            message="hallucinated transcript", why="hallucination")
    words = len(re.findall(r"\w+", text))
    sim = _speaker_sim(speaker_id, pcm)
    strict_owner = None if sim is None else sim >= cfg.speaker_thr
    if (cfg.verify_wake_word and has_wake and words > cfg.max_words
            and strict_owner is False):
        retry = transcriber.transcribe(  # type: ignore[attr-defined]
            pcm, sample_rate, unbiased=True)
        if not (retry.text and _wake_like(retry.text)):
            log.info("asr: wake word in %r did not survive the unbiased "
                     "decode %r — hotword hallucination", text[:40],
                     retry.text[:40])
            has_wake = False
            if retry.text and not _looks_hallucinated(retry.text):
                result, text = retry, retry.text
                words = len(re.findall(r"\w+", text))
    owner = (strict_owner if sim is None or not has_wake
             else sim >= cfg.speaker_thr_wake)
    sp: dict[str, float | bool] = (
        {} if sim is None or owner is None
        else {"speaker_sim": round(sim, 3), "speaker_owner": bool(owner)})
    if (cfg.enabled and not has_wake and words > cfg.max_words
            and (owner is not True or not cfg.owner_exempt)):
        log.info("asr: false wake — %d words, no wake word%s: %r", words,
                 "" if owner is True else ", not the owner", text[:60])
        return _WakeVerdict("false_wake", text=text, speaker=sp,
                            harvest="speech",
                            message="speech without wake word", why="no_wake_word")
    floor = cfg.min_final_conf_wake if has_wake else cfg.min_final_conf
    if result.confidence < floor:
        if cfg.enabled and not has_wake and owner is False:
            log.info("asr: false wake — unsure wake-less speech, not the "
                     "owner: %r (conf=%.2f)", text[:60], result.confidence)
            return _WakeVerdict("false_wake", text=text, speaker=sp,
                                harvest="speech",
                                message="low-confidence speech without wake word",
                                why="no_wake_word")
        # Whisper this unsure is decoding noise, not a command — observed
        # garbage sat at 0.31-0.49 while real commands score 0.6+. Acting
        # on it is how "Kraków ×3" (conf 0.47) started a radio in a silent
        # room. The orchestrator's not-understood cue asks to repeat.
        log.info("asr: final below min conf %.2f dropped %r (conf=%.2f)",
                 floor, text[:60], result.confidence)
        return _WakeVerdict("no_text", text=text, has_wake=has_wake,
                            speaker=sp, reason="low_conf", why="low_confidence",
                            message="transcript below confidence floor")
    if has_wake and result.confidence < cfg.min_final_conf:
        log.info("asr: low-conf transcript kept — wake word present (conf=%.2f)",
                 result.confidence)
    return _WakeVerdict(
        "final", text=text, language=result.language,
        confidence=result.confidence, has_wake=has_wake, speaker=sp,
        # Speech with no wake-like token stays a candidate wake negative
        # (screened at retrain, not auto-ingested).
        harvest="" if has_wake else "speech")


# Wake-less STOP phrases (folded): single tokens matched exactly, multi-word
# matched as a phrase. Deliberately unambiguous — anything else spoken over a
# stream is DISCARDED by _check_stop, never routed.
_STOP_TOKENS = ("stop", "przestan", "dosc", "cisza", "koniec", "pauza",
                # NFKD folding strips combining diacritics but ł is its own
                # letter — "wyłącz" folds to "wyłacz", so both spellings are
                # needed (the bare-l form covers whisper writing plain l).
                "wylacz", "wyłacz",
                # "rozłącz" (2026-10-10): hang up an intercom call by voice —
                # the supervisor turns it into a hang-up while a call is
                # active, an ordinary stop otherwise.
                "rozlacz", "rozłacz", "rozlaczam", "rozłaczam",
                # EN asset parity (docs/13): retained though runtime is PL-only.
                "quiet", "silence", "enough")
_STOP_PHRASES = ("zamknij sie", "shut up", "be quiet", "hang up")


async def _check_stop(
    pub: Publisher,
    ring: RingReader,
    transcriber: object,
    *,
    span_s: float = 4.0,
    min_conf: float = 0.5,
) -> None:
    """Wake-less stop check (2026-09-08): while Jessica plays a stream or speaks
    a long reply the wake word is unreliable — the Jabra DSP attenuates the mic
    and "Dżesika, stop!" scored below even the near-miss band, leaving the user
    UNABLE to stop the radio by voice. The orchestrator arms this on any short
    VAD utterance during her own activity; the last few seconds are transcribed
    and ONLY a short, confident, unambiguous stop phrase acts (published as a
    canonical "stop" command). Everything else — room talk, radio leak-through,
    her own voice — is silently discarded: no chat fallback, no reply."""
    import re

    from audiobook_catalog.text_norm import _fold

    end = ring.write_pos
    pcm = np.asarray(
        ring.read_range(max(0, end - int(span_s * ring.sample_rate)), end),
        dtype=np.int16,
    )
    if len(pcm) < ring.sample_rate // 2:
        return
    result = await asyncio.to_thread(
        transcriber.transcribe, pcm, ring.sample_rate)  # type: ignore[attr-defined]
    text = (result.text or "").strip()
    if not text or result.confidence < min_conf or _looks_hallucinated(text):
        return
    toks = re.sub(r"[^\w\s]", " ", _fold(text)).split()
    if not toks or len(toks) > 6:  # a stop order is short; babble is not
        return
    joined = " ".join(toks)
    if not (any(t in _STOP_TOKENS for t in toks)
            or any(p in joined for p in _STOP_PHRASES)):
        log.info("stop check: no stop phrase in %r — ignored", text[:60])
        return
    log.info("stop check HIT %r (conf=%.2f) — routing canonical stop",
             text[:60], result.confidence)
    await pub.publish(Envelope(
        topic="asr.final", source="blazend-asr",
        data={"language": result.language, "text": "stop",
              "confidence": round(result.confidence, 3)}))


async def _capture_memo(
    pub: Publisher,
    ring: RingReader,
    transcriber: object,
    *,
    speech_rms: float,
    max_s: float = 60.0,
    silence_s: float = 1.5,
    lead_in_s: float = 8.0,
) -> None:
    """Dictation capture for a voice memo: record from NOW until ``silence_s``
    of quiet after speech was heard (hard cap ``max_s``; abort if nothing is
    said within ``lead_in_s``), transcribe the SAME pcm, persist the wav next
    to memory.json and publish ``system.event kind=memo_recorded``.

    The ring holds only a few seconds, so audio is accumulated incrementally —
    reading the whole minute at the end would find it overwritten."""
    sr = ring.sample_rate
    heard, chunks = await _record_until_silence(
        ring, speech_rms=speech_rms, max_s=max_s, silence_s=silence_s,
        lead_in_s=lead_in_s)
    if not heard or not chunks:
        log.info("memo capture: no speech within %.0fs — aborting", lead_in_s)
        # Distinct code: the orchestrator answers with a memo-specific retry
        # prompt, not the generic empty-capture "Słucham?".
        await pub.publish(Envelope(
            topic="error", source="blazend-asr",
            data={"code": "asr.memo_empty", "message": "memo capture empty"}))
        return
    pcm = np.concatenate(chunks)
    duration_s = len(pcm) / sr
    result = await asyncio.to_thread(transcriber.transcribe, pcm, sr)  # type: ignore[attr-defined]
    try:
        memos = data_dir() / "voice_notes"
        memos.mkdir(parents=True, exist_ok=True)
        path = memos / f"memo-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}.wav"
        _write_wav(pcm, sr, path)
    except OSError as exc:
        log.warning("memo wav save failed: %s", exc)
        await pub.publish(Envelope(
            topic="error", source="blazend-asr",
            data={"code": "asr.memo_save_failed", "message": str(exc)}))
        return
    await pub.publish(Envelope(
        topic="system.event", source="blazend-asr",
        data={
            "kind": "memo_recorded",
            "audio_path": str(path),
            "transcript": result.text,
            "language": result.language or "pl",
            "duration_s": round(duration_s, 1),
            "confidence": round(result.confidence, 3),
        }))
    log.info("memo recorded %.1fs → %s (%r)", duration_s, path.name, result.text[:60])


async def _real_loop(pub: Publisher) -> None:
    from blazend.domains.voice_input.adapters.rpi5.asr.engine import Transcriber
    from blazend.domains.voice_input.adapters.rpi5.asr.lexicon import get_lexicon

    rt = runtime_dir()
    ring = await _open_ring(rt / "audio-ring.shm")
    cap_s = float(load("wake-word").get("capture_window_s", 4.5))
    # Noise-floor gate for the post-wake window. TWO floors: idle (no stream) uses
    # the high floor — a clear command is ~400+, ambient false wakes ~100-200, so
    # this drops hallucination-bait when nothing is playing. While a stream plays
    # (speaker-busy marker) the Jabra's DSP attenuates the mic, so a command spoken
    # over the (ducked) radio lands at only ~50-120 — use the low floor so real
    # commands aren't dropped.
    _cfg = load("asr")
    min_rms = float(_cfg.get("min_capture_rms", 200.0))
    min_rms_playing = float(_cfg.get("min_capture_rms_playing", 40.0))
    memo_cfg = _cfg.get("memo_capture", {}) or {}
    fu_cfg = _cfg.get("followup_capture", {}) or {}
    endpoint_peak_ratio = float(_cfg.get("endpoint_peak_ratio", 0.0))
    # Post-ASR lexicon repair (asr.yaml `lexicon:`): fuzzy-match transcript
    # spans against the domain vocabulary (commands, stations, titles) so one
    # whisper slip ("Top!" for "stop!") doesn't kill the command. Commands
    # only — memo dictation stays verbatim.
    lex_correct = bool(_cfg.get("lexicon.correct", True))
    lex_ratio = float(_cfg.get("lexicon.fuzzy_ratio", 0.78))
    min_final_conf = float(_cfg.get("min_final_conf", 0.5))
    # A transcript that CONTAINS the wake word is addressed to Jessica, so it
    # earns a lower floor: jessica-ts dropped three real "Dżesika, jak sport"
    # in a row at 0.35-0.42 (2026-12-01/03). Never above the main floor.
    min_final_conf_wake = min(
        min_final_conf, float(_cfg.get("min_final_conf_wake", 0.35)))
    # Wake gate (2026-12-03): the capture window starts 2 s BEFORE the
    # detection, so a real wake's transcript carries the wake word. Fluent
    # speech without it is TV/room talk that fooled the wake model — paul's
    # journal 14.11-03.12 had 182 wakes, ~6 real. Dropped SILENTLY unless
    # short (a clipped real command) or in the owner's voice.
    gate_cfg = _cfg.get("wake_gate", {}) or {}
    gate_on = bool(gate_cfg.get("enabled", True))
    gate_max_words = int(gate_cfg.get("max_words", 4))
    lexicon = get_lexicon() if lex_correct else None
    harvest = bool(load("wake-word").get("harvest_false_wakes", True))
    speaker_busy = rt / "speaker-busy"
    memo_marker = rt / "memo-capture"
    memo_marker.unlink(missing_ok=True)  # stale marker from a crash mid-memo
    followup_marker = rt / "followup-capture"
    followup_marker.unlink(missing_ok=True)
    followup_hot_marker = rt / "followup-capture-hot"
    followup_hot_marker.unlink(missing_ok=True)
    stopcheck_marker = rt / "stopcheck-capture"
    stopcheck_marker.unlink(missing_ok=True)
    clips_dir = data_dir() / "clips"
    transcriber = Transcriber()
    # Speaker-ID (2026-09-08): stamp every command/follow-up with how much it
    # sounds like the OWNER. Soft: no model/profile → no fields → downstream
    # trusts every voice. Enrollment (re)builds on the speaker-enroll marker
    # (touched by the orchestrator when voice training completes) and at
    # startup when a profile is missing but training recordings exist.
    from blazend.domains.voice_input.adapters.rpi5.asr.speaker import SpeakerId

    speaker_id = SpeakerId()
    speaker_thr = float(load("speaker-id").get("threshold", 0.45))
    # Laxer owner threshold for a transcript that carries the wake word
    # (speaker-id.yaml threshold_wake; defaults to the strict one).
    judge_cfg = _GateCfg(
        enabled=gate_on, max_words=gate_max_words,
        owner_exempt=bool(gate_cfg.get("owner_exempt", True)),
        verify_wake_word=bool(gate_cfg.get("verify_wake_word", True)),
        min_final_conf=min_final_conf, min_final_conf_wake=min_final_conf_wake,
        speaker_thr=speaker_thr,
        speaker_thr_wake=min(speaker_thr, float(
            load("speaker-id").get("threshold_wake", speaker_thr))),
    )
    enroll_marker = rt / "speaker-enroll"
    enroll_marker.unlink(missing_ok=True)
    train_dir = (Path(os.environ["BLAZEN_DATA_DIR"]).parent / "voice-training"
                 if os.environ.get("BLAZEN_DATA_DIR")
                 else Path("/var/lib/blazen/voice-training"))

    async def _enroll() -> None:
        n = await asyncio.to_thread(speaker_id.enroll_dir, train_dir)
        log.info("speaker enrollment: %d embeddings from %s", n, train_dir)

    if not speaker_id.available and train_dir.is_dir():
        asyncio.create_task(_enroll())
    log.info("asr real path: model=%s ring=%dHz fixed-window=%.1fs",
             transcriber.model, ring.sample_rate, cap_s)

    sub = await _connect(rt / "wake.sock")
    log.info("subscribed to wake.detected on wake.sock (fixed-window capture)")

    async def _idle_unload() -> None:
        # Power saving (asr.yaml unload_after_s > 0, GPU desktops): drop the
        # idle model so the card can sleep; the next wake reloads it.
        while True:
            await asyncio.sleep(30)
            try:
                if transcriber.maybe_unload():
                    log.info("asr model unloaded after %.0fs idle (power saving)",
                             transcriber.unload_after_s)
            except Exception:  # noqa: BLE001 — power saving must never kill ASR
                log.exception("idle unload failed")

    if getattr(transcriber, "unload_after_s", 0) > 0:
        asyncio.create_task(_idle_unload())

    # Capture a FIXED window straight from the ring after the wake word — NOT the
    # energy VAD, which fragments quiet short utterances on this mic (it brackets
    # a transient + silence and whisper then finds no speech). The wake ts_ms is
    # the ring write_pos at detection (last_pos*1000/SR in blazend-wake); the
    # spoken command follows it. Wait for the window to fill, then transcribe
    # [wake_pos, wake_pos + capture_window]. Documented design: wake-word.yaml
    # `capture_window_s` + voice/runner.py. (Ring must hold >= capture_window_s.)
    #
    # The wake wait is raced against the orchestrator's `memo-capture` marker:
    # touching it switches this loop into one dictation capture (a voice memo,
    # up to memo_capture.max_s, silence-terminated) and back.
    while True:
        env: Envelope | None = None
        got_frame = True
        try:
            env = await asyncio.wait_for(sub.next(), timeout=0.2)
        except TimeoutError:
            got_frame = False  # just a poll tick
        if env is not None and (env.topic, env.data.get("kind")) == (
                "system.event", "wake_near_miss"):
            _log_wake(env, ring, WAKE_REJECTED, BELOW_THRESHOLD)
        if env is not None and env.topic == "wake.detected" and any(
                m.exists() for m in (followup_marker, followup_hot_marker, enroll_marker,
                                     stopcheck_marker, memo_marker)):
            # Another capture is due now; the branches below drop this wake.
            _log_wake(env, ring, WAKE_REJECTED, "other_capture")
        if followup_marker.exists() or followup_hot_marker.exists():
            # HOT variant (2026-09-08): the LLM reply awaits an answer — the
            # user IS about to speak, so capture more sensitively: longer
            # lead-in, lower confidence floor.
            hot = followup_hot_marker.exists()
            followup_marker.unlink(missing_ok=True)
            followup_hot_marker.unlink(missing_ok=True)
            base_lead = float(fu_cfg.get("lead_in_s", 5.0))
            base_conf = float(fu_cfg.get("min_conf", 0.6))
            await _capture_followup(
                pub, ring, transcriber, lexicon, lex_ratio, clips_dir,
                # The reply just finished playing and the stream (if any) is
                # ducked — the playing floor is the right speech threshold.
                speech_rms=min_rms_playing if speaker_busy.exists() else min_rms,
                max_s=float(fu_cfg.get("max_s", 12.0)),
                silence_s=float(fu_cfg.get("silence_s", 1.2)),
                lead_in_s=base_lead + 2.0 if hot else base_lead,
                min_conf=max(0.0, base_conf - 0.1) if hot else base_conf,
                speaker_id=speaker_id, speaker_thr=speaker_thr,
                peak_ratio=endpoint_peak_ratio,
            )
            continue
        if enroll_marker.exists():
            enroll_marker.unlink(missing_ok=True)
            await _enroll()
            continue
        if stopcheck_marker.exists():
            stopcheck_marker.unlink(missing_ok=True)
            await _check_stop(pub, ring, transcriber)
            continue
        if memo_marker.exists():
            memo_marker.unlink(missing_ok=True)
            await _capture_memo(
                pub, ring, transcriber,
                # The user dictates deliberately (close mic, ducked speaker) —
                # the idle command floor is the right speech threshold.
                speech_rms=min_rms,
                max_s=float(memo_cfg.get("max_s", 60.0)),
                silence_s=float(memo_cfg.get("silence_s", 1.5)),
                lead_in_s=float(memo_cfg.get("lead_in_s", 8.0)),
            )
            continue
        if not got_frame:
            continue
        if env is None:
            # blazend-wake restarted (its socket rebound) → EOF on the
            # subscription. RECONNECT instead of exiting: a clean exit left
            # the ASR dead after a lone wake restart — exit 0 means
            # Restart=on-failure never revives it (same bug as the brain's
            # NLU subscription, fixed 2026-08-29/30).
            await sub.close()
            sub = await _connect(rt / "wake.sock")
            log.info("asr re-subscribed to wake.detected (wake restarted)")
            continue
        if env.topic != "wake.detected":
            continue
        # Ignore wakes that fire while Jessica is speaking her own reply: the TTS
        # loops from the Jabra speaker into its mic and false-triggers the wake,
        # which would capture Jessica's own voice → endless self-reply loop. The
        # orchestrator sets `speaking` only for the TTS window (NOT for radio), so
        # voice control of a playing stream still works.
        if (rt / "speaking").exists():
            log.info("asr: ignoring wake during self-speech (TTS echo)")
            _log_wake(env, ring, WAKE_REJECTED, "self_speech")
            continue
        wake_pos = int(env.ts_ms) * ring.sample_rate // 1000
        # Skip stale wakes (ASR backed up under a burst): if the window start is
        # already older than the ring holds, its audio is gone.
        pre = 2 * ring.sample_rate  # a bit before the reported wake position
        if ring.write_pos - (wake_pos - pre) > ring.capacity:
            log.warning("asr: dropping stale wake (ring overwritten; backlog)")
            _log_wake(env, ring, WAKE_REJECTED, "stale")
            continue
        # Wait for the command to be spoken after the wake word, then read from
        # just-before-wake up to the CURRENT write head — so the window contains
        # the command regardless of the pause length or the wake's report latency.
        # Track the ring until speech-then-silence instead of a fixed sleep
        # (2026-08-31): the correct flow is word → chime → command, and after
        # ~1 s of chime wait a fixed 3 s window cut longer commands mid-word —
        # "włącz trójkę" lost its tail and the truncated audio fed a whisper
        # repetition loop. A silent window still falls through after lead_in_s
        # (same worst case as the old sleep); a short command now transcribes
        # SOONER (silence ends the wait early).
        # 0.5 s settle first: detection fires near the END of the wake word,
        # but its trailing syllable would count as "speech" and the chime
        # pause as its "silence", closing the window before the command.
        #
        # The window is ACCUMULATED, not re-read at the end (2026-12-20): the
        # ring holds 6 s, so re-reading after a slow or long command returned
        # only the last 5 s — the wake word itself was gone ("Dżesika … puść
        # Trójkę" arrived as bare "Puszcz Trójka"), the wake gate judged
        # windows that never held the trigger, and harvested negatives lacked
        # the very sound that fooled the wake model. Take the pre-roll now,
        # while it is still in the ring, and append what follows.
        await asyncio.sleep(0.5)
        mark = ring.write_pos
        begin = max(wake_pos - pre, mark - ring.capacity + ring.sample_rate, 0)
        head = np.asarray(ring.read_range(begin, mark), dtype=np.int16)
        cmd_heard, tail = await _record_until_silence(
            ring,
            speech_rms=min_rms_playing if speaker_busy.exists() else min_rms,
            max_s=cap_s, silence_s=1.0, lead_in_s=3.0, start_pos=mark,
            peak_ratio=endpoint_peak_ratio)
        pcm = np.concatenate([head, *tail])
        if not cmd_heard:
            # Wake word with NO command after it: transcribing the window
            # would hand whisper just the wake word's tail ("zika"), which
            # then rode the chat fallback into an LLM greeting. Say so
            # instead — the orchestrator prompts "Słucham?" on this code.
            log.info("asr: no command after wake — prompting instead of transcribing")
            _log_wake(env, ring, WAKE_FIRED, "no_command")  # she answers "Słucham?"
            # Keep the audio: it holds whatever fired the wake model (a real
            # bare "Dżesika" or a room transient) — evidence for the retrain
            # screening, which until now had none for this case.
            if harvest and (saved := _save_false_wake(pcm, ring.sample_rate, "nocmd")):
                log.info("harvested no-command wake clip %s", saved.name)
            await pub.publish(
                Envelope(
                    topic="error",
                    source="blazend-asr",
                    data={"code": "asr.no_speech", "message": "no command after wake"},
                )
            )
            continue
        if len(pcm) < ring.sample_rate // 2:  # < 0.5 s captured — nothing to do
            _log_wake(env, ring, WAKE_REJECTED, "too_short")
            continue
        # Capture level: gate on the PEAK over ~200 ms frames, not the whole-window
        # average. A short command ("ciszej"/"stop"/"inny") is ~0.4 s of speech in a
        # ~3 s window, so its average is low (~120) even though the word peaks loud
        # (~600+); the old average gate dropped it as a false wake. A true false wake
        # (uniform ambient / the mic's noise floor) stays low in EVERY frame (peak
        # ~100-150), so peak still rejects it. Averages logged for calibration.
        arr = np.asarray(pcm, dtype=np.float64)
        rms = float(np.sqrt((arr ** 2).mean())) if len(arr) else 0.0
        frame = max(1, ring.sample_rate // 5)  # 200 ms
        peak = 0.0
        for i in range(0, len(arr) - frame + 1, frame):
            peak = max(peak, float(np.sqrt((arr[i : i + frame] ** 2).mean())))
        peak = max(peak, rms)  # short-window guard: never below the whole-window RMS
        log.info("fixed-window read %.1fs rms=%.0f peak=%.0f", len(pcm) / ring.sample_rate, rms, peak)
        # Noise-floor gate (lower while a stream plays → the Jabra ducks the mic).
        floor = min_rms_playing if speaker_busy.exists() else min_rms
        if peak < floor:
            log.info("fixed-window peak=%.0f below floor %.0f — dropping (false wake)", peak, floor)
            _log_wake(env, ring, WAKE_REJECTED, "too_quiet")
            if harvest and (saved := _save_false_wake(pcm, ring.sample_rate, "empty")):
                log.info("harvested false-wake clip %s", saved.name)
            # Wake fired but the window came back empty — no command spoken (or too
            # quiet/far to clear the floor). Signal it so the orchestrator can prompt
            # "Słucham?" rather than leave a blind user in silence. Distinct from
            # asr.no_text (there WAS speech-level audio, but no words were recognised).
            await pub.publish(
                Envelope(
                    topic="error",
                    source="blazend-asr",
                    data={"code": "asr.no_speech", "message": "capture window empty"},
                )
            )
            continue
        verdict = await asyncio.to_thread(
            _judge_wake_window, pcm, ring.sample_rate, transcriber,
            speaker_id, judge_cfg)
        verdict = await asyncio.to_thread(
            _rescue_language_switch, pcm, ring.sample_rate, transcriber, verdict)
        if verdict.action == "final":
            _log_wake(env, ring, WAKE_FIRED, "command", verdict.speaker)
        else:
            _log_wake(env, ring, WAKE_REJECTED, verdict.why, verdict.speaker)
        if harvest and verdict.harvest and verdict.action != "final":
            if saved := _save_false_wake(pcm, ring.sample_rate, verdict.harvest):
                log.info("harvested false-wake clip %s", saved.name)
        if verdict.action == "false_wake":
            await _publish_false_wake(pub, verdict.message)
            continue
        if verdict.action == "no_text":
            if not verdict.text:
                # Passed the level gate but whisper found no words (too
                # quiet/garbled, or a non-speech peak like a cough). Log it —
                # otherwise the trace goes silent after "read".
                log.info("asr: no speech recognised (whisper empty) — rms=%.0f peak=%.0f",
                         rms, peak)
            data = {"code": "asr.no_text", "message": verdict.message}
            if verdict.reason:
                # real speech, garbled — repeat-to-learn counts THIS kind of
                # miss (noise/hallucination drops don't ask an empty room to
                # repeat itself, 2026-09-21)
                data["reason"] = verdict.reason
            await pub.publish(Envelope(topic="error", source="blazend-asr", data=data))
            continue
        text = verdict.text
        sp = verdict.speaker
        # The lexicon holds Polish vocabulary: leave an English transcript alone.
        if lexicon is not None and verdict.language == "pl":
            text, hits = lexicon.correct(text, fuzzy_ratio=lex_ratio)
            if hits:
                log.info("asr corrected: %s", "; ".join(hits))
        # Keep the utterance audio briefly claimable: "zapamiętaj, że …"
        # stores the memory as sound + text by picking this clip up.
        _save_clip(pcm, ring.sample_rate, text, clips_dir)
        await pub.publish(
            Envelope(
                topic="asr.final",
                source="blazend-asr",
                data={
                    "language": verdict.language,
                    "text": text,
                    "confidence": round(verdict.confidence, 3),
                    **sp,
                },
            )
        )
        log.info(
            "asr.final %s %r (conf=%.2f%s)", verdict.language, text,
            verdict.confidence,
            f" sim={sp['speaker_sim']:.2f} owner={sp['speaker_owner']}"
            if sp else "",
        )
        # Speech-kind harvest: publishing above is UNCHANGED — this only
        # keeps the audio of a speech window with no wake-like token for
        # the next `train-wake.py --neg-dir` retrain (screened there, not
        # auto-ingested: a mis-transcribed real command stays a suspect).
        if harvest and verdict.harvest:
            if saved := _save_false_wake(pcm, ring.sample_rate, verdict.harvest):
                log.info("harvested speech false-wake clip %s", saved.name)

async def run(mock: bool) -> None:
    """Bind asr.sock; mock emits synthetic finals, real transcribes the mic."""
    pub = Publisher(runtime_dir() / "asr.sock")
    await pub.bind()
    log.info("asr online at %s", pub._socket_path)  # noqa: SLF001
    await pub.publish(system_event(source="blazend-asr", kind="ready"))
    if mock:
        await _mock_loop(pub)
    else:
        await _real_loop(pub)


def main() -> None:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(prog="blazend-asr")
    parser.add_argument("--mock", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    asyncio.run(run(args.mock))


if __name__ == "__main__":
    main()
