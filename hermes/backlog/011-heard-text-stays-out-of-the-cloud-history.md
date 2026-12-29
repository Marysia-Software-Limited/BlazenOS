# 011 — Heard speech stays out of the history that Claude reviews

## Today
`load_history` in
`rpi5/src/blazend/domains/ai_orchestrator/adapters/rpi5/learning/day_review.py`
builds the day's history from command events and chat turns. That history is
the only text of the day that the nightly review sends to a cloud model.
Heard transcript segments are used by `review_day` for the local digest only.
No test says so, and on 2026-12-29 a night task tried to add heard segments to
the history.

## Wanted
Tests that fail if heard segments ever reach the cloud batch. No change to the
code is expected; if a test shows that heard text does get through today, stop
and report it — do not mend it in this task.

## How
Add to `rpi5/tests/unit/test_private_history.py` (new tests only; use the
helpers that file already has for `review_day` and its fake Claude):
- `review_day` with heard segments in the owner's voice that name the wake
  word and ran no command, and no events and no chat turns: the fake Claude
  receives none of the segments' words;
- the same day with one ordinary chat turn as well: the fake Claude receives
  the chat turn and still none of the segments' words;
- `load_history` takes no heard segments: its parameters are `learn`, `since`
  and `remote` only (`inspect.signature`).
Use made-up sentences for the segments, Polish first and one English.

## Checks
The new tests pass on the unchanged code; `make test-fast` green.

## Out of scope
The digest, the local review, what counts as shareable.
