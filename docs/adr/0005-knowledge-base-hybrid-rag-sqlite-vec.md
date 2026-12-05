# 0005. Knowledge base with hybrid RAG in SQLite (sqlite-vec + FTS5)

- **Status:** Accepted, amended by [0007](0007-rag-only-no-structured-extraction.md) (no extracted-signals layer)
- **Date:** 2026-11-24

## Context

Extracted `player_signal` rows answer status questions ("Is Caicedo fit?") well through SQL,
but the chat agent also needs free-form questions answered from the articles themselves
("What did Alonso say about the striker situation?", "What does 'doubtful' mean in FPL?").
That needs retrieval over text, which in turn needs a vector index and a defined knowledge
base. Constraints: $0, local only, one 16 GB Mac, every answer cited (ADR 0001, 0004).

## Decision

**Store.** Vectors live in the existing `data/fpl.db` through the
[sqlite-vec](https://github.com/asg017/sqlite-vec) extension (`vec0` virtual table), next to an
FTS5 keyword index over the same chunks. There is no separate vector server.

**Retrieval is hybrid.** BM25 (FTS5) and vector k-NN run side by side and are merged with
reciprocal rank fusion. Dense-only retrieval misses exact player names ("Lacroix",
"Joao Pedro"), which are central to almost every query here.

**Embeddings.** A local Ollama embedding model (default `qwen3-embedding:0.6b`, ~640 MB,
configurable). Each chunk row records the model name and dimension; changing the model means
re-embedding, never mixing.

**Knowledge base layers.**

| Layer | Content | Access |
|---|---|---|
| Article chunks | `source.text` split on paragraphs (~300 tokens, small overlap), with char offsets into the source | Hybrid retrieval |
| Extracted signals | `player_signal` rows (label, type, verbatim quote) | SQL first; quote text also embedded |
| Player profiles | One card per rostered player: names, aliases, club, position, `active` | SQL + retrieval ("who is X") and entity resolution |
| FPL rules / glossary | Rules and help pages from `fantasy.premierleague.com` (a premierleague.com domain) | Hybrid retrieval, new `SourceKind` |

**Citations.** Every chunk maps to a `source` row and a char span, so a RAG answer can cite a
URL and its quotes can be checked for verbatim matches in code, the same as extracted signals.

**Order.** It's built after M2 relevance filtering and dedup, so the index only holds
filtered, deduplicated first-team content, and before LLM extraction. Signal embeddings
follow once extraction exists.

## Consequences

- One file holds raw text, facts and vectors. Joins (chunk → source → player) are plain SQL,
  and deleting `fpl.db` still rebuilds everything from `data/raw/`.
- sqlite-vec does brute-force k-NN. That's fine for tens of thousands of chunks (20 clubs ×
  a season), but would need an ANN index or another store at millions.
- The extension has to load in every connection (`enable_load_extension`). Some Python
  builds disable it, so `fpl doctor` should check it.
- An extra model in RAM (~1 GB) alongside `qwen3:8b`. Embedding is batched at ingest, not
  per query, except for the query vector itself.
- Retrieval quality needs its own eval (recall@k / MRR on synthetic Q&A), separate from the
  extraction golden tests.
- FPL rules pages may be client-rendered like premierleague.com news. Check robots.txt and
  the fetch path before relying on them, and record what you find in `docs/data-sources.md`.
