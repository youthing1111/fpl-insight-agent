# 0006. FPL's status notes as a separate, attributed source

- **Status:** Accepted, amended by [0007](0007-rag-only-no-structured-extraction.md) (no signals to compare with; notes are RAG context) and [0012](0012-fpl-notes-as-fallback-source.md) (citable when the club's news has nothing)
- **Date:** 2026-11-24

## Context

FPL's bootstrap-static publishes an editorial availability note per player: `status`
(`a`/`d`/`i`/`s`/`u`/`n`), `news` ("Back injury - 75% chance of playing"),
`chance_of_playing_*` and `news_added`. It was previously documented as a reference for
checking results by hand, not an input. It is official (premierleague.com domain), free,
covers every player, and arrives with the roster call we already make. But it has no quote and
no link to a club source, so it can't be a `player_signal` (ADR 0004: every claim cites a
quote).

## Decision

- Store it in its own table, `fpl_status`, with one row per change per player, written on every
  roster sync (default every 6 h). History shows when news broke.
- History is valid-from/valid-to. `synced_at` is when a note first appeared. `expires_at`
  stays NULL while the note is current and is set to the change time when a sync finds a
  different note (status, text or chance). The current status is `expires_at IS NULL`.
- Map `status` to our `StatusLabel` (`a`→AVAILABLE, `d`→DOUBTFUL, `i`/`s`/`u`/`n`→OUT) for
  comparison, and keep FPL's raw code and percentages as published.
- Show it **next to** club-sourced signals and always attribute it to FPL (`fpl status`, and
  later the brief and the agent). Never merge it into `player_signal` or use it to set our
  label.
- Use the agreement between our labels and FPL's as an automatic accuracy check once M2
  produces signals.

## Consequences

- Users see a status for every player even before extraction exists, and where there's no
  club news at all.
- Disagreements are visible: either our extraction is wrong, or club news is ahead of FPL (or
  behind it).
- FPL percentages are shown only inside FPL's own note text. Our output stays label-based.
- Using FPL as the accuracy check means errors we share with FPL go undetected. Hand checks
  are still needed on samples.
