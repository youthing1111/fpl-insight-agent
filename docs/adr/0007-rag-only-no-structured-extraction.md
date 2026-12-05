# 0007. RAG only: no structured extraction step

- **Status:** Accepted
- **Date:** 2026-11-24
- **Amends:** [0005](0005-knowledge-base-hybrid-rag-sqlite-vec.md) (drops the extracted-signals
  layer), [0006](0006-fpl-status-as-attributed-side-source.md) (no signal-vs-FPL comparison)

## Context

M2 planned an LLM extraction step: every article → `qwen3:8b` → `player_signal` rows (player,
label, verbatim quote), queried with SQL for status questions, with RAG (ADR 0005) on top
for free-form ones. A first version was built and partly run (52 sources, 42 signals). The
owner decided that one retrieval path is enough for this project and that the extraction
pipeline (prompt, schema, validation, entity resolution, re-extraction on prompt changes)
isn't worth maintaining next to it.

## Decision

- Remove structured extraction: the `extract/` package, the `player_signal` table, and the
  `fpl extract` / `fpl signals` commands.
- Every question, including "who's out?", is answered by hybrid RAG over the stored sources
  (ADR 0005), with FPL's attributed status notes (`fpl_status`, ADR 0006) as extra context.
- ADR 0004's output rules still apply, to the generated answer: a label
  (`available`/`doubtful`/`out`/`unknown`), never a probability of our own, plus verbatim
  quotes with source links. Code checks every quote against `source.text` before the answer
  is shown.
- Keep everything upstream: ingest filters, `content_hash` dedup (one copy of each story is
  indexed), the roster and `current_players`.

## Consequences

- Less code and one place where language understanding happens (query time).
- Status answers cost an LLM call per question (~10-30 s locally) instead of being
  precomputed, and the same question can yield a different label on a re-run. Temperature 0
  and a fixed prompt reduce that but can't remove it.
- Squad-wide questions depend on retrieval recall: a player missing from the top-k chunks
  can be missed. Retrieval evals (recall@k on squad questions) and FPL's per-player notes as
  a fallback matter more than they did with extraction.
- "Latest statement wins" is decided by the model from dated chunks, so chunks carry their
  source's publish date and retrieval should prefer recent sources.
- Accuracy checks move from stored labels to answers: golden question → expected label and
  source, plus the manual gameweek review.
- If those costs prove too high, extraction can come back as a cache on top of RAG (answers
  per player, stored with their quotes) rather than as a separate pipeline.
