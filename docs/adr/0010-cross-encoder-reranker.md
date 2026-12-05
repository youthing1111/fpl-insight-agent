# 0010. Cross-encoder reranker on CPU (ONNX), not through Ollama

- **Status:** Accepted
- **Date:** 2026-11-24

## Context

Hybrid retrieval (BM25 + k-NN + recency, fused with RRF; ADR 0005) never reads a passage
against the question, so a chunk that only names the player ("Caicedo scored...") can
outrank one about his fitness. Reranking the fused candidates with a cross-encoder is the
standard next stage. It has to be local and free (ADR 0001).

Options tried on 2026-11-24 (16GB M2):

| Option | Result |
|---|---|
| Qwen3-Reranker-0.6B via Ollama (community GGUF, yes/no logprobs; Ollama 0.24 returns logprobs) | Broken: a uniform next-token distribution (every logprob −11.93 = ln 151k). llama.cpp converts the model to a 2-way rank head that Ollama can't serve, and Ollama has no rerank endpoint. |
| llama.cpp `--reranking` server | Works, but a second model server next to Ollama |
| fastembed (ONNX, CPU): `ms-marco-MiniLM-L-12-v2` | Correct order on a 5-passage probe; 20 full chunks in 0.8 s |
| fastembed: `bge-reranker-base` | Wrong order on the same probe; 2.6 s |
| fastembed: `jina-reranker-v1-turbo-en` | Wrong order ("ruled out 3 weeks" last); 0.5 s |

## Decision

`kb/rerank.py`: a `Reranker` protocol and `CrossEncoderReranker` (fastembed,
`FPL_RERANK_MODEL=Xenova/ms-marco-MiniLM-L-12-v2`, cached in `data/models/`). `search` takes
the top `FPL_RERANK_POOL=20` fused candidates, scores `title + chunk` against the question,
fuses the reranker's ranking with the recency ranking (same RRF, recency weight 0.5) and cuts
to k. `FPL_RERANK_MODEL=""` turns it off. This is the one model outside Ollama: it's an
encoder, not an LLM, so "LLM calls go through `fpl_agent.llm`" still holds.

## Consequences

- About 1.1 s per question (embedding + 20 pairs); the model loads in the background when
  `fpl chat` starts. First run downloads ~130 MB from Hugging Face.
- New dependency: fastembed (onnxruntime, tokenizers, huggingface-hub; no torch).
- MS MARCO models match names more than intent: on "Is Caicedo fit?" an Ecuador goal chunk
  still scores high. The gain is unmeasured until the retrieval recall@k eval exists; tune
  the pool, recency weight or model against that eval, not by eye.
- Revisit if Ollama ships a rerank endpoint (one server, Metal).
