"""Tier 0 — the Telegram bridge (offline; injected transport)."""
from __future__ import annotations

import json

from blazend.domains.systems.adapters.rpi5.telegram import (
    Bridge,
    TelegramApi,
    parse_update,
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


def test_outbox_reply_failed_send_is_recorded(tmp_path):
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
    bridge.drain_outbox(tmp_path)
    done = json.loads((tmp_path / "r1.done.json").read_text())
    assert done["ok"] is False and done["why"]
    assert not (tmp_path / "r1.json").exists()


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


def test_outbox_disabled_reads_nothing(tmp_path):
    http = _FakeHttp()
    bridge = Bridge(TelegramApi("tok", http), [111],
                    on_text=lambda s, t: None,
                    on_voice=lambda s, b: None)
    bridge.handle(_update(text="gotowy"))
    _spool(tmp_path, "r1", {"to": "last", "text": "hej"})
    bridge.drain_outbox(tmp_path)
    assert (tmp_path / "r1.json").exists()          # untouched
    assert not (tmp_path / "r1.done.json").exists()
    assert len([c for c in http.calls if c[0] == "sendMessage"]) == 1
