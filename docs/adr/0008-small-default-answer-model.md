# 0008. Small default answer model: qwen3:4b-instruct

- **Status:** Superseded by [0009](0009-qwen3-8b-without-thinking.md) (amended the text-model choice in [0001](0001-local-only-zero-cost-stack.md))
- **Date:** 2026-11-24

## Context

ADR 0001 picked `qwen3:8b` for text. With RAG only (ADR 0007), the LLM's job is narrow:
read ~6 retrieved chunks, pick verbatim quotes, give a label. On the target 16 GB Mac,
`qwen3:8b` takes ~6.6 GB of GPU memory next to the embedding model (~1.4 GB), and a
single cited answer took ~32 s. `fpl brief` makes one call per named player (15–25 for a
club), which made it a multi-minute run. The owner asked for a lighter model.

## Decision

Default `FPL_LLM_MODEL` is `qwen3:4b-instruct` (Qwen3-4B-Instruct-2507, Q4, ~2.5 GB on
disk, ~4 GB loaded at 8k context). `qwen3:8b` stays a supported setting.

Measures that make the smaller model usable, kept regardless of the model:

- The JSON schema puts `citations` before `players` and `answer`, so the model writes its
  evidence before it commits to a label.
- Context is ordered newest first with publish times (not just dates), and the prompt says
  later statements override earlier ones, e.g. a post-match "it's a knock" over the same
  day's preview "ready to start".
- The quote check in code is unchanged: unverified quotes are dropped, and an answer
  whose quotes all fail is withheld.

`think` is always sent, as false unless `--think` / `/think` turns it on: hybrid models
like `qwen3:8b` think when it's omitted (~75 s per brief call), and instruct-only models
accept false but reject true.

## Consequences

- Faster and lighter, but less than first thought. Measured on the same 8 Chelsea brief
  calls (warm, no thinking): ~7 s per call vs ~11 s for `qwen3:8b`; ~4 GB vs ~6.6 GB loaded.
  (A first "~32 s for 8b" figure included model load time.)
- Clearly weaker labels. In that comparison the 4b labelled all five long-term injured
  players ("remain out of contention", "not yet fit to train") `doubtful` despite explicit
  label definitions, and one player who trained `out`; `qwen3:8b` got 4/5 right, and 5/5
  with thinking (~75 s per call). It also attributed quotes to the wrong player; the brief
  now rejects quotes that aren't about the player (`brief.quote_about`).
- So `qwen3:4b-instruct` is fine for chat, where the quotes are shown, but the brief's
  labels are more reliable with `FPL_LLM_MODEL=qwen3:8b`. Golden tests (`pytest -m llm`)
  and the weekly manual review decide whether to change the default back.
- Model choice is an eval variable: record it with every golden-test run (docs/evaluation.md).
