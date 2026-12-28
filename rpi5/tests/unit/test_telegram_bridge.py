"""Tier 0 — the Telegram bridge (offline; injected transport)."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import pytest

from blazend.domains.systems.adapters.rpi5.telegram import (
    Bridge,
    TelegramApi,
    parse_update,
)
from blazend.domains.systems.adapters.rpi5.telegram.__main__ import (
    _drain_spool_loop,
    _start_drain_thread,
)


class _FakeHttp:
    """Scripted Bot-API endpoint: records calls, serves canned results."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.file_bytes = b"OGGDATA"

    def __call__(self, url: str, data: bytes | None, timeout: float) -> bytes:
        method = url.rsplit("/", 1)[-1]
        if "/file/" in url:
            return self.file_bytes
        params = json.loads(data.decode()) if data else {}
        self.calls.append((method, params))
        if method == "getFile":
            return json.dumps({"ok": True, "result": {"file_path": "voice/x.oga"}}).encode()
        return json.dumps({"ok": True, "result": {}}).encode()


def _update(chat=111, **msg):
    return {"update_id": 7,
            "message": {"chat": {"id": chat}, "from": {"first_name": "Beret"}, **msg}}


def test_parse_update_normalises_text_and_voice():
    t = parse_update(_update(text="cześć"))
    assert t and (t.kind, t.text, t.sender) == ("text", "cześć", "Beret")
    v = parse_update(_update(voice={"file_id": "F1", "duration": 9}))
    assert v and (v.kind, v.file_id, v.duration_s) == ("voice", "F1", 9)
    assert parse_update({"edited_message": {}}) is None


def test_allowlisted_text_is_spoken_and_confirmed():
    http = _FakeHttp()
    spoken: list[tuple[str, str]] = []
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: spoken.append((s, t)),
                    on_voice=lambda s, b: None)
    assert bridge.handle(_update(text="obiad gotowy")) == "spoken"
    assert spoken == [("Beret", "obiad gotowy")]
    assert http.calls[-1][0] == "sendMessage"
    assert "✓" in http.calls[-1][1]["text"]


def test_stranger_is_ignored_without_any_reply():
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: (_ for _ in ()).throw(AssertionError),
                    on_voice=lambda s, b: None)
    assert bridge.handle(_update(chat=999, text="kto tu mieszka?")) == "rejected"
    assert http.calls == []  # no sendMessage — the bot stays silent


def test_voice_note_is_downloaded_and_played():
    http = _FakeHttp()
    played: list[tuple[str, bytes]] = []
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: played.append((s, b)))
    verdict = bridge.handle(_update(voice={"file_id": "F1", "duration": 8}))
    assert verdict == "played"
    assert played == [("Beret", b"OGGDATA")]


def test_overlong_voice_note_is_refused():
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: (_ for _ in ()).throw(AssertionError))
    verdict = bridge.handle(_update(voice={"file_id": "F1", "duration": 600}))
    assert verdict == "too_long"
    assert "✗" in http.calls[-1][1]["text"]


def _spool(tmp_path, req_id, payload):
    (tmp_path / f"{req_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_outbox_reply_is_sent_to_the_last_sender(tmp_path):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    bridge.handle(_update(text="gotowy"))
    _spool(tmp_path, "r1", {"to": "last", "text": "będę za godzinę"})
    bridge.drain_outbox(tmp_path)
    sent = [c for c in http.calls if c[0] == "sendMessage"]
    assert sent[-1][1] == {"chat_id": 111, "text": "będę za godzinę"}
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {"ok": True}
    assert not (tmp_path / "r1.json").exists()


def test_outbox_reply_without_a_last_sender_says_nobody(tmp_path):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    _spool(tmp_path, "r1", {"to": "last", "text": "kto tu?"})
    bridge.drain_outbox(tmp_path)
    assert http.calls == []
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "nobody"}
    assert not (tmp_path / "r1.json").exists()


def test_outbox_reply_failed_send_is_recorded(tmp_path, caplog):
    def http(url: str, data: bytes | None, timeout: float) -> bytes:
        method = url.rsplit("/", 1)[-1]
        params = json.loads(data.decode()) if data else {}
        if method == "sendMessage" and params.get("text") == "hej":
            return json.dumps({"ok": False,
                               "description": "bot was blocked"}).encode()
        return json.dumps({"ok": True, "result": {}}).encode()

    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    bridge.handle(_update(text="gotowy"))
    _spool(tmp_path, "r1", {"to": "last", "text": "hej"})
    caplog.set_level(logging.DEBUG)
    bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "send_failed"}
    assert not (tmp_path / "r1.json").exists()
    # The reason WORD, not the exception text — the text may carry a chat
    # id or the message itself, and neither may reach the log.
    assert "telegram reply r1: send_failed" in caplog.text
    assert "bot was blocked" not in caplog.text


def test_outbox_reply_to_a_chat_not_on_the_allowlist_is_refused(tmp_path):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    bridge.handle(_update(text="gotowy"))
    _spool(tmp_path, "r1", {"to": 999, "text": "kto tu?"})
    bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "not_allowed"}
    assert [c for c in http.calls
            if c[0] == "sendMessage" and c[1]["chat_id"] == 999] == []
    assert not (tmp_path / "r1.json").exists()


def test_outbox_reply_empty_or_too_long_is_not_sent(tmp_path):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    bridge.handle(_update(text="gotowy"))
    _spool(tmp_path, "r1", {"to": "last", "text": ""})
    _spool(tmp_path, "r2", {"to": "last", "text": "x" * 501})
    bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "empty"}
    assert json.loads((tmp_path / "r2.done.json").read_text()) == {
        "ok": False, "why": "too_long"}
    assert not any(c[0] == "sendMessage" and c[1]["text"] in ("", "x" * 501)
                   for c in http.calls)


def test_outbox_disabled_consumes_and_says_disabled(tmp_path):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None)
    bridge.handle(_update(text="gotowy"))
    _spool(tmp_path, "r1", {"to": "last", "text": "hej"})
    bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "disabled"}
    assert not (tmp_path / "r1.json").exists()
    # The only sendMessage is the ✓ confirmation from handle(): the reply
    # itself is consumed, answered and dropped, never sent.
    assert len([c for c in http.calls if c[0] == "sendMessage"]) == 1


def test_outbox_reply_log_holds_only_the_id_and_the_outcome(tmp_path, caplog):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    bridge.handle(_update(text="gotowy"))
    _spool(tmp_path, "r1", {"to": "last", "text": "będę za godzinę"})
    caplog.set_level(logging.DEBUG)
    bridge.drain_outbox(tmp_path)
    assert "telegram reply r1: sent" in caplog.text
    # Never the message text, never the chat id — at any level.
    assert "będę za godzinę" not in caplog.text
    assert "111" not in caplog.text


def test_outbox_last_sender_is_not_a_stranger(tmp_path):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    bridge.handle(_update(text="gotowy"))             # 111: the last sender
    bridge.handle(_update(chat=999, text="kto tu?"))  # a stranger, rejected
    _spool(tmp_path, "r1", {"to": "last", "text": "tu"})
    bridge.drain_outbox(tmp_path)
    sent = [c for c in http.calls if c[0] == "sendMessage"]
    # The reply goes to the allow-listed sender, not to the stranger: a
    # rejected message must not take over "last".
    assert sent[-1][1] == {"chat_id": 111, "text": "tu"}


def test_outbox_reply_unreadable_is_recorded(tmp_path, caplog):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    (tmp_path / "r1.json").write_text("{nie json", encoding="utf-8")
    caplog.set_level(logging.DEBUG)
    bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "unreadable"}
    assert not (tmp_path / "r1.json").exists()
    assert "telegram reply r1: unreadable" in caplog.text


def test_outbox_request_that_is_not_an_object_is_unreadable(tmp_path, caplog):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    bridge.handle(_update(text="gotowy"))
    # Valid JSON, but not an object: no "to"/"text" to read, so the word
    # "unreadable" — never a crash inside the drain loop.
    (tmp_path / "r1.json").write_text("[1]", encoding="utf-8")
    (tmp_path / "r2.json").write_text('"x"', encoding="utf-8")
    caplog.set_level(logging.DEBUG)
    bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "unreadable"}
    assert json.loads((tmp_path / "r2.done.json").read_text()) == {
        "ok": False, "why": "unreadable"}
    assert not (tmp_path / "r1.json").exists()
    assert not (tmp_path / "r2.json").exists()
    # Only the ✓ confirmation from handle(): no reply was sent for either.
    sent = [c for c in http.calls if c[0] == "sendMessage"
            and "przeczytane" not in c[1]["text"]]
    assert sent == []


def test_outbox_done_write_failure_is_logged_and_the_loop_goes_on(
        tmp_path, caplog, monkeypatch):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    bridge.handle(_update(text="gotowy"))
    _spool(tmp_path, "r1", {"to": "last", "text": "pierwszy"})
    _spool(tmp_path, "r2", {"to": "last", "text": "drugi"})

    real_rename = Path.rename

    def flaky_rename(self, target):
        if self.name == "r1.done.json.tmp":
            raise OSError("disk full")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", flaky_rename)
    caplog.set_level(logging.DEBUG)
    bridge.drain_outbox(tmp_path)  # must not raise
    assert "telegram reply r1: spool_error" in caplog.text
    # The next request is still answered and finished.
    sent = [c for c in http.calls if c[0] == "sendMessage"
            and "przeczytane" not in c[1]["text"]]
    assert [c[1]["text"] for c in sent] == ["pierwszy", "drugi"]
    assert json.loads((tmp_path / "r2.done.json").read_text()) == {
        "ok": True}


def test_outbox_missing_spool_folder_does_not_raise(tmp_path):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    bridge.drain_outbox(tmp_path / "no-such-spool")
    assert http.calls == []


def test_outbox_send_is_not_repeated_when_the_done_write_fails(
        tmp_path, monkeypatch):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    bridge.handle(_update(text="gotowy"))
    _spool(tmp_path, "r1", {"to": "last", "text": "pierwszy"})

    real_rename = Path.rename

    def flaky_rename(self, target):
        if self.name == "r1.done.json.tmp":
            raise OSError("disk full")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", flaky_rename)
    for _ in range(3):
        bridge.drain_outbox(tmp_path)  # must not raise
    sent = [c for c in http.calls
            if c[0] == "sendMessage" and c[1]["text"] == "pierwszy"]
    assert len(sent) == 1
    # The failure after the send loses only the outcome file; the claimed
    # request stays out of the way (a stale sweep removes it later).
    assert not (tmp_path / "r1.json").exists()
    assert (tmp_path / "r1.json.taken").exists()
    assert not (tmp_path / "r1.done.json").exists()


def test_outbox_claim_failure_sends_nothing(tmp_path, caplog, monkeypatch):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    _spool(tmp_path, "r1", {"to": "last", "text": "hej"})

    def broken_rename(self, target):
        raise OSError("busy")

    monkeypatch.setattr(Path, "rename", broken_rename)
    caplog.set_level(logging.DEBUG)
    bridge.drain_outbox(tmp_path)  # must not raise
    assert http.calls == []
    assert "telegram reply r1: spool_error" in caplog.text


def test_outbox_stale_claimed_file_is_swept_without_sending(tmp_path):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True)
    fake_now = 1000.0
    old = tmp_path / "r1.json.taken"
    old.write_text("{}", encoding="utf-8")
    os.utime(old, (fake_now - 120, fake_now - 120))  # a dead round's claim
    fresh = tmp_path / "r2.json.taken"
    fresh.write_text("{}", encoding="utf-8")
    os.utime(fresh, (fake_now - 5, fake_now - 5))
    bridge.drain_outbox(tmp_path, now=lambda: fake_now)
    assert not old.exists()
    assert fresh.exists()  # younger than the stale window: left alone
    assert http.calls == []  # swept, never sent


class _FakeStopEvent:
    """Scripted ``threading.Event``: wait() pops and returns the next answer."""

    def __init__(self, answers: list[bool]) -> None:
        self._answers = list(answers)
        self.waits: list[float] = []

    def wait(self, timeout: float) -> bool:
        self.waits.append(timeout)
        return self._answers.pop(0)


def _reply_bridge(reply_enabled: bool = True) -> Bridge:
    return Bridge(TelegramApi("tok", _FakeHttp()), [111],
                  on_text=lambda s, t: None,
                  on_voice=lambda s, b: None,
                  reply_enabled=reply_enabled)


def test_drain_loop_drains_every_round_until_the_event_is_set(tmp_path):
    bridge = _reply_bridge()
    bridge.handle(_update(text="gotowy"))
    _spool(tmp_path, "r1", {"to": "last", "text": "będę za godzinę"})
    drains: list[Path] = []
    real_drain = bridge.drain_outbox
    bridge.drain_outbox = (  # type: ignore[method-assign]
        lambda spool: (drains.append(spool), real_drain(spool))[1])
    event = _FakeStopEvent([False, False, True])
    _drain_spool_loop(bridge, tmp_path, event)
    assert drains == [tmp_path, tmp_path]
    # Three waits for two rounds: the last one (True) is what ends the loop.
    assert event.waits == [1.0, 1.0, 1.0]  # no real sleeping in the test
    # The first round already answered the dictated reply.
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {"ok": True}


def test_drain_loop_survives_a_failing_round(caplog, tmp_path):
    bridge = _reply_bridge()

    def boom(spool: Path) -> None:
        raise RuntimeError("nope")

    bridge.drain_outbox = boom  # type: ignore[method-assign]
    event = _FakeStopEvent([False, True])
    caplog.set_level(logging.DEBUG)
    _drain_spool_loop(bridge, tmp_path, event)
    assert "spool_error" in caplog.text
    assert len(event.waits) == 2  # the loop went on after the bad round


@pytest.mark.parametrize("reply_enabled", [True, False])
def test_drain_thread_runs_whether_replies_are_on_or_off(reply_enabled,
                                                          tmp_path):
    thread = _start_drain_thread(_reply_bridge(reply_enabled),
                                 tmp_path / "out", tmp_path / "read")
    assert thread.daemon  # a stray drainer must never hold the process open
    assert thread.is_alive()


def test_drain_loop_drains_the_read_spool_too(tmp_path):
    bridge = _reply_bridge()
    bridge.handle(_update(text="gotowy"))
    out_dir = tmp_path / "out"
    read_dir = tmp_path / "read"
    out_dir.mkdir()
    read_dir.mkdir()
    _spool(read_dir, "r1", {"what": "last"})
    _drain_spool_loop(bridge, out_dir, _FakeStopEvent([False, True]),
                      read_dir)
    assert json.loads((read_dir / "r1.done.json").read_text()) == {
        "ok": True, "count": 1}


def test_read_and_out_requests_are_answered_when_replies_are_off(tmp_path):
    bridge = _reply_bridge(False)
    bridge.handle(_update(text="gotowy"))
    out_dir = tmp_path / "out"
    read_dir = tmp_path / "read"
    out_dir.mkdir()
    read_dir.mkdir()
    _spool(read_dir, "r1", {"what": "last"})
    _spool(out_dir, "r2", {"to": "last", "text": "cześć"})
    _drain_spool_loop(bridge, out_dir, _FakeStopEvent([False, True]),
                      read_dir)
    assert json.loads((read_dir / "r1.done.json").read_text()) == {
        "ok": True, "count": 1}
    assert json.loads((out_dir / "r2.done.json").read_text()) == {
        "ok": False, "why": "disabled"}


def test_a_failing_outbox_drain_does_not_skip_read_drain(caplog, tmp_path):
    bridge = _reply_bridge()
    bridge.handle(_update(text="gotowy"))
    out_dir = tmp_path / "out"
    read_dir = tmp_path / "read"
    out_dir.mkdir()
    read_dir.mkdir()
    _spool(read_dir, "r1", {"what": "last"})
    reads: list[Path] = []
    real_read = bridge.drain_read
    bridge.drain_outbox = lambda spool: (_ for _ in ()).throw(  # type: ignore[method-assign]
        RuntimeError("nope"))
    bridge.drain_read = (  # type: ignore[method-assign]
        lambda spool: (reads.append(spool), real_read(spool))[1])
    caplog.set_level(logging.DEBUG)
    _drain_spool_loop(bridge, out_dir, _FakeStopEvent([False, True]),
                      read_dir)
    assert reads == [read_dir]  # the read round still happened
    assert "spool_error" in caplog.text
    assert json.loads((read_dir / "r1.done.json").read_text())["ok"] is True


def test_a_failing_read_drain_does_not_skip_outbox_drain(caplog, tmp_path):
    bridge = _reply_bridge()
    bridge.handle(_update(text="gotowy"))
    out_dir = tmp_path / "out"
    read_dir = tmp_path / "read"
    out_dir.mkdir()
    read_dir.mkdir()
    _spool(out_dir, "r2", {"to": "last", "text": "cześć"})
    drains: list[Path] = []
    real_outbox = bridge.drain_outbox
    bridge.drain_read = lambda spool: (_ for _ in ()).throw(  # type: ignore[method-assign]
        RuntimeError("nope"))
    bridge.drain_outbox = (  # type: ignore[method-assign]
        lambda spool: (drains.append(spool), real_outbox(spool))[1])
    caplog.set_level(logging.DEBUG)
    _drain_spool_loop(bridge, out_dir, _FakeStopEvent([False, True]),
                      read_dir)
    assert drains == [out_dir]  # the outbox round still happened
    assert "spool_error" in caplog.text
    assert json.loads((out_dir / "r2.done.json").read_text()) == {"ok": True}


def test_drain_loop_without_a_read_spool_does_not_drain_read(tmp_path):
    bridge = _reply_bridge()
    calls: list[Path] = []
    bridge.drain_read = lambda spool: calls.append(spool)  # type: ignore[method-assign]
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    _drain_spool_loop(bridge, out_dir, _FakeStopEvent([False, True]))
    assert calls == []


_LAST_FILE = "telegram-last.json"


def _last_file_bridge(tmp_path, reply_enabled=True):
    return Bridge(TelegramApi("tok", _FakeHttp()), [111],
                  on_text=lambda s, t: None,
                  on_voice=lambda s, b: None,
                  reply_enabled=reply_enabled,
                  last_file=tmp_path / _LAST_FILE)


def test_last_file_holds_only_the_name_after_an_allowlisted_message(tmp_path):
    last = tmp_path / _LAST_FILE
    bridge = _last_file_bridge(tmp_path)
    bridge.handle(_update(text="gotowy"))
    assert json.loads(last.read_text(encoding="utf-8")) == {"name": "Beret"}
    # Every allow-listed message refreshes it — name only, never a chat id
    # or the text: the orchestrator may say WHO, not what.
    bridge.handle({"update_id": 8,
                   "message": {"chat": {"id": 111},
                               "from": {"first_name": "Ola"},
                               "text": "hej"}})
    assert json.loads(last.read_text(encoding="utf-8")) == {"name": "Ola"}


def test_stranger_message_writes_no_last_file(tmp_path):
    last = tmp_path / _LAST_FILE
    bridge = _last_file_bridge(tmp_path)
    assert bridge.handle(_update(chat=999, text="kto tu?")) == "rejected"
    assert not last.exists()


def test_reply_disabled_writes_no_last_file(tmp_path):
    last = tmp_path / _LAST_FILE
    bridge = _last_file_bridge(tmp_path, reply_enabled=False)
    assert bridge.handle(_update(text="gotowy")) == "spoken"
    assert not last.exists()


def test_failing_last_file_write_does_not_stop_the_bridge(
        tmp_path, caplog, monkeypatch):
    spoken: list[tuple[str, str]] = []
    bridge = Bridge(TelegramApi("tok", _FakeHttp()), [111],
                    on_text=lambda s, t: spoken.append((s, t)),
                    on_voice=lambda s, b: None,
                    reply_enabled=True,
                    last_file=tmp_path / _LAST_FILE)

    def broken_write(self, data, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", broken_write)
    caplog.set_level(logging.DEBUG)
    assert bridge.handle(_update(text="gotowy")) == "spoken"
    assert spoken == [("Beret", "gotowy")]
    assert "spool_error" in caplog.text
    assert "Beret" not in caplog.text  # the log holds no name
    assert "111" not in caplog.text    # nor the chat id


def test_failing_last_file_removal_at_start_does_not_stop_the_bridge(
        tmp_path, caplog, monkeypatch):
    last = tmp_path / _LAST_FILE
    last.write_text('{"name": "Kim"}', encoding="utf-8")

    def broken_unlink(self, missing_ok=False):
        raise OSError("busy")

    monkeypatch.setattr(Path, "unlink", broken_unlink)
    caplog.set_level(logging.DEBUG)
    _last_file_bridge(tmp_path)  # must not raise
    assert "spool_error" in caplog.text
    assert last.exists()


def test_start_removes_an_old_last_file(tmp_path):
    last = tmp_path / _LAST_FILE
    last.write_text('{"name": "Kim"}', encoding="utf-8")
    _last_file_bridge(tmp_path)
    assert not last.exists()  # after a restart there is nobody to answer


def _contacts_bridge(http, allowlist, contacts):
    return Bridge(TelegramApi("tok", http), allowlist,
                  on_text=lambda s, t: None,
                  on_voice=lambda s, b: None,
                  reply_enabled=True, contacts=contacts)


ANNA = {"name": "Anna", "aliases": ["Ani"], "chat": 111}
OLEK = {"name": "Olek", "aliases": [], "chat": 222}


_CONTACTS_FILE = "telegram-contacts.json"


def _contacts_file_bridge(tmp_path, reply_enabled=True,
                          allowlist=(111,), contacts=(ANNA,)):
    return Bridge(TelegramApi("tok", _FakeHttp()), list(allowlist),
                  on_text=lambda s, t: None,
                  on_voice=lambda s, b: None,
                  reply_enabled=reply_enabled,
                  contacts=list(contacts),
                  contacts_file=tmp_path / _CONTACTS_FILE)


def test_contacts_file_holds_names_and_aliases_but_no_chat_id(tmp_path):
    contacts_file = tmp_path / _CONTACTS_FILE
    _contacts_file_bridge(tmp_path, allowlist=[111, 222],
                          contacts=[ANNA, OLEK])
    assert json.loads(contacts_file.read_text(encoding="utf-8")) == {
        "contacts": [{"name": "Anna", "aliases": ["Ani"]},
                     {"name": "Olek", "aliases": []}]}
    text = contacts_file.read_text(encoding="utf-8")
    assert "111" not in text and "222" not in text  # never a chat id


def test_contacts_file_not_written_when_reply_disabled(tmp_path):
    _contacts_file_bridge(tmp_path, reply_enabled=False)
    assert not (tmp_path / _CONTACTS_FILE).exists()


def test_start_removes_an_old_contacts_file(tmp_path):
    old = tmp_path / _CONTACTS_FILE
    old.write_text('{"stale": true}', encoding="utf-8")
    _contacts_file_bridge(tmp_path, reply_enabled=False)
    assert not old.exists()


def test_start_rewrites_an_old_contacts_file_when_reply_enabled(tmp_path):
    old = tmp_path / _CONTACTS_FILE
    old.write_text('{"stale": true}', encoding="utf-8")
    _contacts_file_bridge(tmp_path, contacts=[ANNA])
    assert json.loads(old.read_text(encoding="utf-8")) == {
        "contacts": [{"name": "Anna", "aliases": ["Ani"]}]}


def test_contacts_file_drops_a_contact_off_the_allowlist(tmp_path):
    contacts_file = tmp_path / _CONTACTS_FILE
    _contacts_file_bridge(tmp_path, allowlist=[111], contacts=[ANNA, OLEK])
    assert json.loads(contacts_file.read_text(encoding="utf-8")) == {
        "contacts": [{"name": "Anna", "aliases": ["Ani"]}]}


def test_failing_contacts_file_write_does_not_stop_the_bridge(
        tmp_path, caplog):
    missing = tmp_path / "no-such-folder" / _CONTACTS_FILE
    caplog.set_level(logging.DEBUG)
    bridge = Bridge(TelegramApi("tok", _FakeHttp()), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None,
                    reply_enabled=True,
                    contacts=[ANNA],
                    contacts_file=missing)  # must not raise
    assert bridge is not None
    assert "spool_error" in caplog.text
    assert "Anna" not in caplog.text  # the log holds no name


def test_outbox_reply_to_a_contact_name_resolves_to_its_chat(tmp_path):
    http = _FakeHttp()
    bridge = _contacts_bridge(http, [111], [ANNA])
    _spool(tmp_path, "r1", {"to": "anna", "text": "hi"})
    bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text())["ok"] is True
    sends = [c for c in http.calls if c[0] == "sendMessage"]
    assert len(sends) == 1
    assert sends[0][1]["chat_id"] == 111
    assert not (tmp_path / "r1.json").exists()


def test_outbox_reply_to_an_unknown_contact_name_is_no_contact(tmp_path):
    http = _FakeHttp()
    bridge = _contacts_bridge(http, [111], [ANNA])
    _spool(tmp_path, "r1", {"to": "Zenon", "text": "hi"})
    bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "no_contact"}
    assert [c for c in http.calls if c[0] == "sendMessage"] == []
    assert not (tmp_path / "r1.json").exists()


def test_outbox_a_contact_off_the_allowlist_is_dropped_with_a_count_warning(
        tmp_path, caplog):
    http = _FakeHttp()
    with caplog.at_level(logging.WARNING):
        bridge = _contacts_bridge(http, [111], [ANNA, OLEK])
        _spool(tmp_path, "r1", {"to": "Olek", "text": "hi"})
        bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "no_contact"}
    warns = [r.getMessage() for r in caplog.records
             if r.levelno == logging.WARNING]
    assert len(warns) == 1
    assert "1" in warns[0]
    assert "Olek" not in warns[0]
    assert "222" not in warns[0]


def test_outbox_a_contact_name_send_does_not_log_the_name_or_chat(
        tmp_path, caplog):
    http = _FakeHttp()
    bridge = _contacts_bridge(http, [111], [ANNA])
    with caplog.at_level(logging.INFO):
        _spool(tmp_path, "r1", {"to": "anna", "text": "hi"})
        bridge.drain_outbox(tmp_path)
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "anna" not in logged.casefold()
    assert "111" not in logged
    assert "hi" not in logged


def test_bridge_contacts_keeps_only_wellformed_entries(tmp_path):
    http = _FakeHttp()
    bridge = _contacts_bridge(
        http, [111],
        [{"aliases": []}, {"name": "X", "chat": "abc"}, "junk", ANNA])
    _spool(tmp_path, "r1", {"to": "anna", "text": "hi"})
    bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text())["ok"] is True
    sends = [c for c in http.calls if c[0] == "sendMessage"]
    assert len(sends) == 1
    assert sends[0][1]["chat_id"] == 111


def test_outbox_a_contact_alias_is_not_resolved(tmp_path):
    http = _FakeHttp()
    bridge = _contacts_bridge(http, [111], [ANNA])
    _spool(tmp_path, "r1", {"to": "Ani", "text": "hi"})
    bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "no_contact"}
    assert [c for c in http.calls if c[0] == "sendMessage"] == []


LASTY = {"name": "last", "aliases": [], "chat": 111}


def test_a_contact_named_last_or_digits_only_is_dropped(tmp_path, caplog):
    http = _FakeHttp()
    names = ["last", " Last ", "LAST", "123", " 222 "]
    with caplog.at_level(logging.WARNING):
        bridge = _contacts_bridge(
            http, [111, 222],
            [{"name": n, "aliases": [], "chat": 111} for n in names])
        for i, n in enumerate(names):
            _spool(tmp_path, f"r{i}", {"to": n, "text": "hi"})
        bridge.drain_outbox(tmp_path)
    warns = [r.getMessage() for r in caplog.records
             if r.levelno == logging.WARNING]
    assert len(warns) == 1
    assert str(len(names)) in warns[0]
    # Never by name: "last" means the last sender (none here), a digits-only
    # name is read as a chat id — 222 is allow-listed, 123 is not.
    whys = [json.loads((tmp_path / f"r{i}.done.json").read_text())
            for i in range(len(names))]
    assert whys == [{"ok": False, "why": "nobody"},
                    {"ok": False, "why": "no_contact"},
                    {"ok": False, "why": "no_contact"},
                    {"ok": False, "why": "not_allowed"},
                    {"ok": True}]
    sent = [c for c in http.calls if c[0] == "sendMessage"]
    assert [c[1]["chat_id"] for c in sent] == [222]  # never chat 111 by name


def test_a_dropped_contact_is_absent_from_the_contacts_file(tmp_path):
    contacts_file = tmp_path / _CONTACTS_FILE
    _contacts_file_bridge(tmp_path, allowlist=[111, 222],
                          contacts=[LASTY, ANNA])
    assert json.loads(contacts_file.read_text(encoding="utf-8")) == {
        "contacts": [{"name": "Anna", "aliases": ["Ani"]}]}


def test_a_normal_contact_beside_a_dropped_one_still_works_by_name(
        tmp_path):
    http = _FakeHttp()
    bridge = _contacts_bridge(http, [111, 222], [LASTY, ANNA])
    _spool(tmp_path, "r1", {"to": "anna", "text": "hi"})
    bridge.drain_outbox(tmp_path)
    assert json.loads((tmp_path / "r1.done.json").read_text())["ok"] is True
    assert [c for c in http.calls if c[0] == "sendMessage"][0][1]["chat_id"] \
        == 111


def _read_bridge(spoken, reply_enabled=False):
    return Bridge(TelegramApi("tok", _FakeHttp()), [111],
                  on_text=lambda s, t: spoken.append((s, t)),
                  on_voice=lambda s, o: None,
                  reply_enabled=reply_enabled)


def test_read_back_last_speaks_only_the_newest(tmp_path):
    spoken = []
    b = _read_bridge(spoken)
    b.handle(_update(text="one"))
    b.handle(_update(text="two"))
    n = len(spoken)
    _spool(tmp_path, "r1", {"what": "last"})
    b.drain_read(tmp_path)
    assert spoken[n:] == [("Beret", "two")]
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": True, "count": 1}
    assert not (tmp_path / "r1.json").exists()


def test_read_back_all_speaks_everything_oldest_first(tmp_path):
    spoken = []
    b = _read_bridge(spoken)
    for text in ("one", "two", "three"):
        b.handle(_update(text=text))
    n = len(spoken)
    _spool(tmp_path, "r1", {"what": "all"})
    b.drain_read(tmp_path)
    assert spoken[n:] == [("Beret", "one"), ("Beret", "two"),
                          ("Beret", "three")]
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": True, "count": 3}
    assert not (tmp_path / "r1.json").exists()


def test_read_back_with_nothing_remembered_counts_zero(tmp_path):
    spoken = []
    b = _read_bridge(spoken)
    _spool(tmp_path, "r1", {"what": "all"})
    b.drain_read(tmp_path)
    assert spoken == []
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": True, "count": 0}


def test_read_back_keeps_only_the_last_20(tmp_path):
    spoken = []
    b = _read_bridge(spoken)
    for i in range(1, 26):
        b.handle(_update(text=f"msg{i}"))
    _spool(tmp_path, "r1", {"what": "all"})
    b.drain_read(tmp_path)
    replayed = spoken[25:]
    assert len(replayed) == 20
    assert replayed[0] == ("Beret", "msg6")


def test_read_back_forgets_strangers_and_voice_notes(tmp_path):
    spoken = []
    b = _read_bridge(spoken)
    b.handle(_update(text="kept"))
    b.handle(_update(chat=999, text="stranger"))
    b.handle(_update(voice={"file_id": "F1", "duration": 60}))
    _spool(tmp_path, "r1", {"what": "all"})
    b.drain_read(tmp_path)
    assert spoken == [("Beret", "kept"), ("Beret", "kept")]


@pytest.mark.parametrize("body", [
    json.dumps({"what": "everything"}),
    json.dumps([1, 2]),
    "not json at all",
])
def test_read_back_unreadable_requests_are_recorded(tmp_path, body):
    spoken = []
    b = _read_bridge(spoken)
    b.handle(_update(text="one"))
    (tmp_path / "r1.json").write_text(body, encoding="utf-8")
    b.drain_read(tmp_path)
    assert spoken == [("Beret", "one")]
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "unreadable"}
    assert not (tmp_path / "r1.json").exists()
    assert not (tmp_path / "r1.json.taken").exists()


def test_read_back_a_raising_speaker_is_recorded(tmp_path):
    spoken = []
    boom = []

    def on_text(s, t):
        spoken.append((s, t))
        if boom:
            raise RuntimeError("speaker broke")

    b = Bridge(TelegramApi("tok", _FakeHttp()), [111],
               on_text=on_text, on_voice=lambda s, o: None)
    b.handle(_update(text="one"))
    boom.append(True)
    _spool(tmp_path, "r1", {"what": "all"})
    b.drain_read(tmp_path)  # must not raise
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": False, "why": "speak_failed"}
    assert not (tmp_path / "r1.json").exists()


@pytest.mark.parametrize("reply_enabled", [False, True])
def test_read_back_works_with_or_without_reply(reply_enabled, tmp_path):
    spoken = []
    b = _read_bridge(spoken, reply_enabled=reply_enabled)
    b.handle(_update(text="one"))
    _spool(tmp_path, "r1", {"what": "last"})
    b.drain_read(tmp_path)
    assert spoken[-1] == ("Beret", "one")
    assert json.loads((tmp_path / "r1.done.json").read_text()) == {
        "ok": True, "count": 1}


def test_read_back_log_holds_id_and_number_only(tmp_path, caplog):
    spoken = []
    b = _read_bridge(spoken)
    b.handle(_update(text="taina wiadomość"))
    _spool(tmp_path, "r1", {"what": "last"})
    caplog.set_level(logging.INFO)
    b.drain_read(tmp_path)
    assert "telegram read r1: 1" in caplog.text
    assert "Beret" not in caplog.text
    assert "taina" not in caplog.text


def test_read_back_sweeps_a_stale_claim(tmp_path):
    spoken = []
    b = _read_bridge(spoken)
    b.handle(_update(text="one"))
    stale = tmp_path / "x.json.taken"
    stale.write_text(json.dumps({"what": "all"}), encoding="utf-8")
    os.utime(stale, (0, 0))
    b.drain_read(tmp_path)
    assert not stale.exists()
    assert [t for _, t in spoken] == ["one"]


def test_read_back_makes_no_api_call(tmp_path):
    http = _FakeHttp()
    spoken = []
    b = Bridge(TelegramApi("tok", http), [111],
               on_text=lambda s, t: spoken.append((s, t)),
               on_voice=lambda s, o: None)
    b.handle(_update(text="one"))
    n = len(http.calls)
    _spool(tmp_path, "r1", {"what": "all"})
    b.drain_read(tmp_path)
    assert len(http.calls) == n


def test_read_back_with_a_missing_spool_does_not_raise(tmp_path):
    spoken = []
    b = _read_bridge(spoken)
    b.handle(_update(text="one"))
    b.drain_read(tmp_path / "no-such-spool")
    assert [t for _, t in spoken] == ["one"]
