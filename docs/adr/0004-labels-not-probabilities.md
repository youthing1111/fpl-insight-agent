# 0004. Categorical labels with cited quotes, not probabilities

- **Status:** Accepted
- **Date:** 2026-11-19

## Context

Press-conference language is hedged ("we'll assess him", "he has a chance"). A numeric
probability from an 8B model would look precise but be uncalibrated, and hard to check by
hand.

## Decision

Each signal carries one label: `available`, `doubtful`, `out` or `unknown`. It also carries
the **verbatim quote** it was derived from and a link to the source. Hedged statements map to
`doubtful`, and statements that say nothing about fitness map to `unknown`.

## Consequences

- Easy to review by hand and to evaluate (label accuracy per gameweek).
- The user reads the quote and judges the nuance; the system doesn't hide it behind a
  number.
- Loses granularity, e.g. "75% chance". If calibration data builds up from evaluations, a
  probability can be added later as an extra field without replacing the label.
