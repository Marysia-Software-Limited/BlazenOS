"""Spoken state cues (blind-first UX): the orchestrator turns ASR faults into
speech instead of silence.

- ``asr.no_text``   → "Nie zrozumiałam." (there was audio, no words)   [#50]
- ``asr.no_speech`` → "Słucham?"        (wake fired, empty window)     [#49 follow-up]

The "Słucham?" prompt is rate-limited so the over-firing wake model can't chant it.
"""
from __future__ import annotations

import json
import types
from pathlib import Path

import pytest

from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import (
    _LISTENING_CUE_COOLDOWN_S,
    Orchestrator,
)
from blazend.events import Envelope

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _config_root(monkeypatch):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))


def _orch(tmp_path: Path, *, radio_playing: bool = False) -> tuple[Orchestrator, list[str]]:
    orch = Orchestrator(peers=("asr",), runtime_dir_=tmp_path)
    orch._require_wake = False  # _awake() → always True in the test
    orch._radio = types.SimpleNamespace(playing=radio_playing)  # type: ignore[assignment]
    orch._earcons = dict(orch._earcons, error_tone=True)
    spoken: list[str] = []

    async def _fake_speak(text: str, lang: str = "pl") -> None:
        spoken.append(text)

    orch._speak = _fake_speak  # type: ignore[method-assign]
    return orch, spoken


def _err(code: str) -> Envelope:
    return Envelope(topic="error", source="blazend-asr", data={"code": code, "message": code})


@pytest.mark.parametrize(("code", "times", "radio_playing", "cues"), [
    pytest.param("asr.no_speech", 1, False, ["listening"], id="no-speech"),
    pytest.param("asr.no_speech", 2, False, ["listening"], id="no-speech-rate-limited"),
    # the duck is the feedback there
    pytest.param("asr.no_speech", 1, True, [], id="no-speech-silent-over-a-stream"),
    # asr.false_wake (2026-12-03): the transcript showed nobody addressed
    # Jessica — no cue of any kind, however often it repeats, and it never
    # chains toward the repeat-to-learn request.
    pytest.param("asr.false_wake", 4, False, [], id="false-wake-silent"),
    pytest.param("asr.no_text", 1, False, ["not_understood"], id="no-text"),
    # Hallucination/empty drops (no `reason: low_conf`) are false-wake noise:
    # a burst gets one rate-limited cue and never chains toward the request.
    pytest.param("asr.no_text", 4, False, ["not_understood"], id="noise-never-asks-to-repeat"),
])
async def test_cue_for_an_asr_fault(tmp_path, code, times, radio_playing, cues):
    orch, spoken = _orch(tmp_path, radio_playing=radio_playing)
    for _ in range(times):
        await orch._on_envelope("asr", _err(code))
    assert spoken == [orch._cues[c] for c in cues]
    assert orch._cues["listening"] == "Słucham?"


@pytest.mark.asyncio
async def test_no_speech_prompts_again_after_cooldown(tmp_path):
    orch, spoken = _orch(tmp_path)
    await orch._on_envelope("asr", _err("asr.no_speech"))
    # Simulate the cooldown elapsing by backdating the last-cue timestamp.
    orch._listening_cue_at -= _LISTENING_CUE_COOLDOWN_S + 1
    await orch._on_envelope("asr", _err("asr.no_speech"))
    assert spoken == [orch._cues["listening"], orch._cues["listening"]]


def _low_conf() -> Envelope:
    """A REAL-SPEECH miss: whisper heard words, confidence under the floor."""
    return Envelope(topic="error", source="blazend-asr",
                    data={"code": "asr.no_text",
                          "message": "transcript below confidence floor",
                          "reason": "low_conf"})


@pytest.mark.asyncio
async def test_second_miss_asks_to_repeat_for_learning(tmp_path):
    """Repeat-to-learn (2026-09-21): the SECOND consecutive real-speech
    failure swaps the generic cue for the explicit wake-word+command request —
    spoken even inside the cue cooldown, because it must be heard."""
    orch, spoken = _orch(tmp_path)
    await orch._on_envelope("asr", _low_conf())
    await orch._on_envelope("asr", _low_conf())
    assert spoken == [orch._cues["not_understood"], orch._cues["learn_repeat"]]
    assert orch._cues["learn_repeat"] == (
        "Powiedz słowo dżesika i swoją komendę ponownie, abym mogła się nauczyć.")


@pytest.mark.asyncio
async def test_understood_retry_is_labelled_for_training(tmp_path):
    """The command that answers the repeat request lands in the learning log
    as `repeat_after_prompt`, and the miss streak resets."""
    orch, spoken = _orch(tmp_path)
    await orch._on_envelope("asr", _low_conf())
    await orch._on_envelope("asr", _low_conf())  # arms the label window
    labels: list[tuple[str, str]] = []
    orch._learn_event = (  # type: ignore[method-assign]
        lambda outcome, text, data, corrected=None: labels.append((outcome, text)))
    orch._note_understood("dżesika, która jest godzina", {"intent": "time_query"})
    assert labels == [("repeat_after_prompt", "dżesika, która jest godzina")]
    assert orch._miss_count == 0
    # The window is one-shot: the next understood command is NOT labelled.
    orch._note_understood("dżesika, stop", {"intent": "stop"})
    assert len(labels) == 1


def _fake_aplay(monkeypatch, observed: dict):
    """Replace the aplay subprocess; record marker state at 'playback' time."""

    async def _spawn(*_args, **_kwargs):
        class _Proc:
            async def communicate(self, _wav):
                observed["during"] = sorted(
                    p.name for p in observed["rt"].iterdir() if p.is_file())
                return b"", b""

        return _Proc()

    monkeypatch.setattr("asyncio.create_subprocess_exec", _spawn)


@pytest.mark.asyncio
async def test_beep_never_touches_the_speaking_marker(tmp_path, monkeypatch):
    """Regression (2026-08-09, deaf pipeline): the wake chime marked itself as
    `speaking`, and the ASR — which drops any wake fired while that marker
    exists (TTS-echo guard) — saw it a millisecond after wake.detected and
    ignored EVERY wake. Beeps must use their own `cue` marker."""
    orch, _ = _orch(tmp_path)
    observed: dict = {"rt": tmp_path}
    _fake_aplay(monkeypatch, observed)
    await orch._play_beep(orch._beep_wav, tail_s=0)
    assert "cue" in observed["during"]
    assert "speaking" not in observed["during"]
    assert not (tmp_path / "cue").exists()  # cleaned up after the tail


@pytest.mark.asyncio
async def test_wake_with_chime_leaves_asr_able_to_listen(tmp_path, monkeypatch):
    """Flow-level guard: after handling wake.detected (chime armed), the
    `speaking` marker must be gone and the `activate` window open — otherwise
    the ASR treats the wake as self-speech and the command is never captured."""
    orch, _ = _orch(tmp_path)
    observed: dict = {"rt": tmp_path}
    _fake_aplay(monkeypatch, observed)

    async def _noop(*_a, **_k):
        return None

    orch._publisher = types.SimpleNamespace(publish=_noop)  # type: ignore[assignment]
    orch._state = types.SimpleNamespace(update=_noop)  # type: ignore[assignment]
    env = Envelope(topic="wake.detected", source="blazend-wake",
                   data={"score": 0.99, "model": "dżesika", "language": "pl"})
    try:
        await orch._on_envelope("wake", env)
    finally:
        orch._cancel_heartbeat()
    assert observed.get("during") is not None  # the chime actually played
    # The instant the chime plays is when the ASR's self-speech check runs.
    assert "speaking" not in observed["during"]
    assert not (tmp_path / "speaking").exists()
    assert (tmp_path / "activate").exists()


@pytest.mark.asyncio
async def test_negative_reaction_closes_conversation_quietly(tmp_path):
    """Emotional pushback (2026-09-21): the brain's negative_reaction reply
    closes the follow-up window, writes the negative label, and says NOTHING."""
    orch, spoken = _orch(tmp_path)
    labels: list[tuple[str, str]] = []
    orch._learn_event = (  # type: ignore[method-assign]
        lambda outcome, text, data, corrected=None: labels.append((outcome, text)))
    orch._followup_until = 10**9  # conversation window wide open
    await orch._on_envelope("brain", Envelope(
        topic="brain.reply", source="blazend-brain",
        data={"action": "negative_reaction", "text": "", "language": "pl",
              "payload": {"transcript": "spierdalaj"}}))
    assert spoken == []
    assert orch._followup_until == 0.0
    assert labels == [("negative_reaction", "spierdalaj")]


# ----- operator announce spool (2026-09-22) ------------------------------------

def _announce_orch(tmp_path):
    """_orch + stubs for the speech-drain wait and the mixer."""
    orch, spoken = _orch(tmp_path)
    volumes: list[int] = []

    async def _no_wait() -> None:
        return None

    async def _set_vol(pct: int) -> None:
        volumes.append(pct)

    orch._wait_speech_done = _no_wait  # type: ignore[method-assign]
    orch._set_volume = _set_vol  # type: ignore[method-assign]
    return orch, spoken, volumes


@pytest.mark.asyncio
async def test_announce_file_is_spoken_and_consumed(tmp_path):
    orch, spoken, _ = _announce_orch(tmp_path)
    spool = tmp_path / "announce"
    spool.mkdir()
    (spool / "a.json").write_text(
        '{"text": "Obiad gotowy!", "lang": "pl"}', encoding="utf-8")
    await orch._process_announcements(spool)
    assert spoken == ["Obiad gotowy!"]
    assert list(spool.iterdir()) == []  # consumed


@pytest.mark.asyncio
async def test_announce_volume_override_is_restored(tmp_path):
    orch, spoken, volumes = _announce_orch(tmp_path)
    prev = orch._volume_pct
    spool = tmp_path / "announce"
    spool.mkdir()
    (spool / "a.json").write_text(
        '{"text": "Głośno!", "volume_pct": 65}', encoding="utf-8")
    await orch._process_announcements(spool)
    assert spoken == ["Głośno!"]
    assert volumes == [65, prev]  # bumped for the announcement, then restored


@pytest.mark.asyncio
async def test_announce_garbage_is_dropped_silently(tmp_path):
    orch, spoken, _ = _announce_orch(tmp_path)
    spool = tmp_path / "announce"
    spool.mkdir()
    (spool / "bad.json").write_text("not json at all", encoding="utf-8")
    (spool / "empty.json").write_text('{"text": "   "}', encoding="utf-8")
    (spool / "vol.json").write_text(
        '{"text": "Działa", "volume_pct": "łoś"}', encoding="utf-8")
    await orch._process_announcements(spool)
    assert spoken == ["Działa"]  # bad volume → spoken at current volume
    assert list(spool.iterdir()) == []  # everything consumed, nothing looping


# ----- intercom voice calls (2026-09-22) ---------------------------------------

def test_resolve_peer_matches_aliases_and_skips_self(tmp_path, monkeypatch):
    # The shared fixture points at rpi5/configs (cue fallbacks don't care);
    # peer resolution needs the real repo configs/intercom.yaml.
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO.parent / "configs"))
    orch, _ = _orch(tmp_path)
    peer = orch._resolve_peer("zadzwoń do błazna")
    assert peer and peer["host"] == "jessica-ts"
    peer = orch._resolve_peer("połącz mnie z beretem")
    assert peer and "paul-ts" in peer["host"]
    assert orch._resolve_peer("zadzwoń do mamy") is None


@pytest.mark.parametrize(("intent", "said", "answer", "cue"), [
    pytest.param("call_accept", "odbierz", "accept", "call_accepting", id="accept"),
    pytest.param("call_reject", "odrzuć", "reject", "call_rejecting", id="reject"),
    # no intent matched (nlu.miss): the ring still takes a whole sentence
    pytest.param(None, "Halo, czy mnie słyszysz?", "accept", "call_accepting", id="free-text"),
])
async def test_a_spoken_answer_reaches_the_pending_ring(tmp_path, intent, said, answer, cue):
    orch, spoken = _orch(tmp_path)
    data = {"transcript": said, "language": "pl"}
    if intent:
        orch._dispatcher = object()  # type: ignore[assignment]  # gate for nlu.intent
        data["intent"] = intent
    (tmp_path / "call").mkdir()
    orch._call_incoming = {"id": "abc123", "from": "Beret", "until": 10**9}
    await orch._on_envelope("nlu", Envelope(
        topic="nlu.intent" if intent else "nlu.miss", source="blazend-nlu", data=data))
    assert spoken == [orch._cues[cue]]
    assert orch._call_incoming is None
    assert json.loads((tmp_path / "call" / "answer-abc123.json").read_text()) == {
        "answer": answer}


def test_classify_call_answer_accepts_sentences():
    """First live Telegram call (2026-09-23): the user answered with "Halo,
    czy mnie słyszysz?" — a whole sentence must accept; rejection phrases win
    even when they contain accept-ish substrings ("nie odbieraj")."""
    from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import (
        classify_call_answer,
    )
    for t in ("odbierz", "Halo, czy mnie słyszysz?", "no tak, odbieram",
              "połącz", "Odbierz to."):
        assert classify_call_answer(t) == "accept", t
    for t in ("odrzuć", "nie odbieraj", "nie teraz", "Nie odbieram tego"):
        assert classify_call_answer(t) == "reject", t
    for t in ("która godzina", "włącz radio", ""):
        assert classify_call_answer(t) is None, t


# ----- language marker + owner notices (2026-12-23) -----------------------------

def _bilingual(tmp_path, monkeypatch, *, notices: bool = True):
    """A paul-like site: PL + EN enabled, owner notices on, state under tmp."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "system.yaml").write_text(
        "languages:\n  enabled: [pl, en]\n  default: pl\n  pinned: pl\n", encoding="utf-8")
    (site / "notify.yaml").write_text(
        f"enabled: {'true' if notices else 'false'}\n", encoding="utf-8")
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", f"{REPO.parent / 'configs'}:{site}")
    monkeypatch.setenv("BLAZEN_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "state" / "data"))
    return _announce_orch(tmp_path)


def _intent(name: str, transcript: str, **extra) -> Envelope:
    return Envelope(topic="nlu.intent", source="blazend-brain", data={
        "intent": name, "transcript": transcript, "language": "pl",
        "params": {}, **extra})


def test_single_language_node_has_no_marker(tmp_path):
    orch, _ = _orch(tmp_path)
    assert orch._enabled_langs == ("pl",)
    assert not (tmp_path / "language").exists()


@pytest.mark.asyncio
async def test_language_marker_follows_the_switch(tmp_path, monkeypatch):
    orch, spoken, _ = _bilingual(tmp_path, monkeypatch)
    marker = tmp_path / "language"
    assert marker.read_text() == "pl"
    spool = tmp_path / "announce"
    spool.mkdir(exist_ok=True)
    (spool / "l.json").write_text('{"set_language": "en"}', encoding="utf-8")
    await orch._process_announcements(spool)   # `jessica lang en`
    assert marker.read_text() == "en" and orch._lang == "en"
    assert spoken == ["From now on I'll speak English."]
    (spool / "n.json").write_text('{"text": "Build finished"}', encoding="utf-8")
    (spool / "p.json").write_text('{"set_language": "pl"}', encoding="utf-8")
    await orch._process_announcements(spool)
    assert marker.read_text() == "pl"
    assert spoken[-1] == "Od teraz mówię po polsku."


@pytest.mark.asyncio
async def test_low_priority_notice_waits_for_the_radio(tmp_path, monkeypatch):
    orch, spoken, _ = _bilingual(tmp_path, monkeypatch)
    orch._radio = types.SimpleNamespace(playing=True)  # type: ignore[assignment]
    spool = tmp_path / "announce"
    spool.mkdir(exist_ok=True)
    (spool / "low.json").write_text(
        '{"text": "Indeks gotowy", "priority": "low"}', encoding="utf-8")
    await orch._process_announcements(spool)
    assert spoken == [] and (spool / "low.json").exists()   # kept, radio untouched
    orch._radio = types.SimpleNamespace(playing=False)  # type: ignore[assignment]
    await orch._process_announcements(spool)
    assert spoken == ["Indeks gotowy"] and not (spool / "low.json").exists()


@pytest.mark.asyncio
async def test_question_is_answered_by_the_owners_voice(tmp_path, monkeypatch):
    from llm_gate.owner import notify as owner_notify
    orch, spoken, _ = _bilingual(tmp_path, monkeypatch)
    q = owner_notify.ask("Wdrożyć bramkę?")
    # another voice: ignored, the question stays open
    assert await orch._answer_owner_question(
        _intent("wake_ack", "tak", speaker_owner=False, speaker_sim=0.2))
    assert owner_notify.get_question(q["id"])["status"] == "open"
    # an ordinary command is not an answer
    assert not await orch._answer_owner_question(_intent("radio_play", "włącz radio"))
    # "później" keeps it open; the owner's "tak" answers it
    assert await orch._answer_owner_question(_intent("proxy_answer", "później"))
    assert owner_notify.get_question(q["id"])["status"] == "open"
    assert await orch._answer_owner_question(
        _intent("wake_ack", "Dżesika, tak", speaker_owner=True, speaker_sim=0.8))
    got = owner_notify.get_question(q["id"])
    assert (got["status"], got["answer"], got["via"]) == ("answered", "yes", "voice")
    assert spoken[-1] == "Przekazuję odpowiedź: tak."
    # nothing pending any more → "tak" is an ordinary utterance again
    assert not await orch._answer_owner_question(_intent("wake_ack", "tak"))


@pytest.mark.asyncio
async def test_cli_only_question_is_not_answered_by_voice(tmp_path, monkeypatch):
    from llm_gate.owner import notify as owner_notify
    orch, spoken, _ = _bilingual(tmp_path, monkeypatch)
    q = owner_notify.ask("Usunąć stare kopie?", cli_only=True)
    assert await orch._answer_owner_question(_intent("wake_ack", "tak"))
    assert owner_notify.get_question(q["id"])["status"] == "open"
    assert "przy komputerze" in spoken[-1]


@pytest.mark.asyncio
async def test_voice_answers_are_off_when_notices_are_off(tmp_path, monkeypatch):
    orch, _spoken, _ = _bilingual(tmp_path, monkeypatch, notices=False)
    assert not await orch._answer_owner_question(_intent("wake_ack", "tak"))
