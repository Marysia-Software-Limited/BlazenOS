# 006 — The closing quote stays on a command the model wrote

## Today
`parse_llm_command` in
`rpi5/src/blazend/domains/ai_orchestrator/adapters/rpi5/assistant/command_index.py`
reads the model's line `Polecenie: „puść radio Kraków”.` and returns
`puść radio Kraków”` — the closing quote is kept when the sentence ends with a
period, because the quotes are stripped before the period.

## Wanted
The command comes back without quotes and without end punctuation, in any
order of the two: `„…”.`, `„….”`, `"…".`, `'…'!`.

## How
- First add the failing rows to the table of
  `rpi5/tests/unit/test_command_index.py::test_parse_llm_command`
  (new rows only; leave the existing ones as they are).
- Then change only the last line of `parse_llm_command`.

## Checks
The new rows fail before the change and pass after; `make test-fast` green.

## Out of scope
The prompt, the rest of the command index.
