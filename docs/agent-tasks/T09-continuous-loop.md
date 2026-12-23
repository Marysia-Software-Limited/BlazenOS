# T09 — The continuous loop: index, collect, retrain, gate, report

Read `00-CONTEXT.md` first. Needs T05 to T08. Decisions D5 (logging what
passes through the proxy) and D7 (retrain cadence and auto-promotion) are
the owner's.

## Why

The owner's words: "for future continuously developing". Jessica already
has this shape: a nightly job learns from the day, applies changes
automatically, and writes a report (`learning/self_improve.py`,
`learning/day_review.py`, reports in `~/.local/share/blazen/learning/reports/`).
The coding side should work the same way and reuse that machinery, so the
owner reads one report, not two systems.

## What to build

1. **Fresh code every night.** New commits in the owner's active repos on
   paul and rachel reach the index within a day (T05's sources, incremental).
   rachel is a laptop: pull when it is reachable, skip silently when not,
   and note in the report when a repo has gone unseen for a week.
2. **Feedback from use** (D5 is answered: yes, keep content, on paul only). The proxy sees every coding request.
   What could be kept, on paul only, with a retention limit: metadata always
   (model, tokens, latency, tool-call failures, which passages were
   retrieved); and, only if the owner says yes, request and response content
   as future training and evaluation material. If yes: a per-request opt-out
   header, redaction before storage, private-source passages never stored
   twice, and a simple way to delete a session. The strongest free signal
   needs no content logging at all: whether the agent's change survived, read
   from git afterwards (kept, edited, reverted).
3. **Dataset refresh** on a schedule (T07, incremental), with the held-out
   lock respected, and the eval set itself extended carefully: new held-out
   tasks from new commits keep the test from going stale, but a task moves
   only from "unseen" to "eval", never from "trained on" to "eval".
4. **Retrain and gate** (cadence from D7; weekly at night is a sensible
   start). Train a new adapter from the previous recipe, run T06's set,
   promote only through T08's gate, keep the last two versions, roll back
   automatically if the live model's tool-call failure rate rises after a
   promotion. A retrain that fails the gate changes nothing and says so in
   the report. Respect the 3090 rules; a game or the owner's own work always
   wins, and a skipped night is normal, not an error.
5. **Retrieval that learns from use.** The nightly tuner keeps running,
   extended with T05's code test set. Add the feedback signal the owner asked
   for: log which retrieved passages a model actually used (cited, or
   followed by a tool call on that file) and whether the task then
   succeeded; turn that into training pairs for a small reranker or an
   embedding adapter, trained locally and promoted only if the retrieval
   test improves. Start with reweighting from these signals before training
   anything.
6. **One report.** A coding section in the existing daily report: what was
   indexed, proxy usage by model, failures, eval numbers of the live model,
   whether a retrain ran and why it was or was not promoted, Claude spend.
   Plain language, numbers measured. The nightly Claude review may read this
   section only in the form that contains no private or client content;
   check what `day_review.py` sends and extend its tests.
7. **Self-checks.** Alarms worth the owner's attention, in the report and
   by Jessica's morning summary if he wants: index not updated for two
   days, eval score dropped, dataset build found a secret, disk filling
   (`~/models`, checkpoints: prune old ones by policy).

## Build it to be stopped

Every stage has an `enabled` switch in config (defaults off in `configs/`,
on in paul's site config), a lock so two runs never overlap, a time window,
and a dry-run mode that reports what it would do. systemd user timers like
the existing ones; nothing that needs a login session.

## Verify

Unit tests for the gate logic, promotion and rollback, the eval-set
movement rule, the privacy filter on what Claude sees. Then a full dry run,
one forced real cycle on a tiny dataset end to end (minutes, not hours),
and three unattended nights observed: read the reports and fix what they
show before calling it done.

## Done when

Three consecutive nightly reports show the loop running without help, a
forced failing retrain was correctly rejected, a forced rollback worked,
and the docs (`22-KNOWLEDGE-RAG.md` or a new numbered doc, indexed in
`00-INDEX.md`; `07-CONFIGURATION.md`; `product/08-PRIVACY-AND-CLOUD.md`)
describe what is collected, kept and for how long.
