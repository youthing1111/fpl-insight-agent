# 0009. Answer model qwen3:8b, thinking off

- **Status:** Accepted (supersedes [0008](0008-small-default-answer-model.md))
- **Date:** 2026-11-24

## Context

ADR 0008 made `qwen3:4b-instruct` the default to save memory and time. Measured on the same
8 Chelsea brief calls (warm, same prompts and excerpts):

| Model | Long-term injured labelled `out` | Other wrong labels | Per call |
|---|---|---|---|
| `qwen3:4b-instruct` | 0/5 (all `doubtful`) | 1 (a player who trained → `out`) | ~7 s |
| `qwen3:8b`, no thinking | 4/5 | 2 (`doubtful` instead of out/available) | ~11 s |
| `qwen3:8b`, thinking | 5/5 | 0 | ~75 s |

A false `available` or a wrong `doubtful` is the expensive error (docs/evaluation.md), and
the 4b's errors were systematic, not fixable by prompt changes.

## Decision

Default `FPL_LLM_MODEL=qwen3:8b` with `FPL_LLM_THINK=false` for chat, `ask` and `brief`
alike. Thinking stays available per run (`--think`, `/think`) for a careful check.
`think` is always sent explicitly, because Qwen3 hybrid models think when it's omitted.

The measures added under 0008 stay: evidence-first JSON schema, newest-first context with
publish times, the brief's excerpts and fitness gate, and `brief.quote_about`.

## Consequences

- ~6.6 GB loaded plus ~1.4 GB for the embedder: fits a 16 GB Mac, but not next to the
  vision model (Ollama swaps them).
- A brief with ~24 availability calls takes about 4–5 minutes. Answers are cited and
  quote-checked either way; the model choice only changes label quality.
- `qwen3:4b-instruct` remains a valid setting for low-memory runs, with the error profile
  above.
