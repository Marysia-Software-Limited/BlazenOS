"""``blazend-textdoor`` — typed commands over HTTP (see the package docstring).

``POST /v1/command`` ``{"text": …, "lang": "pl"|"en"}`` with the owner's gateway
token → ``{"reply", "intent", "handled", "lang"}``; ``GET /healthz``. A caller is
judged by address first, then by token, then by rate. The sentence itself is
never logged, only its length and what became of it.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import socket
import sys
import threading
import time
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from blazend.config import load
from blazend.i18n import msg
from blazend.ipc import runtime_dir

from . import DoorConfig, inbox, outbox, put, take

log = logging.getLogger("blazend.textdoor")

LANGS = ("pl", "en")
MAX_BODY = 16 * 1024
_POLL_S = 0.1
_CLIENT_TIMEOUT_S = 10.0  # a client that stops sending
_KEEP_ANSWER_S = 600.0    # an answer whose sender had gone

Answer = tuple[int, dict[str, Any]]


class TextDoor:
    """Everything but the HTTP: who may come in, and the hand-off."""

    def __init__(self, cfg: DoorConfig, token: str, shareable: str = "",
                 runtime: Path | None = None) -> None:
        self.cfg = cfg
        self._token = token.strip()
        self._shareable = shareable.strip()
        self._runtime = runtime or runtime_dir()
        self._recent: deque[float] = deque()
        self._lock = threading.Lock()

    def command(self, caller: str, authorization: str, body: bytes) -> Answer:
        if not self.cfg.allows(caller):
            log.warning("refused %s: outside allow_from", caller)
            return 403, {"error": "this address may not use the door"}
        if not self.cfg.enabled or not self._token:
            return 503, {"error": "the text door is off"}
        if refusal := self._refuse_token(caller, authorization):
            return refusal
        if self._over_rate():
            log.warning("refused %s: over the rate", caller)
            return 429, {"error": "too many commands, try again in a minute"}
        try:
            req = json.loads(body)
            text = req["text"].strip()
            lang = req.get("lang") or self._language()
        except (ValueError, KeyError, AttributeError, TypeError):
            return 400, {"error": 'expected {"text": "…", "lang": "pl" | "en"}'}
        if not text:
            return 400, {"error": "text is empty"}
        if len(text) > self.cfg.max_chars:
            return 400, {"error": f"text is longer than {self.cfg.max_chars} characters"}
        if lang not in LANGS:
            return 400, {"error": 'lang must be "pl" or "en"'}
        status, answer = self._hand_over(text, lang)
        log.info("%s: %d chars, intent=%s handled=%s → %d", caller, len(text),
                 answer["intent"], answer["handled"], status)
        return status, answer

    def _refuse_token(self, caller: str, authorization: str) -> Answer | None:
        scheme, _, given = authorization.partition(" ")
        sent = given.strip().encode()
        if scheme.lower() == "bearer" and hmac.compare_digest(sent, self._token.encode()):
            return None
        if (scheme.lower() == "bearer" and self._shareable
                and hmac.compare_digest(sent, self._shareable.encode())):
            log.warning("refused %s: the shareable token", caller)
            return 403, {"error": "this token may not give commands"}
        log.warning("refused %s: no valid token", caller)
        return 401, {"error": "missing or wrong token"}

    def _over_rate(self) -> bool:
        now = time.monotonic()
        with self._lock:
            while self._recent and now - self._recent[0] >= 60.0:
                self._recent.popleft()
            if len(self._recent) >= self.cfg.max_per_minute:
                return True
            self._recent.append(now)
            return False

    def _language(self) -> str:
        """What Jessica speaks now: the orchestrator's marker, else the default."""
        try:
            return (self._runtime / "language").read_text(encoding="utf-8").strip()
        except OSError:
            return str(load("system").get("languages.default", "pl"))

    def _hand_over(self, text: str, lang: str) -> Answer:
        """Through the spool to the orchestrator and back."""
        item = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}"  # sorts by arrival
        out = outbox(self._runtime)
        self._sweep(out)
        deadline = time.monotonic() + self.cfg.timeout_s
        request = put(inbox(self._runtime), item, {
            "id": item, "text": text, "lang": lang, "ts": time.time()})
        answer = out / f"{item}.json"
        while True:
            if answer.exists():
                got = json.loads(answer.read_text(encoding="utf-8"))
                take(answer)
                return 200, {"reply": str(got["reply"]), "intent": got["intent"],
                             "handled": bool(got["handled"]), "lang": str(got["lang"])}
            if time.monotonic() >= deadline:
                break
            time.sleep(_POLL_S)
        # Withdrawn before it began, or she is still at it and answers at home.
        key = "text_door.not_now" if take(request) else "text_door.still_working"
        return 503, {"reply": msg(key, lang), "intent": None, "handled": False, "lang": lang}

    @staticmethod
    def _sweep(out: Path) -> None:
        for f in out.glob("*.json"):
            try:
                if time.time() - f.stat().st_mtime > _KEEP_ANSWER_S:
                    take(f)
            except FileNotFoundError:
                pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: str, port: int, door: TextDoor) -> None:
        self.address_family = socket.AF_INET6 if ":" in address else socket.AF_INET
        self.door = door
        super().__init__((address, port), _Handler)


class _Handler(BaseHTTPRequestHandler):
    # HTTP/1.0: one request per connection, so a refused body cannot be read
    # as the next request.
    server: _Server
    server_version = "blazend-textdoor"
    sys_version = ""
    timeout = _CLIENT_TIMEOUT_S

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return  # TextDoor logs what matters

    def do_GET(self) -> None:
        if not self.server.door.cfg.allows(self.client_address[0]):
            self._send(403, {"error": "this address may not use the door"})
        elif self.path == "/healthz":
            self._send(200, {"ok": True})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if length < 0:
            self._send(411, {"error": "Content-Length is required"})
            return
        if length > MAX_BODY:
            self._send(413, {"error": "the body is too large"})
            return
        # Read even what will be refused: closing on unread data resets the
        # connection and the caller would not see why.
        body = self.rfile.read(length)
        if self.path != "/v1/command":
            self._send(404, {"error": "not found"})
            return
        try:
            status, answer = self.server.door.command(
                self.client_address[0], self.headers.get("Authorization", ""), body)
        except Exception as exc:  # noqa: BLE001 — a message could quote the sentence
            log.error("command failed: %s", type(exc).__name__)
            status, answer = 500, {"error": "internal error"}
        self._send(status, answer)

    def _send(self, status: int, answer: dict[str, Any]) -> None:
        data = json.dumps(answer, ensure_ascii=False).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionError, TimeoutError):
            log.debug("%s left before the answer", self.client_address[0])


def servers(door: TextDoor) -> list[_Server]:
    out = []
    for address in door.cfg.listen:
        try:
            out.append(_Server(address, door.cfg.port, door))
        except OSError as exc:  # e.g. the tailnet address before tailscaled is up
            log.warning("can't listen on %s:%d (%s) — skipped", address, door.cfg.port, exc)
    return out


def main() -> int:
    """0: off. 1: nothing to listen on (systemd tries again). 2: misconfigured."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    try:
        cfg = DoorConfig.load()
    except (ValueError, TypeError) as exc:
        log.error("textdoor.yaml: %s", exc)
        return 2
    if not cfg.enabled:
        log.info("off (textdoor.yaml enabled: false)")
        return 0
    token = os.environ.get("BLAZEN_GATEWAY_TOKEN", "").strip()
    shareable = os.environ.get("BLAZEN_GATEWAY_TOKEN_SHAREABLE", "").strip()
    if not token:
        log.error("BLAZEN_GATEWAY_TOKEN is not set — refusing to start (fail closed)")
        return 2
    if token == shareable:
        log.error("the full and the shareable token are the same — refusing to start")
        return 2
    bound = servers(TextDoor(cfg, token, shareable))
    if not bound:
        log.error("no listen address could be bound")
        return 1
    log.info("listening on port %d (%s), callers from %s", cfg.port,
             ", ".join(str(s.server_address[0]) for s in bound),
             ", ".join(str(n) for n in cfg.allow_from) or "nowhere")
    for server in bound[1:]:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        bound[0].serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
