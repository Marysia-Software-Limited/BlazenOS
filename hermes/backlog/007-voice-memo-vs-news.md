# 007 — "zostaw wiadomość" records a voice memo, not the news

## Today
The Polish sentence "zostaw wiadomość" is taken by `news_brief` (the word
"wiadomość" / "wiadomości"), which stands before `voice_memo_record` in
`configs/intents/system.yaml`. The test
`rpi5/tests/unit/test_intent_triggers.py::test_a_command_an_earlier_intent_also_takes`
only shows that `voice_memo_record` would match if asked alone.

## Wanted
"zostaw wiadomość", "nagraj wiadomość", "zostaw wiadomość dla Ani" reach
`voice_memo_record`. "jakie są wiadomości", "podaj wiadomości", "wiadomości ze
świata" still reach `news_brief`. English: "leave a message" → memo,
"what's the news" → news.

## How
- First add these sentences to `_COMMANDS` in `test_intent_triggers.py` (they
  go through the whole catalogue in order), and see the memo ones fail.
- Narrow the `news_brief` trigger so that it does not take a sentence with a
  leave/record verb; do not reorder the intents.
- Keep PL and EN triggers in step. Do not edit or remove existing test rows.

## Checks
New rows pass, every old row still passes; `make test-fast` green.

## Out of scope
What the memo or the news command does after it is matched.
