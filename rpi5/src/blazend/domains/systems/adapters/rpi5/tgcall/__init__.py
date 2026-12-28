"""Telegram CALL bridge — MTProto accounts answered by voice (2026-09-23).

Where the bot bridge (``..telegram``) handles messages, this daemon logs in
as real Telegram ACCOUNTS (kurigram sessions; the bot API cannot touch
calls) and gives each one ears and a mouth in the room:

- an **incoming private call** from an allowlisted Telegram user rings
  through the orchestrator's ``<runtime>/call/`` spool — Jessica announces
  "Połączenie przez Telegram od: X" and the household answers by VOICE
  ("odbierz"/"odrzuć"), exactly like a node↔node intercom ring; X is the
  household's own name for the caller when the account's contacts list has
  one, else the Telegram profile name, else "nieznany numer" — never a
  number or an id;
- on accept the call goes full duplex on raw frames: the mic ring →
  ``send_frame`` (16 kHz mono upsampled to 48 kHz), incoming ``StreamFrames``
  → ``aplay jabra_out`` under the ``speaking`` marker;
- an **incoming private message** (text/voice note) is spoken/played like
  the bot bridge does — so one node can watch several accounts (user's
  +44/+48, later Błazen's) with per-account allowlists.

Sessions live under ``tgcall/<account>/`` (0700) — a session file IS the
account; it never leaves the node. Runs in the dedicated tgcall venv
(kurigram + py-tgcalls; stock pyrogram is dead on Python 3.14).
"""

from __future__ import annotations

from typing import Any

from blazend.i18n import msg

__all__ = ["NAME_MAX", "caller_label", "kept_contacts"]

#: a spoken name longer than this is a phone number or noise, not a name
NAME_MAX = 60


def kept_contacts(contacts: Any) -> list[dict[str, Any]]:
    """The well-formed entries of an account's ``contacts:`` setting, in order.

    A malformed entry is skipped silently: this comes from a config the
    household edits by hand, and one bad line must not stop the daemon.
    """
    if not isinstance(contacts, list):
        return []
    kept: list[dict[str, Any]] = []
    for entry in contacts:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        user = entry.get("user")
        if not isinstance(name, str) or not name.strip():
            continue
        try:
            uid = int(user)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        kept.append({"name": name.strip(), "user": uid})
    return kept


def _spoken_name(name: str) -> str:
    """A name worth speaking: printable, no line breaks, at most NAME_MAX.

    Empty or letterless (``"+48 600 100 200"``, ``"12345"``) is not a name,
    so the caller falls back to the unknown-caller phrase.
    """
    cleaned = "".join(ch for ch in name if ch.isprintable()).strip()
    if not any(ch.isalpha() for ch in cleaned):
        return ""
    return cleaned[:NAME_MAX]


def caller_label(
    user: int,
    profile_name: str | None,
    contacts: list[dict[str, Any]],
    lang: str = "pl",
) -> str:
    """The household's own name for ``user``, else the profile name.

    The label is spoken, so it is never a phone number or a user id.
    """
    for contact in contacts:
        if not isinstance(contact, dict) or contact.get("user") != user:
            continue
        name = contact.get("name")
        if isinstance(name, str):
            spoken = _spoken_name(name)
            if spoken:
                return spoken
    if profile_name:
        spoken = _spoken_name(profile_name)
        if spoken:
            return spoken
    return msg("cues.call_unknown_caller", lang)
