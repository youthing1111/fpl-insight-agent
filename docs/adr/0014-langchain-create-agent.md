# 0014. The agent runs on LangChain's `create_agent`, traced with Langfuse

- **Status:** Accepted (amends [0011](0011-single-tool-calling-agent.md): the loop and the
  plain-httpx agent client)
- **Date:** 2026-11-28

## Context

ADR 0011 removed LangGraph/LangChain and wrote the agent as a hand-rolled loop over Ollama's
`/api/chat` with httpx. The owner wants the agent on LangChain again (owner decision), and
Langfuse was installed but nothing sent traces to it.

## Decision

- **`agent/loop.py` uses `langchain.agents.create_agent`** (LangChain 1.x; it runs on
  LangGraph) with `ChatOllama` (`langchain-ollama`). The model is built from the guard's
  `OllamaChat` by `llm.agent_model`, so model, `num_ctx`, `temperature` and keep-alive stay
  identical (a different `num_ctx` reloads the model). `reasoning` is always a bool: None
  leaves `think` out and qwen3:8b would think. A unit test checks the request body.
- **Behaviour is unchanged, moved into one middleware (`_Limits`)**: `wrap_model_call`
  checks time, fits the context (oldest whole turns dropped) and, once the tool budget or
  half the question's time is spent, sends the next call with no tools so the model answers;
  `wrap_tool_call` runs the tool budget, the step report and tool errors. A tool call over
  the budget gets a "Not run" tool message (the model needs one per call). Tools are
  `StructuredTool`s built from `AGENT_TOOLS` (schemas stay in `kb/prompts.py`).
- **Streaming and the time cut** go through a callback (`_Stream`, `raise_error`), which
  runs in the model's thread, so a slow reply is still cut mid-stream.
- **Langfuse tracing** via its LangChain `CallbackHandler` (`tracing.py`), only when
  `LANGFUSE_HOST` and both keys are set.
- **Only the agent moves.** The guard, `fpl brief` and embeddings stay on plain httpx
  (`fpl_agent.llm`), so they aren't traced.

## Consequences

- Measured warm on the same three questions (16 GB M2, wall clock): 25.8 / 33.5 / 31.7 s
  vs 25.8 / 33.6 / 31.8 s before; same tool calls and answers. The framework adds no
  visible latency.
- LangGraph runs tools on worker threads: the SQLite engine uses
  `check_same_thread=False`, and tool calls run one at a time under a lock.
- The graph's message reducer merges messages that share an id, so the current turn is
  found by the question's id, not by counting messages.
- Less direct control: a langchain-ollama change in how `think` or `num_ctx` is sent would
  bring back the reload/thinking slowdowns; the payload test guards this.
- More dependencies (langchain, langgraph, langsmith, ollama client). LangSmith is
  installed transitively but never enabled ($0, ADR 0001).
- Swapping the agent's model is again a matter of another LangChain chat model.
