# 009 — An English alarm sentence is answered in English

## Today
"set an alarm in 10 minutes" is judged Polish by `detect_lang`
(`rpi5/src/blazend/domains/ai_orchestrator/adapters/rpi5/assistant/engine.py`)
and the alarm is confirmed in Polish. The row in
`rpi5/tests/unit/test_assistant.py::test_engine_reminder_category` checks the
category only, so it does not see this.

## Wanted
With both languages enabled, plain English command sentences without Polish
letters ("set an alarm in 10 minutes", "remind me in an hour to call mum",
"set a timer for five minutes") are judged English and answered in English.
Polish sentences without diacritics ("ustaw alarm za 10 minut") stay Polish.
With only Polish enabled nothing changes.

## How
- First add a test for `detect_lang` with these sentences, and one new test
  that the English alarm is confirmed with the English phrase. Leave the
  existing rows as they are.
- Find why the sentence is judged Polish and make the smallest change in
  `detect_lang`. No language-detection library, no new dependency.

## Checks
New tests fail before and pass after; `make test-fast` green.

## Out of scope
The language marker set by "speak English" / "mów po polsku"; ASR language.
