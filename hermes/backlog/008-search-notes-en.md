# 008 — EN "search my notes for wifi" searches, it does not list

## Today
The English sentence "search my notes for wifi" is taken by `list_notes`,
which stands before `memory_search` in `configs/intents/system.yaml`.

## Wanted
"search my notes for X", "find X in my notes", "look in my notes for X" reach
`memory_search` with the subject kept. "list my notes", "read my notes",
"what are my notes" still reach `list_notes`. Check the Polish pair too
("poszukaj w notatkach wifi" → search, "przeczytaj notatki" → list) and fix it
the same way only if a test shows it is wrong.

## How
- First add the sentences to `_COMMANDS` in
  `rpi5/tests/unit/test_intent_triggers.py`; see which fail.
- Narrow the `list_notes` trigger; do not reorder the intents. Do not edit or
  remove existing test rows.

## Checks
New rows pass, every old row still passes; `make test-fast` green.

## Out of scope
The search itself.
