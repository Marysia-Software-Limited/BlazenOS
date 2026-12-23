# T02 — Inventory and classify every project (read-only)

Read `00-CONTEXT.md` first. This task changes nothing on disk except its own
output files. Everything downstream (RAG over the archive, training data)
depends on it, so accuracy matters more than speed.

## Why

The owner wants RAG and a fine-tuned model "on all my projects from the
archive". The archives mix his own code with client work, book examples,
upstream clones, database dumps and secrets. Indexing or training on the
wrong things would teach the model other people's code, leak client data
into answers, or bake a secret into model weights, where it cannot be
removed. So first: a manifest that says, per project, what it is and what it
may be used for.

## Scope

All the places in the "Where the owner's projects are" table of the context
file, on paul and (over `ssh 10.42.42.2`) on rachel. For the restic repo, list
snapshots only if it is not locked by a running backup, and do not restore
anything; if the plain-file copies cover the same projects, say so and leave
restic alone. Also list the owner's GitHub repos (`gh repo list` for his
account and the `Marysia-Software-Limited` org, if `gh` is authenticated) to
find projects that exist only remotely; do not clone anything.

## What to produce

`~/.local/share/blazen/corpus/manifest.jsonl` (one line per project) and a
readable `manifest-summary.md` beside it. Not in git: it names client
projects. Per project:

- `id`, `host`, `path`; duplicates of the same project across places linked
  to one canonical copy (compare git remotes and root commit hashes, not
  names: `cityexplorer_api` exists in at least four places);
- git facts: remote URLs, first and last commit dates, commit count, the
  share of commits authored by the owner (find his identities from
  `git config` and the logs; there are several);
- languages by lines of code, size, file count after excluding vendored and
  generated trees (reuse `knowledge/core/sources.py` excludes);
- **origin class**, with the evidence that decided it:
  `own` (he wrote it), `own-fork` (upstream plus his commits: only his diff
  counts), `client` (written for an employer or customer), `learning`
  (book, course or tutorial code), `upstream` (third-party clone),
  `data` (dumps, datasets, binaries), `unknown`;
- licence, if any;
- **secret findings**: run a secret scanner over the working tree and the
  git history (`gitleaks` or `trufflehog` if installed, otherwise extend the
  patterns in `knowledge/core/secrets.py`). Record file, rule and commit, never
  the value. `private_key.pepk` and the `*.sql` dumps are known examples;
- proposed use flags: `rag` (yes / private / no) and `train` (yes / no), with
  one line of reasoning. Defaults to propose: `own` and the owner's diff of
  `own-fork` → rag yes, train yes; `client` → rag private (local models
  only), train **no until the owner decides** (decision D3 in `README.md`);
  `learning` and `upstream` → no for both (public code the base model already
  knows; it would only dilute his style); `data` → no; `unknown` → no, listed
  for the owner.

## How

Classification is judgment, and a wrong `own` is worse than a wrong
`unknown`. Use author share, remotes, README and licence text, and directory
names; when signals disagree, say `unknown` and explain. Spot-check your own
output: pick 15 projects at random, open them, and confirm the class by
reading code and history. Report the error rate you found.

Be gentle with the machines: rachel is the owner's laptop, the archive SSD is
fast but `/data` is a USB hard disk. Walk each tree once, cache what you
read, run at low I/O priority (`ionice -c3`, `nice`), and keep any single
command under a few minutes or run it in the background.

## Done when

The manifest covers every entry of every listed place (state the counts per
place and how many could not be read); duplicates are linked; the summary
lists totals per class, total lines of `own` code per language, the top 30
`own` projects by size, every `unknown`, and every project with secret
findings. End with the list of questions only the owner can answer (which
`client` projects may be used, and how).
