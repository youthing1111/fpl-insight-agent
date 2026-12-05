# 0001. Local-only, zero-cost stack

- **Status:** Accepted, amended by [0011](0011-single-tool-calling-agent.md) (no LangGraph/LangChain)
  and [0014](0014-langchain-create-agent.md) (the agent on LangChain again)
- **Date:** 2026-11-19

## Context

The project's budget is $0, and it runs on a single MacBook (Apple M2, 16 GB). Hosted LLM,
speech-to-text and tracing services would be faster or more accurate, but all cost money
beyond small free tiers.

## Decision

Every component must be free and run locally:

- LLMs: Ollama (`qwen3:8b` for text, `qwen2.5vl:7b` for vision).
- Speech-to-text: mlx-whisper.
- Storage: SQLite.
- Tracing: self-hosted Langfuse, not LangSmith cloud.
- Orchestration: LangGraph / LangChain (MIT).

## Consequences

- No API keys, no usage bills, no data leaving the machine except requests to the sources.
- 8B models are weaker at extraction than frontier models, so we rely on strict schemas,
  code-level guardrails (verbatim-quote check) and golden tests.
- Memory is tight: only one large model can be loaded at a time.
- Swapping in a hosted model later should only need a config change (`langchain-ollama` →
  another chat model), so keep model access behind a single factory.
