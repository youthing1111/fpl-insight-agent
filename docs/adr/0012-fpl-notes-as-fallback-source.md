# 0012. FPL's notes as citable sources when the club's news has nothing

- **Status:** Superseded by [0013](0013-agent-writes-the-answer-with-tool-memory.md) (amended
  [0006](0006-fpl-status-as-attributed-side-source.md))
- **Date:** 2026-11-24

## Context

ADR 0006 keeps FPL's status notes as attributed context that is never cited. With the agent
(ADR 0011), a question the club's news doesn't cover (or one where the model only called
`query_db`) ended in "nothing in the stored sources", although FPL had a note for every
player involved.

## Decision

When the answer step has no club excerpts but FPL notes for the players involved,
`kb.answer.fpl_note_hits` turns each note into an in-memory excerpt (never stored), titled
`FPL status note: <player>`, linking to fantasy.premierleague.com. `FPL_FALLBACK_RULES` is
appended to the answer prompt: the sources are FPL editors' notes and every statement must be
attributed to FPL. The model writes the answer freely (no fixed text, owner decision); quotes
are verified against the note text and labels still need a verified quote naming the player.
With club excerpts present nothing changes: FPL notes stay uncitable context.

## Consequences

- "Who is injured?"-style questions get FPL's view instead of "nothing found".
- FPL's notes lag the club (e.g. a post-match "knock, we need to wait" vs. FPL's earlier
  "75% chance"), so a fallback answer can be out of date; it's always attributed to FPL.
- Not yet observed in a real chat run (an offline test covers it).
