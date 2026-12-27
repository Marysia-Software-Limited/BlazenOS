"""The text door's HTTP side (docs/04-VOICE-PIPELINE.md "Typed commands"): who may
come in, and what the sender gets. The orchestrator is a thread that answers the
spool. Synthetic sentences and tokens only.
"""
from __future__ import annotations

import http.client
import json
import logging
import runpy
import stat
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from blazend.domains.systems.adapters.rpi5.textdoor import DoorConfig, inbox, outbox, put, take
from blazend.domains.systems.adapters.rpi5.textdoor import __main__ as door_main
from blazend.domains.systems.adapters.rpi5.textdoor.__main__ import MAX_BODY, TextDoor, servers

REPO = Path(__file__).resolve().parents[3]
FULL, SHAREABLE = "f" * 40, "s" * 40
SHIPPED = yaml.safe_load((REPO / "configs/textdoor.yaml").read_text(encoding="utf-8"))
ON = {**SHIPPED, "enabled": True, "port": 0, "timeout_s": 5}


class Client:
    def __init__(self, door: TextDoor) -> None:
        [self.server] = servers(door)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def request(self, method: str, path: str, body: bytes = b"",
                headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection(*self.server.server_address[:2], timeout=10)
        conn.request(method, path, body, headers or {})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def command(self, body: Any, token: str | None = FULL) -> tuple[int, dict[str, Any]]:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.request("POST", "/v1/command", data,
                            {"Authorization": f"Bearer {token}"} if token is not None else {})


@pytest.fixture
def open_door(tmp_path: Path) -> Iterator[Callable[..., Client]]:
    clients: list[Client] = []

    def start(token: str = FULL, **cfg: Any) -> Client:
        door = TextDoor(DoorConfig.from_dict({**ON, **cfg}), token, SHAREABLE, tmp_path)
        clients.append(Client(door))
        return clients[-1]

    yield start
    for c in clients:
        c.server.shutdown()
        c.server.server_close()


def answer_one(runtime: Path, **answer: Any) -> tuple[threading.Thread, list[dict[str, Any]]]:
    """Play the orchestrator for one request; returns what it was asked."""
    asked: list[dict[str, Any]] = []

    def work() -> None:
        end = time.monotonic() + 5
        while time.monotonic() < end:
            for f in inbox(runtime).glob("*.json"):
                asked.append(json.loads(f.read_text(encoding="utf-8")))
                asked[-1]["mode"] = stat.S_IMODE(f.stat().st_mode)
                take(f)
                put(outbox(runtime), f.stem, answer)
                return
            time.sleep(0.02)

    t = threading.Thread(target=work)
    t.start()
    return t, asked


def spools_empty(runtime: Path) -> bool:
    return not [*inbox(runtime).iterdir(), *outbox(runtime).iterdir()]


# -- the happy path ---------------------------------------------------------

def test_a_command_comes_back_with_its_answer(open_door, tmp_path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    t, asked = answer_one(tmp_path, reply="Jest dziesiąta.", intent="time_query",
                          handled=True, lang="pl")
    status, got = open_door().command({"text": "  która godzina ", "lang": "pl"})
    t.join()
    assert (status, got) == (200, {"reply": "Jest dziesiąta.", "intent": "time_query",
                                   "handled": True, "lang": "pl"})
    assert asked[0]["text"] == "która godzina" and asked[0]["lang"] == "pl"
    assert abs(asked[0]["ts"] - time.time()) < 10 and asked[0]["mode"] == 0o600
    assert spools_empty(tmp_path)
    assert "time_query" in caplog.text
    assert "godzina" not in caplog.text and FULL not in caplog.text


def test_the_language_defaults_to_what_she_speaks_now(open_door, tmp_path) -> None:
    client = open_door()
    for marker, expected in ((None, "pl"), ("en", "en")):
        if marker:
            (tmp_path / "language").write_text(marker)
        t, asked = answer_one(tmp_path, reply="", intent=None, handled=True, lang=expected)
        assert client.command({"text": "x"})[0] == 200
        t.join()
        assert asked[0]["lang"] == expected


# -- who may come in --------------------------------------------------------

@pytest.mark.parametrize(("token", "status"), [
    (None, 401), ("", 401), ("wrong", 401), (FULL + "x", 401), ("żółw", 401), (SHAREABLE, 403)])
def test_only_the_full_token_opens(open_door, tmp_path, token, status) -> None:
    header = {} if token is None else {"Authorization": f"Bearer {token}".encode()}
    got, body = open_door().request("POST", "/v1/command", b'{"text": "stop"}', header)
    assert got == status and "reply" not in body
    assert spools_empty(tmp_path)


def test_another_scheme_is_no_token(open_door) -> None:
    assert open_door().request("POST", "/v1/command", b"{}",
                               {"Authorization": f"Basic {FULL}"})[0] == 401


def test_the_address_is_judged_before_the_token(open_door, monkeypatch) -> None:
    client = open_door(allow_from=["10.9.0.0/16"])
    monkeypatch.setattr(TextDoor, "_refuse_token",
                        lambda *_a: pytest.fail("looked at the token"))
    assert client.command({"text": "stop"})[0] == 403
    assert client.request("GET", "/healthz")[0] == 403


def test_networks() -> None:
    cfg = DoorConfig.from_dict({**ON, "allow_from": ["192.0.2.0/24", "::1", "fe80::/10"]})
    allowed = ("192.0.2.7", "::ffff:192.0.2.7", "::1", "fe80::1%eth0")
    assert all(cfg.allows(a) for a in allowed)
    assert not any(cfg.allows(a) for a in ("198.51.100.1", "127.0.0.1", "", "nonsense"))
    nobody = DoorConfig.from_dict({**ON, "allow_from": []})
    assert not nobody.allows("127.0.0.1")
    with pytest.raises(ValueError):
        DoorConfig.from_dict({**ON, "allow_from": ["192.0.2.1/24"]})


def test_a_closed_door_takes_nothing(open_door, tmp_path) -> None:
    assert open_door(enabled=False).command({"text": "stop"})[0] == 503
    assert open_door(token="").command({"text": "stop"}, token="")[0] == 503
    assert spools_empty(tmp_path)


def test_the_rate_counts_commands_with_a_valid_token(open_door, tmp_path) -> None:
    client = open_door(rate={"max_per_minute": 2}, timeout_s=0)
    assert [client.command({"text": "stop"}, token="wrong")[0] for _ in range(3)] == [401] * 3
    assert [client.command({"text": "stop"})[0] for _ in range(3)] == [503, 503, 429]
    assert spools_empty(tmp_path)


# -- what may come in -------------------------------------------------------

@pytest.mark.parametrize("body", [
    b"", b"nonsense", b"[]", b"\xff", {}, {"text": ""}, {"text": "  "}, {"text": 7},
    {"text": "stop", "lang": "de"}, {"text": "stop", "lang": ["pl"]}, {"text": "x" * 501}])
def test_a_bad_request_is_refused(open_door, tmp_path, body) -> None:
    assert open_door().command(body)[0] == 400
    assert spools_empty(tmp_path)


def test_http_edges(open_door) -> None:
    client = open_door()
    assert client.request("GET", "/healthz") == (200, {"ok": True})
    assert client.request("GET", "/v1/command")[0] == 404
    assert client.request("POST", "/v1/other", b"{}")[0] == 404
    assert client.request("POST", "/v1/command", b"",
                          {"Content-Length": str(MAX_BODY + 1)})[0] == 413
    assert client.request("POST", "/v1/command", b"", {"Content-Length": "-1"})[0] == 411


# -- no answer --------------------------------------------------------------

def test_a_command_that_never_began_is_withdrawn(open_door, tmp_path) -> None:
    status, got = open_door(timeout_s=0.3).command({"text": "stop", "lang": "en"})
    assert status == 503 and got["handled"] is False and "try again" in got["reply"]
    assert spools_empty(tmp_path)


def test_a_command_still_running_is_not_called_undone(open_door, tmp_path) -> None:
    client = open_door(timeout_s=0.6)
    stop = threading.Event()

    def begin() -> None:  # takes the request and does not come back
        while not stop.is_set():
            for f in inbox(tmp_path).glob("*.json"):
                take(f)
            time.sleep(0.02)

    t = threading.Thread(target=begin)
    t.start()
    status, got = client.command({"text": "stop", "lang": "pl"})
    stop.set()
    t.join()
    assert status == 503 and got["reply"] == "Jeszcze nad tym pracuję. Odpowiem w domu."


def test_an_answer_nobody_fetched_does_not_stay(open_door, tmp_path) -> None:
    import os

    old = put(outbox(tmp_path), "old", {"reply": "x"})
    os.utime(old, (time.time() - 3600,) * 2)
    fresh = put(outbox(tmp_path), "fresh", {"reply": "x"})
    open_door(timeout_s=0).command({"text": "stop"})
    assert not old.exists() and fresh.exists()


# -- the program ------------------------------------------------------------

def test_the_shipped_door_is_shut_and_local() -> None:
    cfg = DoorConfig.from_dict(SHIPPED)
    assert cfg.enabled is False and cfg.listen == ("127.0.0.1",)
    assert cfg.allows("127.0.0.1") and not cfg.allows("192.168.50.20")


@pytest.mark.parametrize(("cfg", "env", "code"), [
    ({}, {"BLAZEN_GATEWAY_TOKEN": FULL}, 0),                                 # off
    ({"enabled": True}, {}, 2),                                              # no token
    ({"enabled": True}, {"BLAZEN_GATEWAY_TOKEN": " "}, 2),
    ({"enabled": True}, {"BLAZEN_GATEWAY_TOKEN": FULL,
                         "BLAZEN_GATEWAY_TOKEN_SHAREABLE": FULL}, 2),
    ({"enabled": True, "allow_from": ["home"]}, {"BLAZEN_GATEWAY_TOKEN": FULL}, 2),
    ({"enabled": True, "listen": ["203.0.113.1"]}, {"BLAZEN_GATEWAY_TOKEN": FULL}, 1),
])
def test_when_the_program_does_not_listen(monkeypatch, tmp_path, cfg, env, code) -> None:
    for name in ("textdoor", "system", "phrases"):
        data = yaml.safe_load((REPO / f"configs/{name}.yaml").read_text(encoding="utf-8"))
        if name == "textdoor":
            data |= cfg
        (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(tmp_path))
    monkeypatch.delenv("BLAZEN_GATEWAY_TOKEN_SHAREABLE", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert door_main.main() == code


# -- scripts/jessica-text ---------------------------------------------------

def test_the_command_line_tool(open_door, tmp_path, monkeypatch, capsys) -> None:
    tool = runpy.run_path(str(REPO / "scripts/jessica-text"))["main"]
    client = open_door()
    url = f"http://127.0.0.1:{client.server.server_address[1]}"
    monkeypatch.delenv("BLAZEN_GATEWAY_TOKEN", raising=False)
    assert tool(["stop", "--url", url]) == 2
    monkeypatch.setenv("BLAZEN_GATEWAY_TOKEN", FULL)
    t, asked = answer_one(tmp_path, reply="Done.", intent="stop_talking", handled=True, lang="en")
    assert tool(["stop", "--lang", "en", "--url", url]) == 0
    t.join()
    assert asked[0]["text"] == "stop" and asked[0]["lang"] == "en"
    monkeypatch.setenv("BLAZEN_GATEWAY_TOKEN", SHAREABLE)
    assert tool(["stop", "--url", url]) == 2
    assert tool(["stop", "--url", "http://127.0.0.1:1"]) == 2
    out, err = capsys.readouterr()
    assert out == "Done.\n" and FULL not in err and SHAREABLE not in err
