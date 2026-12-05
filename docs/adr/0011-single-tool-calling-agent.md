# 0011. One tool-calling agent over the knowledge base, no graph

- **Status:** Accepted (amends [0001](0001-local-only-zero-cost-stack.md): no LangGraph/LangChain),
  amended by [0013](0013-agent-writes-the-answer-with-tool-memory.md) and
  [0014](0014-langchain-create-agent.md) (the loop is LangChain's `create_agent`)
- **Date:** 2026-11-24

## Context

M5 was planned as a LangGraph graph (route → freshness → ingest → retrieve → answer). The
owner chose a smaller scope first: RAG only (no on-demand ingestion), one agent, no
multi-agent and no graph. `fpl ask` was removed; questions go through `fpl chat`.

## Decision

- **`agent/loop.py`: one plain tool-calling loop** on `qwen3:8b`, thinking off for research.
  Tools (`agent/tools.py`, read-only): `retrieve(query, player?)` (hybrid search + reranker,
  `FPL_RETRIEVE_K` excerpts, not the model's choice; a word that starts exactly one current
  player's name is expanded, "cai" → Caicedo) and `query_db(kind)` (`player`, `injuries`,
  `squad`, `recent_sources`; fixed SQLModel queries, never SQL).
- **No output templates or examples in the agent prompt** (owner decision). Research ends when
  the model stops calling tools. A message answered without any tool is out of scope; the
  model's own reply is shown, marked "not from the sources". Otherwise the existing cited
  answer step (`kb.answer.answer_from_hits`) runs over the collected evidence, with the last
  3 turns for follow-ups.
- **A mandatory prompt rule: `retrieve` before `query_db`.** No forced retrieval in code (owner
  decision): if the model skips `retrieve`, the answer has no club excerpts.
- **Safety guardrail (`agent/guards.py`)**: one short call on every message stops threats,
  abuse, hate, private details, self-harm, sexual or illegal requests. Scope is not its job.
  *Removed 2026-11-29 (owner decision): the call and `guards.py` are gone; every message
  goes straight to the agent.*
- **Limits (`agent/limits.py`)**: 90 s per question (half for research), 6 tool calls per
  question, 200k LLM tokens per session (`/new` resets).
- **Answer-side checks**: verbatim quotes (as before); a label needs a verified quote from an
  excerpt that names the player; excerpts are tagged before/after the club's last kickoff.
- Ollama's own tool calling over plain httpx (`llm.OllamaChat(tools=...)`); `langgraph` and
  `langchain-ollama` are removed.

## Consequences

- About 2–3 model calls per news question plus the safety call. Measured warm on a 16 GB M2:
  ~25–35 s per question, ~80% in the answer call (prompt ~2.3k tokens at ~200 tok/s, output
  ~170–260 tokens at ~16 tok/s).
- Without forced retrieval or examples, `qwen3:8b` occasionally skips `retrieve` in longer
  chats (seen: "Who is injured?" → `query_db` only), giving a false "nothing found" unless the
  FPL fallback (ADR 0012) applies.
- On-demand ingestion (the freshness check) is still open for a later M5 step.
