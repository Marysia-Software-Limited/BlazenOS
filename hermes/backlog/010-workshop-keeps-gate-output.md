# 010 — The night workshop says which check failed

## Today
`_judge` in
`rpi5/src/blazend/domains/ai_orchestrator/adapters/rpi5/learning/workshop.py`
runs `make -o venv test-fast` on the night branch and keeps only one word
(`res.gate`: pass / fail / timeout). On 2026-12-29 the report said
`make test-fast: fail` and nothing else, so the cause had to be found by
running the whole gate again by hand.

## Wanted
When the gate is not `pass`, the result keeps a short tail of its output:
- the lines that start with `FAILED ` or `ERROR ` (at most 5, in order);
- when there are none, the last 3 non-empty lines;
- each line cut to 200 characters.

The tail is a new field `gate_tail: list[str]` on the result (empty when the
gate passed), written to the result's JSON and shown in the report under the
existing `- make test-fast: …` line, one indented line each.

## How
- First add tests to `rpi5/tests/unit/test_night_workshop.py` (new tests only):
  a failing gate whose output has two `FAILED` lines; a failing gate with no
  such line; a passing gate (tail empty); a line longer than 200 characters.
- Put the choice of lines in one small pure function next to `Done.tail`.
- Read both streams of the run (`out` and `err`).

## Checks
The new tests fail before the change and pass after; `make test-fast` green.

## Out of scope
What the gate runs, the verdict rules, the scorecard, llm-gate.
