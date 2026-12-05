# 0015. Chat shows answers without a verified quote

- **Status:** Accepted (amends [0013](0013-agent-writes-the-answer-with-tool-memory.md))
- **Date:** 2026-11-28

## Context

ADR 0013 withheld a chat reply that had evidence but no quote found word for word in a
source, replacing it with "The model's answer couldn't be verified against the sources, so
it isn't shown." The owner doesn't want answers hidden.

## Decision

- `fpl chat` shows the agent's reply as written whether or not a quote was verified (owner
  decision). `check_quotes` still runs: a quoted span not in a source loses its quote marks,
  so nothing unverified is presented as a quote.
- No marker or note is added (no footer, per the chat's owner decisions).
- `fpl brief` and `kb.answer.answer_question` keep withholding.

## Consequences

- An answer can now rest on the model's paraphrase alone, with no on-screen sign that no
  quote was verified. qwen3:8b has invented quotes before (ADR 0013); those now show as
  unquoted claims next to real `[n]` citations.
- Hand-checking accuracy (owner preference) has to catch these; `Answer.verified` still says
  whether any quote checked out, for tests and evals.
