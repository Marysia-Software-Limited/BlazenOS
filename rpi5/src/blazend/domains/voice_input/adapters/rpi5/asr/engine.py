"""ASR engine — faster-whisper wrapper with **Polish-first** language handling.

The appliance speaks Polish first, English co-equal (see `docs/13-LANGUAGES.md`);
the `asr.final` wire enum is exactly ``{"pl", "en"}``. This module turns a slice
of mono 16 kHz PCM into a `Transcript`, forcing the detected language into that
enum with Polish as the tie-break/default.

`faster_whisper` is imported lazily (only when a real backend is built) so unit
tests and `make test-fast` stay offline and fast — tests inject a fake
`WhisperBackend`. Model selection comes from `configs/asr.yaml` (`active`,
overridable by ``BLAZEN_ASR_MODEL``; this 8 GB Pi defaults to `small`).
"""

from __future__ import annotations

import gc
import logging
import math
import os
import time
from dataclasses import dataclass
from typing import Protocol

import numpy as np
import numpy.typing as npt

from blazend.config import load
from blazend.ipc import runtime_dir

# The `asr.final` language enum. Polish leads (Polish-first).
SUPPORTED_LANGUAGES = ("pl", "en")


def _whisper_url_from_mesh() -> str:
    """paul's remote GPU whisper endpoint from the mesh registry (the "where"), or
    "" so the caller falls back to env/config. Uses only a DEPLOYED registry
    ($BLAZEN_MESH or /etc/blazen/mesh.yaml), never the dev repo copy — keeps tests
    hermetic. Never a hard dependency — local faster-whisper always covers."""
    if not (os.environ.get("BLAZEN_MESH") or os.path.exists("/etc/blazen/mesh.yaml")):
        return ""
    try:
        from mesh_registry import Mesh  # noqa: PLC0415

        res = Mesh.load().resource("asr", "whisper-remote")
        return (res.url or "") if res else ""
    except Exception:  # noqa: BLE001 — no mesh → env/config fallback
        return ""


@dataclass(frozen=True)
class Transcript:
    """One utterance result, shaped for the `asr.final` event."""

    language: str  # "pl" | "en"
    text: str
    confidence: float  # [0, 1]


@dataclass(frozen=True)
class BackendResult:
    """Raw output from a Whisper backend, before Polish-first coercion."""

    language: str  # detected or forced language code (may be e.g. "de")
    text: str
    avg_logprob: float  # mean per-segment avg_logprob (Whisper); ~0 is confident


def runtime_language() -> str | None:
    """The language the orchestrator currently speaks and listens in, or None.

    A bilingual node (system.yaml ``languages.enabled`` with more than one
    entry) keeps ``<runtime>/language`` holding ``pl`` or ``en``; a voice
    switch ("speak English" / "mów po polsku") rewrites it. Absent on a
    single-language node, where ``asr.yaml language`` alone decides."""
    try:
        code = (runtime_dir() / "language").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return code if code in SUPPORTED_LANGUAGES else None


class WhisperBackend(Protocol):
    """Minimal seam over faster-whisper so tests can inject a fake."""

    def run(
        self, pcm: npt.NDArray[np.float32], language: str | None, *,
        unbiased: bool = False,
    ) -> BackendResult: ...


def coerce_language(detected: str) -> str:
    """Force any detected language into the `{pl, en}` enum, **Polish-first**:
    English maps to ``en``; Polish and everything else (and the empty/ambiguous
    case) map to ``pl``."""
    code = (detected or "").lower()
    if code.startswith("en"):
        return "en"
    return "pl"


def confidence_from_logprob(avg_logprob: float) -> float:
    """Map a Whisper mean ``avg_logprob`` (log-probability, ≤ 0) to ``[0, 1]``."""
    return float(min(1.0, max(0.0, math.exp(avg_logprob))))


def _to_float32(pcm: npt.NDArray[np.int16] | npt.NDArray[np.float32]) -> npt.NDArray[np.float32]:
    if pcm.dtype == np.float32:
        f = pcm.astype(np.float32, copy=False)
    else:
        f = pcm.astype(np.float32) / 32768.0
    # Peak-normalize quiet captures. The Jabra→audio-in→ring path reaches whisper
    # at roughly -30 dBFS (the mic has no AGC and the 180 Hz high-pass trims more
    # low-end energy), far below the level whisper-small expects — which drove
    # misreads and prompt-word hallucinations ("Zatrzymaj") on the radio command.
    # Scale real speech up to ~-1 dBFS; leave near-silence (peak < ~-40 dBFS)
    # untouched so we don't amplify the noise floor into garbage whisper "hears".
    peak = float(np.max(np.abs(f))) if f.size else 0.0
    if peak > 0.01:
        f = f * (0.89 / peak)
    return f


def _resolve_model_dir(name: str) -> str:
    """Map an `asr.yaml` model name to a **baked local CT2 directory** when one
    exists, so faster-whisper loads it offline instead of trying to download it
    from HuggingFace. A bare name like ``small`` otherwise sends faster-whisper
    to the Hub — which on the appliance both has no network and, under the unit's
    ``ProtectHome=yes`` sandbox, fails reading ``~/.cache/huggingface/token``.

    Already-a-path names pass through. Search order: ``BLAZEN_MODELS_DIR`` (the
    repo convention), the appliance bake locations, then ``<cwd>/models``. Falls
    back to the bare name (dev machines with network) if nothing local matches.
    """
    if os.path.isdir(name):
        return name
    roots: list[str] = []
    env = os.environ.get("BLAZEN_MODELS_DIR")
    if env:
        roots.append(env)
    roots += [
        "/var/lib/blazen/models",
        "/usr/lib/blazen/models",
        os.path.join(os.getcwd(), "models"),
    ]
    for root in roots:
        candidate = os.path.join(root, "asr", name)
        if os.path.isdir(candidate):
            return candidate
    return name


class _FasterWhisperBackend:
    """Real backend. Imports faster-whisper lazily (CPU int8 on the appliance;
    ``asr.yaml device: cuda`` runs it on the GPU — desktop installs 2026-08-23)."""

    def __init__(
        self, model: str, compute_type: str, beam_size: int, initial_prompt: str = "",
        device: str = "cpu", hotwords: str = "", cpu_threads: int = 0,
    ) -> None:
        from faster_whisper import WhisperModel

        # cpu_threads: faster-whisper defaults to 4, which starves big CPUs —
        # large-v3-turbo int8 on paul drops from 4.1 s to 2.7 s per 4 s
        # utterance at 8 threads (asr.yaml `cpu_threads`; 0 keeps the default,
        # the right call on the 4-core Pi).
        self._model = WhisperModel(
            _resolve_model_dir(model), device=device, compute_type=compute_type,
            cpu_threads=cpu_threads,
        )
        self._beam_size = beam_size
        # A short domain prompt biases the decoder toward the vocabulary the
        # assistant actually hears (her name + common commands), which sharply
        # cuts misreads like "która godzina" → "kto jedzie na" on the quiet HAT.
        self._initial_prompt = initial_prompt or None
        # Softer decoder bias than initial_prompt (asr.yaml lexicon.hotwords;
        # OFF on the far-field appliance — see the initial_prompt echo note).
        self._hotwords = hotwords or None

    def run(
        self, pcm: npt.NDArray[np.float32], language: str | None, *,
        unbiased: bool = False,
    ) -> BackendResult:
        # ``unbiased`` (2026-12-20): a second-opinion decode WITHOUT the
        # hotwords / prompt bias and with n-gram repeats forbidden. The bias
        # helps real commands but writes its own words onto noise and TV
        # speech — paul 03-20.12: 4/4 TV transcripts that "began with Dżesika"
        # lost it here, and the "Dżesika" x9 loop is hotwords-seeded.
        segments, info = self._model.transcribe(
            pcm,
            language=language,
            beam_size=self._beam_size,
            initial_prompt=None if unbiased else self._initial_prompt,
            hotwords=None if unbiased else self._hotwords,
            no_repeat_ngram_size=3 if unbiased else 0,
            # Each utterance is an independent short command — don't carry text
            # across (avoids faster-whisper's repeat-hallucination on noise).
            condition_on_previous_text=False,
            temperature=0.0,
        )
        seg_list = list(segments)
        text = "".join(s.text for s in seg_list)
        if seg_list:
            avg = sum(float(s.avg_logprob) for s in seg_list) / len(seg_list)
        else:
            avg = -10.0  # no speech → ~0 confidence
        detected = language if language is not None else str(info.language)
        return BackendResult(language=str(detected), text=str(text), avg_logprob=float(avg))


class Transcriber:
    """Transcribe PCM → `Transcript`, Polish-first. Pass `backend` in tests."""

    def __init__(self, *, backend: WhisperBackend | None = None) -> None:
        cfg = load("asr")
        self.model: str = os.environ.get("BLAZEN_ASR_MODEL") or str(cfg.get("active", "small"))
        self.language_mode: str = str(cfg.get("language", "auto"))  # auto | pl | en
        self.compute_type: str = str(cfg.get("compute_type", "int8"))
        # cpu (appliance contract) | cuda (GPU desktop, asr.yaml device:).
        self.device: str = str(cfg.get("device", "cpu"))
        # CPU decode threads (0 = library default of 4; raise on big desktops).
        self.cpu_threads: int = int(cfg.get("cpu_threads", 0))
        # Power saving (2026-08-23): drop the loaded model after this many idle
        # seconds so the GPU can reach its low-power state between commands;
        # the next wake reloads it (~1.4 s on a desktop GPU). 0 = never unload
        # — the appliance default, where reload on the Pi would cost ~20 s.
        self.unload_after_s: float = float(cfg.get("unload_after_s", 0))
        self._last_used: float = 0.0
        self.beam_size: int = int(cfg.get("beam_size", 1))
        self.initial_prompt: str = str(cfg.get("initial_prompt", ""))
        # Domain-vocabulary decoder bias (asr.yaml `lexicon:`). Built lazily in
        # _ensure_backend so tests with an injected backend never load catalogs.
        self.hotwords_enabled: bool = bool(cfg.get("lexicon.hotwords", False))
        self.hotwords_max_chars: int = int(cfg.get("lexicon.hotwords_max_chars", 120))
        # Optional remote GPU whisper (paul's blazen-whisper.service). When set,
        # transcription is offloaded there — accurate + fast for the far-field path
        # — with a local fallback if it's unreachable. The endpoint comes from the
        # mesh registry (the "where"); env/config are fallbacks.
        self.remote_url: str = (
            _whisper_url_from_mesh()
            or os.environ.get("BLAZEN_ASR_REMOTE_URL")
            or str(cfg.get("remote_url", ""))
        )
        self.remote_timeout: float = float(cfg.get("remote_timeout_s", 20))
        self._backend: WhisperBackend | None = backend

    def maybe_unload(self) -> bool:
        """Free the model after ``unload_after_s`` of idleness (power saving on
        GPU desktops — VRAM held keeps the card out of its idle P-state).
        Returns True when a model was actually dropped. No-op when
        ``unload_after_s`` is 0 (the appliance) or the model isn't loaded."""
        if (
            self.unload_after_s <= 0
            or self._backend is None
            or self._last_used == 0.0
            or time.monotonic() - self._last_used < self.unload_after_s
        ):
            return False
        self._backend = None
        gc.collect()
        return True

    def _ensure_backend(self) -> WhisperBackend:
        if self._backend is None:
            hotwords = ""
            if self.hotwords_enabled:
                from blazend.domains.voice_input.adapters.rpi5.asr.lexicon import (  # noqa: PLC0415
                    get_lexicon,
                )

                hotwords = get_lexicon().hotwords(self.hotwords_max_chars)
            self._backend = _FasterWhisperBackend(
                self.model, self.compute_type, self.beam_size, self.initial_prompt,
                device=self.device, hotwords=hotwords, cpu_threads=self.cpu_threads,
            )
        return self._backend

    def transcribe(
        self, pcm: npt.NDArray[np.int16] | npt.NDArray[np.float32], sample_rate: int = 16_000,
        *, unbiased: bool = False, language: str | None = None,
    ) -> Transcript:
        """Transcribe one utterance. `language_mode` `auto` lets Whisper detect
        (then coerced Polish-first); `pl`/`en` force that language. ``unbiased``
        asks the local backend for a decode without the hotwords/prompt bias
        (the remote server never applies one). The language is, in order: the
        ``language`` argument, the runtime marker of a bilingual node
        (`runtime_language`), then ``asr.yaml language``."""
        forced = language or runtime_language() or (
            None if self.language_mode == "auto" else self.language_mode)
        if self.remote_url:
            remote = self._remote(pcm, sample_rate, forced)
            if remote is not None:
                return remote  # else fall through to local
        backend = self._ensure_backend()
        if unbiased:
            result = backend.run(_to_float32(pcm), forced, unbiased=True)
        else:  # positional-only call keeps two-argument test fakes working
            result = backend.run(_to_float32(pcm), forced)
        self._last_used = time.monotonic()
        return Transcript(
            language=coerce_language(result.language),
            text=result.text.strip(),
            confidence=confidence_from_logprob(result.avg_logprob),
        )

    def _remote(
        self, pcm: npt.NDArray[np.int16] | npt.NDArray[np.float32], sample_rate: int,
        forced: str | None,
    ) -> Transcript | None:
        """POST raw i16 PCM to the remote GPU whisper server. None on failure so
        the caller falls back to the local model."""
        import json
        import urllib.error
        import urllib.request
        i16 = pcm if pcm.dtype == np.int16 else np.clip(pcm * 32768.0, -32768, 32767).astype(np.int16)
        url = f"{self.remote_url}?sr={int(sample_rate)}&lang={forced or 'auto'}"
        req = urllib.request.Request(
            url, data=i16.tobytes(), method="POST",
            headers={"Content-Type": "application/octet-stream"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.remote_timeout) as resp:  # noqa: S310
                d = json.loads(resp.read().decode())
            return Transcript(
                language=coerce_language(str(d.get("language", "pl"))),
                text=str(d.get("text", "")).strip(),
                confidence=confidence_from_logprob(float(d.get("avg_logprob", -10.0))),
            )
        except (urllib.error.URLError, OSError, ValueError) as exc:
            logging.getLogger("blazend.asr.engine").warning(
                "remote ASR failed (%s); using local model", exc)
            return None
