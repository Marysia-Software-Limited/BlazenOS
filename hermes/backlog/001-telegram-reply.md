# 001 — Telegram: dictate a reply to the last message

## Today
`blazend-telegram` (`rpi5/src/blazend/domains/systems/adapters/rpi5/telegram/`)
long-polls the Bot API and speaks incoming text from allow-listed chats through
the announce spool. `TelegramApi.send_message` exists but is used only for the
✓ confirmation. Nothing lets the person in the room answer.

## Wanted
After a Telegram message was spoken, the person says
"Dżesika, odpowiedz: będę za godzinę" / "Jessica, reply: I will be there in an
hour" and the text after the trigger is sent to the chat the last message came
from. Jessica says the text back and whom it goes to before sending
("Wysyłam do {name}: {text}"), and confirms after ("Wysłane.") or says that it
failed.

## How
- New intent `telegram_reply` in `configs/intents/system.yaml` with `pl` and
  `en` triggers that capture the rest of the sentence as the parameter `text`
  (look at how `remember_note` captures its text). Triggers must not steal
  "odpowiedz" used in other intents: run `rpi5/tests/unit/test_intent_triggers.py`.
- The orchestrator does not talk to Telegram. It writes
  `<runtime>/telegram-out/<id>.json` (`{"to": "last", "text": "..."}`, written
  as `.tmp` then renamed, like the other spools). The bridge watches that
  directory between polls, sends, and writes `<id>.done.json`
  (`{"ok": true|false}`); the orchestrator speaks the outcome.
- The bridge remembers the chat id and display name of the last allow-listed
  sender in memory only (not on disk). With no last sender Jessica says there
  is nobody to answer.
- Text limit 500 characters; empty text → she asks what to send, sends nothing.
- New phrases in `configs/phrases.yaml`, `pl` and `en`.
- New config key `reply.enabled` (default `false`) in `configs/telegram.yaml`,
  documented in `docs/07-CONFIGURATION.md`; behaviour described in
  `docs/04-VOICE-PIPELINE.md` (Telegram bridge section) and a command page
  under `docs/commands/` if the others are generated (see the Makefile).

## Checks
- Unit tests in `rpi5/tests/unit/test_telegram_bridge.py` (append): the spool
  file is sent to the last sender through a fake HTTP function; no last sender;
  failed send; a file for a chat not on the allow-list is refused.
- Trigger tests PL and EN; scenarios `rpi5/tests/scenarios/27-pl-telegram-reply.yaml`
  and `27-en-telegram-reply.yaml`.
- `make test-fast` green.

## Out of scope
Voice notes as replies, the account bridge (`tgcall`), contacts (task 002).
Never log the message text above DEBUG.
