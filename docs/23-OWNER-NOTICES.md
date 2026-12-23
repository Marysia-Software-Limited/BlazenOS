# 23 — Owner notices, questions and the `jessica` CLI

**Status:** implemented 2026-12-23. Off on the appliance image
(`notify.yaml enabled: false`); on in the site config of the owner's desktop
(paul), where the LLM gateway and the coding agents run.

The coding proxy (paul's gateway and the agents behind it) talks to the owner
through Jessica's speaker: short **notices** ("the build failed", "rachel
stopped responding") and closed **questions** he answers by voice or at the
computer. Everything is also reachable from the command line.

**Code location (2026-12-23):** the rules, storage, HTTP/MCP doors and the
owner CLI are part of the public package **llm-gate**
([`domains/llm-gate`](../domains/llm-gate/), module `llm_gate.owner`, command
`llm-gate-owner`). Its [`OWNER-NOTICES.md`](../domains/llm-gate/docs/OWNER-NOTICES.md)
documents the spool format, priorities, rate limits, quiet hours, questions,
the doors and the CLI. llm-gate does not speak by itself; in blazen_os
**Jessica's orchestrator is the program that watches the spool and speaks**.
This page keeps what is specific to Jessica.

## 1. Where it lives in blazen_os

| Piece | Where |
|---|---|
| Spoken text | the orchestrator's announce spool `<runtime>/announce/*.json` (the path `scripts/announce.py` already uses) |
| Questions, history, held notices | `<state>/proxy/{questions/,notices.jsonl,held/}` (`<state>` = `~/.local/share/blazen` on paul) |
| Current language | `<runtime>/language` (see [`13-LANGUAGES.md`](13-LANGUAGES.md) §3.6) |
| Speaking and voice answers | `supervisor._process_announcements` / `_answer_owner_question` (blazen), calling `llm_gate.owner.notify` |
| Phrases | `configs/phrases.yaml`, `proxy.*`, PL + EN |
| The owner's command | `scripts/jessica`, a wrapper around `llm-gate-owner` (`python -m blazend.llm_gate_host owner …`) |

Inside blazen's processes (the orchestrator, `scripts/jessica`)
`blazend.llm_gate_host` gives the package blazen's config, runtime directory and
state; the gateway, run as the package's own program, reads the same through
the `BLAZEN_*` variables of its unit (`BLAZEN_CONFIG_ROOT`, `BLAZEN_DATA_DIR`,
`BLAZEN_RUNTIME_DIR`). So the gateway, the orchestrator and the CLI see the
same files. No new IPC event.

## 2. How Jessica speaks a notice

- **low**: waits while the radio, music or an audiobook plays; held during
  quiet hours and read as one summary afterwards.
- **normal**: stops a playing stream like an operator announcement (the book
  position is saved, so „kontynuuj" resumes it); still held at night and
  rate-limited.
- **high**: spoken at once, day or night.

Nothing is ever spoken over an intercom call. A spool file is consumed before it
is spoken, so a crash never replays it. Built-in phrases are spoken in the
current language; free text from an agent is spoken as written. Text is cut,
code blocks removed and secrets redacted before it is stored or spoken: it is
said aloud in a room. A `set_language` request (`jessica lang en`) runs the same
switch as the voice command, with its spoken confirmation; a language not
enabled on the node is refused.

## 3. Answering by voice

A question is yes / no, or two to four options. Jessica reads it and says how
to answer. **An unanswered question is never consent.**

| Answer | By voice (after the wake word) | At the computer |
|---|---|---|
| yes / no | „Dżesika, tak” / „Dżesika, nie” — "Jessica, yes / no" | `jessica answer <id> yes` |
| an option | „Dżesika, opcja druga” — "Jessica, option two" | `jessica answer <id> 2` |
| not now | „Dżesika, później” — "Jessica, later" | (leave it) |

- Voice answers need the wake word. blazen's `notify.yaml
  questions.wake_words` lists the forms of „Dżesika" to ignore inside the
  answer, so „Dżesika, tak" counts as „tak".
- An answer from a voice the speaker check marks as not the owner's is refused
  (Jessica says so).
- A question asked with `cli_only: true` (anything destructive or that spends
  money) is read aloud but can be answered only with `jessica answer`; Jessica
  says so when someone answers it by voice.
- With no question open, the `proxy_answer` command
  (`configs/intents/system.yaml`, PL + EN triggers) is ignored, and an
  utterance that is not an answer runs as an ordinary command.

## 4. Doors on paul

On paul's gateway (bearer token, see [`22-KNOWLEDGE-RAG.md`](22-KNOWLEDGE-RAG.md)
§4.2): `POST /v1/notify`, `POST /v1/ask`, `GET /v1/ask/<id>` and the MCP tools
`notify_owner`, `ask_owner`, `owner_answer`, listed only when notices are
enabled. Bodies and results:
[`OWNER-NOTICES.md`](../domains/llm-gate/docs/OWNER-NOTICES.md) §4. The cascade
of T11 uses `notify_owner` and `ask_owner` for escalations and decisions.

## 5. The `jessica` command

`scripts/jessica` (link it into `~/.local/bin` on the node) runs the owner CLI
with the same data, config and runtime directories the services use. Until
2026-12-23 it ran blazen's own `jessica_cli`; it now wraps `llm-gate-owner`
and keeps the same subcommands:

```
jessica say "Build finished"      speak now, in the current language
jessica lang                      show the language
jessica lang en | pl              switch it (same as the voice command)
jessica questions [--all]         open questions
jessica answer <id> <choice>      yes / no, an option number or its text
jessica notices [-n 20]           what was said, held or dropped
jessica quiet on | off            hold low and normal notices until switched off
```

To hear Claude Code itself, call the CLI from its hooks, for example a
`Notification` hook running `jessica say --priority normal "Claude Code is waiting for you"`.

## 6. Privacy

Notices and questions are local: text goes from the caller to files on the
node and to the local TTS. No model is called. What an agent chooses to say is
spoken in the room, so the tool descriptions tell agents: no code, no secrets,
no file contents.
