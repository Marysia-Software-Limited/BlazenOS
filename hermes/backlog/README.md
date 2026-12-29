# Backlog for the local coding agent

One file per task, done in number order unless a task says it depends on
another. Rules: [`docs/27-HERMES.md`](../../docs/27-HERMES.md) and
[`AGENTS.md`](../../AGENTS.md). One task = one branch `hermes/<day>-<n>`.

Each task ends with a commit message that says: what changed, which tests were
added, the result of `make test-fast`, and anything left undone and why.
A task that turns out to need a protected path, a new dependency, a secret or a
real external service is not forced: stop, change nothing, and say what blocks.

| # | Task | Depends on |
|---|------|-----------|
| 001 | Telegram: dictate a reply to the last message | — |
| 002 | Telegram: a new message to a named contact | 001 |
| 003 | Telegram: read the recent messages again on request | — |
| 004 | Telegram: the caller's name from the contacts list | 002 |
| 005 | Telegram: place a call by voice | 004 |
| 006 | The closing quote stays on a command the model wrote | — |
| 007 | "zostaw wiadomość" records a voice memo, not the news | — |
| 008 | EN "search my notes for wifi" searches, it does not list | — |
| 009 | An English alarm sentence is answered in English | — |
| 010 | The night workshop says which check failed | — |
| 011 | Heard speech stays out of the history that Claude reviews | — |
| 012 | The digest carries no heard wording to the cloud | 011 |
