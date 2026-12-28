# 002 — Telegram: a new message to a named contact

Depends on 001 (the `telegram-out` spool, the read-back and the pending
reply in the dispatcher). Done in four pieces, one commit each, in this order.

## Wanted
"Dżesika, napisz do Ani na Telegramie: kup mleko" /
"Jessica, message Anna on Telegram: buy milk". Jessica reads back
"Do Ania: kup mleko. Powiedz: potwierdzam, żeby wysłać, albo: anuluj." and
sends only on "potwierdzam" — the same two steps as a dictated reply.

## Piece 1 — contacts and the bridge
Files: `configs/telegram.yaml`,
`rpi5/src/blazend/domains/systems/adapters/rpi5/telegram/__init__.py`,
`telegram/__main__.py`, `rpi5/tests/unit/test_telegram_bridge.py`.
- `contacts:` in `telegram.yaml` — a list of
  `{name, aliases: [..], chat: <id>}`, default empty. The aliases hold the
  inflected forms the owner says ("Ani", "Anię"). A contact whose chat is not
  in `allowed_chats` is ignored, with one warning at start that gives the
  count only.
- A spool request `{"to": "<contact name>", "text": …}` is resolved by the
  bridge: exact contact name, case-insensitive → its chat. Unknown name →
  ok false, `why` "no_contact". The other rules of the spool stay (claim
  first, at most once, reason word only in the log, never a name or chat id).
- With `reply.enabled` true the bridge also writes
  `<runtime>/telegram-contacts.json`: `{"contacts": [{"name", "aliases"}]}` —
  names and aliases only, no chat id; tmp then rename; removed at start.

## Piece 2 — the intent
Files: `configs/intents/system.yaml`,
`rpi5/tests/unit/test_intent_triggers.py`, `scripts/gen-command-docs.py`
(DESC entry, then run the script).
- Intent `telegram_send`, tool `telegram.send_message`, captures `who` and
  `text`. Explicit forms only, the channel is always named: PL "napisz do
  <who> na telegramie[,:] [że] <text>", "wyślij do <who> na telegramie …",
  "napisz na telegramie do <who> …"; EN "message <who> on telegram[,:]
  [that] <text>", "text <who> on telegram …". `who` is one or two words.
- Rows in `_COMMANDS` for each form and capture rows for `who`/`text`; rows
  in `_NOT_COMMANDS` for "napisz do Ani list", "napisz notatkę", "message me
  later". The Rust regex crate has no look-ahead; run
  `cargo test -p blazend-nlu` from `rpi5/crates`.

## Piece 3 — the dispatcher
Files: `rpi5/src/blazend/domains/ai_orchestrator/adapters/rpi5/assistant/telegram_reply.py`,
`.../rpi5/dispatch.py`, `configs/phrases.yaml`,
`rpi5/tests/unit/test_telegram_reply.py`.
- `telegram_reply.contact_for(runtime, who)`: reads `telegram-contacts.json`
  and returns the contact NAME for a spoken `who` — name or alias, compared
  case-insensitively after stripping end punctuation; None when nothing or
  more than one contact matches. No stemmer, no fuzzy match.
- `send_request` gains a `to` argument (default "last").
- Dispatcher branch for `telegram.send_message`: empty / too long as in 001;
  no contact → she says she does not know that contact and names the ones
  she knows (phrase `telegram.send.no_contact`, at most five names), nothing
  pending; else the same pending kind as the reply, now with `to` = the
  contact name, and the same ask phrase with that name. `_confirm` sends to
  the pending `to`. The settings path and the reply path behave as before:
  their tests pass untouched.
- Tests first: yes sends once to the named contact; anuluj; timeout; unknown
  and ambiguous name; a reply and a new message replace each other.

## Piece 4 — scenarios and docs
`rpi5/tests/scenarios/28-pl-telegram-send.yaml` and `28-en-…` (confirm,
cancel, unknown contact), `docs/04-VOICE-PIPELINE.md`,
`docs/07-CONFIGURATION.md` (`contacts`).

## Checks
`make check-night` after each piece; `make test-fast` green on the last
commit. Made-up contacts and a fake HTTP function only.

## Out of scope
Adding contacts by voice; groups; the account bridge; a plain "tak" as the
confirmation; anything in the supervisor.
