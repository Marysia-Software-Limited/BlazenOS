# 23 — Owner notices, questions and the `jessica` CLI

**Status:** implemented 2026-12-23. Off on the appliance image
(`notify.yaml enabled: false`); on in the site config of the owner's desktop
(paul), where the LLM gateway and the coding agents run.

The coding proxy (paul's gateway and the agents behind it) talks to the owner
through Jessica's speaker: short **notices** ("the build failed", "rachel
stopped responding") and closed **questions** he answers by voice or at the
computer. Everything is also reachable from the command line.

## 1. How it works

Plain files, no new IPC event:

| Piece | Where |
|---|---|
| Spoken text | the orchestrator's announce spool `<runtime>/announce/*.json` (the path `scripts/announce.py` already uses) |
| Questions | `<state>/proxy/questions/<id>.json` |
| History | `<state>/proxy/notices.jsonl` |
| Held at night | `<state>/proxy/held/` |
| Current language | `<runtime>/language` (see [`13-LANGUAGES.md`](13-LANGUAGES.md) §3.6) |

Code: `blazend/domains/systems/adapters/rpi5/notify.py` (rules and storage),
`.../gateway/owner_doors.py` (HTTP and MCP), `.../jessica_cli.py` (CLI),
`supervisor._process_announcements` / `_answer_owner_question` (speaking and
voice answers).

## 2. Notices

A notice has a `kind` (`info`, `done`, `failed`, `escalated`, `budget`, `node`)
and a priority. Without an explicit priority, `failed` and questions are
`high`; everything else is `low`.

- **low**: waits while the radio, music or an audiobook plays; held during
  quiet hours and read as one summary afterwards; counted against the hourly
  limit.
- **normal**: stops a playing stream like an operator announcement; still held
  at night and rate-limited.
- **high**: spoken at once, day or night.

Nothing is ever spoken over an intercom call. The same sentence within
`dedupe_s` is dropped. Text is cut to `max_chars`, code blocks are removed and
secrets are redacted (`knowledge.core.secrets.redact`) before it is stored or
spoken: it is said aloud in a room.

Built-in phrases (`configs/phrases.yaml`, `proxy.*`, PL + EN) are spoken in the
current language; free text from an agent is spoken as written.

## 3. Questions

A question is yes / no, or two to four options. Jessica reads it and says how
to answer. It stays open until answered or until `questions.timeout_s`; the
asker then sees `expired`. **An unanswered question is never consent.**

| Answer | By voice (after the wake word) | At the computer |
|---|---|---|
| yes / no | „Dżesika, tak” / „Dżesika, nie” — "Jessica, yes / no" | `jessica answer <id> yes` |
| an option | „Dżesika, opcja druga” — "Jessica, option two" | `jessica answer <id> 2` |
| not now | „Dżesika, później” — "Jessica, later" | (leave it) |

Voice answers need the wake word and are refused from a voice the speaker
check marks as not the owner's. A question asked with `cli_only: true`
(anything destructive or that spends money) is read aloud but can be answered
only with `jessica answer`. With no question open, the `proxy_answer` command
is ignored.

## 4. Doors

On the gateway (bearer token, see [`22-KNOWLEDGE-RAG.md`](22-KNOWLEDGE-RAG.md)):

| Door | Body | Result |
|---|---|---|
| `POST /v1/notify` | `{"text", "kind"?, "priority"?}` | `{"status": "queued" \| "held" \| "dropped"}` |
| `POST /v1/ask` | `{"text", "options"?, "cli_only"?, "wait_s"?, "timeout_s"?}` | the question, with `status` and `answer` |
| `GET /v1/ask/<id>` | | the question |
| MCP `notify_owner`, `ask_owner`, `owner_answer` | same fields | same, as JSON text |

The MCP tools are listed only when notices are enabled. `ask_owner` waits up
to `wait_s` (default 120 s, at most 280 s); if the status is still `open`,
call `owner_answer` later.

## 5. The `jessica` command

`scripts/jessica` (link it into `~/.local/bin` on the node):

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
