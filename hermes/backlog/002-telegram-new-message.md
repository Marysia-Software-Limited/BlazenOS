# 002 — Telegram: a new message to a named contact

Depends on 001 (the `telegram-out` spool).

## Wanted
"Dżesika, napisz do Ani na Telegramie: kup mleko" /
"Jessica, message Anna on Telegram: buy milk" sends the text to a contact
chosen by its spoken name.

## How
- `configs/telegram.yaml` gains `contacts:` — a list of
  `{name, aliases: [..], chat: <id>}`; default empty. A contact's chat must
  also be in `allowed_chats`, otherwise it is ignored with a warning.
- Intent `telegram_send` (`pl` + `en`) capturing `who` and `text`. Polish names
  arrive inflected ("do Ani", "do Tomka"): match by aliases listed in the
  config, case-insensitive, then by the shared word-stem helper if the
  orchestrator already has one for reminders (do not write a new stemmer).
- Spool file `{"to": "<contact name>", "text": "..."}`; the bridge resolves it.
- Unknown or ambiguous name → she names the contacts she knows and sends
  nothing. She always says name and text back before sending.
- Phrases PL + EN, docs 04 and 07, scenarios `28-pl/en-telegram-send.yaml`.

## Checks
Unit tests with made-up contacts and a fake HTTP function; trigger tests;
`make test-fast` green.

## Out of scope
Adding contacts by voice; groups; the account bridge.
