# Architecture decision records

Short records of decisions that are expensive to reverse or not obvious from the code.
Format: [Michael Nygard's ADR](https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions).

| # | Decision | Status |
|---|---|---|
| [0001](0001-local-only-zero-cost-stack.md) | Local-only, zero-cost stack | Accepted, amended by 0011 and 0014 |
| [0002](0002-pl-content-api-for-discovery.md) | PL content API for discovery instead of per-club scrapers | Accepted, amended by 0016 |
| [0003](0003-native-ollama-not-docker.md) | Run Ollama and the app natively; Docker only for infrastructure | Accepted |
| [0004](0004-labels-not-probabilities.md) | Categorical labels with cited quotes, not probabilities | Accepted |
| [0005](0005-knowledge-base-hybrid-rag-sqlite-vec.md) | Knowledge base with hybrid RAG in SQLite (sqlite-vec + FTS5) | Accepted, amended by 0007 |
| [0006](0006-fpl-status-as-attributed-side-source.md) | FPL's status notes as a separate, attributed source | Accepted, amended by 0007, 0012 and 0013 |
| [0007](0007-rag-only-no-structured-extraction.md) | RAG only: no structured extraction step | Accepted |
| [0008](0008-small-default-answer-model.md) | Small default answer model: `qwen3:4b-instruct` | Superseded by 0009 |
| [0009](0009-qwen3-8b-without-thinking.md) | Answer model `qwen3:8b`, thinking off | Accepted |
| [0010](0010-cross-encoder-reranker.md) | Cross-encoder reranker on CPU (ONNX), not through Ollama | Accepted |
| [0011](0011-single-tool-calling-agent.md) | One tool-calling agent over the knowledge base, no graph | Accepted, amended by 0013 and 0014 |
| [0012](0012-fpl-notes-as-fallback-source.md) | FPL's notes as citable sources when the club's news has nothing | Superseded by 0013 |
| [0013](0013-agent-writes-the-answer-with-tool-memory.md) | The agent writes the answer; history keeps tool calls; FPL notes with every search | Accepted, amended by 0015 |
| [0014](0014-langchain-create-agent.md) | The agent runs on LangChain's `create_agent`, traced with Langfuse | Accepted |
| [0015](0015-chat-shows-unverified-answers.md) | Chat shows answers without a verified quote | Accepted |
| [0016](0016-club-site-discovery-and-pl-rewrite-dedup.md) | Discover news on club websites too; drop PL retellings of club articles | Accepted |

## Writing a new ADR

1. Copy [template.md](template.md) to `NNNN-short-title.md`, using the next number.
2. Keep it under a page: context, decision, consequences.
3. Never edit an accepted ADR's decision. Supersede it with a new ADR and update the status
   of both.
