"""The orchestrator side of a dictated Telegram reply — pure file functions.

The bridge (``domains/systems/adapters/rpi5/telegram``) spills the last
allow-listed sender's display name into ``<runtime>/telegram-last.json``
(name only) and consumes the outgoing spool ``<runtime>/telegram-out/``.
These functions are the matching reader/writer: they name the last sender,
stage a reply request, read back its outcome and sweep the spool.

Every function takes the runtime directory as a parameter, so tests point
it at ``tmp_path``; ``wait_outcome`` and ``sweep`` take an injectable
clock/sleep, so no test waits for real time. Nothing here logs the message
text or the sender's name — those are the person's own words — and nothing
raises on a file error: every bad shape is answered with the
"nothing"/"unknown" result instead.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

_LAST_FILE = "telegram-last.json"
_CONTACTS_FILE = "telegram-contacts.json"
_OUT_DIR = "telegram-out"
_JSON_SUFFIX = ".json"
_TMP_SUFFIX = ".tmp"
_DONE_SUFFIX = ".done.json"

# A Telegram profile name is data chosen by ANOTHER person: it is returned
# cut to this many characters, with control characters and line breaks
# removed, and is never logged.
NAME_MAX = 60
# The spoken-text cap; the caller refuses longer text before staging a
# request, and compares its length against this to tell "empty" from
# "too_long".
TEXT_MAX = 500

# Outcomes of wait_outcome: the done file said ok; no done file came in
# time (the bridge may have died between the send and the done file, and
# the caller must never resend); the send failed with no reason word.
_SENT = "sent"
_UNKNOWN = "unknown"
_FAILED = "failed"
# Poll interval of wait_outcome (fake sleep/clock in tests).
_POLL_S = 0.2


def last_name(runtime: Path) -> str | None:
    """The last sender's display name, or None when there is nobody.

    None when the file is missing, unreadable, not an object, or the name
    is empty; otherwise the name cut to ``NAME_MAX`` characters with
    control characters and line breaks removed.
    """
    try:
        raw = json.loads((runtime / _LAST_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    if name is None:
        return None
    cleaned = "".join(ch for ch in str(name) if ch.isprintable())[:NAME_MAX]
    return cleaned or None


def _clean_name(name: object) -> str:
    """The name cut to ``NAME_MAX`` with control characters removed."""
    return "".join(ch for ch in str(name) if ch.isprintable())[:NAME_MAX]


def _read_contacts(runtime: Path) -> list[dict[str, Any]]:
    """The well-formed contacts of telegram-contacts.json, in file order.

    ``[]`` when the file is missing, unreadable, not an object, or its
    ``contacts`` is not a list. An entry counts when it is a dict whose
    name is a non-empty str; aliases that are not a list of str count
    as ``[]`` — one bad field never hides the rest of the contact.
    """
    raw = _read_json(runtime / _CONTACTS_FILE)
    if not isinstance(raw, dict):
        return []
    entries = raw.get("contacts")
    if not isinstance(entries, list):
        return []
    contacts: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            continue
        aliases = entry.get("aliases")
        if not isinstance(aliases, list) or not all(
                isinstance(a, str) for a in aliases):
            aliases = []
        contacts.append({"name": name, "aliases": aliases})
    return contacts


def contact_names(runtime: Path) -> list[str]:
    """The names of the known contacts, in file order.

    Each name is cleaned like ``last_name`` does: printable characters
    only, cut to ``NAME_MAX``.
    """
    return [_clean_name(contact["name"]) for contact in _read_contacts(runtime)]


def contact_for(runtime: Path, who: str) -> str | None:
    """The contact NAME for a spoken ``who``, or None when it is not one.

    ``who`` is stripped, its trailing end punctuation removed and
    casefolded, then compared with every contact's name and aliases
    (stripped, casefolded) — no stemmer, no fuzzy match, no prefix
    match. Exactly ONE contact matches: its name. No contact, or MORE
    THAN ONE (two contacts may share an alias or a name): None. An
    empty ``who`` is None.
    """
    key = who.strip().rstrip(_END_CHARS).strip().casefold()
    if not key:
        return None
    matched: list[str] = []
    for contact in _read_contacts(runtime):
        forms = [contact["name"], *contact["aliases"]]
        if any(key == form.strip().casefold() for form in forms):
            matched.append(contact["name"])
    return matched[0] if len(matched) == 1 else None


_FILLERS = ("że ", "that ")

# "odpisz mu" / "reply to him" with nothing after captures the pronoun as
# the whole text; such a text is nothing to send, so it counts as empty.
_PRONOUNS = frozenset({"mu", "jej", "im", "him", "her", "them"})
# Trailing end punctuation a dictated pronoun may carry.
_END_CHARS = ".!?…"


def clean_text(text: str) -> str:
    """The dictated text without wrapping whitespace, one filler word, or
    a bare pronoun.

    A dictation often starts with "że " / "that "; one leading filler is
    removed. A text that is only a pronoun ("mu", "Her.", "IM") counts as
    empty. Length is the caller's business: compare ``len(result)``
    against ``TEXT_MAX`` to tell "empty" from "too_long".
    """
    cleaned = text.strip()
    low = cleaned.lower()
    for filler in _FILLERS:
        if low.startswith(filler):
            cleaned = cleaned[len(filler):]
            low = cleaned.lower()
            break
    if low.rstrip(_END_CHARS) in _PRONOUNS:
        return ""
    return cleaned


def send_request(runtime: Path, text: str, to: str = "last") -> str:
    """Stage one reply request and return its id, or "" when unstaged.

    Writes ``<runtime>/telegram-out/<id>.json`` holding
    ``{"to": to, "text": text}``, as ``.tmp`` then renamed, creating
    the folder if needed. ``to`` is the recipient ("last" by default,
    or a contact name). The id is made from the time and random
    characters ONLY — never from the text, the name or the recipient —
    because it is logged. A failing file operation returns "" (nothing
    staged) rather than raising.
    """
    req_id = f"{time.time_ns()}-{secrets.token_hex(4)}"
    out = runtime / _OUT_DIR
    name = f"{req_id}{_JSON_SUFFIX}"
    try:
        out.mkdir(parents=True, exist_ok=True)
        tmp = out / f"{name}{_TMP_SUFFIX}"
        tmp.write_text(json.dumps({"to": to, "text": text},
                                  ensure_ascii=False), encoding="utf-8")
        tmp.rename(out / name)
    except OSError:
        return ""
    return req_id


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def wait_outcome(runtime: Path, request_id: str, timeout_s: float = 5.0,
                 sleep: Callable[[float], None] = time.sleep,
                 now: Callable[[], float] = time.monotonic) -> str:
    """Poll for the bridge's done file and return the outcome word.

    ``"sent"`` when the done file says ``ok``; otherwise the reason word
    from its ``why`` field (or ``"failed"`` when there is none). The done
    file is removed after reading it. ``"unknown"`` when no done file came
    within ``timeout_s``: the bridge may have died between the send and
    the done file, so the caller must say it does not know whether the
    message went — and must never resend. ``sleep``/``now`` are
    injectable so tests never wait for real time.
    """
    done = runtime / _OUT_DIR / f"{request_id}{_DONE_SUFFIX}"
    started = now()
    while True:
        if done.exists():
            payload = _read_json(done)
            try:
                done.unlink(missing_ok=True)
            except OSError:
                pass
            if isinstance(payload, dict) and payload.get("ok"):
                return _SENT
            if isinstance(payload, dict) and payload.get("why"):
                return str(payload["why"])
            return _FAILED
        if now() - started >= timeout_s:
            return _UNKNOWN
        sleep(_POLL_S)


def sweep(runtime: Path, max_age_s: float = 300.0,
          now: Callable[[], float] = time.time) -> None:
    """Remove done files older than ``max_age_s``; never raises.

    A done file whose outcome was never spoken would otherwise pile up in
    the spool. Every file error is swallowed: the sweep is housekeeping,
    not a step of the reply.
    """
    out = runtime / _OUT_DIR
    try:
        entries = sorted(out.glob(f"*{_DONE_SUFFIX}"))
    except OSError:
        return
    stamp = now()
    for entry in entries:
        try:
            if stamp - entry.stat().st_mtime > max_age_s:
                entry.unlink()
        except OSError:
            continue


__all__ = ["NAME_MAX", "TEXT_MAX", "clean_text", "contact_for",
           "contact_names", "last_name", "send_request", "sweep",
           "wait_outcome"]
