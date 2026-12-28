# 005 — Telegram: place a call by voice

Depends on 004. The largest task: split it into commits; stop after the spool
contract and its tests if the call library part cannot be tested.

## Wanted
"Dżesika, zadzwoń do Ani przez Telegram" / "Jessica, call Anna on Telegram"
places a private Telegram call from the configured account to the named
contact; "rozłącz" / "hang up" ends it as it ends an intercom call.

## How
- Read how node-to-node calls work first: `configs/intercom.yaml`, the
  intercom section of `docs/04-VOICE-PIPELINE.md`, the orchestrator's call
  handling and `rpi5/tests/unit/test_intercom.py`. A Telegram contact should be
  a differently-shaped peer of the same mechanism, not a second call system.
- The existing "zadzwoń do {peer}" intent must keep working for intercom
  peers; "przez Telegram" / "on Telegram" selects the Telegram contact. When a
  name exists only as a Telegram contact, the plain form may use it.
- Orchestrator → bridge through a spool file `<runtime>/call/dial-tg-<id>.json`
  (`{"contact": "...", "account": "..."}`); the bridge answers with
  `dial-tg-<id>.result.json` (`ringing` / `answered` / `busy` / `failed`), and
  the existing call-active and hang-up markers are reused.
- In `tgcall`, keep everything that can be tested (spool parsing, contact
  lookup, state machine of an outgoing call) in `tgcall/__init__.py` behind a
  small protocol; only the thin library calls live in `__main__.py`.
- Call length cap: the existing `max_call_s`. New key
  `outgoing.enabled: false` in `configs/telegram-call.yaml`.
- Phrases PL + EN ("Dzwonię do {name} przez Telegram", no answer, failed),
  docs 04 and 07, scenarios `30-pl/en-telegram-call.yaml`.

## Checks
Unit tests for the spool contract, the lookup and the state machine with a
fake call client; the intercom tests stay green; `make test-fast` green.
The real call cannot be tested by the agent: say so in the commit message.

## Out of scope
Group calls, video, new dependencies.
