"""Telegram bridge — first external comms transport (2026-09-23).

User request 2026-09-22: after node↔node calls, Jessica should be reachable
from the outside world — "telegram bądź dowolny inny". This bridge is the
Bot-API incarnation: a per-node daemon long-polls ``getUpdates`` (works
behind GSM/CGNAT — no webhook, no inbound port) and delivers messages from
an **allowlisted** set of chats to the room:

- a text message is SPOKEN through the announce spool
  ("Wiadomość z Telegrama od …: …");
- a voice message (OGG/Opus) is DECODED (``opusdec``, fallback ``ffmpeg``)
  and PLAYED through the speaker after a spoken intro — the sender's real
  voice in the room, not a transcript.

The sender gets a ✓ confirmation; a chat NOT on the allowlist is ignored
(logged with its id so the operator can extend ``telegram.yaml`` — never
answered, so the bot does not advertise its owner). The bot token lives in
``secrets.env`` (``BLAZEN_TELEGRAM_TOKEN``), never in git.

A dictated reply is SENT from the outgoing spool (``<runtime>/telegram-out/``,
``reply.enabled``) to the last allow-listed sender; with replies on, the
sender's display name also lands in ``<runtime>/telegram-last.json`` (name
only — no chat id, no text), so a later piece can say WHO a reply would go
to without ever learning a chat id. The outcome of every request lands back
in the spool as ``<id>.done.json``.

Real Telegram *calls* are MTProto territory (a bot cannot make them) — this
bridge deliberately starts with messages; ``intercom.yaml``'s peer seam is
where a future call-capable transport plugs in.

The last 20 allow-listed TEXT messages are remembered in memory only, so
"read the recent Telegram messages again" can speak them back — the newest
one, or all of them, oldest first — from a ``{"what": "last" | "all"}``
request in the spool; a restart forgets them.
"""

from __future__ import annotations

import collections
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_API = "https://api.telegram.org"
# Spoken-text cap for an incoming text message (announce channel speaks it);
# an outgoing reply is held to the same cap.
_TEXT_MAX = 500
# Voice notes longer than this are refused (the room is not a podcast venue).
_VOICE_MAX_S = 120
# Suffix of the outcome file the bridge writes next to each spool request.
_DONE_SUFFIX = ".done.json"
# A request is renamed to <id>.json.taken before it is sent, so a failure
# after the send can lose the outcome file but never repeat the message.
# A claimed file older than this is a dead round's leftover, swept unseen.
_TAKEN_SUFFIX = ".json.taken"
_TAKEN_STALE_S = 60.0
# Suffix of a file being written: .tmp then renamed, so a reader never
# sees half a file.
_TMP_SUFFIX = ".tmp"
# The log word for any failing contacts-file operation: the file may be
# missing or stale, but the bridge always keeps running.
_CONTACTS_FILE_FAILED = "telegram: contacts write failed — spool_error"
# The recipient word for "whoever spoke last"; also the one contact name a
# recipient id would steal, so such a contact is dropped at start.
_LAST = "last"
# How many recent allow-listed TEXT messages the read-back can replay: the
# bridge keeps them in memory only, so a restart forgets them.
_RECENT_MAX = 20
# The reason word for a request that is not readable JSON whose "what" is
# "last" or "all" (the outbox answers its bad requests with the same word).
_UNREADABLE = "unreadable"


class TelegramError(RuntimeError):
    """Bot API failure (transport or ok=false)."""


# http(url, data, timeout) -> raw response bytes; injectable for tests.
Http = Callable[[str, bytes | None, float], bytes]


def _urllib_http(url: str, data: bytes | None, timeout: float) -> bytes:
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return bytes(resp.read())
    except (urllib.error.URLError, OSError) as e:  # pragma: no cover - network
        # OSError covers a socket/TLS read that times out *after* the request
        # went out (TimeoutError, ConnectionResetError) — not a URLError, and
        # a long-poll must survive it rather than crash the unit.
        raise TelegramError(f"telegram unreachable: {e}") from e


class TelegramApi:
    """Thin Bot-API client (long-poll getUpdates, sendMessage, file download)."""

    def __init__(self, token: str, http: Http | None = None) -> None:
        if not token:
            raise TelegramError("no bot token (BLAZEN_TELEGRAM_TOKEN)")
        self._token = token
        self._http = http or _urllib_http

    def call(self, method: str, params: dict[str, Any] | None = None,
             *, timeout: float = 30.0) -> Any:
        raw = self._http(f"{_API}/bot{self._token}/{method}",
                         json.dumps(params or {}).encode(), timeout)
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError as e:
            raise TelegramError(f"bad API response: {e}") from e
        if not body.get("ok"):
            raise TelegramError(f"{method}: {body.get('description', 'not ok')}")
        return body.get("result")

    def get_updates(self, offset: int, timeout_s: int) -> list[dict[str, Any]]:
        result = self.call("getUpdates",
                           {"offset": offset, "timeout": timeout_s,
                            "allowed_updates": ["message"]},
                           timeout=timeout_s + 15.0)
        return list(result or [])

    def send_message(self, chat_id: int, text: str) -> None:
        self.call("sendMessage", {"chat_id": chat_id, "text": text})

    def download(self, file_id: str) -> bytes:
        info = self.call("getFile", {"file_id": file_id})
        path = str((info or {}).get("file_path", ""))
        if not path:
            raise TelegramError("getFile returned no file_path")
        return self._http(f"{_API}/file/bot{self._token}/{path}", None, 120.0)


@dataclass
class Incoming:
    """One normalised inbound message."""

    chat_id: int
    sender: str
    kind: str            # "text" | "voice" | "other"
    text: str = ""
    file_id: str = ""
    duration_s: int = 0


def parse_update(update: dict[str, Any]) -> Incoming | None:
    """Normalise a Bot-API update; None for anything that is not a message."""
    m = update.get("message")
    if not isinstance(m, dict):
        return None
    chat = m.get("chat") or {}
    sender = str((m.get("from") or {}).get("first_name", "") or "ktoś")
    chat_id = int(chat.get("id", 0))
    if m.get("voice"):
        voice = m["voice"]
        return Incoming(chat_id, sender, "voice",
                        file_id=str(voice.get("file_id", "")),
                        duration_s=int(voice.get("duration", 0)))
    if m.get("text"):
        return Incoming(chat_id, sender, "text", text=str(m["text"]))
    return Incoming(chat_id, sender, "other")


def _digits_only(name: str) -> bool:
    """True when ``int(name)`` parses — a name a recipient id would steal."""
    try:
        int(name)
    except ValueError:
        return False
    return True


def _kept_contacts(contacts: list[dict[str, Any]] | None,
                   allowed: set[int]) -> tuple[list[dict[str, Any]], int]:
    """Split configured contacts into (kept, dropped_count).

    An entry is kept only when it is well-formed and its chat is on the
    allow-list. So is a contact NAMED ``last`` or with a digits-only name:
    a spool request resolves ``"last"`` to the last sender and a
    digits-only ``to`` to a chat id before it ever looks a name up, so
    such a contact could never be reached by name — dropping it here keeps
    the name list honest about who can be addressed. Only the count of
    dropped entries is returned, never a name or a chat id, so a caller may
    log it without leaking either.
    """
    kept: list[dict[str, Any]] = []
    dropped = 0
    for entry in contacts or []:
        name: Any = None
        chat: int | None = None
        aliases: Any = []
        try:
            name = entry["name"]
            chat = int(entry["chat"])
            aliases = entry.get("aliases") or []
        except (TypeError, KeyError, ValueError):
            pass
        if (not isinstance(name, str) or not name.strip()
                or chat is None or chat not in allowed
                or not isinstance(aliases, list)
                or not all(isinstance(a, str) for a in aliases)
                or name.strip().casefold() == _LAST
                or _digits_only(name.strip())):
            dropped += 1
            continue
        kept.append(
            {"name": name, "aliases": list(aliases), "chat": chat})
    return kept, dropped


class Bridge:
    """Routes allowlisted messages to the room; confirms back to the sender.

    Side effects are injected (``on_text`` speaks, ``on_voice`` plays), so
    the routing logic stays a pure-ish, unit-tested seam."""

    def __init__(self, api: TelegramApi, allowed_chats: list[int],
                 on_text: Callable[[str, str], None],
                 on_voice: Callable[[str, bytes], None],
                 *, reply_enabled: bool = False,
                 last_file: Path | None = None,
                 contacts: list[dict[str, Any]] | None = None,
                 contacts_file: Path | None = None) -> None:
        self._api = api
        self._allowed = set(int(c) for c in allowed_chats)
        self._on_text = on_text
        self._on_voice = on_voice
        self._reply_enabled = reply_enabled
        # Where the last sender's display name is spilled for whoever must
        # say WHO a reply would go to (the orchestrator); None keeps it in
        # memory only. Tests point it at tmp_path.
        self._last_file = last_file
        # Chat id + display name of the last allow-listed sender; memory
        # only, so a restart simply means "nobody to answer" until the
        # next inbound message.
        self._last_sender: tuple[int, str] | None = None
        # (sender name, text) of the last allow-listed TEXT messages, in
        # arrival order, for the read-back; memory only — a restart forgets
        # them, and nothing is ever written to disk for them.
        self._recent: collections.deque[tuple[str, str]] = \
            collections.deque(maxlen=_RECENT_MAX)
        if last_file is not None:
            self._forget_last_file()
        # Addressable contacts (name, aliases, chat id) for outbox replies
        # addressed by name; only well-formed entries whose chat is on the
        # allow-list, and no name a recipient id would steal, are kept. A
        # dropped entry is logged as a count only, so no name or chat id
        # leaks into the log.
        self._contacts, dropped = _kept_contacts(contacts, self._allowed)
        if dropped:
            log.warning("telegram: %d contact(s) ignored — not_allowed",
                        dropped)
        # The kept contacts are spilled for the orchestrator, like the
        # last-sender file: names and aliases only, never a chat id. An
        # old file is removed at EVERY start, so a restart never leaves
        # the previous list behind; a new one is written only when
        # replies are on.
        self._contacts_file = contacts_file
        if contacts_file is not None:
            self._forget_contacts_file()
        if reply_enabled and contacts_file is not None:
            self._write_contacts_file()

    def _forget_contacts_file(self) -> None:
        """Remove the old contacts file, whether or not a new one is
        written. A failing removal never stops the bridge."""
        if self._contacts_file is None:
            return
        try:
            self._contacts_file.unlink(missing_ok=True)
        except OSError:
            log.warning(_CONTACTS_FILE_FAILED)

    def _write_contacts_file(self) -> None:
        """Spill the kept contacts — names and aliases ONLY, never a chat
        id — as ``.tmp`` then renamed, like the last-sender file. A
        failing write never stops the bridge, and the log carries no
        name."""
        if self._contacts_file is None:
            return
        payload: dict[str, Any] = {
            "contacts": [
                {"name": c["name"], "aliases": c["aliases"]}
                for c in self._contacts]}
        tmp = self._contacts_file.with_name(
            self._contacts_file.name + _TMP_SUFFIX)
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False),
                           encoding="utf-8")
            tmp.rename(self._contacts_file)
        except OSError:
            log.warning(_CONTACTS_FILE_FAILED)

    def _forget_last_file(self) -> None:
        """Remove the old last-sender file: after a restart there is
        nobody to answer, because the last sender lives in memory only.
        A failing removal never stops the bridge."""
        if self._last_file is None:
            return
        try:
            self._last_file.unlink(missing_ok=True)
        except OSError:
            log.warning("telegram: last-sender removal failed — spool_error")

    def _remember_last(self, sender: str) -> None:
        """Spill the sender's display name — and nothing else.

        The file holds exactly ``{"name": ...}``: no chat id, no text, so
        a reader may say WHO a reply would go to without ever learning a
        chat id. Written as ``.tmp`` then renamed; a failing write never
        stops the bridge, and the log carries no name and no chat id."""
        if self._last_file is None:
            return
        tmp = self._last_file.with_name(
            self._last_file.name + _TMP_SUFFIX)
        try:
            tmp.write_text(json.dumps({"name": sender}, ensure_ascii=False),
                           encoding="utf-8")
            tmp.rename(self._last_file)
        except OSError:
            log.warning("telegram: last-sender write failed — spool_error")

    def handle(self, update: dict[str, Any]) -> str:
        msg = parse_update(update)
        if msg is None:
            return "skipped"
        if msg.chat_id not in self._allowed:
            # Never answer: an unlisted stranger must not learn whose bot
            # this is. The log line carries the id the operator needs to
            # extend telegram.yaml's allowed_chats.
            log.warning("telegram: ignoring chat %s (%s) — not allowlisted",
                        msg.chat_id, msg.sender)
            return "rejected"
        self._last_sender = (msg.chat_id, msg.sender)
        if self._reply_enabled:
            self._remember_last(msg.sender)
        if msg.kind == "text":
            self._on_text(msg.sender, msg.text[:_TEXT_MAX])
            self._recent.append((msg.sender, msg.text[:_TEXT_MAX]))
            self._api.send_message(msg.chat_id, "✓ przeczytane na głos u Jessiki")
            return "spoken"
        if msg.kind == "voice":
            if msg.duration_s > _VOICE_MAX_S:
                self._api.send_message(
                    msg.chat_id,
                    f"✗ wiadomość dłuższa niż {_VOICE_MAX_S} s — nie odtworzę")
                return "too_long"
            self._on_voice(msg.sender, self._api.download(msg.file_id))
            self._api.send_message(msg.chat_id, "✓ odtworzone u Jessiki")
            return "played"
        self._api.send_message(
            msg.chat_id, "✗ obsługuję tylko tekst i wiadomości głosowe")
        return "unsupported"

    def drain_outbox(self, spool: Path,
                     now: Callable[[], float] = time.time) -> None:
        """Send queued reply requests from the outgoing spool, once each.

        Every ``<id>.json`` request (``{"to": "last" | chat_id | contact name, "text": ...}``)
        is first CLAIMED — renamed to ``<id>.json.taken``, a name the
        ``*.json`` glob does not match — so the send happens at most once:
        a failure after the send loses only the outcome file, never the
        message. The request then becomes ``<id>.done.json`` — written as
        ``.tmp`` then renamed, like the other spools — so the orchestrator
        can speak the outcome; the claimed file is removed either way. With
        ``reply.enabled`` false a request is still consumed and answered
        (``why`` "disabled"), so the spool never piles up. The log line
        carries the request id and the outcome word only — never the text,
        never the chat id: those are the person's own words, not operator
        data.

        A claimed file older than ``_TAKEN_STALE_S`` belongs to a dead
        round and is swept at the start of the next one, without sending.
        ``now`` is injectable so tests never wait for real time.

        A failing file operation never ends the bridge: listing the spool,
        claiming the request, writing the done file or removing it each log
        the error as the request's id with the word ``spool_error`` and the
        loop goes on.
        """
        try:
            reqs = sorted(spool.glob("*.json"))
        except OSError:
            log.warning("telegram: spool listing failed — spool_error")
            return
        self._sweep_stale_taken(spool, now())
        for req in reqs:
            if req.name.endswith(_DONE_SUFFIX):
                continue
            req_id = req.stem
            taken = spool / f"{req_id}{_TAKEN_SUFFIX}"
            try:
                req.rename(taken)
            except OSError:
                log.warning("telegram reply %s: spool_error", req_id)
                continue
            try:
                if not self._reply_enabled:
                    ok, why = False, "disabled"
                else:
                    ok, why = self._drain_request(taken)
                log.info("telegram reply %s: %s", req_id,
                         "sent" if ok else why)
                self._finish_reply(spool, req_id, taken, ok,
                                   "" if ok else why)
            except OSError:
                log.warning("telegram reply %s: spool_error", req_id)

    def drain_read(self, spool: Path,
                   now: Callable[[], float] = time.time) -> None:
        """Speak remembered messages again from the spool, once each.

        Every ``<id>.json`` request (``{"what": "last" | "all"}``) is first
        CLAIMED — renamed to ``<id>.json.taken``, a name the ``*.json`` glob
        does not match — so the read-back happens at most once. ``last``
        speaks the newest remembered message, ``all`` speaks every
        remembered one, oldest first, through ``on_text`` — the same path an
        incoming message uses. Nothing is sent to Telegram: reading back is
        not sending, so this works with ``reply.enabled`` false too. The
        outcome lands as ``<id>.done.json`` — ``{"ok": true, "count": n}``
        (0 when nothing is remembered), or ``why`` ``unreadable`` /
        ``speak_failed``. The log line carries the request id and a number
        or the reason word only — never a name, never a text.

        A claimed file older than ``_TAKEN_STALE_S`` is swept at the start
        of the next round, without speaking. ``now`` is injectable so tests
        never wait for real time. A failing file operation never ends the
        bridge: the log carries the request id with the word
        ``spool_error`` and the loop goes on.
        """
        try:
            reqs = sorted(spool.glob("*.json"))
        except OSError:
            log.warning("telegram: spool listing failed — spool_error")
            return
        self._sweep_stale_taken(spool, now())
        for req in reqs:
            if req.name.endswith(_DONE_SUFFIX):
                continue
            req_id = req.stem
            taken = spool / f"{req_id}{_TAKEN_SUFFIX}"
            try:
                req.rename(taken)
            except OSError:
                log.warning("telegram read %s: spool_error", req_id)
                continue
            try:
                ok, detail = self._read_request(taken)
                log.info("telegram read %s: %s", req_id, detail)
                payload: dict[str, Any] = (
                    {"ok": True, "count": detail} if ok
                    else {"ok": False, "why": detail})
                self._write_done(spool, req_id, taken, payload)
            except OSError:
                log.warning("telegram read %s: spool_error", req_id)

    def _read_request(self, taken: Path) -> tuple[bool, int | str]:
        """Speak one claimed read-back request; return (ok, count) when ok,
        (False, reason-word) otherwise. ``on_text`` does the speaking, so a
        failure there is the bridge's own and logged as a word only."""
        try:
            request = json.loads(taken.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            request = None
        if not isinstance(request, dict):
            return False, _UNREADABLE
        what = request.get("what")
        if what not in (_LAST, "all"):
            return False, _UNREADABLE
        # Snapshot first: another thread may append while we speak.
        items = list(self._recent)
        if what == _LAST:
            items = items[-1:]
        try:
            for sender, text in items:
                self._on_text(sender, text)
        except Exception:
            return False, "speak_failed"
        return True, len(items)

    def _sweep_stale_taken(self, spool: Path, stamp: float) -> None:
        """Remove claimed files of dead rounds — never send them again."""
        try:
            leftovers = sorted(spool.glob(f"*{_TAKEN_SUFFIX}"))
        except OSError:
            log.warning("telegram: spool listing failed — spool_error")
            return
        for taken in leftovers:
            try:
                if stamp - taken.stat().st_mtime > _TAKEN_STALE_S:
                    taken.unlink()
            except OSError:
                log.warning("telegram: stale claim sweep — spool_error")

    def _drain_request(self, taken: Path) -> tuple[bool, str]:
        """Read one claimed spool request and send it; return (ok, why)."""
        try:
            request = json.loads(taken.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            request = None
        if not isinstance(request, dict):
            # Unreadable, or valid JSON that is not an object: there is no
            # "to"/"text" to answer from either way.
            return False, _UNREADABLE
        chat_id, why = self._reply_recipient(request.get("to"))
        text = str(request.get("text") or "")
        if chat_id is None:
            return False, why
        if not text:
            return False, "empty"
        if len(text) > _TEXT_MAX:
            return False, "too_long"
        try:
            self._api.send_message(chat_id, text)
        except TelegramError:
            # The exception text may carry a chat id or the message; the
            # log and the done file get the reason word instead.
            return False, "send_failed"
        return True, ""

    def _reply_recipient(self, to: Any) -> tuple[int | None, str]:
        """Resolve a request's ``to`` to a chat id, or (None, why)."""
        if to == _LAST:
            if self._last_sender is None:
                return None, "nobody"
            return self._last_sender[0], ""
        try:
            chat_id = int(to)
        except (TypeError, ValueError):
            chat_id = None
        if chat_id is not None:
            if chat_id not in self._allowed:
                return None, "not_allowed"
            return chat_id, ""
        if isinstance(to, str):
            wanted = to.strip().casefold()
            for contact in self._contacts:
                if contact["name"].strip().casefold() == wanted:
                    return contact["chat"], ""
            return None, "no_contact"
        return None, "not_allowed"

    def _finish_reply(self, spool: Path, req_id: str, taken: Path,
                      ok: bool, why: str) -> None:
        payload: dict[str, Any] = {"ok": ok}
        if not ok:
            payload["why"] = why
        self._write_done(spool, req_id, taken, payload)

    def _write_done(self, spool: Path, req_id: str, taken: Path,
                    payload: dict[str, Any]) -> None:
        """Write the outcome file ``.tmp`` then renamed, and drop the
        claim; a reader never sees half a file."""
        done = spool / f"{req_id}{_DONE_SUFFIX}"
        tmp = spool / f"{done.name}{_TMP_SUFFIX}"
        tmp.write_text(json.dumps(payload, ensure_ascii=False),
                       encoding="utf-8")
        tmp.rename(done)
        taken.unlink(missing_ok=True)


__all__ = ["Bridge", "Incoming", "TelegramApi", "TelegramError", "parse_update"]
