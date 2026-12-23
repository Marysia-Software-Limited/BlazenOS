# T05 — RAG over all projects: archive sources, code-aware retrieval

Read `00-CONTEXT.md` first. Needs T02's manifest for the archive part; the
bug fix in step 1 needs nothing.

## Why

The knowledge base indexes paul's `~/dev`, documents and the NAS. The
archive (hundreds of the owner's older projects, mostly on rachel) is not
in it, and the indexer treats code like prose: fixed 2,400-character chunks,
no notion of project, symbol or language. For a coding proxy the retrieval
unit should be "the function and where it lives", and results should be
filterable by project.

## What to do

1. **Fix the silent size skip** (small, separate commit). `iter_files` in
   `knowledge/core/sources.py` skips text files over `max_kb` (512 KB) without
   a word, which left the `heard` source empty: its daily
   `transcripts.jsonl` files are 0.9 to 1.2 MB. Log one warning per run with
   the count and largest file skipped for size, per source. Give `heard` a
   limit that fits (16 MB) in the default config. Check how a `.jsonl`
   transcript is chunked: one JSON line per segment makes poor passages;
   chunk on the `text` field with time and speaker kept as metadata if that
   is what it takes. **The owner has not approved deploying this yet**
   (decision D6): build and test it, deploy when he says yes. `heard` is
   private; keep it so.
2. **Archive sources from the manifest.** A source type that takes its roots
   and privacy from `manifest.jsonl` (`rag: yes / private / no`), instead of
   hand-listed paths. Canonical copies only; duplicates skipped. For
   `own-fork`, index the files the owner changed, not the whole upstream.
3. **Getting rachel's files to the index.** The index lives on paul; the
   archive lives on rachel's external SSD. Options: paul's `/data/archive`
   if T02 showed it is a current copy; a read-only pull to paul; or a
   read-only mount. rachel must not depend on paul, and nothing may write to
   rachel's archive. Pick with numbers (size, freshness) and ask the owner
   before copying more than a few GB anywhere.
4. **Code-aware chunks.** Split source files on definitions (tree-sitter if
   its grammars install cleanly into the deployed venv, otherwise
   per-language heuristics; measure which the corpus needs from T02's
   language totals). Each chunk carries project id, relative path, language,
   symbol name, line range and last-commit date, and its text starts with a
   one-line header (`project/path:lines symbol`) so both the keyword and the
   vector index see it. Keep the heading-aware splitter for prose. Token
   redaction still runs before storage.
5. **Search with filters.** `search()`, `/v1/rag/search` and the MCP tool
   take optional `project`, `language`, `path` filters, and results return
   the metadata. Old callers keep working.
6. **Git history as a source** (cheap, valuable): commit messages with the
   list of touched files, for the owner's commits only, as their own chunk
   kind. Answers "when and why did I change X".
7. **Retrieval test for code.** The nightly tuner evaluates on 12 questions
   written by Claude from shareable chunks. Add a code set built locally,
   without sending private code anywhere: for a sample of functions, the
   query is the docstring or the commit message, the target is the chunk.
   Report recall@5 and MRR@10 before and after steps 4 to 6, per language.
   If a reranker is worth trying, try one small local cross-encoder and
   report the gain against its latency; keep it only if it pays.

## Limits

- Bulk embedding uses the 3090 when idle and will pause for the coding model
  and for games; plan for a first index that takes more than one night
  (`index.max_chunks_per_run`), and report the projected time.
- Schema changes to `rag.db` need a migration that keeps existing vectors;
  re-embedding 80k chunks is hours. Back the store up first
  (`~/.local/share/blazen/rag`, about 1 GB).
- The voice path waits at most `search.budget_ms` (400 ms) for the RAG. Do
  not make search slower for Jessica; measure p50 and p95 before and after.

## Verify

Unit tests (chunker per language, filters, manifest-driven sources, size
warning, migration), `make test-fast`, then live: index two archive
projects, ask questions whose answers are in them through `paul-rag`, check
the private ones never appear in MCP results or cloud prompts.

## Done when

The archive's allowed projects are indexed or queued with a time estimate,
the code retrieval numbers are in the report, docs
(`22-KNOWLEDGE-RAG.md`, `07-CONFIGURATION.md`) match, and nothing was
written to rachel's archive.
