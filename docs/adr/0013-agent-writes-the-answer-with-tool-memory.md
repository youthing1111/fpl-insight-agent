# 0013. The agent writes the answer; history keeps tool calls; FPL notes come with every search

- **Status:** Accepted (amends [0011](0011-single-tool-calling-agent.md), supersedes
  [0012](0012-fpl-notes-as-fallback-source.md)), amended by
  [0015](0015-chat-shows-unverified-answers.md) (no withholding)
- **Date:** 2026-11-25

## Context

Under ADR 0011 the research loop's last call already wrote an answer, which was streamed,
thrown away, and written again by a separate answer call (`kb.answer.answer_from_hits`). The
answer appeared, vanished and reappeared, and the extra call cost 5–10 s. Hand-checked chat
runs (Chelsea, 2026-11-25) also showed:

- follow-ups ("how about james") answered from history without a search, with invented
  quotes, because history held questions and answers but not the searches behind them;
- answers with no quote at all, so nothing was checked (`check_quotes` only checks quoted
  spans), and wrong summaries such as "James is expected to return";
- "our next fixture against Leeds" (written before Leeds) read as the next match;
- labels contradicting the evidence ("a knock, we need to wait" → `out`), partly because the
  `out` definition said "injured with no return date".

## Decision

- **One loop, the final reply is the answer.** No separate answer call. `check_quotes` runs
  on the reply against the evidence the tools returned; an answer with evidence but no
  verified quote is withheld.
- **The answer rules move into `AGENT_SYSTEM`**: a one-word status for the next match (`out`,
  `doubtful`, `available`, `unknown`) with definitions; hedges kept as hedges; one sentence
  quoted from a single excerpt with its `[n]`; the club's reporting never presented as the
  manager's words; statements written before the last match are about that match; answer in
  the question's language, search in English; "clear and concise", no sentence limit.
- **Match context by name**: the prompt states the last match (score, "already played") and
  the next match from FPL `/fixtures/` (`fixtures.match_note`).
- **`retrieve` returns full chunks**, numbered `[n]` for the whole question, with publish time
  tagged before/after the last match, **plus FPL's current status for each player the query
  names**, numbered and citable. This replaces 0012's fallback-only rule: the model saw FPL's
  notes only if it called `query_db`, which it rarely did. The prompt asks it to prefer club
  quotes and to state both views when they differ.
- **History is the last 10 turns as messages, tool calls and results included**:
  user → assistant tool call → tool result → assistant answer. Before every model call the
  oldest whole turns are dropped while the prompt would exceed `num_ctx` minus 512 tokens for
  the reply (estimated at 3.5 chars/token; measured ~3.85 on news text).
- Thinking stays off. Thinking on the answering call only was tried: about +10 s, longer and
  padded answers, and it didn't fix the labels (the `out` definition did).

## Consequences

- Two model calls per news question (tool choice, answer) plus the safety check. Measured
  warm on a 16 GB M2: ~18–20 s for a first question, ~31 s for a follow-up (more prompt),
  ~43 s when a turn is dropped (the cached prompt prefix changes, so Ollama re-reads it).
- Chelsea, 3-question sequences, two wordings: 6/6 correct with tool history, 4/6 with
  history as a context block in the question, 2/6 with questions and answers only.
- A turn with history costs ~1.9k tokens; with `num_ctx` 8192 about two earlier turns fit.
  In a 7-question chat, once turns were dropped, three follow-ups answered from old tool
  results without searching, one of them wrong. Open.
- A reply that used no tool is treated as out of scope and shown unchecked (no code check,
  owner decision).
- `tests/test_golden.py` still exercises `kb.answer.answer_question`, not the agent.
