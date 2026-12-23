# T07 — Build the training dataset from the owner's projects

Read `00-CONTEXT.md` first. Needs T02 (manifest) and T06 (the held-out lock
file). Decision D3 (client code) must be answered before client projects
are included; without an answer, build from `train: yes` projects only.

## Why

A fine-tune is only as good as its examples. Raw files teach a model to
recite; the owner wants a model that works the way he does. The useful
signal is in how his code changed and why: commits, reviews, the
instructions he gave agents, the conventions his repos share.

## What to build

A reproducible pipeline: manifest in, versioned dataset out
(`~/.local/share/blazen/corpus/datasets/<version>/`, never in git), with a
data card that says what is in it.

**Inclusion and safety, in this order:**

1. Only projects the manifest marks `train: yes`, canonical copies, minus
   everything in T06's lock file (held-out repos and everything after the
   cut-off). Verify the exclusion with a test that fails if any held-out
   file or commit hash appears in the dataset.
2. Only what the owner wrote: for forks, his diffs; in shared repos, commits
   by his identities. Drop vendored, generated and minified code, lock
   files, notebooks' outputs, data files.
3. Secrets: nothing from files or commits with findings in the manifest,
   then scan the built dataset again and fail the build on any hit. A secret
   in weights cannot be taken back out.
4. Personal data: database dumps and fixtures with real names, emails or
   addresses stay out. Sample the output for this and report what you found.
5. Near-duplicate removal (the skeleton projects in `_skels` and their many
   generated copies will otherwise dominate).

**Example types** (measure how many each source yields before investing):

- **Commit to change**: instruction = commit message (cleaned), context =
  the touched files before, output = the diff or new file content. The
  format must match how the serving stack presents edits; decide it together
  with what T06's harness loop uses.
- **Completion in context**: a function body given the file above it and the
  signatures it uses.
- **Explain and navigate**: question and answer pairs about a repo, written
  by a **local** model from the code and then checked automatically against
  the repo (answers that name a file or symbol that does not exist are
  dropped). No code goes to a cloud model for this.
- **Agent transcripts and logs** (decision D5 is answered: yes, use all
  logs and history; sources are listed in the context file's "Iteration 2"
  section). They hold his instructions and corrections, which is the
  closest thing to "how he wants an agent to behave", and also everything
  he ever pasted. Rules: redact secrets before anything is stored; drop
  turns that quote projects the manifest marks `train: no`; keep what **he**
  wrote (requests, corrections, rejections) and the final code that
  survived in git. Whether the assistant's own text may be used as training
  targets is decision D9: Anthropic's terms restrict using model output to
  train competing models, and the owner should read them for his case; until
  he answers, use assistant turns only as context, never as the target.
- **Conventions**: `AGENTS.md`, `CLAUDE.md`, READMEs and docs as instruction
  context, not as text to memorise.

Use the base model's own chat template and tool-call format (Qwen4, see its
model card), with thinking handled the way the card says, or the tuned
model will unlearn tool calling. Keep a slice of general coding examples out
of scope here but note in the data card that mixing some in is the usual
guard against forgetting; T08 decides.

Split train / validation by repo and time, not at random, so validation
loss means something.

## Incremental by design

T09 reruns this on a schedule. Make each stage cached by content hash, and
make "what changed since version N" a first-class output. A full rebuild
must give the same dataset from the same inputs.

## Done when

A first dataset version exists with a data card: examples per type, per
language, per project (top 20), token counts, what was excluded and why,
the secret and held-out checks passing, and 30 random examples per type
that you read yourself and judged (report how many were good, and fix the
generator when the rate is poor rather than shipping volume). State honestly
whether there is enough data: a few thousand good examples can shift style;
it will not teach new capability.
