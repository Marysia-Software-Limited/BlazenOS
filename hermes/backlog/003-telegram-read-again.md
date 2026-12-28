# 003 — Telegram: read the recent messages again on request

## Wanted
"Dżesika, przeczytaj wiadomości" / "Jessica, read my messages" speaks the
Telegram text messages received since the last time they were read on request
(at most 5, oldest first, each with the sender's name and how long ago), or
says there are none. "Przeczytaj ostatnią wiadomość" / "read the last message"
repeats the newest one.

## How
- The bridge keeps the last 20 incoming text messages in memory only (name,
  text, time). Nothing is written to disk and nothing is logged above DEBUG.
- Request and answer go through spools like in 001:
  `<runtime>/telegram-out/<id>.json` with `{"read": "new"|"last"}` and the
  bridge answers by speaking through the announce spool, so the orchestrator
  only says a short phrase when the bridge is not running.
- Intents `telegram_read` / `telegram_read_last`, `pl` + `en`; they must not
  collide with reading notes or reminders (trigger tests).
- Phrases PL + EN, docs 04, scenarios `29-pl/en-telegram-read.yaml`.

## Checks
Unit tests for the buffer (order, cap, "new" resets, empty); trigger tests;
`make test-fast` green.

## Out of scope
Voice notes (they were already played), history across restarts.
