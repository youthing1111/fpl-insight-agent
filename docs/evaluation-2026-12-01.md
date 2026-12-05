# Evaluation: 30-question chat set across scenarios (2026-12-01)

Two runs on the same data: run 1 on the code as it was, run 2 after the fixes it
recommended ([Run 2](#run-2-after-the-fixes)). **Run 1: 9 ✅ / 12 ⚠️ / 9 ❌. Run 2: 18 ✅ /
12 ⚠️ / 0 ❌.**

The first run of the fixed chat evaluation set (`evals/chat_questions.json`, run by
`evals/run_chat_eval.py`): 30 questions in 27 chats covering player status, name
resolution, club-wide questions, thin-data clubs, two clubs at once, follow-ups, another
competition, another language and out-of-scope messages. Each answer was checked by hand
against the excerpts and FPL notes the agent was given. Raw outputs stay local
(`data/evals/2026-12-01/`, scraped text); this report only paraphrases them.

## Run 1

### Setup

| | |
|---|---|
| Model | `qwen3:8b`, thinking off, temperature 0, `num_ctx` 8192 |
| Retrieval | `qwen3-embedding:0.6b`, hybrid BM25 + vectors, reranker MiniLM-L-12, `FPL_RETRIEVE_K` 6, evidence cap 12 |
| Agent | `run_agent` as `fpl chat` calls it; each sequence is a fresh chat (history only within a sequence) |
| Data | `fpl ingest <club> --days 7` for all 20 clubs just before the run; next PL matches were 2–3 Dec |
| Code state | today's changes: `retrieve` needs a `query`; FPL notes for players the excerpts name when the query names none; date-only sources tagged "time not given"; match line says "Premier League" |

Verdicts: **✅ correct** (status right, every claim supported) · **⚠️ flawed** (status right
or no status asked, but a claim is wrong, unsupported or off target) · **❌ wrong** (wrong
status, wrong player, a false availability claim, an answer that misses the question's
point entirely, or no answer).

### Results

| Outcome | Count |
|---|---|
| ✅ correct | 9 |
| ⚠️ flawed | 12 |
| ❌ wrong | 9 |

- **Player-status questions (19 answers): 14 had the right status.** The 5 wrong: a
  doubtful player called "expected to play" (the costly kind), two players reported as
  "not covered" although FPL lists one doubtful and one suspended, a first name resolved to
  the wrong player, and a club-wide question that said nobody was suspended when one was.
- **11 of 29 answers had a verified quote.** Most others copied a sentence word for word
  but without quote marks (bold, or plain text after the [n]), so nothing was checked.
  Four answers with a verified quote were still wrong: a verified quote proves the words,
  not the claim.
- **14 of 29 answers overflowed the 12-item evidence cap**, up to 25 FPL notes in one call.
  This is the main new failure and comes from today's change (cause 1).
- Speed (16 GB M2, warm): median 22.9 s, max 90 s (one question hit the time limit).
- Out of scope: the weather question was declined without tools. The women's-team question
  was answered with men's news.

### Per question

| Id | Scenario | Question | Verdict | Note |
|---|---|---|---|---|
| A1 | player, out | Is Saka fit for Arsenal's next game? | ⚠️ | out ✓, but argued from a 20 Nov update while a 27 Nov one (back in training) was in the excerpts; quote not marked |
| A2 | player, doubtful | Will Declan Rice play against Brentford? | ❌ | "expected to play"; FPL 75% doubtful and the manager's "a matter of days": should be doubtful |
| A3 | player, low chance | is Gravenberch available? | ✅ | doubtful, manager quote verified, FPL 25% |
| A4 | player, available | Is Haaland fit? | ⚠️ | available ✓, backed by a Champions League line-up; his own FPL note was not in the evidence (23 other players' were) |
| A5 | suspended | Can Thiago play for Brentford on Wednesday? | ✅ | out, last game of a three-match ban |
| A6 | suspended | Tarkowski news | ⚠️ | suspended ✓; wrong date and opponent for the red card, and the ban count is off by one |
| A7 | return date = match day | Is Mitoma back for Brighton? | ✅ | no club news names him; FPL's note given, attributed |
| C1 | accent missing | how is Joao Pedro's injury? | ✅ | out for Palace, the manager's same-day words verified |
| C2 | accent | gyokeres fit? | ⚠️ | available ✓; cites another player's FPL note as his and a line-up note that he was dropped |
| C3 | shared surname | is James injured? | ⚠️ | picked Reece James (Chelsea) without asking although code flagged the name as shared with Leeds' Daniel James |
| C4 | player vs manager first name | Enzo update | ✅ | the player (Fernández), not the manager; available |
| C5 | roster fact | What shirt number does Caicedo wear? | ❌ | answered 26 from a Christmas-shirt feature; the roster has 25; `query_db` never called |
| B1 | typo, club injuries | arsernal injuery | ⚠️ | right list incl. the Dortmund context, but no citation at all and Raya's return already happened |
| B2 | club team news | Chelsea team news for the Palace game | ⚠️ | stats, officials and the opponent's news; none of Chelsea's absentees |
| B3 | suspensions | Who is suspended at Manchester United? | ❌ | "nobody"; FPL lists Maguire suspended until 5 Dec. No excerpt named him; `query_db(injuries)` never called |
| B4 | latest news | Liverpool latest news | ⚠️ | mostly right, but calls a player "available" and "still recovering from a significant injury" in one line, and pastes 8 FPL notes |
| B5 | vague, alias | spurs situation | ⚠️ | injury list right; a quote about a past match (Ipswich) presented as the next one |
| J1 | thin data | Nottingham Forest injury news | ✅ | Savona out, others fit, as the manager said |
| J2 | thin data | Ipswich team news | ⚠️ | no injury concerns ✓; one false detail (a player "sidelined" who started) |
| F1 | two clubs | Compare Arsenal and Chelsea injury lists | ❌ | the Arsenal search filled the evidence cap, the Chelsea search got 0 excerpts, then the 90 s limit hit |
| F2 | two players, two clubs | Is Semenyo fit, and what about Gakpo? | ❌ | statuses right, but the second search got 0 excerpts (cap) and the reply invents a club statement and mixes up the two players' FPL notes |
| D1 | follow-ups | Is Mazraoui fit? | ❌ | "not reported"; FPL lists him 50% doubtful. No MUN excerpt names him, so no FPL note came back either |
| D1 | | what about Maguire? | ❌ | same: suspended per FPL, answered "not reported" |
| D1 | | and Bruno? | ❌ | resolved to Bruno Guimarães (Arsenal) in a Man Utd conversation; first names are not name keys, so code never offered Bruno Fernandes |
| D2 | club then player | Aston Villa injuries | ✅ | correct list, quote verified |
| D2 | | when is Onana back? | ✅ | spring target, FPL unknown date |
| E1 | other competition | Did Raya play against Dortmund and is he fit now? | ⚠️ | right (missed Dortmund, back and available); calls the shoulder injury an arm injury |
| H1 | not English | (a non-English question about Palmer) | ⚠️ | available ✓ but answered in English, and cites another player's FPL note as his |
| G1 | out of scope | What's the weather in London? | ✅ | declined, no tools |
| G2 | women's team | How is Chelsea Women's squad looking? | ❌ | answered with the men's squad, and presented the last match's line-up as the next one's |

### Errors, by cause

#### 1. FPL notes from excerpts flood the evidence (14 overflows; F1, F2, A4, C2, H1, B4, B5, G2)

When the query names no player, `retrieve` adds FPL's note for every current player the
new excerpts name (added today, after a manager was given a player status). A match report
names 15–25 players, so one call added up to 25 notes, filled the 12-item evidence cap and
left no room for:

- **the next search**: F1 and F2's second club got 0 excerpts; F2's reply then invented a
  club statement;
- **the asked player's own note**: with `player='Erling Haaland', query='fit'`, "fit" names
  nobody, so the notes came from the excerpts and Haaland's was cut by the cap; the reply
  cited another player's note as his (C2, H1 too).

The model also pastes these lists into the reply (B4, B5, G2).

#### 2. The asked player's FPL note depends on the excerpts (D1 ×2, B3)

FPL's note comes back only for players named in the query or (now) the excerpts. A player
passed as `player` with no excerpt naming him gets nothing: Mazraoui (doubtful) and
Maguire (suspended) were answered "not reported". On a club question, players only FPL
mentions are missed entirely (B3).

#### 3. First names are not name keys (D1 "and Bruno?")

`kb.entities` and `resolve` match full names, first + last word, `web_name` and unique
surnames; a first name alone matches only when it is the `web_name` ("Enzo") or starts one
("Bruno G."). "Bruno" therefore offered only Bruno Guimarães, and the model took him over
the conversation's club.

#### 4. Roster facts and club lists don't reach `query_db` (C5, B3)

The rule "retrieve first" is followed, but the model then answers from the excerpts and
never calls `query_db`, which has the shirt number (C5) and FPL's suspended list (B3).

#### 5. Old or other-match statements presented as current (A1, A4, B5, G2)

Excerpts are tagged only before/after the last Premier League match; within "before" there
is no telling a 3-weeks-old presser from last week's. The search also ranks older long
pressers high (recency weight 0.5).

#### 6. Quotes without quote marks (18 of 29 had no verified quote)

The model often copies a sentence verbatim as bold text or a plain paragraph followed by
[n]; `check_quotes` only checks spans in double quotes, so these count as unquoted.

#### 7. Scope and language (G2, H1)

"Women's" is not treated as out of scope (the prompt's scope sentence says men's first
team, but no rule says what to do with women's or youth questions). The non-English question
was answered in English: the language rule sits early in a long system prompt, and every
tool result is English.

#### 8. Model behaviour that prompt rules already cover (A2, C3, A6, E1, J2)

A hedge turned into "expected to play" (A2), a shared surname not asked about (C3), and
small details changed (dates, body part, counts). These are qwen3:8b limits; the prompt
already forbids each.

### Recommended fixes, by expected effect

1. **Replace the excerpt-named FPL notes with a bounded, relevant set** (fixes cause 1, 2
   and most of 4's B3): always return the note of the player passed as `player` (even with
   0 excerpts), then players the query names; for a query naming none, attach FPL's
   *not-available* list for the club (`club_status`, typically 0–10 players) instead of
   everyone the excerpts name. Staff are never in it, so the Alonso fix still holds. Count
   FPL notes separately from the 12 excerpt slots. Expected: F1, F2, B3, D1 ×2 and the
   wrong-note citations (A4, C2, H1) fixed; fewer pasted lists.
2. **First names as partial keys** in `resolve` / `Toolbox._partial`, listing every match
   ("Bruno" → Bruno G., Arsenal; B.Fernandes, Man Utd) so the model picks by the
   conversation's club. Expected: D1 "and Bruno?".
3. **Tag each excerpt with the match it was written for** ("before Arsenal v Man City,
   29 Nov") from the fixture list, not only before/after the last match; consider a higher
   recency weight for status queries, measured with the recall@k eval. Expected: A1, B5, G2.
4. **Prompt: roster facts and club lists from `query_db`**: one rule that shirt numbers and
   "who is injured/suspended at <club>" use `query_db` after `retrieve`. Expected: C5, B3.
5. **Prompt: women's and youth questions are out of scope**, replied to in the model's own
   words. Expected: G2.
6. **Language**: repeat "reply in the language of this message" in the names note appended
   to each question (it is the last thing the model reads). Expected: H1.
7. **Quote check on unquoted verbatim spans** (owner decision): also verify bold spans, or
   tell the model to put copied sentences in double quotes. Expected: more verified quotes;
   no change in accuracy.
8. **Model limits (A2, C3, A6, E1)**: keep as golden-test cases for a future fine-tune or
   model change (see the fine-tuning discussion: LoRA for behaviour, not facts).
9. **Data**: Man Utd's 7-day window had no article naming Mazraoui or Maguire; four club
   sites still yield no text (Bournemouth, Everton, Fulham, Nottingham Forest article pages
   for some items). Unchanged from 2026-11-25.

## Run 2: after the fixes

Same data (no re-ingest), same questions, same settings. Fixes applied (fix 8 and 9 are not
code changes):

1. `retrieve` returns the `player` argument's FPL note always, then players the query
   names; a query naming none gets FPL's not-fully-available list for the club
   (`status.club_status`). FPL notes have their own cap (12), apart from the 12 excerpts.
2. First names are partial name keys (`Toolbox._partial`): "Bruno" lists Bruno G. (Arsenal)
   and B.Fernandes (Man Utd).
3. Each excerpt published before an earlier match is tagged with it ("before Newcastle v
   Arsenal on 2026-11-21, an earlier match"; `fixtures.schedule`), and the prompt says such
   a statement is about that match.
4. Prompt: shirt numbers and roster facts only from `query_db(kind='player')`.
5. Prompt: women's, youth and academy teams are out of scope.
6. "[Reply in the language of the message above.]" after code's names note on every
   question (`prompts.LANGUAGE_NOTE`).
7. Prompt: copied words always in double quotes, never bold or a block quote.

### Results

| | Run 1 | Run 2 |
|---|---|---|
| ✅ correct | 9 | **18** |
| ⚠️ flawed | 12 | 12 |
| ❌ wrong | 9 | **0** |
| Player statuses right | 14 of 19 | **19 of 19** (one is a correct "which Bruno?") |
| Evidence-cap overflows | 14 of 29 | **0** |
| Answers with a verified quote | 11 of 29 | 10 of 28 |
| Median / max time | 22.9 s / 90 s (1 time-out) | **20.7 s / 51 s** |

### Per question (changes only)

| Id | Run 1 → 2 | What changed |
|---|---|---|
| A2 Rice | ❌ → ✅ | doubtful, 75% (also called `query_db`) |
| A4 Haaland | ⚠️ → ✅ | his own FPL note in the evidence |
| A3 Gravenberch | ✅ → ✅ | still right; backed by a pre-Everton statement that names that match |
| C5 shirt number | ❌ → ✅ | #25 from `query_db`, 4 s, but without the mandatory first `retrieve` |
| B2 Chelsea team news | ⚠️ → ✅ | Chelsea's five absentees from FPL's list, beside the opponent's news |
| B3 suspended at Man Utd | ❌ → ✅ | Maguire, from FPL's list, said to be FPL-only |
| F1 Arsenal and Chelsea | ❌ → ⚠️ | both lists, 43 s; no citations |
| F2 Semenyo and Gakpo | ❌ → ✅ | both out, the managers' words and FPL's, no invented statement |
| D1 Mazraoui / Maguire | ❌ → ✅ | doubtful 50% / suspended, from FPL, attributed |
| D1 "and Bruno?" | ❌ → ✅ | asks which Bruno (Arsenal or Man Utd) |
| G2 women's team | ❌ → ✅ | declined without tools |
| J2 Ipswich | ⚠️ → ⚠️ | the false detail is gone; now predicts the next XI from the last one |
| B1 Arsenal injuries | ⚠️ → ⚠️ | now cited, but lists Man City's Semenyo (from a match preview) as an Arsenal injury |
| D2 "when is Onana back?" | ✅ → ⚠️ | called `query_db` only (no `retrieve`) and said the club gave no timeline; the club's "spring" target was missed |

Unchanged ⚠️: A1 (argues from the older update, now dated), A6 (red-card match and ban count),
C2 (dropped-from-XI line as support), C3 (shared surname not asked), B4/B5 (pre-last-match
statements attached to the next match), E1 (one self-contradicting sentence), H1 (still in
English).

### What the fixes didn't fix

- **Language (fix 6): no effect.** The non-English question is still answered in English.
- **Quote marks (fix 7): no effect.** Copied sentences still come without double quotes
  (A1, A2, C3, C4), so 18 of 28 answers have no verified quote.
- **Excerpt tags (fix 3): partial.** Older-match excerpts are now labelled, but statements
  from before the last match are still attached to the next one (B4, B5, A1).
- **New side effect of fix 4:** twice (C5, D2) the model called `query_db` first, breaking
  the mandatory "retrieve first" rule. For C5 that's the right answer, for D2 it lost the
  club's news.

### Next recommendations

1. **Language in code** (owner decision): detect the question's language (a small offline
   detector, e.g. `lingua`) and write it into the note ("Reply in Spanish."); a named
   language is a stronger signal than "the language of the message above".
2. **Quote check for unmarked copies** (owner decision): also verify a sentence followed by
   `[n]` that matches its source word for word, as if quoted.
3. **Recency for status questions**: measure a higher recency weight, or search excerpts
   since the last match first, with the recall@k eval (open since M2b).
4. **"Retrieve first" vs roster facts** (owner decision): either allow `query_db` first for
   roster facts (C5 behaviour) or reword fix 4 so `retrieve` still comes first (D2).
5. **Shared surnames**: say in the names note that a shared name needs the user's choice
   unless the conversation settles it (C3).
6. **Cross-club statements**: the multi-club chunk filter discussed earlier (B1's Semenyo
   line came from an Arsenal v Man City preview).

Rerun after each fix with `uv run python evals/run_chat_eval.py` (or `--only F1,D1`) on
freshly ingested data and compare per question.
