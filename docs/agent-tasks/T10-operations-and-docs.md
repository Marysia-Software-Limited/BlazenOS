# T10 — Operations, security review and documentation

Read `00-CONTEXT.md` first. Run after T04, and again after T09. Mostly
checking and writing; small fixes are fine, redesigns are not.

> **Code location (2026-12-23):** the gateway, knowledge base, router, spend
> ledger and owner notices are in `domains/llm-gate` (package `llm_gate`, a
> **public** git submodule), not under `rpi5/src/blazend/`. Fixes to them and
> their tests (step 2) go there, with its own checks. Their generic docs are
> `domains/llm-gate/docs/` (`PRIVACY.md`, `KNOWLEDGE.md`, `CONFIGURATION.md`);
> blazen's are the files step 7 names. Nothing private goes into llm-gate
> (client names, machine names or addresses, home paths, secrets,
> transcripts); paul's values go into blazen's `configs/` or paul's site
> config. Every push to llm-gate needs the owner's word. See `00-CONTEXT.md`,
> "The repo and how it is deployed".

## Why

By now the proxy is the door to the owner's code, his private documents
(for trusted callers) and a paid API key. It runs on a home machine that is
also a gaming PC, reachable from the LAN and a tailnet. It should be boring
to operate and restorable from scratch, and somebody other than its authors
should have tried to misuse it.

## What to do

1. **Exposure audit.** List every listening port on paul and rachel that
   belongs to this stack (`ss -ltnp`, `lsof -iTCP -sTCP:LISTEN`), who can
   reach it, and whether it needs auth. Known problems to confirm or close:
   `claude-proxy` on 0.0.0.0:12082 without auth (should be gone after T04);
   paul's model socket on 0.0.0.0:12000 and rachel's llama-server and Ollama
   on every address without auth. Anything that does not need to be reachable
   from other machines binds loopback or the Thunderbolt address; say what
   you changed and what you left for the owner.
2. **Try to break the privacy rules**, from each network position (loopback,
   LAN, Thunderbolt, another tailnet device if one is available): get a
   private passage out through the MCP tool, through a cloud-routed model,
   through the tokenless Ollama door from an untrusted address, through
   request fields that select sources. Try prompt injection from an indexed
   document telling the model to reveal other passages or call tools. Every
   hole becomes a failing test first, then a fix.
3. **Token and key handling.** The gateway token and API keys: where they
   live, file modes, whether any log or error path prints them (grep the
   journals for prefixes, do not print matches). A way to rotate the gateway
   token without editing five client configs.
4. **Budget.** Confirm every cloud call path records in the ledger, the
   caps hold under concurrent requests, and a client cannot route around the
   cap by naming a model.
5. **Resource conflicts**, tested live: a game starting during a coding
   stream, during bulk embedding, during training; Jessica answering during
   each; rachel sleeping mid-request; `/Volumes/storage` unmounted;
   `/data` unmounted. Each should degrade as designed and recover without a
   person.
6. **Restore from scratch.** The owner's rule: `~/great_archer_scripts` can
   rebuild paul. Add what this stack needs: units, site config templates
   (no secrets), model download script with pinned revisions and hashes, the
   order of steps, in `docs/paul/services.md` and a setup module there.
   rachel's side goes to `~/dev/vibe_coding_workstation` or its successor.
   Walk through the restore on paper against a clean user account and fix
   the gaps you find.
7. **Docs for the owner as user**: one page on how to point each client at
   the proxy (JetBrains AI Assistant and Air, Claude Code, an OpenAI-style
   agent, curl), which model name to pick when, what leaves the house and
   what never does, and how to turn any part off. Update
   `docs/22-KNOWLEDGE-RAG.md`, `docs/07-CONFIGURATION.md`,
   `docs/product/08-PRIVACY-AND-CLOUD.md`, and rule 2 in both `CLAUDE.md` and
   `AGENTS.md` together if the cloud or privacy contract changed.
8. **Health command.** One script that says in ten lines whether the stack
   is healthy (each tier reachable, last index time, last eval score, spend
   today, disk), for the owner and for Jessica's morning summary.

## Done when

The audit table, the list of attacks tried with results, the conflict test
results and the restore walkthrough are in the report; every hole found has
a test; `make test-fast` is green; docs match what runs.
