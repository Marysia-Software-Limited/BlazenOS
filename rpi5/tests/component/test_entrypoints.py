"""Tier 1 — smoke/integration tests for the unit `__main__` entrypoints.

Each unit's `__main__` wires a Subscriber/Publisher over sockets, loads
models, and runs an asyncio loop. These tests drive `main()` / `run()` with
*all* externals mocked (no real sockets, models, network, audio, subprocess)
so we get legitimate integration coverage of the wiring while staying fast and
hermetic. The seams mocked here are exactly the ones the units degrade through.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest

import blazend.domains.ai_orchestrator.adapters.rpi5.assistant.__main__ as assistant_main
import blazend.domains.ai_orchestrator.adapters.rpi5.brain.__main__ as brain_main
import blazend.domains.systems.adapters.rpi5.bootstrap.__main__ as bootstrap_main
import blazend.domains.systems.adapters.rpi5.orchestrator.__main__ as orch_main
import blazend.domains.voice_input.adapters.rpi5.asr.__main__ as asr_main
from blazend.events import Envelope
from blazend.ipc import Publisher

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _config_root(monkeypatch):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))


class FakePublisher:
    """Records published envelopes; no real socket."""

    def __init__(self, socket_path: Path) -> None:
        self._socket_path = socket_path
        self.published: list[Envelope] = []
        self.bound = False
        self.closed = False

    async def bind(self) -> None:
        self.bound = True

    async def publish(self, env: Envelope) -> None:
        self.published.append(env)

    async def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# blazend.domains.voice_input.adapters.rpi5.asr.__main__
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_asr_run_mock_emits_final(monkeypatch, tmp_path):
    """`run(mock=True)` binds asr.sock, announces ready, then emits a final.

    We stub asyncio.sleep so the mock loop yields one utterance and then the
    second sleep raises to break the otherwise-infinite loop.
    """
    pub = FakePublisher(tmp_path / "asr.sock")
    monkeypatch.setattr(asr_main, "Publisher", lambda p: pub)
    monkeypatch.setattr(asr_main, "runtime_dir", lambda: tmp_path)

    calls = {"n": 0}

    async def fake_sleep(_secs: float) -> None:
        calls["n"] += 1
        if calls["n"] >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(asr_main.asyncio, "sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        await asr_main.run(mock=True)

    assert pub.bound
    topics = [e.topic for e in pub.published]
    assert "system.event" in topics
    assert "asr.final" in topics


def test_asr_main_invokes_run(monkeypatch):
    """`main()` parses argv and calls asyncio.run(run(mock))."""
    seen: dict[str, object] = {}

    async def fake_run(mock: bool) -> None:
        seen["mock"] = mock

    monkeypatch.setattr(asr_main, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["blazend-asr", "--mock"])
    asr_main.main()
    assert seen["mock"] is True


@pytest.mark.asyncio
async def test_asr_open_ring_timeout(monkeypatch, tmp_path):
    """`_open_ring` raises TimeoutError when the ring never appears."""

    async def fast_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(asr_main.asyncio, "sleep", fast_sleep)
    with pytest.raises(TimeoutError):
        await asr_main._open_ring(tmp_path / "nope.shm", timeout=-1.0)


class _FakeRing:
    sample_rate = 16_000
    capacity = 16_000 * 10  # 10 s ring
    level = 4000  # loud: the speech-tracked capture hears a command

    def __init__(self) -> None:
        self._pos = 16_000 * 5  # 5 s of audio written

    @property
    def write_pos(self) -> int:
        # The real ring always flows (audio-in writes continuously); the
        # speech-tracked capture (2026-08-31) polls this between ticks.
        self._pos += 3200  # 0.2 s per poll
        return self._pos

    def read_range(self, start, end):  # noqa: ANN001
        import numpy as np

        # Constant tone; `level` above the RMS/peak floor means "command
        # spoken", a quiet level means "wake word then silence".
        return np.full(max(0, end - start), self.level, dtype=np.int16)


class _FakeTranscript:
    def __init__(self, text: str) -> None:
        self.language = "pl"
        self.text = text
        self.confidence = 0.9


class _FakeTranscriber:
    model = "small"

    def transcribe(self, pcm, sample_rate):  # noqa: ANN001
        return _FakeTranscript("która godzina")


class _OneShotSub:
    """Subscriber fake: yields the given envelopes, then EOF. Mirrors the real
    `Subscriber` protocol — async iteration AND `next()` (None = clean EOF)."""

    def __init__(self, envs: list[Envelope]) -> None:
        self._envs = iter(envs)

    def __aiter__(self):  # noqa: ANN204
        return self

    async def __anext__(self) -> Envelope:
        try:
            return next(self._envs)
        except StopIteration:
            raise StopAsyncIteration from None

    async def next(self) -> Envelope | None:
        try:
            return next(self._envs)
        except StopIteration:
            return None

    async def close(self) -> None:  # reconnect contract (2026-08-29/30)
        return None


@pytest.mark.asyncio
async def test_asr_real_loop_transcribes_and_publishes(monkeypatch, tmp_path):
    """`_real_loop`: wake.detected → fixed-window capture → transcribe → asr.final published."""
    import blazend.domains.voice_input.adapters.rpi5.asr.engine as engine

    monkeypatch.setattr(engine, "Transcriber", _FakeTranscriber)
    monkeypatch.setattr(asr_main, "runtime_dir", lambda: tmp_path)
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path))  # clips land here

    async def fake_open_ring(_path, timeout=30.0):  # noqa: ANN001
        return _FakeRing()

    async def fast_sleep(_s: float) -> None:  # skip the post-wake capture wait
        return None

    monkeypatch.setattr(asr_main.asyncio, "sleep", fast_sleep)

    # First connect yields one wake then EOF; the loop now RECONNECTS on EOF
    # (2026-08-30) instead of returning, so the second connect ends the test.
    connects = 0

    async def fake_connect(_sock):  # noqa: ANN001
        nonlocal connects
        connects += 1
        if connects == 1:
            return _OneShotSub(
                [Envelope(topic="wake.detected", source="wake", data={}, ts_ms=3000)])
        raise asyncio.CancelledError  # stop the loop after the re-subscribe

    monkeypatch.setattr(asr_main, "_open_ring", fake_open_ring)
    monkeypatch.setattr(asr_main, "_connect", fake_connect)

    pub = FakePublisher(tmp_path / "asr.sock")
    with pytest.raises(asyncio.CancelledError):
        await asr_main._real_loop(pub)
    assert connects == 2  # EOF triggered the reconnect

    topics = [e.topic for e in pub.published]
    assert "asr.final" in topics


@pytest.mark.asyncio
async def test_asr_connect_returns_subscriber(tmp_path):
    """`_connect` connects once the peer's socket exists (happy path)."""
    import tempfile

    rt = Path(tempfile.mkdtemp(prefix="bl-asr-", dir="/tmp"))
    peer = Publisher(rt / "audio-in.sock")
    await peer.bind()
    try:
        sub = await asyncio.wait_for(asr_main._connect(rt / "audio-in.sock"), timeout=2.0)
        await sub.close()
    finally:
        await peer.close()


@pytest.mark.asyncio
async def test_brain_connect_nlu_returns_subscriber(tmp_path):
    import tempfile

    rt = Path(tempfile.mkdtemp(prefix="bl-brain-", dir="/tmp"))
    peer = Publisher(rt / "nlu.sock")
    await peer.bind()
    try:
        sub = await asyncio.wait_for(brain_main._connect_nlu(rt), timeout=2.0)
        await sub.close()
    finally:
        await peer.close()


@pytest.mark.asyncio
async def test_asr_real_loop_no_text_emits_error(monkeypatch, tmp_path):
    """An empty transcript → an `error` envelope (asr.no_text)."""
    import blazend.domains.voice_input.adapters.rpi5.asr.engine as engine

    class _Empty(_FakeTranscriber):
        def transcribe(self, pcm, sample_rate):  # noqa: ANN001
            return _FakeTranscript("")

    monkeypatch.setattr(engine, "Transcriber", _Empty)
    monkeypatch.setattr(asr_main, "runtime_dir", lambda: tmp_path)

    async def fake_open_ring(_path, timeout=30.0):  # noqa: ANN001
        return _FakeRing()

    async def fast_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(asr_main.asyncio, "sleep", fast_sleep)

    # First connect yields one wake then EOF; the loop now RECONNECTS on EOF
    # (2026-08-30) instead of returning, so the second connect ends the test.
    connects = 0

    async def fake_connect(_sock):  # noqa: ANN001
        nonlocal connects
        connects += 1
        if connects == 1:
            return _OneShotSub(
                [Envelope(topic="wake.detected", source="wake", data={}, ts_ms=3000)])
        raise asyncio.CancelledError  # stop the loop after the re-subscribe

    monkeypatch.setattr(asr_main, "_open_ring", fake_open_ring)
    monkeypatch.setattr(asr_main, "_connect", fake_connect)

    pub = FakePublisher(tmp_path / "asr.sock")
    with pytest.raises(asyncio.CancelledError):
        await asr_main._real_loop(pub)
    assert connects == 2  # EOF triggered the reconnect
    assert [e.topic for e in pub.published] == ["error"]


@pytest.mark.asyncio
async def test_asr_real_loop_silent_wake_skips_whisper(monkeypatch, tmp_path):
    """Wake word with no command after it → asr.no_speech, no transcription
    (the wake word's tail alone used to reach whisper and then the LLM)."""
    import blazend.domains.voice_input.adapters.rpi5.asr.engine as engine

    calls = 0

    class _Counting(_FakeTranscriber):
        def transcribe(self, pcm, sample_rate):  # noqa: ANN001
            nonlocal calls
            calls += 1
            return _FakeTranscript("Dżesika")

    class _QuietRing(_FakeRing):
        level = 50  # below every speech floor: silence after the wake word

    monkeypatch.setattr(engine, "Transcriber", _Counting)
    monkeypatch.setattr(asr_main, "runtime_dir", lambda: tmp_path)

    async def fake_open_ring(_path, timeout=30.0):  # noqa: ANN001
        return _QuietRing()

    async def fast_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(asr_main.asyncio, "sleep", fast_sleep)
    connects = 0

    async def fake_connect(_sock):  # noqa: ANN001
        nonlocal connects
        connects += 1
        if connects == 1:
            return _OneShotSub(
                [Envelope(topic="wake.detected", source="wake", data={}, ts_ms=3000)])
        raise asyncio.CancelledError

    monkeypatch.setattr(asr_main, "_open_ring", fake_open_ring)
    monkeypatch.setattr(asr_main, "_connect", fake_connect)

    pub = FakePublisher(tmp_path / "asr.sock")
    with pytest.raises(asyncio.CancelledError):
        await asr_main._real_loop(pub)
    assert calls == 0  # whisper never ran
    errors = [e for e in pub.published if e.topic == "error"]
    assert errors and errors[0].data["code"] == "asr.no_speech"


@pytest.mark.asyncio
async def test_asr_real_loop_low_confidence_dropped(monkeypatch, tmp_path):
    """A transcript whisper is unsure of (conf < min_final_conf) must not act —
    "Kraków Kraków Kraków" at 0.47 once started a radio in a silent room."""
    import blazend.domains.voice_input.adapters.rpi5.asr.engine as engine

    class _Unsure(_FakeTranscriber):
        def transcribe(self, pcm, sample_rate):  # noqa: ANN001
            t = _FakeTranscript("Kraków")
            t.confidence = 0.31
            return t

    monkeypatch.setattr(engine, "Transcriber", _Unsure)
    monkeypatch.setattr(asr_main, "runtime_dir", lambda: tmp_path)

    async def fake_open_ring(_path, timeout=30.0):  # noqa: ANN001
        return _FakeRing()

    async def fast_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(asr_main.asyncio, "sleep", fast_sleep)
    connects = 0

    async def fake_connect(_sock):  # noqa: ANN001
        nonlocal connects
        connects += 1
        if connects == 1:
            return _OneShotSub(
                [Envelope(topic="wake.detected", source="wake", data={}, ts_ms=3000)])
        raise asyncio.CancelledError

    monkeypatch.setattr(asr_main, "_open_ring", fake_open_ring)
    monkeypatch.setattr(asr_main, "_connect", fake_connect)

    pub = FakePublisher(tmp_path / "asr.sock")
    with pytest.raises(asyncio.CancelledError):
        await asr_main._real_loop(pub)
    finals = [e for e in pub.published if e.topic == "asr.final"]
    errors = [e for e in pub.published if e.topic == "error"]
    assert not finals
    assert errors and errors[0].data["code"] == "asr.no_text"


async def _run_one_wake(monkeypatch, tmp_path, text: str, confidence: float = 0.9):
    """Drive `_real_loop` through ONE wake whose window transcribes to `text`."""
    import blazend.domains.voice_input.adapters.rpi5.asr.engine as engine

    class _Fixed(_FakeTranscriber):
        # `unbiased`: the verdict's second-opinion decode (2026-12-20); this
        # fake answers both decodes alike.
        def transcribe(self, pcm, sample_rate, *, unbiased=False):  # noqa: ANN001, ARG002
            t = _FakeTranscript(text)
            t.confidence = confidence
            return t

    monkeypatch.setattr(engine, "Transcriber", _Fixed)
    monkeypatch.setattr(asr_main, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(asr_main, "_HARVEST_DIR", tmp_path / "wake-negatives")
    monkeypatch.setattr(
        asr_main, "_save_false_wake",
        lambda pcm, sr, kind, root=None: None)  # noqa: ARG005

    async def fake_open_ring(_path, timeout=30.0):  # noqa: ANN001
        return _FakeRing()

    async def fast_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(asr_main.asyncio, "sleep", fast_sleep)
    connects = 0

    async def fake_connect(_sock):  # noqa: ANN001
        nonlocal connects
        connects += 1
        if connects == 1:
            return _OneShotSub(
                [Envelope(topic="wake.detected", source="wake", data={}, ts_ms=3000)])
        raise asyncio.CancelledError

    monkeypatch.setattr(asr_main, "_open_ring", fake_open_ring)
    monkeypatch.setattr(asr_main, "_connect", fake_connect)
    pub = FakePublisher(tmp_path / "asr.sock")
    with pytest.raises(asyncio.CancelledError):
        await asr_main._real_loop(pub)
    finals = [e for e in pub.published if e.topic == "asr.final"]
    codes = [e.data["code"] for e in pub.published if e.topic == "error"]
    return finals, codes


@pytest.mark.asyncio
async def test_asr_wake_gate_drops_tv_speech_silently(monkeypatch, tmp_path):
    """Fluent speech with NO wake word after a wake = TV/room talk that fooled
    the wake model (paul 14.11-03.12: ~176 of 182 wakes). Silent verdict —
    its own code, so the orchestrator speaks no cue."""
    finals, codes = await _run_one_wake(
        monkeypatch, tmp_path,
        "Rosja nadal zwiększa eksport złota do Chin, które stały się rynkiem.")
    assert not finals and codes == ["asr.false_wake"]


@pytest.mark.asyncio
async def test_asr_wake_gate_passes_short_wakeless_command(monkeypatch, tmp_path):
    """A short command whose wake word whisper clipped still goes through."""
    finals, codes = await _run_one_wake(monkeypatch, tmp_path, "Włącz dwójkę")
    assert [f.data["text"] for f in finals] == ["Włącz dwójkę"] and not codes


@pytest.mark.asyncio
async def test_asr_wake_gate_passes_long_command_with_wake(monkeypatch, tmp_path):
    finals, codes = await _run_one_wake(
        monkeypatch, tmp_path,
        "Dżesika, sprawdź jak można pomagać w pracy programisty")
    assert len(finals) == 1 and not codes


@pytest.mark.asyncio
async def test_asr_hallucination_without_wake_is_silent(monkeypatch, tmp_path):
    """"Kraków" ×N on noise used to speak "Nie zrozumiałam" to an empty room."""
    finals, codes = await _run_one_wake(
        monkeypatch, tmp_path, "Kraków Kraków Kraków Kraków Kraków", 0.47)
    assert not finals and codes == ["asr.false_wake"]


@pytest.mark.asyncio
async def test_asr_hallucination_with_wake_still_asks_again(monkeypatch, tmp_path):
    finals, codes = await _run_one_wake(
        monkeypatch, tmp_path, "Dżesika, Dżesika, Dżesika, Dżesika", 0.48)
    assert not finals and codes == ["asr.no_text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("text,conf", [
    ("Jessica, sport!", 0.40),
    ("Dezika! Ja export!", 0.42),
    ("Dreszka Jak sport", 0.35),
])
async def test_asr_low_conf_with_wake_word_is_kept(monkeypatch, tmp_path, text, conf):
    """jessica-ts 2026-12-01/03: three real "Dżesika, jak sport" in a row were
    dropped at 0.35-0.42. The (fuzzy) wake word earns the lower floor."""
    finals, codes = await _run_one_wake(monkeypatch, tmp_path, text, conf)
    assert len(finals) == 1 and not codes
    assert finals[0].data["confidence"] == pytest.approx(conf, abs=0.01)


@pytest.mark.asyncio
async def test_asr_very_low_conf_with_wake_word_still_dropped(monkeypatch, tmp_path):
    finals, codes = await _run_one_wake(monkeypatch, tmp_path, "Dżesika, stop", 0.2)
    assert not finals and codes == ["asr.no_text"]


def test_wake_like_fuzzy_matrix():
    for text in ("Dżesika, stop", "Jessica, sport!", "Dezika! Ja export!",
                 "Dreszka Jak sport", "Dziecika, jak pogoda?"):
        assert asr_main._wake_like(text), text
    for text in ("Dzień dobry, dziękuję", "Donald Trump poniósł porażkę",
                 "dziesięć lat żaden kolejny konektor", "Jeszcze karp! Top!",
                 "Rosja nadal zwiększa eksport złota do Chin"):
        assert not asr_main._wake_like(text), text


# ---------------------------------------------------------------------------
# blazend.domains.ai_orchestrator.adapters.rpi5.brain.__main__
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_brain_run_mock_emits_reply(monkeypatch, tmp_path):
    pub = FakePublisher(tmp_path / "brain.sock")
    monkeypatch.setattr(brain_main, "Publisher", lambda p: pub)
    monkeypatch.setattr(brain_main, "runtime_dir", lambda: tmp_path)

    calls = {"n": 0}

    async def fake_sleep(_secs: float) -> None:
        calls["n"] += 1
        if calls["n"] >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(brain_main.asyncio, "sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        await brain_main.run(mock=True)

    topics = [e.topic for e in pub.published]
    assert "system.event" in topics
    assert "brain.reply" in topics


@pytest.mark.asyncio
async def test_brain_run_real_builds_engine_and_serves(monkeypatch):
    """`run(mock=False)` reads wake config, builds LocalLlm + OpenAI, serves.

    We stub serve() and the two clients so no socket/model is touched, then
    assert the real wiring path (config read, Assistant construction) ran.
    """
    served: dict[str, object] = {}

    async def fake_serve(engine, **_kw) -> None:
        served["engine"] = engine

    monkeypatch.setattr(brain_main, "serve", fake_serve)
    monkeypatch.setattr(brain_main, "build_model_router", lambda: object())

    await brain_main.run(mock=False)
    assert served["engine"] is not None


@pytest.mark.asyncio
async def test_brain_run_real_degrades_when_llm_unavailable(monkeypatch):
    """The registry returns None (no backend) → still serves (cloud fallback)."""
    served: dict[str, object] = {}

    async def fake_serve(engine, **_kw) -> None:
        served["engine"] = engine

    monkeypatch.setattr(brain_main, "serve", fake_serve)
    monkeypatch.setattr(brain_main, "build_model_router", lambda: None)

    await brain_main.run(mock=False)
    assert served["engine"] is not None


@pytest.mark.asyncio
async def test_brain_run_real_degrades_when_wake_config_unreadable(monkeypatch):
    served: dict[str, object] = {}

    async def fake_serve(engine, **_kw) -> None:
        served["engine"] = engine

    def bad_load(_name: str):
        raise RuntimeError("no config")

    monkeypatch.setattr(brain_main, "load", bad_load)
    monkeypatch.setattr(brain_main, "serve", fake_serve)
    monkeypatch.setattr(brain_main, "build_model_router", lambda: object())

    await brain_main.run(mock=False)
    assert served["engine"] is not None


def test_brain_main_invokes_run(monkeypatch):
    seen: dict[str, object] = {}

    async def fake_run(mock: bool) -> None:
        seen["mock"] = mock

    monkeypatch.setattr(brain_main, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["blazend-brain"])
    brain_main.main()
    assert seen["mock"] is False


# ---------------------------------------------------------------------------
# blazend.domains.systems.adapters.rpi5.orchestrator.__main__
# ---------------------------------------------------------------------------


def test_orchestrator_main_runs_and_returns(monkeypatch, tmp_path):
    """`main()` builds an Orchestrator and runs it to completion.

    We swap in a fake Orchestrator whose `run()` returns immediately so the
    asyncio.run + signal-handler wiring is exercised without a real loop.
    """

    class FakeOrch:
        def __init__(self) -> None:
            self.ran = False

        async def run(self) -> None:
            self.ran = True

        async def shutdown(self) -> None:
            pass

    fake = FakeOrch()
    monkeypatch.setattr(orch_main, "Orchestrator", lambda: fake)
    orch_main.main()
    assert fake.ran


# ---------------------------------------------------------------------------
# blazend.domains.systems.adapters.rpi5.bootstrap.__main__
# ---------------------------------------------------------------------------


def test_bootstrap_no_firstboot_dir(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.argv", ["blazend-bootstrap", "--boot-dir", str(tmp_path / "absent")])
    assert bootstrap_main.main() == 0


def test_bootstrap_dry_run(monkeypatch, tmp_path):
    boot = tmp_path / "boot"
    boot.mkdir()
    (boot / "blazen-bootstrap.yaml").write_text("x: 1", encoding="utf-8")
    etc = tmp_path / "etc"
    monkeypatch.setattr(
        "sys.argv",
        ["blazend-bootstrap", "--dry-run", "--boot-dir", str(boot), "--etc-dir", str(etc)],
    )
    assert bootstrap_main.main() == 0
    assert not etc.exists()  # dry-run never wrote


def test_bootstrap_seeds_etc_and_self_disables(monkeypatch, tmp_path):
    boot = tmp_path / "boot"
    boot.mkdir()
    (boot / "blazen-bootstrap.yaml").write_text("x: 1", encoding="utf-8")
    (boot / "authorized_keys").write_text("ssh-ed25519 AAAA operator", encoding="utf-8")
    (boot / "stray").mkdir()  # exercises the IsADirectoryError rmtree branch
    (boot / "stray" / "f").write_text("y", encoding="utf-8")
    etc = tmp_path / "etc"
    monkeypatch.setattr(
        "sys.argv",
        ["blazend-bootstrap", "--boot-dir", str(boot), "--etc-dir", str(etc)],
    )
    assert bootstrap_main.main() == 0
    assert (etc / "blazen-bootstrap.yaml").is_file()
    assert (etc / "authorized_keys").is_file()
    assert not boot.exists()  # firstboot dir removed (replay defence)


# ---------------------------------------------------------------------------
# blazend.domains.ai_orchestrator.adapters.rpi5.assistant.__main__ (the Jessica REPL)
# ---------------------------------------------------------------------------


def test_assistant_main_once(monkeypatch, tmp_path, capsys):
    """`--once` routes a single utterance and exits 0, printing the reply."""
    monkeypatch.setenv("GEMINI_API_KEY", "")  # keyless → deterministic
    rc = assistant_main.main(
        [
            "--once",
            "zapamiętaj że kod do bramy to 4729",
            "--no-wake",
            "--data",
            str(tmp_path / "mem.json"),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "Jessica:" in out
    assert "4729" in out


def test_assistant_main_interactive_eof(monkeypatch, tmp_path, capsys):
    """Interactive loop: one line then EOF → clean exit, banner + farewell."""
    monkeypatch.setenv("GEMINI_API_KEY", "")
    lines = iter(["co pamiętasz?"])

    def fake_input(_prompt: str = "") -> str:
        try:
            return next(lines)
        except StopIteration as e:
            raise EOFError from e

    monkeypatch.setattr("builtins.input", fake_input)
    # Keep the reminder watcher thread from ever ticking against the clock.
    monkeypatch.setattr(assistant_main.threading, "Thread", _NoopThread)

    rc = assistant_main.main(["--data", str(tmp_path / "mem.json"), "--no-wake"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Jessica (prototyp)" in out
    assert "Do usłyszenia" in out


def test_assistant_main_interactive_quit_command(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setattr("builtins.input", lambda _p="": "exit")
    monkeypatch.setattr(assistant_main.threading, "Thread", _NoopThread)
    assert assistant_main.main(["--data", str(tmp_path / "mem.json")]) == 0


class _NoopThread:
    """Thread stand-in that never actually starts the reminder watcher."""

    def __init__(self, *_a, **_kw) -> None:
        pass

    def start(self) -> None:
        pass


def _wake_rows(tmp_path):
    f = tmp_path / "learning" / "events.jsonl"
    return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]


@pytest.mark.asyncio
@pytest.mark.parametrize(("text", "conf", "outcome", "reason"), [
    ("Dżesika, włącz dwójkę", 0.9, "wake_fired", "command"),
    ("Rosja nadal zwiększa eksport złota do Chin, które stały się rynkiem.", 0.9,
     "wake_rejected", "no_wake_word"),
    ("Kraków Kraków Kraków Kraków Kraków", 0.47, "wake_rejected", "hallucination"),
    ("Dżesika, włącz dwójkę", 0.1, "wake_rejected", "low_confidence"),
    ("", 0.0, "wake_rejected", "no_words"),
])
async def test_every_wake_decision_is_a_learning_event(
        monkeypatch, tmp_path, text, conf, outcome, reason):
    """2026-12-24: the nightly job joins transcripts to these rows. No text in them."""
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "data"))
    await _run_one_wake(monkeypatch, tmp_path, text, conf)
    rows = _wake_rows(tmp_path)
    assert [(r["outcome"], r["reason"]) for r in rows] == [(outcome, reason)]
    assert "text" not in rows[0] and "score" in rows[0]
    assert datetime.fromisoformat(rows[0]["ts"]).tzinfo is not None


@pytest.mark.asyncio
async def test_near_miss_and_self_speech_are_logged_as_rejections(monkeypatch, tmp_path):
    import blazend.domains.voice_input.adapters.rpi5.asr.engine as engine

    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(engine, "Transcriber", _FakeTranscriber)
    monkeypatch.setattr(asr_main, "runtime_dir", lambda: tmp_path)
    (tmp_path / "speaking").touch()
    subs = [_OneShotSub([
        Envelope(topic="system.event", source="blazend-wake", ts_ms=3000,
                 data={"kind": "wake_near_miss", "detail": "0.612"}),
        Envelope(topic="wake.detected", source="blazend-wake", ts_ms=4000,
                 data={"model": "jessica", "score": 0.93, "language": "pl"})])]

    async def fake_open_ring(_path, timeout=30.0):  # noqa: ANN001
        return _FakeRing()

    async def fake_connect(_sock):  # noqa: ANN001
        if not subs:
            raise asyncio.CancelledError
        return subs.pop()

    monkeypatch.setattr(asr_main, "_open_ring", fake_open_ring)
    monkeypatch.setattr(asr_main, "_connect", fake_connect)
    pub = FakePublisher(tmp_path / "asr.sock")
    with pytest.raises(asyncio.CancelledError):
        await asr_main._real_loop(pub)
    assert not pub.published  # nothing acts on a near-miss
    assert [(r["outcome"], r["reason"], r["score"]) for r in _wake_rows(tmp_path)] == [
        ("wake_rejected", "below_threshold", 0.612), ("wake_rejected", "self_speech", 0.93)]
