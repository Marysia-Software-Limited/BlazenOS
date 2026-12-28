# 004 — Telegram: the caller's name from the contacts list

Depends on 002 (contacts).

## Today
`blazend-tgcall` (`rpi5/src/blazend/domains/systems/adapters/rpi5/tgcall/`)
rings an incoming private call through the `<runtime>/call/` spool with a label
taken from the Telegram profile, and the household answers by voice
("odbierz" / "odrzuć").

## Wanted
The spoken name is the household's own name for the caller when the caller is
in the contacts list ("Połączenie przez Telegram od: Ania"), else the profile
name, else "nieznany numer" / "an unknown caller". Never a phone number or id.

## How
- `configs/telegram-call.yaml` accounts gain `contacts:` with
  `{name, user: <id>}` (default empty); keep it separate from the bot bridge's
  chat ids.
- Put the name choice in a small pure function in `tgcall/__init__.py`
  (`caller_label(user, profile_name, contacts, lang)`), so it is testable
  without the Telegram libraries, and use it in `_on_ring`.
- `tgcall/__main__.py` imports libraries that are not in the test venv: do not
  import it in tests.
- Phrases PL + EN for the unknown caller; docs 04 and 07.

## Checks
Unit tests for `caller_label`; `make test-fast` green.

## Out of scope
Changing how a call is answered or the audio path.
